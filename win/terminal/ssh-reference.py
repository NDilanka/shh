"""Use the stock client in an owned fresh console against a one-process pinned peer."""

import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
import re
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import time

from check import Point, Screen, flags, handle, kernel, keyboard, mode_readback, report_window_visibility, screen_buffer


def expect_screen(out, tag, process):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and process.poll() is None:
        info, char, count = Screen(), w.WCHAR(), w.DWORD()
        assert kernel.GetConsoleScreenBufferInfo(handle(out), ctypes.byref(info))
        origin = info.viewport
        point = Point(origin.left, origin.top)
        assert kernel.ReadConsoleOutputCharacterW(handle(out), ctypes.byref(char), 1, point, ctypes.byref(count))
        if count.value == 1 and char.value == tag:
            return
        time.sleep(0.01)
    if process.poll() is not None:
        raise AssertionError(f"stock SSH exited with {process.returncode} before rendering phase {tag}")
    raise AssertionError("stock SSH did not render the test phase")


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def console(peer):
    with TemporaryDirectory() as scratch, open("CONIN$", "r+b", buffering=0) as source, screen_buffer() as out:
        def state():
            return flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP()

        before = state()
        assert kernel.FlushConsoleInputBuffer(handle(source))
        report_window_visibility()
        mode_readback(source, out, "before stock SSH")
        with sp.Popen([peer], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE,
                      creationflags=sp.CREATE_NO_WINDOW) as test_peer:
            log = Path(scratch) / "debug.log"
            try:
                # The public pin travels over this private pipe and only the client's environment.
                value = test_peer.stdout.readline(4096).strip().decode("ascii")
                port, pub = value.split(" ", 1)
                assert 1 <= int(port) <= 65535
                assert re.fullmatch(r"ecdsa-sha2-nistp256 [A-Za-z0-9+/=]+", pub)
                env = {k: v for k, v in os.environ.items() if k.upper() in {
                    "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATHEXT", "PROGRAMDATA",
                }}
                env.update(HOME=scratch, USERPROFILE=scratch, APPDATA=scratch, LOCALAPPDATA=scratch)
                env["SHH_REFERENCE_PIN"] = "shh-fixture " + pub
                read_pin = sp.list2cmdline([sys.executable, str(Path(__file__).resolve()), "--pin"])
                stock = Path(env["WINDIR"]) / "System32" / "OpenSSH" / "ssh.exe"
                args = [
                    "-tt", "-F", "none", "-p", port, "-l", "fixture",
                    "-o", "HostKeyAlias=shh-fixture", "-o", "HostKeyAlgorithms=ecdsa-sha2-nistp256",
                    "-o", "StrictHostKeyChecking=yes", "-o", "CheckHostIP=no",
                    "-o", "UserKnownHostsFile=none", "-o", "GlobalKnownHostsFile=none",
                    "-o", f"KnownHostsCommand={read_pin}", "-o", "UpdateHostKeys=no",
                    "-o", "IdentityAgent=none", "-o", "IdentityFile=none", "-o", "BatchMode=yes",
                    "-o", "PreferredAuthentications=none", "-o", "ConnectTimeout=5", "127.0.0.1",
                ]
                config = sp.run([stock, "-G", *args], env=env, cwd=scratch, capture_output=True, timeout=5)
                if config.returncode:
                    problem = config.stderr.decode("utf-8", "replace")
                    kinds = [m for m in ("Bad configuration option", "garbage at end of line",
                                         "unsupported option", "No user exists", "Failed to get") if m in problem]
                    raise AssertionError(f"stock SSH config exits {config.returncode}: {kinds}, {len(problem)} stderr bytes")
                assert b"stricthostkeychecking true" in config.stdout, "host-key verification not enforced"
                with sp.Popen([stock, "-v", "-E", log, *args], stdin=source, stdout=out,
                              stderr=sp.PIPE, env=env, cwd=scratch) as ssh:
                    try:
                        for phase, on in enumerate((False, True, False, True)):
                            expect_screen(out, str(phase), ssh)
                            keyboard(source, "\x1b[I\x1b[200~one\r\ntwo\r\n\x1b[201~!" if on else "one\r\ntwo\r\n\x1b[I!")
                        assert ssh.wait(timeout=10) == 0, ssh.returncode
                    finally:
                        stop(ssh)
                assert test_peer.wait(timeout=5) == 0, test_peer.stderr.read().decode("utf-8", "replace")
                print(test_peer.stdout.read().decode("ascii"), end="")
                assert state() == before, "stock SSH did not restore the original console"
                mode_readback(source, out, "after stock SSH")
            except BaseException:
                stop(test_peer)
                print(test_peer.stdout.read().decode("ascii", "replace"), end="")
                peer_error = test_peer.stderr.read().decode("ascii", "replace").strip()
                if re.fullmatch(r"phase \d+: focus state \d+, expected paste reply (true|false), focus report (true|false)", peer_error):
                    print(peer_error, file=sys.stderr)
                else:
                    print("peer reported an error:", bool(peer_error), file=sys.stderr)
                if log.exists():
                    # Preserve stage diagnostics without runner paths, usernames, versions or the pin.
                    debug = log.read_text(encoding="utf-8", errors="replace")
                    for marker in ("Connecting to", "Connection established", "KnownHostsCommand",
                                   "Host key verification failed", "Authenticated to", "Requesting PTY"):
                        print(f"{marker}: {marker in debug}", file=sys.stderr)
                raise
            finally:
                stop(test_peer)


if __name__ == "__main__":
    if sys.argv[1:] == ["--pin"]:
        print(os.environ["SHH_REFERENCE_PIN"])
    elif len(sys.argv) == 3 and sys.argv[1] == "--console":
        console(sys.argv[2])
    else:
        peer = Path(sys.argv[1]).resolve(strict=True)
        result = sp.run([sys.executable, __file__, "--console", peer],
                        creationflags=sp.CREATE_NEW_CONSOLE, capture_output=True, timeout=60)
        print(result.stdout.decode("utf-8", "replace"), end="", flush=True)
        assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
