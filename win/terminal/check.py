"""A fresh private console per mode; no keyboard, existing console or credentials."""
import ctypes
from ctypes import wintypes as w
import io
import msvcrt
import os
from queue import Queue, Empty
import re
import subprocess
import sys
from threading import Thread
import time


class Point(ctypes.Structure):
    _fields_ = [("x", w.SHORT), ("y", w.SHORT)]


class Rect(ctypes.Structure):
    _fields_ = [("left", w.SHORT), ("top", w.SHORT), ("right", w.SHORT), ("bottom", w.SHORT)]


class Screen(ctypes.Structure):
    _fields_ = [("size", Point), ("cursor", Point), ("color", w.WORD),
                ("viewport", Rect), ("max_size", Point)]


class Cursor(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("visible", w.BOOL)]


class Event(ctypes.Structure):
    _fields_ = [("type", w.WORD), ("down", w.BOOL), ("repeat", w.WORD),
                ("key", w.WORD), ("scan", w.WORD), ("char", w.WCHAR), ("state", w.DWORD)]


kernel = ctypes.windll.kernel32
kernel.CreateFileW.restype = w.HANDLE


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


def mode_readback(source, screen, phase):
    inp, out = handle(source), handle(screen)
    original = flags(screen)
    query = "\x1b[?1004$p\x1b[?2004$p"
    count = w.DWORD()
    assert kernel.SetConsoleMode(out, original | 5)
    try:
        assert kernel.WriteConsoleW(out, query, len(query), ctypes.byref(count), None)
        assert count.value == len(query)
    finally:
        assert kernel.SetConsoleMode(out, original)
    replies = ""
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        assert kernel.GetNumberOfConsoleInputEvents(inp, ctypes.byref(count))
        if count.value:
            batch = (Event * min(count.value, 64))()
            assert kernel.ReadConsoleInputW(inp, batch, len(batch), ctypes.byref(count))
            replies += "".join(e.char for e in batch[:count.value] if e.type == 1 and e.down)
            modes = dict(re.findall(r"\x1b\[\?(1004|2004);([0-4])\$y", replies))
            if len(modes) == 2:
                print(f"{phase}: focus={modes['1004']} paste={modes['2004']}", flush=True)
                return
        time.sleep(0.01)
    raise AssertionError(f"{phase}: incomplete mode readback {replies.encode('utf-8').hex()}")


def report_window_visibility():
    kernel.GetConsoleWindow.restype = w.HWND
    hwnd = kernel.GetConsoleWindow()
    visible = bool(hwnd and ctypes.windll.user32.IsWindowVisible(w.HWND(hwnd)))
    print(f"private console has a visible window: {visible}", flush=True)


def probe_line(proc, phase):
    line = Queue(1)
    Thread(target=lambda: line.put(proc.stderr.readline()), daemon=True).start()
    try:
        return line.get(timeout=7).strip()
    except Empty as exc:
        raise AssertionError(f"probe did not report {phase}, process status {proc.poll()}") from exc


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
        # A headless conhost has no pixel window to drag. Request a resize
        # on the active VT buffer and require agreement with Win32 readback.
        resize = f"\x1b[8;{rect.bottom - rect.top + 1};{rect.right - rect.left + 1}t"
        assert kernel.WriteConsoleW(output, resize, len(resize), ctypes.byref(count), None)
        assert count.value == len(resize)
        assert probe_line(probe, "resize") == b"resized", probe.poll()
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
        if mode == "modes":
            report_window_visibility()
            mode_readback(source, out, "before SHH")
        alternate = mode.startswith("alt-")
        if alternate:
            snapshot = main_snapshot(out, seed=True)
        proc = subprocess.Popen([exe, mode], stdin=source, stdout=out, stderr=subprocess.PIPE)
        try:
            if mode == "modes":
                for label in ("initial", "on", "off", "on", "reattach"):
                    report = probe_line(proc, "remote console modes")
                    assert report == f"modes {label}".encode(), (label, report, proc.poll())
                    text = "one\r\ntwo\r\n"
                    if label in ("initial", "off"):
                        keyboard(source, text + "\x1b[I!")
                    else:
                        keyboard(source, "\x1b[I\x1b[200~" + text + "\x1b[201~!")
                    report = probe_line(proc, "native mode readback")
                    assert report.startswith(f"modes readback {label} ".encode()), report
                    print(report.decode("ascii"), flush=True)
                assert proc.wait(timeout=10) == expected, (mode, proc.returncode, proc.stderr.read())
                assert state() == before, (mode, "mode or code page not restored")
                mode_readback(source, out, "after SHH")
                return
            if mode != "reset":
                assert probe_line(proc, "initial paint") == b"ready", proc.poll()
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
            assert proc.wait(timeout=10) == expected, (mode, proc.returncode, proc.stderr.read().decode(errors="replace"))
            assert state() == before, (mode, "mode or code page not restored", state(), before)
            if alternate:
                restored = main_snapshot(out)
                assert restored == snapshot, (mode, restored[1:], snapshot[1:])
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


def abnormal(exe, reason):
    with open("CONIN$", "r+b", buffering=0) as source, screen_buffer() as out:
        def state():
            return flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP(), main_snapshot(out)

        assert kernel.FlushConsoleInputBuffer(handle(source))
        main_snapshot(out, seed=True)
        before = state()
        proc = subprocess.Popen([exe, "abnormal"], stdin=source, stdout=out, stderr=subprocess.PIPE,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            assert probe_line(proc, "cleanup armed") == b"armed", proc.poll()
            assert not flags(source) & 7
            assert kernel.GetConsoleCP() == kernel.GetConsoleOutputCP() == 65001
            if reason == "crash":
                keyboard(source, "x")
            elif reason == "break":
                assert kernel.GenerateConsoleCtrlEvent(1, proc.pid), kernel.GetLastError()
            else:
                raise AssertionError(reason)
            code = proc.wait(timeout=8)
            assert code not in (0, 10, 64, 66), (reason, code, proc.stderr.read())
            assert state() == before, (reason, "crash or console signal did not restore modes and main screen")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def check(exe, normal_repeats=1, standalone=False):
    assert ctypes.sizeof(Event) == 20
    cases = [("normal", 0), ("cancel", 22), ("reset", 19),
             ("alt-normal", 0), ("alt-cancel", 22), ("alt-reset", 19)]
    if not standalone:
        cases.append(("modes", 0))
    for case, code in cases:
        count = normal_repeats if case == "normal" else 1
        for attempt in range(1, count + 1):
            p = subprocess.run([sys.executable, __file__, exe, case, str(code)], timeout=25,
                               creationflags=subprocess.CREATE_NEW_CONSOLE, capture_output=True)
            assert p.returncode == 0, (case, attempt, p.stderr.decode(errors="replace"))
            if case == "modes":
                print(p.stdout.decode("ascii"), end="", flush=True)
            if attempt % 25 == 0:
                print(f"{case} passed {attempt}/{count} fresh consoles", flush=True)
        print(case, "passed with original console modes and code pages")
        if case.startswith("alt-"):
            print("Alternate draw and two-row resize preserved main text and cursor")
    for reason in (() if standalone else ("crash", "break")):
        p = subprocess.run([sys.executable, __file__, exe, "--abnormal", reason], timeout=25,
                           creationflags=subprocess.CREATE_NEW_CONSOLE, capture_output=True)
        assert p.returncode == 0, (reason, p.stderr.decode(errors="replace"))
        print(f"{reason}: original console modes, code pages and main screen restored", flush=True)
    assert subprocess.run([exe, "normal"], input=b"", capture_output=True, timeout=5).returncode == 10
    print("Non-console input and output refused")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        check(sys.argv[1])
    elif len(sys.argv) == 4 and sys.argv[2] == "--normal-repeats":
        check(sys.argv[1], int(sys.argv[3]))
    elif len(sys.argv) == 3 and sys.argv[2] == "--standalone":
        check(sys.argv[1], standalone=True)
    elif len(sys.argv) == 4 and sys.argv[2] == "--abnormal":
        abnormal(sys.argv[1], sys.argv[3])
    else:
        run(sys.argv[1], sys.argv[2], int(sys.argv[3]))
