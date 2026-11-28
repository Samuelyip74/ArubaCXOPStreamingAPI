# Two-VM operations

Use the [configuration directory map](../README.md#where-to-configure-the-project) to locate topology, subscription, dashboard and provisioning settings.

## Placement and prerequisites

Use two independent Linux Docker hosts with Compose v2, working DNS from containers, NTP, and independent durable local disks with fsync support. Use ext4 or XFS for VictoriaMetrics and SQLite. Configure Docker to start on boot. VM1 normally captures and VM2 normally waits. Both run an outbox writer, storage, gateway, Grafana and a backup timer. No shared filesystem, elected leader or quorum service is used. Promotion requires a human with independent fencing access. The external object store must survive loss of both VMs.

| Component | Ports and scope | Persistent data under `DATA` |
| --- | --- | --- |
| Collector | Outbound CX-OP and optional OAuth HTTPS. Port 9108 on Compose network | `outbox/outbox.sqlite` and transaction journal |
| VictoriaMetrics single-node | 8428 on Compose network | `storage/` on dedicated local volume |
| HAProxy | 8443 mTLS between nodes, 8429 internal read endpoint for Grafana | Site-managed certificates |
| Grafana | 3000 HTTPS, authenticated administrators/viewers | `grafana/` per VM, provisioned content in repository |
| vmbackup | Daily local snapshot backup, optional HTTPS copy to S3 | `status/backup.success` marks last successful configured backup job |

Restrict 8443 at the host/network firewall to the two hosts and 3000 to the management network. Account for Docker's port publishing rules. Allow each node to reach its **own published DNS name** and its peer on 8443. Each VM uses a separate Compose bridge. Keep the Docker socket restricted. Storage admin endpoints are internal. The gateway requires a client certificate issued by the dedicated pipeline CA. Any holder of a pipeline client certificate can write metrics. Use distinct certificates per node, limit issuance, and rotate compromised certificates and trust. The source, storage and Grafana credentials are independent.

## Install on both VMs

1. Place the repository at `/opt/cxop`, use separate mounts for VM storage and the outbox, and provision the following paths. Examples assume the default local paths in `.env.example`. Set absolute paths when using different mount points. The limits in Compose are starting allocations, not a validated capacity for 20,000 APs. Budget for host cache, backup and operating system in addition to container limits.

   ```bash
   cd /opt/cxop
   umask 077
   cp .env.example .env
   install -d -m 0755 site data data/status
   install -d -m 0700 site/{capture,client,gateway,grafana} data/storage
   install -d -o 10001 -g 10001 -m 0700 data/outbox
   install -d -o 472 -g 472 -m 0700 data/grafana
   ```

2. Set `VM1_HOST` and `VM2_HOST` identically on both nodes to distinct resolvable DNS names. Set `BIND_IP` to the host's own permitted interface IP and `BACKUP_NODE` to a unique stable name per VM when configuring `BACKUP_S3_URI`. Keep both roles at `standby` for storage commissioning. Configure these site inputs with your PKI/secrets manager. Never include private keys in the repository, image build context, dashboard files, manifest source URL or command-line flags.

   | Path | Required contents and access |
   | --- | --- |
   | `site/client/ca.crt` | Dedicated pipeline trust chain, including a CA with proper CA constraints and signing key usage |
   | `site/client/client.pem` | Client authentication certificate, intermediates and private key in PEM. Readable by collector UID 10001, HAProxy UID 99 and storage. Grant directory traversal and read ACLs to these service users. |
   | `site/gateway/server.pem` | Server certificate/chain and private key for the node's DNS SAN, readable by HAProxy UID 99 |
   | `site/grafana/server.crt`, `site/grafana/server.key` | Browser-trusted chain and key for the UI DNS name, readable by Grafana UID 472 |
   | Private root `.env` | Set `GRAFANA_ADMIN_USER` and a strong node-specific `GRAFANA_ADMIN_PASSWORD`. Configure user access, contact points and subsequent password rotation in Grafana. |
   | `site/backup-credentials` | Optional AWS shared credentials file for the host AWS CLI. The local backup runs without cloud credentials. Configure bucket region/endpoint as required by the provider. |
   | `site/capture/` | Reviewed release bundle, config and source credentials. An inventory file is optional in automatic AP identity mode. Directory and files readable by UID 10001. Mount the directory to allow atomic credential-file replacement. |

   Example Linux ACL setup after installing credentials (adapt for user namespace remapping). Preserve these ACLs on rotation.

   ```bash
   setfacl -Rm u:10001:rX,u:99:rX site/client
   setfacl -Rm u:99:rX site/gateway
   setfacl -Rm u:472:rX site/grafana
   setfacl -Rm u:10001:rX site/capture
   ```

3. Start the stack and verify both targets are reachable. Zero active capture roles is expected during commissioning. Follow the README's schema and credential preflight. Set `ROLE=active` on VM1 only and recreate its collector.

   ```bash
   cd /opt/cxop
   docker compose config -q
   docker compose up -d --build
   docker compose ps
   # After setting the capture role in .env on VM1
   docker compose up -d --no-deps collector
   ```

4. Open `https://<node-dns>:3000` on either node. Check the CX-OP datasource health, both dashboards and the pipeline alert group. Configure an actual notification route/contact on each Grafana instance. Test notification delivery, use node-specific sender identities, and handle duplicate notifications from the two independent evaluators. To provide one UI URL, supply an external health-checked load balancer/DNS or use the second URL during failure. Grafana local users, annotations and contact-point changes must be backed up or managed separately on both nodes. Monitor both hosts from outside the pair to detect total outage.

5. Configure the seven-day local backup job on **each** VM. See [Runtime.md](../Runtime.md#start-and-verify-a-database-backup) for optional S3 copies and automatic rotation. The unit reads `/opt/cxop/.env` as a systemd EnvironmentFile, so use simple literal values. Create an encrypted bucket in a separate failure domain and restrict credentials to the node-specific prefix. Enable object versioning/immutability appropriate to your policy and test the permissions needed for multipart upload and retry. Each UTC day gets a separate complete backup prefix. The job expires managed dated sets; configure bucket lifecycle for noncurrent versions. Do not expire parts of a still-retained set. Plan for backup cost independently of local 365-day retention. Protect the manifests and infrastructure config off-host too. [vmbackup](https://docs.victoriametrics.com/victoriametrics/vmbackup/)

   ```bash
   sudo install -m 0644 deploy/cxop-backup.{service,timer} /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now cxop-backup.timer
   sudo systemctl start cxop-backup.service
   systemctl status cxop-backup.service
   systemctl list-timers cxop-backup.timer
   ```

   A failed run leaves the previous success timestamp in place. Check `journalctl -u cxop-backup.service`, bucket contents, stale snapshots and available disk. Rerun the service after correction. Storage snapshots can hold space until deleted. Check the snapshot list before removing a failed run's snapshot. Validate recovery from the actual bucket before accepting production traffic.

## Operational checks and capacity

Each VM independently scrapes both storage endpoints and both collectors every 15 seconds over mTLS. Query through Grafana Explore. Telemetry is dual-written. Operational samples can differ slightly across replicas because their scrape clocks differ. HAProxy checks `/health` every three seconds and switches after two failures. It returns to VM1 after two successful checks. A healthy endpoint can still be behind. Inspect pending samples and oldest age **per collector and destination** before treating a replica as current. The measured lag is time waiting for delivery. It does not measure the storage engine's flush or query-cache delay.

| Observe | Query or method |
| --- | --- |
| Actual WSS application payload bytes/day | `sum(increase(cxop_stream_bytes_total[1d]))`. Excludes framing, TLS and wire overhead. Use NIC counters for link sizing. |
| Received, decoded, rejected and dropped frames | `sum by(topic,outcome)(increase(cxop_messages_total[1h]))`. Received includes all other outcomes. |
| Connections and silence | `cxop_connected`, `cxop_reconnects_total`, `cxop_last_message_age_seconds`. Age is -1 before the first frame. Tune silence alerts to documented event cadence. |
| Generated and delivered samples | `sum by(metric)(increase(cxop_samples_total[1d]))` and `increase(vm_rows_inserted_total{type="prometheus"}[1d])` **per storage instance**. Retries can raise the latter. |
| Rejections, drops, delay | `cxop_invalid_batches_total`, `cxop_invalid_samples_total`, `cxop_dropped_samples_total`, `cxop_delayed_samples_total`, `cxop_retried_samples_total`. Invalid observations count the first detected bad candidate. Entire invalid frame is rejected. Delay threshold is 60 seconds since source time. |
| Queue and writes | `cxop_pending_samples`, `cxop_oldest_seconds`, `cxop_outbox_utilization_ratio`, `cxop_outbox_bytes`, `cxop_outbox_free_bytes`, `cxop_write_requests_total`, `cxop_write_seconds_bucket`, `cxop_write_failures_total`, `cxop_write_retries_total`. Each destination's pending count includes frames it has not acknowledged. |
| Current cardinality | `vm_cache_entries{type="storage/hour_metric_ids"}` for all active series this hour. Use VM's internal `/api/v1/status/tsdb` for cardinality/churn analysis. `count(present_over_time({__name__=~"ap_.+"}[1h]))` counts recently reporting telemetry series. For very large cardinalities run longer-window queries off peak. |
| Actual bytes | `sum by(instance)(vm_data_size_bytes)` for data/index components. `vm_total_disk_space_bytes - vm_free_disk_space_bytes` shows filesystem occupancy. Also measure allocated blocks with `du -s -B1 data/storage` and free bytes with `df -B1 data/storage data/outbox`. Use a dedicated volume to distinguish other consumers. |
| Retention and backup | `flag{name="retentionPeriod",value="365d",is_set="true"}` must return one series for each of the two storage endpoints. `time()-cxop_backup_success_timestamp_seconds` shows backup age per node. A zero timestamp means no successful run is recorded. |

The explicit command-line flag on **both** instances is `-retentionPeriod=365d`. Check each node independently with the command below after deployment, restore and every upgrade. VictoriaMetrics uses partition cleanup, so physical deletion and disk reclamation can lag the configured boundary. Backups have separate expiration. [VictoriaMetrics retention](https://docs.victoriametrics.com/victoriametrics/single-server-victoriametrics/)

```bash
docker compose exec storage wget -qO- http://127.0.0.1:8428/metrics | grep 'flag{name="retentionPeriod"'
docker compose exec storage wget -qO- http://127.0.0.1:8428/api/v1/targets
```

**Sizing from the pilot.** The initial 10 GB/day estimate describes input traffic only. Collect several representative days at intended inventory, including peaks, quiet periods and restarts. Measure all stored samples/day on one replica (including monitoring), series churn, filesystem growth after merges, CPU, RSS and fsync latency. During the growth phase, estimate bytes/sample as growth in allocated storage bytes divided by added stored samples over the same interval. Cross-check with data/index bytes divided by stored data rows. Exclude snapshots, unrelated files and transient merge spikes from the compression estimate, then budget separately for their measured high-water usage.

```text
per-replica data budget = representative samples/day × 365 × measured bytes/sample
per-VM storage volume = data budget + churn growth allowance + measured merge/snapshot headroom + free reserve
pair storage budget = sum of both VM volumes
outbox budget = peak encoded outbox bytes/second × tolerated destination outage seconds
                + SQLite page/index/journal overhead + filesystem reserve
```

Measure outbox occupied-page growth while an isolated pilot recipient is unavailable. Include the time it takes to drain at net recovery throughput. A destination outage can eventually stop new ingestion on the healthy side once the common outbox fills. Monitor the 80% queue alert and filesystem reserve. Pilot the real frame/sync rate on production-class disks. Tune COMMIT_MAX_FRAMES (1?256, default 64) and COMMIT_WAIT_MS (1?1000, default 10) in .env, then rebuild/recreate the collector. Set COMMIT_MAX_FRAMES=1 to commit every frame immediately. Compare rate(cxop_outbox_committed_frames_total[5m]) / rate(cxop_outbox_commits_total[5m]) per collector and track the p95 of cxop_outbox_commit_seconds_bucket during peaks. Larger groups reduce transactions per frame and expose more uncommitted frames to a crash. Increase disk IOPS if measured commit latency still causes source lag. Exercise large frames, 20,000 APs, worst-case reconnects, source-time lag and a restored bucket before setting SLOs. Tune alerts for deviations in sample rate and cardinality using pilot baselines.

Automatic AP discovery commits new aliases with their first samples in the local outbox database. Preserve this database across restarts and upgrades to retain the admission budget. Each VM enforces its own 30,000-AP limit; both compute identical aliases for overlapping APs even if discovery order differs. VM replacement with an empty outbox resets its local budget. A full registry rejects frames containing new APs and continues accepting already admitted APs. Grafana's AP selector reads the resulting label values.

## Promotion, shutdown and recovery

- **Planned promotion.** Change VM1 to `ROLE=standby` and run `docker compose up -d --no-deps collector` there. Verify its role is zero and its WSS sessions have closed. Leave its writers running to drain. Set VM2 to `active` and recreate its collector. Verify a single active role, fresh frames, current source timestamps and successful writes to both destinations. Record the handover interval as a potential source gap.
- **Unreachable active VM or partition.** Fence VM1 with hypervisor power-off and disable unattended restart, or block that VM's CX-OP and issuer egress at an independently managed firewall. Verify fencing out of band before enabling VM2. A failed health check alone cannot establish exclusive ownership. After VM1 returns, set it to standby before restoring source connectivity. Preserve its outbox and let it drain. Fail back with the same procedure in reverse.
- **One VM/disk lost.** The other instance serves whatever it received. Uncommitted frames and outbox entries on the lost disk may be unrecoverable. Retained outbox entries on a surviving node will retry. A destination rebuilt empty receives future/pending data only. There is no automatic historical anti-entropy. Seed the replacement from a current healthy replica snapshot or backup, keep it out of Grafana routing until history and catch-up are verified, then verify actual sample coverage on both sides. With VM1 rebuilding, keep its peer port fenced from query traffic or temporarily configure the Grafana gateway to prefer the surviving VM2. Keep draining writes to the survivor.
- **Backup restore.** Select a known complete node/date prefix. Restore into a fresh Linux volume while the replacement storage service is stopped. Preserve the old directory until verification. Use the pinned matching vmrestore image with the credential file and same provider settings as vmbackup. Example below uses operator-supplied absolute paths and prefix. Start a standalone isolated VictoriaMetrics reader on the restored volume, query a known historical AP metric/time interval, compare series counts and gaps to the survivor, then point the replacement Compose storage mount at the restored data. Validate 365d and backlog drain before routing queries back. To recover data newer than the backup where the survivor has it, take a fresher snapshot of the survivor or export/import the missing time range using VM native transfer. Never merge raw storage directory trees. [vmrestore](https://docs.victoriametrics.com/victoriametrics/vmrestore/)

  ```bash
  docker run --rm -v "$FRESH_VOLUME:/restore" -v "$CLOUD_CREDS:/creds:ro" \
    victoriametrics/vmrestore:v1.157.0 -storageDataPath=/restore \
    -credsFilePath=/creds "-src=$COMPLETED_BACKUP_PREFIX"
  ```

- **Full shutdown.** Demote capture first, wait for both pending counts to reach zero if reachable, then run `docker compose stop` on both hosts and stop the backup timers. Maintain storage and outbox directories. Disconnected source coverage depends on HPE replay support. Restart storage, gateways and standby writers first, verify health, then activate one fenced-in collector and re-enable timers.
- **Upgrade and rollback.** Record image digests, immutable build/bundle checksum, config and provisioning on both hosts. Take and restore-test backups. Copy offline Grafana DB and quiesced outbox before a migration. Upgrade standby-side components first. Validate reads, cursors, dedup, retention and dashboards, then do a fenced switchover and upgrade the former active. On a new CX-OP release, create an isolated adapter/bundle, compare descriptors and test with sanitized real fixtures. For rollback restore the last compatible image/config set. If on-disk formats changed, restore a compatible snapshot into a fresh volume and reconcile subsequent samples from the healthy node. Rewinding an outbox can resend samples. Keep queues and destination identities paired.
- **Both nodes lost.** Recovery depends on the last completed off-host backups and independent copies of config, PKI, generated schemas and credentials. Local outboxes and newer samples can be lost. The pair cannot make a safe autonomous promotion decision during a partition. Daily independent backups and manual fencing determine the achievable recovery point and time.
