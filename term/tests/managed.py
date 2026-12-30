"""Private runit restart probe. Launch only inside the namespaces in the README."""

import contextlib
import ctypes
import os
from pathlib import Path
import shlex
import subprocess as sp
import sys
import tempfile
import time

from terminal import Terminal


def bind(private, dest):
    lib = ctypes.CDLL(None, use_errno=True)
    if lib.mount(os.fsencode(private), os.fsencode(dest), None, 4096, None):
        raise OSError(ctypes.get_errno(), dest)


def managed(exe, home):
    passwd = home / "passwd"
    passwd.write_text(f"fixture:x:{os.getuid()}:{os.getgid()}:fixture:{home}:/bin/bash\n")
    (home / ".bash_profile").write_text("export PS1='test> '\n")
    profile = home / "profile"
    profile.write_text(":\n")
    bind(passwd, "/etc/passwd")
    bind(profile, "/etc/profile")

    run = home / "run"
    launch = shlex.join([str(exe), "overlap", str(home)])
    run.write_text(f"#!/bin/sh\nif [ ! -S socket ]; then {launch} > worker.pid || exit 1; fi\nexec /bin/sleep 120\n")
    run.chmod(0o700)

    def svc(action):
        sp.run(["sv", action, home], check=True, timeout=5)

    manager = sp.Popen(["runsv", home])
    try:
        for _ in range(200):
            if (home / "socket").is_socket() and (home / "worker.pid").read_bytes().strip():
                break
            time.sleep(0.025)
        assert (home / "socket").is_socket()
        pid = int((home / "worker.pid").read_bytes())
        assert Path("/proc", str(pid), "exe").resolve() == exe.with_name("shh-term-worker")
        assert os.waitpid(pid, os.WNOHANG) == (0, 0)
        print("ok: concurrent command kept exit 23; exact worker PID returned to launcher")
        with contextlib.closing(Terminal([exe, "attach", home])) as t:
            t.until(b"test>")
            t.send(b"v=$$; echo $v > pid; echo 'run''ning'\r")
            t.until(b"running")
            first = (home / "pid").read_bytes().strip()
        svc("down")
        assert b"detached" in sp.check_output([exe, "list", home], timeout=3)
        svc("up")
        with contextlib.closing(Terminal([exe, "attach", home])) as t:
            t.until(b"running")
            t.send(b"echo check-$v-$$\r")
            t.until(b"check-" + first + b"-" + first)
            print("ok: runit down/up preserved detached worker PID and shell variable")
            shell = Path("/proc", first.decode(), "cgroup").read_text()
            print("same cgroup as manager:", shell == Path("/proc/self/cgroup").read_text())
            t.send(b"exit 17\r")
            assert t.proc.wait(timeout=4) == 17
        for _ in range(100):
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                break
            time.sleep(0.02)
        assert child == pid and os.waitstatus_to_exitcode(status) == 0
        sp.run([exe, "stopped", home], check=True, timeout=4)
        print("ok: worker exited after launcher restart; independent durable receipt")
    finally:
        if manager.poll() is None:
            svc("exit")
            manager.wait(timeout=4)


if __name__ == "__main__":
    if os.getpid() != 1 or os.getuid() == 0:
        raise RuntimeError("requires private user, mount and PID namespaces as an ordinary user")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=binary.parent) as tmp:
        managed(binary, Path(tmp))
