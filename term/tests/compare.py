"""Compare PTY behavior with an unprivileged loopback sshd, using temporary keys only."""

import contextlib
import os
from pathlib import Path
import pwd
import select
import shlex
import socket
import subprocess as sp
import tempfile
import termios
import time

from terminal import Terminal, typing


def compare(home):
    user = pwd.getpwuid(os.getuid()).pw_name
    for name in ("server", "client"):
        sp.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", home / name], check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    public = (home / "server.pub").read_text().split()
    hosts = home / "known"
    hosts.write_text(f"[127.0.0.1]:{port} {public[0]} {public[1]}\n")
    shell = home / "login"
    folder = shlex.quote(str(home))
    shell.write_text(f"#!/bin/sh\ncd {folder}\nexport HOME={folder} PS1='test> ' LANG=C.UTF-8\n"
                     "exec /bin/bash --noprofile --norc -i\n")
    shell.chmod(0o700)
    config = home / "config"
    config.write_text(f"""ListenAddress 127.0.0.1
Port {port}
HostKey "{home}/server"
PidFile "{home}/pid"
AuthorizedKeysFile "{home}/client.pub"
UsePAM no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
AllowUsers {user}
PermitUserRC no
DisableForwarding yes
UseDNS no
PrintMotd no
PrintLastLog no
ForceCommand {shlex.quote(str(shell))}
""")
    cmd = ["ssh", "-C", "-tt", "-F", "/dev/null", "-p", str(port),
           "-o", f"UserKnownHostsFile={hosts}", "-o", "GlobalKnownHostsFile=/dev/null",
           "-o", "StrictHostKeyChecking=yes", "-o", "IdentityAgent=none",
           "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
           "-i", home / "client", user + "@127.0.0.1"]
    server = sp.Popen(["/usr/sbin/sshd", "-f", config, "-D", "-e"], stderr=sp.PIPE)
    try:
        assert select.select([server.stderr], [], [], 3)[0]
        assert b"Server listening on 127.0.0.1" in server.stderr.readline()
        t = Terminal(cmd)
        try:
            t.until(b"test>")
            t.send(b"stty size; echo p-id:$$\r")
            assert b"24 80" in t.until(b"test>")
            t.resize(32, 98)
            time.sleep(0.2)
            t.send(b"stty size\r")
            t.until(b"32 98")
            t.prompt()
            typing(t, home)
            t.send(b"read -rs -p enter: pw; echo 'got''-it'\r")
            t.until(b"\renter:")
            t.send(b"not-a-secret\r")
            assert b"not-a-secret" not in t.until(b"got-it")
            t.send(b"sleep 60\r")
            time.sleep(0.1)
            t.send(b"\x03")
            t.until(b"test>")
            t.send(b'echo "$$" > first; echo "set""up"\r')
            t.until(b"setup")
            pid = (home / "first").read_bytes()
            print("ok: ssh resize, no-echo and interrupt")
        finally:
            t.proc.kill()
            t.proc.wait(timeout=3)
            print("ssh: tty restored after SIGKILL?", t.attrs == termios.tcgetattr(t.slave))
            termios.tcsetattr(t.slave, termios.TCSANOW, t.attrs)
            t.close()

        with contextlib.closing(Terminal(cmd)) as t:
            t.until(b"test>")
            t.send(b'echo "$$" > second; exit 17\r')
            assert t.proc.wait(timeout=4) == 17
            assert pid != (home / "second").read_bytes()
            print("ok: ssh reconnect created a different shell; exit 17")
    finally:
        server.terminate()
        server.wait(timeout=2)


if __name__ == "__main__":
    if os.getuid() == 0:
        raise RuntimeError("requires an ordinary user")
    # StrictModes rejects an authorized-keys path below a world-writable parent.
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        compare(Path(tmp))
