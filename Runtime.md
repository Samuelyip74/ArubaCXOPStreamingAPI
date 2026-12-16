# Grafana for Aruba Streaming API runtime operations

Release baseline: [Version 1.0.0 build 10 (unreleased)](release-note/2026-11-29-1.0.0-build-10.md).

Use these procedures on a commissioned production pair. Run commands from `/opt/cxop` in Bash with permission to administer Docker and the installed files. Examples assume `SITE=./site`, `DATA=./data` and the Linux Compose file list `compose.yaml:.workspace-build/compose.json`. Substitute the installed paths when they differ.

| Environment | Service control |
|---|---|
| Shared database HA | Pacemaker owns the three filesystems, floating address, collectors, gateway, Grafana and VictoriaMetrics. Follow [shared database operations](#shared-database-operations). |
| Pacemaker | Manage Grafana and collectors through the cluster resource group. Manage storage and the gateway on each node with Compose. |
| Manual promotion | Apply the host role in the private `.env` and verify peer state before enabling capture. |

## Shared database operations

These commands replace replica operations for the [shared database installation](Deploy.md#shared-database-installation). On both nodes inspect placement. Exactly one host should own all three filesystems and both container labels in steady state. Compare UUIDs against `site/shared-storage.json`. The standby should show no active services or mounts for these paths.

```bash
cd /opt/cxop
pcs status --full
for path in /srv/cxop-ha /srv/cxop-queue /srv/cxop-data; do
  findmnt --mountpoint "$path" -o TARGET,SOURCE,UUID
done
docker ps --filter label=io.cxop.ha=active
docker ps --filter label=io.cxop.ha=database
```

On the owner verify `df -B1 /srv/cxop-data /srv/cxop-queue /srv/cxop-ha`. Query an earlier AP sample through Grafana and confirm new timestamps. Expect one `up{job="storage"}` at the service DNS name and one `target="shared"` write destination per workspace. The gateway readiness check only tests the proxy. Check VictoriaMetrics separately with `docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health`.

Use `pcs resource restart cxop-db` for a database-only restart and `pcs resource restart cxop-service` for a complete group restart. For a planned move use `pcs resource move cxop-service "$OTHER_NODE" --wait=1200`, verify placement and remove any remaining move constraint with `pcs resource clear cxop-service`. Before maintenance let active backups finish. A database stop cancels a running backup. Retry it on the healthy owner. For a full shutdown disable `cxop-service` and verify all mounts and the VIP are released before stopping the cluster. On return verify iSCSI sessions, multipath and fencing before enabling the group. Never force a second mount or manually start a profiled service.

### Queue and database acceptance

| Measurement | Warning | Critical |
|---|---:|---:|
| Database filesystem used | 70% | 80% |
| Queue filesystem used | 60% | 80% |
| Workspace outbox occupied pages | 60% | 80% |
| Oldest undelivered sample | 15 minutes | 60 minutes |

The generated Grafana rules use `vm_free_disk_space_bytes`, `vm_total_disk_space_bytes`, `cxop_outbox_free_bytes`, `cxop_outbox_total_bytes`, `cxop_outbox_utilization_ratio` and `cxop_oldest_seconds`. Investigate any increase in `cxop_dropped_samples_total`. Use independent host/SAN monitoring for path loss, unavailable storage and database outages. Grafana cannot evaluate these metrics while its only data source is down.

On an isolated pair, stop only the database with `pcs resource disable cxop-db --wait=300`. Confirm capture continues and the outbox grows. Inspect the collector directly during the outage with `docker compose exec -T collector python -c 'import urllib.request as u; print(u.urlopen("http://127.0.0.1:9108/metrics").read().decode())'`. Repeat for named collectors. Resume with `pcs resource enable cxop-db --wait=1200`. Verify pending samples drain, no drops occur and historical and new samples are queryable. Test a planned move, owner loss, path loss and failed fencing before production.

Multiply each workspace's peak occupied-page growth per second by 172,800 to estimate a 48-hour backlog. Include existing occupied pages, other queues and overhead. Compare against its rendered cap. A 24-hour backlog must drain in four hours while new input continues to meet the recovery target. This requires sustained delivery of at least seven times average ingestion for steady traffic. Validate with representative data before commissioning. Neither duration is guaranteed. Queue exhaustion, collector downtime or loss of the queue SAN can cause data loss.
| Local emulator | Use the [emulator commands](#local-emulator) with its separate Compose project. |

For initial setup, follow [Deployment](Deploy.md). When diagnosing access or scrape failures, check the relevant source, destination and port against the [firewall matrix](admin-guide/docs/firewall-ports.md).

The **System architecture** diagram in the guide's Introduction shows syslog admission and Loki delivery alongside the independent metric replicas. For a blank AP log panel, trace the sender address, workspace outbox and Loki query in that order. During failover, check the cluster owner and each node-local replica separately.

For panel definitions and investigation examples, open **Administrator Guide → How to Use the System → Use Grafana**. When recording an incident, include the workspace, school, AP identifier, dashboard time range and the relevant series labels.

## Open the administrator guide

Browse to `https://<node-DNS>:8444/` on the operator network. Substitute `DOCS_PORT` when configured. The `admin-guide` service runs independently on both production nodes. Check it with `docker compose ps admin-guide` and `docker compose logs --tail=30 admin-guide`. After installing a new release, rebuild the guide on each VM with `docker compose up -d --build --no-deps admin-guide`. The automatic certificate publisher reloads nginx after rotation. For an operator-managed certificate, validate the new pair and run `docker compose exec -T admin-guide nginx -t && docker compose exec -T admin-guide nginx -s reload`.

If the page is unavailable, run `docker compose ps --all admin-guide` and check the service logs. An nginx certificate-loading error can mean `SITE/grafana/server.crt` or `server.key` is a directory. On a production host, verify both paths resolve to readable PEM files for the installed node, then recreate the guide with `docker compose up -d --force-recreate --no-deps admin-guide`. On a workstation using the [local overlay](Deploy.md#10-operate-and-hand-over), open `http://127.0.0.1:8444/` on the same machine. Substitute the configured `DOCS_PORT` in either URL.

Use the **Getting Started** readiness record to verify a replacement VM's physical IP, persistent disk mounts and node identity. The cluster creation and SBD initialization steps apply only to a new deployment; rejoin an existing pair through its recovery procedure. Use **Component References / Installed procedures** for the full procedures shipped with the running release. To review an upgrade, open the target build under **Production Release Notes**. Read **New features** for operational changes and **Known issues** for affected configurations and workarounds. Use **Change Log** for the dated entries. If a newly checked-out entry is missing, rebuild the guide on each node and refresh the page.

## Apply a new build or release

Follow [Upgrade an Installed System](admin-guide/docs/upgrades.md). Use the guide-only path for documentation builds and the deployment-mode procedure for changes to application images, dependencies or storage.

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

For a **Pacemaker full-pair shutdown**, stop both backup timers and wait for active backups to finish. Record pending writes. Disable the group once with `pcs resource disable cxop-service --wait=300`, verify the shared mount and IP are released, then run `pcs cluster stop --all`. Stop Compose on each VM before powering it off. After boot, verify storage mounts and run `docker compose up -d --wait storage gateway admin-guide` on both. Start the cluster if stopped, enable the service group once, verify exclusive ownership, and resume the backup timers.

**Manual deployment.** To stop the whole installation, demote the active host as described under [failover](#failover-and-failback). Keep both storage instances and writers running until `cxop_pending_samples` reaches zero for reachable destinations. Record outstanding counts for any unavailable replica. Once any running backup finishes, run `systemctl stop cxop-backup.timer` and `docker compose stop` on both hosts. To resume, start both in standby with `docker compose up -d`, verify scrapes, activate one host, and run `systemctl start cxop-backup.timer` on each. Keep persistent volumes, outboxes and bind-mounted data in place.

## Verify AP syslog

On the active host, run `docker compose port --protocol tcp collector 6514` for TLS or `docker compose port --protocol udp collector 5514` for UDP. Substitute the workspace service name. In HA, use the floating service DNS name. In manual mode use the active node and update the destination after promotion.

Verify the TLS chain and DNS name from the AP network using the AP's trust bundle. Substitute the site's actual DNS name and port. For mutual TLS also supply `-cert client-chain.pem -key client.key` using an authorized test identity. A successful handshake verifies transport trust. Log admission additionally checks the peer's IP against discovery.

```bash
openssl s_client -connect telemetry.example.com:6514 -servername telemetry.example.com \
  -verify_hostname telemetry.example.com -verify_return_error -CAfile issuing-ca.pem </dev/null
```

1. Generate a recognizable event on a discovered AP that forwards syslog. In **Grafana → Schools**, select its workspace and school, click its name and expand **Logs → AP syslog**. Set the time range around receipt. Read severity, facility number, observed sender and message. The panel shows up to 1,000 newest matching entries.
2. In **Explore → CX-OP**, query `cxop_syslog_tls_messages_total` for TLS messages or `cxop_syslog_datagrams_total` for UDP on the active collector. The `queued` count means accepted for delivery. The `unmatched` count includes unknown and ambiguous source addresses. A test message from an unregistered host must increment this counter without appearing in Loki. `invalid` covers malformed priority, empty or oversized messages from matched senders. `queue_full` indicates insufficient outbox capacity. Counters appear after the first occurrence of each outcome.
3. If no datagrams arrive, check AP forwarding, configured transport and port, TLS trust, octet-counted framing, source-preserving routing and firewall rules. When `unmatched` rises, verify workspace, current AP management address and discovery freshness. Membership comes from the latest complete inventory, which must be less than 48 hours old. APInfo-derived addresses expire after 24 hours. An AP absent from the latest snapshot is ineligible even while its dashboard inventory row is retained.
4. If `queued` rises but the panel is empty, inspect the collector logs for `syslog_write_retry`, check the Loki write credentials and Grafana's **CXOP alerts** query data source. In Explore, use `{source="cxop_syslog",workspace="YOUR_WORKSPACE"} | json | ap = "YOUR_AP_ID"`. Loki controls delivered log retention and backup. During an outage the separate persistent syslog queue retries delivery up to the local capacity limit.

The first-boot wizard sets the portal password separately from Grafana. After applying the wizard, sign in as `admin` with the portal password. To change it later, open **System Settings → Portal administrator**.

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

**Single shared database.** Check that `pcs status --full` places `cxop-backups` with `cxop-db` and verify the backup UUID with `findmnt --mountpoint /srv/cxop-backup -o TARGET,SOURCE,UUID`. On the owner run the commands below. A same-day run rechecks the published backup. A broken dependency triggers a new full. A failed attempt retries after 15 minutes, with four starts allowed in two hours. After correcting a persistent failure, use `systemctl reset-failed cxop-backup.service` before starting again. During a controlled move let backups finish first. An interrupted job can be rerun on the new owner.

```bash
systemctl start --no-block cxop-backup.service
systemctl show cxop-backup.service -p ActiveState -p Result -p NRestarts
journalctl -u cxop-backup.service --since=today --no-pager
stat /srv/cxop-ha/status/backup.success
python3 -m json.tool /srv/cxop-backup/vmbackup/native/CURRENT
```

For the default `BACKUP_SHARED_MODE=native-ab`, check `slot`, `base` and `date` against the journal after successful completion. Expect a full in A, daily incremental updates and a verified full in B after 30 UTC days. Confirm the old image retires after publication. Monitor free space, job duration and the age of `date` even when the service is running. [Restore the latest native backup](Backup.md#restore-the-latest-native-backup) to a separate disk. For `BACKUP_SHARED_MODE=chain`, inspect `chains/CURRENT` instead and use [exact-date restore](Backup.md#restore-a-shared-recovery-point). The ZIP procedure below applies to replica installations.

**Two replicas.** Each production VM runs `cxop-backup.timer` at 02:00 UTC with up to 20 minutes of jitter. The service loads `/opt/cxop/.env`, takes a full local backup, rotates expired local copies, and publishes any configured S3 recovery points. Use the following commands to run or retry it.

```bash
cd /opt/cxop
systemctl start cxop-backup.service
systemctl show cxop-backup.service -p Result -p ExecMainStatus
journalctl -u cxop-backup.service --since=today --no-pager
stat data/status/backup.success
systemctl list-timers cxop-backup.timer
```

Expect `Result=success`, exit status zero and a fresh success timestamp. Check for the day's local `BACKUP_DIR/sets/YYYY-MM-DD.zip`. The restore script extracts the ZIP and verifies its internal manifest. For a scheduled S3 upload, verify both `payload.tar` and `manifest.json` under the recovery point's prefix. Same-day retries reuse the completed local backup. [Backup settings, storage layout and retry behavior](Backup.md)

## Restore a backup and prove it can be queried

Follow the [local or S3 recovery procedure](Backup.md#recover-after-a-reinstall) on an isolated host. Set `restore_dir` to the resulting VictoriaMetrics storage directory, for example `restore_dir=/var/tmp/cxop-recovered/storage`. Use an unused local port and query a known sample at a timestamp covered by the recovery point. For a delta drill, choose a sample newer than the full snapshot.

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
| Grafana rejects login | Confirm which VM URL you opened | In manual mode, verify the account on the intended VM. In HA mode, check the shared Grafana database on the active node. Follow the password rotation procedure above. |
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

## Verify browser certificate renewal

For CA-issued and self-signed certificates, check expiry with `openssl x509 -in site/grafana/server.crt -noout -enddate` on each node. Before expiry, stage the replacement using the corresponding procedure in [Installation](Deploy.md#4-prepare-site-files-tls-and-the-grafana-password). For self-signed certificates, distribute the replacement public certificate to clients first. Retain a protected copy of the current pair, install the verified replacement pair and reapply the UID 472 ACL. Run `docker compose exec -T admin-guide nginx -t && docker compose exec -T admin-guide nginx -s reload` and allow a minute for Grafana to load the files. Compare each listener with the installed certificate fingerprint. Use the workstation trust bundle when checking a private CA or self-signed certificate.

Run the following on each VM that uses [automatic browser certificates](Deploy.md#automatic-browser-certificates). Check the latest issuance, the two schedules and the last publisher result.

```bash
certbot certificates --cert-name cxop-browser
systemctl list-timers --all certbot.timer cxop-browser-tls.timer
journalctl -u certbot.service -u cxop-browser-tls.service --since '7 days ago'
systemctl show cxop-browser-tls.service -p Result -p ExecMainStatus
certbot renew --cert-name cxop-browser --dry-run
```

From a workstation with the production CA trust store, compare the served SHA-256 fingerprint with `openssl x509 -in /etc/letsencrypt/live/cxop-browser/fullchain.pem -noout -fingerprint -sha256` on the serving node. Use each node name for its guide and the floating DNS name for HA Grafana. Substitute the configured ports.

```bash
for endpoint in vm1.example.com:8444 telemetry.example.com:3000; do
  host=${endpoint%:*}
  curl --fail --silent --show-error --output /dev/null "https://$endpoint/"
  openssl s_client -connect "$endpoint" -servername "$host" </dev/null 2>/dev/null |
    openssl x509 -noout -dates -subject -fingerprint -sha256
done
```

If issuance failed, check the DNS token, public TXT propagation and outbound connectivity. If issuance succeeded but a listener serves an older certificate, run `systemctl start cxop-browser-tls.service`, inspect its journal, and allow a minute for Grafana. Check that the guide has the directory mount and Grafana has the watcher from the current release. After failover compare Grafana with the new owner's lineage. To return to private PKI, stop and disable `cxop-browser-tls.timer`, wait for any active publisher to finish, replace both managed links with regular PKI files and restore the Grafana read ACL. Validate and reload nginx. Retire the dedicated lineage with `certbot delete --cert-name cxop-browser` after verifying both endpoints.

## VirtualBox laptop acceptance

Discover the current bridged addresses from Windows with `.\deploy\virtualbox\discover.ps1`. Open the corresponding HTTPS portal on port 9443. **Management network** sets DHCP or a static management address. Confirm the new address within two minutes to retain it. Change replication addresses on both nodes to keep the peer routes consistent. The portal administrator can change the portal password independently on each node.

On VM1 open **Schools** in Grafana on HTTPS port 3000. Select the emulator workspace and one school. Verify a nonzero AP count, open an AP, and check for recent stream samples. In Grafana Explore, query `count(cxop_inventory_ap_info{workspace="emulator"})` and `count(ap_demo_reported_up{workspace="emulator"})`. The first verifies discovery and the second verifies streamed measurements. The portal's import action recreates the local emulator services and retains their persistent volumes.

## Appliance portal

Sign into HTTPS port 9443 on the intended VM. Each page operates on that VM. The selected section can be bookmarked.

| Menu | Operator workflow |
|---|---|
| Workspace Configuration | Create, edit or import emulator and live Aruba workspaces on VM1. Test live inventory access, then open Grafana. |
| System Settings | Commission the node, manage replication and retention, change DHCP or static addressing, confirm the new address within two minutes, or change the portal administrator password. |
| Service Monitoring | View local services, restart a service, restart Docker or reload its daemon configuration. Before workspace import VM1 can show services awaiting creation. A completed init container normally shows an exited state with status 0. |
| Logs | Select system, kernel, networking, Docker, containerd, web, update or an application service. Refresh to read its most recent 100 entries. |
| Backup and Restore | Download a settings JSON per commissioned node. Upload it to a commissioned node with the same role, review the addresses and retention, then confirm restoration. Workspace restoration recreates its containers. |
| Software Update | Check trusted optical media, inspect its version and package hash, and install a newer portal. After restart refresh the page and review the update journal. |
| Documentation | Open the installed Docusaurus Administrator Guide in a new tab. |

Settings restoration keeps the destination management address and credentials. Supply these during commissioning or change them through System Settings. For restoration failure, check the portal journal. A copy of the previous settings is retained at `/var/lib/cxop/before-restore.json`. For a complete laptop backup, follow Backup.md.

Build 08 merges imported entries by workspace ID and retains other configured workspaces. Choose an existing workspace to update its settings. Supply new credentials when changing the credential destination. Back up settings before applying changes and use the matching workspace collector in **Logs** and **Service Monitoring** to verify discovery. Restore live credentials and approved decoder profiles on a replacement node before restoring settings. Restarting a collector can interrupt capture. Restarting Docker affects all local containers. Reloading Docker asks the daemon to reread its configuration.


### Verify first-boot topology

In **System Settings**, check the selected deployment mode. On a standalone node, import a workspace, verify telemetry in Grafana and inspect Service Monitoring. Only storage1 should be configured. Standalone configuration backups restore to standalone nodes. The legacy fixed-role pair keeps its two destinations.

For automatic HA use **Read cluster status** on either node. Check both nodes are online, the SBD fence is available, and the filesystem, floating IP and active application group have one owner. Follow the supervised failover procedure in Deploy.md. The local wizard stage records configuration progress; live cluster status reports current ownership. Use the production backup procedure for this topology.

### Manage appliance backups and services

Under Backup and Restore select daily scheduling and local backup retention. Enable S3 to set a bucket, optional prefix, AWS region, independent retention and credentials. Changing the bucket or region requires fresh access keys when using key authentication. Stored keys are excluded from API responses and appliance backup archives. Temporary session credentials must be renewed before they expire. S3 expiry preserves the newest recovery chain.

The daily job uses the local VictoriaMetrics snapshot and existing ZIP and S3 recovery formats. Appliance archives are under /var/backups/cxop/sets and contain private node and workspace configuration. Protect the destination. The scheduled backup is separate from the portable settings download. Use Service Monitoring to run the backup job and Logs to inspect backup-job and backup-timer. A completed oneshot job normally returns to inactive.

Workspace Configuration provides Add workspace for live Aruba or the emulator, and Import workspace for JSON. Service Monitoring lists the node's Compose containers. Restart restarts the existing container. Reload configuration recreates it from the saved Compose settings. Pacemaker-owned services are restarted through the HA group.

Before commissioning, runtime bookmarks open System Settings. Documentation remains available in its own tab. After commissioning the runtime menus appear, including Workspace Configuration with Add workspace and Import workspace on collector nodes.

To repeat the build 13 emulator check, sign in to VM1 with the portal password set during first boot. In **Workspace Configuration**, choose **Import workspace**, select `config/emulator/workspaces.json`, then choose **Import workspaces**. Open **Schools in Grafana** with the Grafana credential and select school 1. In the acceptance run, **Total APs** displayed **4** for school 1, and Grafana returned 12 APs across three schools.

A fresh import of the build 13 OVA starts in System Settings with the first-boot wizard. Open Documentation to check the build identifier before commissioning.

## Offline operator reference

Open `output/pdf/Administrator-Guide.pdf` from the checkout for a searchable snapshot of the installed guide and its runbooks. Check the snapshot date before following a release-specific procedure.

### Verify live workstation AP statistics

Open [Schools](http://127.0.0.1:3300/d/cxop-schools), select the live source workspace and a school, then open [School / AP](http://127.0.0.1:3300/d/cxop-simulator) with that workspace, school and AP selected. CPU utilization and AP memory utilization display streamed device statistics. Other panels depend on their own sources. In Grafana Explore, query `count by (workspace) (cxop_inventory_ap_info)` for discovery and `last_over_time(ap_stream_cpu_utilization_percent{workspace="<workspace-id>"}[5m])` for recent live CPU values.

For the combined workstation deployment, use both Compose files from [installation](Deploy.md#show-a-live-workspace-beside-the-workstation-emulator) when starting or checking services. The live capture profile can set `reconnect.idle_timeout_seconds` (30 to 3600 seconds) to use received messages to detect an idle connection when the endpoint does not respond to client pings. Choose a timeout longer than the expected reporting interval. The default uses WebSocket keepalive.

For the combined workstation stack, verify `cxop_connected{topic="ap-monitoring"}` and `cxop_connected{topic="alert"}` both equal 1 on the live collector's port 9108. In Grafana Explore select **CXOP alerts** and query `{workspace="<workspace-id>",source="cxop_alert"}`. Entries appear when Aruba sends an alert associated with an impacted device serial.

### Test planned appliance failover

For Build 14 only, use the [legacy installation](Deploy.md#build-14-legacy-planned-failover) on fresh appliances. Schedule a collection outage. Only the disk owner can manage workspaces. This profile has one data copy, node-specific HTTPS addresses and no floating IP.

1. Record the current Schools dashboard time range, workspace, site and latest sample. On Active open **System Settings**, confirm the outage and select **Stop application and release disk**. Wait for **Disk released**. If stop or unmount fails, keep the disk attached and resolve the error on this VM before retrying.
2. Detach the released disk in VirtualBox and attach that same disk exclusively to Standby. Power down guests before changing storage if required. Never attach it to both VMs. The disk carries credentials, outboxes, metrics, logs and Grafana data. Protect it and take offline backups while released. Portal backup scheduling is unavailable in this mode.
3. Open the Standby portal, confirm exclusive attachment and select **Test failover / Start application**. Check **Service Monitoring** for Grafana, storage1, gateway and the configured collectors. In **Workspace Configuration** open Schools on this VM with the existing Grafana account. Verify earlier history and a new sample after takeover. In Explore check `count by (workspace, site_id) (cxop_inventory_ap_info)`. Site IDs limit inventory results. Access permissions and historical samples remain unchanged. New sites can take until the next daily inventory refresh to appear.
4. Reverse the release and transfer to return to the original VM. After an ordinary owner reboot, start the application again on that same VM. If the owner failed before releasing, recover that VM first. Never override the ownership marker. Use the Pacemaker procedure for automatic failover installations.

For the build 14 candidate, confirm version 1.0.0 build 14 in **Software Update** on the running owner. Check the disk UUID in System Settings on both nodes before releasing.

After adding the first emulator workspace, allow two scrape intervals and check both AP inventory and streamed CPU data. Check gateway and collector logs if writes continue retrying.

### Verify Build 15 iSCSI takeover

Follow [shared iSCSI commissioning](Deploy.md#build-15-pacemaker-ha-with-shared-iscsi). Refresh System Settings on both management addresses. Check the same owner and both eligible nodes. The initial roles do not pin the active workload. Pacemaker manages cxop-service in order, starting cxop-fs, cxop-ip and cxop-app. The application includes VictoriaMetrics, Grafana, Loki, gateway and collectors. Both node portals remain available independently.

On each node check the following as root where console access is available.

~~~bash
iscsiadm -m session
systemctl is-active sbd corosync pacemaker
pcs status --full
pcs quorum status
findmnt --mountpoint /srv/cxop-ha
docker ps --filter label=com.docker.compose.project=cxop-laptop
~~~

Both nodes must see the target. Only the owner should show the data mount, floating IP and running application containers. Never run Compose manually. Use Workspace Configuration on the owner only. Saving a workspace restarts cxop-app through Pacemaker, briefly interrupting collection. Shared data, outboxes, credentials, profiles and manifests reside in /srv/cxop-ha/appliance. Use a cluster-aware backup process. The laptop backup and manual service actions are unavailable.

1. Record the latest Schools samples at the floating DNS address. Choose **Test failover** on the owner. This is a controlled node standby and return to eligibility. Verify the peer owns all three resources, historical data is present and new samples arrive. Check the old owner is eligible again. If interrupted, review pcs status and any remaining standby flag before restoring eligibility.
2. Separately verify actual failure handling in an approved isolated test environment. Complete fencing checks in both directions, simulate an unclean loss of the owner and verify successful fencing in the cluster history before takeover. Verify one writer, VIP continuity and resumed telemetry. Restore the failed member and confirm it remains passive. A controlled move alone does not prove fencing.
3. If the target, quorum or fencing is unavailable, leave resources stopped until the failure is resolved. Never force a second mount. Inspect node logs and pcs status before retrying a partially completed bootstrap or join. Do not recreate the cluster.
