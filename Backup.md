# Grafana for Aruba Streaming API backup and recovery

Select a recovery source according to the required configuration and database dates. Each node creates an independent recovery history.

| Recovery source | Configuration restored | Database restored |
|---|---|---|
| Local full ZIP | Configuration captured on the selected UTC date | Database snapshot from the same full |
| S3 full with subsequent deltas | Configuration in the selected full | Database advanced through the last selected, verified delta |

With a seven-day S3 full interval, a Sunday full followed by six successful daily deltas can restore Sunday's configuration and Saturday's database. The next full starts an independent recovery chain.

## Settings

Configure the backup job in `/opt/cxop/.env` on each source VM. Use literal values suitable for a systemd environment file. Changes take effect on the next service invocation.

| Setting | Default | Effect |
|---|---|---|
| `BACKUP_DIR` | `DATA/backups/vmbackup` | Persistent local destination, separate from live storage and configuration. |
| `BACKUP_RETENTION_DAYS` | `7` | Keep today's local full and the preceding six UTC dates. Minimum 1. |
| `BACKUP_S3_URI` | Empty | Set a bucket and optional prefix, e.g. `s3://your-bucket/telemetry`, to enable uploads. |
| `BACKUP_NODE` | Hostname | Unique, stable source identity per VM. Use the original value at recovery. Only one host may publish to a node prefix. |
| `BACKUP_S3_FULL_INTERVAL_DAYS` | `7` | Start a new full chain when this many UTC dates have elapsed since its base. Minimum 1. |
| `BACKUP_S3_DAILY_DELTA` | `true` | Upload a database delta on intervening days. Set `false` for periodic S3 fulls only. |
| `BACKUP_S3_RETENTION_DAYS` | `30` | Keep chains with a recovery point inside this UTC window, and always keep the newest chain. Minimum 1. |

Install the [systemd service and timer](Deploy.md#9-enable-scheduled-backups-and-test-recovery) on each node. The normal run is 02:00 UTC plus up to 20 minutes. A missed run can take a snapshot when the timer resumes. It cannot recreate the database as it stood on a missed day.

## What a full contains

| Contents | Recovery point |
|---|---|
| VictoriaMetrics snapshot of the local replica, created with the running storage service's snapshot API and the pinned vmbackup image | Full date, advanced by database deltas |
| SQLite online copies of the local collector outboxes, including their cursors and inventory | Full date, advanced by database deltas where the source has access |
| Private project `.env`, configured project-relative Compose files, `config/production`, generated `.workspace-build` when present, and the complete configured `SITE` tree, including workspace inputs, capture schemas, credentials and PKI | Full date |
| Grafana SQLite database when present, including accounts and dashboard settings | Full date, as part of application configuration |

The full captures each database consistently at its own snapshot time. Schedule configuration edits outside the backup run. Configuration archives preserve Linux ownership, modes, ACLs and extended attributes. Site symlinks are followed, so keep their targets confined to the intended configuration. Keep separate backups for external Loki and infrastructure such as cluster fencing and host setup. Install the matching release, dependencies and container images separately.

In Pacemaker deployments only the owner of `/srv/cxop-ha` can capture shared Grafana and outbox databases. Both nodes protect their own telemetry and node configuration. Check the recovered `state.json` for the full's `shared_state_available` flag and check for the required state files. For shared-volume loss, use a backup taken by its owner. For loss of a standby, preserve the surviving cluster volume.

## Publication, cleanup and monitoring

Each daily local full is one DEFLATE-compressed ZIP at `BACKUP_DIR/sets/YYYY-MM-DD.zip`. It contains the configuration archives, database files and SHA-256 manifest. The job assembles the ZIP in staging and publishes the dated file only after closing it. You can copy this single file to the recovery host. Local cleanup removes expired managed sets after a successful local backup. Repeating the job on the same UTC day reuses that day's full.

S3 recovery points live under `BACKUP_S3_URI/cxop-vmbackup/BACKUP_NODE/chains/FULL-DATE/POINT-DATE/`. A full contains the same files as its local copy. A delta contains new or changed database files relative to the previous published point. Its manifest also describes the complete database file list, so recovery handles deletions and compaction. A changed file is transferred in full. Heavy database churn can therefore produce a large delta.

Each completed S3 full or delta consists of two objects. The tar bundle uses no additional compression. For example, recovery from one full and two deltas reads six objects. The restore script fetches them automatically.

The job uploads `payload.tar` first and publishes `manifest.json` last. A payload alone is incomplete. After an outage the job processes remaining local fulls in date order and can build the next delta directly against the last published state. Dates that expired locally during the outage have no individual recovery point. S3 cleanup expires whole chains only after a successful publication pass. A full may therefore outlive the nominal retention period to support later deltas. During backup, allow space for the retained ZIPs, an uncompressed snapshot and its new ZIP. During S3 publication, allow space for the temporary upload tar.

Use encrypted local and remote storage and tightly restricted access. A full contains administrator credentials and node keys. Keep recovery access to S3 independently of the backups. The job uses the host AWS CLI credential chain, including the optional `SITE/backup-credentials` shared credentials file. Scope bucket list and object read, write, multipart-upload and delete permissions to the appropriate bucket and node prefix. Bucket lifecycle policies must preserve every object of retained chains. With versioning, manage noncurrent versions and expired delete markers separately. Configure cleanup for abandoned multipart uploads.

```bash
cd /opt/cxop
systemctl start cxop-backup.service
systemctl show cxop-backup.service -p Result -p ExecMainStatus
journalctl -u cxop-backup.service --since=today --no-pager
stat data/status/backup.success
systemctl list-timers cxop-backup.timer
```

Substitute your configured `DATA` path for `data`. The success timestamp advances after all configured work succeeds. If S3 fails, the completed local backup remains available. Correct the reported error and rerun the service.

## Recover after a reinstall

1. Prepare an isolated Linux host with the matching project release, Python 3.12+, GNU tar, Docker and `victoriametrics/vmrestore:v1.157.0`. For S3 recovery install the AWS CLI and set its region and read credentials independently, for example using `AWS_PROFILE` or an absolute `AWS_SHARED_CREDENTIALS_FILE`. Run as root so restored configuration retains its ownership and ACLs. Use a private recovery disk with room for the reconstructed full, one downloaded payload and the restored storage volume.
2. From the reinstalled checkout run **one** of the following commands. The output path must be new and its parent must already exist. Replace the URI, node and dates with values from your installation.

```bash
cd /opt/cxop

# Latest successfully published database state for this node.
python3 deploy/restore.py --s3 s3://your-bucket/telemetry --node vm1 \
  --output /var/tmp/cxop-recovered

# Choose a specific full and replay its chain up to an inclusive UTC date.
python3 deploy/restore.py --s3 s3://your-bucket/telemetry --node vm1 \
  --full 2026-11-01 --through 2026-11-04 --output /var/tmp/cxop-point

# Recover a standalone local full.
python3 deploy/restore.py --local /opt/cxop/data/backups/vmbackup/sets/2026-11-04.zip \
  --output /var/tmp/cxop-local
```

For local recovery, pass the ZIP directly to `--local`. The script unpacks it into private temporary storage, checks its file list and SHA-256 checksums, and runs vmrestore. Allow disk space for both the unpacked full and the recovered data.

Find available full and point dates with `aws s3 ls s3://your-bucket/telemetry/cxop-vmbackup/vm1/chains/ --recursive` and look for completed manifests. With only `--through`, the script chooses the newest eligible full and stops at the latest published point on or before that date. With `--full` it stays within the selected chain. Set both dates to the full date for full-only recovery.

3. Check the reported configuration and database dates. The script verifies parent links and file checksums, reconstructs the selected snapshot, then runs vmrestore. It logs each verified S3 date. A missing required payload, broken link or corrupt file aborts recovery before publishing the output directory. Use an earlier verified point if necessary.
4. Query a known historical AP sample from the recovered `storage/` using the [isolated reader commands](Runtime.md#restore-a-backup-and-prove-it-can-be-queried). For a delta drill, select a sample newer than the full. Check that `project/.env`, `site/`, and the expected workspaces, certificates and Grafana database belong to the source node.
5. For cutover, fence the replacement from production routing and writers. Stop its backup timer and affected services. Preserve existing directories for rollback. Copy `project/.` into the matching checkout and `site/.` into the restored `SITE` path with ownership, modes and ACLs preserved (for example, `rsync -aAX` as root). Place the recovered `storage/` at `DATA/storage`. Review node addresses, mounts, secrets and role in the recovered `.env` before startup.
6. Place recovered `state/grafana/grafana.db` and `state/.../outbox/outbox.sqlite` in fresh corresponding directories under `DATA` (or the exclusively mounted HA volume for a shared-state recovery). Give Grafana's data directory and database to UID/GID 472 and outbox directories and files to UID/GID 10001 with standard Docker UID mapping. Restore storage service ownership per [Deploy.md](Deploy.md). Preserve a healthy shared volume during a node rebuild. Recovered outboxes can resend pending data, so verify workspace and recipient identities before enabling writers.
7. Bring up the replacement in standby using the installed [deployment procedure](Deploy.md). Verify historical data and new writes against that replica, Grafana login, workspace configuration, PKI access and queue progress. Return it to routing and enable its backup timer after verification. Use the cluster procedure for HA-managed services.

## Upgrading existing installations

Existing full directories under `BACKUP_DIR/sets/YYYY-MM-DD/` remain valid inputs to `--local` and expire under normal retention. If a full directory already exists for today when upgrading, the job reuses it and writes the next day's full as a ZIP.

The first upload in the new `chains/` namespace starts a full. An explicitly empty `BACKUP_S3_URI` selects local-only mode. When that variable is absent, the service still accepts the previous S3 `BACKUP_ROOT`. Older database-only local sets directly beneath `BACKUP_DIR` age out under the local retention setting. Older S3 date prefixes remain available under their original names and need their original retention policy. For those legacy sets, use the pinned vmrestore image with the completed old directory or S3 date prefix as its source and an empty storage destination. Recover their configuration from your previous configuration backup.

Delivered AP syslog records reside in external Loki and follow its retention and backup policy. The collector buffers pending accepted syslog batches in the workspace outbox before delivery.

## Recover browser TLS on a replacement node

Full local ZIPs and S3 full snapshots contain the active browser chain and private key as files in the site configuration. Protect each full copy as a credential. Restore the node's matching configuration and verify certificate names and expiry before serving traffic. Database deltas do not rotate certificates. Certbot accounts, renewal settings, DNS API credentials and host timers live outside the project backup. On a rebuilt VM, recover those from the host secret store or repeat [automatic browser certificate installation](Deploy.md#automatic-browser-certificates) to reissue and enable both timers. Verify the served chain after recovery.

## VirtualBox laptop portal

Use **Backup and Restore** on each commissioned guest to download its configuration. The JSON contains the node role, replication settings, metrics retention and any emulator workspace. Restore it on a commissioned guest of the same role. Restoring VM1 can interrupt collection during container recreation. Manage portal and Grafana credentials separately and confirm the destination management IP before restoring.

To preserve telemetry, Grafana databases, keys and both replicas, shut down both laptop guests cleanly and back up their complete VirtualBox machine folders and attached disks to protected storage. Recover both guests on an isolated network before placing them back onto the bridged LAN. Keep only one copy of each role active on a given replication network.
