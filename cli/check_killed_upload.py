"""A killed upload cannot strand another paired device or block revocation."""
import contextlib
import os
from pathlib import Path
import select
import signal
import subprocess as sp
import sys
import tempfile
import time

from check_capacity import job_fds, metrics, resources
from check_registry import processes
from end_to_end import Endpoint, HOST, cable, eventually, lease_held, require, stop


def exercise(host, client, stack):
    daemon = host.start("--listen", HOST + ":0", stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, daemon)
    require(select.select([daemon.stderr], [], [], 6)[0] and b"listening" in daemon.stderr.readline(),
            "private service failed to start")
    root, = processes("shhd")
    share = host.home / "share"
    share.mkdir(mode=0o700)
    client.run("pair", "mybox", data=host.run("invite", "--allow", "file.write,exec", "--root",
                                            "/home/test/share").stdout)
    client.run("pair", "other", data=host.run("invite", "--allow", "exec").stdout)
    identity = host.run("devices").stdout.splitlines()[0].split()[0].decode()
    require(len(identity) == 64, "missing enrolled ID")
    client.run("other", "printf ready")
    baseline = job_fds(resources(root)[2])
    waiting = []
    for _ in range(31):
        proc = client.start("mybox", "printf ready; read line", stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, proc)
        require(select.select([proc.stdout], [], [], 5)[0] and proc.stdout.read(5) == b"ready",
                "waiting job did not start")
        waiting.append(proc)
    before = processes("shh")
    (client.home / "upload").write_bytes(os.urandom(96 * 1024 * 1024))
    old = client.start("cp", "upload", "mybox:upload", stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, old)
    eventually(lambda: bool(processes("shh") - before))
    proc, = processes("shh") - before
    pid = int(proc.name)
    deadline = time.monotonic() + 6
    while True:
        candidates = list(share.glob(".shh-part-*"))
        if candidates and candidates[0].stat().st_size:
            part = candidates[0]
            os.kill(pid, signal.SIGSTOP)
            break
        require(old.poll() is None and time.monotonic() < deadline, "upload did not reach staging")
        time.sleep(0.005)
    try:
        require(not (share / "upload").exists() and lease_held(part), "upload not paused in staging")
        blocked = client.run("mybox", "echo late > forbidden", expected=255)
        require(b"host busy" in blocked.stderr, "A's 33rd operation did not get capacity refusal")
        metrics(root, "31 commands and one live upload")
    finally:
        os.kill(pid, signal.SIGKILL)
    started = time.monotonic()
    require(client.run("other", "printf available").stdout == b"available", "B blocked by killed upload")
    elapsed = time.monotonic() - started
    require(elapsed < 2, "B delayed by A's killed upload")
    require(old.wait(timeout=5) in (137, -signal.SIGKILL), "upload was not killed")
    print(f"B answered {elapsed:.3f}s after killing A's upload; {part.stat().st_size} staged bytes", flush=True)
    host.run("remove", identity)
    eventually(lambda: part.exists() and not lease_held(part))
    for proc in waiting:
        require(proc.wait(timeout=6) != 0, "revoked command still accepted work")
    require(client.run("other", "printf available").stdout == b"available", "B blocked by removal")
    require(not (share / "upload").exists() and not (host.home / "forbidden").exists(),
            "abandoned or refused action had a late effect")
    eventually(lambda: job_fds(resources(root)[2]) == baseline)
    metrics(root, "after upload revocation and drain")


if __name__ == "__main__":
    require(os.getuid() != 0, "ordinary user required")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
            "network namespace did not change")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base, cable() as peer, contextlib.ExitStack() as stack:
        exercise(Endpoint(Path(base), peer, "shhd"), Endpoint(Path(base), 1, "shh"), stack)
