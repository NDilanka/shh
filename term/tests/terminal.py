"""Unscored Linux PTY tests for the standalone local link fixture."""

import argparse
import contextlib
import fcntl
import os
from pathlib import Path
import pty
import select
import signal
import socket
import statistics
import struct
import subprocess as sp
import tempfile
import termios
import threading
import time

HEADER = struct.Struct(">BQI")
INPUT, APPLIED = 2, 19


def controlling_tty():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class Terminal:
    def __init__(self, cmd, rows=24, cols=80):
        self.master, self.slave = pty.openpty()
        self.attrs = termios.tcgetattr(self.slave)
        self.resize(rows, cols)
        self.proc = sp.Popen(
            cmd, stdin=self.slave, stdout=self.slave, stderr=self.slave,
            preexec_fn=controlling_tty, env={"TERM": "xterm-256color", "PATH": os.environ["PATH"]},
        )
        self.data = b""

    def resize(self, rows, cols):
        size = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, size)

    def send(self, data):
        assert os.write(self.master, data) == len(data)

    def until(self, text, timeout=5):
        limit = time.monotonic() + timeout
        while text not in self.data and time.monotonic() < limit:
            if select.select([self.master], [], [], 0.05)[0]:
                self.data += os.read(self.master, 65536)
                self.data = self.data[-262144:]
            elif self.proc.poll() is not None:
                break
        assert text in self.data, (text, self.proc.poll(), self.data[-256:])
        before, self.data = self.data.split(text, 1)
        return before

    def prompt(self):
        self.until(b"\x1b[?2004htest> ")

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=3)
        try:
            for _ in range(50):
                if self.attrs == termios.tcgetattr(self.slave):
                    return
                time.sleep(0.01)
            raise AssertionError("client left its controlling terminal in raw mode")
        finally:
            os.close(self.slave)
            os.close(self.master)


@contextlib.contextmanager
def worker(exe, days="7"):
    with tempfile.TemporaryDirectory(dir=exe.parent) as tmp:
        folder = Path(tmp)
        login = folder / "login"
        login.write_text("#!/bin/sh\nexport PS1='test> '\nexec /bin/bash --noprofile --norc -i\n")
        login.chmod(0o700)
        env = dict(PATH=os.environ["PATH"], HOME=tmp, TMUX_TMPDIR=tmp, LANG="C.UTF-8",
                   TERM="xterm-256color", SHH_IDLE_DAYS=days,
                   LD_LIBRARY_PATH=os.getenv("LD_LIBRARY_PATH", ""))
        server = sp.Popen([exe, "serve", folder, login], env=env)
        try:
            for _ in range(300):
                if (folder / "socket").exists():
                    break
                assert server.poll() is None
                time.sleep(0.01)
            assert (folder / "socket").is_socket()
            yield folder
            assert server.wait(timeout=5) == 0
        finally:
            if server.poll() is None:
                server.kill()
                server.wait(timeout=3)


def finish(t):
    t.send(b"exit 17\r")
    assert t.proc.wait(timeout=5) == 17


def restoration(exe, local):
    with worker(local) as folder:
        with contextlib.closing(Terminal([exe, "view", folder])) as viewer:
            viewer.until(b"test>")
            assert termios.tcgetattr(viewer.slave)[3] & termios.ICANON == 0
            viewer.send(b"\x03")
            assert viewer.proc.wait(timeout=5) == 0
        for action in ("term", "interrupt", "drop"):
            with contextlib.closing(Terminal([exe, "attach", folder])) as t:
                t.until(b"test>")
                assert termios.tcgetattr(t.slave)[3] & (termios.ICANON | termios.ECHO) == 0
                if action == "term":
                    t.proc.terminate()
                    assert t.proc.wait(timeout=4) == -signal.SIGTERM
                elif action == "interrupt":
                    t.send(b"sh -c 'echo ready''-to-interrupt; exec sleep 60'\r")
                    t.until(b"ready-to-interrupt\r\n")
                    t.send(b"\x03")
                    t.prompt()
                    t.send(b"echo 'after''-interrupt'\r")
                    t.until(b"after-interrupt")
                    # The local tty must stay raw until this attachment ends.
                    assert termios.tcgetattr(t.slave)[3] & termios.ICANON == 0
                    t.proc.kill()
                    t.proc.wait(timeout=4)
                else:
                    sp.run([local, "remove", folder, "fixture"], check=True, timeout=5)
                    assert t.proc.wait(timeout=4) == 255
    print("ok: tty restored after viewer Ctrl-C, SIGTERM, writer Ctrl-C then detach, connection loss")


def disconnected_display(exe, local):
    with worker(local) as folder:
        cmd = ["python3", "-c",
               "import os,signal,sys; signal.signal(signal.SIGHUP, signal.SIG_IGN); os.execv(sys.argv[1], sys.argv[1:])",
               exe, "attach", folder]
        t = Terminal(cmd)
        try:
            t.until(b"test>")
            t.send(b"state=retained; echo $$ > original; seq 1 8000; echo 'data''-ready'\r")
            t.until(b"data-ready\r\n")
            with sp.Popen([exe, "history", folder], stdout=sp.PIPE, stderr=sp.PIPE, pipesize=4096) as history:
                try:
                    assert fcntl.fcntl(history.stdout, fcntl.F_GETPIPE_SZ) == 4096
                    deadline = time.monotonic() + 3
                    while struct.unpack("i", fcntl.ioctl(history.stdout, termios.FIONREAD, b"\0" * 4))[0] == 0:
                        assert history.poll() is None and time.monotonic() < deadline
                        time.sleep(0.01)
                    history.stdout.close()
                    assert history.wait(timeout=3) == 255
                finally:
                    if history.poll() is None:
                        history.kill()
                        history.wait(timeout=3)
            os.close(t.master)
            t.master = -1
            assert t.proc.wait(timeout=3) == 255
        finally:
            if t.proc.poll() is None:
                t.proc.kill()
                t.proc.wait(timeout=3)
            if t.master >= 0:
                os.close(t.master)
            os.close(t.slave)

        with contextlib.closing(Terminal([exe, "attach", folder])) as recovered:
            recovered.until(b"test>")
            recovered.send(b'echo "$$ $state" > reattached; echo "client""-back"\r')
            recovered.until(b"client-back\r\n")
            assert (folder / "reattached").read_text() == (folder / "original").read_text().strip() + " retained\n"
            finish(recovered)
    print("ok: after history reader and local tty loss, the same shell and its state remained")


def typing(t, folder):
    # No key echo: every match must come from the remote reader.
    (folder / "keys.py").write_text(
        "import tty, termios, os\n"
        "saved = termios.tcgetattr(0)\n"
        "tty.setraw(0)\n"
        "try:\n"
        " os.write(1, b'keys-ready')\n"
        " for i in range(20):\n"
        "  key = os.read(0, 1)\n"
        "  os.write(1, b'confirmed:' + key + b'\\r\\n')\n"
        "finally: termios.tcsetattr(0, termios.TCSANOW, saved)\n"
    )
    t.send(b"python3 keys.py\r")
    t.until(b"keys-ready")
    elapsed = []
    for k in b"abcdefghijklmnopqrst":
        key = bytes([k])
        start = time.monotonic_ns()
        t.send(key)
        t.until(b"confirmed:" + key + b"\r\n", timeout=10)
        elapsed.append((time.monotonic_ns() - start) / 1e6)
    elapsed.sort()
    print(f"loopback only: 20 keys, confirmed ms median {statistics.median(elapsed):.2f}, "
          f"p95 {elapsed[18]:.2f}, max {elapsed[-1]:.2f}")
    t.prompt()


def apps(exe, local):
    with worker(local) as folder, contextlib.closing(Terminal([exe, "attach", folder])) as t:
        t.until(b"test>")
        t.send(b"stty size; test -t 0 && test -t 1 && echo 'ok''tty'\r")
        t.until(b"24 80\r\noktty")
        t.prompt()
        t.resize(32, 98)
        time.sleep(0.2)
        t.send(b"stty size\r")
        t.until(b"32 98")
        t.prompt()
        typing(t, folder)

        t.send(b"read -rs -p 'enter:' pw; echo; test ${#pw} = 12 && echo 'hidden''ok'\r")
        t.until(b"\x1b[?2004l\renter:")
        t.send(b"not-a-secret\r")
        assert b"not-a-secret" not in t.until(b"hiddenok")
        t.prompt()

        text = "こんにちは café".encode()
        t.send(b"vim.tiny -Nu NONE -n -i NONE text\r")
        t.until(b"New")
        time.sleep(0.3)
        t.send(b"i" + text + b"\x1b")
        time.sleep(0.1)
        t.send(b":wq\r")
        t.prompt()
        assert (folder / "text").read_bytes() == text + b"\n"

        packet = b"\x1b[200~" + text + b"\x1b[201~\x1b[<0;7;9M"
        (folder / "raw.py").write_text(
            "import tty, termios, sys\n"
            "old = termios.tcgetattr(0)\n"
            "tty.setraw(0)\n"
            "print('\\x1b[?2004h\\x1b[?1002h\\x1b[?1006hraw-ready', flush=True)\n"
            f"open('packet','wb').write(sys.stdin.buffer.read({len(packet)}))\n"
            "termios.tcsetattr(0, termios.TCSANOW, old)\n"
            "print('\\x1b[?1002l\\x1b[?1006l')\n"
        )
        t.send(b"python3 raw.py\r")
        t.until(b"\x1b[?1006hraw-ready")
        t.send(packet)
        t.prompt()
        assert (folder / "packet").read_bytes() == packet

        t.send(b"seq 1 200 | less\r")
        t.until(b"25\r")
        t.send(b"G")
        t.until(b"200")
        t.send(b"q")
        t.prompt()
        t.send(b"htop -p $$\r")
        t.until(b"Help")
        t.send(b"q")
        t.prompt()
        t.send(b"tmux -f /dev/null -L private new-session 'echo inside-mux; read x'\r")
        t.until(b"\x1b[?2004l")
        t.until(b"inside-mux")
        t.send(b"\r")
        t.prompt()
        t.send(b"sh -c 'printf \"%s%s\\n\" ready -child; exec sleep 60'\r")
        t.until(b"ready-child\r\n")
        t.send(b"\x03")
        t.prompt()

        transcript = sp.check_output([exe, "history", folder], timeout=5)
        assert b"not-a-secret" not in transcript and b"hiddenok" in transcript
        finish(t)
    print("ok: resize, no-echo, Vim, paste, mouse, less, htop, tmux, interrupt, exit")


def lifecycle(exe, local):
    with worker(local, "never") as folder, contextlib.ExitStack() as stack:
        def attach(*args):
            return stack.enter_context(contextlib.closing(Terminal([exe, "attach", folder], *args)))

        def status():
            return sp.check_output([local, "list", folder], timeout=3)

        with contextlib.closing(Terminal([exe, "attach", folder])) as first:
            first.until(b"test>")
            first.send(b"v=$$; echo $v > pid; sleep 90 & sleep 91 & "
                       b"until grep -qx sleep /proc/$!/comm; do :; done; kill -STOP $!; echo 'go''-now'\r")
            first.until(b"go-now")
            assert b"attached" in status()
        line = status()
        assert b"detached" in line and b"no idle expiry" in line and line.count(b"sleep") == 2, line
        pid = (folder / "pid").read_bytes().strip()
        assert pid.isdigit() and int(pid) > 0
        current = attach()
        current.until(b"go-now")
        current.send(b"echo check-$v-$$\r")
        current.until(b"check-" + pid + b"-" + pid)

        viewer = stack.enter_context(contextlib.closing(Terminal([exe, "view", folder], 30, 90)))
        viewer.until(b"go-now")
        viewer.send(b"echo bad > marker\r")
        viewer.resize(38, 88)
        current.send(b"stty size; echo 'owner''-only'\r")
        assert b"24 80" in current.until(b"owner-only")
        viewer.until(b"owner-only")
        assert not (folder / "marker").exists()

        other = stack.enter_context(contextlib.closing(Terminal([exe, "take", folder], 27, 100)))
        other.until(b"owner-only")
        assert current.proc.wait(timeout=4) == 255
        other.send(b"stty size; echo 'new''-writer'\r")
        assert b"27 100" in other.until(b"new-writer")
        sp.run([local, "remove", folder, "viewer"], check=True, timeout=4)
        assert viewer.proc.wait(timeout=4) == 255
        other.send(b"echo 'still''-live'\r")
        other.until(b"still-live")
        sp.run([local, "remove", folder, "fixture"], check=True, timeout=5)
        assert other.proc.wait(timeout=4) == 255
    print("ok: same PID after SIGKILL, job listing, viewer, takeover, revocation")


def editor(exe, local):
    with worker(local) as folder:
        with contextlib.closing(Terminal([exe, "attach", folder])) as t:
            t.until(b"test>")
            t.send(b"vim.tiny -Nu NONE -n -i NONE draft\r")
            t.until(b"New")
            time.sleep(0.3)
            t.send(b"iunsaved changes")
            t.until(b"unsaved changes")
        with contextlib.closing(Terminal([exe, "attach", folder])) as t:
            t.until(b"\x1b[?1049h")
            t.until(b"unsaved changes")
            t.send(b" kept\x1b")
            time.sleep(0.1)
            t.send(b":wq\r")
            t.prompt()
            assert (folder / "draft").read_bytes() == b"unsaved changes kept\n"
            finish(t)
    print("ok: Vim kept the alternate screen and unsaved edit across reconnect")


def counter(exe, local):
    with worker(local) as folder:
        (folder / "counter.py").write_text(
            "import os,time\n"
            "for i in range(10):\n"
            " print(f'tick {os.getpid()}:{i}', flush=True)\n"
            " time.sleep(.1)\n"
        )
        with contextlib.closing(Terminal([exe, "attach", folder])) as t:
            t.until(b"test>")
            t.send(b"python3 counter.py\r")
            t.until(b"tick ")
            pid = t.until(b":0\r\n")
            assert pid.isdigit()
        time.sleep(1.2)
        with contextlib.closing(Terminal([exe, "attach", folder])) as t:
            t.until(b"tick " + pid + b":9")
            log = sp.check_output([exe, "history", folder], timeout=4)
            expected = b"".join(b"tick " + pid + f":{n}\r\n".encode() for n in range(10))
            assert expected in log
            finish(t)
    print("ok: detached counter advanced, screen and transcript agree")


class Bridge:
    """Cut the private relay after an exact byte of an input or its receipt."""

    def __init__(self, src, dst):
        self.target = str(dst / "socket")
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(src / "socket"))
        (src / "socket").chmod(0o600)
        self.server.listen()
        self.plan = None
        self.cuts = 0
        self.allow = threading.Event()
        self.allow.set()
        self.cut = threading.Event()

    def serve(self, count):
        for _ in range(count + 1):
            client, _ = self.server.accept()
            with client, socket.socket(socket.AF_UNIX) as upstream:
                assert self.allow.wait(timeout=5)
                upstream.connect(self.target)
                with contextlib.suppress(ConnectionResetError, BrokenPipeError):
                    self.copy(client, upstream)

    def copy(self, client, upstream):
        buffers = {client: b"", upstream: b""}
        readers = [client, upstream]
        while readers:
            for fd in select.select(readers, [], [])[0]:
                target = upstream if fd == client else client
                data = fd.recv(65536)
                if not data:
                    # The final clean exit is a half-close, not another cut.
                    readers.remove(fd)
                    target.shutdown(socket.SHUT_WR)
                    continue
                buffers[fd] += data
                while len(buffers[fd]) >= HEADER.size:
                    code, _, n = HEADER.unpack_from(buffers[fd])
                    end = HEADER.size + n
                    if len(buffers[fd]) < end:
                        break
                    packet, buffers[fd] = buffers[fd][:end], buffers[fd][end:]
                    if self.plan and self.plan[0] == code:
                        target.sendall(packet[:self.plan[1]])
                        self.plan = None
                        self.cuts += 1
                        self.cut.set()
                        return
                    target.sendall(packet)


def drops(exe, local):
    with worker(local) as folder, tempfile.TemporaryDirectory(dir=exe.parent) as src:
        (folder / "read.py").write_text(
            "import sys\nwith open('seen','wb',buffering=0) as f:\n"
            " print('started')\n for i,line in enumerate(sys.stdin.buffer):\n"
            "  f.write(line)\n  sys.stdout.write(f'receipt: {i}\\n')\n"
        )
        steps = [(INPUT, n) for n in range(23)] + [(APPLIED, n) for n in range(14)]
        proxy = Bridge(Path(src), folder)
        with proxy.server, contextlib.closing(Terminal([exe, "attach", src])) as t:
            thread = threading.Thread(target=proxy.serve, args=(len(steps) + 1,), daemon=True)
            thread.start()
            t.until(b"test>")
            t.send(b"python3 -u read.py\r")
            t.until(b"started")
            expected = b""
            for i, plan in enumerate(steps):
                proxy.plan = plan
                packet = f"count-{i:03d}\r".encode()
                expected += packet.replace(b"\r", b"\n")
                t.send(packet)
                t.until(f"receipt: {i}\r\n".encode())
                assert (folder / "seen").read_bytes() == expected, (i, plan)
                assert proxy.cuts == i + 1
            proxy.cut.clear()
            proxy.allow.clear()
            proxy.plan = (APPLIED, 0)
            t.send(b"outage-start\r")
            assert proxy.cut.wait(timeout=3)
            queued = b"".join(f"offline-{n}\r".encode() for n in range(20))
            t.send(queued)
            proxy.allow.set()
            t.until(f"receipt: {len(steps) + 20}\r\n".encode())
            expected += b"outage-start\n" + queued.replace(b"\r", b"\n")
            assert (folder / "seen").read_bytes() == expected
            t.send(b"\x04")
            t.until(b"test>")
            finish(t)
            thread.join(timeout=3)
            assert not thread.is_alive()
    print(f"ok: {len(steps)} cuts plus queued typing during outage, exact independent input file")


def flood(exe, local):
    with worker(local) as folder, contextlib.closing(Terminal([exe, "attach", folder])) as t:
        t.until(b"test>")
        data = b"abcdefghijklmnopqrstuvwxyz0123456789" + b"." * 63 + b"\n"
        assert len(data) == 100
        (folder / "dump.py").write_text(
            f"import sys\nfor i in range(100): sys.stdout.buffer.write({data!r} * 10000)\n"
        )
        t.send(b"python3 dump.py; echo 'done''-all'\r")
        t.until(b"abcdefghijklmnopqrstuvwxyz")
        t.resize(30, 90)
        t.until(b"done-all", 60)
        t.send(b"yes flood\r")
        t.until(b"flood\r\nflood\r\n")
        t.send(b"\x03")
        t.until(b"test>", 3)
        with tempfile.TemporaryFile(dir=folder) as out:
            result = sp.run([exe, "history", folder], timeout=30, stdout=out, stderr=sp.PIPE)
            assert result.returncode == 0 and not result.stderr
            out.seek(0)
            row = data[:-1] + b"\r\n"
            assert sum(line.endswith(row) for line in out) == 1_000_000
        finish(t)
    print("ok: 100 MB, resize during flood, interrupt, a million transcript rows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--encrypted", type=Path, help="QUIC test client; keep local worker controls")
    parser.add_argument("--flood", action="store_true")
    args = parser.parse_args()
    local = args.fixture.resolve(strict=True)
    binary = args.encrypted.resolve(strict=True) if args.encrypted else local
    apps(binary, local)
    restoration(binary, local)
    disconnected_display(binary, local)
    lifecycle(binary, local)
    editor(binary, local)
    counter(binary, local)
    drops(binary, local)
    if args.flood:
        flood(binary, local)
