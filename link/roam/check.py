"""Exercise an enrolled QUIC connection in isolated Linux namespaces."""
import argparse
import contextlib
import os
from pathlib import Path
import select
import socket
import subprocess as sp
import sys
import time


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def ip(*args):
    sp.run(["ip", *args], check=True, timeout=5)


@contextlib.contextmanager
def peer(pid):
    with open("/proc/self/ns/net") as home, open(f"/proc/{pid}/ns/net") as target:
        os.setns(target.fileno(), os.CLONE_NEWNET)
        try:
            yield
        finally:
            os.setns(home.fileno(), os.CLONE_NEWNET)


def expect(process, message, timeout=10):
    require(select.select([process.stdout], [], [], timeout)[0], f"timeout at {message}")
    require(process.stdout.readline() == message + b"\n", f"endpoint stopped at {message}")


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=3)
        except sp.TimeoutExpired:
            p.kill()
            p.wait()


def endpoint(program, role, stack):
    p = sp.Popen(["setpriv", "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs",
                  program, role, "/tmp/" + role], stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0)
    stack.callback(stop, p)
    return p


def echo(a, b, expected):
    a.sendto(b"probe", b.getsockname())
    require(bool(select.select([b], [], [], 0.3)[0]) == expected, "wrong datagram loss state")
    if expected:
        require(b.recv(32) == b"probe", "wrong control datagram")


def run(program, seconds, ambiguous):
    require(os.getpid() == 1 and os.getuid() != 0 and socket.if_nameindex() == [(1, "lo")],
            "refusing to alter a non-isolated network")
    sp.run(["mount", "-t", "tmpfs", "-o", "mode=1777,size=16m,nosuid,nodev", "tmpfs", "/tmp"],
           check=True)
    os.umask(0o077)
    with contextlib.ExitStack() as stack:
        holder = sp.Popen(["unshare", "--net", "--keep-caps", "sh", "-ec",
                           "ip link set lo up; echo ready; exec sleep 180"], stdout=sp.PIPE)
        stack.callback(stop, holder)
        expect(holder, b"ready")
        ip("link", "set", "lo", "up")
        ip("link", "add", "left", "type", "veth", "peer", "name", "right")
        ip("link", "set", "right", "netns", str(holder.pid))
        ip("addr", "add", "10.77.0.1/24", "dev", "left")
        ip("link", "set", "left", "up")
        with peer(holder.pid):
            ip("addr", "add", "10.77.0.2/24", "dev", "right")
            ip("link", "set", "right", "up")
            server = endpoint(program, "server", stack)
            right = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
            right.bind(("10.77.0.2", 0))
        require(select.select([server.stdout], [], [], 5)[0], "no invitation")
        invite = server.stdout.readline()
        require(invite.startswith(b"shh1:"), "failed to create invitation")
        client = endpoint(program, "client", stack)
        client.stdin.write(invite)
        del invite
        expect(client, b"ok 0")
        start = time.monotonic()

        def mark(event):
            print(f"+{time.monotonic() - start:.3f}s {event}", flush=True)

        mark("enrolled; signed in; first reply; deleting client address")
        ip("addr", "del", "10.77.0.1/24", "dev", "left")
        ip("addr", "add", "10.77.0.3/24", "dev", "left")
        if ambiguous:
            ip("addr", "add", "10.77.0.4/24", "dev", "left")
            client.stdin.write(b"send\n")
            expect(client, b"ambiguous replacement; stream lost; delivery unknown", 3)
            require(client.wait(timeout=5) == 1, "ambiguous path did not fail")
            mark("two replacements; no migration; stream lost; delivery unknown")
            return
        mark("replacement added")
        client.stdin.write(b"send\n")
        expect(client, b"ok 1", 16)
        mark("new client address; original exporter and stream")

        left = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
        left.bind(("10.77.0.3", 0))
        echo(left, right, True)
        echo(right, left, True)
        # Deliver to an unused Ethernet address at both ends of this private
        # two-node cable. Independent UDP probes check both directions.
        ip("neigh", "replace", "10.77.0.2", "lladdr", "02:00:00:00:00:01",
           "nud", "permanent", "dev", "left")
        with peer(holder.pid):
            ip("neigh", "replace", "10.77.0.3", "lladdr", "02:00:00:00:00:02",
               "nud", "permanent", "dev", "right")
        echo(left, right, False)
        echo(right, left, False)
        client.stdin.write(b"send\n")
        expect(client, b"queued 2")
        begin = time.monotonic()
        mark("both probes lost; request queued; starting loss interval")
        require(not select.select([client.stdout], [], [], seconds)[0], "answered or stopped during loss")
        require(time.monotonic() - begin >= seconds, "short outage")
        mark("loss interval complete")
        echo(left, right, False)
        echo(right, left, False)
        mark("both probes still lost; starting restoration")
        ip("neigh", "del", "10.77.0.2", "dev", "left")
        with peer(holder.pid):
            ip("neigh", "del", "10.77.0.3", "dev", "right")
        mark("both paths restored")
        echo(left, right, True)
        echo(right, left, True)
        expect(client, b"ok 2", 16)
        mark("both probes and queued response received")
        client.stdin.write(b"send\n")
        expect(client, b"ok 3", 5)
        mark("fresh response received")
        require(client.wait(timeout=5) == 0, "client failure")
        expect(server, b"one pair; one sign-in; one connection and stream for four ordered replies")
        require(server.wait(timeout=5) == 0, "server failure")
        mark(f"{seconds}s bidirectional loss; buffered and fresh replies; no reauthentication")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("--seconds", type=int, default=60, choices=[3, 60])
    parser.add_argument("--ambiguous", action="store_true")
    args = parser.parse_args()
    require(os.getuid() != 0, "use a disposable ordinary user")
    if "SHH_OUTER_NET" not in os.environ:
        os.environ["SHH_OUTER_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid", "--mount-proc",
                              "--propagation", "private", "--fork", "--keep-caps", sys.executable, *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_OUTER_NET"), "not isolated")
    run(args.program.resolve(), args.seconds, args.ambiguous)
