"""Verify Windows copy against the real host in the disposable WSL 2 guest."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import msvcrt
import os
import random
import subprocess as sp
import time


ROOT = "/home/shhci/copy"
BLOCK = 1024 * 1024
LARGE = 48 * BLOCK
INTERRUPT_AT = 16 * BLOCK

MAKE = """
import os, random, sys
os.umask(0o077)
path, size, seed = sys.argv[1:]
size = int(size)
rng = random.Random(int(seed))
with open(path, 'xb') as f:
    while size:
        n = min(size, 1024 * 1024)
        f.write(rng.randbytes(n))
        size -= n
"""

WATCH = """
import fcntl, json, os, sys, time
path, threshold, total = sys.argv[1:]
threshold, total = int(threshold), int(total)
print('ready', file=sys.stderr, flush=True)
deadline = time.monotonic() + 40
while time.monotonic() < deadline:
    try:
        st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        if threshold <= st.st_size < total:
            print(json.dumps([st.st_ino, st.st_size]), file=sys.stderr, flush=True)
            break
    time.sleep(0.01)
else:
    raise SystemExit(1)
deadline = time.monotonic() + 65
while time.monotonic() < deadline:
    with open(path, 'rb') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            st = os.fstat(f.fileno())
            print(json.dumps([st.st_ino, st.st_size]), file=sys.stderr, flush=True)
            break
    time.sleep(0.1)
else:
    raise SystemExit(1)
"""


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def seed_file(path, size, seed):
    rng = random.Random(seed)
    with path.open("xb") as f:
        while size:
            amount = min(size, BLOCK)
            f.write(rng.randbytes(amount))
            size -= amount


@contextmanager
def open_reader(path, *, allow_replace):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    create = api.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000, 7 if allow_replace else 3, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    with os.fdopen(fd, "rb") as reader:
        yield reader


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=8)


def run(guest, client, alias, directory, checked, require, line):
    def remote(name):
        return f"{alias}:{name}"

    def command(*args):
        return [client, "cp", *args]

    def copy(*args, label, code=0):
        return checked(command(*args), label, code=code, timeout=100)

    def make(name, size, seed):
        checked(guest("python3", "-c", MAKE, f"{ROOT}/{name}", str(size), str(seed)), "create private Linux file")

    def hash_remote(name):
        output = checked(guest("sha256sum", "--", f"{ROOT}/{name}"), "hash private Linux file").stdout
        return output.split(None, 1)[0].decode("ascii")

    def counter(direction):
        stats = checked(guest("ip", "-j", "-s", "link", "show", "dev", "eth0"), "read private WSL interface counters").stdout
        info, = json.loads(stats)
        return (info["stats64"] if "stats64" in info else info["stats"])[direction]["bytes"]

    def ran_less_than_full(moved, prefix, label):
        require(0 < moved < LARGE - prefix // 2, f"{label} resent a whole file or its byte count was unclear")
        print(f"{label}: retained {prefix} bytes; private interface carried {moved} bytes on retry", flush=True)

    incoming = directory / "incoming.bin"
    outgoing = directory / "outgoing.bin"
    make("from-linux.bin", 3 * BLOCK + 17, 7)
    seed_file(outgoing, 3 * BLOCK + 19, 13)
    copy(remote("from-linux.bin"), incoming, label="Linux to Windows copy")
    copy(outgoing, remote("from-windows.bin"), label="Windows to Linux copy")
    require(digest(incoming) == hash_remote("from-linux.bin"), "download SHA-256 differed")
    require(digest(outgoing) == hash_remote("from-windows.bin"), "upload SHA-256 differed")
    require(checked(guest("stat", "-c", "%a", f"{ROOT}/from-windows.bin"), "check Linux mode").stdout.strip() == b"600",
            "upload did not preserve private mode")
    print("Both directions copied one file with matching SHA-256", flush=True)

    held = directory / "held.bin"
    held.write_bytes(b"old file")
    with open_reader(held, allow_replace=True) as reader:
        copy(remote("from-linux.bin"), held, label="replace a file with a delete-sharing reader")
        require(reader.read() == b"old file", "old reader saw replacement contents")
        require(digest(held) == hash_remote("from-linux.bin"), "new opens did not see the complete replacement")
    blocked = directory / "blocked.bin"
    blocked.write_bytes(b"keep these bytes")
    with open_reader(blocked, allow_replace=False):
        blocked_result = copy(remote("from-linux.bin"), blocked, label="refuse an open file without delete sharing", code=255)
        require(b"in use" in blocked_result.stderr and b"Nothing was replaced" in blocked_result.stderr,
                "in-use replacement refusal was not definite")
        require(blocked.read_bytes() == b"keep these bytes", "in-use copy changed the destination")
    copy(remote("from-linux.bin"), blocked, label="replace after reader closes")
    require(digest(blocked) == hash_remote("from-linux.bin"), "recovered replacement SHA-256 differed")
    print("An open delete-sharing reader kept old bytes; an exclusive reader prevented replacement", flush=True)

    make("AUX.txt", 19, 21)
    bad_names = directory / "names"
    bad_names.mkdir()
    refused = copy(remote("AUX.txt"), bad_names, label="refuse a Linux name Windows cannot store", code=255)
    require(b"name Windows cannot store" in refused.stderr and not list(bad_names.iterdir()),
            "reserved name did not get a refusal before staging")
    checked(guest("mkdir", "-m", "700", f"{ROOT}/folder"), "make private Linux folder")
    copy(remote("folder"), bad_names, label="refuse downloading a folder", code=255)
    copy(bad_names, remote("should-not-exist"), label="refuse uploading a folder", code=255)
    require(not list(bad_names.iterdir()), "a refused folder copy wrote into the Windows target")
    checked(guest("test", "!", "-e", f"{ROOT}/should-not-exist"), "check refused upload left no Linux target")
    print("Windows refused the reserved incoming name and folders without creating targets", flush=True)

    make("resume-download.bin", LARGE, 65)
    download = directory / "resume-download.bin"
    partial = directory / ".shh-partials" / download.name
    args = (remote("resume-download.bin"), download)
    with sp.Popen(command(*args), stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL) as proc:
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    size = partial.stat().st_size
                except FileNotFoundError:
                    size = 0
                if INTERRUPT_AT <= size < LARGE:
                    proc.kill()
                    break
                time.sleep(0.01)
        finally:
            stop(proc)
    st = partial.stat()
    require(INTERRUPT_AT <= st.st_size < LARGE and not download.exists(),
            "did not interrupt a download with a usable partial")
    before = counter("tx")
    copy(*args, label="resume killed Windows download")
    moved = counter("tx") - before
    require(download.stat().st_ino == st.st_ino and not partial.exists(), "download did not install its retained stage")
    require(digest(download) == hash_remote("resume-download.bin"), "resumed download SHA-256 differed")
    ran_less_than_full(moved, st.st_size, "Download resumed")

    upload = directory / "resume-upload.bin"
    seed_file(upload, LARGE, 76)
    linux_part = ".shh-part-" + hashlib.sha256(upload.name.encode("ascii")).hexdigest()
    args = (upload, remote(upload.name))
    with sp.Popen(guest("python3", "-c", WATCH, f"{ROOT}/{linux_part}", str(INTERRUPT_AT), str(LARGE)),
                  stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE) as watch:
        try:
            require(line(watch, "Linux upload monitor") == b"ready", "Linux upload monitor did not start")
            with sp.Popen(command(*args), stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL) as proc:
                try:
                    ino, size = json.loads(line(watch, "Linux upload progress", timeout=42))
                    require(INTERRUPT_AT <= size < LARGE and proc.poll() is None, "upload completed before interruption")
                finally:
                    stop(proc)
            after_ino, prefix = json.loads(line(watch, "Linux upload lock release", timeout=68))
            require(ino == after_ino and size <= prefix < LARGE, "Linux did not retain the interrupted upload stage")
            require(watch.wait(timeout=5) == 0, "Linux upload monitor did not exit")
        finally:
            stop(watch)
    checked(guest("test", "!", "-e", f"{ROOT}/{upload.name}"), "check interrupted upload did not publish")
    before = counter("rx")
    copy(*args, label="resume killed Windows upload")
    moved = counter("rx") - before
    uploaded_ino = checked(guest("stat", "-c", "%i", f"{ROOT}/{upload.name}"), "inspect installed upload").stdout
    require(int(uploaded_ino) == ino and digest(upload) == hash_remote(upload.name), "resumed upload identity or SHA-256 differed")
    checked(guest("test", "!", "-e", f"{ROOT}/{linux_part}"), "check completed upload removed the partial name")
    ran_less_than_full(moved, prefix, "Upload resumed")
