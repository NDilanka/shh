"""Verify the Windows wait against disposable consoles and loopback sockets."""
import ctypes
from ctypes import wintypes as w
import os
import re
import socket
import struct
import subprocess
import sys
import time
from contextlib import ExitStack

from check import Event, Screen, flags, handle, kernel, keyboard, probe_line, screen_buffer


kernel.CreateEventW.restype = w.HANDLE


def event(stack):
    raw = kernel.CreateEventW(None, True, False, None)
    if not raw:
        raise ctypes.WinError()
    stack.callback(kernel.CloseHandle, w.HANDLE(raw))
    os.set_handle_inheritable(raw, True)
    return raw


def signal(raw):
    if not kernel.SetEvent(w.HANDLE(raw)):
        raise ctypes.WinError()


def resize(screen):
    out = handle(screen)
    info, written = Screen(), w.DWORD()
    assert kernel.GetConsoleScreenBufferInfo(out, ctypes.byref(info))
    rows = info.viewport.bottom - info.viewport.top + 1
    cols = info.viewport.right - info.viewport.left + 1
    text = f"\x1b[8;{rows - 2};{cols}t"
    assert kernel.WriteConsoleW(out, text, len(text), ctypes.byref(written), None)
    assert written.value == len(text)
    checked = Screen()
    assert kernel.GetConsoleScreenBufferInfo(out, ctypes.byref(checked))
    assert checked.viewport.bottom - checked.viewport.top + 1 == rows - 2


def run(exe, case):
    with ExitStack() as stack:
        source = stack.enter_context(open("CONIN$", "r+b", buffering=0))
        out = stack.enter_context(screen_buffer())

        def state():
            return flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP()

        before = state()
        assert kernel.FlushConsoleInputBuffer(handle(source))
        if case.startswith("idle-"):
            with subprocess.Popen([exe, "idle-before" if case == "idle-before" else "idle"],
                                  stdin=source, stdout=out, stderr=subprocess.PIPE) as p:
                try:
                    if case == "idle-after":
                        assert probe_line(p, "idle wait") == b"waiting"
                        focus, written = Event(0x0010, 1, 0, 0, 0, "\0", 0), w.DWORD()
                        assert kernel.WriteConsoleInputW(handle(source), ctypes.byref(focus), 1, ctypes.byref(written))
                        assert written.value == 1
                    _, result = p.communicate(timeout=16)
                    assert p.returncode == 0, (case, p.returncode, result)
                finally:
                    if p.poll() is None:
                        p.kill()
                        p.wait(timeout=5)
            m = re.fullmatch(rb"idle wait returned (\d+) times, (\d+) before the 10-second deadline\r?\n", result)
            assert m, result
            returns, early = map(int, m.groups())
            if case == "idle-before":
                assert returns > 100 and early == returns - 1, (returns, early)
            else:
                assert (returns, early) == (1, 0), (returns, early)
            assert state() == before
            print(case, result.decode().strip())
            return

        go, cancel, extra = (event(stack) for _ in range(3))
        si = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [go, cancel, extra]})
        child = stack.enter_context(subprocess.Popen(
            [exe, case, str(go), str(cancel), str(extra)], stdin=source, stdout=out, stderr=subprocess.PIPE,
            startupinfo=si, close_fds=True))
        for h in (go, cancel, extra):
            os.set_handle_inheritable(h, False)
        try:
            udp = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            if case == "replace":
                for payload in (b"old", b"new"):
                    tag, port = probe_line(child, "replacement UDP port").split()
                    assert tag == b"udp"
                    udp.sendto(payload, ("127.0.0.1", int(port)))
            else:
                tag, tcp_port, udp_port = probe_line(child, "loopback ports").split()
                assert tag == b"ports"
                tcp = stack.enter_context(socket.create_connection(("127.0.0.1", int(tcp_port)), timeout=5))
                assert probe_line(child, "wait readiness") == b"ready"
                assert not flags(source) & 7
                assert kernel.GetConsoleCP() == kernel.GetConsoleOutputCP() == 65001
                if case == "both":
                    udp.sendto(b"udp", ("127.0.0.1", int(udp_port)))
                    keyboard(source, "x")
                if case == "cancel":
                    signal(cancel)
                    signal(extra)
                signal(go)
                if case in ("typing", "ctrl-c", "resize", "udp", "stream", "fin", "reset", "cancel-live"):
                    time.sleep(0.10)
                if case == "typing":
                    keyboard(source, "✓")
                elif case == "ctrl-c":
                    keyboard(source, "\x03")
                elif case == "resize":
                    resize(out)
                elif case == "udp":
                    udp.sendto(b"udp", ("127.0.0.1", int(udp_port)))
                elif case == "stream":
                    tcp.sendall(b"stream")
                elif case == "fin":
                    tcp.sendall(b"fin")
                    tcp.shutdown(socket.SHUT_WR)
                elif case == "reset":
                    tcp.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0))
                    tcp.close()
                elif case == "cancel-live":
                    signal(cancel)
                elif case == "blocking":
                    assert probe_line(child, "blocking-mode restoration") == b"restored"
                    time.sleep(0.10)
                    tcp.sendall(b"b")
            status = child.wait(timeout=9)
            assert status == 0, (case, status, child.stderr.read())
            assert state() == before, (case, state(), before)
            print(f"{case}: readiness, detachment and console restoration verified")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


if len(sys.argv) == 4 and sys.argv[1] == "--child":
    run(sys.argv[2], sys.argv[3])
elif len(sys.argv) == 4:
    probe, baseline, current = sys.argv[1:]
    cases = ["typing", "ctrl-c", "resize", "udp", "stream", "both", "writable", "fin",
             "reset", "replace", "cancel", "cancel-live", "timer", "invalid", "blocking"]
    failed = []
    for exe, case in [(probe, case) for case in cases] + [(baseline, "idle-before"), (current, "idle-after")]:
        try:
            p = subprocess.run([sys.executable, __file__, "--child", exe, case], timeout=25,
                               creationflags=subprocess.CREATE_NEW_CONSOLE, capture_output=True)
            if p.returncode:
                failed.append(case)
                print(case, p.stderr.decode(errors="replace").strip(), flush=True)
            else:
                print(p.stdout.decode().strip(), flush=True)
        except subprocess.TimeoutExpired:
            failed.append(case)
            print(f"{case}: private-console launcher timed out", flush=True)
    assert not failed, failed
else:
    raise SystemExit("usage: wait-check.py WAIT_PROBE OLD_IDLE_PROBE NEW_IDLE_PROBE")
