"""Compare separate client and host CPU and context switches on a private cable."""

import argparse
import contextlib
import json
import os
from pathlib import Path
import pty
import select
import socket
import subprocess as sp
import sys
import tempfile
import termios
import time

import end_to_end as e2e


CASES = ("zero", "terminal", "forward", "many", "silent")


def port(address=e2e.LO):
    with socket.socket() as sock:
        sock.bind((address, 0))
        return sock.getsockname()[1]


def inspect(roots):
    pending = list(roots)
    seen = set()
    rows = {}
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        proc = Path("/proc") / str(pid)
        for task in (proc / "task").iterdir():
            pending.extend(map(int, (task / "children").read_text().split()))
            status = dict(line.split(":", 1) for line in (task / "status").read_text().splitlines() if ":" in line)
            cpu = int((task / "schedstat").read_text().split()[0])
            rows[int(task.name)] = (cpu, int(status["voluntary_ctxt_switches"]), int(status["nonvoluntary_ctxt_switches"]))
    return seen, rows


def delta(first, last):
    before_processes, before_threads = first
    after_processes, after_threads = last
    e2e.require(before_processes == after_processes and before_threads.keys() == after_threads.keys(),
                "process or thread set changed during idle measurement")
    numbers = [sum(after_threads[tid][i] - before_threads[tid][i] for tid in before_threads) for i in range(3)]
    return dict(cpu_ms=round(numbers[0] / 1e6, 3), voluntary=numbers[1], involuntary=numbers[2],
                processes=len(before_processes), threads=len(before_threads))


def ready(fd, expected, seconds=10):
    end = time.monotonic() + seconds
    data = bytearray()
    while expected not in data:
        time_left = end - time.monotonic()
        e2e.require(time_left > 0 and select.select([fd], [], [], time_left)[0], "no fixture response")
        chunk = os.read(fd, 8192)
        e2e.require(chunk, "fixture exited before its response")
        data.extend(chunk)
    return bytes(data)


def launch_terminal(start, stack, prompt):
    master, slave = pty.openpty()
    stack.callback(os.close, master)
    termios.tcsetwinsize(slave, (28, 94))
    try:
        child = start(stdin=slave, stdout=slave, stderr=slave, preexec_fn=e2e.controlling_tty)
    finally:
        os.close(slave)
    stack.callback(e2e.stop, child)
    ready(master, prompt)
    terminal_ping(master, "before")
    return child, master


def terminal_ping(master, label):
    os.write(master, f"printf 'ready:%s\\n' {label}\r".encode())
    ready(master, f"ready:{label}\r\n".encode())


def listen_inode(number):
    return listening().get(number)


def listening():
    result = {}
    for row in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = row.split()
        if fields[1].startswith("0100007F:") and fields[3] == "0A":
            result[int(fields[1].split(":")[1], 16)] = fields[9]
    return result


def shh(base, peer, stack, case, target, count):
    host = e2e.Endpoint(base, peer, "shhd")
    client = e2e.Endpoint(base, 1, "shh")
    with e2e.network(peer), socket.socket(type=socket.SOCK_DGRAM) as probe:
        probe.bind((e2e.HOST, 0))
        address = f"{e2e.HOST}:{probe.getsockname()[1]}"
    daemon = host.start("--listen", address, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(e2e.stop, daemon)
    ready(daemon.stderr.fileno(), f"listening on {address}".encode())
    clients = []
    master = None
    if case == "terminal":
        rights = "terminal,attach.read,attach.write"
        client.run("pair", "box", data=host.run("invite", "--allow", rights).stdout)
        child, master = launch_terminal(lambda **o: client.start("box", **o), stack, b"detached jobs keep running")
        clients.append(child)
    ports = []
    route = f"0:{target}"
    for i in range(count):
        alias = "box-a" if i < 32 else "box-b"
        if i in (0, 32):
            grants = ("invite", "--allow", "forward.local", "--target", route)
            client.run("pair", alias, data=host.run(*grants).stdout)
        previous = listening().keys()
        proc = client.start("-N", "-L", route, alias,
                            stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
        stack.callback(e2e.stop, proc)
        clients.append(proc)
        e2e.eventually(lambda: len(listening().keys() - previous) == 1, timeout=8)
        number, = listening().keys() - previous
        ports.append(number)
    return daemon, clients, master, ports


def openssh(base, peer, stack, case, target, ports, nss):
    env = dict(PATH="/usr/bin:/bin", HOME=str(base), LANG="C", TERM="xterm-256color")
    for name in ("host", "user"):
        sp.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "fixture",
                "-f", base / name], check=True, env=env, timeout=5)
    (base / "passwd").write_text(f"fixture:x:{os.getuid()}:{os.getgid()}:fixture:{base}:/bin/sh\n")
    (base / "group").write_text(f"fixture:x:{os.getgid()}:\n")
    with e2e.network(peer):
        number = port(e2e.HOST)
    pin = base / "known"
    pin.write_text(f"[{e2e.HOST}]:{number} " + (base / "host.pub").read_text())
    cfg = base / "server_config"
    cfg.write_text(f"""ListenAddress {e2e.HOST}
Port {number}
HostKey {base}/host
PidFile {base}/pid
AuthorizedKeysFile {base}/user.pub
AllowUsers fixture
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitUserRC no
AllowTcpForwarding local
PermitOpen {target}
GatewayPorts no
UseDNS no
""")
    server_env = dict(env, LD_PRELOAD=str(nss), NSS_WRAPPER_PASSWD=str(base / "passwd"),
                      NSS_WRAPPER_GROUP=str(base / "group"))
    with e2e.network(peer):
        daemon = sp.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", cfg], env=server_env, stdin=sp.DEVNULL,
                          stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(e2e.stop, daemon)
    ready(daemon.stderr.fileno(), f"Server listening on {e2e.HOST}".encode())
    command = ["/usr/bin/ssh", "-F", "/dev/null", "-p", str(number), "-i", base / "user",
               "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
               "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={pin}",
               "-o", "StrictHostKeyChecking=yes", "-o", "ExitOnForwardFailure=yes",
               "-o", "ControlMaster=no", "-o", "ControlPath=none"]
    remote = "fixture@" + e2e.HOST
    clients = []
    master = None
    if case == "terminal":
        child, master = launch_terminal(lambda **o: sp.Popen([*command, "-tt", remote], env=env, **o), stack, b"$ ")
        clients.append(child)
    if ports:
        forwards = [arg for number in ports for arg in ("-L", f"{e2e.LO}:{number}:{target}")]
        child = sp.Popen([*command, "-N", *forwards, remote], env=env,
                         stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
        stack.callback(e2e.stop, child)
        clients.append(child)
    return daemon, clients, master


def measure(base, peer, stack, args):
    with e2e.network(peer):
        target = stack.enter_context(socket.socket())
        target.bind((e2e.LO, 0))
        target.listen()
    target.settimeout(4)
    dest = f"{e2e.LO}:{target.getsockname()[1]}"
    count = 33 if args.case == "many" else int(args.case in ("forward", "silent"))
    if args.protocol == "ssh":
        chosen = set()
        while len(chosen) < count:
            chosen.add(port())
        ports = sorted(chosen)
        daemon, clients, master = openssh(base, peer, stack, args.case, dest, ports, args.nss)
    else:
        daemon, clients, master, ports = shh(base, peer, stack, args.case, dest, count)
    def established(number):
        for process in clients:
            if process.poll() is not None:
                raise RuntimeError(f"{args.protocol} client stopped before measurement")
        return listen_inode(number) is not None

    for number in ports:
        e2e.eventually(lambda: established(number), timeout=8)
        e2e.exchange(number, target)
    inodes = [listen_inode(number) for number in ports]
    call = service = None
    if args.case == "silent":
        call = stack.enter_context(socket.create_connection((e2e.LO, ports[0]), timeout=4))
        service = stack.enter_context(target.accept()[0])
        service.settimeout(4)
    time.sleep(10)
    if master is not None:
        terminal_ping(master, "after-idle")
    for number in ports:
        e2e.exchange(number, target)
    # Do not count the tail of OpenSSH's post-keystroke padding as idle work.
    time.sleep(10)
    host_pids = [daemon.pid]
    client_pids = [proc.pid for proc in clients]
    started = time.monotonic()
    before_host, before_client = inspect(host_pids), inspect(client_pids)
    time.sleep(args.seconds)
    host, client = delta(before_host, inspect(host_pids)), delta(before_client, inspect(client_pids))
    elapsed = time.monotonic() - started
    e2e.require(all(proc.poll() is None for proc in [daemon, *clients]), "measured process ended")
    e2e.require(inodes == [listen_inode(number) for number in ports], "a listener was replaced")
    if service is not None:
        call.sendall(b"still linked")
        e2e.require(service.recv(12, socket.MSG_WAITALL) == b"still linked", "silent connection did not recover")
        service.sendall(b"reply")
        e2e.require(call.recv(5, socket.MSG_WAITALL) == b"reply", "silent connection did not reply")
    if master is not None:
        terminal_ping(master, "after-measurement")
    for number in ports:
        e2e.exchange(number, target)
    for endpoint in (host, client):
        endpoint["transport_connections"] = len(clients)
        endpoint["forwarded_tcp_connections"] = int(service is not None)
    print(json.dumps(dict(protocol=args.protocol, case=args.case, seconds=round(elapsed, 3),
                          listeners=len(ports), host=host, client=client)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", choices=("shh", "ssh"), required=True)
    parser.add_argument("--case", choices=CASES, required=True)
    parser.add_argument("--seconds", choices=(3, 60), type=int, default=60)
    parser.add_argument("--nss", type=Path, help="Local libnss_wrapper.so for the private OpenSSH account")
    args = parser.parse_args()
    if args.protocol == "ssh" and not (args.nss and args.nss.is_absolute() and args.nss.is_file()):
        parser.error("--protocol ssh requires an absolute --nss library path")
    e2e.require(os.getuid() != 0, "run as an ordinary user")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, *sys.argv])
    e2e.require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
                "network namespace did not change")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base, e2e.cable() as peer, contextlib.ExitStack() as stack:
        measure(Path(base), peer, stack, args)


if __name__ == "__main__":
    main()
