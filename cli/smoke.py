"""Local CLI contract tests. No network, stored identities or real home."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


BIN = Path(__file__).resolve().parents[1] / "build"


def invoke(program, *args, fds=(), expected=255):
    p = subprocess.run([BIN / program, *args], input=b"", capture_output=True,
                       pass_fds=fds, timeout=5)
    assert p.returncode == expected, (program, p.returncode, p.stderr)
    return p


with tempfile.TemporaryDirectory() as home:
    os.chdir(home)
    os.environ["HOME"] = home
    assert b"shh pair NAME" in invoke("shh", "--help", expected=0).stdout
    assert b"shhd invite" in invoke("shhd", "--help", expected=0).stdout
    assert b"not paired" in invoke("shh", "mybox").stderr
    assert b"\x1b" not in invoke("shh", "bad\x1b[31m").stderr
    assert b"do-not-print" not in invoke("shh", "pair", "lab", "do-not-print").stderr
    assert b"descriptor" in invoke("shh", "--result-fd", "999", "lab", "true").stderr
    with open(os.devnull, "rb") as reader:
        fd = reader.fileno()
        assert b"descriptor" in invoke("shh", "--result-fd", str(fd), "lab", "true", fds=(fd,)).stderr
    with tempfile.TemporaryFile() as result:
        fd = result.fileno()
        p = invoke("shh", "--result-fd", str(fd), "lab", "--", "touch", "marker", fds=(fd,))
        assert not p.stdout and b"not paired" in p.stderr and not Path("marker").exists()
        result.seek(0)
        job = json.load(result)
        assert re.fullmatch("[0-9a-f]{32}", job["id"]) and job["state"] == "connection"
        assert json.loads(invoke("shh", "status", "lab", job["id"]).stdout) == job
    reader, writer = os.pipe()
    os.close(reader)
    try:
        p = invoke("shh", "--result-fd", str(writer), "lab", "true", fds=(writer,))
        assert b"could not write" in p.stderr
    finally:
        os.close(writer)
    assert invoke("exec-local", "argv", "printf", "<%s>", "a b", "", expected=0).stdout == b"<a b><>"
    Path("host").mkdir()
    Path("file").write_bytes(bytes(range(256)))
    invoke("copy-local", "file", "box:stored", expected=0)
    invoke("copy-local", "box:stored", "received", expected=0)
    assert Path("file").read_bytes() == Path("host/stored").read_bytes() == Path("received").read_bytes()
print("CLI refusals, result descriptors, local exec and copy fixtures passed")
