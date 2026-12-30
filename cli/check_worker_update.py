"""Use the exact frozen worker across a candidate host update, on a private cable."""
import argparse
import array
import contextlib
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import socket
import subprocess as sp
import tempfile
import termios
import time

import end_to_end
from check_registry import processes
from end_to_end import Endpoint, HOST, bindings, cable, controlling_tty, eventually, network, require, stop


SUPERVISOR = r'''
set -eu
shhd --listen "$1" & d=$!
trap 'kill "$d" 2>/dev/null || true' EXIT
while read -r action; do
    case "$action" in
        scan)
            if /candidate/shhd terminal-workers --json > inventory; then echo scanned; else echo failed; fi
            ;;
        pipe)
            /candidate/shhd terminal-workers --json > inventory.pipe & scan=$!
            echo scanning
            ;;
        join)
            if wait "$scan"; then echo scanned; else echo failed; fi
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


def parse_inventory(data, status):
    require(status == 0, "inventory command failed")
    inventory = json.loads(data)
    require(isinstance(inventory, dict) and list(inventory) == ["workers"], "expected one complete inventory")
    rows = inventory["workers"]
    result = {row["terminal"]: row for row in rows}
    require(len(result) == len(rows), "duplicate registered terminals")
    return result


@contextlib.contextmanager
def worker_unresponsive(registry, session):
    worker, = [pid for pid in processes("shh-term-worker")
               if session.encode() in pid.joinpath("cmdline").read_bytes().split(b"\0")]
    with contextlib.ExitStack() as stack:
        fd = os.pidfd_open(int(worker.name))
        stack.callback(os.close, fd)
        signal.pidfd_send_signal(fd, signal.SIGSTOP)
        stack.callback(signal.pidfd_send_signal, fd, signal.SIGCONT)
        eventually(lambda: re.search(r"^State:\s+T", worker.joinpath("status").read_text(), re.M), timeout=3)
        # A stopped worker cannot drain the listen queue. Saturate it so an
        # accidental blocking connect cannot finish until the worker resumes.
        original_dir = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.chdir(registry)
            for _ in range(32):
                sock = stack.enter_context(socket.socket(socket.AF_UNIX))
                sock.setblocking(False)
                try:
                    sock.connect(f"t-{session}")
                except BlockingIOError:
                    break
            else:
                raise RuntimeError("stopped worker's listen queue did not fill")
        finally:
            os.fchdir(original_dir)
            os.close(original_dir)
        yield


def stalled_reader(host, client, stack, daemon, session, case):
    registry = host.home / ".shhd"
    sessions = registry / "sessions"
    owner = (sessions / session).read_bytes()
    fillers = {f"{i:032x}" for i in range(128)}
    for terminal in fillers:
        with (sessions / terminal).open("xb") as item:
            item.write(owner)
    fifo = host.home / "inventory.pipe"
    os.mkfifo(fifo, 0o600)
    try:
        with (worker_unresponsive(registry, session) if case == "worker" else contextlib.nullcontext()):
            fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
            try:
                capacity = fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, 4096)
                daemon.stdin.write(b"pipe\n")
                line(daemon.stdout, b"scanning")

                def full():
                    queued = array.array("i", [0])
                    fcntl.ioctl(fd, termios.FIONREAD, queued, True)
                    return queued[0] >= capacity - 512

                eventually(full, timeout=5)
                if case == "cut":
                    prefix = os.read(fd, capacity)
                    os.close(fd)
                    fd = -1
                    daemon.stdin.write(b"join\n")
                    line(daemon.stdout, b"failed")
                    try:
                        json.loads(prefix)
                    except json.JSONDecodeError:
                        print("ok: closing a partial inventory failed the command and left no complete JSON")
                        return
                    raise RuntimeError("partial inventory parsed as complete")
                # The inventory is still waiting for its reader. This open
                # must commit to the same registry without draining the pipe.
                master, process = console(client, stack, "box")
                new = screen(master, rb"shh: terminal ([0-9a-f]{32});")[1].decode()
                require((sessions / new).exists(), "new terminal was not registered")
                stop(process)
                require(full(), "inventory reader was not stalled during creation")
                os.set_blocking(fd, True)
                with os.fdopen(os.dup(fd), "rb") as stream:
                    payload = stream.read()
                daemon.stdin.write(b"join\n")
                line(daemon.stdout, b"scanned")
            finally:
                if fd >= 0:
                    os.close(fd)
        rows = parse_inventory(payload, 0)
        require(fillers | {session} <= rows.keys() and new not in rows, "snapshot included a later registration or omitted a worker")
        if case == "worker":
            require(rows[session]["state"] == "unknown" and rows[session]["records"] == 1,
                    "saturated worker did not stay unknown with a readable record")
    finally:
        fifo.unlink()
        for terminal in fillers:
            (sessions / terminal).unlink()
    print("ok: created another terminal while the inventory reader was stalled" +
          (" and a stopped worker's listen queue was full" if case == "worker" else ""))


def rejected_snapshots(host, daemon, session):
    registry = host.home / ".shhd"
    output = host.home / "inventory"

    def rejected():
        daemon.stdin.write(b"scan\n")
        line(daemon.stdout, b"failed")
        require(output.read_bytes() == b"", "a failed snapshot emitted an inventory")

    with (registry / "registry.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rejected()
    sessions = registry / "sessions"
    record = (sessions / session).read_bytes()
    for i in range(4096):
        with (sessions / f"{i:032x}").open("xb") as item:
            item.write(record)
    rejected()
    print("ok: contended and over-limit snapshots failed without publishing output")


def exercise(host, client, stack, candidate, frozen, case):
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
        return parse_inventory((host.home / "inventory").read_bytes(), 0)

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
    if case == "limits":
        rejected_snapshots(host, daemon, session)
        return
    if case != "update":
        stalled_reader(host, client, stack, daemon, session, case)
        return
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
    parser.add_argument("--case", default="update", choices=("update", "reader", "worker", "cut", "limits"))
    args = parser.parse_args()
    frozen = args.frozen.resolve(strict=True)
    candidate = args.candidate.resolve(strict=True)
    end_to_end.BIN = frozen
    os.umask(0o077)
    with cable() as peer, tempfile.TemporaryDirectory() as base, contextlib.ExitStack() as stack:
        host = Endpoint(Path(base), peer, "shhd")
        client = Endpoint(Path(base), 1, "shh")
        exercise(host, client, stack, candidate, frozen, args.case)
