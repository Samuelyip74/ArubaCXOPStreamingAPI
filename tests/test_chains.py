"""Shared backup chain rollover, corruption, interruption and exact-date recovery."""
from argparse import Namespace
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import chains, restore


class ChainTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / ".lock").touch()
        self.repository = self.root / "chains"
        self.content = {"configuration/project.tar": "project", "configuration/site.tar": "site",
                        "configuration/state.json": "state", "vm/part": "1", "vm/stable": "constant"}

    def capture(self, payload, previous):
        files = {}
        for key, text in self.content.items():
            digest = chains.hashlib.sha256(text.encode()).hexdigest()
            files[key] = digest
            if previous.get(key) != digest:
                path = payload / key
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(text.encode())
        return files

    def day(self, n):
        return date(2026, 12, 14) + timedelta(days=n - 1)

    def run_day(self, n, capture=None):
        chains.run(self.repository, self.day(n), capture or self.capture)
        return chains.load(self.repository)

    def test_changes_only_and_exact_point(self):
        first, _ = self.run_day(1)
        self.content["vm/part"] = "2"
        self.run_day(2)
        del self.content["vm/stable"]
        self.content["vm/third"] = "3"
        directory, points = self.run_day(3)
        self.assertEqual(directory, first)
        self.assertEqual(set(chains.payload_files(first / str(self.day(2)) / "payload")), {"vm/part"})
        self.assertEqual(set(chains.payload_files(first / str(self.day(3)) / "payload")), {"vm/third"})
        _, second = chains.verify_chain(directory, points, str(self.day(2)))
        self.assertIn("vm/stable", second)
        self.assertNotIn("vm/third", second)
        _, third = chains.verify_chain(directory, points)
        self.assertEqual(third["vm/part"].read_text(), "2")
        self.assertNotIn("vm/stable", third)
        self.run_day(3, lambda *_: self.fail("repeated capture"))
        with self.assertRaises(ValueError):
            chains.verify_chain(directory, points, str(self.day(4)))

    def test_full_cycle_and_failure_before_rollover(self):
        first, _ = self.run_day(1)
        with patch("builtins.print"):
            for n in range(2, 31):
                self.content["vm/part"] = str(n)
                self.run_day(n)
        self.assertEqual(len(chains.load(self.repository)[1]), 30)

        def damaged(payload, previous):
            self.assertFalse(previous)
            files = self.capture(payload, previous)
            (payload / "vm/part").write_bytes(b"bad")
            return files

        with self.assertRaises(chains.Broken):
            self.run_day(31, damaged)
        self.assertEqual(chains.load(self.repository)[0], first)
        unrelated = self.repository / "unrelated"
        unrelated.mkdir()
        second, points = self.run_day(31)
        self.assertFalse(first.exists())
        self.assertTrue(unrelated.exists())
        self.assertEqual(list(points), [str(self.day(31))])
        self.assertEqual(set(chains.payload_files(second / min(points) / "payload")), self.content.keys())
        self.run_day(60)
        self.run_day(61)
        self.assertFalse(second.exists())

    def test_corrupt_delta_blocks_restore_and_forces_replacement(self):
        self.run_day(1)
        self.content["vm/part"] = "2"
        directory, points = self.run_day(2)
        (directory / max(points) / "payload/vm/part").write_text("corrupt")
        chains.verify_chain(directory, points, min(points))
        output = self.root.parent / (self.root.name + "-invalid")
        with self.assertRaises(chains.Broken):
            restore.restore(Namespace(local=None, chain=self.root, node=None, full=None, through=None, output=output))
        self.assertFalse(output.exists())
        with self.assertRaises(OSError):
            self.run_day(3, lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        self.assertTrue(directory.exists())
        replacement, points = self.run_day(3)
        self.assertFalse(directory.exists())
        self.assertEqual(list(points), [str(self.day(3))])
        chains.verify_chain(replacement, points)

    def test_missing_latest_and_bad_parent(self):
        self.run_day(1)
        old, points = self.run_day(2)
        manifest = old / max(points) / "manifest.json"
        value = json.loads(manifest.read_text())
        value["parent"] = None
        manifest.write_bytes(chains.encode(value))
        points[max(points)] = chains.checksum(manifest)
        chains.publish(self.repository, old, points)
        with self.assertRaisesRegex(chains.Broken, "dependency"):
            chains.verify_chain(old, points)
        new, points = self.run_day(3)
        self.assertNotEqual(old, new)
        self.run_day(4)
        (new / str(self.day(4)) / "manifest.json").unlink()
        replacement, points = self.run_day(4)
        self.assertNotEqual(new, replacement)
        self.assertEqual(len(points), 1)

    def test_interrupted_publication_retries_from_last_success(self):
        directory, points = self.run_day(1)
        self.content["vm/part"] = "updated"
        with patch.object(chains.os, "replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.run_day(2)
        self.assertEqual(chains.load(self.repository), (directory, points))
        _, points = self.run_day(2)
        self.assertEqual(len(points), 2)
        (self.repository / "CURRENT").write_text("corrupt")
        replacement, points = self.run_day(3)
        self.assertNotEqual(directory, replacement)
        self.assertEqual(len(points), 1)
