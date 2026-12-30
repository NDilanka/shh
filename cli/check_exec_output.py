"""Exercise command output backpressure with paired programs on a private cable."""
import argparse
import array
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import signal
import socket
import subprocess as sp
import sys
import tempfile
import termios
import time
from types import SimpleNamespace

import end_to_end as e


def daemon(host, stack):
    with e.network(host.pid), socket.socket(type=socket.SOCK_DGRAM) as probe:
        probe.bind((e.HOST, 0))
        address = f"{e.HOST}:{probe.getsockname()[1]}"
    process = host.start("--listen", address, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(e.stop, process)
    e.require(select.select([process.stderr], [], [], 6)[0], "daemon startup timed out")
    e.require(process.stderr.readline().strip() == f"shhd: listening on {address}".encode(), "daemon failed to start")


def queued(fd):
    n = array.array("i", [0])
    fcntl.ioctl(fd, termios.FIONREAD, n, True)
    return n[0]


def full(read, write):
    poll = select.poll()
    poll.register(write, select.POLLOUT)
    return queued(read) == fcntl.fcntl(write, fcntl.F_GETPIPE_SZ) and not poll.poll(0)


def drain_until_exit(process, read, slow=False):
    deadline = time.monotonic() + 10
    data = bytearray()
    while process.poll() is None or queued(read):
        timeout = deadline - time.monotonic()
        e.require(timeout > 0, "client did not complete as the reader drained")
        if select.select([read], [], [], min(timeout, 0.1))[0]:
            data.extend(os.read(read, 257 if slow else 65536))
            if slow:
                time.sleep(0.001)
    return bytes(data)


def output_pipe(host, launch, expect_block, direction, slow=False, foreign=False, compare=False, packet=False):
    marker = host.home / ("eof-" + direction + ("-contended" if foreign else "") + ("-packet" if packet else ""))
    text = "payload arrived"
    payload = b"0" * 8191 + b"1"
    script = f"printf '%08192d' 1; IFS= read -r data; if ! IFS= read -r extra; then printf '%s' \"$data\" > {marker.name}; fi"
    if direction == "stderr":
        script = script.replace("1;", "1 >&2;", 1)
    if direction == "merged":
        script += "; printf 'stderr done' >&2"
        payload += b"stderr done"
    read, write = os.pipe2(os.O_DIRECT if packet else 0)
    process = other = None
    try:
        fcntl.fcntl(write, fcntl.F_SETPIPE_SZ, 4096)
        original = fcntl.fcntl(write, fcntl.F_GETFL)
        if packet:
            e.require(original & os.O_DIRECT != 0, "test requires a packet-mode pipe")
        settings = {"stdout": write, "stderr": sp.PIPE}
        if direction == "stderr":
            settings = {"stdout": sp.PIPE, "stderr": write}
        if direction == "merged":
            settings = {"stdout": write, "stderr": sp.STDOUT}
        process = launch(script, stdin=sp.PIPE, **settings)
        e.eventually(lambda: full(read, write), timeout=5)
        process.stdin.write(text.encode() + b"\n")
        process.stdin.close()
        process.stdin = None
        if expect_block:
            time.sleep(0.6)
            e.require(not marker.exists() and full(read, write), "did not reproduce the full pipe preventing stdin EOF")
        else:
            e.eventually(marker.exists, timeout=4)
            e.require(full(read, write), "stdin EOF only arrived after output was drained")
        flags = fcntl.fcntl(write, fcntl.F_GETFL)
        if not compare:
            e.require(flags == original, "caller output flags changed")
        if foreign:
            other = sp.Popen([sys.executable, "-c", "import os; os.write(1, b'x' * 1024)"], stdout=write)
        observed = drain_until_exit(process, read, slow=slow)
        if other is not None:
            e.require(other.wait(timeout=4) == 0, "competing writer failed")
            while queued(read):
                observed += os.read(read, 65536)
            e.require(observed.count(b"x") == 1024, "missing bytes from the competing writer")
            observed = observed.replace(b"x", b"")
        e.require(process.wait(timeout=4) == 0 and observed == payload, "wrong exit or forwarded output")
        e.require(marker.read_text() == text, "wrong input or EOF did not arrive")
        if not compare:
            e.require(fcntl.fcntl(write, fcntl.F_GETFL) == original, "caller output flags changed after exit")
        suffix = "; comparator changed output flags while running" if compare and flags != original else ""
        return "blocked until drain" if expect_block else "stdin and EOF arrived while full" + suffix
    finally:
        if process is not None:
            e.stop(process)
        if other is not None:
            e.stop(other)
        os.close(read)
        os.close(write)


@contextmanager
def held_output(host, launch, case, packet=False):
    marker = host.home / (case + ".lease")
    command = f"exec 9>{marker.name}; flock -n 9 || exit 91; printf '%08192d' 1; sleep 60"
    read, write = os.pipe2(os.O_DIRECT if packet else 0)
    reader = os.fdopen(read, "rb", buffering=0)
    try:
        fcntl.fcntl(write, fcntl.F_SETPIPE_SZ, 4096)
        original = fcntl.fcntl(write, fcntl.F_GETFL)
        process = launch(command, stdin=sp.DEVNULL, stdout=write, stderr=sp.PIPE)
        try:
            e.eventually(lambda: full(read, write) and marker.exists() and e.lease_held(marker), timeout=5)
            yield process, reader, write, original, marker
        finally:
            e.stop(process)
    finally:
        reader.close()
        os.close(write)


def stopped_output(host, client, launch):
    with held_output(host, launch, "closed-reader", packet=True) as (process, reader, write, original, lease):
        reader.close()
        e.require(process.wait(timeout=5) == 255, "broken pipe did not stop the client")
        e.eventually(lambda: not e.lease_held(lease), timeout=5)
        e.require(fcntl.fcntl(write, fcntl.F_GETFL) == original, "broken pipe changed the writer flags")

    for number in (signal.SIGINT, signal.SIGKILL):
        token = f"signal-{number.value}"
        with held_output(host, launch, token) as (process, _, write, original, _):
            candidates = []
            for entry in Path("/proc").iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    if (entry / "comm").read_text().strip() == "shh" and token.encode() in (entry / "cmdline").read_bytes():
                        candidates.append(int(entry.name))
                except FileNotFoundError:
                    continue
            child, = candidates
            fd = os.pidfd_open(child)
            try:
                signal.pidfd_send_signal(fd, number)
            finally:
                os.close(fd)
            e.require(process.wait(timeout=5) in (-number.value, 128 + number.value),
                      "signal did not interrupt the blocked client")
            e.require(fcntl.fcntl(write, fcntl.F_GETFL) == original, "interrupted client changed the caller flags")

    with held_output(host, launch, "revoked", packet=True) as (process, reader, write, original, lease):
        device = host.run("devices").stdout.split()[0].decode()
        host.run("remove", device)
        e.require(process.wait(timeout=6) == 255 and full(reader.fileno(), write), "transport closure waited for blocked output")
        e.require(not e.lease_held(lease), "transport closure left the remote command running")
        e.require(fcntl.fcntl(write, fcntl.F_GETFL) == original, "transport closure changed the caller flags")
        client.run("lab", "exit 0", expected=255)
    print("Early reader close, Ctrl-C, SIGKILL and transport cancellation with a full pipe passed", flush=True)


def terminal_and_file(launch, base):
    master, slave = pty.openpty()
    try:
        original = fcntl.fcntl(slave, fcntl.F_GETFL)
        original_term = termios.tcgetattr(slave)
        process = launch("printf 'tty\\n'", stdin=sp.DEVNULL, stdout=slave, stderr=sp.PIPE)
        try:
            e.require(process.wait(timeout=5) == 0 and os.read(master, 5) == b"tty\r\n", "TTY bytes changed")
            e.require(fcntl.fcntl(slave, fcntl.F_GETFL) == original and termios.tcgetattr(slave) == original_term,
                      "caller terminal settings changed")
        finally:
            e.stop(process)
    finally:
        os.close(master)
        os.close(slave)
    with (base / "redirected").open("w+b", buffering=0) as out:
        original = fcntl.fcntl(out, fcntl.F_GETFL)
        out.write(b"unchanged prefix:")
        process = launch("printf file; printf ' plus stderr' >&2", stdin=sp.DEVNULL, stdout=out, stderr=sp.STDOUT)
        try:
            e.require(process.wait(timeout=5) == 0, "file output did not complete")
            e.require(out.read() == b"" and fcntl.fcntl(out, fcntl.F_GETFL) == original,
                      "regular file offset or flags changed")
            out.seek(0)
            e.require(out.read() in (b"unchanged prefix:file plus stderr", b"unchanged prefix: plus stderrfile"),
                      "wrong file bytes")
        finally:
            e.stop(process)
    print("Terminal settings, combined file output and inherited file offset preserved", flush=True)


def completed_with_full_output(host, client, tool):
    job = "e" * 32
    script = "printf '%08192d' 1; printf completed > completed; exit 17"
    args = ("--tool", "lab", script) if tool else ("--request", job, "lab", script)
    read, write = os.pipe()
    fcntl.fcntl(write, fcntl.F_SETPIPE_SZ, 4096)
    proc = client.start(*args, stdin=sp.DEVNULL, stdout=write, stderr=sp.PIPE)
    try:
        e.eventually(lambda: full(read, write) and (host.home / "completed").exists(), timeout=6)
        if not tool:
            expected = {"id": job, "state": "exit", "code": 17}
            e.eventually(lambda: json.loads(client.run("status", "lab", job).stdout) == expected, timeout=6)
        # Leave the reader blocked while the peer finishes the reply.
        time.sleep(0.3)
        e.require(proc.poll() is None, f"client exited before the caller drained output: {proc.returncode}")
        observed = drain_until_exit(proc, read)
        e.require(proc.wait(timeout=4) == 17 and observed == b"0" * 8191 + b"1",
                  f"normal peer FIN lost output or the exit status: {len(observed)} bytes, exit {proc.returncode}")
    finally:
        e.stop(proc)
        os.close(read)
        os.close(write)
    print("A completed command retained all 8192 bytes and exit 17 until the caller drained.", flush=True)


def compare_openssh(root, peer, stack, nss):
    env = {"HOME": str(root), "PATH": "/usr/bin:/bin", "LANG": "C"}
    for label in ("host", "user"):
        sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "fixture", "-f", root / label],
               env=env, check=True, timeout=5)
    passwd = root / "passwd"
    group = root / "group"
    passwd.write_text(f"fixture:x:{os.getuid()}:{os.getgid()}:fixture:{root}:/bin/sh\n")
    group.write_text(f"fixture:x:{os.getgid()}:\n")
    with e.network(peer), socket.socket() as test:
        test.bind((e.HOST, 0))
        port = test.getsockname()[1]
    pin = root / "known_hosts"
    pin.write_text(f"[{e.HOST}]:{port} " + (root / "host.pub").read_text())
    settings = root / "sshd_config"
    settings.write_text(f"""ListenAddress {e.HOST}
Port {port}
HostKey {root / 'host'}
PidFile {root / 'pid'}
AuthorizedKeysFile {root / 'user.pub'}
AllowUsers fixture
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitUserRC no
DisableForwarding yes
UseDNS no
""")
    server_env = dict(env, LD_PRELOAD=str(nss), NSS_WRAPPER_PASSWD=str(passwd), NSS_WRAPPER_GROUP=str(group))
    with e.network(peer):
        process = sp.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", settings], env=server_env,
                           stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE)
    stack.callback(e.stop, process)
    e.require(select.select([process.stderr], [], [], 5)[0], "OpenSSH daemon startup timed out")
    line = process.stderr.readline()
    e.require(b"Server listening on " in line, line.decode(errors="replace").strip())
    ssh = ["ssh", "-F", "/dev/null", "-T", "-p", str(port), "-i", str(root / "user"),
           "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
           "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={pin}",
           "-o", "StrictHostKeyChecking=yes", f"fixture@{e.HOST}"]

    def launch(script, **kwargs):
        return sp.Popen([*ssh, script], env=env, **kwargs)

    host = SimpleNamespace(home=root)
    for case in ("stdout", "stderr", "merged"):
        print(f"OpenSSH {case}: {output_pipe(host, launch, False, case, slow=True, compare=True)}", flush=True)
    terminal_and_file(launch, root)
    with held_output(host, launch, "closed-reader") as (child, reader, _, _, lease):
        reader.close()
        try:
            status = child.wait(timeout=3)
            print(f"OpenSSH early reader close: exit {status}, remote running={e.lease_held(lease)}", flush=True)
        except sp.TimeoutExpired:
            print(f"OpenSSH early reader close: no exit after 3s, remote running={e.lease_held(lease)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=e.BIN)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--tool", action="store_true")
    parser.add_argument("--openssh-nss", type=Path)
    args = parser.parse_args()
    e.BIN = args.bin.resolve(strict=True)
    variable = "SHH_OUTPUT_PARENT_NET"
    ns = os.readlink("/proc/self/ns/net")
    if variable not in os.environ:
        os.environ[variable] = ns
        os.execvp("unshare", ["unshare", "--map-current-user", "--net", "--pid", "--mount-proc",
                              "--fork", "--keep-caps", sys.executable, "-B", *sys.argv])
    e.require(ns != os.environ.pop(variable), "expected an isolated network")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as path, e.cable() as peer, ExitStack() as stack:
        base = Path(path)
        if args.openssh_nss:
            compare_openssh(base, peer, stack, args.openssh_nss.resolve(strict=True))
            return
        host, client = e.Endpoint(base, peer, "shhd"), e.Endpoint(base, 1, "shh")
        daemon(host, stack)
        client.run("pair", "lab", data=host.run("invite", "--allow", "exec").stdout)

        def launch(script, **kwargs):
            if args.tool:
                return client.start("--tool", "lab", script, **kwargs)
            return client.start("lab", script, **kwargs)

        cases = ["stdout"] if args.baseline else ["stdout", "stderr", "merged"]
        for case in cases:
            print(f"{case}: {output_pipe(host, launch, args.baseline, case, slow=True)}", flush=True)
        if not args.baseline:
            print(f"competing writer: {output_pipe(host, launch, False, 'stdout', slow=True, foreign=True)}", flush=True)
            print(f"asynchronous packet writer: {output_pipe(host, launch, False, 'stdout', packet=True)}", flush=True)
            terminal_and_file(launch, base)
            completed_with_full_output(host, client, args.tool)
            stopped_output(host, client, launch)


if __name__ == "__main__":
    main()
