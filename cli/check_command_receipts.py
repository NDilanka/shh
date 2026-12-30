"""Use the real one-shot worker and daemon removal scan in a private namespace."""
import argparse
import contextlib
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess as sp
import sys
import tempfile

import end_to_end
from check_registry import processes, refused_terminal
from end_to_end import Endpoint, HOST, bindings, cable, eventually, lease_held, network, require, stop

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "term" / "tests"))
from command_pty import Bridge, listener


def exact_pid(name, contains):
    child, = [pid for pid in processes(name) if contains in pid.joinpath("cmdline").read_bytes().split(b"\0")]
    return int(child.name)


def send_signal(pid, number):
    fd = os.pidfd_open(pid)
    try:
        signal.pidfd_send_signal(fd, number)
    finally:
        os.close(fd)


class Daemon:
    def __init__(self, host, stack):
        with network(host.pid), socket.socket(type=socket.SOCK_DGRAM) as probe:
            probe.bind((HOST, 0))
            self.address = f"{HOST}:{probe.getsockname()[1]}"
        self.proc = host.start(
            "-c", 'while :; do shhd --listen "$1"; echo stopped >&2; read reply || break; done',
            "fixture", self.address, program="/bin/sh", stdin=sp.PIPE, stdout=sp.DEVNULL, stderr=sp.PIPE, bufsize=0,
        )
        stack.callback(stop, self.proc)
        self.ready()

    def until(self, text):
        while select.select([self.proc.stderr], [], [], 5)[0]:
            line = self.proc.stderr.readline().strip()
            require(line, "daemon wrapper stopped")
            if text in line:
                return line
        raise RuntimeError(f"daemon never reported {text!r}")

    def ready(self):
        self.until(f"shhd: listening on {self.address}".encode())

    def interrupt(self):
        send_signal(exact_pid("shhd", self.address.encode()), signal.SIGKILL)
        self.until(b"stopped")

    def restart(self):
        self.proc.stdin.write(b"restart\n")


def paired(host, client, alias):
    before = host.run("devices").stdout
    client.run("pair", alias, data=host.run("invite", "--allow", "exec,terminal,attach.read,attach.write").stdout)
    current = host.run("devices").stdout
    row, = set(current.splitlines()) - set(before.splitlines())
    return re.match(rb"^([0-9a-f]{64}) active generation=(\d+)", row).groups()


@contextlib.contextmanager
def command(host, fixture, script, device, generation, request):
    with contextlib.ExitStack() as stack:
        with network(host.pid):
            left = stack.enter_context(listener())
        right = stack.enter_context(listener())
        launcher = host.start(
            "-c", '"$@" & wait "$!"; read hold || true',
            "fixture", "/bin/term-local", "recorded-command-host", str(left.getsockname()[1]), script,
            "/home/test/.shhd/command-runs", device.decode(), generation.decode(), request,
            program="/bin/sh", stdin=sp.PIPE, stdout=sp.DEVNULL, stderr=sp.PIPE,
        )
        stack.callback(stop, launcher)
        client = sp.Popen([fixture, "command-client", str(right.getsockname()[1])],
                          stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, client)
        a, _ = left.accept()
        b, _ = right.accept()
        stack.callback(Bridge(a, b).close)
        yield client


def exercise(host, client, fixture, stack):
    daemon = Daemon(host, stack)
    owner, generation = paired(host, client, "owner")
    paired(host, client, "other")
    runs = host.home / ".shhd/command-runs"
    with command(host, fixture, "printf 'normal\\n'; exit 17", owner, generation, "-") as local:
        out, err = local.communicate(timeout=6)
        require(local.returncode == 17 and out == b"normal\r\n" and err == b"exit 17\n",
                "durable one-shot changed the normal result")
        eventually(lambda: not list(runs.iterdir()))
    print("ok: normal tool-mode one-shot had no request ID and left no records")

    request = "a" * 32
    lease = host.home / "one-shot-lease"
    script = "exec 9>one-shot-lease; flock -n 9 || exit 91; sleep 60 & wait"
    with command(host, fixture, script, owner, generation, request) as local:
        eventually(lambda: lease.exists() and lease_held(lease))
        launch, = runs.glob("*.launch")
        session = launch.stem
        saved = launch.read_bytes()
        fields = saved.splitlines()
        require(fields[2:8] == [b"shh-one-shot-v1", session.encode(), owner, generation, b"one-shot", request.encode()],
                "reservation omitted the exact owner generation and request ID")
        require(not client.run("list", "owner").stdout, "one-shot appeared in the terminal list")
        refused_terminal(client, "attach", "owner", session)

        worker = exact_pid("shh-term-worker", b"/home/test/.shhd/command-runs/" + session.encode())
        send_signal(worker, signal.SIGSTOP)
        try:
            send_signal(exact_pid("term-local", b"recorded-command-host"), signal.SIGKILL)
            require(local.wait(timeout=6) == 255, "crashed supervisor reported a result")
            daemon.interrupt()
            host.run("remove", owner.decode(), expected=255)
            proof = runs / f"{session}.stopped"
            proof.write_bytes(b"stopped\n" + saved.replace(fields[1], b"0" * 32, 1))
            daemon.restart()
            warning = daemon.until(b"may still be running")
            require(session.encode() in warning, "restart warning omitted the one-shot launch")
            daemon.ready()
            devices = host.run("devices").stdout
            require(owner + b" cleanup pending" in devices and session.encode() in devices and lease_held(lease),
                    "the stale receipt cleared an unresolved launch")
            require(client.run("other", "printf independent").stdout == b"independent",
                    "pending one-shot cleanup blocked another device")
            daemon.interrupt()
            proof.unlink()
        finally:
            send_signal(worker, signal.SIGCONT)
        eventually(lambda: proof.exists() and proof.read_bytes() == b"stopped\n" + saved)
        require(not lease_held(lease), "worker published proof before its child stopped")
        daemon.restart()
        daemon.ready()
        require(owner + b" removed" in host.run("devices").stdout and not list(runs.iterdir()),
                "daemon did not retire the exactly confirmed one-shot launch")
    print("ok: supervisor SIGKILL, stale receipt stayed pending across daemon restart, matching worker proof retired the launch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    args = parser.parse_args()
    end_to_end.BIN = args.build.resolve(strict=True)
    fixture = end_to_end.BIN / "term-local"
    os.umask(0o077)
    with cable() as peer, tempfile.TemporaryDirectory() as base, contextlib.ExitStack() as stack:
        host = Endpoint(Path(base), peer, "shhd")
        host.sandbox.extend(bindings({"/bin/term-local": fixture}))
        client = Endpoint(Path(base), 1, "shh")
        exercise(host, client, fixture, stack)
