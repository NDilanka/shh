"""Compare the same commands against a disposable, unprivileged loopback sshd."""

import os
from pathlib import Path
import selectors
import signal
import socket
import subprocess
import sys
import tempfile


binary, nss = [str(Path(arg).resolve()) for arg in sys.argv[1:3]]
assert os.geteuid() and Path(nss).is_file()


def proxy_control():
    assert [name for _, name in socket.if_nameindex()] == ["lo"], "use an isolated loopback"
    middle = key("middle")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        hop = sock.getsockname()[1]
    middle_cfg = root / "middle_config"
    middle_cfg.write_text(settings.read_text()
                          .replace(f"Port {port}\n", f"Port {hop}\n")
                          .replace(f"HostKey {host}\n", f"HostKey {middle}\n")
                          .replace("/pid\n", "/hop-pid\n")
                          .replace("DisableForwarding yes", f"AllowTcpForwarding local\nPermitOpen 127.0.0.1:{port}"))
    with pin.open("a") as pins:
        pins.write(f"[127.0.0.1]:{hop} " + (root / "middle.pub").read_text())
    config = root / "client_config"
    config.write_text(f"""Host relay target
    HostName 127.0.0.1
    User fixture
    IdentityFile {user}
    IdentitiesOnly yes
    IdentityAgent none
    BatchMode yes
    StrictHostKeyChecking yes
    UserKnownHostsFile {pin}
    GlobalKnownHostsFile /dev/null
Host relay
    Port {hop}
Host target
    Port {port}
""")
    args = ["ssh", "-F", str(config), "-T", "-J", "relay", "target"]
    b = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", middle_cfg], env=server_env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(b.stderr, selectors.EVENT_READ)
            assert selector.select(4)
        assert b"Server listening on 127.0.0.1" in b.stderr.readline()
        with subprocess.Popen([*args, "echo first; read next && echo second"], env=env, cwd=root,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as outer:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(outer.stdout, selectors.EVENT_READ)
                    assert selector.select(5)
                assert outer.stdout.readline() == b"first\n", outer.stderr.read(180)
                # Interrupt only this client's dedicated ProxyJump subprocess.
                child, = Path(f"/proc/{outer.pid}/task/{outer.pid}/children").read_text().split()
                handle = os.pidfd_open(int(child))
                try:
                    assert Path(f"/proc/{child}/exe").resolve() == Path("/usr/bin/ssh")
                    assert b"-W" in Path(f"/proc/{child}/cmdline").read_bytes().split(b"\0")
                    signal.pidfd_send_signal(handle, signal.SIGTERM)
                finally:
                    os.close(handle)
                assert outer.wait(timeout=5) == 255 and not outer.stdout.read()
            finally:
                if outer.poll() is None:
                    outer.terminate()
        second = subprocess.run([*args, "echo second"], env=env, cwd=root, stdin=subprocess.DEVNULL,
                                capture_output=True, check=True, timeout=6)
        assert second.stdout == b"second\n"
        print("OpenSSH -J: first connection ended 255 after relay loss; second request needed a new target connection")
    finally:
        b.terminate()
        b.wait(timeout=4)


with tempfile.TemporaryDirectory() as home:
    root = Path(home)
    ssh = root / ".ssh"
    ssh.mkdir(mode=0o700)
    config = ssh / "config"
    config.write_text("""Host sample
    HostName 127.0.0.1
    User fixture
    Port 2200
    ProxyJump hop
    IdentityFile ~/.ssh/ignored
Host hop
    HostName localhost
""")
    env = dict(PATH="/usr/bin:/bin", HOME=home, LANG="C")
    before = config.read_bytes()
    result = subprocess.run([binary, "import-ssh"], env=env, capture_output=True, check=True)
    assert result.stdout == b"sample\t127.0.0.1\tfixture\t2200\thop\nhop\tlocalhost\t\t0\t\n"
    assert config.read_bytes() == before
    config.unlink()
    config.symlink_to("/dev/null")
    assert subprocess.run([binary, "import-ssh"], env=env, capture_output=True).returncode == 255
    config.unlink()
    print("explicit import, unchanged settings and symlink refusal passed", flush=True)

    def key(name):
        private = root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "fixture", "-f",
                        private], check=True, env=env)
        return private

    host = key("host")
    user = key("user")
    (root / "passwd").write_text(f"fixture:x:{os.getuid()}:{os.getgid()}:fixture:{root}:/bin/sh\n")
    (root / "group").write_text(f"fixture:x:{os.getgid()}:\n")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    pin = root / "known"
    pin.write_text(f"[127.0.0.1]:{port} " + (root / "host.pub").read_text())
    settings = root / "sshd_config"
    settings.write_text(f"""ListenAddress 127.0.0.1
Port {port}
HostKey {host}
PidFile {root}/pid
AuthorizedKeysFile {user}.pub
AllowUsers fixture
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitUserRC no
DisableForwarding yes
UseDNS no
""")
    ssh_args = ["ssh", "-F", "/dev/null", "-T", "-p", str(port), "-i", str(user),
                "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={pin}",
                "-o", "StrictHostKeyChecking=yes", "fixture@127.0.0.1"]
    server_env = dict(env, LD_PRELOAD=nss, NSS_WRAPPER_PASSWD=str(root / "passwd"),
                      NSS_WRAPPER_GROUP=str(root / "group"))
    daemon = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", settings], env=server_env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(daemon.stderr, selectors.EVENT_READ)
            assert selector.select(5)
        ready = daemon.stderr.readline()
        assert b"Server listening on 127.0.0.1" in ready, ready
        for cmd, expected in [("cat; printf '\\001\\377' >&2; exit 42", 42),
                              ("printf '<%s>' 'a b' '' 'c\"d' 'g\nh'", 0),
                              ("(sleep .04; printf later)& printf first; exit 3", 3),
                              ("exec 0<&-; printf done", 0), ("exit 255", 255)]:
            def result(args):
                p = subprocess.run([*args, cmd], input=bytes(range(256)) * 1024,
                                   env=env, cwd=root, capture_output=True, timeout=8)
                assert p.returncode == expected, (p.returncode, p.stderr[:200])
                return p.stdout, p.stderr
            assert result(ssh_args) == result([binary, "shell"])
        print("private OpenSSH matched five command cases, including remote 255")
        if sys.argv[3:] == ["--proxy-jump"]:
            proxy_control()
    finally:
        daemon.terminate()
        daemon.wait(timeout=4)
