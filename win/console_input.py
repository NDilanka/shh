"""Use a fresh private console. Never pass real invitation bytes to the keyboard."""
import ctypes
import msvcrt
import subprocess
import sys
from ctypes import wintypes as w


class Event(ctypes.Structure):
    _fields_ = [("type", w.WORD), ("down", w.BOOL), ("repeat", w.WORD),
                ("key", w.WORD), ("scan", w.WORD), ("char", w.WCHAR), ("state", w.DWORD)]


assert ctypes.sizeof(Event) == 20
kernel = ctypes.windll.kernel32


def mode(handle):
    flags = w.DWORD()
    assert kernel.GetConsoleMode(handle, ctypes.byref(flags))
    return flags.value


def inject(handle, text):
    records = (Event * (2 * len(text)))()
    for i, char in enumerate(text):
        key = 13 if char == "\r" else ord(char.upper())
        for j in (0, 1):
            records[2 * i + j] = Event(1, j == 0, 1, key, 0, char, 0)
    count = w.DWORD()
    assert kernel.WriteConsoleInputW(handle, records, len(records), ctypes.byref(count))
    assert count.value == len(records)


with open("CONIN$", "r+b", buffering=0) as source:
    handle = w.HANDLE(msvcrt.get_osfhandle(source.fileno()))
    before = mode(handle)
    assert before & 4
    for sample in ["privateinput\r", "\x03"]:
        assert kernel.FlushConsoleInputBuffer(handle)
        p = subprocess.Popen([sys.argv[1], "pair", "lab"], stdin=source,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            prompt = b"Paste invitation: "
            assert p.stderr.read(len(prompt)) == prompt
            assert not mode(handle) & 7
            inject(handle, sample)
            out, err = p.communicate(timeout=4)
            assert p.returncode == 255 and not out and b"privateinput" not in err
            assert b"Nothing sent" in err
            assert mode(handle) == before
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=4)
    assert kernel.FlushConsoleInputBuffer(handle)
    inject(handle, "partial")
    cancelled = subprocess.run([sys.argv[1], "lab", "--", "cancel"], stdin=source,
                               capture_output=True, timeout=8)
    assert cancelled.returncode == 255 and b"unknown" in cancelled.stderr.lower()
    assert not cancelled.stdout and mode(handle) == before
