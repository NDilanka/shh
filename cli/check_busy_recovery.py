"""Private paired check for terminal, upload and command-result recovery during one outage."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import secrets
import select
import socket
import subprocess as sp
import sys
import tempfile
import termios
import threading
import time

from end_to_end import (CLIENT, HOST, Endpoint, cable, controlling_tty, eventually,
                        ip, lease_held, network, require, stop)


def say(message):
    print(f"\n[{message}]", flush=True)


class Console:
    def __init__(self, client, stack):
        self.fd, slave = pty.openpty()
        stack.callback(os.close, self.fd)
        termios.tcsetwinsize(slave, (26, 108))
        self.shell = client.start("-i", program="/bin/sh", stdin=slave, stdout=slave,
                                  stderr=slave, preexec_fn=controlling_tty)
        os.close(slave)
        stack.callback(stop, self.shell)
        self.seen = b""
        self.wait(rb"\$ ")

    def send(self, line, preview=False):
        self.seen = b""
        os.write(self.fd, line.encode())
        if preview:
            self.read(0.5)
            input()
        os.write(self.fd, b"\n")

    def read(self, delay):
        if select.select([self.fd], [], [], delay)[0]:
            data = os.read(self.fd, 65536)
            self.seen += data
            # Only display output from our fixed synthetic shell and test commands.
            os.write(1, data)

    def wait(self, pattern, seconds=10):
        deadline = time.monotonic() + seconds
        while not (m := re.search(pattern, self.seen)):
            require(time.monotonic() < deadline, "missing console response: " + str(pattern))
            self.read(0.1)
        return m


def probe(left, right, online):
    for a, b in ((left, right), (right, left)):
        token = secrets.token_bytes(16)
        a.sendto(token, b.getsockname())
        available = bool(select.select([b], [], [], 1 if online else 0.1)[0])
        require(available == online and (not available or b.recv(32) == token), "wrong network state")


def path(host, up):
    def edit(peer, name, suffix):
        if up:
            ip("neigh", "del", peer, "dev", name)
        else:
            ip("neigh", "replace", peer, "lladdr", "02:00:00:00:00:" + suffix,
               "nud", "permanent", "dev", name)
    edit(HOST, "client", "01")
    with network(host.pid):
        edit(CLIENT, "host", "02")


def separate_device(host, stack):
    peer = sp.Popen(["unshare", "--net", "--keep-caps", "sh", "-ec",
                     "ip link set lo up; echo ready; exec sleep 600"], stdout=sp.PIPE)
    stack.callback(stop, peer)
    require(peer.stdout.readline() == b"ready\n", "second device network missing")
    ip("link", "add", "device-b", "type", "veth", "peer", "name", "host-b")
    ip("link", "set", "device-b", "netns", str(peer.pid))
    ip("link", "set", "host-b", "netns", str(host.pid))
    with network(host.pid):
        ip("addr", "add", "10.77.1.2/30", "dev", "host-b")
        ip("link", "set", "host-b", "up")
        require(not ip("route", "show", "default"), "host default route")
    with network(peer.pid):
        ip("addr", "add", "10.77.1.1/30", "dev", "device-b")
        ip("link", "set", "device-b", "up")
        ip("route", "add", HOST + "/32", "via", "10.77.1.2")
        require(not ip("route", "show", "default"), "second device default route")
    base = host.home.parent / "device-b"
    base.mkdir(mode=0o700)
    client = Endpoint(base, peer.pid, "shh")
    client.sandbox[client.sandbox.index("SHH_BIND") + 1] = "10.77.1.1"
    return client


def exercise(host, client, stack, seconds, demo):
    home = host.home
    share = home / "share"
    share.mkdir()
    with network(host.pid):
        right = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
        right.bind((HOST, 0))
    left = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
    left.bind((CLIENT, 0))
    probe(left, right, True)
    daemon = host.start("--listen", HOST + ":0", stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, daemon)
    require(select.select([daemon.stderr], [], [], 6)[0] and b"listening" in daemon.stderr.readline(),
            "cannot start isolated host")
    client.run("pair", "mybox", data=host.run("invite", "--allow",
               "exec,terminal,attach.read,attach.write,file.read,file.write",
               "--root", "/home/test/share").stdout)
    device, = re.findall(rb"\b[0-9a-f]{64}\b", host.run("devices").stdout)
    b = separate_device(host, stack)
    b.run("pair", "other", data=host.run("invite", "--allow", "exec").stdout)
    other = b.start("other", "printf ready; read line; printf 'B:%s' \"$line\"",
                         stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, other)
    require(select.select([other.stdout], [], [], 6)[0] and other.stdout.read(5) == b"ready",
            "device B did not open")
    started = time.monotonic()
    size = 16 * 1024 * 1024
    src = client.home / "report.bin"
    dst = share / src.name
    src.write_bytes(secrets.token_bytes(size))
    tty = Console(client, stack)
    tty.send("shh mybox", preview=demo)
    tid = tty.wait(rb"terminal ([0-9a-f]{32});")[1]
    require(tid + b"  attached" in client.run("list", "mybox").stdout, "session missing")
    tty.read(0.25)
    tty.send("exec 9>lease; flock -n 9 && label=alive; echo $label shell PID $$")
    pid = tty.wait(rb"alive shell PID (\d+)\r?\n")[1]
    require(lease_held(home / "lease"), "no terminal lock")
    tty.send(r"i=0; while [ ! -f done ]; do i=$((i+1)); echo $i >> ticks; printf 'working:%s\r' $i; sleep 1; done")
    tty.wait(rb"working:1\r")
    if demo:
        input()
    job = secrets.token_hex(16)
    action = "echo ready; while [ ! -f go ]; do sleep 0.1; done; printf once >> effect; exit 23"
    outcome = stack.enter_context(tempfile.TemporaryFile())
    task = client.start("--request", job, "--result-fd", str(outcome.fileno()), "mybox", action,
                        pass_fds=(outcome.fileno(),), stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, task)
    require(select.select([task.stdout], [], [], 5)[0] and task.stdout.readline() == b"ready\n",
            "tracked command missing")
    say("Second console: start the upload")
    copy = Console(client, stack)
    copy.send("shh cp report.bin mybox:report.bin; echo upload:$?")
    copy.read(0.25)
    deadline = time.monotonic() + 10
    while True:
        candidates = list(share.glob(".shh-part-*"))
        if len(candidates) == 1 and candidates[0].stat().st_size > 0:
            part = candidates[0]
            break
        require(not dst.exists() and time.monotonic() < deadline, "no partial upload")
        time.sleep(0.002)
    path(host, False)
    probe(left, right, False)
    cut = time.monotonic()
    partial = part.stat().st_size
    require(0 < partial < size and not dst.exists(), "not a partial transfer")
    require(task.poll() is None and not (home / "effect").exists(), "command already completed")
    ticks = home / "ticks"
    count = lambda: len(ticks.read_text().splitlines())
    before = count()
    say(f"{partial:,} of {size:,} bytes staged. Both directions down for device A for {seconds}s." +
        (" Video skips the wait." if demo else ""))
    tty.send("echo queued >> input; echo $label shell PID $$")
    (home / "go").touch()
    eventually(lambda: (home / "effect").exists() and (home / "effect").read_bytes() == b"once")
    require(task.poll() is None and os.fstat(outcome.fileno()).st_size == 0, "client got result")
    stop(task)
    require(os.fstat(outcome.fileno()).st_size == 0, "result not lost")
    say("Command finished on host. Client stopped without its reply.")
    separate = Console(b, stack)
    separate.send("shh other 'echo Device B answered during the cut'")
    separate.wait(rb"\r?\nDevice B answered during the cut\r?\n", 2)
    require(time.monotonic() - cut < seconds, "B did not answer inside the outage")
    next_b = time.monotonic() + 8
    while time.monotonic() - cut < seconds:
        if time.monotonic() >= next_b and time.monotonic() - cut < seconds - 3:
            require(b.run("other", "printf available").stdout == b"available", "B stopped during the cut")
            next_b += 8
        time.sleep(min(0.2, max(0, seconds - time.monotonic() + cut)))
    probe(left, right, False)
    after = count()
    require(after - before >= seconds * 0.75, "terminal did not advance")
    require(not dst.exists() and 0 < part.stat().st_size < size, "early placement")
    require(not (home / "input").exists(), "input arrived early")
    staged_before_restore = part.stat().st_size
    path(host, True)
    restored = time.monotonic()
    growth = []

    def observe_growth():
        while time.monotonic() - restored <= 16:
            try:
                advanced = part.stat().st_size > staged_before_restore
            except FileNotFoundError:
                advanced = dst.exists()
            if advanced:
                growth.append(time.monotonic() - restored)
                return
            time.sleep(0.005)

    watcher = threading.Thread(target=observe_growth, daemon=True)
    watcher.start()
    probe(left, right, True)
    require(restored - cut >= seconds, "short outage")
    say(f"Restored after {restored-cut:.2f}s. Host shell advanced {after-before} ticks.")
    (home / "done").touch()
    tty.wait(rb"working:" + str(after).encode() + rb"\r", 16)
    tty.wait(rb"alive shell PID " + pid + rb"\r?\n", 16)
    require((home / "input").read_bytes() == b"queued\n" and lease_held(home / "lease"), "input mismatch")
    nonce = secrets.token_hex(6)
    tty.send(f"echo $label:{nonce} > proof; echo $label:{nonce}")
    tty.wait(b"alive:" + nonce.encode())
    require((home / "proof").read_text() == "alive:" + nonce + "\n", "no fresh response")
    require(time.monotonic() - restored <= 16, "late terminal response")
    copy.wait(rb"upload:0\r?\n", 30)
    watcher.join(timeout=1)
    require(growth and growth[0] <= 16, "upload staged no new data within 16 seconds after restoration")
    require(dst.read_bytes() == src.read_bytes(), "uploaded bytes differ")
    say(f"First observed new upload data {growth[0]:.3f}s after restoration.")
    say("Exact 16 MiB match, SHA-256 " + hashlib.sha256(dst.read_bytes()).hexdigest())
    if demo:
        input()
    copy.send("shh status mybox " + job)
    got = copy.wait(rb'\{"id":"[0-9a-f]{32}",.*?\}')[0]
    expected = {"id": job, "state": "exit", "code": 23}
    require(json.loads(got) == expected, "wrong command outcome")
    require(json.loads(client.run("status", "mybox", job).stdout) == expected, "status changed")
    require((home / "effect").read_bytes() == b"once", "command replayed")
    require(tid + b"  attached" in client.run("list", "mybox").stdout, "session changed")
    say("Two read-only lookups, one effect. Remove device A.")
    host.run("remove", device.decode())
    eventually(lambda: not lease_held(home / "lease"))
    require(device + b" removed " in host.run("devices").stdout, "incomplete removal")
    client.run("mybox", "echo bad > forbidden", expected=255)
    client.run("cp", "report.bin", "mybox:forbidden", expected=255)
    require(not (home / "forbidden").exists() and not (share / "forbidden").exists(), "A still allowed")
    token = secrets.token_hex(8).encode()
    response, _ = other.communicate(token + b"\n", timeout=10)
    require(response == b"B:" + token and other.returncode == 0, "device B existing command failed")
    separate.send("shh other 'echo Device B still connected'")
    separate.wait(rb"\r?\nDevice B still connected\r?\n")
    require((home / "effect").read_bytes() == b"once" and (home / "input").read_bytes() == b"queued\n",
            "repeated effect")
    say(f"Device A refused; B answered existing and new work. Passed in {time.monotonic()-started:.1f}s.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", choices=[3, 60], type=int, default=60)
    parser.add_argument("--demo", action="store_true", help="press Enter at three recording checkpoints")
    args = parser.parse_args()
    require(os.getuid() != 0, "ordinary user required")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
            "network namespace did not change")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base, cable() as peer, contextlib.ExitStack() as stack:
        exercise(Endpoint(Path(base), peer, "shhd"), Endpoint(Path(base), 1, "shh"), stack,
                 args.seconds, args.demo)
