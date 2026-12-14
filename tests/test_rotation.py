"""Shared native backup rotation and safe publication under failure."""
from argparse import Namespace
from datetime import date, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deploy import backup, chains, restore, rotation


@unittest.skipUnless(sys.platform == "linux", "Shared HA uses Linux filesystem semantics")
class RotationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repository"
        self.root.mkdir()
        (self.root / ".lock").touch()
        self.native = self.root / "native"
        self.source = Path(temp.name) / "snapshot"
        self.source.mkdir()
        (self.source / "stable").write_bytes(b"unchanged")
        (self.source / "parts.json").write_bytes(b"part-one")
        self.start = date(2026, 12, 14)
        self.seeds = []

    def capture(self, payload, current):
        self.seeds.append(sorted(path.parent.name for path in payload.rglob("*") if path.is_file()))
        state = {}
        for key in ("configuration/project.tar", "configuration/site.tar", "configuration/grafana.db",
                    "configuration/state.json", "queues/workspaces/east/outbox/outbox.sqlite"):
            path = payload / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"state")
            state[key] = chains.checksum(path)
        snapshot = {"vm/data/" + p.name: p for p in self.source.iterdir()}
        for key in (rotation.COMPLETE, rotation.METADATA):
            (payload / key).parent.mkdir(exist_ok=True)
            (payload / key).touch()
        for key, source in snapshot.items():
            length = source.stat().st_size
            dest = payload / key / f"{length:016X}_{0:016X}_{length:016X}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                dest.write_bytes(source.read_bytes())
        for part in (payload / "vm/data").glob("*/*"):
            if not (self.source / part.parent.name).exists():
                part.unlink()
        return rotation.validate_capture(payload, snapshot, current, state)

    def day(self, n, capture=None):
        rotation.run(self.native, self.start + timedelta(days=n - 1), capture or self.capture)
        return rotation.load(self.native)

    def test_rotation_reuses_only_immutable_chunks_and_publishes_latest(self):
        first, initial = self.day(1)
        old = next((first / "payload/vm/data/stable").iterdir()).stat().st_ino
        (self.source / "parts.json").write_bytes(b"part-two")
        (self.source / "new").write_bytes(b"new")
        second, record = self.day(2)
        self.assertEqual(self.seeds, [[], ["stable"]])
        self.assertEqual(record["base"], initial["date"])
        self.assertFalse(first.exists())
        self.assertEqual(next((second / "payload/vm/data/stable").iterdir()).stat().st_ino, old)
        self.assertEqual(next((second / "payload/vm/data/parts.json").iterdir()).read_bytes(), b"part-two")
        (self.source / "new").unlink()
        before, record = self.day(30)
        self.assertFalse(any("/new/" in k for k in record["files"]))
        self.assertEqual(record["slot"], "backup-A")
        self.day(30, lambda *_: self.fail("duplicate capture"))
        other, record = self.day(31)
        self.assertEqual(self.seeds[-1], [])
        self.assertEqual(record["slot"], "backup-B")
        self.assertEqual(record["base"], record["date"])
        self.assertFalse(before.exists())
        self.day(32)
        self.assertEqual(self.seeds[-1], ["stable"])
        self.assertEqual(self.day(61)[1]["slot"], "backup-A")
        self.assertEqual(self.seeds[-1], [])
        self.assertFalse(other.exists())

    def test_failed_increment_and_rollover_leave_current_usable(self):
        original = self.day(1)
        unrelated = self.native / "backup-A" / ("a" * 32)
        unrelated.mkdir()

        def fail(payload, current):
            # Simulate native deletion of obsolete parts followed by a transfer error.
            for path in payload.rglob("*"):
                if path.is_file():
                    path.unlink()
            raise OSError("SAN unavailable")

        for day in (2, 31):
            with self.assertRaises(OSError):
                self.day(day, fail)
            self.assertEqual(rotation.load(self.native), original)
            rotation.verify(*original)
        with patch.object(rotation.os, "replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.day(31)
        self.assertEqual(rotation.load(self.native), original)
        rotation.verify(*original)
        self.day(31)
        self.assertTrue(unrelated.exists())
        self.assertFalse(original[0].exists())
        self.assertEqual(len(list((self.native / "backup-B").iterdir())), 1)

    def test_damaged_retained_part_causes_new_full(self):
        path, _ = self.day(1)
        file = next((path / "payload/vm/data/stable").iterdir())
        file.chmod(0o600)
        file.write_bytes(b"corrupted")
        file.chmod(0o400)
        new, record = self.day(2)
        self.assertEqual(record["slot"], "backup-B")
        self.assertEqual(self.seeds[-2:], [["stable"], []])
        rotation.verify(new, record)
        (new / "manifest.json").write_text("{}")
        self.assertEqual(self.day(2)[1]["slot"], "backup-A")

    def test_bad_replacement_never_retires_full(self):
        original = self.day(1)
        for damage in ("missing", "wrong data", "no completion marker"):
            def invalid(payload, current):
                def corrupt_before_verification(payload, snapshot, current, state):
                    path = next((payload / "vm/data/stable").iterdir())
                    if damage == "missing":
                        path.unlink()
                    elif damage == "wrong data":
                        path.write_bytes(b"corrupted")
                    else:
                        (payload / rotation.COMPLETE).unlink()
                    return validate(payload, snapshot, current, state)
                validate = rotation.validate_capture
                with patch.object(rotation, "validate_capture", corrupt_before_verification):
                    return self.capture(payload, current)
            with self.assertRaises(RuntimeError):
                self.day(31, invalid)
            self.assertEqual(rotation.load(self.native), original)
            rotation.verify(*original)

    def test_restore_rejects_damaged_or_unavailable_generation(self):
        path, _ = self.day(1)
        args = Namespace(native=self.root, output=self.root.parent / "restore",
                         full=None, local=None, node=None, through="2026-12-14")
        with self.assertRaises(ValueError):
            restore.restore(args)
        args.through = None
        (path / "payload/configuration/site.tar").write_bytes(b"bad")
        with patch.object(restore, "materialize") as materialize, self.assertRaises(chains.Broken):
            restore.restore(args)
        materialize.assert_not_called()
        self.assertFalse(args.output.exists())

    def test_native_command_and_snapshot_cleanup_after_failure(self):
        name = "20261214000000-ABCDEF"
        payload = self.root / "native/backup-A/gen/payload"
        with patch.object(backup, "capture_state", return_value={}), \
                patch.object(backup, "snapshot_api", return_value={"snapshot": name}) as api, \
                patch.object(backup, "snapshot_files", return_value=[]), \
                patch.object(backup, "command", side_effect=OSError()) as cmd, self.assertRaises(OSError):
            backup.capture_native(payload, None, self.root, self.root, self.root)
        self.assertIn("-dst=fs:///backups/native/backup-A/gen/payload/vm", cmd.call_args.args)
        self.assertIn("-snapshotName=" + name, cmd.call_args.args)
        self.assertIn("--cap-drop", cmd.call_args.args)
        self.assertIn("io.cxop.snapshot=shared", cmd.call_args.args)
        api.assert_called_with("delete?snapshot=" + name)
