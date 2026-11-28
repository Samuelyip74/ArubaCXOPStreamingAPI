# Runtime operations

Use this guide after [production installation](Deploy.md). Production commands use Bash in `/opt/cxop` on a Linux VM, with permission to run Docker and manage the project files. They assume the deployment guide’s `SITE=./site`, `DATA=./data` and Linux `COMPOSE_FILE=compose.yaml:.workspace-build/compose.json`. Substitute your actual storage paths if you changed them. Commands affect only the host where you run them. The [local emulator commands](#local-emulator) use a separate Compose project.

**Pacemaker deployments:** cluster ownership controls Grafana and all collectors. Use the cluster operations below for restarts, takeover and configuration changes. Direct Compose role changes and the manual failover procedure apply to the standalone deployment.

## Check the system

```bash
cd /opt/cxop
hostname
grep '^ROLE=' .env
docker compose config -q
docker compose config --services
docker compose ps --all
systemctl list-timers cxop-backup.timer
df -h data/storage data/workspaces
```

The first production workspace uses service `collector`; subsequent ones use `collector-<workspace-id>`. To check the identity and effective role of a **running** collector, use its service name:

```bash
svc=collector
docker compose exec -T "$svc" printenv CXOP_WORKSPACE ROLE
docker compose logs --since=15m --tail=100 "$svc"
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health
docker compose exec -T storage wget -qO- 'http://127.0.0.1:8428/api/v1/query?query=up'
```

In Grafana **Explore → CX-OP**, check `sum by(workspace)(cxop_active)`. Expect one active collector for each workspace when both nodes are reachable. Cross-check `up{job="collector"}` on both VMs; a missing target can hide a second active process.

## Restart, reload or stop services

| Task on this VM | Command | What to check |
|---|---|---|
| Restart Grafana with its existing settings | `docker compose restart grafana` | Open `https://<node>:3000/login` and load Schools. |
| Apply changed Grafana environment or mounts | `docker compose up -d --no-deps --force-recreate grafana` | Check the data sources in Grafana. Provisioned dashboard JSON edits normally reload automatically. |
| Apply a workspace capture or credential change | `docker compose up -d --no-deps --force-recreate "$svc"` | Watch that workspace’s discovery, connections and decode counts. A restart of an active stream introduces a potential source gap. |
| Restart the local query/write gateway | `docker compose restart gateway` | Verify peer reachability and pending writes on both nodes. |
| Restart one storage replica | `docker compose restart storage` | First confirm the peer serves queries and the active outbox has headroom. Check backlog drains after restart. |

To stop the whole installation, demote the active host as described under [failover](#failover-and-failback). Keep both storage instances and writers running until `cxop_pending_samples` reaches zero for reachable destinations. Record outstanding counts for any unavailable replica. Once any running backup finishes, run `systemctl stop cxop-backup.timer` and `docker compose stop` on both hosts. To resume, start both in standby with `docker compose up -d`, verify scrapes, activate one host, and run `systemctl start cxop-backup.timer` on each. Keep persistent volumes, outboxes and bind-mounted data in place.

## Grafana password rotation

Edit `GRAFANA_ADMIN_PASSWORD` in the host?s private root `.env`. On an existing database, recreate Grafana and explicitly update the stored admin password. Run the following on the intended production node. For the local emulator add `-f compose.emulator.yaml` after `docker compose` in both commands.

```bash
docker compose up -d --no-deps --force-recreate grafana
docker compose exec -T grafana sh -ec 'printenv GF_SECURITY_ADMIN_PASSWORD | grafana cli --homepath /usr/share/grafana --config /etc/grafana/grafana.ini admin reset-admin-password --password-from-stdin'
```

This targets the original administrator (user ID 1). Sign in to verify. Use Grafana account settings for a username change and then update `GRAFANA_ADMIN_USER` to match. Restrict access to `.env` and to Docker administration: Docker administrators can inspect container environment variables. VictoriaMetrics, HAProxy and the collector use the private network and pipeline certificates. External Loki and backup storage use their provider-issued credentials.

## Add a workspace or school

**A workspace needs configuration on both VMs.** Append its entry to `site/workspaces.json`, keeping existing IDs and ordering stable. Use the same new ID on both nodes and separate credentials for each workspace. Follow [workspace configuration](Deploy.md#multiple-source-workspaces) for endpoint fields, OAuth or bearer-token files and CA trust. Start with `stream_enabled: false` to verify REST discovery first.

```bash
cd /opt/cxop
read -rp 'New workspace ID: ' ws
[[ "$ws" =~ ^[a-z][a-z0-9-]*$ ]] || exit 1
cap="site/workspaces/$ws/capture"
install -d -m 0700 "$cap"
install -d -m 0700 -o 10001 -g 10001 "data/workspaces/$ws/outbox"
nano site/workspaces.json
# Install this workspace's credential and CA files in "$cap" before continuing.
setfacl -Rm u:10001:rX "$cap"
.venv/bin/python tools/workspaces.py site/workspaces.json
chmod 0644 .workspace-build/{inventory.json,scrape.yml,haproxy.cfg}
docker compose config -q
docker compose config --services
```

Apply on the **standby first**, then on the active host. The renderer updates file-mounted HAProxy routes, scrape targets and Grafana inventory provisioning. Refresh those consumers even when the Compose service definitions look unchanged. On each node:

```bash
docker compose up -d --build
docker compose up -d --no-deps --force-recreate gateway storage grafana
docker compose ps
```

Wait for the first node to recover before changing the second. Verify `up{job="collector",workspace="<id>"}`, `cxop_inventory_last_success_seconds{workspace="<id>"}` on the active collector, and the Schools workspace dropdown. To enable WSS, install the verified capture configuration and decoder bundle, render the overlay again, and recreate the affected collector on each VM following [production commissioning](Deploy.md#8-enable-real-wss-telemetry).

**A school in an existing workspace is discovered from Aruba.** Assign APs to the correct site in Central. The next successful daily inventory refresh picks up new sites, AP names and site moves. A collector restart reuses its persisted inventory schedule. Check the school’s roster in Explore with `cxop_inventory_ap_info{workspace="<id>",site_id="<site-id>"}`. APs absent from complete snapshots follow the 30-day retirement policy.

## Configure retention in the root .env

Set `VM_RETENTION_PERIOD=365d` on both production VMs. The production retention alert checks the required 365-day policy independently. Verify an off-host backup before shortening retention because expired samples cannot be recovered by increasing this setting later.

Apply changes on one VM at a time. Verify the first replica is healthy before applying on the second:

```bash
docker compose up -d --no-deps storage
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/metrics | grep 'flag{name="retentionPeriod"'
```

The local emulator uses `DEMO_VM_RETENTION_PERIOD=1d` for its two metrics replicas and `DEMO_LOKI_RETENTION_PERIOD=24h` for event logs (minimum 24 hours). Apply with `docker compose -f compose.emulator.yaml up -d --no-deps storage1 storage2 loki`. Production event retention is configured on external Loki. Backup retention is independent of live metrics and event retention.

## Start and verify a database backup

Run on **each production VM**. The existing 02:00 UTC systemd timer (up to 20 minutes of jitter) loads the root `.env`. The backup job writes to `BACKUP_DIR/YYYY-MM-DD` using vmbackup and the local storage snapshot API. The default directory is `./data/backups/vmbackup`. `BACKUP_RETENTION_DAYS=7` keeps today and the preceding six UTC dates. Cleanup runs after a successful local backup, including on a same-day retry. Same-day runs reuse the first completed set. Monitor space for one extra copy during staging.

Set `BACKUP_S3_URI=s3://your-bucket/optional-prefix` and a unique stable `BACKUP_NODE` on each VM to copy these files to `<URI>/cxop-vmbackup/<node>/YYYY-MM-DD/`. An empty URI enables local-only operation. Install AWS CLI on the host and provision its credentials for the systemd service. Unless overridden, an existing `site/backup-credentials` is used as the AWS shared credentials file. Uploads publish the vmbackup completion marker last, then a separate `completed/YYYY-MM-DD` marker. The next run retries unpublished local sets still inside retention. After successful uploads, it expires managed S3 sets and stale partial uploads outside the same window. A bucket with S3 Versioning needs lifecycle rules for noncurrent versions and expired delete markers; Object Lock can delay deletion. Configure lifecycle cleanup for abandoned multipart uploads as well.

On upgrade, existing S3 `BACKUP_ROOT` is recognized when `BACKUP_S3_URI` is absent. Set the new variable explicitly when migrating from other providers. Historical prefixes outside the new managed namespace retain their previous lifecycle. Local rotation continues even if S3 is unreachable. Investigate upload failures within the retention window.

```bash
cd /opt/cxop
systemctl start cxop-backup.service
systemctl show cxop-backup.service -p Result -p ExecMainStatus
journalctl -u cxop-backup.service --since=today --no-pager
stat data/status/backup.success
systemctl list-timers cxop-backup.timer
```

Expect `Result=success`, exit status zero, and a fresh marker. Verify the dated objects exist with the provider’s console or CLI. If the timer is missing, install it using [Deploy.md](Deploy.md#9-enable-scheduled-backups-and-test-recovery). VictoriaMetrics backups cover numeric telemetry. Back up Grafana’s database, configuration, PKI, schema bundles and secrets through your separate protected backup process. Quiesce Grafana or use a SQLite-consistent backup method for its database. External Loki requires its own backup.

## Restore a backup and prove it can be queried

First run a **restore drill** on an isolated Linux host with Docker, sufficient free space, provider connectivity and a protected credentials file. Use a known completed node/date prefix. The command creates a new empty restore directory. Match the image version to the deployed storage release; the commands below match the current Compose file.

```bash
read -rp 'Completed S3 backup URI including node and UTC date: ' backup_uri
read -rp 'Absolute provider credential file path: ' creds
test -r "$creds" || exit 1
restore_dir=$(mktemp -d /var/tmp/cxop-restore.XXXXXXXX) || exit 1
echo "Restore directory: $restore_dir"
docker run --rm -v "$restore_dir:/restore" -v "$creds:/creds:ro" \
  victoriametrics/vmrestore:v1.157.0 -storageDataPath=/restore \
  -credsFilePath=/creds "-src=${backup_uri:?}"
```

For a **local restore**, use this instead of the S3 restore command. Supply the absolute path of an existing completed date directory. Run on a host with the backup mounted and use a new restore directory for each drill.

```bash
read -rp 'Absolute path to completed local backup date directory: ' backup_dir
test -f "$backup_dir/backup_complete.ignore" || exit 1
restore_dir=$(mktemp -d /var/tmp/cxop-restore.XXXXXXXX) || exit 1
docker run --rm -v "$backup_dir:/backup:ro" -v "$restore_dir:/restore" \
  victoriametrics/vmrestore:v1.157.0 -src=fs:///backup -storageDataPath=/restore
```

Continue only after vmrestore exits successfully. Choose an unused local port. Query a metric known to exist **at a time covered by the backup**.

```bash
read -rp 'Source VM retention from its .env (e.g. 365d): ' restore_retention
docker run -d --name cxop-restore-check -p 127.0.0.1:18428:8428 \
  -v "$restore_dir:/storage" victoriametrics/victoria-metrics:v1.157.0 \
  -storageDataPath=/storage "-retentionPeriod=${restore_retention:?}"
curl -fsS http://127.0.0.1:18428/health
read -rp 'Historical query time (RFC3339): ' query_time
read -rp 'Known metric selector: ' selector
curl -fsSG http://127.0.0.1:18428/api/v1/query \
  --data-urlencode "query=$selector" --data-urlencode "time=$query_time"
docker stop cxop-restore-check
docker rm cxop-restore-check
```

Confirm the response contains the expected series, timestamp and value. The directory survives removal of the test container. For **production replacement**, keep the surviving node serving queries; keep the replacement fenced from query routing until validated. Stop storage on the replacement, preserve its original data directory for rollback, and mount a verified restored volume at that node’s `data/storage` with the storage service’s required ownership. Ensure the isolated reader is stopped before reusing that volume. Start replacement storage with `docker compose up -d --no-deps storage`. Verify retention, historical samples and new writes directly on that replica before restoring normal routing. Reconcile post-backup history from the healthy replica where available. Replicated writes alone do not backfill the interval since the backup. [Recovery and sizing details](deploy/RUNBOOK.md)

## Failover and failback

### Automatic cluster mode

Use [Deploy.md step 6A](Deploy.md#6a-deploy-the-automatic-two-node-cluster) for initial SBD commissioning, Pacemaker registration and ownership checks. The floating Grafana URL uses the same account database after a cluster move.

Check `pcs status --full`, `pcs stonith history` and `journalctl -u pacemaker -u corosync -u sbd --since=-30min`. On each node check `findmnt /srv/cxop-ha` and `docker ps --filter label=io.cxop.ha=active`. The group and all workspace collectors must have one owner. Users connect to the floating Grafana DNS name. The surviving node handles new REST, WSS, queued delivery, queries, alerts and its own backups.

For a planned move use `pcs node standby "$OLD_OWNER"`. Verify the group on the peer, fresh stream timestamps, the shared Grafana account and replica backlog. Use `pcs node unstandby "$OLD_OWNER"` to make the original host eligible again. For a controlled cluster application restart use `pcs resource restart cxop-app`. If fencing fails, investigate the storage paths, SBD slots and watchdog before clearing failures. Never bypass fencing to force a second owner.

For workspace or image changes, schedule a maintenance window, disable the service group with `pcs resource disable cxop-service --wait=300`, verify all cluster workloads stopped and the filesystem is unmounted. Prepare shared state exclusively as in the installation guide, update both nodes, render both with `--ha-service-host`, build the active profile, refresh storage/gateway configuration, then `pcs resource enable cxop-service --wait=300`. For shutdown, stop the group before either storage node. [Cluster installation and failure drills](deploy/ha/README.md)

### Manual Compose mode

**Planned switchover from VM1 to VM2.** Perform these steps in order. `ROLE` applies to every workspace on a host.

1. On VM2, verify `ROLE=standby`, healthy storage/gateway and installed credentials and bundles. Record current source timestamps and pending samples.
2. On VM1, edit `/opt/cxop/.env` to set `ROLE=standby`. Run `docker compose up -d` to apply the changed role to every collector. Verify the running roles directly using the commands below. Leave standby writers draining.
3. After verifying VM1 is demoted and its source sessions closed, change VM2 to `ROLE=active` and run `docker compose up -d` there. Verify VM2 discovery and enabled connections; confirm new samples on both replicas and one active collector per workspace.
4. Record the handover time and observed source gap. To fail back, repeat with the node names reversed.

Run this on a reachable host to inspect all configured collectors:

```bash
for svc in $(docker compose config --services | grep -E '^collector($|-)'); do
  docker compose exec -T "$svc" printenv CXOP_WORKSPACE ROLE || break
  docker compose exec -T "$svc" python -c \
    'from urllib.request import urlopen; print("\n".join(s for s in urlopen("http://127.0.0.1:9108/metrics").read().decode().splitlines() if s.startswith(("cxop_active ", "cxop_connected{", "cxop_pending_samples{"))))' || break
done
```

**If VM1 is unreachable**, fence it first through the hypervisor (power off and disable unattended restart) or independently block its egress to all source APIs and issuers. Verify the fence out of band. Promote VM2 only after exclusive ownership is established. On VM1’s return, set standby and apply it before restoring source access. Two VMs cannot elect an active collector safely during a partition. Grafana’s storage query failover does not promote ingestion.

## Troubleshoot production

| Symptom | First check | Next action |
|---|---|---|
| Container exits or is unhealthy | `docker compose ps --all`, then `docker compose logs --tail=100 SERVICE` using the failed service name | Verify bind mounts, permissions, disk space, certificate SANs and container-readable CA files. Validate Compose with `config -q`. |
| School dropdown empty | Check `cxop_active`, `up{job="collector"}` and `cxop_inventory_last_success_seconds` for the workspace in Explore | Check REST URL, OAuth issuer, credentials, permission to list APs and pagination. Once inventory succeeds, allow the next scrape. |
| Inventory works, stream charts empty | Check `cxop_connected{topic="ap-monitoring"}` and `increase(cxop_messages_total{outcome="decoded"}[10m])` | Verify workspace streaming flag, WSS path/event types, CA trust and schema manifest. Run the [offline capture preflight](Deploy.md#8-enable-real-wss-telemetry). |
| Numeric panels work, event tables empty | Check the selected time range and workspace, then Grafana’s **CXOP alerts** data source | Verify the relevant stream, feature settings, external Loki push URL, writer token, query authorization and retention. |
| Samples delayed or only one replica current | Compare `cxop_pending_samples` and `cxop_oldest_seconds` per target. Run `df -h data` on both hosts | Check gateway TCP 8443, mutual TLS and storage free space. Query each replica locally. Preserve pending outbox files during recovery. |
| Grafana rejects login | Confirm which VM URL you opened | Each production VM owns its account database. Check the private root `.env` and the password rotation procedure above. |
| Backup age rising | Check timer, journal and marker using the backup commands above | Verify access to the external node/date destination and that local storage can create a snapshot; rerun the service after repair. |

For a numeric check that bypasses Grafana query failover, run on **each VM**, using the same encoded query and time. This example checks scrape health:

```bash
docker compose exec -T storage wget -qO- 'http://127.0.0.1:8428/api/v1/query?query=up'
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/metrics | grep 'flag{name="retentionPeriod"'
```

## Local emulator

From the checkout root on the demo host, use the emulator Compose file explicitly. Restart only the component being diagnosed.

```sh
docker compose -f compose.emulator.yaml ps
docker compose -f compose.emulator.yaml restart grafana
docker compose -f compose.emulator.yaml logs --tail=80 collector
docker compose -f compose.emulator.yaml exec -T emulator python /demo/check.py
```

Open [Schools](http://127.0.0.1:3300/d/cxop-schools) for Viewer access or use the [emulator admin login instructions](README.md#try-the-local-ap-emulator). Stop with `docker compose -f compose.emulator.yaml stop`; resume with `docker compose -f compose.emulator.yaml up -d`. The production backup timer and two-VM promotion procedure apply to the production stack.
