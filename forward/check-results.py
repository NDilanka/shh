"""Verify durable outcomes independently across processes and transport resets."""

import concurrent.futures
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import tempfile


binary = str(Path(sys.argv[1]).resolve())


def query(job):
    p = subprocess.run([binary, "status", store, job], stdin=subprocess.DEVNULL,
                       capture_output=True, check=True, timeout=5)
    record = json.loads(p.stdout)
    assert record["id"] == job
    return record


def submit(job, *args, op="submit"):
    with tempfile.TemporaryFile() as result:
        fd = result.fileno()
        p = subprocess.run([binary, op, store, job, str(fd), *args], input=b"",
                           pass_fds=(fd,), capture_output=True, timeout=8)
        result.seek(0)
        lines = result.readlines()
        assert len(lines) == 1, (p.returncode, p.stderr)
        record = json.loads(lines[0])
        assert record["id"] == job
        return p.returncode, p.stdout, record


with tempfile.TemporaryDirectory() as home:
    os.environ["HOME"] = home
    store = Path(home) / "records"
    store.mkdir(mode=0o700)
    absent = secrets.token_hex(16)
    assert query(absent)["state"] == "unknown" and not list(store.iterdir())
    for code in (0, 255):
        job = secrets.token_hex(16)
        log = Path(home) / job
        cmd = f"echo receipt >> {shlex.quote(str(log))}; printf 'receipt 0'; exit {code}"
        result = dict(id=job, state="exit", code=code)
        assert submit(job, cmd) == (code, b"receipt 0", result)
        assert query(job) == result
        assert submit(job, cmd) == (code, b"", result)
        assert submit(job, "true")[2]["state"] == "refused"
        assert log.read_text() == "receipt\n"
    assert submit(secrets.token_hex(16), "kill -TERM $$")[2]["signal"] == 15
    assert submit(secrets.token_hex(16), "/no-such-fixture-program", "x")[2]["state"] == "not_started"
    print("result fd: exit 0, exit 255, signal, not_started, missing and conflict passed")

    job = secrets.token_hex(16)
    log = Path(home) / "starts"
    cmd = f"echo started >> {shlex.quote(str(log))}; printf submitted; sleep .4; exit 42"
    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        attempts = list(pool.map(lambda _: submit(job, cmd), range(12)))
    assert sum(out == b"submitted" for _, out, _ in attempts) == 1
    assert {rec["state"] for _, _, rec in attempts} == {"running", "exit"}
    assert log.read_text() == "started\n"
    assert query(job) == dict(id=job, state="exit", code=42)
    print("12 simultaneous submissions, one start")

    job = secrets.token_hex(16)
    log = Path(home) / "written"
    cmd = f"echo effect >> {shlex.quote(str(log))}; printf 'receipt 0'; exec sleep 15"
    assert submit(job, cmd, op="drop") == (255, b"", dict(id=job, state="unknown"))
    result = query(job)
    assert result["state"] == "signal" and result["signal"] in (1, 9), result
    assert query(job) == result and submit(job, cmd)[2] == result
    assert log.read_text() == "effect\n"
    print("drop after write: unknown then recorded signal, one effect")

    # Simulate a daemon dying with the durable claim but no terminal receipt.
    record, = store.glob(f"*.{job}")
    assert (record.stat().st_mode & 0o777) == 0o600
    with record.open("rb+") as f:
        f.truncate(record.stat().st_size - 2)
    assert query(job)["state"] == "unknown"
    assert submit(job, cmd)[2]["state"] == "unknown"
    assert log.read_text() == "effect\n"
    print("abandoned durable claim: unknown, never relaunched")
