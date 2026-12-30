"""Unscored Linux fixture: idle scheduling, first input and resize without typing."""

import argparse
import contextlib
import os
from pathlib import Path
import re
import subprocess as sp
import tempfile
import time

from terminal import Terminal


SCREEN = """\
import os, signal, struct, termios, tty, fcntl
saved = termios.tcgetattr(0)
def size(*_):
    rows, cols, _, _ = struct.unpack('HHHH', fcntl.ioctl(0, termios.TIOCGWINSZ, b'\\0' * 8))
    os.write(1, f'size:{rows}x{cols}\\r\\n'.encode())
signal.signal(signal.SIGWINCH, size)
tty.setraw(0)
try:
    size()
    while True:
        byte = os.read(0, 1)
        if byte == b'q':
            break
        os.write(1, b'key:' + byte + b'\\r\\n')
finally:
    termios.tcsetattr(0, termios.TCSANOW, saved)
"""


def scheduled(pid):
    """CPU time in nanoseconds and times scheduled, summed over live threads."""
    data = [list(map(int, stat.read_text().split())) for stat in Path(
        "/proc", str(pid), "task"
    ).glob("*/schedstat")]
    assert data, pid
    return sum(row[0] for row in data), sum(row[2] for row in data)


def sample(exe, seconds, blocked, trace):
    with tempfile.TemporaryDirectory(dir=exe.parent) as tmp:
        folder = Path(tmp)
        login = folder / "login"
        login.write_text("#!/bin/sh\nexport PS1='test> '\nexec /bin/bash --noprofile --norc -i\n")
        login.chmod(0o700)
        (folder / "screen.py").write_text(SCREEN)
        env = dict(os.environ, HOME=tmp, TERM="xterm-256color")
        worker = sp.Popen([exe, "serve", folder, login], env=env)
        try:
            for _ in range(200):
                if (folder / "socket").is_socket():
                    break
                assert worker.poll() is None
                time.sleep(0.01)
            cmd = [exe, "attach", folder]
            if blocked:
                # The signal mask survives exec. The periodic fallback must
                # still notice resizes even though no wake signal can arrive.
                cmd = ["python3", "-c",
                       "import os,signal,sys;"
                       "signal.pthread_sigmask(signal.SIG_BLOCK,{signal.SIGWINCH});"
                       "os.execv(sys.argv[1],sys.argv[1:])", *cmd]
            tracefile = folder / "poll.log"
            if trace:
                cmd = ["strace", "-qq", "-f", "-ttt", "-e", "trace=poll,ppoll",
                       "-o", str(tracefile), *cmd]
            with contextlib.closing(Terminal(cmd)) as term:
                term.until(b"test>")
                term.send(b"python3 screen.py\r")
                term.until(b"size:24x80\r\n")
                time.sleep(0.15)
                roles = {"client": term.proc.pid, "worker": worker.pid}
                start = {} if trace else {role: scheduled(pid) for role, pid in roles.items()}
                trace_start = time.time()
                time.sleep(seconds)
                trace_end = time.time()
                end = {} if trace else {role: scheduled(pid) for role, pid in roles.items()}
                t0 = time.monotonic_ns()
                term.send(b"x")
                term.until(b"key:x\r\n")
                delay = (time.monotonic_ns() - t0) / 1e6
                for rows, cols in [(31, 93), (27, 70), (24, 80)]:
                    term.resize(rows, cols)
                    term.until(f"size:{rows}x{cols}\r\n".encode())
                term.send(b"q")
                term.until(b"test>")
                term.send(b"exit 17\r")
                assert term.proc.wait(timeout=4) == 17
            assert worker.wait(timeout=4) == 0
            if trace:
                timeouts = []
                for entry in tracefile.read_text().splitlines():
                    match = re.match(r"\d+\s+(\d+\.\d+)\s+.*poll.* = 0 \(Timeout\)", entry)
                    if match and trace_start < float(match[1]) < trace_end:
                        timeouts.append(entry)
                print(f"idle {seconds}s: {len(timeouts)} expired client polls; three keyless resizes", flush=True)
                return len(timeouts)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=4)
    stats = {r: {"cpu_ms": round((end[r][0] - start[r][0]) / 1e6, 3),
                 "scheduled": end[r][1] - start[r][1]} for r in roles}
    print(f"idle {seconds}s: {stats}; first exact input {delay:.3f} ms; three keyless resizes", flush=True)
    return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--blocked", action="store_true")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--event-driven", action="store_true")
    args = parser.parse_args()
    for _ in range(args.rounds):
        timeouts = sample(args.fixture.resolve(strict=True), args.seconds, args.blocked,
                          args.trace or args.event_driven)
        if args.event_driven:
            assert timeouts == 0, timeouts
