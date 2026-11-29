---
title: Local Backup and Restore
---

Each node produces one full ZIP per UTC date. The ZIP includes that node's configuration and VictoriaMetrics snapshot, along with accessible Grafana and collector SQLite state. In HA mode, select a backup taken on the shared-volume owner when recovering shared state.

1. Set `BACKUP_DIR` and `BACKUP_RETENTION_DAYS` in the node's private `.env`. The default keeps seven UTC dates. [Install the timer](runbooks/Deploy.md#9-enable-scheduled-backups-and-test-recovery) on each VM.
2. Run `systemctl start cxop-backup.service`. Check `journalctl -u cxop-backup.service --since=today` and locate `BACKUP_DIR/sets/YYYY-MM-DD.zip`. Protect it as you would the credentials it contains.
3. Copy the ZIP to an isolated Linux recovery host with the matching release, Docker, Python and vmrestore image. Run as root, replacing the example date and choosing a new output directory.

```bash
cd /opt/cxop
python3 deploy/restore.py --local /opt/cxop/data/backups/vmbackup/sets/2026-11-04.zip \
  --output /var/tmp/cxop-recovered
```

The script extracts the ZIP, checks the manifest and file checksums, and restores the database under `storage/`. Verify the recovered `project/.env`, site configuration and a known historical AP sample. Follow the [recovery and cutover procedure](runbooks/Backup.md#recover-after-a-reinstall) before placing recovered data or queues into service.
