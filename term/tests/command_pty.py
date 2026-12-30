"""One-shot command PTY checks in a disposable user/mount/PID namespace."""

import argparse
import contextlib
import errno
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import signal
import socket
import struct
import subprocess as sp
import tempfile
import termios
import threading
import time

from managed import bind
from terminal import Terminal


def wait(predicate, seconds=5):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "condition not observed"
        time.sleep(0.02)


def line(pipe, expected):
    assert select.select([pipe], [], [], 5)[0], expected
    got = pipe.readline()
    assert got == expected, (got, expected)


def release_fifo(path):
    deadline = time.monotonic() + 3
    while True:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as e:
            if e.errno != errno.ENXIO or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
        else:
            with os.fdopen(fd, "w") as gate:
                gate.write("release\n")
            return


class Bridge:
    """Keep the sockets alive during a blackout; never simulate reconnect by replaying."""

    def __init__(self, left, right):
        self.forward = threading.Event()
        self.forward.set()
        self.paused = threading.Event()
        self.stop = threading.Event()
        self.sockets = (left, right)
        self.thread = threading.Thread(target=self.copy, daemon=True)
        self.thread.start()

    def copy(self):
        a, b = self.sockets
        readers = [a, b]
        try:
            while readers and not self.stop.is_set():
                if not self.forward.is_set():
                    self.paused.set()
                    self.forward.wait(0.05)
                    continue
                for src in select.select(readers, [], [], 0.05)[0]:
                    dst = b if src == a else a
                    data = src.recv(16384)
                    if data:
                        dst.sendall(data)
                    else:
                        dst.shutdown(socket.SHUT_WR)
                        readers.remove(src)
        except OSError as e:
            if not self.stop.is_set() and e.errno not in (errno.EPIPE, errno.ECONNRESET, errno.ENOTCONN):
                raise
        finally:
            a.close()
            b.close()

    def close(self):
        self.stop.set()
        self.forward.set()
        for sock in self.sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        self.thread.join(3)
        assert not self.thread.is_alive()

    def pause(self):
        self.paused.clear()
        self.forward.clear()
        assert self.paused.wait(2)


def listener(recv_window=None):
    sock = socket.socket()
    if recv_window is not None:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, recv_window)
    sock.settimeout(4)
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return sock


@contextlib.contextmanager
def command(script, interactive=False, input_tty=False, cancel=-1, trace=None, recv_window=None, pipesize=-1):
    with listener(recv_window) as left, listener() as right:
        call = [exe, "command-host", str(left.getsockname()[1]), script]
        if cancel >= 0:
            call.append(str(cancel))
        if trace is not None:
            call = ["strace", "-qq", "-ff", "-ttt", "-e", "trace=poll,ppoll,execve", "-o", str(trace), *call]
        host = sp.Popen(call, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE,
                        bufsize=0, pass_fds=(cancel,) if cancel >= 0 else ())
        client = term = None
        master = slave = -1
        try:
            call = [exe, "command-client", str(right.getsockname()[1])]
            if interactive:
                term = Terminal(call)
                client = term.proc
            else:
                if input_tty:
                    master, slave = pty.openpty()
                    before = termios.tcgetattr(slave)
                client = sp.Popen(call, stdin=slave if input_tty else sp.PIPE,
                                  stdout=sp.PIPE, stderr=sp.PIPE, bufsize=0, pipesize=pipesize)
            a, _ = left.accept()
            b, _ = right.accept()
            a.settimeout(3)
            b.settimeout(3)
            with contextlib.closing(Bridge(a, b)) as bridge:
                yield host, client, term or master, bridge
            if input_tty and client.poll() is not None:
                wait(lambda: termios.tcgetattr(slave) == before)
        finally:
            if term:
                term.close()
            if client and client.poll() is None:
                client.kill()
                client.wait(timeout=3)
            if host.poll() is None:
                try:
                    host.wait(timeout=4)
                except sp.TimeoutExpired:
                    host.kill()
                    host.wait(timeout=3)
            if master >= 0:
                os.close(master)
                os.close(slave)


def outcomes():
    for code in (0, 17, 255):
        with command(f"exit {code}") as (host, child, _, _):
            stdout, stderr = child.communicate(timeout=5)
            assert child.returncode == host.wait(timeout=5) == code, (stderr, host.stderr.read())
            assert not stdout and stderr == f"exit {code}\n".encode(), stderr
    with command("kill -TERM $$") as (host, child, _, _):
        stdout, stderr = child.communicate(timeout=5)
        assert child.returncode == host.wait(timeout=5) == 143
        assert not stdout and stderr == b"signal 15\n", stderr
    print("ok: exact exits 0, 17, 255 and signal 15")


def prompt(home):
    prompt = home / "prompt.py"
    prompt.write_text(
        "import os, termios\n"
        "old = termios.tcgetattr(0)\n"
        "quiet = termios.tcgetattr(0)\n"
        "quiet[3] &= ~termios.ECHO\n"
        "termios.tcsetattr(0, termios.TCSANOW, quiet)\n"
        "try:\n"
        " os.write(2, b'Prompt:\\n')\n"
        " value = input()\n"
        "finally:\n"
        " termios.tcsetattr(0, termios.TCSANOW, old)\n"
        "assert value == 'not-a-secret'\n"
        "os.write(1, b'out\\n')\n"
        "os.write(2, b'err\\n')\n"
        "raise SystemExit(42)\n"
    )
    for input_tty in (False, True):
        with command("exec python3 prompt.py", input_tty=input_tty) as (host, child, master, _):
            line(child.stdout, b"Prompt:\r\n")
            if input_tty:
                os.write(master, b"not-a-secret\n")
            else:
                child.stdin.write(b"not-a-secret\n")
                child.stdin.flush()
            assert child.wait(timeout=5) == host.wait(timeout=5) == 42
            assert child.stdout.read() == b"out\r\nerr\r\n"
            assert child.stderr.read() == b"exit 42\n"
            if input_tty:
                assert not select.select([master], [], [], 0)[0], "input echoed to local tty"
    print("ok: -tt, open pipe and input-only tty, merged stdout/stderr, live no-echo prompt, exit 42")


def interactive(home):
    with command("stty size; exec sleep 60", interactive=True) as (host, child, term, _):
        term.until(b"24 80\r\n")
        term.send(b"\x03")
        assert child.wait(timeout=5) == host.wait(timeout=5) == 130
        term.until(b"signal 2")
    (home / "vim-test").write_text("one-shot screen\n")
    with command("exec vim.tiny -Nu NONE -n -i NONE vim-test", interactive=True) as (host, child, term, _):
        term.until(b"\x1b[?1049h")
        term.until(b"one-shot screen")
        term.resize(32, 93)
        term.send(b":!stty size > dims.tmp; mv dims.tmp dimensions\r")
        wait(lambda: (home / "dimensions").exists())
        assert (home / "dimensions").read_text() == "32 93\n"
        term.until(b"Press ENTER")
        term.send(b"\r")
        term.send(b":q!\r")
        assert child.wait(timeout=5) == host.wait(timeout=5) == 0
        term.until(b"\x1b[?1049l")
    print("ok: Ctrl-C goes to the remote PTY; Vim alternate screen and 32×93 resize")


def lease_held(path):
    if not path.exists():
        return False
    with path.open("rb") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except OSError as e:
            if e.errno != errno.EAGAIN:
                raise
            return True


def blackout(home, seconds, kill_host=False):
    job = home / "escaped.py"
    job.write_text(
        "import fcntl, os, time\n"
        "if os.fork(): os._exit(0)\n"
        "os.setsid()\n"
        "if os.fork(): os._exit(0)\n"
        "with open('escaped-lock','w') as f:\n"
        " fcntl.flock(f,fcntl.LOCK_EX)\n"
        " while True: time.sleep(1)\n"
    )
    script = ("python3 escaped.py </dev/null >/dev/null 2>&1; "
              "exec 8>direct-lock; flock -x 8; "
              "printf '%s\\n' \"$$\" >> starts; echo 'command-ready'; "
              "while read -r line; do printf 'same:%s:%s\\n' \"$$\" \"$line\"; done")
    with command(script, interactive=True) as (host, child, term, bridge):
        term.until(b"command-ready")
        direct, escaped = home / "direct-lock", home / "escaped-lock"
        wait(lambda: lease_held(direct) and lease_held(escaped))
        pid = (home / "starts").read_text().strip()
        bridge.pause()
        if seconds:
            time.sleep(seconds)
        assert child.poll() is None and host.poll() is None and lease_held(direct) and lease_held(escaped)
        bridge.forward.set()
        term.send(b"continue\r")
        term.until(f"same:{pid}:continue".encode())
        if kill_host:
            host.kill()
            assert host.wait(timeout=5) == -signal.SIGKILL
            assert child.wait(timeout=5) == 255
        else:
            child.kill()
            assert child.wait(timeout=5) == -signal.SIGKILL
            assert host.wait(timeout=5) == 255
            assert host.stderr.read() == b"stopped\nunknown\n"
        wait(lambda: not lease_held(direct) and not lease_held(escaped) and not Path("/proc", pid).exists())
        assert (home / "starts").read_text().splitlines() == [pid]
    (home / "starts").unlink()
    print(f"ok: {seconds}s blackout retained the same command; {'supervisor' if kill_host else 'client'} SIGKILL cleared both jobs")


def lost_final(home):
    script = "printf 'once\\n' >> effects; echo begin; read -r token <gate; exit 17"
    os.mkfifo(home / "gate")
    with command(script) as (host, child, _, bridge):
        line(child.stdout, b"begin\r\n")
        bridge.pause()
        with (home / "gate").open("w") as gate:
            gate.write("release\n")
        line(host.stderr, b"record\n")
        line(host.stderr, b"exit 17\n")
        bridge.close()
        assert child.wait(timeout=5) == 255
        assert child.stderr.read() == b"unknown\n"
        assert host.wait(timeout=5) == 17
    assert (home / "effects").read_bytes() == b"once\n"
    print("ok: lost final reply reported Unknown, host observed 17, one effect")


def blocked_output(home):
    (home / "flood.py").write_text(
        "import fcntl, os\n"
        "with open('flood-lock', 'w') as lease, open('flood-count', 'w') as count:\n"
        " fcntl.flock(lease, fcntl.LOCK_EX)\n"
        " os.write(1, b'ready\\n')\n"
        " with open('flood-gate') as gate: gate.readline()\n"
        " for i in range(65536):\n"
        "  os.write(1, b'x' * 4096)\n"
        "  os.pwrite(count.fileno(), f'{i:05d}'.encode(), 0)\n"
    )
    gate = home / "flood-gate"
    count = home / "flood-count"
    lease = home / "flood-lock"
    os.mkfifo(gate)
    for action in ("cancel", "half-close"):
        reader, writer = os.pipe2(os.O_CLOEXEC)
        try:
            with command("exec python3 flood.py", cancel=reader if action == "cancel" else -1, recv_window=16384) \
                    as (host, child, _, bridge):
                line(child.stdout, b"ready\r\n")
                bridge.pause()
                release_fifo(gate)
                wait(lambda: count.stat().st_size == 5)
                full = count.read_bytes()
                deadline = time.monotonic() + 3
                while True:
                    time.sleep(0.2)
                    current = count.read_bytes()
                    if current == full:
                        break
                    assert time.monotonic() < deadline, (action, current, "output did not become backpressured")
                    full = current
                assert int(full) < 65535 and lease_held(lease), (action, full)
                if action == "cancel":
                    os.write(writer, b"\x01")
                else:
                    bridge.sockets[0].shutdown(socket.SHUT_WR)
                assert host.wait(timeout=3) == 255, action
                assert host.stderr.read() == b"stopped\nunknown\n"
                assert not lease_held(lease)
        finally:
            os.close(reader)
            os.close(writer)
    print("ok: cancellation and peer half-close cleared a job with output backpressured")


def exit_after_eof(home):
    os.mkfifo(home / "exit-gate")
    (home / "close-tty.py").write_text(
        "import os\n"
        "os.write(1, b'before EOF\\n')\n"
        "for fd in (0, 1, 2): os.close(fd)\n"
        "with open('exit-gate') as release: release.readline()\n"
        "raise SystemExit(17)\n"
    )
    with command("exec python3 close-tty.py") as (host, child, _, _):
        line(child.stdout, b"before EOF\r\n")
        time.sleep(0.1)
        assert child.poll() is None and host.poll() is None
        release_fifo(home / "exit-gate")
        assert child.wait(timeout=3) == host.wait(timeout=3) == 17
    print("ok: the leader exited after its PTY reached EOF")


def output_reader(home, mode):
    lease = home / "output-reader-lock"
    script = "exec 8>output-reader-lock; flock -x 8; "
    script += "echo ready; exec sleep 60" if mode == "head" else "exec yes 'output blocked'"
    cancel_read, cancel_write = os.pipe2(os.O_CLOEXEC)
    try:
        with command(script, cancel=cancel_read if mode == "cancel" else -1, pipesize=4096) \
                as (host, child, _, _):
            if mode == "head":
                head = sp.Popen(["head", "-1"], stdin=child.stdout, stdout=sp.PIPE)
                child.stdout.close()
                assert head.communicate(timeout=3)[0] == b"ready\r\n"
                assert head.returncode == 0
            else:
                def queued():
                    return struct.unpack("i", fcntl.ioctl(child.stdout, termios.FIONREAD, b"\0" * 4))[0]

                assert fcntl.fcntl(child.stdout, fcntl.F_GETPIPE_SZ) == 4096
                wait(lambda: queued() > 0)
                stalled = queued()
                assert lease_held(lease) and child.poll() is None
                time.sleep(0.1)
                assert queued() == stalled
                assert lease_held(lease) and child.poll() is None, "full pipe is not closed"
                if mode == "cancel":
                    os.write(cancel_write, b"\x01")
                else:
                    child.stdout.close()
            assert host.wait(timeout=3) == 255 and host.stderr.read() == b"stopped\nunknown\n"
            assert not lease_held(lease)
            if mode == "cancel":
                child.communicate(timeout=3)
            assert child.wait(timeout=3) == 255
            if mode != "cancel":
                assert child.stderr.read() == b"unknown\n"
    finally:
        os.close(cancel_read)
        os.close(cancel_write)
    print(f"ok: {mode}, client returned Unknown and remote job stopped")


def trace_idle(home, expectation):
    prefix = home / "trace"
    with command("echo ready; read -r token; exit 17", trace=prefix) as (host, child, _, _):
        line(child.stdout, b"ready\r\n")
        time.sleep(0.1)
        start = time.time()
        time.sleep(2)
        end = time.time()
        child.stdin.write(b"finish\n")
        assert child.wait(timeout=5) == host.wait(timeout=5) == 17
    polls = {}
    for trace in home.glob("trace.*"):
        log = trace.read_text()
        if '"command-host"' in log:
            role = "relay"
        elif '"command-pty"' in log:
            role = "worker"
        else:
            continue
        polls[role] = [entry for entry in log.splitlines()
                       if re.match(r"\d+\.\d+\s+(poll|ppoll)\(", entry)
                       and start < float(entry.split()[0]) < end]
    assert polls.keys() == {"relay", "worker"}, polls
    expired = {role: sum(bool(re.search(r", [1-9]\d*\) += 0 \(Timeout\)$", entry)) for entry in entries)
               for role, entries in polls.items()}
    if expectation == "baseline":
        assert expired["relay"] > 100 and expired["worker"] > 20, expired
    else:
        assert not any(polls.values()), polls
    print(f"idle 2s: relay {expired['relay']}, worker {expired['worker']} expired polls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--blackout", type=int, default=30)
    parser.add_argument("--idle-trace", choices=("baseline", "readiness"))
    parser.add_argument("--output-reader", choices=("full", "head", "cancel"))
    args = parser.parse_args()
    if os.getpid() != 1 or os.getuid() == 0:
        raise RuntimeError("requires private user, mount and PID namespaces as an ordinary user")
    exe = args.fixture.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=exe.parent) as tmp:
        home = Path(tmp)
        passwd = home / "passwd"
        passwd.write_text(f"fixture:x:{os.getuid()}:{os.getgid()}:fixture:{home}:/bin/sh\n")
        bind(passwd, "/etc/passwd")
        if args.idle_trace:
            trace_idle(home, args.idle_trace)
        elif args.output_reader:
            output_reader(home, args.output_reader)
        else:
            outcomes()
            prompt(home)
            interactive(home)
            blackout(home, args.blackout)
            blackout(home, 0, kill_host=True)
            lost_final(home)
            blocked_output(home)
            exit_after_eof(home)
            for mode in ("full", "head", "cancel"):
                output_reader(home, mode)
