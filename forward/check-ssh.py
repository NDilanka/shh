"""Compare the same commands against a disposable, unprivileged loopback sshd."""

import os
from pathlib import Path
import selectors
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile


binary, nss = [str(Path(arg).resolve()) for arg in sys.argv[1:3]]
assert os.geteuid() and Path(nss).is_file()

tool_binary = None
if len(sys.argv) == 5 and sys.argv[3] == "--tools":
    tool_binary = str(Path(sys.argv[4]).resolve())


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


def compare_tools():
    client_config = root / "tool_client_config"
    client_config.write_text(f"""Host fixture
    HostName 127.0.0.1
    Port {port}
    User fixture
    IdentityFile {user}
    IdentitiesOnly yes
    IdentityAgent none
    BatchMode yes
    StrictHostKeyChecking yes
    UserKnownHostsFile {pin}
    GlobalKnownHostsFile /dev/null
""")
    ssh = ["ssh", "-F", str(client_config)]
    shh = [binary, "--tool"]
    tool_env = dict(env, GIT_CONFIG_NOSYSTEM="1")

    def run(*cmd, data=b"", status=0):
        p = subprocess.run(cmd, input=data, capture_output=True, env=tool_env,
                           cwd=root, timeout=30)
        assert p.returncode == status, (cmd[0], p.returncode, p.stdout[-1800:], p.stderr[-1800:])
        return p

    payload = bytes(range(256)) * 2048
    for code in (0, 42, 255):
        cmd = f"cat; printf '\\001\\377' >&2; exit {code}"
        a = run(*ssh, "-T", "fixture", cmd, data=payload, status=code)
        b = run(*shh, "-T", "fixture", cmd, data=payload, status=code)
        assert a.stdout == b.stdout == payload and a.stderr == b.stderr == b"\x01\xff"
    print("tool exec: both transports preserved stdout, stderr and exits 0/42/255", flush=True)
    tty = run(*ssh, "-tt", "fixture",
              "test -t 0 && test -t 1 && test -t 2 || exit 1; printf 'out\\n'; printf 'err\\n' >&2; exit 42",
              status=42)
    assert tty.stdout == b"out\r\nerr\r\n" and b"Connection to" in tty.stderr
    print("OpenSSH -tt: remote stdout and stderr shared a PTY, CRLF output, exit 42", flush=True)
    compression = run(*ssh, "-vvv", "-C", "fixture", "printf ready")
    assert compression.stdout == b"ready" and b"compression ctos: zlib@openssh.com,none" in compression.stderr

    tricky = "space 'single' \"double\" $HOME ; &"
    source = root / "source.git"
    run("git", "init", "--bare", source)
    blob = run("git", "-C", source, "hash-object", "-w", "--stdin", data=payload).stdout.strip()
    run("git", "-C", source, "update-ref", "refs/tags/example", blob)
    (root / "transfer source").write_bytes(payload)
    (root / "inventory").write_text("fixture ansible_python_interpreter=/usr/bin/python3\n")
    (root / "play.yml").write_text("""- hosts: fixture
  gather_facts: false
  tasks:
    - name: Change the disposable file once
      ansible.builtin.lineinfile:
        path: "{{ proof }}"
        line: disposable
        create: true
        mode: '0600'
""")
    for name, prefix in [("ssh", ssh), ("shh", shh)]:
        remote_shell = shlex.join(prefix)
        tool_env["GIT_SSH_COMMAND"] = remote_shell
        tool_env["GIT_TRACE_PACKET"] = "1"
        repo = root / f"{name} {tricky}.git"
        run("git", "init", "--bare", repo)
        run("git", "-C", source, "push", f"fixture:{repo}", "refs/tags/example")
        clone = root / f"{name}-clone"
        cloned = run("git", "clone", "--no-checkout", f"fixture:{repo}", clone)
        assert b"< version 2" in cloned.stderr, cloned.stderr[-1800:]
        assert run("git", "-C", clone, "cat-file", "blob", "refs/tags/example").stdout == payload
        del tool_env["GIT_TRACE_PACKET"]
        remote = f"fixture:{root}/{name} {tricky}"
        rsync = ["rsync", "-as", "-e", remote_shell,
                 "--rsync-path", shlex.quote(shutil.which("rsync"))]
        run(*rsync, "transfer source", remote)
        run(*rsync, remote, f"{name}-download")
        assert (root / f"{name} {tricky}").read_bytes() == payload
        assert (root / f"{name}-download").read_bytes() == payload
        assert run(*rsync, f"{remote}-missing",
                   f"{name}-missing", status=23).stderr
        print(f"{name}: Git protocol-v2 push/clone and rsync -s upload/download matched all bytes; missing file exit 23",
              flush=True)

        executable = "/usr/bin/ssh" if name == "ssh" else tool_binary
        mux_path = root / f"{name}-control"
        control = "ssh_common_args = -F " + str(client_config) if name == "ssh" else ""
        proof = root / f"{name}-proof"
        ansible_config = root / "ansible-tools.cfg"
        ansible_config.write_text(f"""[defaults]
inventory = {root}/inventory
remote_tmp = {root}/remote
timeout = 0
retry_files_enabled = False
[ssh_connection]
ssh_executable = {executable}
{control}
control_path = {mux_path}
usetty = False
pipelining = True
transfer_method = piped
""")
        tool_env["ANSIBLE_CONFIG"] = str(ansible_config)
        for expected in [b"changed=1", b"changed=0"]:
            report = run("ansible-playbook", "play.yml", "-e", f"proof={proof}").stdout
            assert expected in report and proof.read_bytes() == b"disposable\n"
        if name == "ssh":
            run(*ssh, "-S", mux_path, "-O", "check", "fixture")
            run(*ssh, "-S", mux_path, "-O", "exit", "fixture")
        else:
            assert not mux_path.exists()
        print(f"{name}: Ansible exits 0/0, changed=1 then changed=0, identical file bytes", flush=True)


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
    env = dict(PATH=os.environ["PATH"] if tool_binary else "/usr/bin:/bin", HOME=home, LANG="C")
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
    if tool_binary:
        with settings.open("a") as out:
            out.write("AcceptEnv GIT_PROTOCOL\n")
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
        if tool_binary:
            compare_tools()
    finally:
        daemon.terminate()
        daemon.wait(timeout=4)
