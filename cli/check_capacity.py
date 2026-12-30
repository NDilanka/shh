"""Paired, private Linux capacity checks. Never use an existing account."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import secrets
import select
import subprocess as sp
import sys
import tempfile
import time

from check_registry import console, processes
from end_to_end import Endpoint, HOST, cable, eventually, lease_held, require, stop


def resources(root):
    stats = (root / "stat").read_text().split()
    switches = {}
    files = []
    for p in (root / "task").iterdir():
        try:
            switches[p.name] = sum(int(line.split()[-1]) for line in (p / "status").read_text().splitlines()
                                   if "ctxt_switches:" in line)
        except FileNotFoundError:
            continue
    for p in (root / "fd").iterdir():
        try:
            files.append(os.readlink(p))
        except FileNotFoundError:
            continue
    return (int(stats[13]) + int(stats[14])) / os.sysconf("SC_CLK_TCK"), switches, sorted(files)


def job_fds(fds):
    return [fd for fd in fds if fd != "anon_inode:[eventfd]"]


def metrics(root, state):
    stats = (root / "stat").read_text().split()
    cpu = (int(stats[13]) + int(stats[14])) / os.sysconf("SC_CLK_TCK")
    fields = {k: int(v.split()[0]) for k, v in
              (s.split(":", 1) for s in (root / "status").read_text().splitlines())
              if k in ("VmRSS", "VmHWM", "Threads")}
    print(state, fields, "cpu", cpu, flush=True)
    require(fields["VmHWM"] < 256 * 1024, "server exceeded 256 MiB")
    return cpu, fields


def run(host, client, stack, count, rounds):
    daemon = host.start("--listen", HOST + ":0", stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, daemon)
    require(select.select([daemon.stderr], [], [], 6)[0] and b"listening" in daemon.stderr.readline(),
            "private service failed to start")
    root, = processes("shhd")
    aliases = ["mybox", "other"] + [f"box{i}" for i in range(3, 18)]
    for name in aliases[:17 if count == 96 else 2]:
        client.run("pair", name, data=host.run("invite", "--allow",
                   "exec,terminal,attach.read,attach.write").stdout)
    a = aliases[0]
    b = aliases[1]
    require(client.run(a, "printf ready").stdout == b"ready", "A not working")
    require(client.run(b, "printf ready").stdout == b"ready", "B not working")
    metrics(root, "idle")
    baseline = job_fds(resources(root)[2])
    if count >= 32:
        master, proc, _ = console(client, stack)
        eventually(lambda: lease_held(host.home / "lease"))
        before = metrics(root, "prompt")[0]
        time.sleep(10)
        require(metrics(root, "prompt+10s")[0] - before <= 1, "idle CPU above 1 second per 10")
        os.write(master, b"exit 0\n")
        require(proc.wait(timeout=5) == 0, "shell did not exit")
    active = []

    def hold(alias):
        job = secrets.token_hex(16)
        p = client.start("--request", job, alias, "printf ready; read line; printf 'reply:%s' \"$line\"",
                         stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, p)
        require(select.select([p.stdout], [], [], 5)[0] and p.stdout.read(5) == b"ready",
                f"only {len(active)} started")
        active.append((p, alias, job))

    def busy(alias):
        job = secrets.token_hex(16)
        with tempfile.TemporaryFile() as result:
            fd = result.fileno()
            start = time.monotonic()
            p = client.run("--request", job, "--result-fd", str(fd), alias, "echo bad >> forbidden",
                           fds=(fd,), expected=255)
            elapsed = time.monotonic() - start
            result.seek(0)
            require(json.load(result) == {"id": job, "state": "busy"} and b"host busy" in p.stderr,
                    "missing busy result")
            require(elapsed < 2 and not (host.home / "forbidden").exists(), "silent wait or effect")
            print(f"{alias} refused in {elapsed:.3f}s", flush=True)

    def verify():
        _, who, job = active[0]
        require(json.loads(client.run("status", who, job).stdout) == {"id": job, "state": "running"},
                "status blocked")
        client.run("list", who)
        require(len(active) < 32 or not (host.home / "forbidden").exists(), "late execution")

    def drain():
        for p, _, job in active:
            data, _ = p.communicate(job.encode() + b"\n", timeout=5)
            require(data == b"reply:" + job.encode() and p.returncode == 0, "crossed streams")
        active.clear()
        require(not (host.home / "forbidden").exists(), "queued execution")
        try:
            eventually(lambda: job_fds(resources(root)[2]) == baseline)
        except RuntimeError as err:
            current = resources(root)[2]
            raise RuntimeError(f"descriptor baseline {baseline}; after drain {current}") from err
        require(len(processes("shh")) == 0, "client process leaked")
        figures = metrics(root, "drained")[1]
        figures["wake_fds"] = resources(root)[2].count("anon_inode:[eventfd]")
        print(f'pooled wake descriptors: {figures["wake_fds"]}', flush=True)
        return figures

    peaks = []
    for round_no in range(rounds):
        print(f"round {round_no + 1}", flush=True)
        for _ in range(min(count, 32)):
            hold(a)
        metrics(root, f"{len(active)} jobs")
        if count >= 32:
            busy(a)
        require(client.run(b, "printf available").stdout == b"available", "B blocked by A")
        verify()
        if count == 96:
            for i, name in enumerate(aliases[1:16]):
                for _ in range(32 if i == 0 else 6 if i == 1 else 2):
                    hold(name)
            require(len(active) == 96, "incorrect full load")
            metrics(root, "full")
            verify()
            busy(a)
            busy(aliases[16])
            require(b"no guaranteed slots" in host.run("devices").stdout, "missing capacity notice")
        peaks.append(drain())
    if rounds > 1:
        require(max(m["Threads"] for m in peaks) <= 108, "threads did not stay near peak admission")
        require(peaks[-1]["wake_fds"] <= peaks[1]["wake_fds"], "wake descriptors kept growing after warmup")
        require(peaks[-1]["VmRSS"] - peaks[1]["VmRSS"] <= 8192, "resident memory kept growing after warmup")
        for alias in (a, b):
            for _ in range(32):
                hold(alias)
        require(len(active) == 64, "fresh 32 + 32 job slots did not reopen")
        drain()
        cpu, switches, _ = resources(root)
        time.sleep(10)
        end_cpu, end_switches, fds = resources(root)
        per_thread = {tid: max(0, n - switches.get(tid, 0)) for tid, n in end_switches.items()}
        wakes = sum(per_thread.values())
        print(f"idle +10s: {end_cpu - cpu:.3f} CPU s, {wakes} context switches, "
              f"{len(fds)} descriptors", flush=True)
        main_wakes = per_thread.pop(root.name, 0)
        print(f"main {main_wakes} switches; busiest four other threads "
              f"{sorted(per_thread.values(), reverse=True)[:4]}", flush=True)
        require(end_cpu - cpu <= 1 and wakes <= 600 and job_fds(fds) == baseline,
                "excess idle CPU/wakeups or descriptor leak")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", choices=[6, 32, 96], type=int, default=32)
    parser.add_argument("--rounds", choices=[1, 5, 20], type=int, default=1)
    opts = parser.parse_args()
    require(os.getuid() != 0, "ordinary user required")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
            "network namespace did not change")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base, cable(1800 if opts.rounds == 20 else 600) as peer, contextlib.ExitStack() as stack:
        run(Endpoint(Path(base), peer, "shhd"), Endpoint(Path(base), 1, "shh"), stack, opts.jobs, opts.rounds)
