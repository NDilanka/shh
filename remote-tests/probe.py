"""Independent functional controls for remote shells. No score or link simulation."""

import argparse
import hashlib
import json
import os
import pty
import random
import secrets
import select
import shlex
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import termios
import time
import uuid
from decimal import Decimal
from functools import partial
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stamp(executable):
    path = shutil.which(executable)
    if not path:
        raise FileNotFoundError(executable)
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def regression(metric, shh, ssh):
    """Call only for the same statistic on matched, correct runs."""
    shh, ssh = Decimal(str(shh)), Decimal(str(ssh))
    if metric == "count":
        return shh > ssh
    if metric == "throughput":
        return 0 < ssh and shh * 5 <= 4 * ssh
    floor = {"seconds": "0.1", "wire_bytes": "1024", "rss_mib": "4", "cpu_s": "0.1"}[metric]
    return shh - ssh >= Decimal(floor) and shh * 5 >= 6 * ssh


class Journal:
    def __init__(self, path, backend, hashes):
        self.path = path
        self.context = {"tool": backend, "sha256": hashes, "scored": False}

    def write(self, **fields):
        record = {**self.context, **fields, "monotonic_ns": time.monotonic_ns()}
        line = json.dumps(record, sort_keys=True) + "\n"
        with self.path.open("a", encoding="utf-8") as log:
            log.write(line)
            log.flush()
            os.fsync(log.fileno())
        print(line, end="", flush=True)

    def trial(self, job, check):
        key = str(uuid.uuid4())
        self.write(id=key, job=job, state="started")
        try:
            facts, faults = check()
        except BaseException as exc:
            self.write(id=key, job=job, state="stopped", reason=type(exc).__name__)
            raise
        self.write(id=key, job=job, state="failed" if faults else "passed",
                   facts=facts, faults=faults)
        return not faults


class Adapter:
    def __init__(self, cfg):
        self.cfg = cfg
        self.tool = cfg["tool"]

    def execute(self, args):
        if self.tool == "local":
            return args
        if self.tool == "shh":
            return [*self.cfg["client"], self.cfg["host"], "--", *args]
        return [*self.cfg["ssh"], self.cfg["host"], shlex.join(args)]

    def shell(self, command):
        if self.tool == "local":
            return ["/bin/sh", "-c", command]
        return [*self.cfg["client"], self.cfg["host"], command]

    def terminal(self):
        if self.tool == "local":
            return ["/bin/sh", "-i"]
        return [*self.cfg["terminal"], self.cfg["host"], *self.cfg.get("session", [])]

    def copy(self, src, dst, direction, resume=False):
        if self.tool == "local":
            return ["cp", "--", str(src), str(dst)], b""
        get = direction == "get"
        if self.tool == "sftp":
            op = ("re" if resume else "") + ("get" if get else "put")
            return [*self.cfg["copy"], self.cfg["host"]], f"{op} {src} {dst}\n".encode()
        extra = []
        if self.tool == "rsync" and resume:
            extra = ["--partial", "--append-verify"]
        host = self.cfg["host"] + ":"
        a = (host if get else "") + str(src)
        b = ("" if get else host) + str(dst)
        return [*self.cfg["copy"], *extra, a, b], b""


def run(argv, stdin=b""):
    return sp.run(argv, input=stdin, capture_output=True, timeout=30, check=False)


def audit_exec(result, stdout, stderr, status, ledger, actions):
    observed = ledger.read_bytes().splitlines() if ledger.is_file() else []
    facts = {"status": result.returncode, "expected_status": status,
             "actions": len(observed), "expected_actions": len(actions)}
    faults = []
    for name, got, want in (("stdout", result.stdout, stdout), ("stderr", result.stderr, stderr)):
        facts[name] = {"size": len(got), "expected_size": len(want),
                       "digest": digest(got), "expected_digest": digest(want)}
        if got != want:
            faults.append(name)
    if result.returncode != status:
        faults.append("status")
    if observed != actions:
        faults.append("actions")
    return facts, faults


def audit_copy(result, dst, payload):
    present = dst.is_file() and not dst.is_symlink()
    got = dst.read_bytes() if present else b""
    facts = {"status": result.returncode, "present": present, "size": len(got),
             "expected_size": len(payload), "digest": digest(got),
             "expected_digest": digest(payload)}
    faults = []
    if result.returncode != 0:
        faults.append("copy-status")
    if not present or got != payload:
        faults.append("destination")
    return facts, faults


def execution(adapter, base, data, status, fault=None, shell=False):
    marker = secrets.token_hex(16).encode()
    ledger = base / uuid.uuid4().hex
    arguments = ["", "a b", "new\nline", "a'b", '"', "café", "%", "--", "$HOME"]
    remote = [
        "python3", "-c",
        ("import sys,json\n"
        "data=sys.stdin.buffer.read()\n"
        "with open(sys.argv[1],'ab') as log:\n"
        "    log.write((sys.argv[2]+'\\n').encode())\n"
        "sys.stdout.buffer.write(data)\n"
        "sys.stderr.buffer.write(json.dumps(sys.argv[4:]).encode()+data[::-1])\n"
        "sys.exit(int(sys.argv[3]))"), str(ledger), marker.decode(), str(status), *arguments
    ]
    command = adapter.shell(shlex.join(remote)) if shell else adapter.execute(remote)
    result = run(command, data)
    if fault == "repeat":
        result = run(command, data)
    elif fault == "byte":
        result.stdout = result.stdout[:-1]
    elif fault == "status":
        result.returncode = (result.returncode + 1) % 256
    return audit_exec(result, data, json.dumps(arguments).encode()+data[::-1],
                      status, ledger, [marker])


def transfer(adapter, base, data, direction, fault=None):
    src = base / uuid.uuid4().hex
    dst = base / uuid.uuid4().hex
    src.write_bytes(data)
    command, stdin = adapter.copy(src, dst, direction)
    if fault == "lie":
        command = ["printf", "copied\n"]
    if fault == "short":
        dst.write_bytes(data[:-1])
        command = ["printf", "copied\n"]
    return audit_copy(run(command, stdin), dst, data)


class Terminal:
    def __init__(self, command):
        import pyte

        self.screen = pyte.Screen(100, 32)
        self.stream = pyte.ByteStream(self.screen)
        self.master, self.slave = pty.openpty()
        termios.tcsetwinsize(self.slave, (32, 100))
        self.saved = termios.tcgetattr(self.slave)

        self.proc = sp.Popen(["setsid", "--ctty", *command], stdin=self.slave,
                             stdout=self.slave, stderr=self.slave)

    def wait_for(self, marker, timeout):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if marker in "\n".join(self.screen.display):
                return True
            if self.proc.poll() is not None:
                return False
            if select.select([self.master], [], [], 0.05)[0]:
                self.stream.feed(os.read(self.master, 65536))
        return False

    def close(self):
        try:
            if self.proc.poll() is None:
                os.write(self.master, b"exit\r")
                try:
                    self.proc.wait(timeout=3)
                except sp.TimeoutExpired:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                    self.proc.wait()
            return self.saved == termios.tcgetattr(self.slave)
        finally:
            os.close(self.master)
            os.close(self.slave)


def terminal(adapter, base):
    session = Terminal(adapter.terminal())
    proof = secrets.token_hex(8)
    log = base / uuid.uuid4().hex
    answer = f"DONE{proof}"
    faults = []
    try:
        # The challenge text as typed must not match the output, even with local echo.
        os.write(session.master, f"printf 'DONE%s\\n' {proof}; stty size > {log}\r".encode())
        visible = session.wait_for(answer, 15)
        if not visible:
            faults.append("response")
    finally:
        if not session.close():
            faults.append("terminal-modes")
    geometry = log.read_text().strip() if log.exists() else ""
    if geometry != "32 100":
        faults.append("geometry")
    return {"confirmed": visible, "geometry": geometry}, faults


def selftest(base, journal):
    adapter = Adapter({"tool": "local"})
    cases = [("control", None, []), ("drop-byte", "byte", ["stdout"]),
             ("repeated-command", "repeat", ["actions"]),
             ("wrong-exit", "status", ["status"]),
             ("copy-control", "copy", []), ("false-copied", "lie", ["destination"]),
             ("short-copy", "short", ["destination"])]
    passed = True
    payload = bytes(range(256)) * 259
    for name, fault, expected in cases:
        def check(fault=fault, expected=expected):
            if fault in ("copy", "lie", "short"):
                facts, faults = transfer(adapter, base, payload, "get", fault)
            else:
                facts, faults = execution(adapter, base, payload, 37, fault)
            facts.update(expected=expected, observed=faults)
            return facts, [] if faults == expected else ["judge"]
        passed &= journal.trial(name, check)
    return passed


def verify_adapter(cfg, hashes):
    if not hashes or hashes != cfg["hashes"]:
        raise ValueError("unexpected binary hashes")
    if cfg["tool"] == "shh":
        if not {"client", "server"} <= hashes.keys():
            raise ValueError("both supplied build hashes required")
        for name in ("client", "terminal", "copy"):
            if name in cfg and stamp(cfg[name][0]) != hashes["client"]:
                raise ValueError("client differs from expected build")
        if any(shutil.which(exe) for exe in ("ssh", "sshd", "scp", "sftp")):
            raise ValueError("requires an SSH-free fixture")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", required=True, type=Path)
    parser.add_argument("--fixture", type=Path,
                        help="Private lab adapter. Without this, only run local planted faults.")
    parser.add_argument("--sweep-status", action="store_true")
    args = parser.parse_args()
    if args.fixture is None:
        with tempfile.TemporaryDirectory() as temp:
            journal = Journal(args.log, "selftest", {"python": stamp(sys.executable)})
            return selftest(Path(temp), journal)

    if os.getuid() == 0:
        parser.error("run probes as the disposable unprivileged user")
    cfg = json.loads(args.fixture.read_text())
    adapter = Adapter(cfg)
    hashes = {k: stamp(v) for k, v in cfg["programs"].items()}
    verify_adapter(cfg, hashes)
    journal = Journal(args.log, adapter.tool, hashes)
    passed = True
    with tempfile.TemporaryDirectory(dir=cfg["scratch"]) as temp:
        base = Path(temp)
        for job in cfg["jobs"]:
            rng = random.Random(f"{cfg['seed']}:{job}")
            if job == "terminal":
                passed &= journal.trial(job, lambda: terminal(adapter, base))
            elif job == "exec":
                for shell in (False, True):
                    status = rng.randrange(1, 255)
                    data = bytes(range(256)) + rng.randbytes(128 * 1024)
                    passed &= journal.trial("shell-string" if shell else "argv",
                                            partial(execution, adapter, base, data, status, shell=shell))
                if args.sweep_status:
                    for status in range(256):
                        passed &= journal.trial("status", partial(execution, adapter, base, b"", status))
            elif job == "copy":
                for direction in ("put", "get"):
                    for size in (0, 256 * 1024 + 9):
                        data = rng.randbytes(size)
                        passed &= journal.trial(direction, partial(transfer, adapter, base, data, direction))
            else:
                parser.error(f"unknown job: {job}")
    return passed


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
