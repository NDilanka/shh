"""Exercise the platform package on disposable local NTFS files only."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import mmap
import msvcrt
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


EXE = Path(sys.argv.pop(1)).resolve(strict=True)
PAYLOAD = b"first\x00last\xff"
KERNEL = c.WinDLL("kernel32", use_last_error=True)
KERNEL.CreateFileW.restype = w.HANDLE


@contextmanager
def handle(path, access, sharing, flags=0):
    raw = KERNEL.CreateFileW(str(path), access, sharing, None, 3, flags, None)
    if raw == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    obj = w.HANDLE(raw)
    try:
        yield obj
    finally:
        KERNEL.CloseHandle(obj)


class TestCopyPlatform(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.dest = self.root / "target.bin"
        self.dest.write_bytes(b"old")
        self.partial = self.root / ".shh-partials" / self.dest.name

    def call(self, operation, expected=0, *, path=None, remote="source.bin", rc=False):
        result = subprocess.run([EXE, operation, self.dest if path is None else path, self.root, remote],
                                input=b"", capture_output=True, timeout=8)
        if rc:
            return result
        self.assertEqual(result.returncode, expected, (operation, result.stderr))
        return result

    @contextmanager
    def held(self, operation, *, path=None, remote="source.bin"):
        with subprocess.Popen([EXE, operation, self.dest if path is None else path, self.root, remote],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            try:
                if p.stdout.readline().strip() != b"ready":
                    self.fail((operation, p.wait(timeout=5), p.stderr.read()))
                yield p
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=5)

    def complete(self, p, expected=0):
        _, err = p.communicate(input=b"x", timeout=5)
        self.assertEqual(p.returncode, expected, err)

    def partial_refusal(self, operation, *, dest=None, partial=None):
        result = self.call(operation, 30, path=dest)
        expected = self.partial if partial is None else partial
        self.assertEqual(result.stderr.decode("utf-8").splitlines(), [str(expected)])

    def test_preflight_names_and_scope(self):
        self.call("path", path=str(self.dest).replace("\\", "/"))
        self.call("path", path=r".\target.bin")
        self.call("path", path=".")
        self.call("path", path=self.dest.drive.lower() + str(self.dest)[2:])
        self.call("path", 22, path=str(self.dest) + "\\")
        for bad in [r"C:relative", "C:", r"\\?\C:\target", r"\\server\share",
                    r"\rooted", "bad:stream", "a. ", "dots.", "CON", "nul.tar.gz",
                    "Lpt².exe", "COM¹", "a<b", "a*b", "a|b", "a?b", "a\"b", ".shh-partials"]:
            with self.subTest(bad=bad):
                self.call("path", 20, path=bad)
        self.call("path", 21, path=self.root / "TARGET.bin")
        self.call("publish", 20, remote="NUL.txt")
        self.assertFalse(self.partial.parent.exists())
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_remote_basename_into_directory(self):
        directory = self.root / "folder"
        directory.mkdir()
        (directory / "Data").write_bytes(b"unrelated")
        self.call("publish", 21, path=directory, remote="data")
        self.assertFalse((directory / ".shh-partials").exists())
        self.call("publish", path=str(directory) + "\\", remote="new.bin")
        installed = (directory / "new.bin").stat()
        self.assertEqual(installed.st_mtime_ns, 1700000000123456700)
        self.assertEqual(installed.st_atime_ns, 1700000000123456700)
        self.assertEqual((directory / "new.bin").read_bytes(), PAYLOAD)
        self.assertEqual((directory / "Data").read_bytes(), b"unrelated")

    def test_actual_short_alias_refused(self):
        full = self.root / "Very long test basename.txt"
        full.write_bytes(b"old")
        with handle(full, 0x40000000 | 0x10000, 7, 0x02000000) as f:
            if not KERNEL.SetFileShortNameW(f, "SHHTEST.TXT"):
                out = c.create_unicode_buffer(512)
                n = KERNEL.GetShortPathNameW(str(full), out, len(out))
                if not n or Path(out.value).name == full.name:
                    self.skipTest("volume did not supply an 8.3 alias on the disposable file")
                alias = Path(out.value).name
            else:
                alias = "SHHTEST.TXT"
        self.assertTrue((self.root / alias).samefile(full))
        self.call("publish", 21, path=self.root / alias)
        self.assertFalse(self.partial.parent.exists())

    def test_long_drive_path(self):
        parent = self.root / ("abc" * 50) / ("def" * 50)
        parent.mkdir(parents=True)
        leaf = parent / "long leaf.txt"
        self.assertGreater(len(str(leaf)), 300)
        self.call("publish", path=leaf)
        self.assertEqual(leaf.read_bytes(), PAYLOAD)

    def test_parent_chain_pinned(self):
        outer = self.root / "outer"
        inner = outer / "inner"
        inner.mkdir(parents=True)
        path = inner / "target"
        with self.held("pin", path=path) as child:
            for folder in (inner, outer, self.root):
                with self.assertRaises(PermissionError):
                    folder.rename(folder.with_name(folder.name + ".moved"))
            self.assertFalse(path.exists())
            self.complete(child)
        inner.rename(outer / "after")

    def test_junction_or_symlink_never_followed(self):
        with tempfile.TemporaryDirectory() as outside:
            folder = self.root / "junction"
            subprocess.run(["cmd", "/d", "/c", "mklink", "/J", folder, outside], check=True, capture_output=True)
            try:
                self.call("publish", 23, path=folder / "target")
                self.assertEqual(os.listdir(outside), [])
            finally:
                folder.rmdir()
        alias = self.root / "symlink"
        os.symlink(self.dest, alias)
        self.call("publish", 23, path=alias)
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_stage_acl_creates_and_refuses_altered_permissions(self):
        self.call("stage")
        self.assertTrue(self.partial.is_file())
        self.call("stage")
        subprocess.run(["icacls", self.partial.parent, "/grant", "*S-1-5-18:R"], check=True, capture_output=True)
        self.call("stage", 23)
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_partial_acl_and_links(self):
        self.call("stage")
        link = self.root / "link"
        os.link(self.partial, link)
        self.call("stage", 23)
        link.unlink()
        subprocess.run(["icacls", self.partial, "/grant", "*S-1-5-18:R"], check=True, capture_output=True)
        self.call("stage", 23)
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_copy_excludes_competitor_and_recovers_after_kill(self):
        with self.held("hold") as owner:
            result = self.call("publish", 24)
            self.assertIn(b"changed nothing", result.stderr)
            self.call("different-grant", 24)
            owner.kill()
            self.assertNotEqual(owner.wait(timeout=5), 0)
        self.assertEqual(self.partial.read_bytes(), PAYLOAD[:6])
        self.assertEqual(self.dest.read_bytes(), b"old")
        self.partial_refusal("different-grant")
        self.partial_refusal("different-source")
        self.partial_refusal("different-size")
        self.partial_refusal("publish-clean")
        self.assertEqual(self.partial.read_bytes(), PAYLOAD[:6])
        self.call("publish")
        self.assertFalse(self.partial.exists())
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)
        self.assertEqual(self.dest.stat().st_mtime_ns, 1700000000123456700)

    def test_marker_bound_to_stage_file_and_destination(self):
        self.call("stage")
        moved = self.partial.with_name("elsewhere")
        self.partial.rename(moved)
        self.partial_refusal("stage", dest=self.root / "elsewhere", partial=moved)
        # A newly substituted file has no evidence, even at the original name.
        self.partial.write_bytes(b"")
        self.call("stage", 23)
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_changed_old_destination_refused(self):
        self.call("stage")
        self.dest.write_bytes(b"new")
        self.partial_refusal("publish")
        self.assertEqual(self.dest.read_bytes(), b"new")

    def test_create_only_publishes_without_a_binding(self):
        self.call("publish-clean")
        self.assertFalse(self.partial.exists())
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)

    def test_empty_binding_never_opens_even_an_empty_existing_partial(self):
        self.call("stage-clean")
        before = self.partial.stat()
        with handle(self.partial, 0x80000000, 0):
            self.partial_refusal("publish-clean")
        self.assertTrue(self.partial.is_file())
        self.assertEqual(self.partial.read_bytes(), b"")
        self.assertEqual(self.partial.stat().st_ino, before.st_ino)
        self.assertEqual(self.partial.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_fixed_partial_name_also_refuses_an_existing_directory(self):
        self.call("stage-clean")
        self.partial.rename(self.partial.with_name("moved.bin"))
        self.partial.mkdir()
        self.partial_refusal("publish-clean")
        self.assertTrue(self.partial.is_dir())
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_unbound_partial_is_not_adopted_with_a_binding(self):
        self.call("stage-clean")
        self.partial.write_bytes(PAYLOAD[:6])
        before = self.partial.stat()
        self.partial_refusal("publish")
        self.assertEqual(self.partial.read_bytes(), PAYLOAD[:6])
        self.assertEqual(self.partial.stat().st_ino, before.st_ino)
        self.assertEqual(self.partial.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_malformed_binding_or_source_version_refused_before_stage(self):
        self.call("bad-binding", 22)
        self.call("bad-source-version", 22)
        self.assertFalse(self.partial.parent.exists())

    def test_replace_open_reader_with_delete_sharing(self):
        with handle(self.dest, 0x80000000, 7) as h:
            self.call("publish")
            data, n = c.create_string_buffer(8), w.DWORD()
            self.assertTrue(KERNEL.ReadFile(h, data, len(data), c.byref(n), None))
            self.assertEqual(data.raw[:n.value], b"old")
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)

    def test_blocked_rename_preserves_old_and_resumable_stage(self):
        with handle(self.dest, 0x80000000, 3):
            result = self.call("publish", 27)
            self.assertIn(b"Nothing was replaced", result.stderr)
            self.assertEqual(self.dest.read_bytes(), b"old")
            self.assertEqual(self.partial.read_bytes(), PAYLOAD)
        self.call("publish")
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)

    def test_unbound_rename_refusal_does_not_create_resume_evidence(self):
        with handle(self.dest, 0x80000000, 3):
            result = self.call("publish-clean", 31)
            self.assertIn(b"Nothing was replaced.", result.stderr)
            self.assertNotIn(b"reuse", result.stderr)
        self.partial_refusal("publish-clean")
        self.partial_refusal("publish")
        self.assertEqual(self.dest.read_bytes(), b"old")
        self.assertEqual(self.partial.read_bytes(), PAYLOAD)

    def test_late_destination_created_before_publish(self):
        absent = self.root / "absent"
        with self.held("publish-hold", path=absent) as owner:
            absent.write_bytes(b"unexpected")
            self.complete(owner, 25)
        self.assertEqual(absent.read_bytes(), b"unexpected")

    def test_permission_mapping_refused_before_stage(self):
        self.call("bad-mode", 28)
        self.assertFalse(self.partial.parent.exists())
        self.assertEqual(self.dest.read_bytes(), b"old")
        self.dest.chmod(stat.S_IREAD)
        try:
            self.call("source", 28)
        finally:
            self.dest.chmod(stat.S_IWRITE)

    def test_refuse_linked_source_or_existing_target(self):
        os.link(self.dest, self.root / "other-name")
        self.call("source", 23)
        self.call("publish", 23)
        self.assertFalse(self.partial.parent.exists())
        self.assertEqual(self.dest.read_bytes(), b"old")

    def test_source_has_write_delete_exclusion(self):
        self.dest.write_bytes(PAYLOAD)
        with self.held("source") as t:
            with self.assertRaises(PermissionError):
                self.dest.write_bytes(b"bad")
            with self.assertRaises(PermissionError):
                self.dest.rename(self.root / "renamed")
            self.complete(t)
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)

    def test_refuse_preexisting_writable_mapping_even_after_file_handle_close(self):
        self.dest.write_bytes(PAYLOAD)
        with self.dest.open("r+b") as f:
            mapped = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_WRITE)
        try:
            self.call("source", 26)
        finally:
            mapped.close()
        with self.held("source") as source:
            self.complete(source)

    def test_plain_window_of_rename_contention(self):
        counts = {0: 0, 27: 0}
        for i in range(120):
            dst = self.root / f"rename-{i}.bin"
            dst.write_bytes(b"old")
            outcome = self.call("publish", path=dst, rc=True)
            self.assertIn(outcome.returncode, counts, outcome.stderr)
            counts[outcome.returncode] += 1
            self.assertEqual(dst.read_bytes(), PAYLOAD if outcome.returncode == 0 else b"old")
        print(f"Uncontended post-flush replacements: {counts[0]} installed, {counts[27]} in use, "
              "120 attempts, no retries", flush=True)


unittest.main(verbosity=2)
