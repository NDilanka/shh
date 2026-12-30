"""Black-box checks for the local socketpair fixture. Run unprivileged on Linux."""
import argparse
import filecmp
import hashlib
import os
from pathlib import Path
import random
import re
import signal
import stat
import subprocess as sp
import sys
import tempfile
import time

parser = argparse.ArgumentParser()
parser.add_argument("fixture", type=Path)
parser.add_argument("--files", type=int, default=128)
parser.add_argument("--mib", type=int, default=32)
parser.add_argument("--cuts", type=int, default=3)
parser.add_argument("--disk", action="store_true")
args = parser.parse_args()
binary = args.fixture.resolve()


def copy(*paths, ok=True, timeout=30):
    p = sp.run([binary, *paths], capture_output=True, timeout=timeout)
    if ok:
        assert p.returncode == 0, (paths, p.returncode, p.stderr)
    else:
        assert p.returncode != 0, paths
    return p.stderr


def compare(src, dst):
    a, b = src.lstat(), dst.lstat()
    assert a.st_mode == b.st_mode, (src, a.st_mode, b.st_mode)
    assert a.st_mtime_ns == b.st_mtime_ns, (src, a.st_mtime_ns, b.st_mtime_ns)
    if src.is_symlink():
        assert os.readlink(src) == os.readlink(dst)
    elif src.is_dir():
        names = set(os.listdir(src))
        extra = set(os.listdir(dst)) - names
        assert names <= set(os.listdir(dst))
        for name in extra:
            path = dst / name
            assert re.fullmatch(r"\.shh-part-[0-9a-f]{64}", name)
            assert path.stat().st_size == 0 and os.getxattr(path, "user.shh.anchor") == b"\x00"
        for child in src.iterdir():
            compare(child, dst / child.name)
    else:
        assert filecmp.cmp(src, dst, shallow=False), src


def folder():
    root = Path("tree")
    root.mkdir()
    (root / "nested").mkdir()
    (root / "nested/empty").touch()
    (root / "link").symlink_to("nested/empty")
    (root / "nested").chmod(0o710)
    for name in [b"raw-\xff", b"\n\t *?\\'\"|:$", b"x" * 255, b"-x"]:
        f = root / os.fsdecode(name)
        f.write_bytes(os.urandom(997))
        f.chmod(0o751)
        os.utime(f, ns=(1700000123000000012, 1700000100000000034))
    with (root / "sparse").open("wb") as f:
        f.seek(16 << 20)
        f.write(b"tail")
    for i in range(args.files):
        (root / str(i)).write_bytes(i.to_bytes(4, "little"))
    started = time.monotonic()
    copy(root, "box:dir", timeout=600)
    print("tree upload", args.files, round(time.monotonic() - started, 3), flush=True)
    copy("box:dir", "download", timeout=600)
    compare(root, Path("host/dir"))
    compare(root, Path("download"))
    assert Path("host/dir/sparse").stat().st_blocks * 512 < (4 << 20)
    copy(root, "box:dir", timeout=600)
    compare(root, Path("host/dir"))
    copy(b"tree/raw-\xff", b"box:nontext-\xfe")
    copy(b"box:nontext-\xfe", b"retrieved-\xf9")
    compare(root / os.fsdecode(b"raw-\xff"), Path(os.fsdecode(b"retrieved-\xf9")))


def safety():
    old = Path("host/good")
    old.write_bytes(b"old")
    f = Path("file")
    f.write_bytes(b"new")
    symlink = Path("host/through")
    symlink.symlink_to("..")
    for name in ["box:../file", "box:/file", "box:through/file", "box:through"]:
        copy(f, name, ok=False)
    assert f.read_bytes() == b"new"
    for target in ["../escape", "/absolute"]:
        link = Path("badlink")
        link.symlink_to(target)
        copy(link, "box:unsafe", ok=False)
        link.unlink()
    os.mkfifo("fifo")
    os.mkfifo("host/fifo")
    copy("fifo", "box:good", ok=False)
    copy("file", "box:fifo", ok=False)
    assert stat.S_ISFIFO(Path("host/fifo").stat().st_mode)
    part = partial(old)
    for create in [lambda: part.symlink_to("good"), lambda: os.link(old, part),
                   lambda: part.write_bytes(b"unrelated")]:
        create()
        copy(f, "box:good", ok=False)
        assert old.read_bytes() == b"old"
        part.unlink()
    Path("host").chmod(0o500)
    try:
        copy("file", "box:good", ok=False)
        assert old.read_bytes() == b"old"
    finally:
        Path("host").chmod(0o700)
    f.chmod(0)
    try:
        copy(f, "box:good", ok=False)
    finally:
        f.chmod(0o600)
    assert old.read_bytes() == b"old"


def partial(dst, download=False):
    legacy = dst.with_name(".shh-part-" + hashlib.sha256(os.fsencode(dst.name)).hexdigest())
    if not download:
        return legacy
    files = list(dst.parent.glob(legacy.name + "-*"))
    assert len(files) <= 1
    return files[0] if files else None


def pause(paths, dst, offset):
    p = sp.Popen([binary, *paths], stderr=sp.PIPE, start_new_session=True)
    deadline = time.monotonic() + 15
    while p.poll() is None and time.monotonic() < deadline:
        part = partial(dst, download=os.fsdecode(paths[0]).startswith("box:"))
        if part is not None and part.exists() and part.stat().st_size >= offset:
            os.killpg(p.pid, signal.SIGSTOP)
            return p
    if p.poll() is None:
        os.killpg(p.pid, signal.SIGKILL)
    raise AssertionError((paths, offset, p.communicate(timeout=10)))


def cuts():
    source = Path("huge")
    with source.open("wb") as f:
        for _ in range(args.mib):
            f.write(os.urandom(1 << 20))
    os.link(source, "host/source")
    size = source.stat().st_size
    rng = random.Random(217)
    for up in (True, False):
        dst = Path("host/d" if up else "d")
        paths = ["huge", "box:d"] if up else ["box:source", "d"]
        for i in range(args.cuts):
            dst.write_bytes(b"old")
            point = size // 2 if i == 0 else rng.randrange(size // 16, size * 7 // 8)
            p = pause(paths, dst, point)
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate(timeout=5)
            assert dst.read_bytes() == b"old"
            marker = partial(dst, download=not up)
            assert point <= marker.stat().st_size <= size
            with marker.open("r+b") as f:
                f.write(b"wrong")
            copy(*paths, timeout=180)
            compare(source, dst)
            assert not marker.exists()
        dst.write_bytes(b"old")
        p = pause(paths, dst, 1)
        try:
            denied = copy(*paths, ok=False)
            if up:
                assert b"Another copy to this file is still open. This attempt changed nothing." in denied, denied
        finally:
            os.killpg(p.pid, signal.SIGCONT)
        assert p.wait(timeout=180) == 0
        compare(source, dst)
        dst.write_bytes(b"old")
        p = pause(paths, dst, 1)
        with source.open("r+b") as f:
            f.write(os.urandom(1))
        os.killpg(p.pid, signal.SIGCONT)
        err = p.communicate(timeout=180)[1]
        assert p.returncode != 0 and dst.read_bytes() == b"old" and b"changed" in err, err
        copy(*paths, ok=False)
        assert dst.read_bytes() == b"old"
        partial(dst, download=not up).unlink()
        print("interruptions verified", "up" if up else "down", args.cuts, flush=True)
    directory = Path("host/moving")
    directory.mkdir()
    outside = Path("outside")
    outside.mkdir()
    victim = outside / "good"
    victim.write_bytes(b"old")
    p = pause(["huge", "box:moving/good"], directory / "good", 1)
    directory.rename("host/moved")
    directory.symlink_to("../outside")
    os.killpg(p.pid, signal.SIGCONT)
    p.communicate(timeout=180)
    assert victim.read_bytes() == b"old"
    assert list(outside.iterdir()) == [victim]


def disk():
    with Path("fill").open("wb") as f:
        f.write(os.urandom(4 << 20))
    # Only the child namespace can see the small scratch filesystem.
    mount = """
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
if libc.mount(b"tmpfs", b"host", b"tmpfs", 0, b"size=1m"):
    raise OSError(ctypes.get_errno(), "private scratch mount")
os.execv("/usr/bin/setpriv", ["setpriv", "--ambient-caps=-all", "--inh-caps=-all",
                             "--bounding-set=-all", "--no-new-privs", *sys.argv[1:]])
"""
    probe = """
from pathlib import Path
import os, shutil, subprocess, sys
assert os.geteuid() != 0
assert not any(int(line.split()[1], 16) for line in Path("/proc/self/status").read_text().splitlines()
               if line.startswith("Cap"))
old = Path("host/kept")
old.write_bytes(b"old")
assert subprocess.run([sys.argv[1], "fill", "box:kept"]).returncode != 0
assert old.read_bytes() == b"old"
assert shutil.disk_usage("host").free < 256 * 1024
"""
    sp.run(["unshare", "-cm", "--keep-caps", "--propagation", "private", sys.executable,
            "-I", "-c", mount, sys.executable, "-I", "-c", probe, binary],
           check=True, timeout=20)


if os.geteuid() == 0:
    raise SystemExit("run as an ordinary account")
with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
    os.chdir(temp)
    Path("host").mkdir()
    safety()
    if args.disk:
        disk()
    cuts()
    folder()
print("all comparisons passed")
