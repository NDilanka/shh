"""Disposable Linux builder test. No host network changes or installed service."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import secrets
import select
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import termios
import time


BIN = Path(__file__).resolve().parents[1] / "build"
HOST = "10.77.0.2"
CLIENT = "10.77.0.1"
MOVED = "10.77.0.3"
LO = "127.0.0.1"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def ip(*args):
    return sp.check_output(["ip", *args], timeout=5)


@contextlib.contextmanager
def network(pid):
    with open("/proc/self/ns/net") as previous, open(f"/proc/{pid}/ns/net") as target:
        os.setns(target.fileno(), os.CLONE_NEWNET)
        try:
            yield
        finally:
            os.setns(previous.fileno(), os.CLONE_NEWNET)


@contextlib.contextmanager
def cable(lifetime=600):
    require(os.getpid() == 1 and os.getuid() != 0 and socket.if_nameindex() == [(1, "lo")],
            "expected a new private network and PID namespace")
    peer = sp.Popen(["unshare", "--net", "--keep-caps", "sh", "-ec",
                     'ip link set lo up; echo ready; exec sleep "$1"', "sh", str(lifetime)], stdout=sp.PIPE)
    try:
        require(peer.stdout.readline() == b"ready\n", "second private network unavailable")
        ip("link", "set", "lo", "up")
        ip("link", "add", "client", "type", "veth", "peer", "name", "host")
        ip("link", "set", "host", "netns", str(peer.pid))
        ip("addr", "add", CLIENT + "/24", "dev", "client")
        ip("link", "set", "client", "up")
        require(not ip("route", "show", "default"), "client default route")
        with network(peer.pid):
            ip("addr", "add", HOST + "/24", "dev", "host")
            ip("link", "set", "host", "up")
            require(not ip("route", "show", "default"), "host default route")
        yield peer.pid
    finally:
        peer.terminate()
        peer.wait(timeout=3)


def bindings(programs):
    paths = dict(programs)
    for path in programs.values():
        deps = sp.check_output(["ldd", path], text=True, timeout=5)
        for lib in re.findall(r"(/\S+) \(0x", deps):
            paths[lib] = lib
    return [arg for dest, path in paths.items() for arg in ("--ro-bind", path, dest)]


class Endpoint:
    def __init__(self, base, pid, name):
        self.home = base / name
        self.home.mkdir(mode=0o700)
        self.pid = pid
        uid, gid = str(os.getuid()), str(os.getgid())
        passwd = base / "passwd"
        passwd.write_text(f"test:x:{uid}:{gid}:test:/home/test:/bin/sh\n")
        programs = {"/bin/sh": "/bin/sh", "/bin/flock": shutil.which("flock"),
                    "/bin/id": shutil.which("id"), "/bin/sleep": shutil.which("sleep"),
                    "/bin/" + name: BIN / name}
        worker = BIN / "shh-term-worker"
        if name == "shhd" and worker.exists():
            programs["/bin/shh-term-worker"] = worker
        self.sandbox = [
            "setpriv", "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs",
            "bwrap", "--unshare-pid", "--unshare-user", "--uid", uid, "--gid", gid,
            "--unshare-ipc", "--unshare-uts", "--hostname", name, "--die-with-parent",
            "--clearenv", "--setenv", "PATH", "/bin", "--setenv", "HOME", "/home/test",
            "--setenv", "SHH_BIND", HOST if name == "shhd" else CLIENT,
            "--setenv", "USER", "test", "--setenv", "SHELL", "/bin/sh",
            "--setenv", "TERM", "xterm-256color", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp", "--ro-bind", passwd, "/etc/passwd",
            "--bind", self.home, "/home/test", "--chdir", "/home/test", *bindings(programs),
        ]
        self.name = name
        p = self.run("-ec", 'test "$(id -u)" != 0; for x in ssh sshd scp sftp; do '
                     'if command -v "$x"; then exit 1; fi; done', program="/bin/sh")
        require(not p.stdout, "unexpected tool in private filesystem")
        self.run("--help")

    def start(self, *args, program=None, **options):
        with network(self.pid):
            return sp.Popen([*self.sandbox, program or self.name, *args], **options)

    def run(self, *args, data=b"", program=None, expected=0, fds=()):
        p = self.start(*args, program=program, stdin=sp.PIPE, stdout=sp.PIPE,
                       stderr=sp.PIPE, pass_fds=fds)
        try:
            out, err = p.communicate(data, timeout=15)
        except sp.TimeoutExpired:
            p.kill()
            p.wait()
            raise RuntimeError(f"{self.name} {args[0]} timed out") from None
        require(p.returncode == expected, f"{self.name} {args[0]} returned {p.returncode}")
        return sp.CompletedProcess(args, p.returncode, out, err)


def eventually(predicate, timeout=16):
    deadline = time.monotonic() + timeout
    while not predicate():
        require(time.monotonic() < deadline, "timed out waiting for a verified effect")
        time.sleep(0.05)


def exchange(port, target):
    challenge = secrets.token_bytes(32)
    with socket.create_connection((LO, port), timeout=2) as caller:
        caller.sendall(challenge)
        caller.shutdown(socket.SHUT_WR)
        with target.accept()[0] as service:
            service.settimeout(2)
            require(service.recv(32, socket.MSG_WAITALL) == challenge and not service.recv(1),
                    "wrong forwarded request or no half-close")
            service.sendall(challenge[::-1])
        require(caller.recv(32, socket.MSG_WAITALL) == challenge[::-1], "wrong forwarded reply")


def port_free(port):
    with socket.socket() as test:
        return test.connect_ex((LO, port)) != 0


def lease_held(path):
    with path.open("a") as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def challenge(fd, home, pid=None):
    token = secrets.token_hex(12)
    os.write(fd, f"printf '%s' $$ > pid; printf '%s' '{token}' > proof; printf '%s%s\\n' \"$mark\" '{token}'\n".encode())
    output = bytearray()

    def answered():
        if select.select([fd], [], [], 0.05)[0]:
            output.extend(os.read(fd, 16384))
        return (b"alive:" + token.encode() in output and (home / "proof").exists()
                and (home / "proof").read_text() == token and lease_held(home / "lease"))

    eventually(answered)
    current = int((home / "pid").read_bytes())
    require(pid is None or pid == current, "different shell process")
    print(f"  shell PID {current} answered alive:{token} and wrote matching host file", flush=True)
    return current


def outage(host_pid, seconds, master, home):
    with socket.socket(type=socket.SOCK_DGRAM) as left:
        left.bind((MOVED, 0))
        with network(host_pid):
            right = socket.socket(type=socket.SOCK_DGRAM)
        with right:
            right.bind((HOST, 0))

            def verify(up):
                for a, b in ((left, right), (right, left)):
                    nonce = secrets.token_bytes(12)
                    a.sendto(nonce, b.getsockname())
                    got = bool(select.select([b], [], [], 1 if up else 0.15)[0])
                    require(got == up and (not got or b.recv(12) == nonce), "unexpected path state")

            verify(True)
            ip("neigh", "replace", HOST, "lladdr", "02:00:00:00:00:01", "nud", "permanent", "dev", "client")
            with network(host_pid):
                ip("neigh", "replace", MOVED, "lladdr", "02:00:00:00:00:02", "nud", "permanent", "dev", "host")
            verify(False)
            print(f"Both paths blocked for {seconds} seconds. Queuing one line of input.", flush=True)
            start = time.monotonic()
            os.write(master, b"printf queued >> queued\n")
            time.sleep(seconds)
            verify(False)
            require(not (home / "queued").exists(), "work arrived during outage")
            ip("neigh", "del", HOST, "dev", "client")
            with network(host_pid):
                ip("neigh", "del", MOVED, "dev", "host")
            restored = time.monotonic()
            require(restored - start >= seconds, "short outage")
            print(f"Network restored after {restored - start:.2f} seconds", flush=True)
            verify(True)
            return restored


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=2)
        except sp.TimeoutExpired:
            p.kill()
            p.wait()


def controlling_tty():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def identity_busy(host, client, stack, device, daemon, listen):
    client.run("pair", "other", data=host.run("invite", "--allow", "exec").stdout)
    invitation = host.run("invite", "--allow", "exec").stdout
    live = client.start("other", "printf ready; read line; printf 'answer:%s' \"$line\"",
                        stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, live)
    require(select.select([live.stdout], [], [], 5)[0] and live.stdout.read(5) == b"ready",
            "second device did not open a live stream")
    root = host.home / ".shhd"
    registry = (root / "host.json").read_bytes()
    request = secrets.token_hex(16)
    with (root / "identity.lock").open("rb") as lock, tempfile.TemporaryFile() as result:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        read = host.run("devices", expected=255)
        require(not read.stdout and b"identity store busy" in read.stderr, "claimed an empty device list")
        # The receive loop must have already attempted its periodic scan.
        started = time.monotonic()
        answer, _ = live.communicate(b"during-lock\n", timeout=1.5)
        require(live.returncode == 0 and answer == b"answer:during-lock", "existing work stalled")
        print(f"Existing authenticated work answered in {(time.monotonic() - started) * 1000:.0f} ms while locked.",
              flush=True)
        fd = result.fileno()
        refused = client.run("--request", request, "--result-fd", str(fd), "mybox",
                             "printf bad > forbidden", expected=255, fds=(fd,))
        result.seek(0)
        require(json.load(result) == {"id": request, "state": "busy"} and not refused.stdout
                and b"did not start" in refused.stderr and b"Retry" in refused.stderr,
                "exec was not explicitly safe to retry")
        print(refused.stderr.decode().strip(), flush=True)
        query = client.run("status", "mybox", request, expected=255)
        require(json.loads(query.stdout) == {"id": request, "state": "busy"} and b"No status query sent" in query.stderr,
                "status contention looked like an unknown outcome")
        listing = client.run("list", "mybox", expected=255)
        require(not listing.stdout and b"Nothing started. Try again." in listing.stderr,
                "feature opener contention was not distinguished")
        checked = client.run("cp", "--check", "mybox:file", "absent", expected=255)
        require(not checked.stdout and b"Nothing started. Try again." in checked.stderr,
                "copy comparison contention was not distinguished")
        pair = client.run("pair", "reserved", data=invitation, expected=255)
        require(not pair.stdout and b"invitation is still usable" in pair.stderr
                and b"reserved remains reserved" in pair.stderr, "pairing contention lost its recovery advice")
        print(pair.stderr.decode().strip(), flush=True)
        offer = host.run("invite", "--allow", "exec", expected=255)
        require(not offer.stdout and b"No invitation issued" in offer.stderr, "invite did not report no effect")
        remove = host.run("remove", device, expected=255)
        require(not remove.stdout and b"did not change access" in remove.stderr, "remove did not report no effect")
        require(registry == (root / "host.json").read_bytes() and not (host.home / "forbidden").exists(),
                "contended work changed durable state")
    retained = client.home / ".shh/alias-reserved.cbor"
    original = retained.read_bytes()
    client.run("pair", "reserved", data=invitation, expected=255)
    require(retained.read_bytes() == original, "a repeat attempt overwrote the reserved alias")
    client.run("pair", "recovered", data=invitation)
    require(client.run("recovered", "printf accepted").stdout == b"accepted", "original invitation was spent")
    retry = client.run("--request", request, "mybox", "printf bad > forbidden")
    require(not retry.stdout and (host.home / "forbidden").read_bytes() == b"bad", "same-ID retry did not execute")
    print("Final Busy meant no work or changes. Same request ID and original invitation worked after unlock.",
          flush=True)
    require(b"device removed" in host.run("remove", device).stderr, "ordinary revocation no longer completed")
    stop(daemon)
    with (root / "identity.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        startup = host.run("--listen", listen, expected=255)
        require(not startup.stdout and b"identity store busy. Service did not start." in startup.stderr,
                "startup contention did not report no service")


def sign_in_deadline(host, client, stack, daemon, serve, port):
    stop(daemon)
    with network(host.pid):
        held = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
        held.bind((HOST, port))
    request = secrets.token_hex(16)
    with tempfile.TemporaryFile() as result:
        fd = result.fileno()
        started = time.monotonic()
        silent = client.start("--request", request, "--result-fd", str(fd), "mybox", "printf once > after-deadline",
                              stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE, pass_fds=(fd,))
        stack.callback(stop, silent)
        out, err = silent.communicate(timeout=17)
        elapsed = time.monotonic() - started
        result.seek(0)
        require(silent.returncode == 255 and not out and b"Nothing started. Try again." in err
                and json.load(result) == {"id": request, "state": "connection"} and elapsed <= 16,
                "silent sign-in did not produce bounded no-start status")
        require(select.select([held], [], [], 1)[0], "no attempt reached the silent UDP peer")
        held.close()
        require(not (host.home / "after-deadline").exists(), "sign-in timeout launched work")
        print(f"Silent peer: sign-in returned after {elapsed:.3f}s; no command sent.", flush=True)
    serve()
    retry = client.run("--request", request, "mybox", "printf once > after-deadline")
    require(not retry.stdout and (host.home / "after-deadline").read_bytes() == b"once",
            "same-ID retry after a silent sign-in did not execute")
    started = time.monotonic()
    running = client.start("mybox", "sleep 16; printf completed", stdin=sp.DEVNULL,
                           stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, running)
    out, _ = running.communicate(timeout=22)
    require(running.returncode == 0 and out == b"completed" and time.monotonic() - started >= 16,
            "a live command was cut off by the sign-in deadline")
    print("A command that ran past 15 seconds completed normally.", flush=True)


def exercise(host, client, stack, commands_only, seconds, busy_identity, deadline):
    share = host.home / "share"
    share.mkdir()
    with network(host.pid):
        target = stack.enter_context(socket.socket())
        target.bind((LO, 0))
        target.listen()
        target.settimeout(3)
        dest = f"{LO}:{target.getsockname()[1]}"
        with socket.socket(type=socket.SOCK_DGRAM) as probe:
            probe.bind((HOST, 0))
            listen = f"{HOST}:{probe.getsockname()[1]}"
    def serve(*args):
        process = host.start("--listen", listen, *args, stdin=sp.DEVNULL,
                             stdout=sp.DEVNULL, stderr=sp.PIPE)
        stack.callback(stop, process)
        require(select.select([process.stderr], [], [], 6)[0], "service startup timed out")
        line = process.stderr.readline()
        require(line.strip() == f"shhd: listening on {listen}".encode(), "shhd failed to start")
        print(line.decode().strip(), flush=True)
        return process

    daemon = serve("--claim-limit", "1") if commands_only else serve()
    with socket.socket() as probe:
        probe.bind((LO, 0))
        port = probe.getsockname()[1]
    rights = "terminal,attach.read,attach.write,exec,file.read,file.write,forward.local"
    grants = ["exec"] if commands_only else [rights, "--root", "/home/test/share", "--target", f"{port}:{dest}"]
    invitation = host.run("invite", "--allow", *grants).stdout
    require(invitation.startswith(b"shh1:"), "missing invitation")
    host.run("--listen", HOST + ":0", expected=255)
    client.run("pair", "mybox", data=invitation)
    client.run("pair", "spent", data=invitation, expected=255)
    del invitation
    devices = re.findall(rb"\b[0-9a-f]{64}\b", host.run("devices").stdout)
    require(len(devices) == 1, "expected exactly one enrolled device")
    print("shh pair mybox  |  paired once; second use refused", flush=True)
    if busy_identity:
        identity_busy(host, client, stack, devices[0].decode(), daemon, listen)
        return
    if deadline:
        sign_in_deadline(host, client, stack, daemon, serve, int(listen.split(":")[1]))
        return

    if not commands_only:
        master, slave = pty.openpty()
        stack.callback(os.close, master)
        termios.tcsetwinsize(slave, (28, 100))
        terminal = client.start("mybox", stdin=slave, stdout=slave, stderr=slave, preexec_fn=controlling_tty)
        os.close(slave)
        stack.callback(stop, terminal)
        require(select.select([master], [], [], 6)[0], "no terminal response")
        initial = os.read(master, 16384)
        opened = re.search(rb"shh: terminal ([0-9a-f]{32});", initial)
        require(opened, "missing terminal ID")
        require(opened[1] + b"  attached" in client.run("list", "mybox").stdout, "session not listed")
        print("shh mybox  |  terminal", opened[1].decode(), "attached", flush=True)
        os.write(master, b"exec 9>lease; flock -n 9 && mark=alive:\n")
        pid = challenge(master, host.home)
    job = secrets.token_hex(16)
    with tempfile.TemporaryFile() as result:
        fd = result.fileno()
        p = client.run("--result-fd", str(fd), "--request", job, "mybox", "--", "/bin/sh",
                       "-c", "printf cmd > ran; printf out; printf err >&2; exit 255",
                       expected=255, fds=(fd,))
        result.seek(0)
        expected = {"id": job, "state": "exit", "code": 255}
        require(json.load(result) == expected and p.stdout == b"out" and p.stderr == b"err"
                and (host.home / "ran").read_bytes() == b"cmd", "command or result mismatch")
        require(json.loads(client.run("status", "mybox", job).stdout) == expected, "wrong status")
        print("shh mybox -- /bin/sh ...  |  remote exit 255 confirmed by shh status", flush=True)
    if commands_only:
        print("Verified remote exit 255, stdout, stderr, status and host file", flush=True)
        p = client.run("mybox", "printf bad > overflow", expected=255)
        require(b"ledger full" in p.stderr and not (host.home / "overflow").exists(),
                "full ledger did not refuse new work")
        require(json.loads(client.run("status", "mybox", job).stdout) == expected, "lost status")
        stop(daemon)
        daemon = serve("--claim-limit", "8")
        require(json.loads(client.run("status", "mybox", job).stdout) == expected,
                "receipt missing after expansion")
        require(client.run("mybox", "printf allowed").stdout == b"allowed", "expansion failed")
        print("Full ledger refused new work; status and pairing survived expansion", flush=True)
        client.run("pair", "other", data=host.run("invite", "--allow", "exec").stdout)
        live = client.start("mybox", "exec 9>owned; flock 9; exec sleep 45", stdin=sp.DEVNULL,
                            stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        stack.callback(stop, live)
        other = client.start("other", "printf ready; read line; printf 'answer:%s' \"$line\"",
                             stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, other)
        eventually(lambda: lease_held(host.home / "owned"))
        require(select.select([other.stdout], [], [], 5)[0] and other.stdout.read(5) == b"ready",
                "second device did not open a live stream")
        host.run("remove", devices[0].decode())
        require(not lease_held(host.home / "owned") and live.wait(timeout=5) == 255, "owned command survived")
        answer, _ = other.communicate(b"later\n", timeout=5)
        require(other.returncode == 0 and answer == b"answer:later", "unrelated stream ended")
        client.run("mybox", "--", "/bin/sh", "-c", "echo bad > forbidden", expected=255)
        require(not (host.home / "forbidden").exists(), "removed device ran a command")
        require(client.run("other", "printf ready").stdout == b"ready", "unrelated device lost access")
        print("Removed device refused; second device still works")
        return
    payload = secrets.token_bytes(262144)
    (client.home / "source").write_bytes(payload)
    client.run("cp", "source", "mybox:file")
    require((share / "file").read_bytes() == payload, "wrong upload")
    client.run("cp", "mybox:file", "received")
    require((client.home / "received").read_bytes() == payload, "wrong download")
    print(f"shh cp  |  {len(payload)} bytes matched on upload and download", flush=True)
    fixed_atime = 1_600_000_000_000_000_000
    paths = (client.home / "source", client.home / "received", share / "file")
    for path in paths:
        os.utime(path, ns=(fixed_atime, path.stat().st_mtime_ns))

    def stamps():
        return [(s.st_ino, s.st_size, s.st_atime_ns, s.st_mtime_ns, s.st_ctime_ns)
                for s in (path.stat() for path in paths)]

    before = stamps()
    require(client.run("cp", "--check", "source", "mybox:file").stdout == b"content matches now\n",
            "upload comparison did not confirm current bytes")
    require(client.run("cp", "--check", "mybox:file", "received").stdout == b"content matches now\n",
            "download comparison did not confirm current bytes")
    client.run("pair", "read-only", data=host.run("invite", "--allow", "file.read",
                                                "--root", "/home/test/share").stdout)
    require(client.run("cp", "--check", "read-only:file", "received").stdout == b"content matches now\n",
            "download comparison incorrectly required write permission")
    denied = client.run("cp", "--check", "source", "read-only:file", expected=255)
    require(denied.stdout == b"no permission for a read-only comparison\n",
            "upload comparison did not require write permission")
    unreachable = client.run("cp", "--check", "source", "absent:file", expected=255)
    require(unreachable.stdout == b"peer unreachable\n", "comparison did not identify an unpaired peer")
    absent = client.run("cp", "--check", "mybox:file", "absent-file", expected=255)
    require(b"inconclusive" in absent.stdout and not (client.home / "absent-file").exists(),
            "comparison created a missing destination")
    require(stamps() == before and list(share.iterdir()) == [share / "file"],
            "comparison changed file metadata or created a stage")
    different = bytes([payload[0] ^ 1]) + payload[1:]
    (client.home / "received").write_bytes(different)
    before = stamps()
    result = client.run("cp", "--check", "mybox:file", "received", expected=1)
    require(result.stdout == b"content differs now\n" and stamps() == before,
            "comparison did not report a same-size mismatch without changes")
    require((client.home / "received").read_bytes() == different, "comparison replaced the mismatch")
    print("shh cp --check  |  equal, different, denied and unreachable; no copy or file changes", flush=True)

    listener = client.start("-N", "-L", f"{port}:{dest}", "mybox", stdin=sp.DEVNULL)
    stack.callback(stop, listener)
    # Inspect the socket without consuming a connection at the test service.
    def listening():
        for row in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            fields = row.split()
            if fields[1] == f"0100007F:{port:04X}" and fields[3] == "0A":
                return fields[9]
        return None

    eventually(listening)
    inode = listening()
    exchange(port, target)
    print(f"shh -N -L {port}:{dest} mybox  |  binary reply verified", flush=True)
    ip("addr", "del", CLIENT + "/24", "dev", "client")
    ip("addr", "add", MOVED + "/24", "dev", "client")
    moved = time.monotonic()
    client.sandbox[client.sandbox.index(CLIENT)] = MOVED
    require(CLIENT.encode() not in ip("-4", "addr", "show"), "old address remained")
    print(f"Client moved from {CLIENT} to {MOVED}. Old address removed.", flush=True)
    challenge(master, host.home, pid)
    require(listener.poll() is None and listening() == inode, "forward lost on migration")
    exchange(port, target)
    require(time.monotonic() - moved <= 16, "migration took over 16 seconds")
    restored = outage(host.pid, seconds, master, host.home)
    challenge(master, host.home, pid)
    require((host.home / "queued").read_bytes() == b"queued", "queued input lost or repeated")
    require(listener.poll() is None and listening() == inode, "forward listener was replaced")
    exchange(port, target)
    require(time.monotonic() - restored <= 16, "terminal or listener took over 16 seconds")
    require(opened[1] + b"  attached" in client.run("list", "mybox").stdout, "session lost")
    require(client.run("mybox", "--", "id", "-u").stdout.strip() == str(os.getuid()).encode(),
            "wrong host UID after reconnect")
    client.run("cp", "mybox:file", "again")
    require((client.home / "again").read_bytes() == payload, "wrong post-reconnect download")
    print(f"Queued input arrived once. Same terminal and listener on {port} answered fresh requests.", flush=True)

    print("shhd remove DEVICE_ID  |  revoking the active device", flush=True)
    host.run("remove", devices[0].decode())
    eventually(lambda: terminal.poll() is not None and not lease_held(host.home / "lease")
               and port_free(port))
    require(listener.wait(timeout=5) == 255, "listener did not report interruption")
    require(devices[0] + b" removed " in host.run("devices").stdout, "cleanup unconfirmed")
    client.run("mybox", "--", "/bin/sh", "-c", "echo bad > forbidden", expected=255)
    client.run("cp", "source", "mybox:forbidden", expected=255)
    require(daemon.poll() is None and not (host.home / "forbidden").exists()
            and not (share / "forbidden").exists(), "revocation did not stick")
    print("Removal closed the terminal and listener; new work refused")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-isolation", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--commands-only", action="store_true")
    mode.add_argument("--identity-busy", action="store_true")
    mode.add_argument("--sign-in-deadline", action="store_true")
    parser.add_argument("--seconds", choices=[3, 60], type=int, default=60)
    args = parser.parse_args()
    require(os.getuid() != 0, "run as an ordinary user")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
            "network namespace did not change")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base, cable() as peer, contextlib.ExitStack() as stack:
        host = Endpoint(Path(base), peer, "shhd")
        client = Endpoint(Path(base), 1, "shh")
        print("Two private networks, ordinary users, SSH absent", flush=True)
        if not args.check_isolation:
            exercise(host, client, stack, args.commands_only, args.seconds, args.identity_busy, args.sign_in_deadline)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"FAIL: {error}")
