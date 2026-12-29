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


def invoke(*args, expected=255):
    p = subprocess.run([client, *args], input=b"", capture_output=True, timeout=5)
    assert p.returncode == expected, (args[0], p.returncode)
    return p


with tempfile.TemporaryDirectory() as work, contextlib.chdir(work):
    assert b"shh pair NAME" in invoke("--help", expected=0).stdout
    assert b"not paired" in invoke("lab").stderr
    assert b"not paired" in invoke("cp", r"C:\fixture.bin", "lab:file").stderr
    assert b"not paired" in invoke("cp", "lab:file", "D:/folder/file").stderr
    assert b"invalid arguments" in invoke("cp", "alpha:file", "beta:file").stderr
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
    print("Native help, Windows copy paths, refusals and result descriptor passed")
