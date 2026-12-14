"""Round-trip recovery, retention and failed publication regressions."""
from argparse import Namespace
from contextlib import contextmanager
from datetime import date, timedelta
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from deploy import backup, restore


class Bucket:
    def __init__(self, root):
        self.root = root

    def put(self, path, key):
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)

    def get(self, key, path):
        shutil.copyfile(self.root / key, path)

    def read(self, key):
        return json.loads((self.root / key).read_text())

    def dates(self):
        return sorted(p.relative_to(self.root).parts[:2] for p in self.root.glob("*/*/manifest.json"))

    def expire(self, base):
        shutil.rmtree(self.root / base)


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Bucket(self.root / "bucket")
        self.start = date(2026, 11, 1)

    def snapshot(self, n):
        path = self.root / str(self.start + timedelta(days=n))
        for key in ["configuration/project.tar", "configuration/site.tar", "configuration/state.json",
                    "vm/" + backup.COMPLETE, "vm/constant", "vm/changed", f"vm/part-{n}"]:
            target = path / key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(n) if key.startswith("configuration/") or key == "vm/changed" else key)
        (path / "configuration/state.json").write_text(json.dumps({"shared_state_available": True}))
        inv = {p.relative_to(path).as_posix(): backup.digest(p) for p in path.rglob("*") if p.is_file()}
        (path / backup.MANIFEST).write_text(json.dumps(inv))
        return path

    @unittest.skipUnless(sys.platform == "linux", "Linux HA backup")
    def test_shared_snapshot_requires_owner_and_includes_separate_queue(self):
        roots = {name: self.root / name for name in backup.shared.ROOTS}
        status = roots["state"] / "status"
        status.mkdir(parents=True)
        marker = self.root / "owner"
        volume = self.root / "backup"
        dest = volume / "vmbackup"
        queue = roots["queue"] / "workspaces/one/outbox/outbox.sqlite"
        queue.parent.mkdir(parents=True)
        with sqlite3.connect(queue) as db:
            db.execute("CREATE TABLE saved (id INTEGER)")
        overlay = self.root / ".workspace-build/compose.json"
        overlay.parent.mkdir()
        overlay.write_text(json.dumps({"services": {"grafana": {"profiles": ["ha-active"]}},
                                       "x-cxop-shared": {}}))
        (self.root / "config/production").mkdir(parents=True)
        (self.root / "site").mkdir()
        for name in (".env", "compose.yaml"):
            (self.root / name).touch()

        name = "20261214000000-ABCDEF"
        vm = roots["database"] / "storage/snapshots" / name / "data"
        vm.mkdir(parents=True)
        (vm / "values").write_text("telemetry")
        grafana = roots["state"] / "grafana/grafana.db"
        grafana.parent.mkdir()
        with sqlite3.connect(grafana) as db:
            db.execute("CREATE TABLE accounts (id INTEGER)")

        with change_directory(self.root), patch.dict(os.environ, {
            "COMPOSE_FILE": "compose.yaml:.workspace-build/compose.json",
            "BACKUP_SHARED_MODE": "chain",
            "DATA": str(roots["database"]), "BACKUP_DIR": str(dest)
        }, clear=True), patch.multiple(backup.shared, ROOTS=roots, OWNER=marker, BACKUP=volume), \
                patch.object(backup.shared, "require_mounts"), patch.object(backup.shared, "require_device"), \
                patch.object(backup, "snapshot_api", return_value={"snapshot": name}):
            backup.main()
            self.assertFalse(dest.exists())
            marker.touch()
            with self.assertRaises(ValueError):
                backup.main()
            with patch.object(Path, "is_mount", return_value=True):
                with patch.dict(os.environ, BACKUP_S3_URI="s3://example"):
                    with self.assertRaises(ValueError):
                        backup.main()
                with patch.dict(os.environ), patch.object(backup.rotation, "run", side_effect=RuntimeError) as run:
                    del os.environ["BACKUP_SHARED_MODE"]
                    with self.assertRaises(RuntimeError):
                        backup.main()
                    self.assertEqual(run.call_args.args[0], dest / "native")
                    self.assertFalse((status / "backup.success").exists())
                backup.main()
            self.assertTrue((status / "backup.success").exists())
            directory, points = backup.chains.load(dest / "chains")
            _, sources = backup.chains.verify_chain(directory, points)
            self.assertIn("queues/workspaces/one/outbox/outbox.sqlite", sources)
            self.assertTrue(json.loads(sources["configuration/state.json"].read_text())["shared_database"])
            result = self.root / "restored"
            restore.restore(Namespace(chain=dest, local=None, through=None, node=None, full=None, output=result))
            self.assertEqual((result / "storage/data/values").read_text(), "telemetry")
            self.assertTrue((result / "state/workspaces/one/outbox/outbox.sqlite").is_file())

    def test_replay_and_rollover(self):
        dates = []
        for n in range(4):
            backup.publish(self.store, self.snapshot(n), dates, 3)
        base, first = dates[0]
        with tarfile.open(self.store.root / base / dates[1][1] / "payload.tar") as archive:
            self.assertEqual(set(archive.getnames()), {"vm/changed", "vm/part-1"})
        work = self.root / "restore"
        work.mkdir()
        self.assertEqual(restore.replay(self.store, work, base, None), (first, dates[2][1]))
        self.assertEqual((work / "configuration/site.tar").read_text(), "0")
        self.assertEqual((work / "vm/changed").read_text(), "2")
        self.assertFalse((work / "vm/part-0").exists())
        self.assertEqual(dates[-1][0], dates[-1][1])
        (self.store.root / base / dates[1][1] / backup.MANIFEST).unlink()
        with self.assertRaisesRegex(ValueError, "Broken backup chain"):
            restore.replay(self.store, work, base, None)

    def test_retry_and_corruption(self):
        dates = []
        path = self.snapshot(0)
        with patch.object(self.store, "put", side_effect=[None, OSError]), self.assertRaises(OSError):
            backup.publish(self.store, path, dates, 7)
        self.assertEqual(dates, [])
        backup.publish(self.store, path, dates, 7)
        backup.publish(self.store, self.snapshot(1), dates, 7, deltas=False)
        self.assertEqual(len(dates), 1)
        record_path = next(self.store.root.rglob(backup.MANIFEST))
        record = json.loads(record_path.read_text())
        record["files"]["vm/changed"] = "0" * 64
        record_path.write_text(json.dumps(record))
        work = self.root / "restore"
        work.mkdir()
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            restore.replay(self.store, work, None, None)

    def test_damaged_zip_never_publishes_restore_output(self):
        source = self.snapshot(0)
        bundle = self.root / "renamed.zip"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.comment = backup.ZIP_TAG + str(self.start).encode("ascii")
            for member in source.rglob("*"):
                if member.is_file():
                    key = member.relative_to(source).as_posix()
                    archive.writestr(key, b"changed after snapshot" if key == "vm/changed" else member.read_bytes())
        args = Namespace(local=bundle, full=None, through=None, output=self.root / "restore")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            restore.restore(args)
        self.assertFalse(args.output.exists())
        with zipfile.ZipFile(bundle, "a") as archive:
            archive.writestr("extra.txt", "unlisted")
        with self.assertRaisesRegex(ValueError, "file list differs"):
            restore.restore(args)
        self.assertFalse(args.output.exists())

    @unittest.skipUnless(sys.platform == "linux", "production job uses Linux flock and GNU tar")
    def test_linux_job_and_restore(self):
        # Real GNU tar, SQLite online backup, rotation and chain with only Docker/S3 substituted.
        data = self.root / "data"
        (data / "status").mkdir(parents=True)
        (data / "grafana").mkdir()
        with sqlite3.connect(data / "grafana/grafana.db") as db:
            db.execute("create table users(name)")
            db.execute("insert into users values ('operator')")
        (self.root / "config/production").mkdir(parents=True)
        (self.root / "site").mkdir()
        (self.root / "site/key").write_text("original")
        for name in (".env", "compose.yaml"):
            (self.root / name).write_text(name)
        original = backup.command
        day = self.start

        def command(*args):
            if args[:2] == ("docker", "compose"):
                vm = data / "backups/vmbackup/sets/.staging/vm"
                vm.mkdir()
                (vm / backup.COMPLETE).touch()
                (vm / "database").write_text(str(day))
            elif args[:2] == ("docker", "run"):
                source, dest = (Path(args[i].split(":")[0]) for i in (4, 6))
                shutil.copyfile(source / "database", dest / "database")
            else:
                original(*args)

        with change_directory(self.root), patch.dict(os.environ, {
            "DATA": str(data), "BACKUP_S3_URI": "s3://test", "BACKUP_RETENTION_DAYS": "2",
            "BACKUP_S3_FULL_INTERVAL_DAYS": "3", "BACKUP_S3_RETENTION_DAYS": "3"
        }, clear=True), patch.object(backup, "S3", return_value=self.store), patch.object(
                backup, "command", side_effect=command), patch.object(backup, "datetime") as now:
            for age in range(6):
                day = self.start + timedelta(days=age)
                now.now.return_value.date.return_value = day
                backup.main()
            sets = data / "backups/vmbackup/sets"
            self.assertEqual(sorted(p.name for p in sets.iterdir()), ["2026-11-05.zip", "2026-11-06.zip"])
            archive_path = sets / f"{day}.zip"
            with zipfile.ZipFile(archive_path) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.getinfo("vm/database").compress_type, zipfile.ZIP_DEFLATED)
            original_stamp = archive_path.stat().st_mtime_ns
            self.assertEqual(len(self.store.dates()), 3)
            backup.main()
            self.assertEqual(archive_path.stat().st_mtime_ns, original_stamp)
            args = Namespace(local=None, node="test", s3="s3://test", full=None, through=None,
                             output=self.root / "remote-recovery")
            for local in (False, True):
                if local:
                    args.local = archive_path
                    args.output = self.root / "local-recovery"
                restore.restore(args)
                self.assertEqual((args.output / "site/key").read_text(), "original")
                self.assertEqual((args.output / "storage/database").read_text(), str(day))
                with sqlite3.connect(args.output / "state/grafana/grafana.db") as db:
                    self.assertEqual(db.execute("select name from users").fetchone(), ("operator",))
                with self.assertRaisesRegex(ValueError, "new recovery"):
                    restore.restore(args)


@contextmanager
def change_directory(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)
