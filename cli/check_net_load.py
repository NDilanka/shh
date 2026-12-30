"""Stress the paired daemon with real loopback forwards and idle feature openers."""
import contextlib
import os
from pathlib import Path
import select
import socket
import subprocess as sp
import sys
import tempfile
import time

from check_capacity import job_fds, metrics, resources
from check_registry import processes
from end_to_end import (BIN, HOST, LO, Endpoint, bindings, cable, eventually, exchange, network,
                        port_free, require, stop)


def receive(sock, size):
    payload = bytearray()
    while len(payload) < size:
        chunk = sock.recv(size - len(payload))
        require(chunk, "short forwarded payload")
        payload += chunk
    return bytes(payload)


def exercise(host, client, stack):
    daemon = host.start("--listen", HOST + ":0", stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, daemon)
    require(select.select([daemon.stderr], [], [], 6)[0] and b"listening" in daemon.stderr.readline(),
            "private service failed to start")
    root, = processes("shhd")
    with network(host.pid):
        target = stack.enter_context(socket.socket())
        target.bind((LO, 0))
        target.listen(64)
        target.settimeout(4)
    route = f"0:{LO}:{target.getsockname()[1]}"
    client.run("pair", "mybox", data=host.run("invite", "--allow", "exec,forward.local", "--target", route).stdout)
    client.run("pair", "other", data=host.run("invite", "--allow", "exec,forward.local", "--target", route).stdout)
    a_id, b_id = [line.split()[0].decode() for line in host.run("devices").stdout.splitlines()]
    client.run("other", "printf ready")
    baseline = job_fds(resources(root)[2])
    def listening():
        result = set()
        for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            fields = line.split()
            if fields[1].startswith("0100007F:") and fields[3] == "0A":
                result.add(int(fields[1].split(":")[1], 16))
        return result

    def begin(alias):
        previous = listening()
        proc = client.start("-N", "-L", route, alias, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, proc)
        eventually(lambda: len(listening() - previous) == 1)
        opened, = listening() - previous
        return proc, opened

    forward, port = begin("mybox")
    links = []
    with contextlib.ExitStack() as wires:
        for i in range(32):
            caller = wires.enter_context(socket.create_connection((LO, port), timeout=4))
            writer = wires.enter_context(target.accept()[0])
            writer.settimeout(4)
            marker = bytes([i + 1]) * 128
            caller.sendall(marker)
            require(receive(writer, len(marker)) == marker, f"forward {i} crossed")
            links.append((caller, writer, marker))
        resources_idle = metrics(root, "32 concurrent forward TCP sockets")
        start = time.monotonic()
        for round_no in range(8):
            for caller, writer, marker in links:
                msg = bytes([round_no]) + marker * 32
                caller.sendall(msg)
                writer.sendall(msg[::-1])
            for caller, writer, marker in links:
                expected = bytes([round_no]) + marker * 32
                require(receive(writer, len(expected)) == expected, "forward data changed")
                require(receive(caller, len(expected)) == expected[::-1], "forward return data changed")
        print(f"32 forward sockets, {len(links) * 8 * 4097 * 2} exact bytes in {time.monotonic()-start:.3f}s",
              flush=True)
        for caller, writer, _ in links:
            caller.shutdown(socket.SHUT_WR)
            writer.shutdown(socket.SHUT_WR)
        for caller, writer, _ in links:
            require(not caller.recv(1) and not writer.recv(1), "forward half-close failed")
        metrics(root, "forward workload drained")
    forwards = [(forward, port)] + [begin("mybox") for _ in range(31)]
    for _, opened in forwards:
        exchange(opened, target)
    before = listening()
    refused = client.run("-N", "-L", route, "mybox", expected=255)
    require(b"host busy" in refused.stderr and listening() == before, "33rd listener not explicitly refused")
    forwards.append(begin("other"))
    exchange(forwards[-1][1], target)
    require(client.run("other", "printf available").stdout == b"available", "B's command blocked")
    before, idle = metrics(root, "32 A listeners and 1 B listener")
    time.sleep(10)
    after, _ = metrics(root, "33 listeners idle +10s")
    require(after - before <= 1 and idle["Threads"] < 16, "idle listeners consumed excessive CPU or handlers")
    print("All 33 listeners returned exact private loopback responses; A's next listener was refused", flush=True)
    # Fill A's execution pool to make every valid extra opener a real refusal.
    jobs = []
    for _ in range(32):
        p = client.start("mybox", "printf ready; read line", stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, p)
        require(select.select([p.stdout], [], [], 5)[0] and p.stdout.read(5) == b"ready", "job did not start")
        jobs.append(p)
    client.sandbox += bindings({"/bin/slow": BIN / "slow"})
    partial = client.start("partial", program="/bin/slow", stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, partial)
    require(select.select([partial.stdout], [], [], 3)[0] and partial.stdout.readline() == b"opened\n",
            "partial opener missing")
    start = time.monotonic()
    require(partial.poll() is None, "partial opener closed before its deadline")
    runtime = []
    probes = []
    for _ in range(48):
        p = client.start("unread", program="/bin/slow", stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, p)
        probes.append(p)
    samples = []
    while time.monotonic() - start < 11.2:
        now = time.monotonic()
        require(client.run("other", "printf available").stdout == b"available", "B blocked by opener burst")
        samples.append(time.monotonic() - now)
        if partial.poll() is not None and not runtime:
            runtime.append(time.monotonic() - start)
        require(samples[-1] < 2, "B delayed by opener burst or unread refusal")
        time.sleep(0.125)
    require(partial.wait(timeout=3) == 0 and runtime and 8 <= runtime[0] <= 11.2,
            "partial opener did not hit its fixed deadline")
    for p in probes:
        require(p.wait(timeout=4) in (0, 1) and p.stdout.readline() == b"opened\n",
                "authenticated probe did not open")
    print(f"49 authenticated extra peers, {len(samples)} B commands, worst {max(samples):.3f}s", flush=True)
    require(resources_idle[1]["Threads"] < 32, "forward sockets held one thread each")
    for p in jobs:
        p.communicate(b"finish\n", timeout=5)
        require(p.returncode == 0, "waiting job did not drain")
    require(not (host.home / "unread-effect").exists(), "a refused opener ran late")
    require(client.run("mybox", "printf available").stdout == b"available", "A did not recover")
    host.run("remove", a_id)
    for proc, opened in forwards[:-1]:
        require(proc.wait(timeout=5) == 255 and port_free(opened), "removed A listener still open")
    exchange(forwards[-1][1], target)
    require(client.run("other", "printf available").stdout == b"available", "A removal disturbed B")
    host.run("remove", b_id)
    proc, opened = forwards[-1]
    require(proc.wait(timeout=5) == 255 and port_free(opened), "removed B listener still open")
    eventually(lambda: job_fds(resources(root)[2]) == baseline)
    metrics(root, "opener workload drained")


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
