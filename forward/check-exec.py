"""Integration tests for the disposable local fixture; no real user data."""

import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


binary = str(Path(sys.argv[1]).resolve())


def check(args, data=b"", status=0, out=b"", err=b""):
    r = subprocess.run([binary, *args], input=data, capture_output=True, timeout=10)
    if (r.returncode, r.stdout, r.stderr) != (status, out, err):
        raise AssertionError((args, r.returncode, len(r.stdout), r.stderr[:120]))


with tempfile.TemporaryDirectory() as home:
    os.environ["HOME"] = home
    data = bytes(range(256)) * 4096
    words = ["", "a b", 'c"d', "e'f", "g\nh", "$HOME", "; :"]
    check(["argv", "printf", "<%s>", *words], out="".join(f"<{w}>" for w in words).encode())
    check(["shell", "test ! -t 0 && test ! -t 1 && test ! -t 2"])
    check(["argv", "cat"], data, out=data)
    check(["shell", "cat >&2; printf eof"], data, out=b"eof", err=data)
    check(["shell", "exec 0<&-; printf done"], data, out=b"done")
    check(["shell", "(sleep .04; printf later; printf err >&2)& printf first; exit 3"],
          status=3, out=b"firstlater", err=b"err")
    check(["shell", "kill -TERM $$"], status=143, err=b"shh: remote signal 15\n")
    check(["argv", "no-such-command-in-fixture"], status=255,
          err=b"shh: command was refused or could not start\n")
    for code in range(256):
        check(["shell", f"exit {code}"], status=code)
    count = Path(home) / "runs"
    q = shlex.quote(str(count))
    check(["cut", f"echo start >> {q}; printf running; sleep 2; echo commit >> {q}"],
          status=255, err=b"shh: exec failed, remote result unknown\n")
    assert count.read_text() == "start\n"
    print("argv, streams, EOF, early exit, background writer, signal and 256 statuses passed")
    if "--large" in sys.argv:
        expected = hashlib.sha256()
        with subprocess.Popen([binary, "shell", "sha256sum"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            for _ in range(1024):
                p.stdin.write(data)
                expected.update(data)
            out, err = p.communicate(timeout=10)
            assert (p.returncode, out, err) == (0, f"{expected.hexdigest()}  -\n".encode(), b"")
        print("1 GiB piped through stdin verified by remote digest")
    # Give a surviving command time to reach its second effect.
    import time
    time.sleep(2.1)
    assert count.read_text() == "start\n"
    print("cut: one start and no commit")
