"""Disposable file-operation probes, no connection or user files."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes as w
import msvcrt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


EXE = Path(sys.argv.pop(1)).resolve(strict=True)
NEW = b"new\x00\xffcontents"


class Probe(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.stage = self.root / "stage"
        self.target = self.root / "target"
        self.source = self.root / "source"
        self.stage.write_bytes(b"")
        self.target.write_bytes(b"old")
        self.source.write_bytes(b"abcdefgh")

    def call(self, operation, expected=0, data=b"", root=None):
        p = subprocess.run([EXE, operation, root or self.root], input=data, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, expected, (operation, p.returncode, p.stderr))
        return p

    @contextmanager
    def held(self, operation):
        with subprocess.Popen([EXE, operation, self.root], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as p:
            try:
                if p.stdout.readline().strip() != b"ready":
                    self.fail((operation, p.wait(timeout=5), p.stderr.read()))
                yield p
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=5)

    def complete(self, p, expected):
        _, err = p.communicate(input=b"x", timeout=5)
        self.assertIn(p.returncode, expected, (p.returncode, err))

    def test_kill_lock_owner(self):
        with self.held("hold") as owner:
            self.call("lock", 31)
            self.call("upper", 31)
            self.assertEqual(self.stage.read_bytes(), b"prefix")
            owner.kill()
            self.assertNotEqual(owner.wait(timeout=5), 0)
        self.call("lock")
        self.assertEqual(self.stage.read_bytes(), b"prefix")
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_marker_survives_kill_and_clears(self):
        self.call("get", 53)
        self.call("set")
        with self.held("hold") as owner:
            owner.kill()
            owner.wait(timeout=5)
        self.call("get")
        self.assertEqual(self.stage.read_bytes(), b"prefix")
        self.call("clear")
        self.call("get", 53)
        self.assertEqual(self.stage.read_bytes(), b"prefix")

    def test_marker_bound_to_file(self):
        self.call("set")
        self.stage.rename(self.root / "moved")
        self.stage.write_bytes(b"new")
        self.call("get", 53)

    def test_partial_directory_publish(self):
        private = self.root / "nested"
        private.mkdir()
        self.call("set")
        with self.held("hold") as owner:
            owner.kill()
            owner.wait(timeout=5)
        self.stage.rename(private / "target")
        self.assertTrue((private / "TARGET").samefile(private / "target"))
        with self.reader(7) as reader:
            self.call("finish-partial")
            self.assertEqual(reader.read(), b"old")
            self.assertEqual(self.target.read_bytes(), b"prefixdone")
        self.assertFalse((private / "target").exists())

    def test_stock_relative_rename_unavailable(self):
        self.call("stock-rename", 40)
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_replace(self):
        self.call("replace")
        self.assertFalse(self.stage.exists())
        self.assertEqual(self.target.read_bytes(), NEW)

    def test_no_replace(self):
        self.call("create", 62)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(self.stage.read_bytes(), NEW)
        self.target.unlink()
        self.call("create")
        self.assertEqual(self.target.read_bytes(), NEW)

    def reader(self, sharing):
        kernel = ctypes.windll.kernel32
        kernel.CreateFileW.restype = w.HANDLE
        raw = kernel.CreateFileW(str(self.target), 0x80000000, sharing, None, 3, 0, None)
        if raw == w.HANDLE(-1).value:
            raise ctypes.WinError()
        return os.fdopen(msvcrt.open_osfhandle(raw, os.O_RDONLY | os.O_BINARY), "rb")

    def test_delete_sharing_reader(self):
        with self.reader(7) as reader:
            self.call("replace")
            self.assertEqual(reader.read(), b"old")
            self.assertEqual(self.target.read_bytes(), NEW)

    def test_deny_delete_reader(self):
        with self.reader(3) as reader:
            denied = self.call("replace", 62)
            print(denied.stderr.decode("ascii").strip(), flush=True)
            self.assertEqual(reader.read(), b"old")
            self.assertEqual(self.target.read_bytes(), b"old")
            self.assertEqual(self.stage.read_bytes(), NEW)

    def test_stage_replaced_before_commit(self):
        with self.held("switch") as receiver:
            self.stage.rename(self.root / "moved")
            self.stage.write_bytes(b"unrelated")
            self.complete(receiver, [24])
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(self.stage.read_bytes(), b"unrelated")

    def test_source_unchanged(self):
        with self.held("source") as sender:
            self.complete(sender, [0])

    def test_source_changed_same_size_restored_mtime(self):
        old = self.source.stat()
        with self.held("source") as sender:
            self.source.write_bytes(b"abcdWXYZ")
            os.utime(self.source, ns=(old.st_atime_ns, old.st_mtime_ns))
            self.complete(sender, [23, 24])

    def test_source_name_replaced(self):
        with self.held("source") as sender:
            self.source.rename(self.root / "moved")
            self.source.write_bytes(b"abcdWXYZ")
            self.complete(sender, [23, 24])

    def test_guard_during_source_read(self):
        with self.held("deny-write") as sender:
            with self.assertRaises(PermissionError):
                self.source.write_bytes(b"abcdWXYZ")
            with self.assertRaises(PermissionError):
                self.source.rename(self.root / "other")
            self.complete(sender, [0])

    def test_guard_during_parent_rename(self):
        nested = self.root / "nested"
        nested.mkdir()
        with self.held("pin") as receiver:
            with self.assertRaises(PermissionError):
                nested.rename(self.root / "other")
            self.complete(receiver, [0])
        self.assertEqual((nested / "payload.bin").read_bytes(), b"private")

    def test_link_refusals(self):
        self.stage.unlink()
        os.link(self.source, self.stage)
        self.call("lock", 20)
        self.stage.unlink()
        os.symlink(self.source, self.stage)
        self.call("lock", 20)
        self.assertEqual(self.source.read_bytes(), b"abcdefgh")

    def test_junction_refused(self):
        nested = self.root / "nested"
        with tempfile.TemporaryDirectory() as outside:
            subprocess.run(["cmd", "/d", "/c", "mklink", "/J", nested, outside], check=True, capture_output=True)
            try:
                self.call("nested", 20)
                self.assertEqual(os.listdir(outside), [])
            finally:
                nested.rmdir()

    def test_long_drive_path(self):
        parent = self.root / ("abc" * 50) / ("def" * 50)
        self.assertTrue(parent.drive and len(str(parent)) > 300)
        (parent / "nested").mkdir(parents=True)
        self.call("nested", root=parent)
        self.assertEqual((parent / "nested" / "payload.bin").read_bytes(), b"private")

    def test_leaf_policy(self):
        for bad in ["CON", "nul.txt", "Aux", "prn", "conin$", "COM1.tar", "COM¹", "lpt².doc",
                    "a. ", "a.", "a ", "..", ".", "c:relative", "a\\b", "a/b", "gone:ads", "x" * 256,
                    *["bad" + chr(c) for c in range(32)], *list('<>"|?*')]:
            self.call("leaf", 20, bad.encode())
        self.call("leaf", 20, b"\xff")
        for good in ["ordinary", "unicode-界", "a.b", "com10", "x" * 255]:
            self.call("leaf", 0, good.encode())


unittest.main(verbosity=2)
