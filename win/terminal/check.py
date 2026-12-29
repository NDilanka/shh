"""A fresh private console per mode; no keyboard, existing console or credentials."""
import ctypes
from ctypes import wintypes as w
import io
import msvcrt
import os
import subprocess
import sys


class Point(ctypes.Structure):
    _fields_ = [("x", w.SHORT), ("y", w.SHORT)]


class Rect(ctypes.Structure):
    _fields_ = [("left", w.SHORT), ("top", w.SHORT), ("right", w.SHORT), ("bottom", w.SHORT)]


class Screen(ctypes.Structure):
    _fields_ = [("size", Point), ("cursor", Point), ("color", w.WORD),
                ("viewport", Rect), ("max_size", Point)]


class Font(ctypes.Structure):
    _fields_ = [("index", w.DWORD), ("size", Point)]


class Cursor(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("visible", w.BOOL)]


class Event(ctypes.Structure):
    _fields_ = [("type", w.WORD), ("down", w.BOOL), ("repeat", w.WORD),
                ("key", w.WORD), ("scan", w.WORD), ("char", w.WCHAR), ("state", w.DWORD)]


kernel = ctypes.windll.kernel32
kernel.CreateFileW.restype = w.HANDLE
kernel.GetConsoleWindow.restype = w.HWND
kernel.GetConsoleFontSize.restype = Point


def screen_buffer():
    # Python's text-console wrapper refuses a readable CONOUT$ handle.
    h = kernel.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
    if h == w.HANDLE(-1).value:
        raise ctypes.WinError()
    return io.FileIO(msvcrt.open_osfhandle(h, os.O_RDWR | os.O_BINARY), "r+")


def handle(file):
    return w.HANDLE(msvcrt.get_osfhandle(file.fileno()))


def flags(file):
    value = w.DWORD()
    assert kernel.GetConsoleMode(handle(file), ctypes.byref(value))
    return value.value


def keyboard(file, text):
    events = (Event * len(text))()
    for i, char in enumerate(text):
        events[i] = Event(1, True, 1, 0xE7, 0, char, 0)
    count = w.DWORD()
    assert kernel.WriteConsoleInputW(handle(file), events, len(events), ctypes.byref(count))
    assert count.value == len(events)


def main_snapshot(screen, seed=False):
    output = handle(screen)
    info, cursor, count = Screen(), Cursor(), w.DWORD()
    assert kernel.GetConsoleScreenBufferInfo(output, ctypes.byref(info))
    origin = Point(info.viewport.left, info.viewport.top)
    if seed:
        for row, text in [(0, "Main screen"), (2, "Keep this line")]:
            pos = Point(origin.x, origin.y + row)
            assert kernel.WriteConsoleOutputCharacterW(output, text, len(text), pos, ctypes.byref(count))
            assert count.value == len(text)
        assert kernel.SetConsoleCursorPosition(output, Point(origin.x + 6, origin.y + 2))
        assert kernel.GetConsoleScreenBufferInfo(output, ctypes.byref(info))
    assert kernel.GetConsoleCursorInfo(output, ctypes.byref(cursor))
    chars = ctypes.create_unicode_buffer(3 * info.size.x)
    assert kernel.ReadConsoleOutputCharacterW(output, chars, len(chars), origin, ctypes.byref(count))
    assert count.value == len(chars) and chars[:11] == "Main screen"
    return chars[:], info.cursor.x, info.cursor.y, bool(cursor.visible)


def inspect_and_resize(screen, probe=None):
    output = handle(screen)
    info = Screen()
    assert kernel.GetConsoleScreenBufferInfo(output, ctypes.byref(info))
    origin = Point(info.viewport.left, info.viewport.top)
    color, char, count = w.WORD(), w.WCHAR(), w.DWORD()
    assert kernel.ReadConsoleOutputCharacterW(output, ctypes.byref(char), 1, origin, ctypes.byref(count))
    assert count.value == 1 and char.value == "R", (count.value, ord(char.value), origin.x, origin.y)
    assert kernel.ReadConsoleOutputAttribute(output, ctypes.byref(color), 1, origin, ctypes.byref(count))
    assert count.value == 1 and color.value & 7 == 4, (count.value, color.value)
    rect = info.viewport
    rect.bottom -= 2
    if probe:
        # SetConsoleWindowInfo can succeed without resizing the alternate
        # buffer. Resize the disposable console's window by two cell heights.
        font = Font()
        assert kernel.GetCurrentConsoleFont(output, False, ctypes.byref(font))
        height = kernel.GetConsoleFontSize(output, font.index).y
        window, bounds = w.HWND(kernel.GetConsoleWindow()), w.RECT()
        user = ctypes.windll.user32
        assert window and height > 0 and user.GetWindowRect(window, ctypes.byref(bounds))
        width = bounds.right - bounds.left
        pixels = bounds.bottom - bounds.top - 2 * height
        assert user.SetWindowPos(window, None, 0, 0, width, pixels, 0x16), kernel.GetLastError()
        # A window resize and the console's viewport update are asynchronous.
        ack = probe.stderr.readline().strip()
        assert user.GetWindowRect(window, ctypes.byref(bounds))
        assert ack == b"resized", (probe.poll(), width, pixels, height, bounds.bottom - bounds.top)
    else:
        assert kernel.SetConsoleWindowInfo(output, True, ctypes.byref(rect)), kernel.GetLastError()
    check = Screen()
    assert kernel.GetConsoleScreenBufferInfo(output, ctypes.byref(check))
    observed = check.viewport.bottom - check.viewport.top
    expected = rect.bottom - rect.top
    assert observed == expected, (observed, expected)


def run(exe, mode, expected):
    with open("CONIN$", "r+b", buffering=0) as source, screen_buffer() as out:
        def state():
            return flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP()

        before = state()
        assert before[0] & 4 and kernel.FlushConsoleInputBuffer(handle(source))
        alternate = mode.startswith("alt-")
        if alternate:
            snapshot = main_snapshot(out, seed=True)
        proc = subprocess.Popen([exe, mode], stdin=source, stdout=out, stderr=subprocess.PIPE)
        try:
            if mode != "reset":
                assert proc.stderr.readline().strip() == b"ready", proc.poll()
                assert not flags(source) & 7
                assert kernel.GetConsoleCP() == kernel.GetConsoleOutputCP() == 65001
                if alternate:
                    inspect_and_resize(out, proc)
                    keyboard(source, "\x03" if mode == "alt-cancel" else "a")
                elif mode == "normal":
                    inspect_and_resize(out)
                    keyboard(source, "a\x03\u2713")
                else:
                    keyboard(source, "\x03")
            assert proc.wait(timeout=10) == expected, (mode, proc.returncode)
            assert state() == before, (mode, "mode or code page not restored", state(), before)
            if alternate:
                restored = main_snapshot(out)
                assert restored == snapshot, (mode, restored[1:], snapshot[1:])
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


if len(sys.argv) == 2:
    assert ctypes.sizeof(Event) == 20
    for case, code in [("normal", 0), ("cancel", 22), ("reset", 19),
                       ("alt-normal", 0), ("alt-cancel", 22), ("alt-reset", 19)]:
        p = subprocess.run([sys.executable, __file__, sys.argv[1], case, str(code)], timeout=25,
                           creationflags=subprocess.CREATE_NEW_CONSOLE, capture_output=True)
        assert p.returncode == 0, (case, p.stderr.decode(errors="replace"))
        print(case, "passed with original console modes and code pages")
        if case.startswith("alt-"):
            print("Alternate draw and two-row resize preserved main text and cursor")
    assert subprocess.run([sys.argv[1], "normal"], input=b"", capture_output=True, timeout=5).returncode == 10
    print("Non-console input and output refused")
else:
    run(sys.argv[1], sys.argv[2], int(sys.argv[3]))
