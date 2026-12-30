"""Use only ephemeral fixtures and the executable passed by the test job."""
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


client = Path(sys.argv[1]).resolve(strict=True)


def invoke(*args, expected=255, env=None):
    p = subprocess.run([client, *args], input=b"", capture_output=True, timeout=5, env=env)
    assert p.returncode == expected, (args[0], p.returncode)
    return p


with tempfile.TemporaryDirectory() as work, contextlib.chdir(work):
    help_text = invoke("--help", expected=0).stdout
    assert b"shh pair NAME" in help_text and b"shh attach NAME ID" in help_text
    assert b"Windows preview" in help_text and b"shh cp FROM" in help_text
    assert b"not paired" in invoke("lab").stderr
    for path in (r"C:\fixture.bin", "D:/folder/file", "file"):
        assert b"lab is not paired" in invoke("cp", path, "lab:file").stderr
        assert b"lab is not paired" in invoke("cp", "lab:file", path).stderr
    for path in ("C:relative", "X:", r"\\server\share", "also:remote"):
        for src, dst in ((path, "lab:file"), ("lab:file", path)):
            invalid = invoke("cp", src, dst)
            assert not invalid.stdout
            assert b"invalid Windows copy paths" in invalid.stderr and b"Nothing sent." in invalid.stderr
    for args in [("cp", "--check", "lab:file", "out"), ("-N", "-L", "4023:127.0.0.1:4024", "lab"),
                 ("--tool", "lab", "true")]:
        disabled = invoke(*args)
        assert not disabled.stdout and b"not available on Windows. Nothing sent." in disabled.stderr
    no_home = dict(os.environ, SHH_BIND="not an address")
    no_home.pop("HOME", None)
    for args in [("import",), ("import", "lab"), ("pair", "lab", "--confirm-address", "127.0.0.1")]:
        disabled = invoke(*args, env=no_home)
        assert not disabled.stdout and b"not available on Windows. Nothing sent." in disabled.stderr
    assert b"not paired" in invoke("import", "--", "true").stderr
    assert b"invalid arguments" in invoke("pair", "lab", "extra").stderr
    assert b"descriptor" in invoke("--result-fd", "2147483647", "lab", "true").stderr
    invalid = invoke("--request", "a" * 32, "--result-fd", "999", "lab", "--", "echo", "test")
    assert not invalid.stdout and b"descriptor" in invalid.stderr and b"Nothing ran" in invalid.stderr

    def redirect(name, mode):
        # A CRT-aware launcher must pass the descriptor table, not just a
        # handle list: Windows has no process-wide POSIX descriptor numbers.
        with open(name, mode) as output, open("diagnostic", "wb") as error:
            fd = os.dup(output.fileno())
            saved = os.dup(2)
            try:
                os.dup2(error.fileno(), 2)
                os.dup2(output.fileno(), fd, inheritable=True)
                rc = os.spawnv(os.P_WAIT, str(client), ["shh", "--result-fd", str(fd), "lab", "true"])
                assert rc == 255, rc
            finally:
                os.dup2(saved, 2)
                os.close(saved)
                os.close(fd)
        return Path("diagnostic").read_bytes()

    Path("input").write_bytes(b"untouched")
    assert b"descriptor" in redirect("input", "rb")
    assert Path("input").read_bytes() == b"untouched"
    message = redirect("result.json", "wb")
    assert b"not paired" in message, message
    receipt = Path("result.json").read_bytes()
    assert receipt.endswith(b"\n") and receipt.count(b"\n") == 1
    job = json.loads(receipt)
    assert re.fullmatch("[0-9a-f]{32}", job["id"]) and job["state"] == "connection"
    assert json.loads(invoke("status", "lab", job["id"]).stdout) == job
    print("Native help, copy paths, disabled modes, refusals and result descriptor passed")
