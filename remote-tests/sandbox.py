"""Disposable Linux loopback smoke test. Not the scored network experiment."""

import argparse
import hashlib
import json
import os
import pwd
import secrets
import shlex
import shutil
import socket
import subprocess as sp
import sys
import time
from pathlib import Path

BASE = Path("/run/check")
HOME = BASE / "home"
SCRATCH = HOME / "scratch"
LOGIN = "fixture"
UID = 28963
HOST = "127.0.0.1"
TOOLS = ("ssh", "tmux", "mosh", "scp", "sftp", "rsync")


def run(*cmd, **kw):
    return sp.run(cmd, check=True, **kw)


def isolate():
    if os.getpid() != 1 or os.getuid() != 0:
        sys.exit("requires a fresh PID, mount and network namespace")
    links = json.loads(sp.check_output(["ip", "-j", "link"]))
    if [link["ifname"] for link in links] != ["lo"] or "UP" in links[0]["flags"]:
        sys.exit("network namespace is not empty")
    os.unshare(os.CLONE_NEWNS)
    run("mount", "--make-rprivate", "/")
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        if " shared:" in line or " master:" in line:
            sys.exit("mount namespace must be private")
    sshd = pwd.getpwnam("sshd")
    for path in ("/run", "/var/log", "/tmp"):
        run("mount", "-t", "tmpfs", "-o", "nosuid,nodev,size=96M", "tmpfs", path)
    # OpenSSH rejects an authorized-keys path under a world-writable tmpfs root.
    Path("/run").chmod(0o755)
    BASE.mkdir()
    Path("/run/sshd").mkdir()
    Path("/tmp").chmod(0o1777)
    for path in (HOME, SCRATCH):
        path.mkdir(mode=0o700)
        os.chown(path, UID, UID)
    accounts = BASE / "passwd"
    accounts.write_text(
        "root:*:0:0::/root:/bin/sh\n"
        f"sshd:*:{sshd.pw_uid}:{sshd.pw_gid}::/run/sshd:/usr/sbin/nologin\n"
        "nobody:*:65534:65534::/nonexistent:/usr/sbin/nologin\n"
        f"{LOGIN}:NP:{UID}:{UID}::{HOME}:/bin/sh\n"
    )
    groups = BASE / "group"
    groups.write_text(f"root:x:0:\ntty:x:5:\nnogroup:x:65534:\n{LOGIN}:x:{UID}:\n")
    for file in (accounts, groups):
        run("mount", "--bind", file, "/etc/" + file.name)
    run("ip", "link", "set", "lo", "up")
    os.chdir(BASE)


def unused_port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def launch(port):
    for name in ("host", "id"):
        run("ssh-keygen", "-q", "-t", "ed25519", "-C", "test",
            "-N", "", "-f", BASE / name)
    os.chown(BASE / "id", UID, UID)
    key = (BASE / "host.pub").read_text()
    (BASE / "known").write_text(f"[{HOST}]:{port} {key}")
    (BASE / "client").write_text(f"""Host *
    User {LOGIN}
    Port {port}
    BatchMode yes
    IdentityAgent none
    IdentitiesOnly yes
    IdentityFile {BASE}/id
    StrictHostKeyChecking yes
    UserKnownHostsFile {BASE}/known
    GlobalKnownHostsFile /dev/null
    UpdateHostKeys no
    ControlMaster auto
    ControlPath {HOME}/master-%C
    ControlPersist 120
    ServerAliveInterval 2
    ServerAliveCountMax 2
    LogLevel ERROR
""")
    (BASE / "server").write_text(f"""Port {port}
ListenAddress {HOST}
HostKey {BASE}/host
AuthorizedKeysFile {BASE}/id.pub
AllowUsers {LOGIN}
UseDNS no
UsePAM no
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowTcpForwarding no
AllowAgentForwarding no
PermitUserRC no
PidFile none
PrintMotd no
PrintLastLog no
Subsystem sftp internal-sftp
LogLevel ERROR
""")
    daemon = sp.Popen(["/usr/sbin/sshd", "-De", "-f", BASE / "server"])
    port_hex = f"0100007F:{port:04X}"
    for _ in range(100):
        if daemon.poll() is not None:
            sys.exit("private sshd exited")
        if port_hex in Path("/proc/net/tcp").read_text():
            return daemon
        time.sleep(0.02)
    sys.exit("private sshd did not listen")


def fixtures(packages, seed):
    opts = ["-F", str(BASE / "client")]
    ssh = ["ssh", *opts]
    tty = [*ssh, "-C", "-tt"]
    programs = {"client": "/usr/bin/ssh", "server": "/usr/sbin/sshd",
                "session": "/usr/lib/openssh/sshd-session"}
    common = {"seed": seed, "host": HOST, "scratch": str(SCRATCH), "ssh": ssh,
              "client": ssh, "terminal": tty, "jobs": ["terminal"]}
    deps = f"LD_LIBRARY_PATH={BASE}/lib"
    for tool in TOOLS:
        extra = {}
        cfg = {**common, "tool": tool}
        if tool == "ssh":
            cfg["jobs"] = ["exec", "terminal"]
        elif tool == "tmux":
            path = str(BASE / "tmux") if packages else "/usr/bin/tmux"
            cfg["session"] = ["env", deps, path, "-f", str(BASE / "tmux.conf"), "new-session"]
            extra["tmux"] = path
        elif tool == "mosh":
            cfg["terminal"] = ["mosh", "-4", "--predict=adaptive", "--bind-server=ssh",
                               "--experimental-remote-ip=local", "--ssh=" + shlex.join(ssh)]
            extra = {name: "/usr/bin/" + name for name in ("mosh", "mosh-server", "mosh-client")}
        else:
            cfg["jobs"] = ["copy"]
            if tool == "rsync":
                path = str(BASE / "rsync") if packages else "/usr/bin/rsync"
                cfg["copy"] = [path, "-e", shlex.join(ssh), "--rsync-path=env " + deps + " " + path]
                extra[tool] = path
            else:
                cfg["copy"] = [tool, *opts, "-q", *(["-b", "-"] if tool == "sftp" else [])]
                extra[tool] = "/usr/bin/" + tool
        cfg["programs"] = {**programs, **extra}
        yield cfg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages", type=Path, help="locally unpacked Debian package prefix")
    parser.add_argument("--python-libs", type=Path, help="local pyte/wcwidth installation")
    parser.add_argument("--tools", nargs="+", choices=TOOLS, default=TOOLS)
    parser.add_argument("--sweep-status", action="store_true")
    args = parser.parse_args()
    probe = Path(__file__).resolve().with_name("probe.py")
    isolate()
    (BASE / "tmux.conf").write_text("set -g status off\n")
    shutil.copyfile(probe, BASE / "probe.py")
    if args.python_libs:
        for lib in ("pyte", "wcwidth"):
            shutil.copytree(args.python_libs / lib, BASE / lib)
    if args.packages:
        for tool in ("tmux", "rsync"):
            shutil.copy(args.packages / "usr/bin" / tool, BASE / tool)
        shutil.copytree(args.packages / "usr/lib/x86_64-linux-gnu", BASE / "lib")
    env = {"HOME": str(HOME), "PATH": "/usr/bin:/bin", "TERM": "xterm-256color",
           "LANG": "C.UTF-8", "LD_LIBRARY_PATH": str(BASE / "lib"), "USER": LOGIN}
    user = {"user": UID, "group": UID, "extra_groups": [], "env": env, "cwd": HOME}
    daemon = launch(unused_port())
    failed = False
    try:
        for cfg in fixtures(args.packages, secrets.randbits(64)):
            if cfg["tool"] not in args.tools:
                continue
            cfg["hashes"] = {}
            for name, path in cfg["programs"].items():
                with open(path, "rb") as binary:
                    cfg["hashes"][name] = hashlib.file_digest(binary, "sha256").hexdigest()
            fixture = BASE / "fixture.json"
            fixture.write_text(json.dumps(cfg))
            cmd = ["/usr/bin/python3", BASE / "probe.py", "--fixture", fixture,
                   "--log", HOME / "run.jsonl"]
            if args.sweep_status:
                cmd.append("--sweep-status")
            ret = sp.run(cmd, check=False, **user)
            failed |= ret.returncode != 0
            sp.run([*cfg["ssh"], "-O", "exit", HOST], check=False, **user,
                   stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=5)
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
