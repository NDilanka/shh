"""Use disposable repositories, synthetic data and a single local fixture alias."""

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


binary = str(Path(sys.argv[1]).resolve())
native = str(Path(sys.argv[2]).resolve()) if len(sys.argv) > 2 else None
remote_shell = shlex.quote(native) + " --tool" if native else shlex.quote(binary)


def run(*cmd, status=0):
    p = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, env=env,
                       cwd=root, timeout=30)
    if p.returncode != status:
        raise AssertionError((cmd[0], p.returncode, p.stdout[-1800:], p.stderr[-1800:]))
    return p


with tempfile.TemporaryDirectory() as home:
    root = Path(home)
    env = dict(PATH=os.environ["PATH"], HOME=home, LANG="C.UTF-8",
               GIT_CONFIG_NOSYSTEM="1", GIT_SSH_COMMAND=remote_shell,
               ANSIBLE_CONFIG=str(root / "ansible.cfg"))
    probe = run(binary, "-v", "-C", "-G", "fixture", "touch bad")
    assert probe.stdout == b"hostname fixture\nuser fixture\nport 22\n"
    assert not probe.stderr and not (root / "bad").exists()
    for name, args in [(b"-o ProxyCommand", ["-o", "ProxyCommand=touch bad"]), (b"-A", ["-A"]),
                       (b"-o PasswordAuthentication", ["-oPasswordAuthentication=yes"]),
                       (b"-p", ["-p", "2201"]), (b"-l", ["-l", "other"]),
                       (b"-o User", ["-o", "User=other"]), (b"-o ConnectTimeout", ["-oConnectTimeout=3"]),
                       (b"-o ControlMaster", ["-oControlMaster=ask"]), (b"-S", ["-S", "socket"]),
                       (b"-O", ["-O", "check"])]:
        r = run(binary, *args, "fixture", "touch bad", status=255)
        assert not (root / "bad").exists() and name in r.stderr and not r.stdout
    assert run(binary, "-p22", "-T", "fixture@fixture", "printf '%s' 'a b'").stdout == b"a b"
    assert run(binary, "-oConnectTimeout=0", "fixture", "printf", "'<%s>'", "a\\ b", "''").stdout == b"<a b><>"
    speedups = run(binary, "-v", "-C", "-oControlMaster=auto", "-oControlPersist=60s",
                   "-o", "ControlPath=unused socket", "fixture", "printf ready")
    assert speedups.stdout == b"ready" and b"compression and connection sharing unavailable" in speedups.stderr
    assert not (root / "unused socket").exists()
    env["GIT_PROTOCOL"] = "unsupported"
    run(binary, "-oSendEnv=GIT_PROTOCOL", "fixture", "touch bad", status=255)
    assert not (root / "bad").exists()
    env["GIT_PROTOCOL"] = "version=2"
    assert run(binary, "-o", "SendEnv=GIT_PROTOCOL", "fixture", "printf %s \"$GIT_PROTOCOL\"").stdout == b"version=2"
    del env["GIT_PROTOCOL"]
    tricky = "space 'single' \"double\" $HOME ; &"
    repo = root / (tricky + ".git")
    run("git", "init", "--bare", repo)
    env["GIT_TRACE"] = "1"
    cloned = run("git", "clone", f"fixture:{repo}", "clone")
    assert b"-G" in cloned.stderr and b"SendEnv=GIT_PROTOCOL" in cloned.stderr
    del env["GIT_TRACE"]
    assert (root / "clone" / ".git").is_dir()
    if native:
        for program in ("git-upload-pack", "git-receive-pack"):
            expected = run(program, "--advertise-refs", repo).stdout
            assert run(native, "argv", program, "--advertise-refs", repo).stdout == expected
    data = bytes(range(256)) * 2048
    (root / "a b").write_bytes(data)
    run("rsync", "-a", "-e", remote_shell, "a b", f"fixture:{root}/copy with spaces")
    assert (root / "copy with spaces").read_bytes() == data
    run("rsync", "-as", "-e", remote_shell, "a b", f"fixture:{root}/{tricky}")
    assert (root / tricky).read_bytes() == data
    run("rsync", "-as", "-e", remote_shell, f"fixture:{root}/{tricky}", "round trip")
    assert (root / "round trip").read_bytes() == data
    print("Git clone, protocol v2, rsync and unsupported-option refusal passed", flush=True)

    (root / "inventory").write_text("fixture ansible_python_interpreter=/usr/bin/python3\n")
    config = f"""[defaults]
inventory = {root}/inventory
remote_tmp = {root}/remote
retry_files_enabled = False
[ssh_connection]
ssh_executable = {binary}
"""
    (root / "ansible.cfg").write_text(config)
    env["ANSIBLE_TIMEOUT"] = "0"
    stock = run("ansible", "fixture", "-vvvv", "-m", "raw", "-a", "touch bad", status=4)
    assert not (root / "bad").exists() and b"terminal command unavailable; nothing started" in stock.stdout
    for flag in (b"-C", b"ControlMaster=auto", b"ControlPersist=60s"):
        assert flag in stock.stdout
    print("Default Ansible requested -tt; the fixture without a PTY runner refused before dispatch", flush=True)
    (root / "ansible.cfg").write_text(config + """\
usetty = False
pipelining = True
transfer_method = piped
""")
    del env["ANSIBLE_TIMEOUT"]
    waiting = run("ansible", "fixture", "-vvvv", "-m", "raw", "-a", "touch bad", status=4)
    assert b"cannot honor -o ConnectTimeout" in waiting.stdout and not (root / "bad").exists()
    env["ANSIBLE_TIMEOUT"] = "0"
    (root / "play.yml").write_text(f"""- hosts: fixture
  gather_facts: false
  tasks:
    - name: Create a file once
      ansible.builtin.lineinfile:
        path: {root}/proof
        line: disposable
        create: true
        mode: '0600'
""")
    for expected in [b"changed=1", b"changed=0"]:
        result = run("ansible-playbook", "play.yml")
        assert expected in result.stdout, result.stdout
        assert (root / "proof").read_text() == "disposable\n"
    print("Ansible playbook changed=1 followed by changed=0")
    (root / "ansible.cfg").write_text(config + f"""\
usetty = False
pipelining = True
sftp_executable = {binary}
scp_executable = {binary}
""")
    copied = run("ansible", "fixture", "-m", "copy", "-a", "src='a b' dest=" + str(root / "smart-copy"))
    assert b"sftp transfer mechanism failed" in copied.stderr
    assert b"scp transfer mechanism failed" in copied.stderr
    assert (root / "smart-copy").read_bytes() == data
    print("Ansible smart copy: SHH refused SFTP and SCP, then piped copied all bytes", flush=True)
    (root / "ansible.cfg").write_text(config + """\
usetty = False
pipelining = True
transfer_method = piped
""")
    for retries in (0, 1):
        env["ANSIBLE_SSH_RETRIES"] = str(retries)
        for module in ("raw", "shell"):
            record = root / f"{module}-{retries}"
            cmd = f"echo effect >> {record}; echo 'receipt 0'; exit 255"
            is_raw = module == "raw"
            result = run("ansible", "fixture", "-m", module, "-a", cmd, status=4 if is_raw else 2)
            assert (b"UNREACHABLE!" if is_raw else b"FAILED | rc=255") in result.stdout, result.stdout
            expected = 1 + retries if is_raw else 1
            assert record.read_text() == "effect\n" * expected
            print(f"{module} retries={retries}: writes={expected}, " +
                  ("unreachable (known limitation)" if is_raw else "failed 255"))
