"""Serve one fixed UDP challenge inside the disposable guest."""

import ipaddress
import socket
import sys


guest, client = (ipaddress.IPv4Address(x) for x in sys.argv[1:])
challenge = b"shh-hosted-wsl-udp-probe-v1\0"
networks = tuple(ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
if not (str(guest) == str(client) == "127.0.0.1" or any(guest in n and client in n for n in networks)):
    raise SystemExit("refusing nonprivate UDP endpoints")
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.settimeout(8)
    sock.bind((str(guest), 0))
    print(sock.getsockname()[1], flush=True)
    data, peer = sock.recvfrom(128)
    if data != challenge or peer[0] != str(client):
        raise SystemExit("unexpected UDP challenge")
    sock.sendto(b"guest:" + data, peer)
