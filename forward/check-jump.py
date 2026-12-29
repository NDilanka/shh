"""Private QUIC fixture: C has a separate loopback and private key filesystem."""

import base64
import hashlib
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time


lab, fixture = [str(Path(p).resolve()) for p in sys.argv[1:3]]
loopback = "127.0.0.1"
assert [name for _, name in socket.if_nameindex()] == ["lo"]


def line(proc):
    assert select.select([proc.stdout], [], [], 5)[0]
    data = proc.stdout.readline()
    assert data, proc.poll()
    return data.strip()


def target(root, boundary):
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", "size=2M,mode=0700", "tmpfs", root], check=True)
    os.chdir(root)
    subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "ed25519", "-nodes",
                    "-subj", "/CN=shhd.invalid", "-addext", "subjectAltName=DNS:shhd.invalid",
                    "-addext", "basicConstraints=critical,CA:FALSE", "-days", "1",
                    "-out", "leaf.pem", "-keyout", "private.pem"], check=True,
                   stderr=subprocess.DEVNULL)
    marker = os.urandom(96)
    Path("marker").write_bytes(marker)
    with subprocess.Popen([lab, "target"], stdout=subprocess.PIPE) as c:
        try:
            port = int(line(c))
            print(base64.b64encode(Path("leaf.pem").read_bytes()).decode(),
                  hashlib.sha256(marker[:48]).hexdigest(), hashlib.sha256(marker[48:]).hexdigest(), flush=True)
            # A datagram socketpair represents the only path between the two
            # namespaces. Neither side parses or terminates the QUIC traffic.
            with socket.socket(type=socket.SOCK_DGRAM) as edge:
                edge.connect((loopback, port))
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    for peer in select.select([boundary, edge], [], [], 1)[0]:
                        packet = peer.recv(65535)
                        if not packet:
                            return
                        assert marker[:48] not in packet and marker[48:] not in packet
                        (edge if peer is boundary else boundary).send(packet)
        finally:
            c.terminate()


def exchange(root, boundary, c, wrong, resume=False):
    pem, digest, second_digest = line(c).split()
    assert not (root / "private.pem").exists() and not (root / "marker").exists()
    trusted = root / "trusted.pem"
    if not wrong:
        trusted.write_bytes(base64.b64decode(pem))
        subprocess.run(["openssl", "x509", "-in", trusted, "-outform", "DER", "-out", root / "trusted.der"],
                       check=True)
    else:
        assert trusted.read_bytes() != base64.b64decode(pem)
    with subprocess.Popen([lab, "resume" if resume else "origin"], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as a:
        try:
            port = int(line(a))
            with socket.socket(type=socket.SOCK_DGRAM) as edge:
                edge.bind((loopback, 0))
                args = [fixture, "jump", str(port), str(edge.getsockname()[1])]
                if resume:
                    args.insert(1, "recover")
                with subprocess.Popen(args, cwd=root / "middle", stdin=subprocess.PIPE,
                                      stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"}) as b:
                    try:
                        assert select.select([b.stderr], [], [], 4)[0]
                        ready = b.stderr.readline().split()
                        assert ready[0] == b"listening"
                        a.stdin.write(ready[1])
                        a.stdin.flush()
                        if not resume:
                            a.stdin.close()
                        peer = None
                        sizes = []
                        cut = False
                        deadline = time.monotonic() + 6
                        while time.monotonic() < deadline:
                            readable = select.select([edge, boundary, a.stdout], [], [], 1)[0]
                            if a.stdout in readable:
                                if resume and not cut:
                                    first = a.stdout.read(48)
                                    assert hashlib.sha256(first).hexdigest().encode() == digest
                                    b.stdin.write(b"cut")
                                    b.stdin.flush()
                                    assert select.select([b.stderr], [], [], 4)[0]
                                    assert b.stderr.readline().split() == ready
                                    a.stdin.write(b"1")
                                    a.stdin.close()
                                    cut = True
                                    continue
                                break
                            for side in readable:
                                if side is edge:
                                    data, sender = side.recvfrom(65535)
                                    assert not peer or sender == peer
                                    peer = sender
                                    boundary.send(data)
                                else:
                                    data = boundary.recv(65535)
                                    edge.sendto(data, peer)
                                assert b"fixture-marker-request" not in data and b"fixture-next-request" not in data
                                sizes.append(len(data))
                        assert a.wait(timeout=2) == (77 if wrong else 0)
                        answer = a.stdout.read()
                        if resume:
                            assert cut and hashlib.sha256(answer).hexdigest().encode() == second_digest
                            print("two fresh markers on one pinned C connection across a replaced outer stream")
                        elif wrong:
                            assert not answer
                        else:
                            assert hashlib.sha256(answer).hexdigest().encode() == digest
                        assert 1200 in sizes and max(sizes) <= 1200
                        print("wrong C refused" if wrong else "C marker verified", len(sizes), "datagrams")
                    finally:
                        b.stdin.close()
                        try:
                            assert b.wait(timeout=6) == 0, "jump did not finish in both directions"
                        except subprocess.TimeoutExpired:
                            b.terminate()
                            raise
        finally:
            if a.poll() is None:
                a.terminate()


if len(sys.argv) > 3:
    target(Path(sys.argv[3]), socket.socket(fileno=int(sys.argv[4])))
else:
    with tempfile.TemporaryDirectory() as home:
        root = Path(home)
        (root / "middle").mkdir()
        for wrong, resume in [(False, False), (True, False), (False, True)]:
            left, right = socket.socketpair(type=socket.SOCK_DGRAM)
            with left, right:
                args = ["unshare", "--net", "--mount", "--propagation", "private",
                        sys.executable, __file__, lab, fixture, root, str(right.fileno())]
                with subprocess.Popen(args, pass_fds=(right.fileno(),), stdout=subprocess.PIPE) as c:
                    try:
                        exchange(root, left, c, wrong, resume)
                    finally:
                        if c.poll() is None:
                            left.send(b"")
