"""Verify clean FIN, a missing FIN after the last result, and a short payload."""
from pathlib import Path
import subprocess
import sys
import tempfile

exe = Path(sys.argv[1]).resolve(strict=True)
with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
    root = Path(temp)
    (root / "empty").touch()
    (root / "host").mkdir()
    upload = root / "host" / "empty"
    old = root / "download"
    for kind in ("exec", "upload", "download"):
        for clean in (True, False):
            old.write_bytes(b"old")
            upload.write_bytes(b"old")
            mode = kind + (":clean" if clean else ":reset")
            p = subprocess.run([exe, "endings", mode], cwd=root, input=b"",
                               capture_output=True, timeout=30)
            print(mode, p.returncode, p.stderr.decode().strip(), flush=True)
            assert p.returncode == (0 if clean else 255)
            assert (b"client=0\n" if clean else b"client=255\n") in p.stderr
            assert upload.read_bytes() == (b"" if kind == "upload" else b"old")
            assert old.read_bytes() == (b"" if kind == "download" else b"old")
            if not clean:
                assert b"worker=true" in p.stderr
    old.write_bytes(b"old complete file")
    p = subprocess.run([exe, "endings", "short"], cwd=root, input=b"",
                       capture_output=True, timeout=30)
    assert p.returncode == 255 and b"client=255" in p.stderr
    assert old.read_bytes() == b"old complete file"
print("verified both FINs and rejection of an incomplete file")
