"""Inject native INPUT_RECORDs into an owned console and compare peer bytes."""
import ctypes
from ctypes import wintypes as w
import re
import subprocess as sp
import sys

from check import Event, flags, handle, kernel, probe_line, screen_buffer


def typed(text, vk=0xE7):
    return [Event(1, True, 1, vk, 0, char, 0) for char in text]


def nav(vk, scan, repeat=1, state=0, down=True):
    return Event(1, down, repeat, vk, scan, "\0", 0x100 | state)


NATIVE = (
    b"\x1b[A\x1b[B\x1b[D\x1b[C\x1b[H\x1b[F\x1b[3~"
    b"\x1b[A\x1b[A\x1b[A\x1b[1;5D\x1b[1;2H\x1b[3;3~"
)
ENCODED = b"\x1b[C\x1b[3~\x1b[I\x1b[O"


def exercise(exe):
    assert ctypes.sizeof(Event) == 20
    arrows = [(0x26, 0x48), (0x28, 0x50), (0x25, 0x4B), (0x27, 0x4D)]
    others = [(0x24, 0x47), (0x23, 0x4F), (0x2E, 0x53)]
    events = typed("^")
    for vk, scan in arrows + others:
        events.extend((nav(vk, scan), nav(vk, scan, down=False)))
    events.extend((nav(0x26, 0x48, repeat=3), nav(0x26, 0x48, repeat=3, down=False)))
    events.extend((nav(0x25, 0x4B, state=0x8), nav(0x24, 0x47, state=0x10), nav(0x2E, 0x53, state=0x2)))
    events.append(Event(1, True, 1, 0x10, 0x2A, "\0", 0x10))
    events.append(Event(1, False, 1, 0x58, 0x2D, "X", 0))
    events.extend(typed("|"))
    events.extend(typed("\x1b[C", vk=0))
    events.extend(typed("\x1b[3~\x1b[I\x1b[O!"))
    with open("CONIN$", "r+b", buffering=0) as source, screen_buffer() as out:
        before = (flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP())
        assert kernel.FlushConsoleInputBuffer(handle(source))
        with sp.Popen([exe], stdin=source, stdout=out, stderr=sp.PIPE) as child:
            try:
                assert probe_line(child, "navigation readiness") == b"navigation ready", child.poll()
                count = w.DWORD()
                batch = (Event * len(events))(*events)
                assert kernel.WriteConsoleInputW(handle(source), batch, len(batch), ctypes.byref(count))
                assert count.value == len(batch)
                _, log = child.communicate(timeout=7)
                assert child.returncode == 0, (child.returncode, log)
                match = re.fullmatch(rb"navigation bytes ([0-9a-f]+)\r?\n", log)
                assert match, log
                print(match[1].decode("ascii"))
                assert before == (flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP())
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)


def compare(exe, expected):
    result = sp.run([sys.executable, __file__, "--console", exe], capture_output=True,
                    creationflags=sp.CREATE_NEW_CONSOLE, timeout=16)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    raw = bytes.fromhex(result.stdout.decode("ascii"))
    startup, mark, body = raw.partition(b"^")
    assert mark and (not startup or expected == "baseline" and re.fullmatch(rb"(?:\x1b\[[IO])+", startup)), raw.hex()
    native, mark, encoded = body.partition(b"|")
    assert mark and encoded == ENCODED + b"!", raw.hex()
    print(f"{expected}: startup={startup.hex()} native={native.hex()} encoded={encoded[:-1].hex()}", flush=True)
    if expected == "regression":
        assert not native, native.hex()
    else:
        assert native == NATIVE, (native.hex(), NATIVE.hex())


if __name__ == "__main__":
    if sys.argv[1] == "--console":
        exercise(sys.argv[2])
    else:
        compare(sys.argv[1], sys.argv[2])
