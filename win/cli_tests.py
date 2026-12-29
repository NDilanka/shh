"""Use only ephemeral fixtures and the executable passed by the test job."""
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


with tempfile.TemporaryDirectory() as work:
    os.chdir(work)
    assert b"shh pair NAME" in invoke("--help", expected=0).stdout
    assert b"not paired" in invoke("lab").stderr
    assert b"not paired" in invoke("cp", r"C:\fixture.bin", "lab:file").stderr
    assert b"not paired" in invoke("cp", "lab:file", "D:/folder/file").stderr
    assert b"invalid arguments" in invoke("cp", "alpha:file", "beta:file").stderr
    assert b"invalid arguments" in invoke("pair", "lab", "extra").stderr
    assert b"descriptor" in invoke("--result-fd", "2147483647", "lab", "true").stderr

    def redirect(spec):
        # cmd.exe passes numbered CRT descriptors to the native child.
        p = subprocess.run(["cmd.exe", "/d", "/c",
                            f"shh.exe --result-fd 3 lab -- echo test {spec}"],
                           env={**os.environ, "PATH": str(client.parent)},
                           input=b"", capture_output=True, timeout=5)
        assert p.returncode == 255 and not p.stdout, (p.returncode, len(p.stdout))
        return p

    Path("input").write_bytes(b"untouched")
    assert b"descriptor" in redirect("3<input").stderr
    assert Path("input").read_bytes() == b"untouched"
    assert b"not paired" in redirect("3>result.json").stderr
    receipt = Path("result.json").read_bytes()
    assert receipt.endswith(b"\n") and receipt.count(b"\n") == 1
    job = json.loads(receipt)
    assert re.fullmatch("[0-9a-f]{32}", job["id"]) and job["state"] == "connection"
    assert json.loads(invoke("status", "lab", job["id"]).stdout) == job
    print("Native help, Windows copy paths, refusals and result descriptor passed")
