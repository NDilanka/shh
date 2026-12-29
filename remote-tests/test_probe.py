import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from probe import Adapter, Journal, regression, stamp, verify_adapter


class Comparison(unittest.TestCase):
    def test_flag_cutoffs(self):
        for metric, reference, at, below in (
            ("seconds", 0.2, 0.3, 0.299),
            ("seconds", 1, 1.2, 1.199),
            ("wire_bytes", 0, 1024, 1023),
            ("wire_bytes", 10000, 12000, 11999),
            ("rss_mib", 2, 6, 5),
            ("cpu_s", 0, 0.1, 0.099),
            ("throughput", 10, 8, 8.001),
            ("count", 1, 2, 1),
        ):
            with self.subTest(metric=metric, reference=reference):
                self.assertTrue(regression(metric, at, reference))
                self.assertFalse(regression(metric, below, reference))

    def test_interruption_is_not_a_pass(self):
        with tempfile.TemporaryDirectory() as work, patch("builtins.print"):
            file = Path(work) / "raw"
            journal = Journal(file, "selftest", {"python": stamp(sys.executable)})
            with self.assertRaises(KeyboardInterrupt):
                journal.trial("stop", unittest.mock.Mock(side_effect=KeyboardInterrupt))
            started, stopped = [json.loads(row) for row in file.read_text().splitlines()]
            self.assertEqual(started["state"], "started")
            self.assertEqual(stopped["state"], "stopped")
            self.assertEqual(started["id"], stopped["id"])

    def test_hash_and_executable_guards(self):
        cfg = {"tool": "shh", "hashes": {"client": "1", "server": "2"}}
        with self.assertRaisesRegex(ValueError, "binary hashes"):
            verify_adapter(cfg, {"client": "1", "server": "3"})
        with patch("probe.shutil.which", return_value="ssh"), self.assertRaisesRegex(
            ValueError, "SSH-free"
        ):
            verify_adapter(cfg, cfg["hashes"])

    def test_distinct_argv_and_shell_forms(self):
        cfg = {"tool": "shh", "client": ["shh"], "host": "fixture",
               "copy": ["shh", "cp"], "terminal": ["shh"]}
        adapter = Adapter(cfg)
        self.assertEqual(adapter.execute(["echo", "", "a b"]),
                         ["shh", "fixture", "--", "echo", "", "a b"])
        self.assertEqual(adapter.shell("echo 'a b'"), ["shh", "fixture", "echo 'a b'"])
        self.assertEqual(adapter.terminal(), ["shh", "fixture"])
        self.assertEqual(adapter.copy("src", "dst", "get")[0],
                         ["shh", "cp", "fixture:src", "dst"])
        self.assertEqual(adapter.copy("src", "dst", "put")[0],
                         ["shh", "cp", "src", "fixture:dst"])


if __name__ == "__main__":
    unittest.main()
