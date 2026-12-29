"""Disposable paired CLI checks. The loopback peer only echoes bytes."""
import contextlib
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid


client, peer = (Path(s).resolve(strict=True) for s in sys.argv[1:3])
windows = os.name == "nt"
payload = bytes(range(256)) * 387


def run(*args, data=b"", rc=255):
    p = subprocess.run([client, *args], input=data, capture_output=True, timeout=15)
    assert p.returncode == rc, (args[0], p.returncode, rc)
    return p


def receipt(request):
    with open("binary.in", "rb") as source, open("binary.out", "wb") as target, \
            open("binary.err", "wb") as err, open("receipt", "wb") as result:
        for fd, f in enumerate([source, target, err]):
            os.dup2(f.fileno(), fd, inheritable=True)
        fd = os.dup(result.fileno())
        os.set_inheritable(fd, True)
        args = ["shh", "--request", request, "--result-fd", str(fd), "lab", "--", "echo", "two words"]
        # Windows CRT spawn joins argv with spaces without adding argument quotes.
        if windows:
            args = [subprocess.list2cmdline([arg]) for arg in args]
        status = os.spawnv(os.P_WAIT, str(client), args)
        os.close(fd)
        return status


if len(sys.argv) > 3:
    sys.exit(receipt(sys.argv[3]))


def verify():
    os.environ["SHH_BIND"] = "127.0.0.1"
    if windows:
        path = ctypes.create_unicode_buffer(260)
        assert ctypes.windll.shell32.SHGetFolderPathW(None, 28, None, 0, path) == 0
        root = Path(path.value) / "SHH"
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = str(Path.cwd())
        root = Path.cwd() / ".shh"
    assert not os.path.lexists(root)
    assert b"Nothing sent" in run("pair", "lab", data=b"bad-input\n").stderr
    assert b"Nothing sent" in run("pair", "lab", data=b"x" * 10931).stderr
    assert not root.exists()
    with subprocess.Popen([peer], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            invite = proc.stdout.readline(10932)
            assert invite.startswith(b"shh1:") and invite.endswith(b"\n")
            paired = run("pair", "lab", data=invite, rc=0)
            assert not paired.stdout and invite.strip() not in paired.stderr and b"paired lab" in paired.stderr
            if windows:
                record = root / "alias-lab.dpapi"
                before = record.read_bytes()
                assert b"shh1:" not in before
            assert b"Nothing sent" in run("pair", "lab", data=invite).stderr
            assert b"descriptor" in run("--result-fd", "999", "lab", "echo").stderr
            print("Private input, pre-send refusals and durable pairing passed", flush=True)
            if windows:
                subprocess.run([sys.executable, Path(__file__).with_name("console_input.py"), client],
                               timeout=20, creationflags=subprocess.CREATE_NEW_CONSOLE, check=True)
                print("Hidden input, Ctrl-C and console mode restoration passed", flush=True)

            p = run("lab", "--", "echo", "two words", data=payload, rc=42)
            assert p.stdout == payload and p.stderr == b"x\x00\xff", (len(p.stdout), len(p.stderr))
            print("Fresh sign-in, binary pipes, short writes and EOF passed", flush=True)
            request = uuid.uuid4().hex
            Path("binary.in").write_bytes(payload)
            result = subprocess.run([sys.executable, __file__, client, peer, request], timeout=15)
            assert result.returncode == 42, result.returncode
            assert Path("binary.out").read_bytes() == payload
            assert Path("binary.err").read_bytes() == b"x\x00\xff"
            expected = {"id": request, "state": "exit", "code": 42}
            assert json.loads(Path("receipt").read_bytes()) == expected
            query = run("status", "lab", request, rc=0)
            assert json.loads(query.stdout) == expected
            print("Separate result descriptor and authenticated status passed", flush=True)
            cancelled = run("--request", uuid.uuid4().hex, "lab", "--", "cancel")
            assert not cancelled.stdout and b"unknown" in cancelled.stderr.lower()
            if windows:
                assert record.read_bytes() == before
            assert proc.poll() is None
            print("Lost post-opener response reported unknown, no replay", flush=True)
        finally:
            code = proc.poll()
            if code is not None:
                print("Fixture exited:", code, flush=True)
            else:
                proc.terminate()
            proc.wait(timeout=5)
            if windows and root.exists() and not root.is_junction():
                (root / "alias-lab.dpapi").unlink(missing_ok=True)
                root.rmdir()


with tempfile.TemporaryDirectory() as work, contextlib.chdir(work):
    verify()
