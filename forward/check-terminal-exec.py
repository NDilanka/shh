"""Track real command PTYs over authenticated fixture QUIC in private namespaces."""

import array
import fcntl
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import termios
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "term" / "tests"))
from managed import bind

exe = Path(sys.argv[1]).resolve(strict=True)
assert os.getpid() == 1 and os.getuid() != 0
assert all(name == "lo" for _, name in socket.if_nameindex())


with tempfile.TemporaryDirectory(dir=exe.parent) as tmp:
    root = Path(tmp)
    passwd = root / "passwd"
    passwd.write_text(f"fixture:x:{os.getuid()}:{os.getgid()}:fixture:{root}:/bin/sh\n")
    bind(passwd, "/etc/passwd")
    store = root / "store"
    store.mkdir(mode=0o700)
    fixture_device = "a" * 64
    env = dict(PATH=os.environ["PATH"], HOME=str(root), LANG="C.UTF-8",
               SHH_TEST_TERMINAL_STORE=str(store), TMPDIR=str(root))

    def settings(request, **changes):
        return dict(env, SHH_TEST_TERMINAL_ID=f"{request:032x}", SHH_TEST_TERMINAL_REPORT="1", **changes)

    def invoke(request, cmd, expected, executable=exe, **changes):
        result = sp.run([executable, "-tt", "fixture", cmd], input=b"", env=settings(request, **changes),
                        cwd=root, capture_output=True, timeout=12)
        assert result.returncode == expected, (cmd, result.returncode, result.stdout, result.stderr)
        receipt = json.loads(next(line for line in result.stderr.splitlines() if line.startswith(b'{"id"')))
        return receipt, result

    def query(request, expected):
        for _ in range(2):
            result = sp.run([exe, "status", f"{request:032x}"], env=env, cwd=root,
                            stdin=sp.DEVNULL, capture_output=True, check=True, timeout=12)
            answer = json.loads(result.stdout)
            assert answer == expected, (answer, expected)

    def wait_until(predicate):
        deadline = time.monotonic() + 8
        while not predicate():
            assert time.monotonic() < deadline, "terminal fixture did not reach expected state"
            time.sleep(.01)

    def blocked_output(request, action):
        marker = root / f"flood-{request}"
        command = f"echo $$ >> {marker}; exec yes blocked-output"
        read_fd, write_fd = os.pipe()
        display_read, display_write = os.pipe()
        try:
            assert fcntl.fcntl(display_write, fcntl.F_SETPIPE_SZ, 4096) == 4096
            display_poll = select.poll()
            display_poll.register(display_write, select.POLLOUT)
            signal_key = {"cancel": "SHH_TEST_TERMINAL_CANCEL_FD",
                          "disconnect": "SHH_TEST_TERMINAL_CUT_FD"}.get(action)
            overrides = {signal_key: str(read_fd)} if signal_key else {}
            with sp.Popen([exe, "-tt", "fixture", command], env=settings(request, **overrides),
                          cwd=root, stdin=sp.DEVNULL, stdout=display_write, stderr=sp.PIPE,
                          pass_fds=(read_fd,) if signal_key else ()) as process:
                try:
                    queued = array.array("i", [0])
                    def full():
                        fcntl.ioctl(display_read, termios.FIONREAD, queued, True)
                        # A one-page pipe can lose POLLOUT before all bytes are used.
                        return marker.exists() and queued[0] > 0 and not display_poll.poll(0)
                    wait_until(full)
                    os.close(display_write)
                    display_write = -1
                    child = Path("/proc", marker.read_text().strip())
                    assert child.exists()
                    if signal_key:
                        os.write(write_fd, b"c")
                    else:
                        os.close(display_read)
                        display_read = -1
                    # In the signal cases leave the display pipe unread until cleanup completes.
                    wait_until(lambda: not child.exists())
                    if signal_key:
                        def drained():
                            if select.select([display_read], [], [], .01)[0]:
                                return not os.read(display_read, 4096)
                            return False
                        wait_until(drained)
                    process.wait(timeout=10)
                    stderr = process.stderr.read()
                    assert process.returncode == 255 and b"fixture stopped=true" in stderr, stderr
                    if action == "disconnect":
                        assert b"fixture client bridge closed" in stderr
                    assert len(marker.read_text().splitlines()) == 1
                    result = {"id": f"{request:032x}", "state": "unknown"}
                    assert json.dumps(result, separators=(",", ":")).encode() in stderr
                    query(request, result)
                    print(f"QUIC terminal: {action} with no display POLLOUT"
                          f" ({queued[0]} bytes queued) reaped the child and recorded Unknown")
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
        finally:
            if display_read >= 0:
                os.close(display_read)
            if display_write >= 0:
                os.close(display_write)
            os.close(read_fd)
            os.close(write_fd)

    for cmd, expected, output in [("printf 'tool\\n'; exit 17", 17, b"tool\r\n"),
                                  ("kill -TERM $$", 143, b"")]:
        one_shot = sp.run([exe, "-tt", "fixture", cmd], input=b"", cwd=root,
                          env=dict(env, SHH_TEST_TERMINAL_REPORT="1"), capture_output=True, timeout=12)
        assert one_shot.returncode == expected and one_shot.stdout == output, one_shot.stderr
        assert one_shot.stderr == b"fixture stopped=true\n" and not list(store.iterdir()), one_shot.stderr
        assert not list((root / "store-runs").iterdir())
    print("QUIC tool PTY: exact exit and signal, no result claim or leftover launch")

    typed, result = invoke(1, "stty size; printf 'out\\n'; printf 'err\\n' >&2; exit 255", 255)
    assert typed == {"id": f"{1:032x}", "state": "exit", "code": 255}
    assert result.stdout == b"24 80\r\nout\r\nerr\r\n" and b"fixture stopped=true" in result.stderr
    query(1, typed)
    typed, result = invoke(2, "kill -TERM $$", 143)
    assert typed == {"id": f"{2:032x}", "state": "signal", "signal": 15}
    assert b"fixture stopped=true" in result.stderr
    query(2, typed)
    print("QUIC terminal: merged CRLF output, default size, exit 255 and signal 15 persisted")

    fallback = sp.run([exe, "-t", "fixture", "test ! -t 0 && printf 'pipe\\n'"], env=settings(6),
                      input=b"", cwd=root, capture_output=True, check=True, timeout=12)
    assert fallback.stdout == b"pipe\n" and b"input is not a terminal; using ordinary exec" in fallback.stderr
    assert not (store / f"{fixture_device}.1.{6:032x}").exists()

    marker = root / "denied"
    command = f"printf once >> {shlex.quote(str(marker))}"
    for variant, state in [("disabled", "not_started"), ("exec", "refused"), ("terminal", "refused")]:
        typed, result = invoke(3, command, 255, SHH_TEST_TERMINAL_RIGHTS=variant)
        assert typed["state"] == state and not marker.exists() and not (store / f"{fixture_device}.1.{3:032x}").exists()
        if variant == "disabled":
            assert b"this attempt did not start" in result.stderr
    isolated = root / "without-worker"
    isolated.mkdir()
    copied = isolated / exe.name
    shutil.copy2(exe, copied)
    typed, result = invoke(3, command, 255, executable=copied)
    assert typed["state"] == "not_started" and b"this attempt did not start" in result.stderr
    assert not marker.exists() and not (store / f"{fixture_device}.1.{3:032x}").exists()
    typed, _ = invoke(3, command, 0)
    assert marker.read_bytes() == b"once"
    query(3, typed)
    print("QUIC terminal: disabled runner, missing worker and either missing right left the same ID reusable")

    marker = root / "cancelled-before-claim"
    command = f"printf once >> {shlex.quote(str(marker))}"
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, b"c")
        cancelled = sp.run([exe, "-tt", "fixture", command], input=b"", cwd=root,
                           env=settings(10, SHH_TEST_TERMINAL_CANCEL_FD=str(read_fd)),
                           pass_fds=(read_fd,), capture_output=True, timeout=12)
        assert cancelled.returncode == 255 and b'"state":"refused"' in cancelled.stderr
        assert b"fixture stopped=" not in cancelled.stderr and not marker.exists()
        assert not (store / f"{fixture_device}.1.{10:032x}").exists()
    finally:
        os.close(read_fd)
        os.close(write_fd)
    typed, _ = invoke(10, command, 0)
    assert marker.read_bytes() == b"once"
    query(10, typed)
    print("QUIC terminal: cancellation already readable before admission refused without a claim")

    marker = root / "count"
    gate = root / "gate"
    command = f"printf once >> {marker}; printf 'begin\\n'; while [ ! -e {gate} ]; do sleep .02; done; exit 17"
    with sp.Popen([exe, "-tt", "fixture", command], env=settings(4), cwd=root,
                  stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE) as first:
        try:
            assert select.select([first.stdout], [], [], 7)[0]
            assert first.stdout.readline() == b"begin\r\n"
            typed, repeated = invoke(4, command, 255)
            assert typed["state"] == "running" and not repeated.stdout and b"fixture stopped=" not in repeated.stderr
            gate.touch()
            assert first.wait(timeout=10) == 17
            assert b"fixture stopped=true" in first.stderr.read()
        finally:
            if first.poll() is None:
                gate.touch()
                first.terminate()
    typed, repeated = invoke(4, command, 17)
    assert typed["state"] == "exit" and typed["code"] == 17 and not repeated.stdout
    assert b"fixture stopped=" not in repeated.stderr and marker.read_bytes() == b"once"
    query(4, typed)
    print("QUIC terminal: duplicate returned running/exit only, no attachment and one launch")

    typed, result = invoke(5, "echo $$ > childpid; echo begun; exec sleep 20", 255,
                           SHH_TEST_TERMINAL_DROP="1")
    assert typed["state"] == "unknown" and b"fixture stopped=true" in result.stderr
    query(5, typed)
    child = int((root / "childpid").read_text())
    assert not Path(f"/proc/{child}").exists()
    print("QUIC terminal: lost attachment recorded Unknown; worker independently confirmed and reaped child")
    blocked_output(7, "cancel")
    blocked_output(8, "disconnect")
    blocked_output(9, "closed output reader")

    config = root / "ansible.cfg"
    inventory = root / "hosts"
    inventory.write_text("fixture ansible_python_interpreter=/usr/bin/python3\n")
    proof = root / "proof"
    config.write_text(f"""[defaults]
inventory = {inventory}
remote_tmp = {root}/remote
[ssh_connection]
ssh_executable = {exe}
transfer_method = piped
""")
    play = root / "play.yml"
    play.write_text(f"""- hosts: fixture
  gather_facts: false
  tasks:
    - name: Change the disposable file once
      ansible.builtin.lineinfile:
        path: {proof}
        line: disposable
        create: true
        mode: '0600'
""")
    profile = dict(env, ANSIBLE_CONFIG=str(config))
    blocked = sp.run(["ansible", "fixture", "-vvvv", "-m", "raw", "-a", f"touch {proof}"],
                     env=profile, cwd=root, stdin=sp.DEVNULL, capture_output=True, timeout=30)
    assert blocked.returncode == 4 and b"cannot honor -o ConnectTimeout" in blocked.stdout and not proof.exists()
    profile["ANSIBLE_TIMEOUT"] = "0"
    for expected in [b"changed=1", b"changed=0"]:
        p = sp.run(["ansible-playbook", "-vvvv", str(play)], env=profile, cwd=root,
                   stdin=sp.DEVNULL, capture_output=True, timeout=50)
        assert p.returncode == 0, (p.returncode, p.stdout[-5000:], p.stderr[-3000:])
        assert b"-tt fixture " in p.stdout and expected in p.stdout
        assert proof.read_bytes() == b"disposable\n"
    print("Ansible Core: default -tt unchanged, piped transfer, changed=1 then changed=0; fixture timeout=0 only")
