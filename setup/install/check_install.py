#!/usr/bin/env python3
"""Verify the real installer with checksum fixtures, a disposable UID and private loopback."""

import errno
import fcntl
import hashlib
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import termios
import time


installer, programs, root, preload = map(Path, sys.argv[1:5])
candidate_client = Path(sys.argv[5]) if len(sys.argv) > 5 else None
import_client = Path(sys.argv[6]) if len(sys.argv) > 6 else None
assert os.geteuid() == 28970
assert [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]
os.umask(0o077)
home = root / "home"
home.mkdir()
ssh = home / ".ssh"
ssh.mkdir()
(ssh / "config").write_text("Host lab imported\n    HostName 127.0.0.1\n")
(ssh / "id_fixture").write_bytes(b"synthetic identity placeholder")
(ssh / "known_hosts").write_bytes(b"synthetic known hosts")
shadow = root / "shadow"
shadow.mkdir()
bin_dir = home / ".local/bin"
bin_dir.mkdir(parents=True)
shim = bin_dir / "shh"
install_root = home / ".shh-install"
versions = install_root / "versions"
current = install_root / "current"
names = ("shh", "shhd", "shh-term-worker")


def directory_hashes(directory):
    return {
        str(p.relative_to(directory)): (stat.S_IMODE(p.stat().st_mode), p.stat().st_uid,
                                       hashlib.sha256(p.read_bytes()).hexdigest())
        for p in directory.rglob("*") if p.is_file()
    }


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bundle(name, suffix=b""):
    path = root / name
    path.mkdir()
    for item in names:
        shutil.copyfile(programs / item, path / item)
        if suffix:
            with (path / item).open("ab") as out:
                out.write(suffix)
    (path / "SHA256SUMS").write_text("".join(f"{digest(path / item)}  {item}\n" for item in names))
    return path


first = bundle("first")
second = bundle("second", b"\nsynthetic release two\n")
bad = bundle("bad")
(bad / "shh-term-worker").write_bytes(b"damaged executable")
ssh_before = directory_hashes(ssh)


def env(*, shadow_first=False, **extra):
    prefix = f"{shadow}:" if shadow_first else ""
    return {"HOME": str(home), "PATH": f"{prefix}{bin_dir}:/usr/bin:/bin", "SHELL": "/bin/sh", **extra}


def run(*args, expected=0, shadow_first=False, data=None, program=installer):
    r = subprocess.run([str(program), *map(str, args)], input=data, capture_output=True,
                       env=env(shadow_first=shadow_first), timeout=15)
    if r.returncode != expected:
        raise AssertionError((str(program), args, r.returncode, r.stdout, r.stderr))
    return r


def exact_generation(expected):
    path = current.resolve(strict=True)
    assert path.parent == versions and path.name == digest(expected / "SHA256SUMS")
    assert shim.readlink() == current / "shh"
    assert set(p.name for p in path.iterdir()) == {*names, "SHA256SUMS"}
    for item in names:
        assert digest(path / item) == digest(expected / item)
        assert stat.S_IMODE((path / item).stat().st_mode) == 0o500
    return path


def pause_at_checkpoint(mode, *args):
    proc = subprocess.Popen([str(installer), *map(str, args)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env(LD_PRELOAD=str(preload), SHH_TEST_ACTIVATION=mode))
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            pid, status = os.waitpid(proc.pid, os.WNOHANG | os.WUNTRACED)
            if pid:
                if not os.WIFSTOPPED(status):
                    proc.returncode = os.waitstatus_to_exitcode(status)
                    raise AssertionError(("installer exited before checkpoint", proc.communicate()))
                assert os.WSTOPSIG(status) == signal.SIGSTOP
                proc.kill()
                assert proc.wait(timeout=5) == -signal.SIGKILL
                return
            time.sleep(.01)
        raise AssertionError("no activation checkpoint")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)


foreign = shadow / "shh"
foreign.write_bytes(b"foreign program\n")
foreign.chmod(0o700)
fingerprint = digest(foreign)
assert b"not overwritten" in run("install", first, expected=255, shadow_first=True).stderr
assert digest(foreign) == fingerprint and not install_root.exists() and not shim.exists()
foreign_target = shadow / "foreign-program"
foreign.rename(foreign_target)
foreign.symlink_to(foreign_target)
assert b"not overwritten" in run("install", first, expected=255, shadow_first=True).stderr
assert foreign.readlink() == foreign_target and digest(foreign_target) == fingerprint
assert not install_root.exists() and not shim.exists()
foreign.unlink()
foreign_target.rename(foreign)
shim.symlink_to(foreign)
assert b"not overwritten" in run("install", first, expected=255).stderr
assert shim.is_symlink() and digest(foreign) == fingerprint
shim.unlink()

os.umask(0o022)
assert b"invalid local bundle" in run("install", root / "missing", expected=255).stderr
assert not install_root.exists()
pause_at_checkpoint("before-init", "install", first)
assert not install_root.exists() and not shim.exists()
pause_at_checkpoint("after-init", "install", first)
assert (install_root / "format").is_file() and not current.exists() and not shim.exists()
assert b"hashes" in run("install", bad, expected=255).stderr
assert not current.exists() and not shim.exists()
assert not list(versions.iterdir())
pause_at_checkpoint("after", "install", first)
assert current.resolve(strict=True).name == digest(first / "SHA256SUMS") and not shim.is_symlink()
assert b"same bundle" in run("install", second, expected=255).stderr
assert current.resolve(strict=True).name == digest(first / "SHA256SUMS") and not shim.is_symlink()
assert b"not been reviewed for security" in run("install", first).stderr
before = exact_generation(first)
assert b"Secure Human Handshake" in run("--help", program=shim).stdout
assert b"match" in run("verify").stdout
unrecognized_program = before / "unknown-file"
unrecognized_program.write_bytes(b"not part of the installed generation")
assert b"unrecognized file" in run("verify", expected=255).stderr
unrecognized_program.unlink()

assert b"hashes" in run("update", bad, expected=255).stderr
assert exact_generation(first) == before
for checkpoint in ("after-first-program", "after-generation", "before"):
    pause_at_checkpoint(checkpoint, "update", second)
    assert exact_generation(first) == before
    assert b"match" in run("verify").stdout
    assert b"Secure Human Handshake" in run("--help", program=shim).stdout
pause_at_checkpoint("after", "update", second)
assert exact_generation(second) != before and before.exists()
assert b"match" in run("verify").stdout
assert b"Secure Human Handshake" in run("--help", program=shim).stdout
assert b"cannot rule out commands still running after a host crash" in run("update", second).stderr
exact_generation(second)

with (home / "daemon.log").open("w+b") as output:
    daemon = subprocess.Popen([str(current / "shhd"), "--listen", "127.0.0.1:0"],
                              stdout=output, stderr=output, env=env())
    try:
        for _ in range(120):
            assert daemon.poll() is None
            if re.search(rb"127\.0\.0\.1:\d+", os.pread(output.fileno(), 4096, 0)):
                break
            time.sleep(.025)
        else:
            raise AssertionError("no loopback host")
        code = run("invite", "--allow", "exec", program=current / "shhd").stdout
        run("pair", "lab", data=code, program=shim)
        assert run("lab", "--", "/bin/sh", "-c", "printf exact-install-marker", program=shim).stdout == b"exact-install-marker"
        assert run("lab", "--", "/usr/bin/id", "-u", program=shim).stdout.strip() == b"28970"
        if candidate_client is not None:
            frozen_alias = home / ".shh/alias-lab.cbor"
            original = frozen_alias.read_bytes()
            assert original.startswith(b"\x86\x01\x63lab")
            for reader in (shim, candidate_client):
                assert run("lab", "--", "/bin/sh", "-c", "printf reader-control", program=reader).stdout == b"reader-control"
            for bad_record in (b"\x86\x02" + original[2:], original[:-1]):
                frozen_alias.write_bytes(bad_record)
                for reader in (shim, candidate_client):
                    denied = run("lab", "--", "/bin/sh", "-c", "printf unexpected", program=reader, expected=255)
                    assert not denied.stdout
            frozen_alias.write_bytes(original)
            code = run("invite", "--allow", "exec", program=current / "shhd").stdout
            run("pair", "comparison", data=code, program=candidate_client)
            assert run("comparison", "--", "/bin/sh", "-c", "printf writer-control", program=shim).stdout == b"writer-control"
            (home / ".shh/alias-comparison.cbor").unlink()
            print("The frozen and shared readers agreed on accepted, newer and truncated records; the frozen client read the shared writer's record.")
        if import_client is not None:
            run("import", "imported", program=import_client)
            code = run("invite", "--allow", "exec", program=current / "shhd").stdout
            run("pair", "imported", "--confirm-address", "127.0.0.1", data=code, program=import_client)
            assert run("imported", "--", "/bin/sh", "-c", "printf import-control",
                       program=shim).stdout == b"import-control"
            assert (home / ".shh/alias-imported.cbor").read_bytes().startswith(b"\x86\x01\x68imported")
        assert b"SHH is running" in run("update", first, expected=255).stderr
        assert b"SHH is running" in run("remove", expected=255).stderr
        exact_generation(second)
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)

state = home / ".shhd"
pending = state / "sessions/unknown-fixture"
pending.write_text("a worker that cannot be confirmed gone")
assert b"terminal workers" in run("update", first, expected=255).stderr
assert b"terminal workers" in run("remove", expected=255).stderr
exact_generation(second)
pending.unlink()

os.umask(0o077)
client_state = home / ".shh"
client_pairings = directory_hashes(client_state)
server_pairings = directory_hashes(state)
assert client_pairings and server_pairings["host.json"][0] == 0o600
assert b"confirm removing pairings" in run("remove", "--forget-pairings", expected=255).stderr
exact_generation(second)
unrelated_version = versions / ("f" * 64)
shutil.copytree(before, unrelated_version)
assert b"unrecognized file" in run("remove", expected=255).stderr
assert directory_hashes(unrelated_version) == directory_hashes(before)
assert exact_generation(second) != before
for leaf in unrelated_version.iterdir():
    leaf.unlink()
unrelated_version.rmdir()
foreign_switch = install_root / (".current-" + "f" * 32)
foreign_switch.symlink_to("versions/" + "f" * 64)
assert b"unrecognized file" in run("remove", expected=255).stderr
assert foreign_switch.readlink() == Path("versions") / ("f" * 64)
assert exact_generation(second) != before
foreign_switch.unlink()
foreign_switch.symlink_to(current.readlink())
assert b"cannot be shown to belong" in run("remove", expected=255).stderr
assert foreign_switch.readlink() == current.readlink()
foreign_switch.unlink()
unrelated_stage = versions / (".stage-" + "f" * 32)
unrelated_stage.mkdir()
shutil.copy2(before / "shh", unrelated_stage / "shh")
foreign_stage_files = directory_hashes(unrelated_stage)
assert b"cannot be shown to belong" in run("remove", expected=255).stderr
assert directory_hashes(unrelated_stage) == foreign_stage_files
(unrelated_stage / "shh").unlink()
unrelated_stage.rmdir()
previous_program = before / "shh"
previous_program.chmod(0o700)
previous_program.write_bytes(b"damaged retained program")
previous_program.chmod(0o500)
pause_at_checkpoint("after-remove-file", "remove")
assert not shim.is_symlink() and not current.is_symlink()
removed = run("remove")
assert b"Pairings and SSH did not change" in removed.stdout
assert b"cannot rule out commands still running after a host crash" in removed.stderr
assert b"Uninstalling does not stop those commands" in removed.stderr
assert not shim.is_symlink() and not current.is_symlink() and not list(versions.iterdir())
assert not list(install_root.glob(".current-*"))
assert directory_hashes(home / ".shh") == client_pairings
assert directory_hashes(state) == server_pairings
assert directory_hashes(ssh) == ssh_before

run("install", first)


def confirm_forget():
    master, slave = pty.openpty()

    def tty():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen([str(installer), "remove", "--forget-pairings"], env=env(),
                            stdin=slave, stdout=slave, stderr=slave, preexec_fn=tty)
    os.close(slave)
    transcript = bytearray()
    try:
        deadline = time.monotonic() + 5
        while b"Type forget to continue: " not in transcript and time.monotonic() < deadline:
            if select.select([master], [], [], max(0, deadline - time.monotonic()))[0]:
                transcript.extend(os.read(master, 8192))
        assert b"Type forget to continue: " in transcript
        assert b"does not revoke devices on another machine" in transcript and b"erase backups" in transcript
        assert b"Uninstalling does not stop those commands" in transcript
        os.write(master, b"forget\n")
        status = proc.wait(timeout=5)
        while select.select([master], [], [], 0)[0]:
            try:
                transcript.extend(os.read(master, 8192))
            except OSError as e:
                if e.errno != errno.EIO:
                    raise
                break
        return status, bytes(transcript)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        os.close(master)


foreign_pairing_note = client_state / "pair-lab.json"
foreign_pairing_note.write_bytes(b"unrecognized pairing record")
client_before_refusal = directory_hashes(client_state)
status, transcript = confirm_forget()
assert status == 255 and b"could not verify files" in transcript, transcript
assert directory_hashes(client_state) == client_before_refusal
assert directory_hashes(state) == server_pairings
exact_generation(first)
foreign_pairing_note.unlink()
unrecognized_install_file = current.resolve(strict=True) / "unexpected-program-data"
unrecognized_install_file.write_bytes(b"not owned by the installer")
before_unexpected = directory_hashes(current.resolve(strict=True))
status, transcript = confirm_forget()
assert status == 255 and b"cannot be shown to belong" in transcript and b"Nothing was deleted" in transcript
assert directory_hashes(current.resolve(strict=True)) == before_unexpected
assert directory_hashes(state) == server_pairings and directory_hashes(client_state) == client_pairings
unrecognized_install_file.unlink()
saved_alias = client_state / "alias-lab.cbor"
legacy_alias = saved_alias.read_bytes()
assert legacy_alias.startswith(b"\x86\x01\x63lab")
new_version = b"\x86\x02" + legacy_alias[2:]
bad_alias = client_state / "alias-bad.cbor"


def refuse_unreadable_alias(path, payload):
    path.write_bytes(payload)
    before_refusal = directory_hashes(client_state)
    status, transcript = confirm_forget()
    assert status == 255 and path.name.encode() in transcript and b"Nothing was deleted" in transcript, transcript
    assert directory_hashes(client_state) == before_refusal
    assert directory_hashes(state) == server_pairings
    exact_generation(first)


refuse_unreadable_alias(saved_alias, new_version)
refuse_unreadable_alias(saved_alias, legacy_alias[:-1])
saved_alias.write_bytes(legacy_alias)
refuse_unreadable_alias(bad_alias, b"\x86\x02\x63bad" + legacy_alias[6:])
if import_client is not None:
    assert directory_hashes(client_state)["alias-imported.cbor"] == client_pairings["alias-imported.cbor"]
    print("A real imported and paired alias survived mixed-version forget refusal; SSH files stayed unchanged.")
bad_alias.unlink()
host_registry = state / "host.json"
legacy_registry = host_registry.read_bytes()
host_registry.write_bytes(b"[2,{}]")
newer_pairings = directory_hashes(state)
status, transcript = confirm_forget()
assert status == 255 and b".shhd/host.json" in transcript and b"Nothing was deleted" in transcript, transcript
assert directory_hashes(state) == newer_pairings and directory_hashes(client_state) == client_pairings
exact_generation(first)

epoch = home / ".shhd.epoch"
epoch.write_bytes(b'{"number":1,"policy_id":"synthetic"}')
host_registry.write_bytes(legacy_registry)
status, transcript = confirm_forget()
assert status == 255 and b".shhd.epoch" in transcript and b"Nothing was deleted" in transcript, transcript
assert directory_hashes(state) == server_pairings and directory_hashes(client_state) == client_pairings
exact_generation(first)

host_registry.write_bytes(b"[2,{}]")
epoch_hash = digest(epoch)
run("remove")
assert directory_hashes(state) == newer_pairings and directory_hashes(client_state) == client_pairings
assert digest(epoch) == epoch_hash
run("install", first)
host_registry.write_bytes(legacy_registry)
epoch.unlink()
status, transcript = confirm_forget()
assert status == 0 and b"Removed the programs and local pairing records" in transcript, transcript
assert not shim.is_symlink() and not current.is_symlink()
assert not (state / "host.json").exists() and (state / "shhd.lock").is_file()
assert not list((home / ".shh").glob("alias-*.cbor"))
assert directory_hashes(ssh) == ssh_before and digest(foreign) == fingerprint
print("PATH and target collisions, checksum failure, and interrupted install, update and removal passed.")
print("Offline update and removal warned about work left after a host crash; removal said it does not stop that work.")
print("The running host and unknown worker blocked removal; real pairing and marker worked from the installed programs.")
print(f"Default removal kept pairings, unknown records blocked forgetting, and confirmed forgetting removed supported records. All {len(ssh_before)} SSH files stayed unchanged.")
print("Newer, truncated, and mixed client records and unexpected install entries were kept without any deletions.")
