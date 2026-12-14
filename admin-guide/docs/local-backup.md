---
title: Local Backup and Restore
---

For one shared VictoriaMetrics database, [native A/B rotation](runbooks/Backup.md#shared-database-backups) updates the latest backup incrementally and switches slots after a verified full every 30 days. Only legacy chain mode supports selecting an earlier date.

For two replicas use a local ZIP to recover the configuration and telemetry database captured on one node on a specific UTC date. For shared-state recovery in a Pacemaker deployment, select a backup taken while the source node owned the shared volume.

| Recovery input | Selection criterion |
|---|---|
| Source node | Match the node identity, certificates and workspace configuration to the intended replacement. |
| Backup date | Select a completed `BACKUP_DIR/sets/YYYY-MM-DD.zip` from the required date. |
| Recovery host | Provide the matching release, Docker, Python 3.12+, GNU tar, the matching vmrestore image and an empty output location on a private disk. |

## Create and verify a local full

On each node, set `BACKUP_DIR` to its backup disk and `BACKUP_RETENTION_DAYS` in the private `/opt/cxop/.env`. The default retains seven UTC dates. Leave `BACKUP_S3_URI` empty for local-only operation. Install the units and run the first backup as root:

```bash
cd /opt/cxop
install -m 0644 deploy/cxop-backup.service deploy/cxop-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cxop-backup.timer
systemctl start cxop-backup.service
systemctl show cxop-backup.service -p Result -p ExecMainStatus
systemctl list-timers cxop-backup.timer
```

Expect `Result=success`, exit status zero and a ZIP in `BACKUP_DIR/sets/`. The normal run is 02:00 UTC with up to 20 minutes of jitter. Use the same service start command for an on-demand run. A same-day retry reuses the completed full. For a failure, check `journalctl -u cxop-backup.service --since=today`.

## Restore a ZIP on a replacement host

1. Copy the selected ZIP to the isolated recovery host. Reserve space for the extracted files and restored database.
2. From the matching checkout, run the following as root. Substitute the source ZIP path and a new output directory.

```bash
cd /opt/cxop
python3 deploy/restore.py --local /opt/cxop/data/backups/vmbackup/sets/2026-11-04.zip \
  --output /var/tmp/cxop-recovered
```

3. Confirm that the command completes and reports the selected date. Inspect the recovered `project/.env` and `site/` to verify node identity. The script publishes the output directory after it verifies the archive and restores the database. For recovery prerequisites and permissions, consult the [recovery runbook](runbooks/Backup.md#recover-after-a-reinstall).

## Put the recovered files back into service

Keep the replacement isolated from query routing and stop its writers and backup timer. Preserve the previous directories for rollback. After [querying a known historical sample](runbooks/Runtime.md#restore-a-backup-and-prove-it-can-be-queried), stop the isolated reader and place the verified files as follows.

| Output | Destination |
|---|---|
| `project/.` and `site/.` | Matching checkout and configured `SITE` directory. Preserve ownership and ACLs. Review addresses, certificates and role before starting. |
| `storage/` | Replacement node's `DATA/storage` directory with the ownership required by the storage container. |
| `state/grafana/grafana.db` and outbox files | Fresh corresponding directories under `DATA` in manual mode. For shared-state loss in HA, recover the owner's backup to the exclusively mounted shared volume. Preserve a healthy shared volume during a standby rebuild. |

Check Grafana and outbox ownership (UIDs 472 and 10001 with standard Docker mapping). Bring up the replacement in standby and verify old and new samples, Grafana login, workspace identity and queue progress before restoring routing or capture.

After rebuilding a VM, restore the node's browser certificate and reestablish automatic renewal using the [TLS recovery procedure](runbooks/Backup.md#recover-browser-tls-on-a-replacement-node).
