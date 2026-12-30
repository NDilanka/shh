"""Use the exact frozen worker across a candidate host update, on a private cable."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import pty
import re
import select
import socket
import subprocess as sp
import tempfile
import termios
import time

import end_to_end
from end_to_end import Endpoint, HOST, bindings, cable, controlling_tty, eventually, network, require, stop


SUPERVISOR = r'''
set -eu
shhd --listen "$1" & d=$!
trap 'kill "$d" 2>/dev/null || true' EXIT
while read -r action; do
    case "$action" in
        scan)
            /candidate/shhd terminal-workers --json > inventory
            echo scanned
            ;;
        switch)
            kill -KILL "$d"
            wait "$d" 2>/dev/null || true
            /candidate/shhd --listen "$1" & d=$!
            ;;
    esac
done
'''


def line(pipe, wanted):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if select.select([pipe], [], [], 0.1)[0]:
            got = pipe.readline()
            require(got, "host supervisor stopped")
            if got.strip() == wanted:
                return
    raise RuntimeError(f"host did not report {wanted!r}")


def console(client, stack, *args):
    master, slave = pty.openpty()
    stack.callback(os.close, master)
    try:
        termios.tcsetwinsize(slave, (28, 94))
        process = client.start(*args, stdin=slave, stdout=slave, stderr=slave, preexec_fn=controlling_tty)
    finally:
        os.close(slave)
    stack.callback(stop, process)
    return master, process


def screen(master, pattern):
    seen = bytearray()

    def received():
        if select.select([master], [], [], 0.05)[0]:
            seen.extend(os.read(master, 16384))
        return re.search(pattern, seen)

    eventually(received, timeout=6)
    return re.search(pattern, bytes(seen))


def exercise(host, client, stack, candidate, frozen):
    host.sandbox.extend(bindings({
        "/candidate/shhd": candidate / "shhd",
        "/candidate/shh-term-worker": candidate / "shh-term-worker",
    }))
    with network(host.pid), socket.socket(type=socket.SOCK_DGRAM) as probe:
        probe.bind((HOST, 0))
        address = f"{HOST}:{probe.getsockname()[1]}"
    daemon = host.start("-c", SUPERVISOR, "fixture", address, program="/bin/sh",
                        stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, bufsize=0)
    stack.callback(stop, daemon)

    def inventory():
        daemon.stdin.write(b"scan\n")
        line(daemon.stdout, b"scanned")
        return {row["terminal"]: row for row in map(json.loads, (host.home / "inventory").read_text().splitlines())}

    ready = f"shhd: listening on {address}".encode()
    line(daemon.stderr, ready)
    invite = host.run("invite", "--allow", "terminal,attach.read,attach.write").stdout
    client.run("pair", "box", data=invite)
    master, old_client = console(client, stack, "box")
    session = screen(master, rb"shh: terminal ([0-9a-f]{32});")[1].decode()
    os.write(master, b"saved=original; printf '%s' $$ > leader; echo 'before''-update'\r")
    screen(master, rb"before-update\r\n")
    leader = (host.home / "leader").read_bytes()
    stop(old_client)

    registry = host.home / ".shhd"
    launch = registry / f"t-{session}.launch"
    before = launch.read_bytes()
    row = inventory()[session]
    frozen_file = (frozen / "shh-term-worker").stat()
    require(row["state"] == "live" and row["control"] == 0 and row["records"] == 1 and row["compatible"],
            "frozen worker not recognized as compatible")
    require((row["file_device"], row["file_inode"]) == (frozen_file.st_dev, frozen_file.st_ino),
            "inspection did not identify the frozen program file")
    require(launch.read_bytes() == before and not (registry / f"t-{session}.control").exists(),
            "read-only inspector changed the frozen record")

    daemon.stdin.write(b"switch\n")
    line(daemon.stderr, ready)
    resumed, _ = console(client, stack, "attach", "box", session)
    screen(resumed, rb"before-update")
    os.write(resumed, b"printf '%s %s' $$ \"$saved\" > after; echo 'after''-update'\r")
    screen(resumed, rb"after-update\r\n")
    require((host.home / "after").read_bytes() == leader + b" original", "new host did not retain the old shell")

    modern_master, modern_client = console(client, stack, "box")
    modern = screen(modern_master, rb"shh: terminal ([0-9a-f]{32});")[1].decode()
    modern_row = inventory()[modern]
    require(modern_row["control"] == 1 and modern_row["records"] == 1 and modern_row["compatible"],
            "candidate worker did not publish its versions")
    declaration = registry / f"t-{modern}.control"
    metadata = declaration.read_bytes()
    declaration.write_bytes(metadata.replace(b"\n1\n", b"\n99\n", 1))
    try:
        future = inventory()[modern]
        require(future["state"] == "live" and future["control"] == 99 and not future["compatible"],
                "unsupported live version was not counted as incompatible")
    finally:
        declaration.write_bytes(metadata)
    sock = registry / f"t-{modern}"
    held = sock.with_name(sock.name + ".held")
    sock.rename(held)
    try:
        require(inventory()[modern]["state"] == "unknown" and (registry / "sessions" / modern).exists(),
                "unreachable worker was not retained as unknown")
    finally:
        held.rename(sock)
    stop(modern_client)
    print("ok: frozen control 0/saved records 1, same PID and shell state through host switch")
    print("ok: explicit candidate version and program inode, incompatible live and unreachable unknown distinguished")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    frozen = args.frozen.resolve(strict=True)
    candidate = args.candidate.resolve(strict=True)
    end_to_end.BIN = frozen
    os.umask(0o077)
    with cable() as peer, tempfile.TemporaryDirectory() as base, contextlib.ExitStack() as stack:
        host = Endpoint(Path(base), peer, "shhd")
        client = Endpoint(Path(base), 1, "shh")
        exercise(host, client, stack, candidate, frozen)
