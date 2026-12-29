"""Use disposable repositories, synthetic data and a single local fixture alias."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


binary = str(Path(sys.argv[1]).resolve())


def run(*cmd, status=0):
    p = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, env=env,
                       cwd=root, timeout=30)
    if p.returncode != status:
        raise AssertionError((cmd[0], p.returncode, p.stdout[-1800:], p.stderr[-1800:]))
    return p


with tempfile.TemporaryDirectory() as home:
    root = Path(home)
    env = dict(PATH=os.environ["PATH"], HOME=home, LANG="C.UTF-8",
               GIT_CONFIG_NOSYSTEM="1", GIT_SSH=binary,
               ANSIBLE_CONFIG=str(root / "ansible.cfg"))
    assert b"hostname fixture" in run(binary, "-G", "fixture").stdout
    for args in (["-o", "ProxyCommand=touch bad"], ["-A"], ["-oPasswordAuthentication=yes"],
                 ["-p", "2201"], ["-l", "other"]):
        r = run(binary, *args, "fixture", "touch bad", status=255)
        assert not (root / "bad").exists() and r.stderr and not r.stdout
    assert run(binary, "-p22", "-T", "fixture@fixture", "printf '%s' 'a b'").stdout == b"a b"
    env["GIT_PROTOCOL"] = "version=2"
    assert run(binary, "-o", "SendEnv=GIT_PROTOCOL", "fixture", "printf %s \"$GIT_PROTOCOL\"").stdout == b"version=2"
    del env["GIT_PROTOCOL"]
    run("git", "init", "--bare", "test.git")
    run("git", "clone", f"fixture:{root}/test.git", "clone")
    assert (root / "clone" / ".git").is_dir()
    data = bytes(range(256)) * 2048
    (root / "a b").write_bytes(data)
    run("rsync", "-a", "-e", binary, "a b", f"fixture:{root}/copy")
    assert (root / "copy").read_bytes() == data
    print("Git clone, protocol v2, rsync and unsupported-option refusal passed", flush=True)

    (root / "inventory").write_text("fixture ansible_python_interpreter=/usr/bin/python3\n")
    (root / "ansible.cfg").write_text(f"""[defaults]
inventory = {root}/inventory
remote_tmp = {root}/remote
retry_files_enabled = False
[ssh_connection]
ssh_executable = {binary}
ssh_args = -T
usetty = False
pipelining = True
transfer_method = piped
""")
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
