"""Use real Git and rsync through the paired CLI, in two disposable namespaces."""

import argparse
import contextlib
import os
from pathlib import Path
import secrets
import select
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
from urllib.parse import quote

from end_to_end import BIN, HOST, Endpoint, bindings, cable, network, require, stop


def tools_for(endpoint, programs, rsync_lib):
    mount = bindings(programs)
    endpoint.sandbox += mount
    if rsync_lib:
        # Remote exec strips loader overrides; expose these fixture libraries in the normal search path.
        for source in map(Path, mount[1::3]):
            if source.parent == rsync_lib:
                endpoint.sandbox += ["--ro-bind", source, "/lib/x86_64-linux-gnu/" + source.name]
    endpoint.sandbox += ["--setenv", "GIT_EXEC_PATH", "/bin", "--setenv", "GIT_CONFIG_NOSYSTEM", "1"]


def run_tool(endpoint, program, *args, expected=0):
    child = endpoint.start(*args, program=program, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
    try:
        out, err = child.communicate(timeout=15)
    finally:
        stop(child)
    require(child.returncode == expected,
            f"{program} {' '.join(args)} returned {child.returncode}:\n{err.decode(errors='replace')}")
    return sp.CompletedProcess(args, child.returncode, out, err)


def verify(host, client, peer, stack, rsync, rsync_lib):
    git = shutil.which("git")
    require(git is not None, "Git is required")
    tools_for(host, {"/bin/git": git, "/bin/git-upload-pack": git, "/bin/git-receive-pack": git,
                     "/bin/rsync": rsync, "/bin/cat": shutil.which("cat"), "/usr/bin/env": shutil.which("env")}, rsync_lib)
    helpers = {"/bin/" + name: BIN / name for name in ("git-remote-shh", "git-shh-push", "shh-sync")}
    tools_for(client, {"/bin/git": git, "/bin/rsync": rsync, **helpers}, rsync_lib)
    client.sandbox += ["--setenv", "GIT_SSH_COMMAND", "shh --tool", "--setenv", "GIT_TRACE_PACKET", "1"]
    for endpoint in (host, client):
        require(b"rsync  version" in run_tool(endpoint, "/bin/rsync", "--version").stdout, "invalid rsync executable")

    with network(peer), socket.socket(type=socket.SOCK_DGRAM) as probe:
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
    listener = f"{HOST}:{port}"
    daemon = host.start("--listen", listener, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, daemon)
    require(select.select([daemon.stderr], [], [], 6)[0], "service startup timed out")
    require(daemon.stderr.readline().strip() == f"shhd: listening on {listener}".encode(), "not listening")
    client.run("pair", "lab", data=host.run("invite", "--allow", "exec").stdout)

    data = bytes(range(256)) * 259
    binary = client.run("--tool", "-T", "lab", "cat;", r"printf '\001\377' >&2; exit 42", data=data, expected=42)
    require(binary.stdout == data and binary.stderr == b"\x01\xff", "tool stream changed binary data or status")
    unknown_option = client.run("--tool", "-J", "other", "lab", "printf bad > forbidden", expected=255)
    account = client.run("--tool", "-l", "other", "lab", "printf bad > forbidden", expected=255)
    port_change = client.run("--tool", "-p", str((port % 65534) + 1), "lab", "printf bad > forbidden", expected=255)
    implicit = client.run("lab", "printf", "bad > forbidden", expected=255)
    require(all(b"no command sent" in p.stderr.lower() for p in (unknown_option, account, port_change))
            and b"invalid arguments" in implicit.stderr and not (host.home / "forbidden").exists(),
            "an unsupported or implicit tool call reached the account")
    code = client.run("--tool", "-C", "-v", "lab", "printf result; exit 255", expected=255)
    require(code.stdout == b"result" and b"compression unavailable" in code.stderr and b"unknown" not in code.stderr,
            "tool stdout, verbose notice or remote exit 255 was lost")
    started = time.monotonic()
    longer = client.run("--tool", "-o", "ConnectTimeout=1", "lab", "sleep 2; printf completed")
    require(longer.stdout == b"completed" and not longer.stderr and time.monotonic() - started >= 2,
            "tool ConnectTimeout cut off a running command")

    def run_git(*args):
        return run_tool(client, "/bin/git", *args)

    project = "/home/test/repo 'two'.git"
    host.run("init", "--bare", "--initial-branch=main", project, program="/bin/git")
    run_git("init", "--initial-branch=main", "source")
    (client.home / "source/data").write_bytes(data)
    run_git("-C", "source", "add", "data")
    run_git("-C", "source", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-m", "Synthetic object")
    direct = "lab:" + project
    run_git("-C", "source", "push", direct, "HEAD:main")
    clone = run_git("clone", direct, "clone")
    require(b"< version 2" in clone.stderr and (client.home / "clone/data").read_bytes() == data,
            "ordinary Git did not preserve the path and bytes over protocol v2")
    uri = "shh://lab" + quote(project)
    run_git("clone", uri, "helper-clone")
    require((client.home / "helper-clone/data").read_bytes() == data, "literal remote helper changed the object")
    run_git("-C", "source", "shh-push", uri, "review")
    oid = run_git("-C", "source", "rev-parse", "HEAD").stdout.decode().strip()
    run_git("-C", "source", "shh-push", "--check", uri, "review", oid)
    remote = host.run("--git-dir", project, "show", "review:data", program="/bin/git")
    require(remote.stdout == data, "the checked remote ref did not name the intended bytes")
    print("Ordinary Git v2, literal shh:// helper, one checked push and exact binary objects passed.", flush=True)

    folder = client.home / "send"
    folder.mkdir()
    (folder / "a file's.bin").write_bytes(data)
    run_tool(client, "/bin/rsync", "-ais", "-e", "shh --tool", "send/", "lab:incoming/")
    require((host.home / "incoming/a file's.bin").read_bytes() == data, "rsync upload mismatch")
    run_tool(client, "/bin/rsync", "-ais", "-e", "shh --tool", "lab:incoming/", "restored/")
    run_tool(client, "/bin/rsync", "-ais", "-e", "shh --tool", "lab:missing/", "missing/", expected=23)
    require((client.home / "restored/a file's.bin").read_bytes() == data, "rsync download mismatch")
    run_tool(client, "/bin/shh-sync", "send/", "lab:synced/")
    previous = (host.home / "synced/a file's.bin").stat()
    (host.home / "synced/a file's.bin").write_bytes(bytes([data[0] ^ 1]) + data[1:])
    os.utime(host.home / "synced/a file's.bin", ns=(previous.st_atime_ns, previous.st_mtime_ns))
    run_tool(client, "/bin/shh-sync", "send/", "lab:synced/")
    require((host.home / "synced/a file's.bin").read_bytes() == data, "shh-sync missed a same-size corruption")
    print("rsync paths, exit 23, upload and download bytes, and shh-sync checksum repair passed.", flush=True)

    stop(daemon)
    config = client.run("--tool", "-G", "-p", str(port), "lab")
    require(config.stdout == f"hostname lab\nport {port}\n".encode() and not config.stderr,
            "Git option probe did not stay local")
    with network(peer):
        sink = stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
        sink.bind((HOST, port))
    started = time.monotonic()
    timeout = client.run("--tool", "-o", "ConnectTimeout=1", "lab", "printf bad > forbidden", expected=255)
    elapsed = time.monotonic() - started
    require(0.95 <= elapsed <= 2 and not timeout.stdout and b"Nothing started. Try again." in timeout.stderr
            and select.select([sink], [], [], 1)[0], "tool ConnectTimeout did not bound an actual connection attempt")
    print(f"ConnectTimeout=1: silent peer returned the definite pre-work timeout in {elapsed:.3f}s.", flush=True)
    require(not (host.home / "forbidden").exists(), "unexpected tool effect")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rsync", type=lambda path: Path(path).resolve(strict=True), required=True)
    parser.add_argument("--rsync-lib", type=lambda path: Path(path).resolve(strict=True))
    args = parser.parse_args()
    require(os.geteuid() != 0, "run as an ordinary user")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"), "not isolated")
    os.umask(0o077)
    if args.rsync_lib:
        os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (str(args.rsync_lib), os.environ.get("LD_LIBRARY_PATH"))))
    with tempfile.TemporaryDirectory() as work, cable() as peer, contextlib.ExitStack() as stack:
        host, client = Endpoint(Path(work), peer, "shhd"), Endpoint(Path(work), 1, "shh")
        verify(host, client, peer, stack, args.rsync, args.rsync_lib)


if __name__ == "__main__":
    main()
