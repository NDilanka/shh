"""Verify raw Linux OS arguments against the real CLI on a private cable."""

import argparse
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess as sp
import sys
import tempfile

import end_to_end as e


INVALID = b"word-\xff space"
REPLACEMENT = "word-� space"
ERROR = b"shh: invalid UTF-8 in arguments. Nothing sent.\n"
OWNER_ERROR = b"shhd: invalid UTF-8 in arguments. Nothing changed.\n"


def put(root, name, data):
    with open(os.path.join(os.fsencode(root), name), "wb") as file:
        file.write(data)


def snapshot(root):
    paths = [root, *root.rglob("*")]
    result = {}
    for path in paths:
        st = path.stat()
        digest = hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None
        result[path.relative_to(root)] = (st.st_mode, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, digest)
    return result


def client_udp(sock):
    count = 0
    address = socket.inet_aton(e.CLIENT) + socket.inet_aton(e.HOST)
    while True:
        try:
            packet = sock.recv(65536)
        except BlockingIOError:
            return count
        if len(packet) >= 20 and packet[0] >> 4 == 4 and packet[9] == 17 and packet[12:20] == address:
            count += 1


def daemon(host, stack):
    with e.network(host.pid), socket.socket(type=socket.SOCK_DGRAM) as probe:
        probe.bind((e.HOST, 0))
        address = f"{e.HOST}:{probe.getsockname()[1]}"
    proc = host.start("--listen", address, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(e.stop, proc)
    e.require(select.select([proc.stderr], [], [], 6)[0], "daemon startup timed out")
    e.require(proc.stderr.readline().strip() == f"shhd: listening on {address}".encode(), "daemon failed to start")


def paired(root, peer, stack, args):
    e.BIN = args.host_bin
    host = e.Endpoint(root, peer, "shhd")
    host.sandbox.extend(e.bindings({"/bin/cat": shutil.which("cat")}))
    e.BIN = args.bin
    client = e.Endpoint(root, 1, "shh")
    share = host.home / "share"
    share.mkdir(mode=0o700)
    daemon(host, stack)
    offer = host.run("invite", "--allow", "exec,file.read,file.write", "--root", "/home/test/share").stdout
    client.run("pair", "lab", data=offer)
    client.run("pair", "import", data=host.run("invite", "--allow", "exec").stdout)
    for home in (host.home, client.home):
        put(home, INVALID, b"raw-byte file")
        (home / REPLACEMENT).write_bytes(b"replacement-character file")
    return host, client, share


def owner_paths(host, client, baseline):
    bad_name = b"grant-\xff -- space"
    good_name = "grant-� -- space"
    raw_root = os.path.join(os.fsencode(host.home), bad_name)
    os.mkdir(raw_root, 0o700)
    put(raw_root, b"marker", b"raw-byte root")
    replacement_root = host.home / good_name
    replacement_root.mkdir(mode=0o700)
    (replacement_root / "marker").write_bytes(b"replacement-character root")
    invalid = b"/home/test/" + bad_name
    valid = "/home/test/" + good_name
    invitation = host.run("invite", "--allow", "file.read", "--root", invalid if baseline else valid).stdout
    client.run("pair", "owner-root", data=invitation)
    client.run("cp", "owner-root:marker", "owner-root-marker")
    e.require((client.home / "owner-root-marker").read_bytes() == b"replacement-character root",
              "owner invitation used the wrong file root")
    return invalid


def cases(host, client, share, sock, baseline):
    source = REPLACEMENT
    script = "printf '[%s]' \"$@\"; /bin/cat \"$1\""
    run = client.run("import", "--", "/bin/sh", "-c", script, "sh", source, "", "é", "two words", "--")
    e.require(run.stdout == f"[{source}][][é][two words][--]".encode() + b"replacement-character file",
              "well-formed argv or the literal import alias changed")
    e.require(client.run("--tool", "lab", f"/bin/cat '{source}'").stdout == b"replacement-character file",
              "tool mode rejected literal U+FFFD")
    client.run("cp", source, "lab:valid")
    e.require((share / "valid").read_bytes() == b"replacement-character file", "valid Unicode copy selected wrong source")
    ssh = client.home / ".ssh"
    ssh.mkdir(mode=0o700)
    (ssh / "config").write_text(f"Host sample\n  HostName {e.HOST}\n")
    imported = client.run("import", "sample")
    e.require(b"sample: saved a hint, not a pairing." in imported.stdout, "valid import was rejected")
    bad_root = owner_paths(host, client, baseline)
    e.require(client_udp(sock) > 0, "packet monitor missed the positive sign-in control")

    raw_shell = b"/bin/cat '" + INVALID + b"'"
    if baseline:
        for request in (("lab", "--", "/bin/cat", INVALID), ("lab", raw_shell), ("--tool", "lab", raw_shell)):
            e.require(client.run(*request).stdout == b"replacement-character file", "baseline did not select wrong file")
        client.run("cp", INVALID, "lab:invalid")
        e.require((share / "invalid").read_bytes() == b"replacement-character file", "baseline copy did not select wrong file")
        print("Baseline: malformed direct, shell, tool and copy operands selected the different U+FFFD filename")
        print("Baseline: shhd invite with malformed --root granted the different U+FFFD directory")
        return

    result_path = client.home / "result"
    result_path.write_bytes(b"untouched")
    before_host, before_client = snapshot(host.home), snapshot(client.home)
    with result_path.open("ab", buffering=0) as result:
        fd = result.fileno()
        request = "f" * 32
        rejected = (
            ("--result-fd", str(fd), "--request", request, "lab", "--", "/bin/cat", INVALID),
            ("lab", raw_shell),
            ("--tool", "lab", raw_shell),
            ("cp", INVALID, "lab:invalid"),
            ("cp", "--check", INVALID, "lab:valid"),
            ("import", INVALID),
        )
        for words in rejected:
            outcome = client.run(*words, expected=255, fds=(fd,))
            e.require(outcome.stdout == b"" and outcome.stderr == ERROR, "missing local UTF-8 refusal")
    refused = host.run("invite", "--allow", "file.read", "--root", bad_root, expected=255)
    e.require(refused.stdout == b"" and refused.stderr == OWNER_ERROR, "invalid root issued an invitation")
    for key, value in (("--root", ""), ("--", "/home/test/share")):
        refused = host.run("invite", "--allow", "file.read", key, value, expected=255)
        e.require(refused.stdout == b"" and b"invalid grant options" in refused.stderr,
                  "the owner entry changed empty or -- option handling")
    e.require(client_udp(sock) == 0, "rejected argv emitted an outbound UDP packet")
    e.require(result_path.read_bytes() == b"untouched", "invalid argv wrote an SHH command result")
    e.require(snapshot(host.home) == before_host and snapshot(client.home) == before_client,
              "invalid argv changed host or client saved state")
    print("Well-formed Unicode, literal U+FFFD, spaces, empty argv, --, import and its literal alias passed")
    print("Malformed direct, shell, tool, copy, comparison and import refused locally")
    print("Owner invite refused a malformed root; a Unicode root with spaces and -- still selected the exact directory")
    print("No sign-in packets, remote effects, result writes or saved-state changes on refusal")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=e.BIN)
    parser.add_argument("--host-bin", type=Path)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    args.bin = args.bin.resolve(strict=True)
    args.host_bin = args.host_bin.resolve(strict=True) if args.host_bin else args.bin
    key = "SHH_ARGV_PARENT_NET"
    ns = os.readlink("/proc/self/ns/net")
    if key not in os.environ:
        os.environ[key] = ns
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid", "--mount-proc",
                              "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    e.require(ns != os.environ.pop(key), "expected an isolated network")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as path, e.cable() as peer, ExitStack() as stack:
        host, client, share = paired(Path(path), peer, stack, args)
        with socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as traffic:
            traffic.bind(("client", 3))
            traffic.setblocking(False)
            cases(host, client, share, traffic, args.baseline)


if __name__ == "__main__":
    main()
