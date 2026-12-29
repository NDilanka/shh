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


def submit(job, *args, op="submit", data=b"", full=False):
    with tempfile.TemporaryFile() as result:
        fd = result.fileno()
        p = subprocess.run([binary, op, store, job, str(fd), *args], input=data,
                           pass_fds=(fd,), capture_output=True, timeout=8)
        result.seek(0)
        lines = result.readlines()
        assert len(lines) == 1, (p.returncode, p.stderr)
        record = json.loads(lines[0])
        assert record["id"] == job
        if full:
            assert p.returncode == 255 and not p.stdout
            assert b"command ledger full" in p.stderr and record["state"] == "refused"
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

    job = secrets.token_hex(16)
    marker = secrets.token_hex(24)
    stdin = secrets.token_bytes(48)
    args = ["/bin/sh", "-c", 'printf %s "$1"; cat', "fixture", marker]
    assert submit(job, *args, data=stdin)[1] == marker.encode() + stdin
    for path in store.iterdir():
        raw = path.read_bytes()
        assert len(raw) in (33, 35)
        assert marker.encode() not in raw and stdin not in raw and b"printf" not in raw
    old = secrets.token_hex(16)
    legacy = store / f"test-device.1.{old}"
    old_cmd = b"\x01printf legacy\x00"
    original = b"\x01" + len(old_cmd).to_bytes(2) + old_cmd + b"\x01\x00"
    legacy.write_bytes(original)
    legacy.chmod(0o600)
    assert query(old)["state"] == "unknown"
    assert submit(old, "printf legacy")[1:] == (b"", dict(id=old, state="unknown"))
    assert legacy.read_bytes() == original
    for index in range(4095 - len(list(store.iterdir()))):
        (store / f"slot-{index}").touch(mode=0o600)
    final = Path(home) / "final"
    cmd = f"echo effect >> {shlex.quote(str(final))}"
    ids = [secrets.token_hex(16) for _ in range(12)]
    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        results = list(pool.map(lambda key: submit(key, cmd), ids))
    states = [item[2]["state"] for item in results]
    assert states.count("exit") == 1 and states.count("refused") == 11, states
    assert final.read_text() == "effect\n"
    winner = ids[states.index("exit")]
    assert query(winner)["code"] == 0
    denied = secrets.token_hex(16)
    submit(denied, "printf unexpected", full=True)
    assert query(denied)["state"] == "unknown"
    assert query(job)["code"] == 0 and submit(job, *args)[1] == b""
    assert len(list(store.iterdir())) == 4096
    assert submit(secrets.token_hex(16), "printf admitted", op="expanded")[1] == b"admitted"
    assert len(list(store.iterdir())) == 4097
    assert submit(winner, cmd, op="expanded")[2]["code"] == 0
    assert final.read_text() == "effect\n" and legacy.read_bytes() == original
    print("no argument, stdin or output marker in new receipts; old format unchanged and unknown")
    print("12 distinct IDs raced for 1 slot: 1 write, 11 refused; query and in-place expansion passed")
