"""Verify that two enrolled Linux devices can finish work independently."""
import argparse
import contextlib
import hashlib
import os
from pathlib import Path
import re
import select
import subprocess as sp
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cli"))
import end_to_end as e


def enroll(host, client):
    invitation = host.run("invite", "--allow", "file.read,file.write,exec", "--root", "/home/test/share").stdout
    e.require(invitation.startswith(b"shh1:"), "expected a private fixture invitation")
    client.run("pair", "lab", data=invitation)


def test(base, peer, stack):
    host = e.Endpoint(base, peer, "shhd")
    a = e.Endpoint(base, 1, "shh")
    other = base / "second"
    other.mkdir()
    b = e.Endpoint(other, 1, "shh")
    share = host.home / "share"
    share.mkdir()
    options = dict(stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
    daemon = host.start("--listen", e.HOST + ":0", **options)
    stack.callback(e.stop, daemon)
    e.require(select.select([daemon.stderr], [], [], 6)[0] and b"listening" in daemon.stderr.readline(),
              "private daemon did not start")
    enroll(host, a)
    enroll(host, b)
    devices = host.run("devices").stdout
    e.require(len(set(re.findall(rb"(?m)^[0-9a-f]{64}(?=\s)", devices))) == 2, "expected two distinct devices")

    folder = a.home / "source"
    folder.mkdir()
    count = 12000
    for i in range(count):
        (folder / f"part-{i:05d}").write_bytes(hashlib.sha256(i.to_bytes(4, "little")).digest() * 128)
    sample = b"second device copy\n" * 275
    (b.home / "one").write_bytes(sample)
    bulk = a.start("cp", "source", "lab:bulk", **options)
    stack.callback(e.stop, bulk)
    dest = share / "bulk"

    def published():
        return sum(entry.name.startswith("part-") for entry in dest.iterdir()) if dest.is_dir() else 0

    def started():
        e.require(bulk.poll() is None, "A did not stay active long enough to check overlap")
        return published() > 0

    e.eventually(started, timeout=20)
    before = published()
    b.run("cp", "one", "lab:one")
    e.require((share / "one").read_bytes() == sample and bulk.poll() is None,
              "B's small copy did not finish correctly while A was still copying")
    reply = b.run("lab", "--", "/bin/sh", "-c", "printf second-device-finished")
    e.require(reply.stdout == b"second-device-finished" and bulk.poll() is None,
              "B's command did not finish correctly while A was still copying")
    after = published()
    e.require(0 < before <= after < count, "A was not still publishing during the two-device check")
    _, err = bulk.communicate(timeout=90)
    e.require(bulk.returncode == 0, f"A's folder copy failed: {err[-280:]!r}")
    e.require(set(os.listdir(dest)) == set(os.listdir(folder)), "A's folder path inventory differs")
    for src in folder.iterdir():
        e.require(src.read_bytes() == (dest / src.name).read_bytes(), "A's folder bytes differ")
    print(f"B's {len(sample)}-byte copy and command completed with A at {before}–{after}/{count} files; "
          f"all {count} files verified after A finished.", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--build", type=Path, default=e.BIN)
    p.add_argument("--scratch", type=Path, required=True)
    args = p.parse_args()
    e.require(os.getuid() != 0, "ordinary user required")
    if "FAIRNESS_PARENT_NETNS" not in os.environ:
        os.environ["FAIRNESS_PARENT_NETNS"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid", "--mount-proc",
                             "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    e.require(os.readlink("/proc/self/ns/net") != os.environ.pop("FAIRNESS_PARENT_NETNS"), "namespace unchanged")
    e.BIN = args.build.resolve(strict=True)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.scratch) as root, contextlib.ExitStack() as stack:
        peer = stack.enter_context(e.cable())
        test(Path(root), peer, stack)


if __name__ == "__main__":
    main()
