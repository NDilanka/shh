"""Verify exact IPv4 SOCKS CONNECT destinations in two private namespaces."""

import contextlib
from pathlib import Path
import select
import socket
import subprocess as sp
import sys

from end_to_end import CLIENT, HOST, LO, cable, network, require, stop


def listener(stack, address):
    sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    sock.settimeout(2)
    sock.bind((address, 0))
    sock.listen()
    return sock


def request(address, port):
    return b"\x05\x01\x00\x01" + socket.inet_aton(address) + port.to_bytes(2, "big")


def name_request(name, port):
    return b"\x05\x01\x00\x03" + bytes([len(name)]) + name + port.to_bytes(2, "big")


@contextlib.contextmanager
def proxy_connect(port, body, expected):
    with socket.create_connection((LO, port), timeout=2) as client:
        client.sendall(b"\x05\x01\x00")
        require(client.recv(2, socket.MSG_WAITALL) == b"\x05\x00", "bad SOCKS greeting")
        client.sendall(body)
        reply = client.recv(10, socket.MSG_WAITALL)
        require(len(reply) == 10 and reply[:2] == bytes([5, expected]), "wrong CONNECT result")
        yield client


def exercise(binary, remote_pid):
    with contextlib.ExitStack() as stack:
        with network(remote_pid):
            target = listener(stack, HOST)
            neighbor = listener(stack, HOST)
        alias = listener(stack, CLIENT)
        loopback = listener(stack, LO)
        target_port = target.getsockname()[1]
        loopback_port = loopback.getsockname()[1]
        alias_port = alias.getsockname()[1]
        relay = sp.Popen([binary, "-D4", "0", f"{HOST}:{target_port}", f"{CLIENT}:{alias_port}",
                         f"{LO}:{loopback_port}"], stdin=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, relay)
        require(select.select([relay.stderr], [], [], 5)[0], "no SOCKS listener")
        ready = relay.stderr.readline().split()
        require(len(ready) == 2 and ready[0] == b"listening", "bad listener notice")
        port = int(ready[1])
        allowed = [(target, request(HOST, target_port)),
                   (loopback, name_request(b"localhost", loopback_port))]
        for service, body in allowed:
            with proxy_connect(port, body, 0) as client, service.accept()[0] as peer:
                peer.settimeout(2)
                probe = b"hello\x00\xff"
                client.sendall(probe)
                client.shutdown(socket.SHUT_WR)
                require(peer.recv(len(probe), socket.MSG_WAITALL) == probe and not peer.recv(1),
                        "wrong destination payload or half-close")
                peer.sendall(probe[::-1])
                require(client.recv(len(probe), socket.MSG_WAITALL) == probe[::-1], "wrong SOCKS reply bytes")
        denied = [
            request(HOST, neighbor.getsockname()[1]),
            request(CLIENT, alias_port),
            name_request(b"db.internal", target_port),
            request(HOST, 0),
            b"\x05\x01\x00\x04" + socket.inet_pton(socket.AF_INET6, "::1") + loopback_port.to_bytes(2, "big"),
            b"\x05\x03" + request(HOST, target_port)[2:],
        ]
        for body in denied:
            with proxy_connect(port, body, 5):
                pass
        require(not select.select([neighbor, alias, target], [], [], .1)[0], "refused socket received a connect")
        relay.stdin.close()
        require(relay.wait(timeout=5) == 0, "SOCKS relay did not shut down cleanly")


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve(strict=True)
    with cable() as remote:
        exercise(binary, remote)
    print("Exact IPv4 targets passed; neighbor, local alias, name, IPv6, zero port and UDP refused.")
