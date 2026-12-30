"""Lifecycle checks for term-local. No network, persistent home or daemon."""

import argparse
import contextlib
import errno
import fcntl
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import tempfile
import time
import zlib

from terminal import Terminal


def wait(fn):
    deadline = time.monotonic() + 4
    while not fn():
        assert time.monotonic() < deadline, "condition not observed"
        time.sleep(0.02)


def call(action, folder, *args):
    return sp.run([exe, action, folder, *args], stdout=sp.PIPE, timeout=5)


def stopped(folder, *args):
    result = call("stopped", folder, *args)
    assert result.returncode in (0, 1)
    return result.returncode == 0


def login(folder, body):
    script = folder / "login"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o700)
    return [exe, "serve", folder, script]


@contextlib.contextmanager
def session(folder, body="export PS1='test> '\nexec /bin/bash --noprofile --norc -i", trace=False):
    cmd = login(folder, body)
    if trace:
        cmd = ["strace", "-qq", "-ff", "-ttt", "-e", "trace=execve,poll", "-o", str(folder / "trace"), *cmd]
    env = {"HOME": str(folder), "PATH": os.environ["PATH"], "TERM": "xterm-256color"}
    p = sp.Popen(cmd, env=env)
    try:
        wait(lambda: (folder / "socket").is_socket() or p.poll() is not None)
        assert p.poll() is None
        with contextlib.closing(Terminal([exe, "attach", folder])) as t:
            t.until(b"test>")
            assert not stopped(folder)
            yield p, t
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=3)


def check_receipt(folder):
    marker = folder / "socket.stopped"
    assert not (folder / "socket").exists()
    assert marker.stat().st_mode & 0o777 == 0o600
    assert (folder / "socket.launch").stat().st_mode & 0o777 == 0o600
    assert stopped(folder)
    assert not stopped(folder, "different")
    assert call("remove", folder, "fixture").returncode == 0


def normal(folder, code):
    with session(folder) as (p, t):
        t.send(f"exit {code}\r".encode())
        assert t.proc.wait(timeout=4) == code
        assert p.wait(timeout=4) == 0
    check_receipt(folder)


def records(folder):
    marker = folder / "socket.stopped"
    launch = folder / "socket.launch"
    old = marker.read_bytes()
    receipt = launch.read_bytes()
    assert sp.run(login(folder, "exit 0"), timeout=4).returncode == 255
    assert marker.read_bytes() == old
    for damaged in (old[:1], old[:-1], old + b"extra", b"stopped\n", b"\xff"):
        marker.write_bytes(damaged)
        assert not stopped(folder)
    marker.write_bytes(old)
    for damaged in (receipt[:-1], receipt + b"extra", b"\xff"):
        launch.write_bytes(damaged)
        assert not stopped(folder)
    launch.write_bytes(receipt)
    renamed = folder.with_name("relocated")
    folder.rename(renamed)
    assert not stopped(renamed)
    renamed.rename(folder)
    folder.chmod(0o750)
    assert not stopped(folder)
    folder.chmod(0o700)
    marker.chmod(0o644)
    assert not stopped(folder)
    marker.chmod(0o600)
    backup = folder / "saved"
    marker.rename(backup)
    marker.symlink_to(backup)
    assert not stopped(folder)
    marker.unlink()
    os.link(backup, marker)
    assert not stopped(folder)
    marker.unlink()
    # A syntactically valid different boot ID is not a retirement event.
    lines = receipt.splitlines(keepends=True)
    lines[0] = b"00000000-0000-4000-8000-000000000001\n"
    body = b"".join(lines[:-1])
    launch.write_bytes(body + f"{zlib.crc32(body)}\n".encode())
    assert not stopped(folder)
    backup.rename(marker)
    assert not stopped(folder)
    launch.write_bytes(receipt)
    assert stopped(folder)
    call("forget", folder, "different")
    assert stopped(folder)
    call("forget", folder)
    assert not marker.exists() and not launch.exists()
    # Even recreating the same test handle must mint a different nonce.
    normal(folder, 17)
    assert receipt != launch.read_bytes()
    marker.write_bytes(old)
    assert not stopped(folder)


def forced(folder):
    with session(folder) as (p, t):
        t.send(b"sleep 60 & sleep 60 & kill -STOP $!; echo 'job''-ready'\r")
        t.until(b"job-ready")
        assert call("remove", folder, "fixture").returncode == 0
        assert p.wait(timeout=4) == 0
    check_receipt(folder)


def escaped(folder, force, keep_tty=False, trace=False):
    script = folder / "descendant.py"
    script.write_text(
        "import fcntl, os, time\n"
        "if os.fork(): os._exit(0)\n"
        "os.setsid()\n"
        "if os.fork(): os._exit(0)\n"
        "with open('lease','w') as f:\n"
        " fcntl.flock(f,fcntl.LOCK_EX)\n"
        " open('ready','w').close()\n"
        " until=time.monotonic()+15\n"
        " while not os.path.exists('end') and time.monotonic()<until: time.sleep(.02)\n"
    )
    sample = None
    with session(folder, trace=trace) as (p, t):
        t.send(b"python3 descendant.py\r" if keep_tty else
               b"nohup python3 descendant.py </dev/null >/dev/null 2>&1\r")
        wait(lambda: (folder / "ready").exists())
        t.send(b"exit 0\r")
        if not keep_tty:
            assert t.proc.wait(timeout=4) == 0
        try:
            assert p.poll() is None
            assert not stopped(folder)
            wait(lambda: b"jobs still running" in call("list", folder).stdout)
            if trace:
                sample = idle_window(folder, p)
            with (folder / "lease").open("a") as lease:
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    raise AssertionError("surviving job lost its lease")
            if force:
                assert call("remove", folder, "fixture").returncode == 0
            else:
                (folder / "end").touch()
                if keep_tty:
                    assert t.proc.wait(timeout=4) == 0
            assert p.wait(timeout=4) == 0
        finally:
            (folder / "end").touch()
    with (folder / "lease").open("a") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    check_receipt(folder)
    return sample


def release_fifo(path):
    deadline = time.monotonic() + 4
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


def idle_window(folder, worker):
    assert worker.poll() is None and not stopped(folder)
    start = time.time()
    time.sleep(1)
    end = time.time()
    assert worker.poll() is None and not stopped(folder)
    return start, end


def after_pty_eof(folder):
    os.mkfifo(folder / "close-tty")
    os.mkfifo(folder / "exit-leader")
    (folder / "leader.py").write_text(
        "import os\n"
        "os.write(1, b'test> ')\n"
        "with open('close-tty') as gate: gate.readline()\n"
        "for fd in (0, 1, 2): os.close(fd)\n"
        "open('pty-closed', 'w').close()\n"
        "with open('exit-leader') as gate: gate.readline()\n"
        "raise SystemExit(17)\n"
    )
    with session(folder, "exec python3 leader.py", trace=True) as (p, t):
        release_fifo(folder / "close-tty")
        wait(lambda: (folder / "pty-closed").exists())
        window = idle_window(folder, p)
        assert t.proc.poll() is None
        release_fifo(folder / "exit-leader")
        assert t.proc.wait(timeout=4) == 17
        assert p.wait(timeout=4) == 0
    check_receipt(folder)
    return window


def expired_polls(folder, window):
    start, end = window
    count = None
    for path in folder.glob("trace.*"):
        log = path.read_text()
        if '"serve"' in log:
            assert count is None
            count = sum(start < float(ts) < end for ts in re.findall(
                r"^(\d+\.\d+)\s+poll\(.*, [1-9]\d*\) += 0 \(Timeout\)$", log, re.M
            ))
    assert count is not None
    return count


def killed(folder):
    with session(folder) as (p, t):
        p.kill()
        assert p.wait(timeout=3) == -signal.SIGKILL
    assert not stopped(folder)
    assert call("remove", folder, "fixture").returncode == 255
    (folder / "socket").unlink()
    assert not stopped(folder)
    assert call("remove", folder, "fixture").returncode == 255


def independent(folder, failed):
    with session(folder) as (p, t):
        t.send(b"saved=$$; echo 'saved''-pid'\r")
        t.until(b"saved-pid")
        killed(failed)
        t.send(b"test $saved = $$ && echo 'un''affected'\r")
        t.until(b"unaffected")
        t.send(b"exit 0\r")
        assert t.proc.wait(timeout=4) == 0 and p.wait(timeout=4) == 0
    check_receipt(folder)
    assert not stopped(failed)


def racing(folder):
    with session(folder) as (p, t):
        t.send(b"exit 0\r")
        first = call("remove", folder, "fixture")
        if first.returncode == 0:
            assert stopped(folder)
        else:
            assert first.returncode == 255
        assert p.wait(timeout=4) == 0
    check_receipt(folder)


def failed_start(folder):
    launcher = folder / "launcher"
    os.link(exe, launcher)
    worker = folder / "shh-term-worker"
    worker.write_text("#!/bin/sh\necho $$ > \"$2.pid\"\nprintf 'bad!!'\n")
    worker.chmod(0o700)
    trace = folder / "events"
    command = ["strace", "-qq", "-e", "trace=wait4,pipe2", "-o", str(trace)]
    result = sp.run(command + [launcher, "launch", folder], timeout=6)
    assert result.returncode == 255 and not stopped(folder)
    pid = int((folder / "socket.pid").read_text())
    assert re.search(rf"wait4\({pid}, .* = {pid}$", trace.read_text(), re.MULTILINE)
    other = folder / "einval"
    other.mkdir(mode=0o700)
    result = sp.run(command + ["-e", "inject=pipe2:error=EINVAL:when=1",
                              launcher, "launch", other], timeout=6)
    assert result.returncode == 255 and "EINVAL" in trace.read_text()
    assert (other / "socket.launch").is_file() and not stopped(other)
    assert not (other / "socket.pid").exists()
    print("ok: failed handshake reaped exact PID; EINVAL inside spawn remained uncertain")


def fault_matrix(folder):
    # Derive call numbers from the actual executable rather than assuming
    # a loader or compiler version has a particular open/write sequence.
    trace = folder / "events"
    def execute(attempt, fault=None):
        attempt.mkdir(mode=0o700)
        command = ["strace", "-qq", "-e", "trace=fsync,openat,write,renameat", "-o", str(trace)]
        if fault:
            name, number = fault
            command += ["-e", f"inject={name}:signal=SIGKILL:when={number}"]
        result = sp.run(command + login(attempt, "exit 0"), timeout=6)
        assert result.returncode == (-signal.SIGKILL if fault else 0)
    execute(folder / "reference")
    counts = {}
    points = []
    recording = False
    for line in trace.read_text().splitlines():
        syscall = line.split("(", 1)[0]
        counts[syscall] = counts.get(syscall, 0) + 1
        if syscall == "openat" and ".tmp" in line:
            recording = True
        if recording:
            points.append((syscall, counts[syscall]))
        if syscall == "fsync" and len(points) in (5, 10, 15):
            recording = False
    assert [s for s, n in points] == ["openat", "write", "fsync", "renameat", "fsync"] * 3
    for i, point in enumerate(points):
        attempt = folder / f"step-{i}"
        execute(attempt, point)
        published = (attempt / "socket.stopped").is_file()
        assert stopped(attempt) == published, point
        if i < 13:
            assert not published
        if i == 14:
            assert published
    print("ok: 15 real SIGKILL points across launch, control metadata and stopped receipt")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--faults", action="store_true")
    parser.add_argument("--child-trace", choices=("baseline", "readiness"))
    args = parser.parse_args()
    exe = args.fixture.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=exe.parent) as tmp:
        base = Path(tmp)
        def new(name):
            path = base / name
            path.mkdir(mode=0o700)
            return path
        if args.child_trace:
            eof, residual = new("eof"), new("residual")
            leader_polls = expired_polls(eof, after_pty_eof(eof))
            residual_polls = expired_polls(residual, escaped(residual, False, trace=True))
            if args.child_trace == "baseline":
                assert leader_polls >= 30 and residual_polls >= 3, (leader_polls, residual_polls)
            else:
                assert leader_polls == residual_polls == 0, (leader_polls, residual_polls)
            print(f"idle 1s: after PTY EOF {leader_polls}, residual jobs {residual_polls} expired polls; both receipts verified")
            raise SystemExit(0)
        clean = new("clean")
        assert call("invalid", clean).returncode == 2 and not list(clean.iterdir())
        normal(clean, 0)
        records(clean)
        print("ok: exits 0/17, stale, malformed, missing, symlink, hardlink, mode, boot change, forget")
        forced(new("forced"))
        independent(new("other"), new("killed"))
        print("ok: owner revoke acknowledged; worker SIGKILL unknown; independent shell unaffected")
        escaped(new("natural"), False)
        escaped(new("removed"), True)
        escaped(new("held"), False, keep_tty=True)
        print("ok: nohup + setsid + double fork, natural exit, held PTY and forced removal")
        for i in range(10):
            racing(new(f"race-{i}"))
        print("ok: 10 exit/revoke races")
        if args.faults:
            failed_start(new("failed"))
            fault_matrix(new("crashes"))
