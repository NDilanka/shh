#!/usr/bin/env python3
"""Compare synthetic settings and exercise the Linux CLI in a private namespace."""

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time


build, root = map(Path, sys.argv[1:])
assert os.geteuid() == 28970 and Path("/etc/passwd").read_text().startswith("fixture:")
assert [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]
os.umask(0o077)
client, host = root / "client", root / "host"
for home in (client, host):
    home.mkdir(mode=0o700)
ssh_dir = client / ".ssh"
ssh_dir.mkdir(mode=0o700)
config = ssh_dir / "config"
included = ssh_dir / "fragment"
included.write_text("HostName 127.0.0.9\n")
(ssh_dir / "key-fixture").write_bytes(b"synthetic identity path; no private key")
(ssh_dir / "known_hosts").write_bytes(b"synthetic known hosts; not read")
config.write_text(f"""
Host Alpha*
    HostName "127.0.0.1"
    User first
    Port 2022
Host Alpha alpha
    HostName fallback.invalid
    Port 4022
    User second
Host * !alpha
    ServerAliveInterval 15
    IdentityFile {ssh_dir / 'key-fixture'}
Host bad-ip
    HostName 127.0.0.8
Host via-name
    HostName confirmed.invalid
    User fixture
Host selected parallel
    HostName 127.0.0.1
    User fixture
Host needs-include
    Include {included}
Host needs-jump
    ProxyJump access
Host needs-command
    ProxyCommand /bin/false
Host disabled-command
    ProxyCommand none
    ProxyJump ignored-after-proxy-command
Host disabled-jump
    ProxyJump none
    ProxyCommand /bin/false
Host repeated
    CanonicalizeHostname no
    CanonicalizeHostname yes
    HostName first.invalid
    HostName second.invalid
    Port 3333
    Port 4444
Match all
    User default
""")


def snapshot():
    return {
        p.name: (stat.S_IMODE(p.stat().st_mode), p.stat().st_uid,
                 hashlib.sha256(p.read_bytes()).hexdigest())
        for p in ssh_dir.iterdir()
    }


def env(home, **extra):
    return {"HOME": str(home), "SHELL": "/bin/sh", "PATH": "/usr/bin:/bin", **extra}


def run(binary, *args, home=client, data=None, expected=0, **extra):
    proc = subprocess.run([str(build / binary), *args], input=data, capture_output=True,
                          env=env(home, **extra), timeout=12)
    if proc.returncode != expected:
        raise AssertionError((binary, args, proc.returncode, proc.stderr))
    return proc


def ssh_g(name):
    result = subprocess.run(["/usr/bin/ssh", "-GT", "-F", str(config), name],
                            capture_output=True, env=env(client), timeout=5, check=True)
    return dict(line.split(" ", 1) for line in result.stdout.decode().splitlines())


def show(line, name, key, value):
    assert f"{key}: {value}." in line, (name, line, key, value)


initial = snapshot()
preview = run("shh", "import", SHH_BIND="invalid-for-network").stdout.decode()
rows = dict(line.split(": ", 1) for line in preview.splitlines() if ": " in line and not line.startswith(" "))
for name in ("Alpha", "alpha", "selected", "bad-ip", "via-name", "disabled-command", "repeated"):
    native = ssh_g(name)
    assert rows[name].startswith("available to import."), rows[name]
    for ours, upstream in (("SSH address", "hostname"), ("SSH user", "user"), ("SSH port", "port")):
        show(rows[name], name, ours, native[upstream])
assert "Ignored: ServerAliveInterval, IdentityFile." in preview
assert ssh_g("needs-include")["hostname"] == "127.0.0.9"
assert ssh_g("needs-jump")["proxyjump"] == "access"
assert ssh_g("needs-command")["proxycommand"] == "/bin/false"
assert ssh_g("disabled-jump")["proxycommand"] == "/bin/false"
for name, reason in (("needs-include", "Include"), ("needs-jump", "ProxyJump"),
                     ("needs-command", "ProxyCommand"), ("disabled-jump", "ProxyCommand")):
    assert rows[name].startswith("not available.") and reason in rows[name], rows[name]
    assert reason.encode() in run("shh", "import", name, expected=255).stderr
assert not (client / ".shh-imports").exists()
assert not (client / ".shh").exists()

for alias in ("selected", "bad-ip", "via-name"):
    assert b"saved a hint, not a pairing." in run("shh", "import", alias).stdout
    assert b"not paired" in run("shh", alias, "--", "/bin/false", expected=255).stderr
assert sorted(p.name for p in (client / ".shh-imports").iterdir()) == ["bad-ip", "selected", "via-name"]
assert b"already has an import hint" in run("shh", "import", "selected", expected=255).stderr
copies = [subprocess.Popen([str(build / "shh"), "import", "parallel"], env=env(client),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
results = [p.communicate(timeout=5) for p in copies]
assert sorted(p.returncode for p in copies) == [0, 255]
assert sum(b"already has an import hint" in err for _, err in results) == 1
assert sorted(p.name for p in (client / ".shh-imports").iterdir()) == ["bad-ip", "parallel", "selected", "via-name"]
assert not (client / ".shh").exists()
assert snapshot() == initial

with (root / "daemon.log").open("w+b") as output:
    daemon = subprocess.Popen([str(build / "shhd"), "--listen", "127.0.0.1:0"],
                              stdout=output, stderr=output, env=env(host))
    try:
        for _ in range(120):
            assert daemon.poll() is None
            ready = re.search(rb"127\.0\.0\.1:(\d+)", os.pread(output.fileno(), 4096, 0))
            if ready:
                break
            time.sleep(.025)
        else:
            raise AssertionError("no loopback listener")
        # A made-up SSH port does not determine the actual SHH endpoint.
        assert int(ready[1]) != int(ssh_g("selected")["port"])

        def invite():
            return run("shhd", "invite", "--allow", "exec", home=host).stdout

        def device_ids():
            return set(re.findall(rb"(?m)^[0-9a-f]{64}(?=\s)",
                                  run("shhd", "devices", home=host).stdout))

        code = invite()
        assert b"SSH saved 127.0.0.8, but the invitation says 127.0.0.1" in run(
            "shh", "pair", "bad-ip", data=code, expected=255).stderr
        assert not device_ids() and not (client / ".shh").exists()
        message = run("shh", "pair", "selected", data=code).stderr
        assert b"could not check that account" in message and b"paired selected" in message
        # A changed SSH file cannot alter a paired alias or the stored hint.
        kept_config = config.read_bytes()
        config.write_bytes(kept_config.replace(b"127.0.0.1", b"127.0.0.8"))
        stored = (client / ".shh-imports" / "selected").read_bytes()
        run("shh", "import", "selected", expected=255)
        assert (client / ".shh-imports" / "selected").read_bytes() == stored
        assert run("shh", "selected", "--", "/bin/sh", "-c", "printf exact-selected-host").stdout == b"exact-selected-host"
        config.write_bytes(kept_config)

        code = invite()
        old_ids = device_ids()
        message = run("shh", "pair", "via-name", data=code, expected=255).stderr
        assert b"confirmed.invalid" in message and b"--confirm-address 127.0.0.1" in message
        run("shh", "pair", "via-name", "--confirm-address", "127.0.0.8", data=code, expected=255)
        assert device_ids() == old_ids and not (client / ".shh" / "alias-via-name.cbor").exists()
        run("shh", "pair", "via-name", "--confirm-address", "127.0.0.1", data=code)
        assert len(device_ids() - old_ids) == 1
        assert run("shh", "via-name", "--", "/bin/sh", "-c", "printf exact-selected-host").stdout == b"exact-selected-host"
        run("shh", "pair", "import", data=invite())
        assert run("shh", "import", "--", "/bin/sh", "-c", "printf literal-alias").stdout == b"literal-alias"
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)

assert snapshot() == initial
print(f"OpenSSH agreement, scoped refusal, explicit selection and pairing: {len(initial)} SSH file hashes and modes unchanged.")

config.rename(ssh_dir / "real-test-config")
config.symlink_to(ssh_dir / "real-test-config")
assert b"no symbolic links" in run("shh", "import", expected=255).stderr
config.unlink()
(ssh_dir / "real-test-config").rename(config)
config.chmod(0o622)
assert b"cannot read ~/.ssh/config safely" in run("shh", "import", expected=255).stderr
config.chmod(0o600)
config.rename(ssh_dir / "real-test-config")
os.mkfifo(config, 0o600)
assert b"cannot read ~/.ssh/config safely" in run("shh", "import", expected=255).stderr
config.unlink()
(ssh_dir / "real-test-config").rename(config)
ssh_dir.rename(client / ".ssh-real")
ssh_dir.symlink_to(client / ".ssh-real")
assert b"no symbolic links" in run("shh", "import", expected=255).stderr
ssh_dir.unlink()
(client / ".ssh-real").rename(ssh_dir)
assert snapshot() == initial
print("Refused symlinks, writable-by-others settings and a FIFO before reading data.")
