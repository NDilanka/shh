"""Verify exact private Unix forwarding and listener identity in an isolated namespace."""

import contextlib
from pathlib import Path
import select
import socket
import subprocess as sp
import sys
import tempfile

from end_to_end import require, stop


def listener(stack, path):
    sock = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
    sock.settimeout(2)
    sock.bind(str(path))
    sock.listen()
    return sock


@contextlib.contextmanager
def forward(binary, flag, source, target):
    proc = sp.Popen([binary, flag, f"{source}:{target}"], stdin=sp.PIPE, stderr=sp.PIPE)
    try:
        require(select.select([proc.stderr], [], [], 5)[0]
                and proc.stderr.readline() == b"listening 0\n", "Unix listener not ready")
        yield
        proc.stdin.close()
        require(proc.wait(timeout=5) == 0, "Unix relay did not shut down cleanly")
    finally:
        stop(proc)


def connect(path):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(2)
        sock.connect(str(path))
        return sock
    except BaseException:
        sock.close()
        raise


def transfer(source, service):
    payload = b"unix\x00\xff"
    with connect(source) as client, service.accept()[0] as peer:
        peer.settimeout(2)
        client.sendall(payload)
        client.shutdown(socket.SHUT_WR)
        require(peer.recv(len(payload), socket.MSG_WAITALL) == payload and not peer.recv(1),
                "wrong Unix payload or half-close")
        peer.sendall(payload[::-1])
        require(client.recv(len(payload), socket.MSG_WAITALL) == payload[::-1], "wrong Unix reply")


def exercise(binary, root):
    directory = root / "listen"
    directory.mkdir(mode=0o700)
    original = directory / "source"
    endpoint = root / "target"
    with contextlib.ExitStack() as stack:
        service = listener(stack, endpoint)
        for flag in ("-L", "-R"):
            with forward(binary, flag, original, endpoint):
                transfer(original, service)
            require(not original.exists(), "Unix listener path survived normal cleanup")

        used = root / "moved"
        with forward(binary, "-R", original, endpoint):
            directory.rename(used)
            directory.mkdir(mode=0o700)
            replacement = listener(stack, original)
        require(original.is_socket() and not (used / "source").exists(), "cleanup used the wrong directory")
        with connect(original), replacement.accept()[0]:
            pass

        same = directory / "same-parent"
        with forward(binary, "-L", same, endpoint):
            same.unlink()
            replacement = listener(stack, same)
        require(same.is_socket(), "cleanup unlinked a replacement inode")
        with connect(same), replacement.accept()[0]:
            pass

        parent_alias = root / "parent-alias"
        parent_alias.symlink_to(root, target_is_directory=True)
        leaf_alias = root / "leaf-alias"
        leaf_alias.symlink_to(endpoint)
        for untrusted in (parent_alias / "target", leaf_alias):
            path = directory / "refuse"
            with forward(binary, "-L", path, untrusted), connect(path) as client:
                try:
                    reply = client.recv(1)
                except ConnectionResetError:
                    reply = b""
                require(not reply, "symlinked target delivered data")
                require(not select.select([service], [], [], 0.1)[0], "symlinked target received a connection")


if __name__ == "__main__":
    require(socket.if_nameindex() == [(1, "lo")], "use an isolated loopback namespace")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="shh-unix-") as home:
        exercise(binary, Path(home))
    print("Both Unix directions passed; anchored cleanup preserved replacements and symlinks were refused.")
