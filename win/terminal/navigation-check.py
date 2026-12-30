"""Inject native INPUT_RECORDs into an owned console and compare peer bytes."""
import ctypes
from ctypes import wintypes as w
import os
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


def exercise(exe, raw_records):
    assert ctypes.sizeof(Event) == 20
    arrows = [(0x26, 0x48), (0x28, 0x50), (0x25, 0x4B), (0x27, 0x4D)]
    others = [(0x24, 0x47), (0x23, 0x4F), (0x2E, 0x53)]
    events = typed("^")
    for vk, scan in arrows + others:
        events.extend((nav(vk, scan), nav(vk, scan, down=False)))
    events.extend(nav(0x26, 0x48) for _ in range(3))
    events.append(nav(0x26, 0x48, down=False))
    events.extend((nav(0x25, 0x4B, state=0x8), nav(0x24, 0x47, state=0x10), nav(0x2E, 0x53, state=0x2)))
    events.append(Event(1, True, 1, 0x10, 0x2A, "\0", 0x10))
    events.append(Event(1, False, 1, 0x58, 0x2D, "X", 0))
    events.extend(typed("@"))
    events.extend((nav(0x26, 0x48, repeat=3), nav(0x26, 0x48, repeat=3, down=False)))
    events.extend(typed("|"))
    events.extend(typed("\x1b[C", vk=0))
    events.extend(typed("\x1b[3~\x1b[I\x1b[O!"))
    with open("CONIN$", "r+b", buffering=0) as source, screen_buffer() as out:
        before = (flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP())
        assert kernel.FlushConsoleInputBuffer(handle(source))
        kernel.CreateEventW.restype = w.HANDLE
        go = kernel.CreateEventW(None, True, False, None)
        assert go
        try:
            exercise_child(exe, source, out, before, events, go, raw_records)
        finally:
            assert kernel.CloseHandle(w.HANDLE(go))


def exercise_child(exe, source, out, before, events, go, raw_records):
    os.set_handle_inheritable(go, True)
    startup = sp.STARTUPINFO(lpAttributeList={"handle_list": [go]})
    with sp.Popen([exe, str(go)], stdin=source, stdout=out, stderr=sp.PIPE, startupinfo=startup) as child:
        os.set_handle_inheritable(go, False)
        try:
            assert probe_line(child, "navigation armed") == b"navigation armed", child.poll()
            mode = flags(source)
            assert not mode & 7 and mode & 0x0200
            count = w.DWORD()
            batch = (Event * len(events))(*events)
            inp = handle(source)
            if raw_records:
                # Insert unconverted records, then let the client read in its original raw VT mode.
                assert kernel.SetConsoleMode(inp, mode & ~0x0200)
            try:
                assert kernel.WriteConsoleInputW(inp, batch, len(batch), ctypes.byref(count))
                assert count.value == len(batch)
            finally:
                if raw_records:
                    assert kernel.SetConsoleMode(inp, mode)
            pending = w.DWORD()
            assert kernel.GetNumberOfConsoleInputEvents(handle(source), ctypes.byref(pending))
            queue = (Event * 128)()
            assert kernel.PeekConsoleInputW(handle(source), queue, len(queue), ctypes.byref(count))
            queued = [(e.key, e.scan, ord(e.char), e.repeat, bool(e.down)) for e in queue[:count.value] if e.type == 1]
            native = [(vk, scan, repeat, down) for vk, scan, unit, repeat, down in queued if not unit and vk and scan]
            translated = sum(vk == 0 and not scan and bool(unit) for vk, scan, unit, _, _ in queued)
            print(f"Win32 queue pending={pending.value} peek={count.value} translated={translated} "
                  f"raw vk/scan/repeat/down={native}")
            if raw_records:
                assert {0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2E}.issubset({vk for vk, _, _, _ in native}), native
                assert (0x26, 0x48, 3, True) in native
            else:
                assert translated and not native
            assert kernel.SetEvent(w.HANDLE(go))
            assert probe_line(child, "navigation readiness") == b"navigation ready", child.poll()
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


def compare(exe, expected, kind):
    result = sp.run([sys.executable, __file__, "--console", exe, kind], capture_output=True,
                    creationflags=sp.CREATE_NEW_CONSOLE, timeout=16)
    if result.returncode:
        print(result.stdout.decode("ascii"), end="", flush=True)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    readback, capture = result.stdout.decode("ascii").splitlines()
    print(readback, flush=True)
    raw = bytes.fromhex(capture)
    startup, mark, body = raw.partition(b"^")
    assert mark and (not startup or expected == "baseline" and re.fullmatch(rb"(?:\x1b\[[IO])+", startup)), raw.hex()
    native, marker, body = body.partition(b"@")
    assert marker, raw.hex()
    multi_repeat, mark, encoded = body.partition(b"|")
    assert mark and encoded == ENCODED + b"!", raw.hex()
    print(f"{expected} {kind}: startup={startup.hex()} native={native.hex()} repeat=3:{multi_repeat.hex()} "
          f"encoded={encoded[:-1].hex()}", flush=True)
    assert native == NATIVE, (native.hex(), NATIVE.hex())
    assert multi_repeat == b"\x1b[A" * (3 if kind == "raw" else 1), multi_repeat.hex()


if __name__ == "__main__":
    if sys.argv[1] == "--console":
        exercise(sys.argv[2], sys.argv[3] == "raw")
    else:
        failed = []
        for kind in ("vt", "raw"):
            try:
                compare(sys.argv[1], sys.argv[2], kind)
            except AssertionError as error:
                failed.append(kind)
                print(f"{sys.argv[2]} {kind}: {error}", file=sys.stderr, flush=True)
        assert not failed, failed
