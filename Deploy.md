# Deploy CX-OP telemetry to production

**Target:** HPE Aruba Networking Central On-Premises 3.0.4.4, two Linux VMs, AP Monitoring v1, and 365 days of numeric telemetry in VictoriaMetrics. VM1 normally captures. VM2 is the manually promoted standby. Each VM stores a complete copy of the measurements it receives and runs Grafana.

**Current readiness.** You can deploy the storage, pipeline dashboard and backup jobs now. Live AP capture still needs a release-verified CloudEvent envelope, the AP payload definition used by the v1 endpoint, its event types, and a working metric mapper. The AP attachment supplied so far declares `network_monitoring.ap.v1alpha1`. Use it with v1 only if HPE confirms that exact pairing for 3.0.4.4. Keep the package declaration intact. An optional AP-only v1alpha1 pilot is available; follow the version selection instructions in the [README](README.md#ap-stream-version-selection). The supplied Alerts, Unified Client and Switch payloads cover different streams. [Available schema provenance](schemas/3.0.4.4/provenance.json)

## 1. Prepare both hosts

The [configuration directory map](README.md#where-to-configure-the-project) lists the live files, templates and reload commands. Use the production topology template on both hosts. The local demo’s `.env` selects the emulator Compose project.

Use the same application release on both hosts. The commands below assume **Bash on Linux**, a privileged deployment shell, a standard rootful Docker installation, and the project at **`/opt/cxop`**. From the Windows checkout, transfer the repository files to that path on each VM, including `.env.example` and `.dockerignore`. Keep production credentials in your secrets distribution system. The systemd backup service expects this installation path.

| Supply | Deployment requirement |
| --- | --- |
| Hosts | Independent VM failure domains where possible, synchronized clocks, stable DNS names, Docker Engine, Compose v2, systemd and Linux ACL tools. Use your distribution's supported Docker installation. |
| Disks | Durable local ext4 or XFS storage for each VictoriaMetrics instance and the SQLite outbox. Place high-I/O data on the intended volumes before startup. Start with the Compose resource limits and validate against peak load. |
| Network | Both VMs and their containers must resolve and reach **both node names**, including their own published address on TCP 8443. Allow management clients to reach Grafana on TCP 3000. Allow outbound connections to CX-OP WSS, the HTTPS token issuer if used, and external object storage. Restrict published ports through your Docker-aware firewall. Ports 8428, 8429 and 9108 are internal. |
| Recovery | Independent hypervisor or network fencing access and an external backup bucket with separate prefixes for VM1 and VM2. No shared filesystem or quorum service is required. |

On **each VM**, start Docker and prepare the first installation. Preserve existing configuration and data on subsequent runs.

```bash
cd /opt/cxop
systemctl enable --now docker
docker version
docker compose version
umask 077
test -f .env || cp .env.example .env
install -d -m 0755 site data data/status
install -d -m 0700 site/{capture,client,gateway,grafana} data/storage
install -d -m 0700 -o 10001 -g 10001 data/outbox
install -d -m 0700 -o 472 -g 472 data/grafana
df -h data/storage data/outbox
```

Edit **`/opt/cxop/.env`** on each VM. Use plain literal values compatible with both Compose and systemd.

| Setting | VM1 | VM2 |
| --- | --- | --- |
| `ROLE` | `standby` during setup, then `active` for the pilot | `standby` |
| `VM1_HOST`, `VM2_HOST` | Both actual node DNS names, lowercase | Same pair in the same order |
| `BIND_IP` | VM1's reachable interface IP | VM2's reachable interface IP |
| `GRAFANA_PORT` | Published HTTPS port, default 3000 | Same default. Adjust firewall rules and browser URLs if changed. |
| `SITE`, `DATA` | `./site`, `./data` for the paths in this guide | Same local layout |
| `BACKUP_ROOT` | e.g. `s3://YOUR-BUCKET/cxop/vm1` | e.g. `s3://YOUR-BUCKET/cxop/vm2` |
| `OUTBOX_BYTES`, `RESERVE_BYTES` | Initial settings 8589934592 and 1073741824 bytes | Same initially |
| `COMMIT_MAX_FRAMES`, `COMMIT_WAIT_MS` | Initial settings 64 frames and 10 ms | Same initially |

## 2. Install certificates and secrets

Keep each node?s `.env`, `site/`, rendered `.workspace-build/`, telemetry databases and backup credentials private. Transfer live credentials through your secrets distribution system. The two shipped Grafana `server.env` files and configuration examples are eligible for Git tracking. Keep secret values out of them. On a Git checkout, verify representative paths before staging:

```bash
git check-ignore -v --no-index -- .env site/admin-password site/workspaces.json .workspace-build/compose.json
git ls-files -- .env site/ .workspace-build/ data/
```

The first command should list the matching ignore rules; the second should produce no paths. If a live credential was committed, rotate it and remove the private file from the index while preserving the deployment copy.

For a fresh production installation, create a random initial Grafana password on **each VM**. Run from the project root after creating `site/`. This command creates the file only if it is absent. Apply the Grafana read ACL below before starting the service.

```bash
if [ ! -e site/admin-password ]; then
  (umask 077; set -C; openssl rand -base64 32 > site/admin-password)
fi
```

Production Grafana requires sign-in and stores its account database under `${DATA}/grafana`. The local emulator uses a separate Docker volume and generates its own initial password. See [local sign-in instructions](README.md#try-the-local-ap-emulator). Both environments select the dark theme through `GF_USERS_DEFAULT_THEME` in their respective Grafana server environment files.

These paths are relative to **`/opt/cxop` on each VM**. Provision the actual files before starting their services. Give each VM its own certificates and private keys.

| Host path | Contents and reader |
| --- | --- |
| `site/client/ca.crt` | Dedicated pipeline CA chain trusted for peer TLS. |
| `site/client/client.pem` | Pipeline client certificate, chain and private key in one PEM. Readable by collector UID 10001, HAProxy UID 99 and the storage container. A holder can write telemetry. |
| `site/gateway/server.pem` | Gateway server certificate, chain and key in one PEM. Its DNS SAN must match this node's configured hostname. HAProxy reads it. |
| `site/grafana/server.crt`, `site/grafana/server.key` | Browser-trusted HTTPS certificate chain for the Grafana hostname and its private key. Grafana UID 472 reads both. |
| `site/admin-password` | Strong node-specific initial Grafana admin password, one line. Manage later account changes in Grafana. |
| `site/backup-credentials` | Credential file in the format expected by vmbackup for your cloud provider. Grant access to the appropriate node's bucket prefix. |
| `site/capture/source-ca.pem` | If CX-OP or its issuer uses private PKI, install the trusted CA bundle here and set `CXOP_CA=/config/source-ca.pem` in `.env`. |
| `site/capture/token` **or** `site/capture/client-id` and `site/capture/client-secret` | Source credentials for the mode selected in step 4. Standby storage commissioning can proceed before these are supplied. |

With root-owned secret files, grant only the necessary service-user access. Reapply ACLs after replacing files and when installing the decoder bundle. If Docker remaps UIDs, use the host IDs for that installation.

```bash
cd /opt/cxop
setfacl -Rm u:10001:rX,u:99:rX site/client
setfacl -Rm u:99:rX site/gateway
setfacl -Rm u:472:rX site/grafana site/admin-password
setfacl -Rm u:10001:rX site/capture
```

## 3. Start the platform in standby

On **both** VMs, from `/opt/cxop`:

```bash
docker compose --profile maintenance config -q
docker compose up -d --build
docker compose ps
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/api/v1/targets
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/metrics | grep 'flag{name="retentionPeriod"'
```

After both stacks are running, verify all four scrape targets are up on each VM and each storage instance reports `365d`. Open `https://<node-dns>:3000` and sign in as `admin` with that node's initial password. In **Dashboards → CX-OP → CX-OP ingestion and storage**, check reachability for both collectors and both storage targets. Zero active collectors is expected here. Configure a real Grafana alert contact point and notification policy on each node and test delivery. The initial AP dashboard has an explanatory panel until step 5.

## 4. Configure the AP stream and authentication

### Daily REST inventory

The active collector reads the deployed AP list from `CXOP_INVENTORY_URL` in the root `.env`. Set the HTTPS hostname to your appliance API gateway and preserve its required gateway prefix. The predefined path is `/network-monitoring/v1/aps`. Give the API client read access across the intended schools. The release notes confirm the endpoint. HPE documents `limit`, `next` and sorting, and its published example gives the AP name and site fields. [3.0.4.4 release notes, Table 8](https://arubanetworking.hpe.com/techdocs/central-on-premises/pdf/3.0.4.4/HPE-Aruba-Networking-Central-On-Premises-3.0.4.4-Release-Notes.pdf) · [AP list API](https://developer.arubanetworks.com/new-central/reference/getaccesspointsv1) · [HPE response example](https://www.postman.com/hpe-aruba-networking/new-hpe-aruba-networking-central/documentation/ptcll5k/mrt-apis?entity=request-32717089-9630b0c0-3102-4bff-a7b9-b2c4096849c5)

```dotenv
CXOP_INVENTORY_URL=https://cxop.example.invalid/network-monitoring/v1/aps
CXOP_INVENTORY_TOKEN_FILE=inventory-token
CXOP_STREAM_ENABLED=false
```

Install the externally rotated bearer token at `site/capture/inventory-token` and apply the collector read ACL. Use `CXOP_CA` for private TLS trust. For REST-only commissioning, activate just the fenced-in node with streaming disabled. Later set `CXOP_STREAM_ENABLED=true` to enable WSS. When streaming is enabled, leaving the token filename empty reuses the configured streaming credential provider if authorized for this REST endpoint. Leaving the URL empty disables polling. Recreate the collector after editing its environment. A change of tenant requires a separate data directory.

**Automatic tokens for unattended inventory.** Sign in to the appropriate HPE GreenLake workspace and create or request an API client for the Central application with read access to the required schools. Install the raw client ID at `site/capture/client-id` and the raw client secret at `site/capture/client-secret` using the collector read ACLs from step 2. For **New Central cloud**, set the following in the production `.env`. For **CX-OP**, use the HTTPS token endpoint and client authentication method confirmed for the installed workspace. [New Central token endpoint](https://developer.arubanetworks.com/new-central/reference/generate-access-token)

```dotenv
CXOP_INVENTORY_TOKEN_ENDPOINT=https://sso.common.cloud.hpe.com/as/token.oauth2
CXOP_INVENTORY_CLIENT_AUTH=client_secret_post
```

Rebuild and apply with `docker compose -f compose.yaml up -d --build --no-deps collector` on the configured node. Setting the token endpoint takes precedence over the inventory token file and shared streaming credentials. The collector requests tokens on demand, caches them in memory, and obtains a replacement before expiry when another request is made. An expired token between daily polls is expected. The next poll obtains a fresh one. Secret rotation takes effect on the next exchange. This also works with streaming disabled. Classic Central uses a different authorization and inventory API contract. [Classic OAuth flow](https://developer.arubanetworks.com/central/docs/api-oauth-access-token)

The first poll runs immediately. Each complete snapshot schedules the next poll 24 hours later, including across restarts. Requests use 1,000 rows per page and sort by serial. Failed requests, duplicate devices, inconsistent totals or incomplete pages preserve the previous snapshot and trigger a retry after five minutes. Grafana joins telemetry by AP identity. Use the same raw serial in the streaming mapper for automatic identity. Legacy allowlisted serials retain their configured aliases.

New APs, renames and site moves appear after a successful poll and the next metrics scrape. An AP still listed by REST stays in inventory even if it is silent. After the first complete snapshot omitting an AP, the collector retains it for 30 days. Each subsequently committed AP telemetry observation extends that grace period from its receipt time. Retirement removes the local dashboard association at a successful poll; historical VictoriaMetrics samples age out under their normal retention. An AP that returns is rediscovered. Inventory and the last successful poll time persist in the node-local outbox database. A promoted standby can rebuild from REST; missing-device grace history requires the old database to survive.

Open **CX-OP deployed AP inventory** and select a school. Validate the count against Central before commissioning. Inspect `cxop_inventory_last_success_seconds` and `cxop_inventory_poll_failures_total` to distinguish stale discovery from missing WSS telemetry. The snapshot supports up to 30,000 managed APs including grace-period entries. The site and name come from `siteId`, `siteName` and `deviceName`; an unassigned site has an explicit fallback. To generate the AP telemetry dashboard without REST selectors on an older installation, omit `--rest-inventory` in step 5.

On each VM, initialize the site configuration once:

```bash
cd /opt/cxop
test -f site/capture/capture.json || cp config/production/streaming/capture.example.json site/capture/capture.json
```

**Edit the capture file for the intended source.** In multi-workspace mode copy [the workspace template](config/production/streaming/capture.workspace.example.json) to `site/workspaces/<workspace-id>/capture/capture.json` on both VMs (for example, `site/workspaces/central-a/capture/capture.json`). Use that workspace directory for the credentials and decoder bundle in the steps below. The single-source path is `/opt/cxop/site/capture/capture.json`. Docker mounts the containing directory at `/config`. Keep `version` at `3.0.4.4` and `ap_identity` at `automatic`. The collector discovers an AP from its first valid measurement; you do not need an inventory file or per-AP setup. The mapper must use a verified stable AP identity. Each node admits up to 30,000 AP aliases and computes the same alias for the same source identifier.

- **Stream.** Under `streams.ap-monitoring`, set `api_version` to `v1`, the complete verified WSS URL in `endpoint`, and the selected CloudEvent strings in `event_types`. Supply the endpoint without credentials or query parameters. The collector adds the event filter and authorization header. Confirm the source workspace's streaming entitlement and API client permissions.
- **Existing bearer token.** Keep the template's `credentials` object and install the raw token in `/opt/cxop/site/capture/token`. The collector adds the Bearer prefix. Have your issuer or secret manager atomically replace the file before expiration; the collector checks for changes and reconnects.
- **Managed OAuth renewal.** Replace **only the `credentials` object** in `capture.json` with the contents of [oauth.json](config/production/streaming/oauth.example.json). Set the real HTTPS `token_endpoint`, any required scope, and the issuer-approved `client_auth` method (`client_secret_basic` or `client_secret_post`). Place the raw values in `site/capture/client-id` and `site/capture/client-secret`. The collector reads `capture.json` and those two files; the standalone example `oauth.json` has no runtime role.

## 5. Build and validate the AP decoder

Do this once on a trusted Linux build host with Python 3.12+, a compatible pinned protobuf compiler and its standard includes. The repository's supplied bindings used protoc 36.2. Start from the same application release deployed to both VMs.

1. Obtain the site's CloudEvent and AP v1 definitions and imports, the event-type-to-payload mapping, source timestamp units, AP identity field and approved measurements. Capture a sanitized real fixture and expected values. If these are outstanding, leave capture in standby; steps 1–3 and the infrastructure backup drill can still be completed.
2. Create `site/capture/plugins/v3044/proto/` and put the original proto files there with their import paths preserved. Copy [adapter.py](examples/3.0.4.4/adapter.py) to `site/capture/plugins/v3044/adapter.py`. Set `PROTOC_INCLUDE` to the directory containing `google/protobuf/`. From the project root:

```bash
b=site/capture/plugins/v3044
(
  set -eu
  cd "$b"
  mapfile -d '' definitions < <(find proto -type f -name '*.proto' -print0)
  protoc -I proto -I "${PROTOC_INCLUDE:?set the compiler include directory}" --python_out=. "${definitions[@]}"
)
```

3. Bind the adapter's `envelope` to the generated CloudEvent class. Register each selected type under `routes["ap-monitoring"][verified_event_type]` with `Route(generated_payload_class, mapper)`. The mapper receives the payload and envelope and returns `Observation(metric, device, value, timestamp)` for each approved measurement. Validate field presence, enum meanings, ranges and timestamps against the real fixture. Select AP-level measurements or explicitly aggregate multiple radios/interfaces so a metric, AP and millisecond identify one value. Record each metric in `capture.json` under `metric_units` using its **input timestamp unit** (`s`, `ms`, `us` or `ns`). The approved envelope timestamp, when used, is in nanoseconds. [Decoder contract and commissioning details](README.md)
4. Build the checksum manifest after all bundle edits. Generate the AP dashboard into a temporary file so a failed generator cannot truncate the provisioned dashboard. Run from the project root, with `EXPORT_REFERENCE` set to the non-secret HPE or site export reference:

```bash
(
  set -eu
  python3 -m venv .venv
  .venv/bin/python -m pip install .
  .venv/bin/python -m unittest discover -s tests -v
  b=site/capture/plugins/v3044
  .venv/bin/python tools/schema_manifest.py "$b" --source "${EXPORT_REFERENCE:?set export reference}" \
    --compiler "$(protoc --version)" > "$b/manifest.json"
  dashboard=$(mktemp)
  trap 'rm -f "$dashboard"' EXIT
  .venv/bin/python tools/ap_dashboard.py site/capture/capture.json --rest-inventory > "$dashboard"
  install -m 0644 "$dashboard" config/production/grafana/dashboards/access-points.json
)
```

5. Install the reviewed bundle, corresponding `capture.json`, and generated dashboard on **both** VMs. Preserve node-specific keys, credentials and `.env` files. Reapply collector read ACLs. On each VM, run the offline preflight below. A zero exit confirms config parsing, manifest integrity, generated envelope class and route registration. Live authentication and payload acceptance are checked separately.

```bash
cd /opt/cxop
setfacl -Rm u:10001:rX site/capture
docker compose run --rm --no-deps collector python -c \
  "from pathlib import Path; from cxop.config import capture; capture(Path('/config'))"
```

## 6. Activate VM1 and prove end-to-end delivery

Verify VM2 is in standby. On **VM1 only**, edit `/opt/cxop/.env` to set `ROLE=active`, then apply and observe:

```bash
cd /opt/cxop
docker compose up -d --no-deps --force-recreate collector
docker compose ps
docker compose logs --tail=50 collector
```

In Grafana Explore select the **CX-OP** datasource. Verify these signals in order:

| Check | Expected result |
| --- | --- |
| `sum(cxop_active)` and `cxop_connected{topic="ap-monitoring"}` | Exactly one active role and an established AP subscription. |
| `increase(cxop_messages_total{topic="ap-monitoring",outcome="decoded"}[10m])` | Increases during a known source update. Inspect rejected frames if only received traffic increases. |
| `increase(cxop_samples_total[10m])` | Approved metric names produce samples. |
| `cxop_pending_samples` and `cxop_oldest_seconds` | Both targets drain following a burst. Investigate sustained growth. |
| Known AP and interval | In the generated AP dashboard, select the observed AP alias. Compare a metric's value and **source timestamp** with CX-OP. Check AP status enum meanings and how a silent AP appears. |

Verify the same raw sample on **each replica independently**. Run this on both VMs with the real approved metric name and observed alias in the selector. Set `START_UTC` and `END_UTC` to the test interval in RFC 3339 format. The ordinary Grafana endpoint automatically chooses a replica.

```bash
selector='REPLACE_WITH_METRIC{ap="REPLACE_WITH_ALIAS"}'
query=$(python3 -c 'import sys,urllib.parse; print(urllib.parse.urlencode(dict(zip(("match[]","start","end"),sys.argv[1:]))))' "$selector" "${START_UTC:?}" "${END_UTC:?}")
docker compose exec -T storage wget -qO- "http://127.0.0.1:8428/api/v1/export?$query"
```

## 7. Back up and restore before sign-off

On **both** VMs, configure the external provider's credentials, region/endpoint settings as applicable, bucket encryption, and lifecycle for complete dated backup sets. The unit reads `.env` from `/opt/cxop` and writes a success marker under `data/status/` only after vmbackup succeeds. Install and exercise the schedule:

```bash
cd /opt/cxop
install -m 0644 deploy/cxop-backup.service deploy/cxop-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cxop-backup.timer
systemctl start cxop-backup.service
systemctl list-timers cxop-backup.timer
journalctl -u cxop-backup.service -n 30 --no-pager
stat data/status/backup.success
```

Check for distinct completed VM1 and VM2 prefixes in the external bucket. The timer runs daily at 02:00 UTC with up to 20 minutes of jitter. In Grafana, check `time() - cxop_backup_success_timestamp_seconds` for each node. Preserve the application release, adapter, config, secrets recovery procedure and Grafana settings off-host separately.

**Restore drill.** Use a fresh empty ext4/XFS directory on an isolated Linux host. Set `FRESH_VOLUME` and `CLOUD_CREDS` to absolute paths and `COMPLETED_BACKUP_PREFIX` to the complete node/date URI. Run the matching vmrestore version, then start an isolated reader bound to loopback. Use an unused local port.

```bash
docker run --rm -v "${FRESH_VOLUME:?}:/restore" -v "${CLOUD_CREDS:?}:/creds:ro" \
  victoriametrics/vmrestore:v1.157.0 -storageDataPath=/restore \
  -credsFilePath=/creds "-src=${COMPLETED_BACKUP_PREFIX:?}" &&
docker run -d --name cxop-restore-check -p 127.0.0.1:18428:8428 \
  -v "$FRESH_VOLUME:/restore" victoriametrics/victoria-metrics:v1.157.0 \
  -storageDataPath=/restore -retentionPeriod=365d
```

After a successful restore, query `http://127.0.0.1:18428/api/v1/export` with the selector and time interval from step 6 for a sample covered by the snapshot. Compare timestamp and value. Stop the drill reader with `docker stop cxop-restore-check` and remove its container with `docker rm cxop-restore-check`. Keep the restore volume until the result has been reviewed.

## 8. Measure capacity and exercise failover

Run a representative pilot including busy periods, dashboard queries and backup activity. The 10 GB/day estimate describes incoming stream bytes. Size **each replica** using actual daily stored samples, measured storage growth per sample, and the 365-day retention setting. Add space for index growth, merge/snapshot peaks and free reserve. Measure filesystem use with `du -s -B1 data/storage` and `df -B1 data/storage data/outbox`. Track input bytes, produced samples, active series, queue utilization, write retries and p95 latency in the pipeline dashboard. Tune alert thresholds and delivery contacts against site targets. [Capacity formulas, queries and counters](deploy/RUNBOOK.md)

During a controlled pilot, stop **only VM2 storage** with `docker compose stop storage` on VM2. Observe VM1 accepting writes and the VM2 backlog increasing. Restart with `docker compose start storage`. Verify backlog drains during ongoing traffic and both replicas contain the expected sample. Size the outbox for measured encoded bytes per second times the tolerated destination outage, plus SQLite overhead and disk reserve. Record the burst rate and recovery time achieved. A full shared backlog can cause new samples to be dropped.

**Planned capture switchover:** set VM1 to `ROLE=standby`, recreate its collector, verify its capture role is zero and its WSS subscription is closed, then set VM2 to `ROLE=active` and recreate its collector. Use the command from step 6. Verify one active role, new decoded samples and both replicas draining. Reverse the order of hosts to return VM1 to active. Each node's standby process can drain its own pending writes.

**Unreachable active VM:** fence its power and automatic restart, or block its source egress at an independently managed firewall. Verify fencing out of band before promoting the other node. Restore the old host as standby before removing the fence. This two-VM design relies on manual fencing. Either Grafana URL can serve users; switching the UI URL during a VM outage requires the other URL or a site-provided load balancer.

## Production acceptance and ongoing operations

- Record the release and image digests, schema bundle checksum, active host, measured capacity, tested outage duration, backup prefix and restore result.
- Accept AP monitoring when a real source event decodes, the expected value and timestamp appear on **both** replicas, Grafana displays it, and the monitoring team receives a test notification.
- Record the possible data gaps. An abrupt stop can lose a partially collected group. Loss of the active disk can lose pending outbox entries. Source replay following a disconnected WSS session is unconfirmed. A restored replica needs historical data from backup or its surviving peer.
- For a planned shutdown, demote capture, allow queues to drain, stop backup timers, then stop the Compose services on both nodes. Restart the platform in standby, verify health and restore exactly one active collector.
- Upgrade the standby first, verify it, perform a fenced switchover, then upgrade the former active. Keep the previous images, configuration, bundle and tested backup for rollback. If disk formats change, restore a compatible snapshot into a fresh volume. Follow the [recovery and rollback procedures](deploy/RUNBOOK.md#promotion-shutdown-and-recovery) for loss of a node or its local disk.

| Symptom | First check |
| --- | --- |
| Gateway unhealthy or targets down | Both DNS names from containers, published `BIND_IP`, TCP 8443, certificate SAN, CA and mounted PEM permissions. |
| Streaming configuration fails while discovery runs | The active collector starts the inventory scheduler first and then loads the streaming configuration. A missing decoder or invalid subscription sets `cxop_stream_startup_failed` to 1 and logs `stream_configuration_failed`. Correct the capture files and restart the workspace collector to retry streaming. The last successful inventory timestamp shows when discovery last completed. |
| Collector exits on startup | Check shared prerequisites such as storage TLS, outbox ownership, inventory credentials configuration and free space. |
| WSS returns HTTP 403 | Each subscription retries twice with backoff. OAuth obtains a fresh token for each retry, and file-based authentication rereads its token file. A third 403 logs `subscription_forbidden_retries_exhausted` and stops that subscription. A successful upgrade resets the retry budget. After correcting access, restart the affected workspace collector to resume the stopped subscription. |
| Source refuses WSS upgrade | Verify token file or OAuth exchange, source permissions, endpoint version, event-type filter and source TLS trust. |
| Connected, no AP panels populated | Check received → decoded → produced → pending counts, mapper rules, timestamps, generated dashboard and selected time range. |
| Backup stale | Check the systemd journal, credentials, object-store permissions, local snapshot space and the completed UTC date prefix. |

## Multiple source workspaces

Use this mode when one trusted operations team monitors several Central workspaces or appliances. Keep VM topology, shared transport PKI, storage, backup and the node's active/standby role in the node-local `.env`. Keep source URLs and authentication mode in `site/workspaces.json`. The generated Compose overlay supplies all source settings explicitly, overriding the single-source `CXOP_*` connection settings. Each active process polls only its workspace and caches only its own token. Both storage replicas and Grafana are shared.

1. On both VMs copy `config/production/workspaces.example.json` to `site/workspaces.json`. Give each source a permanent local ID such as `cxop`, `central-a` or `central-b`. Keep the IDs and ordering identical on both VMs. The example starts with inventory only. Set each inventory URL to the tenant's verified AP endpoint. Central A and B may have the same regional URL and issuer. Create the API client in the corresponding GreenLake workspace and Central instance for each. The ID in this file is an operator-assigned label. The issuer determines access from the credentials. Verify a known AP or site per source before accepting its inventory.
2. Install secrets separately on both VMs. With the default SITE setting, use these paths:

   | Workspace | Private files |
   |---|---|
   | `cxop` | `site/workspaces/cxop/capture/inventory-token` and `ca.crt` in that directory for the example's private CA |
   | `central-a` | `site/workspaces/central-a/capture/client-id` and `client-secret` in the same directory |
   | `central-b` | `site/workspaces/central-b/capture/client-id` and `client-secret` in the same directory |

   Each file contains just its own value. Apply the collector read permissions from the single-source installation. For a confirmed on-prem client-credentials issuer, set `token_endpoint` and install that appliance's own client files. Omitting the issuer selects a workspace-local externally rotated bearer token. For streaming, set `stream_enabled` to true only after installing that workspace's reviewed `capture.json`, decoder bundle and WSS credentials in its own capture directory. With `stream_base_url` set, REST and WSS share one workspace credential provider and token cache. Set `client_id_file` and `client_secret_file` to filenames in this workspace?s capture directory. Keep the values in those private files. Copy [the workspace capture template](config/production/streaming/capture.workspace.example.json) into the directory. Each stream?s `endpoint` starts with a slash and is appended to the WSS base, preserving any gateway prefix. Supply the release-verified path and event types. Omit the capture-level `credentials` block in this mode. Existing configurations without a stream base continue to use full WSS URLs and capture-level credentials. Provision a writable `${DATA}/workspaces/<id>/outbox` on each VM with the same collector ownership as the single-source outbox.
3. From the repository root, use the project's Python environment on both nodes. Store the generated overlay alongside the checkout and use **both** Compose files for management commands.

   ```sh
   python tools/workspaces.py site/workspaces.json
   docker compose -f compose.yaml -f .workspace-build/compose.json config -q
   docker compose -f compose.yaml -f .workspace-build/compose.json up -d --build
   docker compose -f compose.yaml -f .workspace-build/compose.json ps
   ```

   The first listed source uses service `collector`. The others use `collector-<id>`. For failover, fence the old active node for **all** sources, change ROLE on the promoted node and recreate all collector services with the overlay. After changing the manifest, rerender on both VMs and recreate gateway, storage and Grafana to load their generated bind-mounted configs. When removing a source, explicitly stop its old service and preserve or drain its outbox before removal. Allow CPU, memory and queue disk headroom for each additional collector.
4. Open **CX-OP deployed AP inventory** and choose **Source workspace, then School**. Both the school list and the AP table filter on the workspace. Telemetry gains its workspace label before it enters the outbox. Scrapes attach the same label to inventory and collector health. For a commissioned AP measurements dashboard run `python -m tools.ap_dashboard <approved-capture.json> --workspaces` and provision the output as `access-points.json` using the existing dashboard procedure. Measurements only populate for workspaces with those approved mappings. Pipeline panels can show fleet-wide totals.
5. For migration, fence the legacy collector and drain both replica queues before switching modes. Copy existing credentials only to the source whose tenant you verified. Multi-workspace mode starts a fresh workspace-local inventory and outbox. Historical single-source samples keep their original labels and remain accessible through their original queries until expiry. Never reuse one workspace ID or outbox for a different tenant.

**Grafana access.** This deployment provisions one shared operations data source. Anyone authorized to query it can query every source workspace, including through Grafana Explore. A dropdown or a folder permission does not enforce tenant isolation. If schools or customers require mutually private access, restrict this shared endpoint to the operations team. Give each tenant a separately authorized backend or an enforcing query proxy and its own Grafana organization/data source before granting tenant access. The collector's source credentials stay outside Grafana.

## Schools and AP dashboards

The Schools overview is provisioned in **Dashboards / CXOP**. Choose a workspace and school to aggregate AP status, associated clients and radio utilization. Open **AP** in **Dashboards / CXOP / School** using the dashboard links to carry the selection and time range. The existing pipeline, inventory and commissioning views remain in the **CX-OP** folder. Select a workspace and school before drilling into an AP. The dashboards use the authenticated REST inventory for AP identity and school membership.

In each entry of `site/workspaces.json`, select the measurement sources using `"rest_metrics": ["aps", "radios", "clients"]` and set `"rest_poll_seconds": 300`. Omitting the list keeps daily discovery and WSS behavior only. Apply the generated Compose overlay and recreate the collectors and Grafana after updating the manifest or provisioning. The examples use 300 seconds for real workspaces and 30 seconds for the simulator. The measurement poller waits for the first complete daily inventory, uses the same rate-limited REST client, and puts each batch of numeric samples through the existing disk queue to both replicas.

| AP dashboard section | Source and interpretation |
|---|---|
| AP | REST AP status, CPU and memory snapshots. The emulator also charts timestamped AP WSS status reports, missing reports and resource measurements. A missing report and a reported offline device are distinct. |
| Radio | The REST radios collection supplies a channel utilization percentage and a client count for each AP and radio number (0–10). The emulator also emits radio configuration and twelve RF/traffic measurements per radio via WSS. |
| Clients | Both charts follow the AP selector and dashboard time range. The AP collection reports total associated clients and the radio collection provides the per-radio breakdown. The separate unified clients collection still supplies school-level state counts for other queries. These datasets can differ in scope and observation time. Only known inventory sites and a fixed set of states are recorded. Client names, MACs and addresses are excluded from the time series. |

REST samples carry the poll start time. Optional missing fields omit the measurement. The collector publishes school client totals after a complete successful traversal and emits zeros for absent states. AP and radio records are committed in batches of up to 1,000 samples, so a failed later page can leave a partial device snapshot. Inspect `cxop_rest_snapshot_last_success_seconds` and `cxop_rest_snapshot_failures_total` by source for freshness. Fixed row limits per traversal are 30,000 APs, 330,000 radios and 1,000,000 client records. Each poll reads up to 1,000 rows per request. Size the interval for the busiest workspace and monitor the API budget and replicated sample rate.

Production WSS telemetry still requires the release-matched decoder, verified event types and approved mappings. REST dashboards can run independently while commissioning those streams. The local demo uses a synthetic Protobuf envelope. [AP list](https://developer.arubanetworks.com/new-central/reference/getaccesspointsv1) · [Radio list](https://developer.arubanetworks.com/new-central/reference/getradiolistv1) · [Unified clients](https://developer.arubanetworks.com/new-central/reference/listunifiedclients)

### Schools dashboard measurements

Enable `aps`, `radios` and `throughput` in the intended workspace's `rest_metrics`. The optional `clients` poll supports the separate client-state views. Regenerate the workspace Compose configuration and recreate the affected collector after a manifest change. The emulator and production example manifests enable school throughput. Existing live workspaces must opt in and permit the site-filtered client usage GET.

* Total APs and table membership come from the selected workspace and school's managed inventory, including its retirement grace period. The production collector records the timestamp of each explicit REST ONLINE/OFFLINE status with the outbox transaction. Missing means no accepted AP or radio measurement in 15 minutes. Down means a fresh OFFLINE observation. Set the AP poll interval comfortably below 15 minutes. The emulator uses AP stream timestamps and a five-minute freshness window. The no-recent-report and down cards use that freshness distinction. The separate missing-performance card counts roster APs with no streamed CPU, memory or radio channel-utilization sample for 15 minutes. An AP that keeps reporting Down can also count as missing performance samples.
* Last reported data uses the latest accepted AP monitoring stream sample or AP/radio REST observation. REST times indicate when the collector polled the data. Stream times come from the validated payload. The emulator uses only stream measurements for this column so a silent AP stays visible. Fresh data with stale or absent status is shown as Unknown. Online APs can have a null vendor last-seen time. The production cache follows AP moves and survives a collector restart on the same disk. A fresh standby disk starts learning status at its next successful poll. A device with no available history shows Unknown and Never reported. Production storage must scrape `cxop_inventory_ap_data_seconds` and `cxop_inventory_ap_last_report_seconds` with the same workspace label as the AP roster.
* Overall throughput uses the selected school's client usage, which can include wired clients. Each point is (TX bytes + RX bytes) times 8 divided by the source bucket duration in seconds. Both the headline and the trend use the latest completed bucket within 20 minutes of each evaluation time. The chart holds that interval average until the next sample or the freshness limit. Polling costs one request per inventoried site per sweep at intervals of at least five minutes. Overlapping responses reuse the same series and timestamp. Confirm API availability and request quota for the target workspace. [Central client usage reference](https://developer.arubanetworks.com/new-central/reference/getclientsusage)
* Radio utilization is the arithmetic mean of reported TX + RX utilization by band and radio number. Channel utilization is the mean reported channel busy percentage by band and channel. Client charts sum the associated client counts in each group at each completed radio-list snapshot. Unsupported or absent measurements contribute no observations. Some firmware omits client counts, so totals may be partial. [Central radio list reference](https://developer.arubanetworks.com/new-central/reference/getradiolistv1)

### Selected AP measurements and alerts

Open **CXOP / School / AP** and select a workspace, school and device. The overview shows uptime, overall AP throughput by radio, CPU utilization, memory utilization, power consumption and alerts. Each radio throughput series adds five-minute TX and RX byte-counter rates and converts the result to bits/s. CPU, memory, power and throughput use smooth line interpolation; uptime uses linear interpolation. Alerts use the Alerts WebSocket subscription.

The supplied APSystemStat has CPU and memory utilization and no temperature reading. Enable the verified system-stat route with `cxop.ap_measurements.system_observations` and register `ap_cpu_utilization_percent` and `ap_memory_utilization_percent` with timestamp unit `ms`. Production also accepts existing REST CPU/memory samples when supplied. Temperature requires an AP sensor field, documented units and a source timestamp.

Enable `ethernet` in the workspace's `rest_metrics`. The collector pages the AP list, retrieves each managed AP's port list, selects entries with connector `RJ45`, and requests throughput using the exact returned serial number and port index. HPE documents indices 0 through 6 for trend requests. USB and unknown connectors are excluded. The resulting REST series carry the interface name, port index and role. The Schools dashboard uses the role to scope wired findings to identified uplinks. [HPE port list](https://developer.arubanetworks.com/new-central/reference/getaccesspointportlistv1)

For custom panels the collector provides source-timestamped TX or RX bits/s and a percentage calculated as 100 times the most recent rate divided by the numeric port speed observed during the poll. Percentages are timestamped at poll time and require a rate no older than two sample intervals (capped at 15 minutes). Unknown/Auto speed leaves bits/s available. Historical rates do not establish historical speed. [HPE port throughput](https://developer.arubanetworks.com/new-central/reference/getaccesspointportthroughputv1)

Size the API budget before enabling large real fleets. Each sweep costs an AP list page per 1,000 APs, at least one port-list request per AP, and a trend request per eligible port. The worker shares the existing eight-requests-per-second limiter and waits at least five minutes after a sweep. With 20,000 APs and one Ethernet port each, 40,020 requests take at least 84 minutes before latency, other consumers or throttling. Each request retrieves the default three-hour history. If sweeps exceed that window, history can have gaps. Repeated source timestamps are skipped within a run; after restart the existing VM timestamp deduplication applies. Review the Ethernet poll failure and last-success metrics when commissioning.

**AP alert history.** Grafana queries Loki by workspace, AP and dashboard time range. The table displays up to 1,000 newest records with severity, state, operation and summary. Only APs explicitly listed in the event's impacted-device serials match. Client MACs and additional details are omitted. Treat free-text summaries as sensitive. [Loki query reference](https://grafana.com/docs/loki/latest/query/log_queries/)

1. Provide an external durable Loki-compatible store accessible from both production VMs. Configure its retention, backup, access policy and TLS trust independently of the metrics replicas. The local emulator uses a private Loki container, a persistent Docker volume and 24-hour retention.
2. Set `CXOP_LOKI_PUSH_URL` to its HTTPS push endpoint, including `/loki/api/v1/push`. If required, place a bearer token in the workspace capture directory as `loki-token`. A private CA for the collector may be mounted and selected with `CXOP_LOKI_CA`. Set `CXOP_LOKI_QUERY_URL` to the Grafana read endpoint and supply `CXOP_LOKI_QUERY_AUTH` through the deployment secret environment if required. Grafana must trust the read endpoint certificate. Use separate writer and reader access. Dashboard selectors are for navigation within a trusted Grafana organization.
3. In that workspace's capture configuration and schema bundle, register the verified 3.0.4.4 Alerts v1 endpoint and event type under `alert`, mapped to the supplied `AlertStreamingMessage` and verified envelope. The alert sink uses the matched message directly. Recreate the collector and Grafana for new environment settings. The emulator's event names and envelope are local simulation contracts.
4. Alert delivery uses its own SQLite queue inside the workspace outbox, limited to 10,000 entries, one MiB per entry and the shared disk budget. The writer checkpoints after Loki acknowledges. Failed writes retry with a backoff of up to 60 seconds. A persistent refusal blocks that queue and can eventually drop new alerts. An ambiguous acknowledgment can replay a record. Losing an unreplicated queue disk or missing source frames during disconnection can lose alerts. Retained history begins when capture and delivery are enabled.

### Selected AP client streaming panels

Open **CXOP / School / AP** and expand **Clients**. The first two charts show REST counts. Three additional time series aggregate the Unified Client v1 stream for the selected AP. In the local emulator, six synthetic clients per modeled AP generate binary Protobuf state and stats records over the demo WebSocket. Their states and signal strength vary, a subset roams among APs at its school, and TX/RX retry, drop and error counters reset hourly. Allow two observations for a connected client and the next 30-second snapshot for frame rates. At larger simulator sizes the per-client update period increases with the sweep duration.

For production, add the appliance-verified v1 URL and event types under `streams.unified-client` in the workspace capture configuration. Map the selected event types to the generated `network_monitoring.clients.v1.StreamClientMessage` in the reviewed release adapter. The accumulator reads the routed payload directly. The adapter must supply the CloudEvent occurrence time in nanoseconds for state reports. Stats use their own Protobuf timestamp. Preserve the schema manifest and checksums. Use `"client_measurements": {}` to enable the state panel. Add `"snr_unit": "dB"` only after confirming units, and `"frame_counters": "cumulative"` only after confirming all six frame fields are populated cumulative counters, including real zeroes. The supplied proto3 scalar fields have no presence bits. Omitted/zero SNR is excluded; the accepted domain is -128 through 127 dB. The emulator opts in to both settings. Recreate the affected collector after changing configuration.

* State counts use the most recent state per tenant/client and mapped AP. Fresh stats renew connected observations at the same AP. Stale states expire after 15 minutes. Until the stream observes a client it cannot contribute to this view. Stream interruption and sparse events can cause undercounts. Compare to the REST snapshot for overall association counts.
* SNR uses one usable reading per connected wireless client from the last five minutes, with nearest-rank p10 and median. A missing distribution produces a gap.
* Each frame series sums the latest per-client rate in frames/s from two consecutive stats reports on the same AP within five minutes. Duplicated or older observations cannot advance the baseline. A counter decrease, expired baseline or change of association needs a fresh pair. These rates describe reporting connected clients and can cover different sampling intervals.
* The collector commits compact client state and counter baselines in bounded batches to its local SQLite outbox database. Only a hash of tenant and normalized client MAC is used as an internal key. IDs, MAC addresses and user names are excluded from the metric labels. Recent client state survives a restart on the same disk. AP aggregates go through the replicated numeric outbox; a replacement disk or fresh standby rebuilds local client state from new reports.

#### Individual client observations

The Clients table shows up to 1,000 newest state or stats events for the selected workspace, school, AP and time range. A client can have multiple rows. State reports contain connection state and type, with band, channel, PHY and SNR when available. Stats reports can contain byte counts, SNR and the six directional frame counters. Frame fields require the cumulative-counter setting; SNR requires the dB setting. An omitted or zero byte count is left blank because proto3 cannot distinguish the two. The emulator sends these fields over its Unified Client WebSocket.

Enable `"detail_table": true` inside the workspace's existing `client_measurements` object and configure the Loki push and Grafana query endpoints described above. Recreate the collector after changing its capture configuration. Production detail capture is opt-in. The collector stores only accepted observations linked to managed inventory. Each row carries a pseudonym derived with a per-database secret. It survives restarts on the same disk and changes on a fresh disk. Client identifiers appear in the JSON log body only. Limit access and configure Loki retention and capacity for the additional event volume; expect roughly one log row per accepted client report. Detail batches use a separate local pending queue (up to 10,000 batches within the shared outbox disk budget). Full queues drop new detail batches; retries after ambiguous acknowledgments may repeat rows.


### Selected AP radio streaming panels

The AP dashboard?s **Radio health and configuration** section combines existing REST channel-utilization and client counts with AP stream measurements. The stream panels show total channel busy, TX and RX airtime, non-Wi-Fi interference, noise floor in dBm, channel quality (source score), retry/drop percentages, reported byte counts and absolute retry/drop counts. Byte and frame totals retain their source values. Each configured stream metric uses the source RFC3339 timestamp converted to milliseconds.

For the supplied alpha AP schema, instantiate one `cxop.radio.RadioMapper` as `release.radio_mapper` in the workspace adapter. Register the appliance-verified RadioInfo event with `Route(RadioInfo, radio_mapper.info)` and RadioStat with `Route(RadioStat, radio_mapper.stats)`. Subscribe to both events and approve `ap_stream_radio_info_seconds` plus the twelve `ap_stream_radio_*` measurement names shown in the emulator capture file, each with timestamp unit `ms`. The schema-specific route keys and production envelope must match the enabled appliance API. The emulator event names are simulation-only.

RadioInfo establishes the mapping between the AP, radio MAC and radio number (0 through 10). The collector stores accepted configuration updates with the metric batch on its local SQLite disk. A restart on that disk restores the mapping. A new standby needs fresh RadioInfo. Stats without an active matching identity or with a contradictory band are rejected. Optional measurements are emitted only when present. Radio MACs stay out of metric labels. The details table uses the inventory scrape `cxop_inventory_radio_info` with the workspace label; it shows the last reported configuration and timestamp. Explicit deletions remove radios from the current view. TX power is the reported numeric value; confirm its unit and scaling for the installed release before assigning a unit.

### Selected AP monitoring details

On **CXOP / School / AP**, choose the workspace, school and device. The numeric panels query VictoriaMetrics. The report tables query Loki for that AP over the selected time range. Hardware, configured services, event subscriptions and field presence determine which panels have data. An absent field leaves a gap. A reported zero is plotted.

The emulator capture in `config/emulator/streaming/capture.json` demonstrates these fields with the supplied `network_monitoring.ap.v1alpha1` schema. Before enabling the same projections on a live workspace, verify the subscribed API version, generated payload classes, CloudEvent routes, identities, time semantics and units against the installed release. The emulator event names are local. A production AP v1 subscription requires its matching schema and adapter.

In the workspace capture, enable the desired AP event types, configure their routes in the release adapter, and approve their numeric names in `metric_units` using the emulator capture as a reference. The projector emits millisecond sample timestamps from the source timestamp. The optional `ap_reporting` object enables detailed projections. It accepts maps for `ssid`, `vap`, `vlan`, `role`, `tunnel` and `probe`. Each maps up to 64 source identities to distinct short aliases per workspace per family. The probe identity combines IP, owner, source interface, tunnel index and tunnel name with vertical bars. The VAP identity is its BSSID. Where detail reporting is enabled, unlisted resources can still appear in the Loki report bodies. Use Grafana Explore for VAP reports beyond the numeric chart allowlist. Secure Loki access because report bodies can contain network configuration and identifiers.

Ethernet charts use the discovered Ethernet port mapping. Traffic counters show reported cumulative values. Power, AP uptime, latency, jitter and cellular signal use reported units where the supplied definition leaves the unit unspecified. Tunnel uptime uses seconds. The demo streams examples for all report families. Enable the Loki push endpoint and provision the Loki Grafana source for report tables. AP detail reports use a disk-backed queue capped at 10,000 batches per collector. Watch the collector's detail_dropped frame counter for overflow.

### Reading the Schools dashboard

Start with the inventory and the radio and wireless-client coverage cards. The denominator is the discovered school roster. A client observation is dated by the most recent accepted wireless state or eligible connected-client stats event; rereading the collector snapshot does not refresh it. An empty AP may have no client observations. The associated-client total includes recent REST reporters only.

The investigation table shows qualifying observations from the last 15 minutes. Click the AP name for the selected workspace, site and time range. The initial triage thresholds are 70% channel busy, 15% non-Wi-Fi interference, 10% radio retries and client p10 SNR below 20 dB. Probe loss and increases in uplink CRC or drop counters also qualify. Uplink findings require matching AP and port identifiers from the REST Ethernet poll. Probe groups require consistent target aliases within the workspace. Interpret the separate signals together; each is evidence to investigate. A circuit upgrade decision also needs the actual provisioned capacity.

The capacity tables count five-minute intervals with at least one radio report and all observed samples at or above 70%. Six such intervals qualify as 30 busy minutes; they may be separated. The weekday option uses 07:00 inclusive to 17:00 exclusive Singapore time. The weekly table evaluates the daily threshold at UTC day boundaries. It will be sparse until enough history accumulates. The throughput and client peak charts use rolling 24-hour windows across all hours. Choose a multi-day dashboard range for comparison. Confirm coverage and compare similar school days before acting on a trend. The demo uses one-day retention; production retention supports longer comparisons.

The complete AP inventory shows device name, reported IPv4/IPv6 addresses, hardware model, firmware, status and report times. The roster comes from REST discovery. Device details come from the latest scoped AP Monitoring APInfo report in Loki during the 24 hours ending at the selected time. Enable the release-matched APInfo route, AP reporting, and Loki for these columns. Silent inventory members remain in the table with blank detail cells. The addresses stay in report bodies; the school label narrows the query. Newly deployed collectors populate school-indexed reports as APs send them.
