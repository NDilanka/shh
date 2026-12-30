"""Linux download contention, using an ordinary-user socketpair fixture."""
import hashlib
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile
import time

if os.geteuid() == 0:
    sys.exit("run as an ordinary account")

exe = Path(sys.argv[1]).resolve(strict=True)
expected = b"Another copy to this file is still running on this machine. This attempt changed nothing."
with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
    root = Path(temp)
    (root / "host").mkdir()
    source = root / "host" / "data"
    with source.open("wb") as stream:
        for _ in range(128):
            stream.write(os.urandom(1 << 20))
    dst = root / "output"
    anchor = root / (".shh-part-" + hashlib.sha256(dst.name.encode()).hexdigest())
    cmd = [exe, "box:data", dst.name]
    for mode in ("running", "stalled", "killed"):
        dst.write_bytes(b"old")
        before = dst.stat()
        first = sp.Popen(cmd, cwd=root, stdout=sp.DEVNULL, stderr=sp.PIPE, start_new_session=True)
        try:
            limit = time.monotonic() + 10
            while not (stages := [p for p in root.glob(anchor.name + "-*") if p.stat().st_size >= 262144]):
                assert first.poll() is None and time.monotonic() < limit
                time.sleep(.001)
            stage, = stages
            lock_inode = anchor.stat().st_ino
            if mode == "killed":
                first.kill()
                assert first.wait(timeout=3) == -signal.SIGKILL
            elif mode == "stalled":
                first.send_signal(signal.SIGSTOP)
                assert os.WIFSTOPPED(os.waitpid(first.pid, os.WUNTRACED)[1])
            snapshot = stage.stat()
            assert 0 < snapshot.st_size < source.stat().st_size
            second = sp.run(cmd, cwd=root, capture_output=True, timeout=30)
            assert not second.stdout
            if mode != "killed":
                assert second.returncode == 255 and second.stderr == b"shh cp: " + expected + b"\n", second.stderr
                assert first.poll() is None and dst.read_bytes() == b"old"
                assert (dst.stat().st_ino, dst.stat().st_ctime_ns) == (before.st_ino, before.st_ctime_ns)
                assert stage.stat().st_ino == snapshot.st_ino
                if mode == "stalled":
                    assert stage.stat().st_ctime_ns == snapshot.st_ctime_ns
                    first.send_signal(signal.SIGCONT)
                else:
                    assert stage.stat().st_size > snapshot.st_size
                assert first.wait(timeout=30) == 0
            else:
                assert second.returncode == 0, second.stderr
            assert anchor.stat().st_ino == lock_inode and not stage.exists() and dst.read_bytes() == source.read_bytes()
            print(mode, "second exit", second.returncode, "exact bytes")
        finally:
            if first.poll() is None:
                os.killpg(first.pid, signal.SIGKILL)
                first.wait()
            first.stderr.close()
