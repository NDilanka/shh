"""Private three-site topology for the paired Linux jump checks."""

import contextlib
import errno
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess as sp
import sys
import tempfile

from end_to_end import CLIENT, HOST, Endpoint, cable, ip, network, require, stop


MIDDLE_NEXT = "10.77.1.1"
TARGET = "10.77.1.2"


@contextlib.contextmanager
def three_sites():
    with cable() as middle:
        target = sp.Popen(
            ["unshare", "--net", "--keep-caps", "sh", "-ec",
             "ip link set lo up; echo ready; exec sleep 600"],
            stdout=sp.PIPE,
        )
        try:
            require(select.select([target.stdout], [], [], 5)[0]
                    and target.stdout.readline() == b"ready\n",
                    "target network namespace unavailable")
            with network(middle):
                ip("link", "add", "next", "type", "veth", "peer", "name", "target")
                ip("link", "set", "target", "netns", str(target.pid))
                ip("addr", "add", MIDDLE_NEXT + "/24", "dev", "next")
                ip("link", "set", "next", "up")
                require(not ip("route", "show", "default"), "middle has a default route")
            with network(target.pid):
                ip("addr", "add", TARGET + "/24", "dev", "target")
                ip("link", "set", "target", "up")
                require(not ip("route", "show", "default"), "target has a default route")
            yield middle, target.pid
        finally:
            stop(target)


def bound_udp(address):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(2)
        sock.bind((address, 0))
        return sock
    except BaseException:
        sock.close()
        raise


def probe(left, right):
    for source, destination in ((left, right), (right, left)):
        marker = secrets.token_bytes(32)
        source.sendto(marker, destination.getsockname())
        payload, address = destination.recvfrom(33)
        require(payload == marker and address == source.getsockname(),
                "private UDP link returned the wrong sender or payload")


def check_topology(middle, target):
    with contextlib.ExitStack() as stack:
        origin = stack.enter_context(bound_udp(CLIENT))
        with network(middle):
            near = stack.enter_context(bound_udp(HOST))
            far = stack.enter_context(bound_udp(MIDDLE_NEXT))
        with network(target):
            destination = stack.enter_context(bound_udp(TARGET))
        probe(origin, near)
        probe(far, destination)
        try:
            origin.sendto(b"not reachable directly", destination.getsockname())
        except OSError as error:
            require(error.errno == errno.ENETUNREACH, "unexpected origin route error")
        else:
            raise RuntimeError("origin had a direct target route")
        require(not select.select([destination], [], [], 0.1)[0],
                "target received a packet directly from origin")


def start_daemon(endpoint, address, stack):
    child = endpoint.start("--listen", f"{address}:0", stdin=sp.DEVNULL,
                           stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, child)
    require(select.select([child.stderr], [], [], 6)[0], "daemon startup timed out")
    prefix = f"shhd: listening on {address}:".encode()
    line = child.stderr.readline().strip()
    require(line.startswith(prefix) and line[len(prefix):].isdigit(), "daemon failed to start")
    port = int(line[len(prefix):])
    require(0 < port <= 65535, "daemon returned an invalid port")
    return port


def check_daemon_setup(middle, target):
    with contextlib.ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="shh-jump-")))
        origin = Endpoint(root, os.getpid(), "shh", instance="origin", bind=CLIENT)
        hop = Endpoint(root, middle, "shhd", instance="middle", bind=HOST)
        final = Endpoint(root, target, "shhd", instance="target", bind=TARGET)
        start_daemon(hop, HOST, stack)
        start_daemon(final, TARGET, stack)
        invitation = hop.run("invite", "--allow", "exec").stdout
        require(invitation.startswith(b"shh1:"), "missing middle invitation")
        origin.run("pair", "middle", data=invitation)
        result = origin.run("middle", "printf middle")
        require(result.stdout == b"middle", "origin did not execute on middle")
        require(not (hop.home / ".shh").exists(), "unexpected client credential store on middle")
        require(not final.run("devices").stdout, "target unexpectedly paired during setup")
        print("Paired A with B using shh; a separate shhd is listening at C.")


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--daemons"]), "usage: check_jump.py [--daemons]")
    with three_sites() as (middle, target):
        check_topology(middle, target)
        print("Private jump topology: A↔B and B↔C verified; A→C returns ENETUNREACH.")
        if sys.argv[1:]:
            check_daemon_setup(middle, target)
