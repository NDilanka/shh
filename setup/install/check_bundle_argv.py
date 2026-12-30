#!/usr/bin/env python3
"""Verify strict bundle path decoding in a private Linux fixture."""

import ctypes
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PROGRAMS = ("shh", "shhd", "shh-term-worker")
IN_ACCESS_OR_OPEN = 0x01 | 0x20
LIBC = ctypes.CDLL(None, use_errno=True)


def fixture_bundle(path, generation):
    path.mkdir()
    sums = []
    for name in PROGRAMS:
        contents = f"synthetic bundle {generation}: {name}\n".encode()
        (path / name).write_bytes(contents)
        sums.append(f"{hashlib.sha256(contents).hexdigest()}  {name}\n")
    (path / "SHA256SUMS").write_text("".join(sums))


def snapshot(home):
    entries = {}
    for path in home.rglob("*"):
        rel = path.relative_to(home)
        st = path.lstat()
        data = path.readlink() if path.is_symlink() else None if path.is_dir() else path.read_bytes()
        entries[rel] = st.st_mode, st.st_ino, st.st_mtime_ns, data
    return entries


def open_watcher(bundle):
    fd = LIBC.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    try:
        for path in (bundle, *(bundle / name for name in (*PROGRAMS, "SHA256SUMS"))):
            if LIBC.inotify_add_watch(fd, os.fsencode(path), IN_ACCESS_OR_OPEN) < 0:
                raise OSError(ctypes.get_errno(), "inotify_add_watch")
    except BaseException:
        os.close(fd)
        raise
    return fd


def saw_access(fd):
    try:
        return bool(os.read(fd, 16384))
    except BlockingIOError:
        return False


def verify_case(installer, temp, operation, baseline):
    home = temp / "home"
    home.mkdir(parents=True, mode=0o700)
    bundles = temp / "bundles"
    bundles.mkdir()
    original = bundles / "original"
    explicit = bundles / "fixture-\N{REPLACEMENT CHARACTER}"
    fixture_bundle(original, 1)
    fixture_bundle(explicit, 2)
    invalid = os.fsencode(bundles) + b"/fixture-\xff"
    assert not os.path.lexists(invalid)
    assert os.fsencode(explicit) != invalid

    def invoke(*args):
        return subprocess.run(
            [installer, *args], env={"HOME": str(home), "PATH": "/usr/bin:/bin", "SHELL": "/bin/sh"},
            capture_output=True, timeout=7, check=False,
        )

    if operation == "update":
        assert invoke("install", original).returncode == 0
        assert invoke("verify").returncode == 0
    before = snapshot(home)
    watcher = open_watcher(explicit)
    try:
        result = invoke(operation, invalid)
        accessed = saw_access(watcher)
        after = snapshot(home)
        if baseline:
            assert result.returncode == 0 and accessed and before != after, (operation, result)
            print(f"BASELINE: {operation} read the distinct valid UTF-8 fixture and switched state")
            return
        assert result.returncode == 255 and not result.stdout, (operation, result)
        assert b"invalid UTF-8 argument" in result.stderr and b"Nothing changed." in result.stderr, result.stderr
        assert not accessed and before == after, (operation, accessed)
        if operation == "update":
            assert invoke("verify").returncode == 0
        selected = invoke(operation, explicit)
        assert selected.returncode == 0 and saw_access(watcher), selected
        active = home / ".shh-install/current"
        for name in PROGRAMS:
            assert (active / name).read_bytes() == (explicit / name).read_bytes()
        assert invoke("verify").returncode == 0
        assert invoke("remove").returncode == 0
        assert not os.path.lexists(home / ".local/bin/shh")
    finally:
        os.close(watcher)
    print(f"PASS: {operation} refused malformed bytes before bundle access; the explicit UTF-8 path, verify and remove work")


if __name__ == "__main__":
    os.umask(0o077)
    assert sys.platform == "linux" and os.geteuid() == 28970
    installer = Path(sys.argv[1]).resolve(strict=True)
    parent = Path(sys.argv[2]).resolve(strict=True)
    baseline = sys.argv[3:] == ["--baseline"]
    with tempfile.TemporaryDirectory(prefix="bundle-argv-", dir=parent) as scratch:
        for operation in ("install", "update"):
            verify_case(installer, Path(scratch) / operation, operation, baseline)
