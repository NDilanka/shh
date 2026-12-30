"""Black-box checks for shh cp --check over the authenticated trial, not a login."""
from pathlib import Path
import os
import select
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time

exe = Path(sys.argv[1]).resolve(strict=True)
match = b"content matches now\n"
differ = b"content differs now\n"
denied = b"no permission for a read-only comparison\n"
unknown = b"inconclusive:"
checks = 0


def run(*words, code=0):
    p = sp.run([exe, *words], stdin=sp.DEVNULL, capture_output=True, timeout=25)
    assert p.returncode == code, (words, p.returncode, p.stdout, p.stderr)
    return p.stdout


def probe(src, dst, expected=match, mode=None):
    global checks
    prefix = ("fixture-check", mode) if mode else ("cp", "--check")
    code = 0 if expected == match else 1 if expected == differ else 255
    text = run(*prefix, src, dst, code=code)
    assert text.startswith(expected) and b"succeeded" not in text, (prefix, text)
    checks += 1


def snapshot(*paths):
    result = []
    for path in paths:
        s = path.lstat()
        result.append((s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_atime_ns,
                       s.st_mtime_ns, s.st_ctime_ns, os.listxattr(path)))
    return result


def bytes_sent():
    rows = Path("/proc/self/net/dev").read_text().splitlines()
    return int(next(row.split(":")[1].split()[8] for row in rows if row.strip().startswith("lo:")))


def late_close():
    for payload in (b"", b"abc"):
        for direction in ("upload", "download"):
            source = Path("empty" if direction == "upload" else "host/empty")
            target = Path("host/empty" if direction == "upload" else "download")
            source.write_bytes(payload)
            target.write_bytes(b"old complete file")
            mode = direction + (":data" if payload else "") + ":reset"
            run("endings", mode, code=255)
            assert target.read_bytes() == payload
            pair = ("empty", "box:empty") if direction == "upload" else ("box:empty", "download")
            before = snapshot(source, target)
            probe(*pair)
            assert before == snapshot(source, target)
            target.write_bytes(payload + b"more")
            probe(*pair, differ)
            target.write_bytes(b"xyz" if payload else b"old")
            probe(*pair, differ)
    print("verified installed empty and nonempty files despite reset in both directions")


def changed_during_check(src, dst, path, result, replace):
    # A one-block file pauses the host's final grant check after both scans.
    p = sp.Popen([exe, "fixture-check", "pause", src, dst], stdin=sp.PIPE,
                 stdout=sp.PIPE, stderr=sp.PIPE)
    try:
        assert select.select([p.stderr], [], [], 10)[0]
        assert p.stderr.readline() == b"fixture: checking\n"
        if path.is_dir():
            path.rename("previous-root")
            shutil.copytree("previous-root", path)
        elif replace:
            other = path.with_suffix(".new")
            other.write_bytes(path.read_bytes())
            os.replace(other, path)
        else:
            path.write_bytes(b"changed")
        out, err = p.communicate(b"x", timeout=15)
        assert p.returncode == 255 and out.startswith(result), (out, err)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def interrupted(up):
    left = Path("upload-source" if up else "host/download-source")
    right = Path("host/upload-target" if up else "download-target")
    args = ("upload-source", "box:upload-target") if up else ("box:download-source", "download-target")
    left.write_bytes(os.urandom(16 << 20))
    right.write_bytes(b"previous")
    p = sp.Popen([exe, *args])
    try:
        deadline = time.monotonic() + 15
        while p.poll() is None and time.monotonic() < deadline:
            if any(f.stat().st_size >= (1 << 20) for f in right.parent.glob(".shh-part-*")):
                p.kill()
                break
        assert p.wait(timeout=3) < 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert right.read_bytes() == b"previous"
    marker, = [part for part in right.parent.glob(".shh-part-*") if part.stat().st_size > 0]
    before = snapshot(marker, left, right)
    probe(*args, differ)
    assert snapshot(marker, left, right) == before
    left.write_bytes(b"previous")
    probe(*args, b"source changed")
    assert snapshot(marker, right) == [before[0], before[2]]
    marker.unlink()


def exercise():
    a, b = Path("a"), Path("host/b")
    Path("other").mkdir()
    Path("other/b").write_bytes(b"same")
    a.write_bytes(b"same")
    b.write_bytes(b"same")
    for mode in ("roots", "write", "read"):
        probe("a", "box:b", denied, mode)
        probe("a", "box:absent", denied, mode)
    probe("box:b", "a", denied, "write")
    probe("box:b", "a", match, "read")
    b.write_bytes(b"different")
    probe("a", "box:b", denied, "roots")
    probe("a", "box:b", differ)
    probe("a", "box:b", b"peer unreachable", "drop")
    probe("a", "box:absent", unknown)
    for path in (a, b):
        path.chmod(0)
        try:
            probe("a", "box:b", denied)
            probe("box:b", "a", denied)
        finally:
            path.chmod(0o600)
    a.write_bytes(b"")
    b.write_bytes(b"")
    probe("a", "box:b", match, "known")
    for mode in ("short-reply", "no-fin"):
        probe("a", "box:b", unknown, mode)
    for up in (True, False):
        src, dst = ("a", "box:b") if up else ("box:b", "a")
        for path in (a, b):
            a.write_bytes(b"same")
            b.write_bytes(b"same")
            probe(src, dst, denied, "revoke")
            result = b"source changed" if (path == a) == up else b"destination changed"
            changed_during_check(src, dst, path, result, True)
            changed_during_check(src, dst, path, result, False)
    a.write_bytes(b"same")
    b.write_bytes(b"same")
    changed_during_check("a", "box:b", Path("host"), b"destination changed", True)
    print("verified grant scope, lost rights, missing replies and nine live changes")
    raw = os.fsdecode(b"name-\xff")
    (Path("host") / raw).write_bytes(b"raw")
    Path(raw).write_bytes(b"raw")
    probe(raw, "box:")
    probe("box:" + raw, ".")
    Path("host/redirect").symlink_to("../a")
    probe("a", "box:redirect", unknown)
    os.mkfifo("host/special")
    probe("a", "box:special", unknown)
    with b.open("wb") as f:
        f.truncate((16 << 30) + 1)
    probe("a", "box:b", unknown)
    a.write_bytes(os.urandom(8 << 20))
    b.write_bytes(a.read_bytes())
    for path in (a, b):
        os.utime(path, ns=(1, path.stat().st_mtime_ns))
    for pair in [("a", "box:b"), ("box:b", "a")]:
        state = snapshot(a, b)
        before = bytes_sent()
        probe(*pair)
        count = bytes_sent() - before
        assert snapshot(a, b) == state
        assert 0 < count < 65536, count
        print("8 MiB comparison, total loopback bytes:", count)
    stamp = b.stat().st_mtime_ns
    with b.open("r+b") as f:
        value = f.read(1)[0]
        f.seek(0)
        f.write(bytes([value ^ 1]))
    os.utime(b, ns=(stamp, stamp))
    probe("a", "box:b", differ)
    b.write_bytes(b"short")
    probe("a", "box:b", differ)
    for up in (True, False):
        interrupted(up)
    print("verified bounded digest exchange, same-size corruption and prior partial evidence")


if os.geteuid() == 0 or socket.if_nameindex() != [(1, "lo")]:
    raise SystemExit("use loopback.py as an ordinary account")
with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
    os.chdir(temp)
    Path("host").mkdir()
    late_close()
    exercise()
print("passed", checks, "read-only comparisons")
