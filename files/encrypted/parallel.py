"""Two independent authenticated loopback connections in one process, per case."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import tempfile


def marker(name):
    return Path("host") / (".shh-part-" + hashlib.sha256(name.encode()).hexdigest())


exe = Path(sys.argv[1]).resolve(strict=True)
for mode in ("keep", "cancel", "revoke"):
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
        root = Path(temp)
        host = root / "host"
        host.mkdir()
        one, two = os.urandom((18 << 20) + 71), os.urandom((19 << 20) + 57)
        (root / "one").write_bytes(one)
        (root / "two").write_bytes(two)
        first = host / "first"
        second = host / "second"
        first.write_bytes(b"old complete file")
        part = marker("first")
        other = marker("second")
        p = subprocess.run([exe, "parallel", mode, part, other],
                           cwd=root, env={**os.environ, "BLOOD_THREADS": "12"},
                           capture_output=True, timeout=50)
        print(mode, p.returncode, p.stderr.decode().strip(), flush=True)
        assert not p.stdout
        assert second.read_bytes() == two and not (root / other).exists()
        if mode == "keep":
            assert p.returncode == 0 and b"first=0 second=0" in p.stderr
            assert first.read_bytes() == one and not (root / part).exists()
            continue
        assert p.returncode == 255 and b"first=255 second=0" in p.stderr
        assert first.read_bytes() == b"old complete file"
        staged = (root / part).read_bytes()
        if mode == "cancel":
            assert b"cancelled" in p.stderr and 0 < len(staged) < len(one)
            assert staged == one[:len(staged)]
            subprocess.run([exe, "one", "box:first"], cwd=root, check=True, timeout=30)
            assert first.read_bytes() == one and not (root / part).exists()
        else:
            assert b"grant removed before rename" in p.stderr and staged == one
            assert "user.shh.partial" not in os.listxattr(root / part)
print("verified concurrent copies, cancellation and final grant removal")
