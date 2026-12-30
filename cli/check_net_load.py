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
from check_registry import console, processes
from end_to_end import (BIN, HOST, LO, Endpoint, bindings, cable, eventually, exchange, network,
                        lease_held, port_free, require, stop)


def receive(sock, size):
    payload = bytearray()
    while len(payload) < size:
        chunk = sock.recv(size - len(payload))
        require(chunk, "short forwarded payload")
        payload += chunk
    return bytes(payload)


def idle_sample(label, root, target, count):
    pids = processes("shh")
    require(len(pids) == count or (count is None and pids),
            f"unexpected client count before idle sample: {len(pids)}")
    require(target is None or not select.select([target], [], [], 0)[0],
            "queued forward before idle sample")
    before = {p: resources(p) for p in (root, *pids)}
    time.sleep(10)
    require(processes("shh") == pids and (target is None or not select.select([target], [], [], 0)[0]),
            "a client changed or a forward arrived during idle sample")
    after = {p: resources(p) for p in before}

    def totals(group):
        cpu = sum(after[p][0] - before[p][0] for p in group)
        switches = sum(max(0, n - before[p][1].get(t, 0))
                       for p in group for t, n in after[p][1].items())
        return f"{cpu:.3f} CPU s, {switches} switches"

    print(f"{label} +10s: host {totals((root,))}; all clients {totals(pids)}", flush=True)
    return after[root][0] - before[root][0]


def exercise(host, client, stack, measure_idle=False, terminal_only=False):
    daemon = host.start("--listen", HOST + ":0", stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(stop, daemon)
    require(select.select([daemon.stderr], [], [], 6)[0] and b"listening" in daemon.stderr.readline(),
            "private service failed to start")
    root, = processes("shhd")
    if terminal_only:
        client.run("pair", "termload", data=host.run("invite", "--allow",
                   "terminal,attach.read,attach.write").stdout)
        fd, terminal, _ = console(client, stack, "termload")
        eventually(lambda: lease_held(host.home / "lease"))
        idle_sample("1 idle terminal", root, None, None)
        os.write(fd, b"exit 0\n")
        require(terminal.wait(timeout=5) == 0, "idle terminal did not stop")
        return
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

    if measure_idle:
        idle_sample("0 idle listeners", root, target, 0)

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
    if measure_idle:
        exchange(port, target)
        idle_sample("1 idle listener", root, target, 1)
        first = time.monotonic()
        exchange(port, target)
        print(f"first full forwarded round trip after idle: {(time.monotonic()-first)*1000:.2f} ms",
              flush=True)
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
    _, idle = metrics(root, "32 A listeners and 1 B listener")
    cpu = idle_sample("33 idle listeners", root, target, 33)
    require(cpu <= 1 and idle["Threads"] < 16, "idle listeners consumed excessive CPU or handlers")
    print("All 33 listeners returned exact private loopback responses; A's next listener was refused", flush=True)
    if measure_idle:
        with socket.create_connection((LO, forwards[-1][1]), timeout=4) as caller, target.accept()[0] as service:
            service.settimeout(4)
            caller.sendall(b"open")
            require(receive(service, 4) == b"open", "silent forwarded connection did not open")
            idle_sample("33 listeners with 1 open silent TCP connection", root, target, 33)
            service.sendall(b"done")
            require(receive(caller, 4) == b"done", "silent forwarded connection did not recover")
    # Fill A's execution pool to make every valid extra opener a real refusal.
    jobs = []
    for i in range(32):
        p = client.start("mybox", "printf ready; read line", stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        stack.callback(stop, p)
        if not (select.select([p.stdout], [], [], 5)[0] and p.stdout.read(5) == b"ready"):
            error = os.read(p.stderr.fileno(), 4096) if select.select([p.stderr], [], [], 0)[0] else b""
            raise RuntimeError(f"job {i + 1} did not start: status={p.poll()} stderr={error!r}")
        jobs.append(p)
    client.sandbox += bindings({"/bin/slow": BIN / "slow"})
    partial = client.start("partial", program="/bin/slow", stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, partial)
    require(select.select([partial.stdout], [], [], 3)[0] and partial.stdout.readline() == b"opened\n",
            "partial opener missing")
    start = time.monotonic()
    require(partial.poll() is None, "partial opener closed before its deadline")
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
        require(samples[-1] < 2, "B delayed by opener burst or unread refusal")
        time.sleep(0.125)
    partial_status = partial.wait(timeout=3)
    closed = partial.stdout.readline().split()
    require(partial_status == 0 and len(closed) == 2 and closed[0] == b"closed",
            f"partial opener did not confirm a peer close: status={partial_status}, response={closed!r}")
    closed_ns = int(closed[1])
    require(9_000_000_000 <= closed_ns <= 11_000_000_000, f"partial opener closed after {closed_ns} ns")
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
        exercise(Endpoint(Path(base), peer, "shhd"), Endpoint(Path(base), 1, "shh"), stack,
                 measure_idle="--measure-idle" in sys.argv[1:],
                 terminal_only="--terminal-only" in sys.argv[1:])
