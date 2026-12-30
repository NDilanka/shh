"""Paired Linux regression for download partial ownership, using disposable homes."""
import argparse
import contextlib
import ctypes
import hashlib
import os
from pathlib import Path
import select
import signal
import subprocess as sp
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cli"))
import end_to_end as e
from check_registry import processes

SCOPE = "user.shh.upload"
ANCHOR = "user.shh.anchor"
OPTIONS = dict(stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)


def daemon(base, peer, stack):
    base.mkdir(exist_ok=True)
    host = e.Endpoint(base, peer, "shhd")
    share = host.home / "share"
    share.mkdir()
    proc = host.start("--listen", e.HOST + ":0", **OPTIONS)
    stack.callback(e.stop, proc)
    e.require(select.select([proc.stderr], [], [], 6)[0] and b"listening" in proc.stderr.readline(),
              "isolated host not listening")
    return host, share


def enroll(host, client, alias):
    invite = host.run("invite", "--allow", "file.read", "--root", "/home/test/share").stdout
    client.run("pair", alias, data=invite)


def stage_name(dst):
    return dst.with_name(".shh-part-" + hashlib.sha256(os.fsencode(dst.name)).hexdigest())


def start_partial(client, stack, remote, dst, size, source_dir=False, baseline=False):
    target = dst.parent.parent if source_dir else dst
    anchor = stage_name(dst)
    old = processes("shh")
    proc = client.start("cp", remote, str(target.relative_to(client.home)), **OPTIONS)
    stack.callback(e.stop, proc)

    def started():
        e.require(proc.poll() is None, "copy finished before the interruption")
        try:
            options = [anchor] if baseline else list(dst.parent.glob(anchor.name + "-*"))
            return any(0 < part.stat().st_size < size for part in options)
        except FileNotFoundError:
            return False

    e.eventually(started, timeout=12)
    sender, = processes("shh") - old
    part, = [anchor] if baseline else dst.parent.glob(anchor.name + "-*")
    return proc, int(sender.name), part


def staged(client, stack, remote, dst, size, source_dir=False, baseline=False):
    proc, pid, part = start_partial(client, stack, remote, dst, size, source_dir, baseline)
    os.kill(pid, signal.SIGKILL)
    _, err = proc.communicate(timeout=6)
    e.require(proc.returncode != 0 and 0 < part.stat().st_size < size, f"not an interrupted download: {err[-180:]!r}")
    return part


def snapshot(part):
    st = part.stat()
    with part.open("rb") as file:
        return (st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
                {k: os.getxattr(part, k) for k in os.listxattr(part)},
                hashlib.file_digest(file, "sha256").digest())


def verify(dst, src, identity, part=None):
    with dst.open("rb") as file, src.open("rb") as original:
        e.require(hashlib.file_digest(file, "sha256").digest() == hashlib.file_digest(original, "sha256").digest(),
                  "download bytes differ")
    e.require(dst.stat().st_ino == identity and (part is None or not part.exists()), "did not install the expected stage")


def download_lock_cases(client, left, right, source, stack):
    for path, data in ((left / "other", b"second"), (right / "other", b"third")):
        path.write_bytes(data)
        with path.open("ab") as file:
            file.truncate(source.stat().st_size)
    dst = client.home / "contended"
    dst.write_bytes(b"old")
    first, pid, part = start_partial(client, stack, "first:one/report", dst, source.stat().st_size)
    anchor = stage_name(dst)
    identity = anchor.stat().st_ino
    os.kill(pid, signal.SIGSTOP)
    try:
        loser = client.run("cp", "second:other", dst.name, expected=255)
        e.require(b"still running on this machine" in loser.stderr and dst.read_bytes() == b"old",
                  "second source acquired a busy destination")
        before = snapshot(part)
        e.require(len(list(dst.parent.glob(anchor.name + "-*"))) == 1, "refused source started a second stage")
    finally:
        os.kill(pid, signal.SIGCONT)
    e.require(first.wait(timeout=25) == 0, "winning source did not finish")
    verify(dst, source, before[0], part)
    e.require(anchor.stat().st_ino == identity, "lock pathname was replaced on completion")

    dst = client.home / "three"
    first, pid, part = start_partial(client, stack, "first:one/report", dst, source.stat().st_size)
    anchor = stage_name(dst)
    identity = anchor.stat().st_ino
    os.kill(pid, signal.SIGSTOP)
    try:
        racers = [client.start("cp", remote, dst.name, **OPTIONS) for remote in ("first:other", "second:other")]
        for proc in racers:
            stack.callback(e.stop, proc)
    finally:
        os.kill(pid, signal.SIGCONT)
    successful = [source]
    for proc, origin in zip(racers, (left / "other", right / "other")):
        _, err = proc.communicate(timeout=25)
        if proc.returncode == 0:
            successful.append(origin)
        else:
            e.require(proc.returncode == 255 and
                      (b"still running on this machine" in err or b"source or destination changed" in err),
                      f"racer did not get a clear result: {err[-180:]!r}")
    e.require(first.wait(timeout=25) == 0 and not part.exists(), "first racer did not install its stage")
    e.require(anchor.stat().st_ino == identity and dst.read_bytes() in [p.read_bytes() for p in successful],
              "lock name changed or final bytes are not a complete winning source")
    print("Different-source contention refused an active competitor; three attempts kept one anchor and whole-file bytes.", flush=True)


def disk_full(client):
    root = client.home / "full"
    root.mkdir()
    libc = ctypes.CDLL(None, use_errno=True)
    e.require(libc.mount(b"tmpfs", os.fsencode(root), b"tmpfs", 0, b"size=8m,mode=0700") == 0,
              "cannot mount private limited tmpfs")
    try:
        first = client.run("cp", "first:one/report", "full/out", expected=255)
        e.require(b"Not enough disk space" in first.stderr and os.statvfs(root).f_bavail == 0,
                  "first interrupted partial did not fill the private mount")
        anchor = stage_name(root / "out")
        part, = root.glob(anchor.name + "-*")
        before = snapshot(part)
        second = client.run("cp", "second:one/report", "full/out", expected=255)
        e.require(b"Not enough disk space" in second.stderr and part.name.encode() in second.stderr
                  and b"/home/test/full/" in second.stderr, "disk-full diagnostic did not name the leftover's location")
        e.require(snapshot(part) == before and not (root / "out").exists(), "full-disk retry changed the other stage")
    finally:
        e.require(libc.umount2(os.fsencode(root), 0) == 0, "private tmpfs did not unmount")
    print("A leftover filled a private tmpfs; the next copy identified it and left it unchanged.", flush=True)


def exercise(base, peer, stack, baseline):
    a, left = daemon(base / "one", peer, stack)
    b, right = daemon(base / "two", peer, stack)
    client = e.Endpoint(base, 1, "shh")
    enroll(a, client, "first")
    enroll(b, client, "second")
    enroll(a, client, "samehost")
    size = 96 * 1024 * 1024
    source = left / "one" / "report"
    source.parent.mkdir()
    with source.open("wb") as file:
        block = os.urandom(256 * 1024)
        for _ in range(size // len(block)):
            file.write(block)
    # All operands name the same inode and source version; only the request's host/path changes.
    for root, leaf in [(left, "two/report"), (right, "one/report"),
                       (left, "tree-a/sub/report"), (left, "tree-b/sub/report")]:
        target = root / leaf
        target.parent.mkdir(parents=True)
        target.hardlink_to(source)

    for label, remote, alternate, dst, tree in (
        ("remote path", "first:one/report", "first:two/report", client.home / "path", False),
        ("paired host", "first:one/report", "second:one/report", client.home / "host", False),
        ("tree operand", "first:tree-a", "first:tree-b", client.home / "tree/sub/report", True),
    ):
        if not tree:
            dst.write_bytes(b"old destination")
        part = staged(client, stack, remote, dst, size, tree, baseline)
        before = snapshot(part)
        target = str((dst.parent.parent if tree else dst).relative_to(client.home))
        if baseline:
            client.run("cp", alternate, target)
            verify(dst, source, before[0], part)
            print(f"Unmodified client adopted and installed the interrupted stage for a different {label}.", flush=True)
        else:
            result = client.run("cp", alternate, target)
            e.require(result.stderr.count(b"unrelated partial copies left") == 1 and part.name.encode() in result.stderr,
                      f"no leftover notice for {label}: {result.stderr[-180:]!r}")
            e.require(snapshot(part) == before and dst.stat().st_ino != before[0], f"{label} reused the other stage")
            verify(dst, source, dst.stat().st_ino)
            client.run("cp", remote.replace("first:", "samehost:"), target)
            verify(dst, source, before[0], part)
            if not tree:  # The scope marker and persistent lock are not unfinished data.
                e.require(b"content matches now" in client.run("cp", "--check", remote, target).stdout,
                          "read-only check treated the empty lock as a stage")
            print(f"Different {label} copied fresh and kept the old part; the same pin and path resumed it.", flush=True)

    if not baseline:
        dst = client.home / "legacy"
        dst.write_bytes(b"old destination")
        part = staged(client, stack, "first:one/report", dst, size)
        os.removexattr(part, SCOPE)
        legacy = stage_name(dst)
        e.require(legacy.stat().st_size == 0 and os.getxattr(legacy, ANCHOR) == b"\x01", "missing clean fixture anchor")
        part.replace(legacy)
        prior = snapshot(legacy)
        result = client.run("cp", "first:one/report", dst.name)
        e.require(result.stderr.count(b"unrelated partial copies left") == 1 and legacy.name.encode() in result.stderr,
                  "old unbound partial was not reported")
        e.require(dst.stat().st_ino != prior[0], "old unbound stage was installed")
        verify(dst, source, dst.stat().st_ino)
        e.require(snapshot(legacy) == prior, "clean copy modified the old unbound partial")
        print("Old unbound stage stayed untouched and the copy started fresh without cleanup.", flush=True)
        download_lock_cases(client, left, right, source, stack)
        disk_full(client)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--build", type=Path, default=e.BIN)
    p.add_argument("--scratch", type=Path, required=True)
    p.add_argument("--baseline", action="store_true", help="observe the old behavior on exact pre-change sources")
    args = p.parse_args()
    e.require(os.getuid() != 0, "ordinary user required")
    if "DOWNLOAD_PART_NET" not in os.environ:
        os.environ["DOWNLOAD_PART_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid", "--mount-proc",
                             "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    e.require(os.readlink("/proc/self/ns/net") != os.environ.pop("DOWNLOAD_PART_NET"), "namespace unchanged")
    os.umask(0o077)
    e.BIN = args.build.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=args.scratch) as rootname, e.cable() as peer, contextlib.ExitStack() as stack:
        exercise(Path(rootname), peer, stack, args.baseline)


if __name__ == "__main__":
    main()
