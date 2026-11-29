---
title: S3 Backup and Restore
---

Use S3 recovery after loss of the local backup disk or when the required recovery point is an off-host full plus later database deltas. The full establishes the configuration date. The final verified delta establishes the database date.

## Configure the source node

Set the following values in the private `/opt/cxop/.env` on each VM. Assign a distinct, stable `BACKUP_NODE` to each publisher.

| Setting in the node's `.env` | Example |
|---|---|
| `BACKUP_S3_URI` | `s3://your-bucket/telemetry` |
| `BACKUP_NODE` | `vm1` on VM1 and `vm2` on VM2 |
| `BACKUP_S3_FULL_INTERVAL_DAYS` | `7` |
| `BACKUP_S3_DAILY_DELTA` | `true` |
| `BACKUP_S3_RETENTION_DAYS` | `30` |

Keep recovery credentials independently accessible. Each completed point under `cxop-vmbackup/<node>/chains/<full-date>/<point-date>/` has both `payload.tar` and `manifest.json`. Expiration removes whole chains so retained deltas keep their base.

## Publish and check a recovery point

1. Install the AWS CLI and the [backup timer](local-backup.md#create-and-verify-a-local-full) on both VMs. Configure the AWS region for the service. Grant its identity bucket listing and scoped object read, write, multipart-upload and delete permissions. Supply credentials through an instance role or the protected `SITE/backup-credentials` file.
2. On the source VM, run the service and inspect its result.

```bash
cd /opt/cxop
systemctl start cxop-backup.service
systemctl show cxop-backup.service -p Result -p ExecMainStatus
journalctl -u cxop-backup.service --since=today --no-pager
```

3. From a host with backup read access, list the recovery points. Substitute the configured bucket, prefix and source node.

```bash
aws s3 ls s3://your-bucket/telemetry/cxop-vmbackup/vm1/chains/ --recursive
```

4. Verify the payload and manifest under the first full date. After the next successful daily delta, check for a later point under that same full-date prefix.

## Recover the latest published data

On the isolated recovery host, reinstall the release and restore using the original bucket prefix and node name.

```bash
cd /opt/cxop
python3 deploy/restore.py --s3 s3://your-bucket/telemetry --node vm1 \
  --output /var/tmp/cxop-recovered
```

For a specific point, add `--full YYYY-MM-DD --through YYYY-MM-DD`. Read the reported full and final database dates. Query a known sample newer than the full to prove the delta restored. A missing link or checksum failure stops recovery before the output is published. Follow the [full recovery drill](runbooks/Backup.md#recover-after-a-reinstall) for permissions, queue handling and cutover.

Use the [replacement host cutover steps](local-backup.md#put-the-recovered-files-back-into-service) to reinstall the recovered configuration and database. Verify Grafana and site settings from the full date and database history through the reported final delta.

The S3 full snapshot supplies the browser certificate at snapshot time. On a replacement host, follow the [TLS recovery procedure](runbooks/Backup.md#recover-browser-tls-on-a-replacement-node) to verify expiry and resume renewal.
