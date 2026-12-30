"""Verify ambiguous plain commands keep only their own device cleanup pending."""

import argparse
import contextlib
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess as sp
import sys
import tempfile
import time

import end_to_end as e2e


SUPERVISOR = r"""
set -eu
shhd --listen "$1" & d=$!
trap 'kill "$d" 2>/dev/null || true' EXIT
while read -r action; do
    test "$action" = restart || exit 1
    kill -KILL "$d"
    wait "$d" 2>/dev/null || true
    shhd --listen "$1" & d=$!
done
"""


def wait_line(pipe, text):
    end = time.monotonic() + 8
    seen = []
    while time.monotonic() < end:
        if not select.select([pipe], [], [], max(0, end - time.monotonic()))[0]:
            break
        line = pipe.readline()
        e2e.require(line, "private host supervisor exited")
        if text in line:
            return
        seen.append(line)
    raise RuntimeError(f"host did not report {text!r}: {seen!r}")


def exercise(host, client, stack):
    with e2e.network(host.pid), socket.socket(type=socket.SOCK_DGRAM) as probe:
        probe.bind((e2e.HOST, 0))
        address = f"{e2e.HOST}:{probe.getsockname()[1]}"
    supervisor = host.start("-c", SUPERVISOR, "fixture", address, program="/bin/sh",
                            stdin=sp.PIPE, stdout=sp.DEVNULL, stderr=sp.PIPE, bufsize=0)
    stack.callback(e2e.stop, supervisor)
    listening = f"shhd: listening on {address}".encode()
    wait_line(supervisor.stderr, listening)

    def pair(alias):
        client.run("pair", alias, data=host.run("invite", "--allow", "exec").stdout)
        rows = [line.split() for line in host.run("devices").stdout.splitlines()
                if len(line.split()) >= 3 and line.split()[2].startswith(b"generation=")]
        return rows[-1][0].decode()

    damaged = pair("box")
    healthy = pair("other")
    job = secrets.token_hex(16)
    live = client.start("--request", job, "box", "exec 9>owned; flock 9; exec sleep 45",
                        stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    stack.callback(e2e.stop, live)
    lease = host.home / "owned"
    e2e.eventually(lambda: e2e.lease_held(lease))
    e2e.require(json.loads(client.run("status", "box", job).stdout)["state"] == "running",
                "ordinary command did not start or enter the ledger")
    supervisor.stdin.write(b"restart\n")
    wait_line(supervisor.stderr, listening)
    e2e.require(e2e.lease_held(lease), "the ordinary command did not survive the daemon crash")
    outcome = json.loads(client.run("status", "box", job).stdout)
    e2e.require(outcome == {"id": job, "state": "unknown"}, "crashed host left a settled outcome")
    remover = host.start("remove", damaged, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(e2e.stop, remover)
    e2e.require(client.run("other", "printf second-device").stdout == b"second-device",
                "unrelated device could not start a command during removal")
    _, failure = remover.communicate(timeout=9)
    e2e.require(remover.returncode == 255 and b"access revoked, cleanup incomplete" in failure,
                f"removal did not preserve uncertainty: exit {remover.returncode}, {failure!r}")
    e2e.require(e2e.lease_held(lease), "the check accidentally stopped the surviving command")
    client.run("box", "printf forbidden > forbidden", expected=255)
    e2e.require(not (host.home / "forbidden").exists(), "revoked access returned")

    supervisor.stdin.write(b"restart\n")
    wait_line(supervisor.stderr, b"command cleanup pending. A process may still be running.")
    wait_line(supervisor.stderr, listening)
    rows = host.run("devices").stdout
    e2e.require(damaged.encode() + b" cleanup pending " in rows and b"command cleanup pending" in rows,
                "restarting silently cleared the pending command")
    e2e.require(client.run("other", "printf still-authorized").stdout == b"still-authorized",
                "the pending device blocked other work after restart")
    host.run("remove", healthy)
    rows = host.run("devices").stdout
    e2e.require(healthy.encode() + b" removed " in rows and damaged.encode() + b" cleanup pending " in rows,
                "an unrelated settled ledger affected removal, or ambiguous cleanup was cleared")
    print("ok: a surviving command stayed unconfirmed across two daemon crashes; the other device ran and removed normally.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=e2e.BIN)
    args = parser.parse_args()
    e2e.BIN = args.build.resolve(strict=True)
    e2e.require(os.getuid() != 0, "run as an ordinary user")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, *sys.argv])
    e2e.require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
                "network namespace did not change")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base, e2e.cable() as peer, contextlib.ExitStack() as stack:
        host = e2e.Endpoint(Path(base), peer, "shhd")
        client = e2e.Endpoint(Path(base), 1, "shh")
        exercise(host, client, stack)


if __name__ == "__main__":
    main()
