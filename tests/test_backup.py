"""Retention edges and publication failure handling for the production backup job."""
from datetime import date, timedelta
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.today = date(2026, 11, 28)

    def make_set(self, day):
        path = self.root / day.isoformat()
        path.mkdir()
        (path / backup.OWNED).touch()
        (path / backup.COMPLETE).touch()
        return path

    def test_seven_dates_only_and_repeat_run(self):
        for age in range(1, 9):
            self.make_set(self.today - timedelta(days=age))
        unrelated = self.root / "2024-01-01"
        unrelated.mkdir()
        with patch.object(backup.subprocess, "run", side_effect=lambda *a, **k:
                          (self.root / ".staging" / backup.COMPLETE).touch()) as run:
            for _ in range(2):
                backup.run_day(self.root, self.today, 7, "", "vm1")
        self.assertEqual(run.call_count, 1)
        self.assertEqual([p.name for p in backup.local_sets(self.root)],
                         [(self.today - timedelta(days=i)).isoformat() for i in reversed(range(7))])
        self.assertTrue(unrelated.exists())

    def test_incomplete_local_run_preserves_old_backup(self):
        old = self.make_set(self.today - timedelta(days=10))
        with patch.object(backup.subprocess, "run"), self.assertRaises(RuntimeError):
            backup.run_day(self.root, self.today, 7, "", "vm1")
        self.assertTrue(old.exists())
        self.assertFalse((self.root / str(self.today)).exists())

    def test_upload_order_and_scoped_cleanup(self):
        current = self.make_set(self.today)
        prefix = 'a/cxop-vmbackup/vm1/'
        with patch.object(backup.subprocess, 'check_output', side_effect=[
            ('["'+prefix+'completed/2026-11-21","'+prefix+'completed/2026-11-22"]').encode(),b'null'
        ]), patch.object(backup.subprocess,'run') as calls:
            backup.copy_s3([current], 's3://bucket/a','vm1', self.today-timedelta(days=6))
        commands = [call.args[0] for call in calls.call_args_list]
        self.assertEqual(commands[1][2], 'sync')
        self.assertTrue(commands[2][4].endswith('/backup_complete.ignore'))
        self.assertTrue(commands[3][4].endswith('/completed/2026-11-28'))
        deletes = [cmd[3] for cmd in commands if '--recursive' in cmd]
        self.assertEqual(deletes, ['s3://bucket/'+prefix+'2026-11-21/'])

    def test_failed_upload_keeps_local_set_and_skips_remote_pruning(self):
        current = self.make_set(self.today)
        failure = subprocess.CalledProcessError(1, 'aws')
        with patch.object(backup.subprocess,'check_output',return_value=b'[]'), patch.object(
                backup.subprocess,'run',side_effect=[None,failure]) as calls, self.assertRaises(subprocess.CalledProcessError):
            backup.run_day(self.root,self.today,7,'s3://bucket','vm1')
        self.assertEqual(calls.call_count,2)
        self.assertTrue((current/backup.COMPLETE).exists())
