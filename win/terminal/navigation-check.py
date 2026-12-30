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
ALT, CTRL, SHIFT, ALTGR = 0x02, 0x08, 0x10, 0x09


def key_pair(vk, scan, unit, state=0, repeat=1):
    return [Event(1, down, repeat, vk, scan, unit, state) for down in (True, False)]


def modifier_cases():
    return (
        ("Alt+a", key_pair(0x41, 0x1E, "a", ALT), b"\x1ba"),
        ("Shift+Tab", key_pair(0x09, 0x0F, "\t", SHIFT), b"\x1b[Z"),
        ("Alt+a-repeat", key_pair(0x41, 0x1E, "a", ALT, 3), b"\x1ba" * 3),
        ("Ctrl+Shift+Tab", key_pair(0x09, 0x0F, "\t", CTRL | SHIFT), b"\x1b[1;6Z"),
        ("Ctrl+Tab", key_pair(0x09, 0x0F, "\t", CTRL), b"\x1b[27;5;9~"),
        ("Ctrl+i", key_pair(0x49, 0x17, "\t", CTRL), b"\x1b[27;5;105~"),
        ("Ctrl+c", key_pair(0x43, 0x2E, "\x03", CTRL), b"\x03"),
        ("Ctrl+Shift+C", key_pair(0x43, 0x2E, "\x03", CTRL | SHIFT), b"\x1b[27;6;67~"),
        ("Alt+Shift+A", key_pair(0x41, 0x1E, "A", ALT | SHIFT), b"\x1b[27;4;65~"),
        ("Alt+[", key_pair(0xDB, 0x1A, "[", ALT), b"\x1b[27;3;91~"),
        ("Ctrl+Backspace", key_pair(0x08, 0x0E, "\b", CTRL), b"\x1b[27;5;127~"),
        ("Alt+Enter", key_pair(0x0D, 0x1C, "\r", ALT), b"\x1b[27;3;13~"),
        ("raw-Escape", key_pair(0x1B, 0x01, "\x1b"), b"\x1b[27;1;27~"),
        ("Shift+Space", key_pair(0x20, 0x39, " ", SHIFT), b"\x1b[27;2;32~"),
        ("shifted-NBSP", key_pair(0x20, 0x39, "\xa0", SHIFT), "\xa0".encode()),
        ("AltGr+e", key_pair(0x45, 0x12, "\u20ac", ALTGR), "\u20ac".encode()),
        ("Ctrl+Alt+a", key_pair(0x41, 0x1E, "a", CTRL | ALT), b"\x1b[27;7;97~"),
        ("native-Unicode", key_pair(0x45, 0x12, "\xe9"), "\xe9".encode()),
        ("Alt+Unicode", key_pair(0x45, 0x12, "\xe9", ALT), "\x1b\xe9".encode()),
        ("packet-Unicode", key_pair(0xE7, 0, "\ud83d", ALT) + key_pair(0xE7, 0, "\ude42", ALT),
         "\U0001f642".encode()),
        ("literal-VT", key_pair(0, 0, "\x1b", ALT) + key_pair(0, 0, "a", ALT) +
         key_pair(0xE7, 0, "b", CTRL), b"\x1bab"),
    )


def exceptions():
    return (
        ("text-on-Alt-release", [Event(1, False, 1, 0x12, 0x38, "\xb5", 0)], "\xb5".encode()),
        ("explicit-nul-vt", key_pair(0, 0, "\0"), b"\0"),
        ("explicit-nul-packet", key_pair(0xE7, 0, "\0"), b"\0"),
    )


def all_cases():
    return modifier_cases() + exceptions()


def key_fields(e):
    return e.key, e.scan, ord(e.char), e.repeat, bool(e.down), e.state


def translated_bytes(name, section):
    if name.startswith("explicit-nul") and section == [(0x32, 0, 0, 1, True, CTRL | SHIFT)]:
        # Conhost may replace the explicit NUL with a synthetic Ctrl+Shift+2 record.
        return b"\x1b[27;6;50~"
    if name == "text-on-Alt-release":
        assert not section, section
    else:
        assert section, name
    assert all(vk in (0, 0xE7) and scan == 0 for vk, scan, _, _, _, _ in section), (name, section)
    units = "".join(chr(unit) * max(1, repeat) for _, _, unit, repeat, down, _ in section if down)
    return units.encode("utf-16-le", "surrogatepass").decode("utf-16-le").encode()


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
    events.extend(typed("\x1b[3~\x1b[I\x1b[O}"))
    for _, keys, _ in all_cases():
        events.extend(keys)
        events.extend(typed("}"))
    events.extend(typed("!"))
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
            queue = (Event * 512)()
            assert kernel.PeekConsoleInputW(handle(source), queue, len(queue), ctypes.byref(count))
            assert pending.value == count.value
            queued = [key_fields(e) for e in queue[:count.value] if e.type == 1]
            sections = [[]]
            for entry in queued:
                if entry[2] == ord("}") and entry[4]:
                    sections.append([])
                else:
                    sections[-1].append(entry)
            assert len(sections) == len(all_cases()) + 2, sections
            native = [(vk, scan, repeat, down) for vk, scan, unit, repeat, down, _ in sections[0]
                      if not unit and vk and scan]
            translated = sum(vk == 0 and not scan and bool(unit) for vk, scan, unit, _, _, _ in sections[0])
            print(f"Win32 queue pending={pending.value} peek={count.value} translated={translated} "
                  f"raw vk/scan/repeat/down={native}")
            expected = []
            for (name, keys, raw_bytes), section in zip(all_cases(), sections[1:-1], strict=True):
                print(f"{name} queue vk/scan/unit/repeat/down/state={section}")
                if raw_records:
                    assert section == [key_fields(key) for key in keys], name
                expected.append(raw_bytes if raw_records else translated_bytes(name, section))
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
            print(";".join(value.hex() for value in expected))
            print(match[1].decode("ascii"))
            assert before == (flags(source), flags(out), kernel.GetConsoleCP(), kernel.GetConsoleOutputCP())
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def compare(exe, kind):
    result = sp.run([sys.executable, __file__, "--console", exe, kind], capture_output=True,
                    creationflags=sp.CREATE_NEW_CONSOLE, timeout=16)
    if result.returncode:
        print(result.stdout.decode("ascii"), end="", flush=True)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    *readback, expected, capture = result.stdout.decode("ascii").splitlines()
    print("\n".join(readback), flush=True)
    expected = [bytes.fromhex(value) for value in expected.split(";")]
    raw = bytes.fromhex(capture)
    startup, mark, body = raw.partition(b"^")
    assert mark and not startup, raw.hex()
    native, marker, body = body.partition(b"@")
    assert marker, raw.hex()
    multi_repeat, mark, tail = body.partition(b"|")
    assert mark and tail.endswith(b"}!"), raw.hex()
    encoded, *actual = tail[:-2].split(b"}")
    assert encoded == ENCODED and len(actual) == len(all_cases()), raw.hex()
    print(f"{kind}: startup={startup.hex()} native={native.hex()} repeat=3:{multi_repeat.hex()} "
          f"encoded={encoded.hex()}", flush=True)
    mismatches = []
    for (name, _, _), value, want in zip(all_cases(), actual, expected, strict=True):
        category = "separate-exception" if any(name == case[0] for case in exceptions()) else "modifier"
        print(f"{kind} {category} {name} received={value.hex()} expected={want.hex()}", flush=True)
        if value != want:
            mismatches.append(name)
    assert native == NATIVE, (native.hex(), NATIVE.hex())
    assert multi_repeat == b"\x1b[A" * (3 if kind == "raw" else 1), multi_repeat.hex()
    assert not mismatches, mismatches


if __name__ == "__main__":
    if sys.argv[1] == "--console":
        exercise(sys.argv[2], sys.argv[3] == "raw")
    else:
        failed = []
        for kind in ("vt", "raw"):
            try:
                compare(sys.argv[1], kind)
            except AssertionError as error:
                failed.append(kind)
                print(f"{kind}: {error}", file=sys.stderr, flush=True)
        assert not failed, failed
