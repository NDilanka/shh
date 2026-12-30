"""Private Linux tests for terminal registration, revocation and restart."""
import contextlib
import os
from pathlib import Path
import pty
import re
import select
import signal
import socket
import subprocess as sp
import sys
import tempfile
import termios

from end_to_end import (Endpoint, HOST, cable, controlling_tty, eventually,
                        lease_held, network, require, stop)


def processes(name):
    found = set()
    for entry in Path("/proc").glob("[0-9]*/comm"):
        try:
            if entry.read_text().strip() == name:
                found.add(entry.parent)
        except ProcessLookupError:
            continue
        except FileNotFoundError:
            continue
    return found


def refused_terminal(client, *args):
    master, slave = pty.openpty()
    try:
        termios.tcsetwinsize(slave, (28, 100))
        p = client.start(*args, stdin=slave, stdout=slave,
                         stderr=slave, preexec_fn=controlling_tty)
        try:
            require(p.wait(timeout=6) == 255, "unexpected terminal success")
        finally:
            stop(p)
    finally:
        os.close(slave)
        os.close(master)


def console(client, stack, alias="mybox"):
    master, slave = pty.openpty()
    stack.callback(os.close, master)
    termios.tcsetwinsize(slave, (28, 100))
    proc = client.start(alias, stdin=slave, stdout=slave, stderr=slave, preexec_fn=controlling_tty)
    os.close(slave)
    stack.callback(stop, proc)
    output = bytearray()

    def opened():
        if select.select([master], [], [], 0.1)[0]:
            output.extend(os.read(master, 16384))
        return re.search(rb"shh: terminal ([0-9a-f]{32});", output)

    eventually(opened)
    session = re.search(rb"shh: terminal ([0-9a-f]{32});", output)[1]
    os.write(master, b"exec 9>lease; flock -n 9 && echo ready\n")
    return master, proc, session


def case(host, client, stack, status, mode):
    with network(host.pid), socket.socket(type=socket.SOCK_DGRAM) as probe:
        probe.bind((HOST, 0))
        listen = f"{HOST}:{probe.getsockname()[1]}"

    def startup_failure(process, first=b""):
        try:
            _, rest = process.communicate(timeout=1)
        except sp.TimeoutExpired as err:
            rest = err.stderr or b""
        code = process.poll()
        status = "still running" if code is None else f"exit {code}"
        detail = (first + rest).decode(errors="replace").strip()
        return f"host {status}, stderr: {detail!r}"

    def started(process, pending=None):
        if not select.select([process.stderr], [], [], 6)[0]:
            raise RuntimeError(f"no startup response ({startup_failure(process)})")
        if pending:
            warning = process.stderr.readline()
            require(pending in warning and b"may still be running" in warning,
                    "missing worker-specific startup warning")
            print(warning.decode().strip(), flush=True)
        first = process.stderr.readline()
        ready = first.strip() == f"shhd: listening on {listen}".encode()
        return process, ready, first

    def start(pending=None):
        # communicate() must still see stderr after the first startup line is read.
        process = host.start("--listen", listen, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE, bufsize=0)
        stack.callback(stop, process)
        return started(process, pending)

    def interrupt(process):
        # Keep the test PID namespace alive so orphaned workers survive the daemon.
        child, = processes("shhd")
        fd = os.pidfd_open(int(child.name))
        try:
            require(child.joinpath("cmdline").read_bytes() == b"shhd\0--listen\0" + listen.encode() + b"\0",
                    "unexpected daemon command line")
            signal.pidfd_send_signal(fd, signal.SIGKILL)
        finally:
            os.close(fd)
        require(select.select([process.stderr], [], [], 5)[0], "daemon did not stop")
        while process.stderr.readline() != b"stopped\n":
            require(select.select([process.stderr], [], [], 5)[0] and process.poll() is None,
                    "daemon wrapper failed")

    if mode == "invalid":
        # Without /proc/self/exe the launcher cannot select any worker program.
        index = host.sandbox.index("--proc")
        del host.sandbox[index:index + 2]
    if mode == "uncertain":
        # The launcher has reserved the nonce before spawn discovers this missing sibling.
        index = host.sandbox.index("/bin/shh-term-worker")
        del host.sandbox[index - 2:index + 1]
    if mode == "socket":
        daemon = host.start("-c", 'while :; do shhd --listen "$1"; echo stopped >&2; read line || break; done',
                            "fixture", listen, program="/bin/sh", stdin=sp.PIPE, stdout=sp.DEVNULL,
                            stderr=sp.PIPE, bufsize=0)
        stack.callback(stop, daemon)
        daemon, ready, _ = started(daemon)
    else:
        daemon, ready, _ = start()
    require(ready, "host unavailable")
    invitation = host.run("invite", "--allow", "terminal,attach.read,attach.write,exec").stdout
    client.run("pair", "mybox", data=invitation)
    device, = re.findall(rb"\b[0-9a-f]{64}\b", host.run("devices").stdout)
    client.run("pair", "other", data=host.run("invite", "--allow", "exec").stdout)
    root = host.home / ".shhd"
    if mode in ("invalid", "uncertain"):
        refused_terminal(client, "mybox")
        attempts = list((root / "terminal-ids").iterdir())
        require(len(attempts) == 1, "did not reach worker launcher")
        session = attempts[0].name
        registration = root / "sessions" / session
        launch = root / ("t-" + session + ".launch")
        kept = mode == "uncertain"
        require(registration.exists() == kept and launch.exists() == kept, "wrong startup cleanup")
        host.run("remove", device.decode(), expected=255 if kept else 0)
        require(registration.exists() == kept, "removal erased an unproved registration")
        require(client.run("other", "printf ok").stdout == b"ok", "second device blocked")
        print(f"{mode} launch: registration retained={kept}, unrelated login passed", flush=True)
        return
    live = client.start("other", "printf ready; read line; printf 'answer:%s' \"$line\"",
                        stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, live)
    require(select.select([live.stdout], [], [], 6)[0] and live.stdout.read(5) == b"ready",
            "device B unavailable")
    master, proc, session = console(client, stack)
    lease = host.home / "lease"
    eventually(lambda: lease_held(lease))
    children = processes("shh-term-worker")
    require(len(children) == 1, "expected one terminal worker")
    registration = root / "sessions" / session.decode()
    worker = root / ("t-" + session.decode())
    proof = worker.with_suffix(".stopped")
    require(registration.exists(), "missing durable session")

    def quarantined():
        devices = host.run("devices").stdout
        require(device + b" cleanup pending" in devices and session in devices, "pending worker hidden")
        if mode == "socket":
            print("shhd devices:", devices.decode().strip(), sep="\n", flush=True)
        client.run("mybox", "echo bad > forbidden", expected=255)
        client.run("status", "mybox", "0" * 32, expected=255)
        client.run("list", "mybox", expected=255)
        refused_terminal(client, "attach", "mybox", session.decode())
        require(not (host.home / "forbidden").exists(), "revoked command ran")
        require(client.run("other", "printf ok").stdout == b"ok", "second device blocked")
        print("Removed device refused; second device answered a fresh command", flush=True)

    if mode == "socket":
        hidden = root / "hidden"
        worker.rename(hidden)
        interrupt(daemon)
        host.run("remove", device.decode(), expected=255)
        for attempt in range(2):
            daemon.stdin.write(b"restart\n")
            daemon.stdin.flush()
            daemon, ready, _ = started(daemon, session)
            require(ready and lease_held(lease) and registration.exists(), "absent socket treated as proof")
            quarantined()
            if not attempt:
                interrupt(daemon)
        hidden.rename(worker)
        print("Terminal socket reachable again; waiting for a confirmed stop", flush=True)
        eventually(lambda: device + b" removed " in host.run("devices").stdout)
    else:
        os.write(master, f"exit {status}\n".encode())
    if mode not in ("race", "socket"):
        require(proc.wait(timeout=6) == status and not lease_held(lease), "wrong exit or lock held")
        eventually(proof.exists)
        eventually(lambda: not (children & processes("shh-term-worker")), timeout=5)
        if mode == "corrupt":
            stop(daemon)
            saved = registration.read_bytes()
            registration.write_bytes(b"invalid")
            refused, ready, _ = start()
            require(not ready and refused.wait(timeout=5) == 255, "corrupt registry accepted")
            registration.write_bytes(saved)
        if mode in ("pending", "launch"):
            stop(daemon)
            hidden = root / "hidden"
            proof.rename(hidden)
            if mode == "pending":
                host.run("remove", device.decode(), expected=255)
            else:
                concurrent = host.start("remove", device.decode(), stdout=sp.PIPE, stderr=sp.PIPE)
                stack.callback(stop, concurrent)
                daemon, ready, _ = start()
                if not ready:
                    require(b"listening" in daemon.stderr.readline(), "concurrent startup failed")
                require(concurrent.wait(timeout=8) == 255, "concurrent removal wrongly completed")
                stop(daemon)
            for attempt in range(2):
                daemon, ready, _ = start(session)
                require(ready and registration.exists(), "pending cleanup blocked restart")
                quarantined()
                if not attempt:
                    stop(daemon)
            client.run("pair", "replacement", data=host.run("invite", "--allow",
                       "attach.read,attach.write").stdout)
            require(session not in client.run("list", "replacement").stdout,
                    "unrelated pairing gained old worker")
            refused_terminal(client, "attach", "replacement", session.decode())
            hidden.rename(proof)
            eventually(lambda: device + b" removed " in host.run("devices").stdout)
        elif mode in ("restart", "corrupt"):
            stop(daemon)
            daemon, ready, _ = start()
            require(ready, "restart before removal failed")
        if mode not in ("pending", "launch"):
            listed = client.run("list", "mybox").stdout
            require(session + b"  exited" in listed and b"unknown" not in listed, "wrong final state")
            require(not registration.exists(), "listed worker not retired")
    removal = host.start("remove", device.decode(), stdout=sp.PIPE, stderr=sp.PIPE)
    stack.callback(stop, removal)
    removal.communicate(timeout=10)
    devices = host.run("devices").stdout
    if mode in ("normal", "race"):
        eventually(lambda: not (children & processes("shh-term-worker")), timeout=5)
        answer, _ = live.communicate(b"later\n", timeout=5)
        require(live.returncode == 0 and answer == b"answer:later", "unrelated stream ended")
    stop(daemon)
    daemon, ready, first = start()
    label = "live worker" if mode == "socket" else f"{mode} exit {status}"
    print(f"{label}: remove={removal.returncode}, pending={b'cleanup pending' in devices}, "
          f"restart={ready}, registered={registration.exists()}", flush=True)
    if not ready:
        raise RuntimeError(f"unconfirmed restart ({startup_failure(daemon, first)})")
    require(removal.returncode == 0 and device + b" removed " in devices, "unconfirmed removal")
    require(not registration.exists() and not lease_held(lease), "registration or worker survived")
    require(client.run("other", "printf ok").stdout == b"ok", "second device failed after restart")
    client.run("list", "mybox", expected=255)


def main():
    require(os.getuid() != 0, "ordinary user required")
    if "SHH_TEST_PARENT_NET" not in os.environ:
        os.environ["SHH_TEST_PARENT_NET"] = os.readlink("/proc/self/ns/net")
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid",
                              "--mount-proc", "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    require(os.readlink("/proc/self/ns/net") != os.environ.pop("SHH_TEST_PARENT_NET"),
            "network namespace did not change")
    os.umask(0o077)
    errors = []
    with cable() as peer:
        for mode in sys.argv[1:] or ("normal", "restart", "race", "pending", "socket", "corrupt",
                                    "launch", "invalid", "uncertain"):
            for status in (0, 17) if mode in ("normal", "restart", "race") else (17,):
                with tempfile.TemporaryDirectory() as base, contextlib.ExitStack() as stack:
                    host = Endpoint(Path(base), peer, "shhd")
                    client = Endpoint(Path(base), 1, "shh")
                    try:
                        case(host, client, stack, status, mode)
                    except RuntimeError as err:
                        errors.append(f"{mode} {status}: {err}")
    if errors:
        sys.exit("\n".join(errors))


if __name__ == "__main__":
    main()
