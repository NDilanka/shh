"""Observe one disposable Linux upload without attempting to acquire its lock."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import select
import stat
import struct
import sys
import time


IN_MODIFY, IN_ATTRIB, IN_MOVED_FROM, IN_MOVED_TO = 2, 4, 0x40, 0x80
IN_CREATE, IN_DELETE, IN_Q_OVERFLOW, IN_IGNORED = 0x100, 0x200, 0x4000, 0x8000
ENTRY = struct.Struct("=iIII")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}), file=sys.stderr, flush=True)


def identity(found):
    require(stat.S_ISREG(found.st_mode), "observed a non-regular file")
    return [found.st_dev, found.st_ino, found.st_size]


def inspect(path):
    try:
        return path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return None


def prefix_sha(file, count):
    digest = hashlib.sha256()
    while count:
        data = file.read(min(count, 1024 * 1024))
        require(data, "the observed prefix became shorter")
        digest.update(data)
        count -= len(data)
    return digest.hexdigest()


def observe(fd, stage, target, threshold, total, block):
    require(inspect(stage) is None, "upload stage already exists")
    with target.open("rb") as old:
        old_stat = os.fstat(old.fileno())
        prior = identity(old_stat)
        old_hash = hashlib.file_digest(old, "sha256").hexdigest()
        emit("ready", prior=prior, old_hash=old_hash)
        stage_id = prefix = None
        prepared = armed = waiting = grew = False
        attempted = b""
        publications = []
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd, 0], [], [], 0.01)
            if fd in ready:
                try:
                    events = os.read(fd, 65536)
                except BlockingIOError:
                    events = b""
                at = 0
                while at < len(events):
                    _, mask, cookie, length = ENTRY.unpack_from(events, at)
                    at += ENTRY.size
                    name = events[at:at + length].split(b"\0", 1)[0]
                    at += length
                    require(not mask & (IN_Q_OVERFLOW | IN_IGNORED), "publication observation lost events")
                    if name != os.fsencode(target.name):
                        continue
                    require(waiting and mask == IN_MOVED_TO, "previous destination changed before publication")
                    publications.append(cookie)
                    require(len(publications) == 1, "destination published twice")
            here = inspect(stage)
            if here is not None:
                live = identity(here)
                if stage_id is None and threshold <= live[2] < total:
                    stage_id = live[:2]
                    emit("partial", stage=live)
                    deadline = time.monotonic() + 40
                if stage_id is not None:
                    require(live[:2] == stage_id, "staged identity changed")
                if waiting and not grew and live[2] >= prefix + block:
                    grew = True
                    emit("first-block", stage=live, completed_prefix=(live[2] // block) * block)
            if not publications:
                current = inspect(target)
                if current is not None and identity(current)[:2] == prior[:2]:
                    require(identity(current) == prior and current.st_mtime_ns == old_stat.st_mtime_ns,
                            "previous destination changed in place")
                else:
                    # The next select can receive a rename that raced with this stat.
                    require(waiting and current is not None and identity(current)[:2] == stage_id,
                            "destination changed while the upload was interrupted")
            if 0 in ready:
                data = os.read(0, 512)
                require(data, "upload observer lost its controller")
                attempted += data
            while b"\n" in attempted:
                command, attempted = attempted.split(b"\n", 1)
                if command == b"snapshot":
                    require(stage_id is not None and here is not None and not prepared,
                            "no partial before the explicit retry")
                    with stage.open("rb") as source:
                        snapshot = identity(os.fstat(source.fileno()))
                        require(snapshot[:2] == stage_id and threshold <= snapshot[2] < total,
                                "invalid interrupted stage before retry")
                        saved_size = snapshot[2]
                        prefix = (saved_size // block) * block
                        digest = prefix_sha(source, prefix)
                    require(identity(target.stat()) == prior and not publications,
                            "previous destination changed after process death")
                    prepared = True
                    emit("snapshot", stage=snapshot, prior=prior, prefix=prefix, sha256=digest)
                elif command == b"arm":
                    require(prepared and not armed and here is not None and identity(here) == [*stage_id, saved_size],
                            "the old receiver was still changing the staged prefix")
                    require(not publications and identity(target.stat()) == prior,
                            "destination changed before the claimant was launched")
                    armed = True
                    emit("armed", stage=identity(here), prior=prior)
                elif command == b"waiting":
                    require(armed and not waiting and here is not None and identity(here) == [*stage_id, saved_size],
                            "stage grew before the claimant wait was observed")
                    waiting = True
                    emit("waiting", stage=identity(here))
                elif command == b"finish":
                    if not grew or len(publications) != 1:
                        # The finish message can race its queued inotify record.
                        attempted = b"finish\n" + attempted
                        break
                    require(here is None and identity(target.stat()) == [*stage_id, total],
                            "publish did not install the same stage")
                    old.seek(0)
                    require(hashlib.file_digest(old, "sha256").hexdigest() == old_hash,
                            "old destination reader saw changed bytes")
                    emit("published", target=identity(target.stat()), count=len(publications), old_hash=old_hash)
                    return
                else:
                    raise RuntimeError("unknown upload observer command")
        raise RuntimeError(f"observer deadline expired: stage={stage_id}, first_block={grew}, publications={len(publications)}")


def main():
    stage, target = map(Path, sys.argv[1:3])
    require(stage.parent == target.parent, "observer paths do not share one owned directory")
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    require(fd >= 0, f"cannot start inotify: {ctypes.get_errno()}")
    try:
        mask = IN_MODIFY | IN_ATTRIB | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE
        require(libc.inotify_add_watch(fd, os.fsencode(target.parent), mask) >= 0,
                f"cannot observe the destination directory: {ctypes.get_errno()}")
        observe(fd, stage, target, *map(int, sys.argv[3:]))
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as error:
        emit("error", reason=str(error))
        raise SystemExit(1) from None
