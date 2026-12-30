"""Import and probe only a uniquely named distro on GitHub's disposable runner."""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import socket
import subprocess as sp
from threading import Thread
import winreg


PRIVATE = tuple(ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
CHALLENGE = b"shh-hosted-wsl-udp-probe-v1\0"


def hosted_only():
    if os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("WSL import is restricted to GitHub-hosted Windows Actions")


def registered():
    distros = {}
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss")
    except FileNotFoundError:
        return distros
    with root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                try:
                    name = winreg.QueryValueEx(key, "DistributionName")[0]
                except FileNotFoundError:
                    continue
                try:
                    distros[name] = winreg.QueryValueEx(key, "Version")[0]
                except FileNotFoundError:
                    distros[name] = None
    return distros


def wsl(*args, timeout=15):
    return sp.run(["wsl.exe", *args], stdin=sp.DEVNULL, capture_output=True, timeout=timeout)


def text(blob):
    codec = "utf-16-le" if b"\x00" in blob[:80] else "utf-8"
    return blob.decode(codec, errors="replace").lstrip("\ufeff")


def error_tag(p):
    lines = text(p.stdout) + "\n" + text(p.stderr)
    found = re.findall(r"(?i)\b0x[0-9a-f]{8}\b|\b(?:WSL_E|HCS_E|ERROR)_[A-Z0-9_]+\b", lines)
    return f"exit {p.returncode}" + (": " + ", ".join(dict.fromkeys(found)) if found else "")


def guest_cmd(name, *args):
    return ["wsl.exe", "--distribution", name, "--user", "shhci", "--cd", "/home/shhci", "--exec", *args]


def private_ip(s):
    addr = ipaddress.IPv4Address(s)
    if not any(addr in net for net in PRIVATE):
        raise RuntimeError("the WSL adapter has no exact private IPv4 address")
    return addr


def endpoints(name, mode):
    if mode == 1:
        return "127.0.0.1", "127.0.0.1"
    addr = sp.run(guest_cmd(name, "ip", "-j", "-4", "addr", "show", "scope", "global"),
                  capture_output=True, timeout=10)
    if addr.returncode:
        raise RuntimeError("guest IPv4 interface lookup failed")
    win = sp.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command",
                  "@(Get-NetIPAddress -AddressFamily IPv4 | Where-Object InterfaceAlias -like 'vEthernet (WSL*' | "
                  "Select-Object IPAddress,PrefixLength) | ConvertTo-Json -AsArray -Compress"],
                 capture_output=True, timeout=12)
    if win.returncode or not win.stdout.strip():
        raise RuntimeError("host WSL adapter lookup failed")
    candidates = set()
    for item in json.loads(addr.stdout):
        if item["ifname"] != "eth0":
            continue
        for entry in item["addr_info"]:
            guest = private_ip(entry["local"])
            for other in json.loads(win.stdout):
                client = private_ip(other["IPAddress"])
                subnet = ipaddress.IPv4Interface(f'{client}/{other["PrefixLength"]}').network
                if guest != client and guest in subnet:
                    candidates.add((str(guest), str(client)))
    if len(candidates) != 1:
        raise RuntimeError("no unique private WSL IPv4 route")
    return candidates.pop()


def datagram(name, guest, client):
    args = guest_cmd(name, "python3", "/opt/shh-pilot/udp-probe.py", guest, client)
    with sp.Popen(args, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE) as runner:
        try:
            line = Queue(1)
            Thread(target=lambda: line.put(runner.stdout.readline(32)), daemon=True).start()
            try:
                port = int(line.get(timeout=8))
            except (Empty, ValueError) as err:
                raise RuntimeError("guest did not report a UDP port") from err
            if not 1 <= port <= 65535:
                raise RuntimeError("invalid guest UDP port")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(5)
                sock.bind((client, 0))
                sock.connect((guest, port))
                sock.send(CHALLENGE)
                if sock.recv(128) != b"guest:" + CHALLENGE:
                    raise RuntimeError("private UDP response differed")
            if runner.wait(timeout=8):
                raise RuntimeError("guest UDP check failed")
        finally:
            if runner.poll() is None:
                runner.kill()
                runner.wait(timeout=5)


def verify_artifact(artifact):
    guest = artifact / "guest.tar"
    expected = (artifact / "SHA256SUMS").read_text(encoding="ascii").split()
    if len(expected) != 2 or expected[1] != "guest.tar" or not re.fullmatch(r"[a-f0-9]{64}", expected[0]):
        raise RuntimeError("missing guest artifact SHA-256")
    with guest.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected[0]:
            raise RuntimeError("guest artifact SHA-256 mismatch")
    print("Verified Linux root filesystem SHA-256", flush=True)
    return guest


def cleanup(name):
    if name not in registered():
        return
    try:
        p = wsl("--unregister", name, timeout=18)
        if p.returncode:
            print(f"Disposable guest cleanup did not confirm: {error_tag(p)}", flush=True)
    except sp.TimeoutExpired:
        print("Disposable guest cleanup timed out; the runner will be discarded", flush=True)


def probe(archive, directory, exercise=None):
    if registered():
        raise RuntimeError("refusing to alter a runner that already has any registered distro")
    run = int(os.environ["GITHUB_RUN_ID"])
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    for mode in (2, 1):
        name = f"shh-ci-{run}-{attempt}-wsl{mode}"
        location = directory / name
        try:
            location.mkdir()
            p = wsl("--import", name, str(location), str(archive), "--version", str(mode), timeout=80)
            if p.returncode:
                raise RuntimeError(f"import failed ({error_tag(p)})")
            p = sp.run(guest_cmd(name, "uname", "-s"), capture_output=True, timeout=18)
            if p.returncode or text(p.stdout).strip() != "Linux":
                raise RuntimeError(f"boot failed ({error_tag(p)})")
            if registered().get(name) != mode:
                raise RuntimeError("could not verify the imported WSL mode")
            guest, client = endpoints(name, mode)
            datagram(name, guest, client)
            kernel = "Linux kernel" if mode == 2 else "Windows syscall translation, not a Linux kernel"
            print(f"WSL {mode}: boot and exact private Windows-to-guest UDP round trip passed ({kernel})", flush=True)
        except (RuntimeError, ValueError, OSError, sp.TimeoutExpired) as err:
            why = str(err) if isinstance(err, RuntimeError) else type(err).__name__
            print(f"WSL {mode}: {why}", flush=True)
        else:
            if exercise is not None:
                exercise(name, guest, client, mode)
            return
        finally:
            cleanup(name)
    raise SystemExit("neither WSL version passed the private UDP pilot")


if __name__ == "__main__":
    hosted_only()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    probe(verify_artifact(args.artifact.resolve()), args.work.resolve())
