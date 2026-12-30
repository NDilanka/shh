"""Use the real CLI and signed echo partner in a fresh Windows console."""

import ctypes
from ctypes import wintypes as w
import io
import msvcrt
import os
from pathlib import Path
from queue import Queue
import subprocess as sp
import sys
from threading import Thread


class Point(ctypes.Structure):
    _fields_ = [("x", w.SHORT), ("y", w.SHORT)]


class Rect(ctypes.Structure):
    _fields_ = [("left", w.SHORT), ("top", w.SHORT), ("right", w.SHORT), ("bottom", w.SHORT)]


class Screen(ctypes.Structure):
    _fields_ = [("size", Point), ("cursor", Point), ("color", w.WORD),
                ("viewport", Rect), ("max_size", Point)]


class Key(ctypes.Structure):
    _fields_ = [("type", w.WORD), ("down", w.BOOL), ("repeat", w.WORD),
                ("key", w.WORD), ("scan", w.WORD), ("char", w.WCHAR), ("state", w.DWORD)]


kernel = ctypes.windll.kernel32
kernel.CreateFileW.restype = w.HANDLE
terminal = "fixture-console"


def handle(file):
    return w.HANDLE(msvcrt.get_osfhandle(file.fileno()))


def state(source, output):
    modes = w.DWORD(), w.DWORD()
    assert kernel.GetConsoleMode(handle(source), ctypes.byref(modes[0]))
    assert kernel.GetConsoleMode(handle(output), ctypes.byref(modes[1]))
    return tuple(m.value for m in modes) + (kernel.GetConsoleCP(), kernel.GetConsoleOutputCP())


def render_and_resize(output):
    h = handle(output)
    screen, count, cell, color = Screen(), w.DWORD(), w.WCHAR(), w.WORD()
    assert kernel.GetConsoleScreenBufferInfo(h, ctypes.byref(screen))
    v = screen.viewport
    origin = Point(v.left, v.top)
    assert kernel.ReadConsoleOutputCharacterW(h, ctypes.byref(cell), 1, origin, ctypes.byref(count))
    assert count.value == 1 and cell.value == "R"
    assert kernel.ReadConsoleOutputAttribute(h, ctypes.byref(color), 1, origin, ctypes.byref(count))
    assert count.value == 1 and color.value & 7 == 4
    rows = v.bottom - v.top - 1
    cols = v.right - v.left + 1
    resize = f"\x1b[8;{rows};{cols}t"
    assert kernel.WriteConsoleW(h, resize, len(resize), ctypes.byref(count), None)
    assert count.value == len(resize)
    assert kernel.GetConsoleScreenBufferInfo(h, ctypes.byref(screen))
    assert screen.viewport.bottom - screen.viewport.top + 1 == rows


def exercise(client, args, notices, source, output):
    before = state(source, output)
    assert kernel.FlushConsoleInputBuffer(handle(source))
    with sp.Popen([client, *args], stdin=source, stdout=output, stderr=sp.PIPE) as proc:
        try:
            assert notices.get(timeout=8).strip() == b"terminal painted"
            during = state(source, output)
            assert not during[0] & 7 and during[2:] == (65001, 65001)
            render_and_resize(output)
            assert notices.get(timeout=8).strip() == b"terminal resized"
            text = "a\x03\u2713"
            keys = (Key * len(text))(*(Key(1, True, 1, 0xE7, 0, char, 0) for char in text))
            count = w.DWORD()
            assert kernel.WriteConsoleInputW(handle(source), keys, len(keys), ctypes.byref(count))
            assert count.value == len(keys)
            assert proc.wait(timeout=8) == 17, proc.stderr.read().decode(errors="replace")
            assert state(source, output) == before
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def verify(client, peer):
    assert ctypes.sizeof(Key) == 20
    os.environ["SHH_BIND"] = "127.0.0.1"
    local = ctypes.create_unicode_buffer(260)
    assert ctypes.windll.shell32.SHGetFolderPathW(None, 28, None, 0, local) == 0
    root = Path(local.value) / "SHH"
    assert not os.path.lexists(root)
    notices = Queue()
    with sp.Popen([peer], stdout=sp.PIPE, stderr=sp.PIPE) as fixture:
        def read_notices():
            for line in fixture.stdout:
                notices.put(line)

        reader = Thread(target=read_notices, daemon=True)
        reader.start()
        try:
            invitation = notices.get(timeout=8)
            assert invitation.startswith(b"shh1:") and len(invitation) <= 10929
            paired = sp.run([client, "pair", "lab"], input=invitation, capture_output=True, timeout=8)
            assert paired.returncode == 0 and not paired.stdout
            del invitation
            refused = sp.run([client, "lab"], input=b"", capture_output=True, timeout=8)
            assert refused.returncode == 255 and b"cannot open a terminal" in refused.stderr
            out = kernel.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
            assert out != w.HANDLE(-1).value
            with open("CONIN$", "r+b", buffering=0) as source, \
                    io.FileIO(msvcrt.open_osfhandle(out, os.O_RDWR | os.O_BINARY), "r+") as output:
                exercise(client, ["lab"], notices, source, output)
                listed = sp.check_output([client, "list", "lab"], timeout=8)
                assert listed.strip() == f"{terminal}  detached  fixture".encode()
                exercise(client, ["attach", "lab", terminal], notices, source, output)
            assert fixture.poll() is None
            print("Paired terminal create, list and attach passed. Both rendered red, reported a two-row resize, "
                  "sent UTF-8 and Ctrl-C, returned 17 and restored console modes and code pages.", flush=True)
        finally:
            if fixture.poll() is None:
                fixture.terminate()
                fixture.wait(timeout=5)
            if root.exists() and not root.is_junction():
                (root / "alias-lab.dpapi").unlink(missing_ok=True)
                root.rmdir()


if __name__ == "__main__":
    client, peer = (Path(s).resolve(strict=True) for s in sys.argv[1:3])
    if len(sys.argv) == 3:
        result = sp.run([sys.executable, __file__, client, peer, "private-console"], timeout=50,
                        creationflags=sp.CREATE_NEW_CONSOLE, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        print(result.stdout.strip())
    else:
        verify(client, peer)
