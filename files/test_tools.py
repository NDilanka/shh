"""Exercise stock Git and rsync against an exec fixture, or a paired loopback host."""
import argparse
import filecmp
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess as sp
import tempfile
import time
from urllib.parse import quote

parser = argparse.ArgumentParser()
mode = parser.add_mutually_exclusive_group(required=True)
mode.add_argument("--exec-local", type=Path)
mode.add_argument("--shh", type=Path)
parser.add_argument("--helper", type=Path, required=True)
parser.add_argument("--alias", default="box")
parser.add_argument("--mib", type=int, default=64)
args = parser.parse_args()
source = Path(__file__).resolve().parents[1]
helper = args.helper.resolve(strict=True)
command = (args.shh or args.exec_local).resolve(strict=True)


def run(*words, data=None, timeout=120):
    p = sp.run(words, input=data, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError((words[0], p.returncode, p.stderr[-500:]))
    return p.stdout


def git(where, *words, **kwargs):
    return run("git", "-C", where, *words, **kwargs)


def setup(root):
    # The fixture has no alias resolver. Only this test maps the name to a local pair.
    shh = root / "shh"
    if args.exec_local:
        shh.write_text(f"""#!/bin/sh
set -eu
[ "$1" = {shlex.quote(args.alias)} ] || exit 255
shift
if [ "$1" = -- ]; then
    shift
    if [ "$1" = git-receive-pack ] && [ -f "$HOME/drop" ]; then
        exec {shlex.quote(str(command))} argv python3 "$HOME/lose-receipt.py" "$2"
    fi
    exec {shlex.quote(str(command))} argv "$@"
fi
exec {shlex.quote(str(command))} shell "$*"
""")
        shh.chmod(0o700)
    else:
        shh.symlink_to(command)
    for name in ("git-remote-shh", "git-shh-push", "shh-sync"):
        (root / name).symlink_to(helper)
    os.environ.update(PATH=f"{root}:{os.environ['PATH']}", HOME=str(root), LC_ALL="C",
                      GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    for key in ["GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT", "SSH_AUTH_SOCK"]:
        os.environ.pop(key, None)


def repositories(root):
    bare = root / "test repo's.git"
    work = root / "client"
    mirror = root / "mirror.git"
    # Reuse an existing public commit. Do not assign a test author or edit Git configuration.
    run("git", "init", "--bare", "-b", "main", bare)
    git(bare, "fetch", "--no-tags", source, "HEAD:refs/heads/main")
    head = git(bare, "rev-parse", "HEAD")
    expected = git(bare, "show", "HEAD:README.md")
    url = f"{args.alias}:{bare}"
    os.environ["GIT_SSH_COMMAND"] = "shh"
    run("git", "clone", url, work)
    assert git(work, "rev-parse", "HEAD") == head
    assert (work / "README.md").read_bytes() == expected
    blob = os.urandom(args.mib << 20)
    oid = git(work, "hash-object", "-w", "--stdin", data=blob).decode().strip()
    git(work, "push", "origin", "HEAD:refs/heads/review", f"{oid}:refs/tags/large")
    assert git(bare, "rev-parse", "refs/heads/review") == head
    assert git(bare, "cat-file", "blob", "refs/tags/large") == blob
    del os.environ["GIT_SSH_COMMAND"]
    git(work, "-c", "core.sshCommand=shh", "fetch", "origin", "refs/heads/review")
    git(work, "checkout", "--detach", "FETCH_HEAD")
    assert git(work, "rev-parse", "HEAD") == head
    assert (work / "README.md").read_bytes() == expected
    custom = f"shh://{args.alias}{quote(str(bare))}"
    run("git", "clone", "--mirror", custom, mirror)
    assert git(mirror, "cat-file", "blob", "refs/tags/large") == blob
    assert git(mirror, "show-ref") == git(bare, "show-ref")
    git(work, "push", custom, "HEAD:refs/heads/helper")
    assert git(bare, "rev-parse", "refs/heads/helper") == head
    git(mirror, "fetch", "origin")
    assert git(mirror, "show-ref") == git(bare, "show-ref")
    print("verified Git clone, push, fetch, checkout and helper mirror (MiB):", args.mib)
    git(work, "shh-push", custom, "delivered")
    assert git(bare, "rev-parse", "refs/heads/delivered") == head
    git(work, "shh-push", "--check", custom, "delivered", head.decode().strip())
    if args.exec_local:
        lost_receipt(root, work, bare, custom, head)


def lost_receipt(root, work, bare, url, head):
    # Forward only Git's initial advertisement. Receive-pack still completes
    # normally; the sender never sees the final ref-update status.
    (root / "lose-receipt.py").write_text("""
import os, subprocess, sys
with open(os.path.join(os.environ['HOME'], 'starts'), 'a') as f:
    print("started", file=f)
p = subprocess.Popen(['git-receive-pack', sys.argv[1]], stdout=subprocess.PIPE)
while True:
    prefix = p.stdout.read(4)
    size = int(prefix, 16)
    sys.stdout.buffer.write(prefix)
    if size == 0: break
    sys.stdout.buffer.write(p.stdout.read(size - 4))
sys.stdout.buffer.flush()
p.stdout.read()
sys.exit(p.wait())
""")
    (root / "drop").touch()
    for i, words in enumerate((["push", url, "HEAD:refs/heads/plain"],
                               ["shh-push", url, "verified"]), 1):
        p = sp.run(["git", "-C", work, *words], capture_output=True, timeout=30)
        assert p.returncode != 0, p.stderr
        branch = "plain" if i == 1 else "verified"
        assert git(bare, "rev-parse", f"refs/heads/{branch}") == head
        assert len((root / "starts").read_text().splitlines()) == i
        assert (b"now points to " + head.strip() in p.stderr) == (i == 2), p.stderr
    (root / "drop").unlink()
    for remote, branch, expected in [(url, "missing", b"did not advertise"),
                                     (url, "verified", b"different commit"),
                                     (url + ".missing", "verified", b"unknown")]:
        p = sp.run(["git", "-C", work, "shh-push", "--check", remote, branch, "0" * 40],
                   capture_output=True, timeout=30)
        assert p.returncode != 0 and expected in p.stderr, p.stderr
    print("verified lost push receipt, one receive-pack start and exact ref observation")


def sync(root):
    tree = root / "send"
    dest = root / "receive dir"
    tree.mkdir()
    (tree / "one").write_bytes(os.urandom(2 << 20))
    (tree / "odd name").write_bytes(b"old")
    (tree / "link").symlink_to("odd name")
    cmd = ["rsync", "-e", "shh", "-ais", "--delete", f"{tree}/", f"{args.alias}:{dest}/"]
    for i in range(3):
        if i == 1:
            (tree / "odd name").write_bytes(b"new content")
            (tree / "one").unlink()
            (tree / "two").write_bytes(os.urandom(3 << 20))
        changes = run(*cmd)
        assert bool(changes) == (i < 2), changes
        assert set(os.listdir(tree)) == set(os.listdir(dest))
        for f in tree.iterdir():
            out = dest / f.name
            assert f.lstat().st_mode == out.lstat().st_mode
            if f.is_symlink():
                assert os.readlink(f) == os.readlink(out)
            else:
                assert filecmp.cmp(f, out, shallow=False)
    print("verified rsync initial, changed and unchanged transfers")


def interrupted_sync(root):
    src = root / "payload"
    src.write_bytes(os.urandom(16 << 20))
    for path in ["rsync://box/share", "box::daemon", "-e:opt", b"box:nontext-\xff"]:
        rejected = sp.run(["shh-sync", src, path], capture_output=True, timeout=5)
        assert rejected.returncode == 255, rejected.stderr
    for tool in ("stock", "sync", "expert"):
        folder = root / tool
        folder.mkdir()
        dst = folder / "result"
        dst.write_bytes(b"old")
        flags = ["rsync", "-rltpis", "--stats", "-e", "shh"]
        if tool == "sync":
            flags = ["shh-sync"]
        elif tool == "expert":
            flags.extend(["-c", "--partial-dir=.shh-rsync"])
        cmd = [*flags, src, f"{args.alias}:{dst}"]
        p = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.PIPE)
        deadline = time.monotonic() + 30
        while p.poll() is None and time.monotonic() < deadline:
            parts = list(folder.glob(".result.*"))
            if parts and parts[0].stat().st_size >= 8 << 20:
                p.kill()
                break
        p.communicate(timeout=30)
        assert p.returncode != 0 and dst.read_bytes() == b"old"
        stats = run(*cmd)
        sent = int(re.search(rb"Total bytes sent: ([0-9,]+)", stats)[1].replace(b",", b""))
        size = src.stat().st_size
        assert sent > size if tool == "stock" else sent < size * 0.75
        assert filecmp.cmp(src, dst, shallow=False)
        dst.write_bytes(b"0" * size)
        stamp = src.stat().st_mtime_ns
        os.utime(dst, ns=(stamp, stamp))
        run(*cmd)
        # filecmp caches by the exact size and timestamps deliberately held constant here.
        repaired = src.read_bytes() == dst.read_bytes()
        assert repaired == (tool != "stock")
        print(tool, "restart bytes:", sent, "repaired equal-size equal-time corruption:", repaired)


with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
    root = Path(temp)
    setup(root)
    assert shutil.which("shh") == str(root / "shh")
    repositories(root)
    sync(root)
    if args.exec_local:
        interrupted_sync(root)
