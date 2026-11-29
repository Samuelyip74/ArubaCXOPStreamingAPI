---
title: S3 Backup and Restore
---

The first upload for a node is a full recovery point. Between periodic fulls the timer can upload daily database changes. The selected full supplies the recovered configuration, including Grafana settings. Subsequent deltas advance the database to the latest selected point.

| Setting in the node's `.env` | Example |
|---|---|
| `BACKUP_S3_URI` | `s3://your-bucket/telemetry` |
| `BACKUP_NODE` | `vm1` on VM1 and `vm2` on VM2 |
| `BACKUP_S3_FULL_INTERVAL_DAYS` | `7` |
| `BACKUP_S3_DAILY_DELTA` | `true` |
| `BACKUP_S3_RETENTION_DAYS` | `30` |

Install the AWS CLI and configure credentials for the timer. Keep independent read credentials for recovery. Each completed point under `cxop-vmbackup/<node>/chains/<full-date>/<point-date>/` has both `payload.tar` and `manifest.json`. Expiration removes whole chains so retained deltas keep their base.

## Recover the latest published data

On the isolated recovery host, reinstall the release and restore using the original bucket prefix and node name.

```bash
cd /opt/cxop
python3 deploy/restore.py --s3 s3://your-bucket/telemetry --node vm1 \
  --output /var/tmp/cxop-recovered
```

For a specific point, add `--full YYYY-MM-DD --through YYYY-MM-DD`. Read the reported full and final database dates. Query a known sample newer than the full to prove the delta restored. A missing link or checksum failure stops recovery before the output is published. Follow the [full recovery drill](runbooks/Backup.md#recover-after-a-reinstall) for permissions, queue handling and cutover.
