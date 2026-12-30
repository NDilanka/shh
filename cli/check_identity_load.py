"""Measure ordinary device operations with an active shell at 32 and 96 jobs."""
import argparse
import contextlib
import os
from pathlib import Path
import re
import secrets
import select
import subprocess as sp
import sys
import tempfile
import threading
import time

from check_registry import console, processes
from check_capacity import metrics
from end_to_end import Endpoint, HOST, cable, eventually, lease_held, require, stop


def echo(master, ready, done, gaps):
    os.write(master, b"tag=echo\n")
    last = time.monotonic()
    while not done.is_set():
        token = secrets.token_hex(8).encode()
        os.write(master, b"echo $tag:" + token + b"\n")
        data = bytearray()
        while b"echo:" + token not in data:
            if not select.select([master], [], [], 3)[0]:
                gaps.append(float("inf"))
                ready.set()
                return
            data += os.read(master, 16384)
        now = time.monotonic()
        gaps.append(now - last)
        last = now
        ready.set()
        done.wait(0.025)


def durations(directory):
    elapsed = []
    for path in directory.glob("events.*"):
        locks = {}
        for line in path.read_text().splitlines():
            if "identity.lock>" not in line or " = 0 " not in line:
                continue
            match = re.search(r"^(\d+\.\d+) (flock|close)\((\d+)<", line)
            if not match:
                continue
            stamp, call, fd = match.groups()
            if call == "flock" and "LOCK_EX" in line:
                took = float(line.split("<")[-1].rstrip(">"))
                locks[fd] = float(stamp) + took
            elif call == "close" and fd in locks:
                elapsed.append(float(stamp) - locks.pop(fd))
    require(len(elapsed) > 10, "missing lock samples")
    print(f"{len(elapsed)} identity lock samples; longest {max(elapsed)*1000:.2f} ms", flush=True)


def measure(host, client, stack, count, trace):
    if trace:
        host.sandbox = ["strace", "--kill-on-exit", "-ff", "-qq", "-ttt", "-T", "-yy", "-e",
                        "trace=flock,close", "-o", str(host.home.parent / "events"), *host.sandbox]
    daemon = host.start("--listen", HOST + ":0", stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, daemon)
    require(select.select([daemon.stderr], [], [], 6)[0] and b"listening" in daemon.stderr.readline(),
            "private service failed to start")
    root, = processes("shhd")
    aliases = ["mybox", "other"] + [f"box{i}" for i in range(3, 17)]
    grant = "exec,terminal,attach.read,attach.write"
    for name in aliases:
        client.run("pair", name, data=host.run("invite", "--allow", grant).stdout)

    def enroll(alias):
        client.run("pair", alias, data=host.run("invite", "--allow", grant).stdout)
        return host.run("devices").stdout.splitlines()[-2].split()[0].decode()

    retired = enroll("retired")
    fd, gone, session = console(client, stack, "retired")
    eventually(lambda: lease_held(host.home / "lease"))
    os.write(fd, b"exit 0\n")
    require(gone.wait(timeout=6) == 0, "could not prepare pending removal")
    rootdir = host.home / ".shhd"
    marker = rootdir / ("t-" + session.decode() + ".stopped")
    eventually(marker.exists)
    held = rootdir / "held"
    marker.rename(held)
    master, terminal, _ = console(client, stack)
    eventually(lambda: lease_held(host.home / "lease"))
    active = []
    for i, alias in enumerate(aliases):
        if i and count == 32:
            break
        for _ in range(31 if i == 0 else 32 if i == 1 else 6 if i == 2 else 2):
            p = client.start(alias, "printf ready; read line", stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
            stack.callback(stop, p)
            require(select.select([p.stdout], [], [], 5)[0] and p.stdout.read(5) == b"ready",
                    f"could only start {1 + len(active)} jobs")
            active.append(p)
    require(len(active) + 1 == count, "incorrect workload")
    metrics(root, "active")
    gaps = []
    ready, done = threading.Event(), threading.Event()
    reader = threading.Thread(target=echo, args=(master, ready, done, gaps))
    reader.start()
    try:
        require(ready.wait(4), "echo did not start")
        pending = host.start("remove", retired, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, pending)
        eventually(lambda: session in host.run("devices").stdout)
        for i in range(3):
            identity = enroll(f"fixture{i}")
            require(len(identity) == 64, "device id missing")
            host.run("remove", identity)
        require(pending.wait(timeout=8) == 255, "pending removal completed without proof")
        held.rename(marker)
        eventually(lambda: retired.encode() + b" removed " in host.run("devices").stdout)
    finally:
        done.set()
        reader.join(timeout=5)
    print(f"{count} jobs, {len(gaps)} echoes, max gap {max(gaps)*1000:.2f} ms, trace={trace}", flush=True)
    require(len(gaps) > 10 and max(gaps) <= 0.250, "echo gap above 250 ms")
    os.write(master, b"exit 0\n")
    require(terminal.wait(timeout=6) == 0, "terminal did not exit")
    for p in active:
        p.communicate(b"finish\n", timeout=6)
        require(p.returncode == 0, "drain failed")
    if trace:
        durations(host.home.parent)
    time.sleep(8)
    metrics(root, "settled 8s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", choices=[32, 96], type=int, default=32)
    parser.add_argument("--trace", action="store_true")
    opts = parser.parse_args()
    require(os.getuid() != 0, "ordinary user required")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
            "network namespace did not change")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base, cable() as peer, contextlib.ExitStack() as stack:
        measure(Endpoint(Path(base), peer, "shhd"), Endpoint(Path(base), 1, "shh"), stack, opts.jobs, opts.trace)
