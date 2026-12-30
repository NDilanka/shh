#!/usr/bin/env python3
"""Exercise the actual Linux commands against new and frozen peers (private loopback)."""

from contextlib import contextmanager
import errno
import fcntl
import hashlib
import os
from pathlib import Path
import pty
import re
import select
import signal
import subprocess
import sys
import termios
import time


build, legacy, root = map(Path, sys.argv[1:4])
preload = Path(sys.argv[4]) if len(sys.argv) == 5 else None
assert os.geteuid() == 28970
assert [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]
os.umask(0o077)
new_host, old_host, client, old_client = (root / n for n in ("new", "old", "new-client", "old-client"))
for home in (new_host, old_host, client, old_client):
    home.mkdir(mode=0o700)


def env(home):
    return {"HOME": str(home), "SHELL": "/bin/sh", "PATH": "/usr/bin:/bin"}


def call(tree, home, binary, *args, data=None, expected=0):
    r = subprocess.run([str(tree / binary), *args], input=data, capture_output=True,
                       env=env(home), timeout=20)
    if r.returncode != expected:
        raise AssertionError((binary, args, r.returncode, r.stderr))
    return r


@contextmanager
def serving(tree, home, port=0, hook=None):
    with (home / "daemon.log").open("w+b") as output:
        daemon = subprocess.Popen([str(tree / "shhd"), "--listen", f"127.0.0.1:{port}"],
                                  stdout=output, stderr=output, env={**env(home), **(hook or {})})
        try:
            for _ in range(120):
                assert daemon.poll() is None
                listening = re.search(rb"127\.0\.0\.1:(\d+)", os.pread(output.fileno(), 4096, 0))
                if listening:
                    break
                time.sleep(.025)
            else:
                raise AssertionError("no loopback listener")
            yield daemon, int(listening[1])
        finally:
            if daemon.poll() is None:
                daemon.kill()
                daemon.wait(timeout=5)


def invite(tree, host):
    code = call(tree, host, "shhd", "invite", "--allow", "exec").stdout
    assert code.startswith(b"shh1:")
    return code


def devices(tree, host):
    text = call(tree, host, "shhd", "devices").stdout
    return set(re.findall(rb"(?m)^[0-9a-f]{64}(?=\s)", text))


def pair(tree, home, name, code, expected=0):
    return call(tree, home, "shh", "pair", name, data=code, expected=expected).stderr


def alias(home, name):
    return home / ".shh" / f"alias-{name}.cbor"


def hook(event, leaf, count, error=False):
    settings = dict(LD_PRELOAD=str(preload), SHH_TEST_EVENT=event, SHH_TEST_LEAF=leaf, SHH_TEST_COUNT=str(count))
    if error:
        settings["SHH_TEST_SYNC_ERROR"] = "1"
    return settings


def stopped_then_kill(proc):
    stop = time.monotonic() + 8
    while time.monotonic() < stop:
        pid, status = os.waitpid(proc.pid, os.WNOHANG | os.WUNTRACED)
        if pid:
            if not os.WIFSTOPPED(status):
                proc.returncode = os.waitstatus_to_exitcode(status)
                raise AssertionError(("process exited before crash checkpoint", proc.returncode))
            assert os.WSTOPSIG(status) == signal.SIGSTOP
            proc.kill()
            assert proc.wait(timeout=5) == -signal.SIGKILL
            return
        time.sleep(.01)
    raise AssertionError("no crash checkpoint")


@contextmanager
def attempting(name, code, probe=None):
    proc = subprocess.Popen([str(build / "shh"), "pair", name], env={**env(client), **(probe or {})},
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        proc.stdin.write(code)
        proc.stdin.close()
        proc.stdin = None
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)


@contextmanager
def clearing(name):
    master, slave = pty.openpty()

    def control_terminal():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen([str(build / "shh"), "pair-clear", name], env=env(client),
                            stdin=slave, stdout=slave, stderr=slave, preexec_fn=control_terminal)
    os.close(slave)
    transcript = bytearray()

    def read_until(marker):
        deadline = time.monotonic() + 5
        while marker not in transcript and time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            try:
                new = os.read(master, 8192)
            except OSError as e:
                if e.errno != errno.EIO:
                    raise
                break
            if not new:
                break
            transcript.extend(new)
        assert marker in transcript, bytes(transcript)
        return bytes(transcript)

    try:
        prompt = read_until(b"Type clear to continue: ")
        assert b"This does not revoke the device" in prompt and b"A backup may still hold its key" in prompt
        yield master, proc, read_until
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        os.close(master)


with serving(build, new_host), serving(legacy, old_host):
    assert b"invalid invitation" in pair(build, client, "mistyped", b"shh1:bad\n", 255)
    assert not (client / ".shh").exists()
    spent = invite(build, new_host)
    pair(build, client, "first", spent)
    member = devices(build, new_host)
    refused = pair(build, client, "retry", spent, 255)
    assert b"confirmed retry was not enrolled" in refused and b"use the same name" in refused
    assert devices(build, new_host) == member and not alias(client, "retry").exists()
    pair(build, client, "retry", invite(build, new_host))
    assert len(devices(build, new_host) - member) == 1
    assert call(build, client, "shh", "retry", "--", "/bin/sh", "-c",
                "printf exact-pair-marker").stdout == b"exact-pair-marker"
    assert b"already paired" in call(build, client, "shh", "pair-clear", "retry", expected=255).stderr
    assert alias(client, "retry").exists()

    old_spent = invite(legacy, old_host)
    pair(build, client, "frozen-first", old_spent)
    frozen_ids = devices(legacy, old_host)
    assert b"name is still reserved" in pair(build, client, "pending", old_spent, 255)
    reserved = hashlib.sha256(alias(client, "pending").read_bytes()).digest()
    old_unused = invite(legacy, old_host)
    assert b"name is still reserved" in pair(build, client, "pending", old_unused, 255)
    assert devices(legacy, old_host) == frozen_ids
    assert hashlib.sha256(alias(client, "pending").read_bytes()).digest() == reserved

    different = invite(build, new_host)
    assert b"another machine. Nothing sent" in pair(build, client, "pending", different, 255)
    assert hashlib.sha256(alias(client, "pending").read_bytes()).digest() == reserved
    pair(build, client, "uses-different", different)

    assert b"interactive terminal" in call(build, client, "shh", "pair-clear", "pending", expected=255).stderr
    with clearing("pending") as (terminal, proc, read_until):
        counted = devices(legacy, old_host)
        assert b"another pairing action is using pending" in pair(build, client, "pending", old_unused, 255)
        assert devices(legacy, old_host) == counted
        os.write(terminal, b"no\n")
        read_until(b"nothing cleared")
        assert proc.wait(timeout=5) == 255 and alias(client, "pending").exists()
    with clearing("pending") as (terminal, proc, read_until):
        os.write(terminal, b"clear\n")
        read_until(b"Check shhd devices")
        assert proc.wait(timeout=5) == 0
    assert devices(legacy, old_host) == frozen_ids and not alias(client, "pending").exists()
    pair(build, client, "pending", old_unused)

    old_client_spent = invite(build, new_host)
    pair(legacy, old_client, "seed", old_client_spent)
    ids = devices(build, new_host)
    assert b"name is reserved" in pair(legacy, old_client, "no-recovery", old_client_spent, 255)
    old_record = hashlib.sha256(alias(old_client, "no-recovery").read_bytes()).digest()
    old_client_fresh = invite(build, new_host)
    assert b"cannot reserve no-recovery" in pair(legacy, old_client, "no-recovery", old_client_fresh, 255)
    assert hashlib.sha256(alias(old_client, "no-recovery").read_bytes()).digest() == old_record
    assert devices(build, new_host) == ids
    pair(legacy, old_client, "other-name", old_client_fresh)

    if preload:
        for name, event, leaf, count, enrolled, use_spent in (
            ("before-key", "rename", "pair-before-key.json", 1, False, False),
            ("after-key", "link", "alias-after-key.cbor", 1, False, False),
            ("before-send", "rename", "pair-before-send.json", 2, False, False),
            ("after-confirm", "rename", "pair-after-confirm.json", 3, True, False),
            ("before-unlink", "rename", "pair-before-unlink.json", 3, False, True),
            ("after-unlink", "unlink", "alias-after-unlink.cbor", 1, False, True),
        ):
            ids = devices(build, new_host)
            code = spent if use_spent else invite(build, new_host)
            with attempting(name, code, hook(event, leaf, count)) as proc:
                stopped_then_kill(proc)
            assert len(devices(build, new_host) - ids) == int(enrolled)
            fresh = invite(build, new_host)
            if enrolled:
                assert b"already paired" in pair(build, client, name, fresh, 255)
                pair(build, client, "new-after-confirm", fresh)
            else:
                pair(build, client, name, fresh)
            assert len(devices(build, new_host) - ids) == int(enrolled) + 1

if preload:
    host = root / "crash-host"
    host.mkdir(mode=0o700)
    with serving(build, host, hook=hook("rename", "host.json", 3)) as (daemon, port):
        code = invite(build, host)
        with attempting("host-crash", code) as proc:
            stopped_then_kill(daemon)
            assert proc.wait(timeout=16) == 255 and b"name is still reserved" in proc.stderr.read()
        committed = devices(build, host)
        assert len(committed) == 1
    with serving(build, host, port):
        fresh = invite(build, host)
        assert b"already paired" in pair(build, client, "host-crash", fresh)
        assert devices(build, host) == committed
        pair(build, client, "still-unused", fresh)

    host = root / "cancel-crash-host"
    host.mkdir(mode=0o700)
    with serving(build, host, hook=hook("rename", "host.json", 3)) as (daemon, port):
        first = invite(build, host)
        with attempting("cancel-crash", first, hook("rename", "pair-cancel-crash.json", 2)) as proc:
            stopped_then_kill(proc)
        fresh = invite(build, host)
        with attempting("cancel-crash", fresh) as proc:
            stopped_then_kill(daemon)
            assert proc.wait(timeout=16) == 255 and b"name is still reserved" in proc.stderr.read()
        assert not devices(build, host)
        assert alias(client, "cancel-crash").exists()
    with serving(build, host, port):
        assert not devices(build, host)
        pair(build, client, "cancel-crash", invite(build, host))
        assert len(devices(build, host)) == 1

    host = root / "flush-error-host"
    host.mkdir(mode=0o700)
    with serving(build, host, hook=hook("rename", "host.json", 3, error=True)):
        code = invite(build, host)
        with attempting("before-flush-error", code, hook("rename", "pair-before-flush-error.json", 2)) as proc:
            stopped_then_kill(proc)
        new = invite(build, host)
        assert b"name is still reserved" in pair(build, client, "before-flush-error", new, 255)
        assert not devices(build, host) and alias(client, "before-flush-error").exists()
        pair(build, client, "before-flush-error", new)
        assert len(devices(build, host)) == 1
    print("SIGKILL at six local sync boundaries, host enrollment and host cancellation passed; a failed flush did not free the name.")

print("Fresh same-name retry, exact host marker, local-only clear, wrong-pin refusal and both frozen peer directions passed.")
