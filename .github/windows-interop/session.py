"""Verify the unmodified Windows client against a disposable Linux shhd."""

import ctypes
import importlib.util
import io
import ipaddress
import json
import msvcrt
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess as sp
import sys
from threading import Thread
import time
import uuid


HERE = Path(__file__).resolve()
ALIAS = "interop"
HOST = "/opt/shh/shhd"
RIGHTS = "exec,terminal,attach.read,attach.write,file.read,file.write"
OUTAGE_ALIAS = "outage"
DEVICE = re.compile(rb"\b[0-9a-f]{64}\b")
SESSION = re.compile(rb"^([0-9a-f]{32})  (attached|detached)(?:  |$)", re.M)
OUT = b"paired stdout\x00\xff"
ERR = b"paired stderr\x00\xfe"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def checked(args, label, *, code=0, data=None, timeout=16):
    p = sp.run(args, input=data, stdin=sp.DEVNULL if data is None else None, capture_output=True, timeout=timeout)
    require(p.returncode == code, f"{label}: expected exit {code}, got {p.returncode}")
    return p


def line(proc, label, timeout=12):
    queue = Queue(1)
    Thread(target=lambda: queue.put(proc.stderr.readline(512)), daemon=True).start()
    try:
        return queue.get(timeout=timeout).strip()
    except Empty as err:
        raise RuntimeError(f"{label} timed out") from err


def eventually(probe, reason, seconds=12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = probe()
        if result is not None and result is not False:
            return result
        time.sleep(0.05)
    raise RuntimeError(reason)


def replace_file(path, data):
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    draft.replace(path)


def receipt_worker(client, directory, request):
    with open(os.devnull, "rb") as source, (directory / "cmd.out").open("wb") as target, \
            (directory / "cmd.err").open("wb") as err, (directory / "receipt").open("wb") as result:
        for fd, f in enumerate((source, target, err)):
            os.dup2(f.fileno(), fd, inheritable=True)
        fd = os.dup(result.fileno())
        os.set_inheritable(fd, True)
        try:
            program = r"printf 'paired stdout\000\377'; printf 'paired stderr\000\376' >&2; exit 37"
            args = ["shh", "--request", request, "--result-fd", str(fd), ALIAS, "--", "/bin/sh", "-c", program]
            return os.spawnv(os.P_WAIT, str(client), [sp.list2cmdline([arg]) for arg in args])
        finally:
            os.close(fd)


def screen(native, output):
    from ctypes import wintypes as w

    h = native.handle(output)
    info = native.Screen()
    require(native.kernel.GetConsoleScreenBufferInfo(h, ctypes.byref(info)), "could not read console viewport")
    view = info.viewport
    cols, rows = view.right - view.left + 1, view.bottom - view.top + 1
    require(1 <= cols <= 250 and 1 <= rows <= 120, "unexpected console viewport bounds")
    pixels = []
    for y in range(view.top, view.bottom + 1):
        chars = ctypes.create_unicode_buffer(cols)
        attrs = (w.WORD * cols)()
        got = w.DWORD()
        at = native.Point(view.left, y)
        require(native.kernel.ReadConsoleOutputCharacterW(h, chars, cols, at, ctypes.byref(got))
                and got.value == cols, "could not read console text cells")
        require(native.kernel.ReadConsoleOutputAttribute(h, attrs, cols, at, ctypes.byref(got))
                and got.value == cols, "could not read console color cells")
        pixels.append({"text": chars[:].replace("\0", " "), "attributes": list(attrs)})
    return rows, cols, pixels


def type_keys(native, source, value):
    from ctypes import wintypes as w

    keys = (native.Key * len(value))(*(native.Key(1, True, 1, 0xE7, 0, c, 0) for c in value))
    count = w.DWORD()
    require(native.kernel.WriteConsoleInputW(native.handle(source), keys, len(keys), ctypes.byref(count))
            and count.value == len(keys), "could not inject console input")


def await_text(native, output, pattern, process):
    def find():
        require(process.poll() is None, f"terminal exited before {pattern}")
        return re.search(pattern, "\n".join(row["text"].rstrip() for row in screen(native, output)[2]), re.M)
    return eventually(find, f"terminal output did not reach {pattern}")


def terminal_child(client, native_dir, directory, mode, session, expected_pid, version):
    from ctypes import wintypes as w

    native = load("paired_terminal", native_dir / "paired_terminal.py")
    raw = native.kernel.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
    require(raw != w.HANDLE(-1).value, "could not open private console output")
    args = [ALIAS] if mode == "create" else ["attach", ALIAS, session]
    with open("CONIN$", "r+b", buffering=0) as source, \
            io.FileIO(msvcrt.open_osfhandle(raw, os.O_RDWR | os.O_BINARY), "r+") as output:
        original = native.state(source, output)
        require(native.kernel.FlushConsoleInputBuffer(native.handle(source)), "could not clear private test input")
        with sp.Popen([client, *args], stdin=source, stdout=output, stderr=sp.PIPE) as child:
            def expect(pattern):
                return await_text(native, output, pattern, child)

            def command(value):
                type_keys(native, source, value + "\r")

            try:
                def raw_console():
                    state = native.state(source, output)
                    return child.poll() is None and not state[0] & 7 and state[2:] == (65001, 65001)

                eventually(raw_console,
                           "client did not enter its console mode")
                if mode == "create":
                    command(r"""SHH_MARK=kept; printf 'ATTACHED_PID=%s MARK=%s\n' "$$" "$SHH_MARK" """.strip())
                    pid = int(expect(r"^ATTACHED_PID=(\d+) MARK=kept$")[1])
                    listed = checked([client, "list", ALIAS], "list attached terminal").stdout
                    found = SESSION.findall(listed)
                    require(len(found) == 1 and found[0][1] == b"attached", "expected one attached Linux terminal")
                    rows, cols, _ = screen(native, output)
                    require(rows > 4, "console viewport too small")
                    resize = f"\x1b[8;{rows - 2};{cols}t"
                    written = w.DWORD()
                    require(native.kernel.WriteConsoleW(native.handle(output), resize, len(resize), ctypes.byref(written), None)
                            and written.value == len(resize), "could not resize private Windows viewport")
                    eventually(lambda: screen(native, output)[:2] == (rows - 2, cols), "Windows viewport did not resize")
                    command(r"""printf 'PTY_SIZE=%s\n' "$(stty size)" """.strip())
                    expect(rf"^PTY_SIZE={rows - 2} {cols}$")
                    command(r"printf '%s%s\n' 'CTRL_' 'READY'; sleep 45")
                    expect(r"^CTRL_READY$")
                    time.sleep(0.15)
                    type_keys(native, source, "\x03")
                    def shell_back():
                        lines = [row["text"].rstrip() for row in screen(native, output)[2] if row["text"].strip()]
                        return bool(lines) and lines[-1] == "shh-linux$"

                    eventually(shell_back, "Ctrl-C did not return to the Linux prompt")
                    command(r"""printf 'CTRL_EXIT=%s\n' "$?" """.strip())
                    expect(r"^CTRL_EXIT=130$")
                    replace_file(directory / "first-terminal.json",
                                 {"session": found[0][0].decode("ascii"), "pid": pid, "rows": rows - 2, "cols": cols})
                    child.kill()
                    child.wait(timeout=6)
                else:
                    command(r"""printf 'SAME_SHELL=%s MARK=%s OS=%s\n' "$$" "$SHH_MARK" "$(uname -s)" """.strip())
                    expect(rf"^SAME_SHELL={expected_pid} MARK=kept OS=Linux$")
                    rows, cols, pixels = screen(native, output)
                    replace_file(directory / "paired-screen.json", {"rows": rows, "cols": cols, "cells": pixels,
                                                                    "wsl": version})
                    replace_file(directory / "reattached.json", {"pid": expected_pid})
                    child.wait(timeout=24)
                    require(native.state(source, output) == original, "console modes were not restored after removal")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)


def start_terminal(client, native_dir, directory, stage, session, pid, version):
    return sp.Popen([sys.executable, HERE, "--console", client, native_dir, directory,
                     stage, session, str(pid), str(version)], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE,
                    creationflags=sp.CREATE_NEW_CONSOLE)


def linux_products(wsl, distro, artifact, revision):
    require((artifact / "PRODUCT-REVISION").read_text(encoding="ascii").strip() == revision,
            "guest build is not from the pinned client revision")
    expected = (artifact / "PRODUCT-SHA256SUMS").read_text(encoding="ascii").split()
    require(len(expected) == 4 and expected[1::2] == ["shhd", "shh-term-worker"]
            and all(re.fullmatch(r"[a-f0-9]{64}", s) for s in expected[::2]), "invalid host SHA-256 manifest")
    actual = checked(wsl.guest_cmd(distro, "sha256sum", HOST, "/opt/shh/shh-term-worker"),
                     "hash guest executables").stdout.decode("ascii").split()
    require(actual[::2] == expected[::2] and len(actual) == 4, "guest binary SHA-256 differs")


def private_outage(distro, guest, local, port, host, client):
    a, b = ipaddress.IPv4Address(guest), ipaddress.IPv4Address(local)
    require(not a.is_loopback and not b.is_loopback and 1 <= port <= 65535, "outage needs a WSL 2 private link")
    nft = ["wsl.exe", "--distribution", distro, "--user", "root", "--exec", "/usr/sbin/nft"]
    table = "shh_ci_outage"
    rules = f"""
table inet {table} {{
    chain inbound {{
        type filter hook input priority 0; policy accept;
        ip saddr {b} ip daddr {a} udp dport {port} counter drop
    }}
    chain outbound {{
        type filter hook output priority 0; policy accept;
        ip saddr {a} ip daddr {b} udp sport {port} counter drop
    }}
}}
""".encode("ascii")
    if sp.run([*nft, "--check", "-f", "-"], input=rules, timeout=10, capture_output=True).returncode:
        print("60-second cut skipped: the WSL 2 guest did not permit a private nftables filter", flush=True)
        return
    invite = checked(host("invite", "--allow", "exec"), "issue separate outage invitation").stdout
    checked([client, "pair", OUTAGE_ALIAS], "pair the separate outage device", data=invite)
    del invite
    devices = checked(host("devices"), "list outage device").stdout
    active = [line for line in devices.splitlines() if DEVICE.match(line) and b" active " in line]
    require(len(active) == 1, "expected exactly one active outage device")
    identity = DEVICE.match(active[0])[0].decode("ascii")
    request = uuid.uuid4().hex
    verify = [client, "--request", request, OUTAGE_ALIAS, "--", "/bin/sh", "-c", "printf 'private path ready'"]
    status_query = [client, "status", OUTAGE_ALIAS, request]
    try:
        require(checked(verify, "confirm path before cut").stdout == b"private path ready", "pre-cut reply differed")
        proof = {"id": request, "state": "exit", "code": 0}
        require(json.loads(checked(status_query, "verify receipt before cut").stdout) == proof,
                "pre-cut receipt differed")
        installed = False
        try:
            checked([*nft, "-f", "-"], "install private guest packet filter", data=rules, timeout=10)
            installed = True
            start = time.monotonic()
            try:
                status = sp.run(status_query, stdin=sp.DEVNULL, capture_output=True, timeout=14)
                require(status.returncode != 0, "client still reached the host during the cut")
            except sp.TimeoutExpired:
                pass
            time.sleep(max(0, 60 - (time.monotonic() - start)))
            state = json.loads(checked([*nft, "-j", "list", "table", "inet", table],
                                      "read private guest drop counters", timeout=10).stdout)
            dropped = sum(e["counter"]["packets"] for item in state["nftables"] for e in item.get("rule", {}).get("expr", [])
                          if "counter" in e)
            require(dropped > 0 and time.monotonic() - start >= 60, "the private 60-second cut was not verified")
        finally:
            if installed:
                checked([*nft, "delete", "table", "inet", table], "remove the private guest packet filter", timeout=10)
        require(checked([client, OUTAGE_ALIAS, "--", "/bin/sh", "-c", "printf 'new request restored'"],
                        "fresh request after cut").stdout == b"new request restored", "post-cut reply differed")
        require(json.loads(checked(status_query, "verify receipt after restoration").stdout) == proof,
                "post-cut receipt differed")
        print("Guest-only UDP filter cut the private link for 60 seconds; a fresh request worked after restoration", flush=True)
    finally:
        checked(host("remove", identity), "remove the separate outage device")


def paired(wsl, distro, address, local, version, artifact, directory, client, native_dir, revision):
    linux_products(wsl, distro, artifact, revision)
    require(version == 2, "paired copy must run against a real WSL 2 Linux kernel")
    copies = load("paired_copy", HERE.with_name("copy-checks.py"))

    def guest(*args):
        return wsl.guest_cmd(distro, *args)

    checked(guest("mkdir", "-m", "700", copies.ROOT), "create private copy root")
    home = ctypes.create_unicode_buffer(260)
    require(ctypes.windll.shell32.SHGetFolderPathW(None, 28, None, 0, home) == 0, "could not find Local AppData")
    store = Path(home.value) / "SHH"
    require(not os.path.lexists(store), "refusing to use existing Windows SHH state")
    os.environ["SHH_BIND"] = local
    os.environ.pop("HOME", None)
    shell_env = ["env", "-i", "HOME=/home/shhci", "USER=shhci", "LOGNAME=shhci", "SHELL=/bin/bash",
                 "LANG=C.UTF-8", "PATH=/opt/shh:/usr/local/bin:/usr/bin:/bin"]

    def host(*args):
        return wsl.guest_cmd(distro, *shell_env, HOST, *args)

    with sp.Popen(host("--listen", f"{address}:0"), stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE) as daemon:
        try:
            ready = line(daemon, "shhd readiness")
            listener = re.fullmatch(rb"shhd: listening on ([0-9.]+):([0-9]+)", ready)
            require(listener and listener[1].decode("ascii") == address and 1 <= int(listener[2]) <= 65535,
                    "shhd did not bind the exact private endpoint")
            invitation = checked(host("invite", "--allow", RIGHTS, "--root", copies.ROOT), "issue private invitation").stdout
            require(invitation.startswith(b"shh1:") and invitation.endswith(b"\n") and len(invitation) <= 10929,
                    "invalid private invitation")
            p = checked([client, "pair", ALIAS], "pair", data=invitation)
            require(not p.stdout and invitation.strip() not in p.stderr and b"paired interop" in p.stderr,
                    "pairing did not finish privately")
            del invitation
            ids = DEVICE.findall(checked(host("devices"), "list host devices").stdout)
            require(len(ids) == 1, "expected exactly one enrolled device")
            print("Paired once and confirmed a real host device", flush=True)

            request = uuid.uuid4().hex
            checked([sys.executable, HERE, "--receipt", client, directory, request], "exact Linux command", code=37)
            expected = {"id": request, "state": "exit", "code": 37}
            require((directory / "cmd.out").read_bytes() == OUT and (directory / "cmd.err").read_bytes() == ERR
                    and json.loads((directory / "receipt").read_bytes()) == expected, "remote command output or receipt differed")
            status = checked([client, "status", ALIAS, request], "authenticated status").stdout
            require(json.loads(status) == expected, "authenticated status differed from the receipt")
            print("Exact binary stdout, binary stderr, exit 37, separate receipt and status verified", flush=True)

            copies.run(guest, client, ALIAS, directory, checked, require, line)

            checked([sys.executable, HERE, "--launch-create", client, native_dir, directory, str(version)],
                    "terminal input, resize, Ctrl-C and disconnect", timeout=48)
            first = json.loads((directory / "first-terminal.json").read_text(encoding="utf-8"))
            session = first["session"]
            pid = first["pid"]
            require(re.fullmatch(r"[a-f0-9]{32}", session) and isinstance(pid, int) and pid > 1, "invalid terminal proof")
            # A killed UDP client cannot report a graceful close. An explicit
            # attach supersedes its old writer without waiting for QUIC idle expiry.
            listed = SESSION.findall(checked([client, "list", ALIAS], "list the original terminal").stdout)
            require(any(identity == session.encode() for identity, _ in listed), "original Linux terminal disappeared")
            print(f"Typed into a Linux shell, verified remote resize to {first['rows']}x{first['cols']}, Ctrl-C exit 130 and client exit", flush=True)

            attached = start_terminal(client, native_dir, directory, "attach", session, pid, version)
            with attached:
                try:
                    marker = directory / "reattached.json"
                    eventually(lambda: marker.is_file() and attached.poll() is None,
                               "original terminal and screen were not recovered")
                    require(json.loads(marker.read_text(encoding="utf-8"))["pid"] == pid, "reattach changed shell PID")
                    print("Reattached to the same shell PID and preserved shell variable", flush=True)
                    checked(host("remove", ids[0].decode("ascii")), "remove the paired device")
                    require(attached.wait(timeout=20) == 0, "terminal did not close and restore after revocation")
                finally:
                    if attached.poll() is None:
                        attached.kill()
                        attached.wait(timeout=5)
            devices = checked(host("devices"), "confirm removal").stdout
            require(ids[0] + b" removed " in devices, "host has not confirmed device removal")
            off = checked([client, ALIAS, "--", "/bin/sh", "-c", "printf never > post-removal"], "post-removal refusal", code=255)
            require(not off.stdout and daemon.poll() is None, "removed device got output or the daemon stopped")
            checked(wsl.guest_cmd(distro, "test", "!", "-e", "/home/shhci/post-removal"), "check no revoked side effect")
            checked(wsl.guest_cmd(distro, "test", "!", "-e", f"/proc/{pid}"), "verify shell stopped")
            print("Host confirmed removal, stopped the shell, and refused new work", flush=True)
            if version == 1:
                print("60-second network cut skipped: WSL 1 has no separate guest kernel or private packet filter", flush=True)
            else:
                private_outage(distro, address, local, int(listener[2]), host, client)
        finally:
            if daemon.poll() is None:
                daemon.terminate()
                daemon.wait(timeout=8)
            if store.exists() and not store.is_junction():
                for alias in (ALIAS, OUTAGE_ALIAS):
                    (store / f"alias-{alias}.dpapi").unlink(missing_ok=True)
                store.rmdir()


if __name__ == "__main__":
    wsl = load("wsl_hosted_pilot", HERE.with_name("wsl-pilot.py"))
    wsl.hosted_only()
    action = sys.argv[1]
    if action == "--receipt":
        sys.exit(receipt_worker(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
    if action == "--console":
        terminal_child(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), sys.argv[5], sys.argv[6],
                       int(sys.argv[7]), int(sys.argv[8]))
    elif action == "--launch-create":
        with start_terminal(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), "create", "", 0,
                            int(sys.argv[5])) as shell:
            try:
                _, failure = shell.communicate(timeout=44)
                reasons = [line for line in failure.decode("utf-8", errors="replace").splitlines()
                           if line.startswith("RuntimeError: ") or line.startswith("AssertionError: ")]
                require(shell.returncode == 0, reasons[-1] if reasons else "private create console did not complete")
            finally:
                if shell.poll() is None:
                    shell.kill()
                    shell.wait(timeout=5)
    else:
        artifact, directory, client, native_dir = (Path(s).resolve() for s in sys.argv[1:5])
        revision = sys.argv[5]
        require(re.fullmatch(r"[a-f0-9]{40}", revision), "expected an exact product revision")
        wsl.probe(wsl.verify_artifact(artifact), directory, lambda distro, guest, local, mode:
                  paired(wsl, distro, guest, local, mode, artifact, directory, client, native_dir, revision))
