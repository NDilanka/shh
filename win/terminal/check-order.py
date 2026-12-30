"""Deliberately order records in an owned private NT console."""

import ctypes
import subprocess
import sys
from ctypes import wintypes as w

from check import Event, Screen, flags, handle, inspect_and_resize, kernel, keyboard, probe_line, screen_buffer


KEYS = "a\x03\u2713"


def size(out):
    screen = Screen()
    assert kernel.GetConsoleScreenBufferInfo(handle(out), ctypes.byref(screen))
    return screen


def write_records(source, events):
    records = (Event * len(events))(*events)
    count = w.DWORD()
    assert kernel.WriteConsoleInputW(handle(source), records, len(records), ctypes.byref(count))
    assert count.value == len(records)


def key(char):
    return Event(1, True, 1, 0xE7, 0, char, 0)


def resize_record(out):
    visible = size(out).viewport
    columns = visible.right - visible.left + 1
    rows = visible.bottom - visible.top + 1
    return Event(4, columns | (rows << 16), 0, 0, 0, "\x00", 0)


def run(exe, scenario):
    with open("CONIN$", "r+b", buffering=0) as source, screen_buffer() as out:
        def state():
            return flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP()

        before = state()
        assert kernel.FlushConsoleInputBuffer(handle(source))
        p = subprocess.Popen([exe, f"normal-{scenario}"], stdin=source, stdout=out, stderr=subprocess.PIPE)
        try:
            assert probe_line(p, "paint") == b"ready"
            if scenario == "resize-first":
                inspect_and_resize(out)
                write_records(source, [resize_record(out)])
                assert probe_line(p, "resize before any key") == b"order: resize"
                keyboard(source, KEYS)
            elif scenario == "keys-split":
                keyboard(source, KEYS[0])
                assert probe_line(p, "first key before resize") == b"order: keys 1"
                inspect_and_resize(out)
                write_records(source, [key(KEYS[1]), resize_record(out)])
                second = {probe_line(p, "resize or second key"), probe_line(p, "remaining event")}
                assert second == {b"order: resize", b"order: keys 2"}, second
                keyboard(source, KEYS[2])
            elif scenario == "combined":
                inspect_and_resize(out)
                write_records(source, [key(KEYS[0]), resize_record(out), key(KEYS[1]), key(KEYS[2])])
            elif scenario == "intermediate":
                window = size(out).viewport
                window.bottom -= 1
                assert kernel.SetConsoleWindowInfo(handle(out), True, ctypes.byref(window))
                write_records(source, [resize_record(out)])
            elif scenario == "focus-before-keys":
                inspect_and_resize(out)
                write_records(source, [key("\x1b"), key("["), key("I"), *[key(ch) for ch in KEYS]])
            else:
                raise AssertionError(scenario)
            status = p.wait(timeout=10)
            log = p.stderr.read().decode("utf-8", errors="replace")
            print(f"{scenario}: exit {status}; {log.strip().replace(chr(10), ' | ')}", flush=True)
            if scenario == "intermediate":
                assert status == 43 and "wrong resize:" in log, log
            elif scenario == "focus-before-keys":
                assert status == 43 and "wrong key bytes: 1b5b49" in log, log
            else:
                assert status == 0, log
            assert state() == before, (scenario, "console was not restored")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run(sys.argv[1], sys.argv[2])
    else:
        failed = []
        for scenario in ("resize-first", "keys-split", "combined", "intermediate", "focus-before-keys"):
            result = subprocess.run([sys.executable, __file__, sys.argv[1], scenario],
                                    creationflags=subprocess.CREATE_NEW_CONSOLE, capture_output=True, timeout=30)
            print(result.stdout.decode("utf-8", errors="replace").strip(), flush=True)
            if result.returncode:
                print(result.stderr.decode("utf-8", errors="replace"), flush=True)
                failed.append(scenario)
        assert not failed, failed
