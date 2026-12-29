"""Loopback-only crash/restart checks. Never pass real device records."""
import argparse
import contextlib
import os
from pathlib import Path
import select
import signal
import subprocess as sp
import tempfile

from check import expect, require, stop


def launch(stack, *args):
    p = sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0)
    stack.callback(stop, p)
    return p


def read_line(p):
    require(select.select([p.stdout], [], [], 10)[0], "no response from fixture")
    data = p.stdout.readline()
    require(data.endswith(b"\n"), "fixture stopped")
    return data[:-1]


def host(stack, program, path, mode, count, port="0"):
    server = launch(stack, program, "host", path, mode, port)
    ready, bound, devices = read_line(server).split()
    require(ready == b"ready" and int(devices) == count, "wrong registry size after restart")
    require(port == "0" or bound.decode() == port, "server did not rebind")
    return server, bound.decode()


def reserve(stack, program, path, invite, mode="pair"):
    device = launch(stack, program, "device", path, mode)
    device.stdin.write(invite + b"\n")
    expect(device, b"reserved")
    return device


def crash(process):
    process.kill()
    require(process.wait(timeout=5) == -signal.SIGKILL, "fixture did not die at barrier")


def result(server, device, accepted, success=b"signed in"):
    expect(server, success if accepted else b"refused")
    expect(device, b"accepted" if accepted else b"not accepted")
    require(device.wait(timeout=5) == 0, "client error")


def scenario(program, phase):
    with contextlib.ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
        server, port = host(stack, program, root / "host", phase, 0)
        paths = []
        winner = None
        invite = None
        if phase == "started":
            expect(server, b"started")
        else:
            invite = read_line(server)
            require(invite.startswith(b"shh1:"), "invitation missing")
        if phase not in ("started", "offered"):
            paths.append(root / "one")
            first = reserve(stack, program, paths[0], invite, phase)
            if phase == "race":
                paths.append(root / "two")
                second = reserve(stack, program, paths[1], invite)
                for device in (first, second):
                    device.stdin.write(b"go\n")
                expect(server, b"both pending")
                require(sorted([read_line(server), read_line(server)]) == [b"enrolled", b"refused"],
                        "expected one server acceptance and one refusal")
                outcomes = [read_line(p) for p in (first, second)]
                require(sorted(outcomes) == [b"accepted", b"not accepted"], "not one winner")
                winner = paths[outcomes.index(b"accepted")]
                for p in (first, second):
                    require(p.wait(timeout=5) == 0, "client error")
            else:
                if phase != "reserved":
                    first.stdin.write(b"go\n")
                    if phase == "ack":
                        expect(server, b"enrolled")
                        expect(first, b"ack")
                    else:
                        expect(server, phase.encode())
                if phase in ("committed", "ack"):
                    winner = paths[0]
                crash(first)
        crash(server)
        restarted, _ = host(stack, program, root / "host", "restart", int(winner is not None), port)
        for path in paths:
            device = launch(stack, program, "device", path, "login")
            result(restarted, device, path == winner)
        if invite:
            retry = reserve(stack, program, root / "retry", invite)
            retry.stdin.write(b"go\n")
            result(restarted, retry, False)
        print(f"{phase}: restart OK, {int(winner is not None)} enrolled", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    args = parser.parse_args()
    require(os.getuid() != 0, "run as an ordinary user")
    os.umask(0o077)
    for phase in ("race", "started", "offered", "reserved", "received", "committed", "ack"):
        scenario(args.program.resolve(), phase)
