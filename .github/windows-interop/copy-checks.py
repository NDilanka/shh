"""Verify Windows copy against the real host in the disposable WSL 2 guest."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import random
import subprocess as sp
import time


ROOT = "/home/shhci/copy"
BLOCK = 1024 * 1024
LARGE = 48 * BLOCK
INTERRUPT_AT = 16 * BLOCK
FILE_BLOCK = 256 * 1024
RETRY_AT = 5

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

WATCH = Path(__file__).with_name("upload-observer.py").read_text(encoding="utf-8")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def prefix_digest(path, count):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while count:
            data = source.read(min(count, BLOCK))
            if not data:
                raise RuntimeError("local upload source became shorter")
            digest.update(data)
            count -= len(data)
    return digest.hexdigest()


def witness(proc, event, line, require, timeout=12):
    data = line(proc, f"Linux upload observer {event}", timeout=timeout)
    if not data:
        try:
            exit_code = proc.wait(timeout=2)
        except sp.TimeoutExpired:
            exit_code = "still running"
        raise RuntimeError(f"Linux upload observer did not report {event}: stderr closed, exit {exit_code}")
    try:
        record = json.loads(data)
    except ValueError as err:
        raise RuntimeError(f"Linux upload observer sent non-JSON for {event}") from err
    require(record["event"] == event, f"Linux upload observer expected {event}, got {record}")
    return record


def ask_observer(proc, command):
    proc.stdin.write(command + b"\n")
    proc.stdin.flush()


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
    require(b"invalid file data or an invalid local path" in refused.stderr and not list(bad_names.iterdir()),
            "reserved name did not get a refusal before staging")
    checked(guest("mkdir", "-m", "700", f"{ROOT}/folder"), "make private Linux folder")
    copy(remote("folder"), bad_names, label="refuse downloading a folder", code=255)
    copy(bad_names, remote("should-not-exist"), label="refuse uploading a folder", code=255)
    require(not list(bad_names.iterdir()), "a refused folder copy wrote into the Windows target")
    checked(guest("test", "!", "-e", f"{ROOT}/should-not-exist"), "check refused upload left no Linux target")
    print("Windows refused the reserved incoming name and folders without creating targets", flush=True)

    make("mode-0644.bin", 97, 39)
    checked(guest("chmod", "644", f"{ROOT}/mode-0644.bin"), "set the disposable Linux source to 0644")
    require(checked(guest("stat", "-c", "%a", f"{ROOT}/mode-0644.bin"), "verify refused source mode").stdout.strip()
            == b"644", "Linux source did not have mode 0644")
    metadata_dir = directory / "metadata-refusal"
    metadata_dir.mkdir()
    existing = metadata_dir / "existing.bin"
    old_bytes = b"keep existing Windows file"
    existing.write_bytes(old_bytes)
    old_info = existing.stat()
    rejected = copy(remote("mode-0644.bin"), existing, label="refuse mode 0644 without replacing output", code=255)
    require(not rejected.stdout and b"Windows refused the file, folder or file metadata." in rejected.stderr,
            "mode 0644 did not get a metadata refusal")
    info = existing.stat()
    require((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) ==
            (old_info.st_dev, old_info.st_ino, old_info.st_size, old_info.st_mtime_ns)
            and existing.read_bytes() == old_bytes and list(metadata_dir.iterdir()) == [existing],
            "mode 0644 refusal changed the Windows output or created a partial")
    print("A Linux 0644 download was refused without changing the existing Windows file or creating a partial", flush=True)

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
    make(upload.name, 65551, 79)
    linux_part = ".shh-part-" + hashlib.sha256(upload.name.encode("ascii")).hexdigest()
    args = (upload, remote(upload.name))
    with sp.Popen(guest("python3", "-c", WATCH, f"{ROOT}/{linux_part}", f"{ROOT}/{upload.name}",
                        str(INTERRUPT_AT), str(LARGE), str(FILE_BLOCK)),
                  stdin=sp.PIPE, stdout=sp.DEVNULL, stderr=sp.PIPE) as watch:
        try:
            initial = witness(watch, "ready", line, require)
            require(initial["prior"][2] == 65551 and initial["old_hash"] == hash_remote(upload.name),
                    "Linux observer did not see the original destination")
            with sp.Popen(command(*args), stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL) as proc:
                try:
                    partial = witness(watch, "partial", line, require, timeout=42)["stage"]
                    require(INTERRUPT_AT <= partial[2] < LARGE and proc.poll() is None,
                            "upload completed before interruption")
                    proc.kill()
                    killed = time.monotonic()
                    old_exit = proc.wait(timeout=8)
                    require(old_exit != 0, "old Windows upload did not exit after being killed")
                    print(f"Killed Windows upload: exit={old_exit}, stage={partial}, prior={initial['prior']}", flush=True)
                finally:
                    stop(proc)

            before = counter("rx")
            time.sleep(max(0, killed + RETRY_AT - 1 - time.monotonic()))
            ask_observer(watch, b"snapshot")
            snapshot = witness(watch, "snapshot", line, require, timeout=3)
            prefix = snapshot["prefix"]
            require(snapshot["stage"][:2] == partial[:2] and partial[2] <= snapshot["stage"][2] < LARGE
                    and snapshot["prior"] == initial["prior"] and INTERRUPT_AT <= prefix < LARGE,
                    "old upload did not retain its stage and keep the prior destination")
            require(prefix_digest(upload, prefix) == snapshot["sha256"], "interrupted stage prefix did not match")
            print(f"Verified after kill: stage={snapshot['stage']}, prefix={prefix}, prior={snapshot['prior']}",
                  flush=True)
            time.sleep(max(0, killed + RETRY_AT - 0.1 - time.monotonic()))
            ask_observer(watch, b"arm")
            witness(watch, "armed", line, require, timeout=2)
            time.sleep(max(0, killed + RETRY_AT - time.monotonic()))
            retry_at = time.monotonic()
            require(retry_at - killed < RETRY_AT + 0.5, "fixture missed the five-second claimant start")
            print(f"Starting the lone matching upload retry at +{retry_at - killed:.3f}s after kill", flush=True)
            with sp.Popen(command(*args), stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE) as retry:
                try:
                    waiting = line(retry, "eligible Linux upload claimant", timeout=8)
                    require(waiting == "Waiting for the previous copy to stop…".encode(),
                            f"retry did not enter the authenticated wait (exit {retry.poll()})")
                    print(f"Retry entered the claimant wait at +{time.monotonic() - killed:.3f}s after kill", flush=True)
                    ask_observer(watch, b"waiting")
                    witness(watch, "waiting", line, require)
                    first = witness(watch, "first-block", line, require, timeout=25)
                    require(first["stage"][:2] == partial[:2] and first["completed_prefix"] >= prefix + FILE_BLOCK,
                            "retry did not add a full block to the retained stage")
                    print(f"Observed new full block at +{time.monotonic() - killed:.3f}s after kill; "
                          f"stage={first['stage']}, completed_prefix={first['completed_prefix']}", flush=True)
                    retry_exit = retry.wait(timeout=100)
                    require(retry_exit == 0, f"matching upload retry exited {retry_exit}")
                finally:
                    stop(retry)
            ask_observer(watch, b"finish")
            published = witness(watch, "published", line, require)
            status = watch.wait(timeout=5)
            require(status == 0 and published["target"] == [*partial[:2], LARGE] and published["count"] == 1
                    and published["old_hash"] == initial["old_hash"],
                    "Linux upload publication witness did not verify exactly one replaced name")
            print(f"Upload retry exit={retry_exit}, witness exit={status}, one publication={published['target']}; "
                  "previous reader kept its bytes", flush=True)
        finally:
            observer_exit = watch.poll()
            stop(watch)
            if observer_exit != 0:
                print(f"Linux upload observer exit before cleanup={observer_exit}; final exit={watch.returncode}",
                      flush=True)
    moved = counter("rx") - before
    checked(guest("test", "!", "-e", f"{ROOT}/{linux_part}"), "check completed upload removed the partial name")
    require(digest(upload) == hash_remote(upload.name), "resumed upload SHA-256 differed")
    ran_less_than_full(moved, prefix, "Upload resumed")
