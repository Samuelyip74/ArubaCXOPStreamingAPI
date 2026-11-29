# Grafana for Aruba Streaming API

**Current release:** [Version 1.0.0 build 07](release-note/2026-11-29-1.0.0-build-07.md).

The VirtualBox portal now includes seven administration pages, configuration recovery, offline portal updates and local operator guides. See [deployment](Deploy.md#virtualbox-laptop-appliance) and [portal operations](Runtime.md#appliance-portal).

This release provides the collector, data stores, gateways, dashboards and deployment tools for a two-node Aruba telemetry installation. Production deployment and local simulation use separate Compose projects.

| Task | Procedure |
|---|---|
| Commission the production pair | [Deployment and acceptance](Deploy.md) |
| Configure automatic ownership transfer | [Pacemaker installation and fencing](deploy/ha/README.md) |
| Operate an installed system | [Runtime procedures](Runtime.md) |
| Recover a node or a database | [Backup and recovery](Backup.md) |

Access the installed manual at `https://<node-DNS>:8444/`, substituting `DOCS_PORT` when configured. The loopback-only workstation overlay serves the manual at [http://127.0.0.1:8444/](http://127.0.0.1:8444/).

## Where to configure the project

Start in [config/](config/). Choose `emulator` for the local demo or `production` for the two-VM deployment.

| To change | Running emulator | Production |
| --- | --- | --- |
| Topology and connections | The emulator workspace defines REST, WSS, OAuth, AP count, schools and frame rate. Root `.env` selects the manifest, capture file and Grafana port. [Emulator defaults](config/emulator/topology.env.example) | Each VM’s root `.env` sets its role, both node addresses, bind address, host paths, backup destination and queue limits. [Production defaults](.env.example) |
| Streaming API | Edit [capture.json](config/emulator/streaming/capture.json) for the collector’s subscription, credentials mode, reconnect policy and enabled measurements. Compose mounts this exact file. | For multiple workspaces, set the WSS base and OAuth file references in `site/workspaces.json`. Copy the [workspace template](config/production/streaming/capture.workspace.example.json) to `${SITE}/workspaces/<workspace-id>/capture/capture.json` and set the endpoint paths and subscriptions on each VM. Single-source deployments use `${SITE}/capture/capture.json`. [Capture template](config/production/streaming/capture.example.json) and [OAuth settings](config/production/streaming/oauth.example.json) are safe starting points. The private directory also holds the reviewed decoder and credential files. |
| Grafana server and access | [Server settings](config/emulator/grafana/server.env) | [Server settings](config/production/grafana/server.env) |
| Grafana panels and queries | [Schools and AP dashboards](config/emulator/grafana/dashboards/CXOP/) | [Schools and AP dashboards](config/production/grafana/fleet/CXOP/) ? [Pipeline and commissioning dashboards](config/production/grafana/dashboards/) |
| Grafana data sources and alerts | [Demo provisioning](config/emulator/grafana/provisioning/) | [Production provisioning](config/production/grafana/provisioning/) |
| Gateway and storage monitoring | [Local write gateway](config/emulator/gateway/haproxy.cfg) | [Gateway routing](config/production/gateway/haproxy.cfg) and [storage scrape targets](config/production/storage/scrape.yml) |

**Applying edits.** Grafana reloads provisioned dashboard JSON automatically. After editing the emulator Grafana server environment, run `docker compose -f compose.emulator.yaml up -d --no-deps grafana`. For streaming or topology changes, use the emulator startup command below. For a multi-workspace production change, regenerate and apply the Compose overlay on the intended node as described in [Deploy.md](Deploy.md#multiple-source-workspaces).

**Private files and Git.** Put deployment-specific workspace settings, capture files and credentials under `site/`. Keep VM topology in the root `.env` and runtime databases, backups and captures outside the source tree or in ignored locations. The examples, synthetic emulator configurations and Grafana server defaults under `config/` are intended for version control. Use placeholders there. See [.gitignore](.gitignore) for the exact exceptions. In a Git checkout, check a path with `git check-ignore -v --no-index -- site/workspaces.json`. Ignore rules apply to untracked files; rotate credentials that were previously committed.

**Upgrading an existing checkout.** Carry any locally customized dashboards from `deploy/dashboards/` and Grafana provisioning from `deploy/provisioning/` into the corresponding production Grafana directories above before recreating services. Also carry forward customized gateway and scrape files. For the demo, carry changes from the former `emulator/capture.json`, `emulator/dashboard.json` and `emulator/datasource.yml` into their new locations. Existing production credentials, decoder bundles and data continue to use the paths configured by `SITE` and `DATA`.

## Try the local AP emulator

The local Compose stack selects the entry named `emulator` in the workspace manifest. In this checkout, `EMULATOR_WORKSPACES_FILE=./site/workspaces.json` and `EMULATOR_CAPTURE_FILE=./site/workspaces/emulator/capture/capture.json` in the root `.env` select your private files. A clean checkout uses the equivalent examples under `config/emulator/`. The production renderer skips entries marked with `simulation`.

The workspace defines the AP inventory URL, WSS base, token issuer, client authentication method, credential filenames, private CA and streaming flag. At startup the demo generates the client ID, secret and TLS material in local Docker volumes. REST and WSS use the collector's shared OAuth provider. The emulator uses the supplied alpha AP payload and a simulator-only envelope and event types. Select **Workspace, School, then AP name** in Grafana.

**Local Grafana sign-in.** In the private root `.env`, set `GRAFANA_ADMIN_USER` (default `admin`) and a nonempty `GRAFANA_ADMIN_PASSWORD` before starting Compose. For a fresh demo checkout, copy `config/emulator/topology.env.example` to `.env` first. Use those credentials on the [Grafana login page](http://127.0.0.1:3300/login). Anonymous visitors have Viewer access. Existing accounts persist in the Grafana data volume. For password changes, follow [Grafana password rotation](Runtime.md#grafana-password-rotation).

The Schools dashboard uses REST inventory to scope every panel to the selected workspace and school. Start with telemetry coverage, then open an AP name in **Where to investigate** to see its underlying radio, client and infrastructure measurements. The 24-hour and seven-day tables identify repeated demand. **Capacity hours** switches those calculations between all hours and weekdays 07:00 to 17:00 Singapore time. The complete inventory includes silent APs.

Start at [CXOP / Schools](http://127.0.0.1:3300/d/cxop-schools) to see total, missing and down APs, the complete AP status table, client throughput and the radio and channel trends for the selected school. Open [CXOP / School / AP](http://127.0.0.1:3300/d/cxop-simulator) for device health and alerts. On that dashboard, expand **Radio health and configuration** for per-radio measurements or **Clients** for associated-client counts, signal quality and individual observations. The dashboard links carry the selection and time range.

With the default 12 APs across three schools, every seventh AP reports down, every eleventh stays silent, and every fifth healthy AP has a busier simulated radio. Pick School-001 to see AP00007 down and School-002 to see AP00011 missing. REST and WSS both model radio 0 on 2.4 GHz and radio 1 on 5 GHz. On the AP page, select a workspace, school and AP to see device health, Ethernet errors, probe quality, WLAN traffic, tunnels and cellular measurements. The AP overview shows uptime, combined throughput per radio, CPU, memory, power and alerts. The school inventory shows the latest reported IP addresses, model and firmware. The radio section shows per-radio airtime, interference, noise, quality, retries, drops, byte counts and the latest configuration.

The emulator serves its AP roster over authenticated HTTPS with the same AP list path and pagination contract as the poller. APs can be discovered before their first WebSocket event. Production settings, aging rules and recovery are in the [daily inventory setup](Deploy.md#daily-rest-inventory).

From the repository root with Docker Compose running, start the standalone demo and check delivery:

```sh
docker compose -f compose.emulator.yaml up -d --build
docker compose -f compose.emulator.yaml exec -T emulator python /demo/check.py
```

Open [Schools](http://127.0.0.1:3300/d/cxop-schools) for a read-only dashboard. Allow up to a minute for the first data. No Aruba account, token, AP inventory or production configuration is required. The demo generates its own credentials and uses separate Docker volumes.

The simulator sends up to 16 frames per second across the fleet by default. Each healthy AP emits up to 18 frames per AP subscription cycle, covering device, Ethernet, radio, WLAN, tunnel, probe and modem reports inside simulator-only Protobuf Any envelopes. The simulator clock supplies RFC3339 timestamps. In this demo, status true means up, and CPU, memory, channel utilization and retries are percentages. The collector stores samples through its SQLite outbox on both VictoriaMetrics replicas. Grafana reads the first replica. Only Grafana is published, on loopback, and demo retention is one day. Production status semantics, event routes and inventory require site verification.

To change the load, edit `simulation.aps` (1 to 20,000), `simulation.schools` and `simulation.frames_per_second` (0.1 to 1,000 across the fleet) in the selected workspace. Recreate the emulator and collector after editing the manifest. REST roster changes appear on the next scheduled inventory poll. At most 18 frames are emitted per AP per AP subscription cycle. Allow up to 18 times the AP count divided by the achieved frames per second for a full sweep, and set the reporting window accordingly. To stop the demo and preserve its volumes, run:

```sh
docker compose -f compose.emulator.yaml down
```

**Target HPE Aruba Networking Central On-Premises 3.0.4.4, AP Monitoring v1.** The deployment, durable delivery, operational dashboards and alerts can run now. Live capture requires the site's exact CloudEvent and stream schemas, approved event types and numeric mappings. No AP status can be asserted from the files available here. The initial workspace contained no code, release export, Git metadata or vendor fixtures.

## Release contract and commissioning

The 3.0.4.x on-premises guide confirms WSS, Advanced subscription requirements and the link to HPE's streaming contract. The gateway uses temporary OAuth access tokens issued for the local workspace. The linked developer guide specifies a Bearer header on the upgrade, a per-stream URL, server filtering with the comma-separated `event-types` query parameter, and delivery after the upgrade. The collector opens one socket per configured stream and independently validates the decoded CloudEvent type. [On-premises Streaming API](https://arubanetworking.hpe.com/techdocs/central-on-premises/olh/304x/GUID-9E71CED8-87AF-4BD2-AB91-E76FADDF10DB.html) · [On-premises API Gateway](https://arubanetworking.hpe.com/techdocs/central-on-premises/olh/304x/GUID-D8D52C6E-66FF-44FD-880A-92B1138C243A.html) · [WebSocket subscription and filtering](https://developer.arubanetworks.com/new-central/docs/streaming-api-postman) · [CloudEvents encoding](https://developer.arubanetworks.com/new-central/docs/streaming-api-events)

The 3.0.4.4 release notes and public developer references did not identify a downloadable, checksum-verifiable 3.0.4.4 schema bundle. The public AP reference examined shows an alpha schema. The 3.0.4.4 User Guide and GreenLake Account Home PDF downloads returned HTTP 403 during implementation. Capture uses a site-supplied v1 URL. No filename, event type, or v1 path is inferred from the alpha example. [3.0.4.4 documentation catalog](https://arubanetworking.hpe.com/techdocs/ArubaDocPortal/content/new-portal/cop.html) · [3.0.4.4 release notes](https://arubanetworking.hpe.com/techdocs/central-on-premises/pdf/3.0.4.4/HPE-Aruba-Networking-Central-On-Premises-3.0.4.4-Release-Notes.pdf) · [AP documentation](https://developer.arubanetworks.com/new-central/docs/streaming-api-event-ap-monitoring)

| Local configuration key | Evaluation for this deployment | Payload decoder |
| --- | --- | --- |
| `ap-monitoring` | Primary source for AP state and numeric statistics. Select only verified v1 event types. | Pending exact envelope, AP v1 schemas and approved fields |
| `gateway` | Separate device population. Evaluate site need and separately bounded gateway inventory before mapping. [Gateway reference](https://developer.arubanetworks.com/new-central/docs/gw-monitoring) | Disabled |
| `alert` | User-supplied [Alerts v1 payload](schemas/3.0.4.4/proto/alerts.proto) and [schema provenance](schemas/3.0.4.4/provenance.json). Lifecycle events carry free text and impacted entity identifiers. [Alert reference](https://developer.arubanetworks.com/new-central/docs/alerts) | Emulator routes AP-linked alerts to Loki. Production needs verified live routing and a Loki sink |
| `unified-client` | The supplied [Unified Client v1 payload](schemas/3.0.4.4/proto/clients.proto) carries client state or traffic statistics. AP-level metrics require approved aggregation and timestamp semantics. [Schema provenance](schemas/3.0.4.4/provenance.json) | Emulator streams state and stats. Production requires verified v1 routing and measurement semantics. |
| `aos-cx-switch` | The supplied [Switch Monitoring v1 payload](schemas/3.0.4.4/proto/switch.proto) documents eight event types, including device and interface statistics. Switch and interface metrics need their own inventory and label budget. [Schema provenance](schemas/3.0.4.4/provenance.json) | Emulator routes AP-linked alerts to Loki. Production needs verified live routing and a Loki sink |

These names are local configuration keys. Confirm each desired stream's availability, v1 URL, event-type list and license in the deployed instance. AP alert history uses a separate Loki event store when configured. Raw frames are discarded after decoding. A registered decoder may explicitly consume an event with zero observations.

The supplied [Audit Trail v1alpha1 payload](schemas/3.0.4.4/proto/audit_trail_v1alpha1.proto) is available for offline decoding as `network_services.audit_trail.v1alpha1.AuditTrail`. Its `occurred_on` field is epoch milliseconds. Live capture requires confirmation of the 3.0.4.4 endpoint, CloudEvent envelope and event type. Audit records can contain IP addresses and before/after configuration values. This deployment has no Audit Trail subscription, event store or Grafana mapping.

The supplied [Geofence v1alpha1 payload](schemas/3.0.4.4/proto/geofence_v1alpha1.proto) is available for offline decoding as `network_services.geofence.v1alpha1.StreamGeofenceMessage`. Its comments identify the following CloudEvent types.

| CloudEvent type from supplied schema | `geofence_event` branch |
| --- | --- |
| `com.hpe.greenlake.network-services.v1alpha1.wifi-client-geofence-crossed` | `wifi_client_geofence` |
| `com.hpe.greenlake.network-services.v1alpha1.asset-tag-geofence-crossed` | `asset_tag_geofence` |

Both branches carry an optional dwell duration in seconds. Use `HasField("dwell_time_in_seconds")` to distinguish an omitted duration from zero. Neither branch supplies an occurrence timestamp. Live routing requires verification of the endpoint, envelope and event types against the deployed release. Geofence events have no configured storage or Grafana mapping.

The supplied [Location v1alpha1 payload](schemas/3.0.4.4/proto/location_v1alpha1.proto) supports offline decoding with `network_services.location.v1alpha1.StreamLocationMessage`. Use `WhichOneof("location_event")` to select the branch after parsing.

| CloudEvent type from supplied schema | Payload branch |
| --- | --- |
| `com.hpe.greenlake.network-services.v1alpha1.wifi-client-locations.created` | `wifi_client_location` |
| `com.hpe.greenlake.network-services.v1alpha1.asset-tags.last-known-location.created` | `asset_tag_location` |

Floor-map coordinates and the Wi-Fi client's 95% uncertainty radius use meters. Zone dwell time uses seconds. The schema leaves the asset tag battery unit unspecified and has no payload occurrence timestamp. Live capture requires a verified 3.0.4.4 endpoint and CloudEvent contract. The deployment has no Location subscription, storage or Grafana mapping.

The supplied [Location Analytics v1alpha1 schema](schemas/3.0.4.4/proto/location_analytics_v1alpha1.proto) supports offline decoding as `network_services.location_analytics.v1alpha1.RssiEvent`. Check `HasField("raw_rssi")` and `HasField("proximity_rssi")` independently because both observations can occur in one payload. The schema provides no occurrence timestamp, CloudEvent type or units for `rssi_val`, `age` or `noise_floor`. Live routing requires the verified 3.0.4.4 endpoint and CloudEvent contract. Metric mapping also requires confirmed measurement units, timestamp semantics and an approved aggregation. Location Analytics has no configured subscription or dashboard.

### AP stream version selection

Choose one AP subscription version per collector in `capture.json` under `streams.ap-monitoring`. Both versions can have decoder entries in the same reviewed adapter bundle. The production example selects v1. To pilot the supplied alpha schema:

1. Set `api_version` to `v1alpha1` and set `endpoint` to the appliance's verified alpha WSS address. The public AP guide documents `/network-monitoring/v1alpha1/ap-events`. Set `event_types` to the exact alpha events enabled on your appliance.
2. Include the [supplied alpha schema](schemas/3.0.4.4/proto/ap_v1alpha1.proto) and its [generated binding](schemas/3.0.4.4/generated/ap_v1alpha1_pb2.py) in the private bundle. Register each selected event under `routes["ap-monitoring-v1alpha1"][event_type]` using its documented payload class and approved mapper. Both versions require the matching release envelope. Regenerate the bundle manifest, run the offline preflight, and validate a real frame before activation.
3. For v1, use the verified v1 endpoint, event types and payload classes under `routes["ap-monitoring"][event_type]`. The collector never falls back to the other route table. To change versions, update the configuration on both VMs and recreate their collectors following the fenced rollout procedure in [Deploy.md](Deploy.md). Compare units, timestamp semantics and metric meanings before reusing a metric name across versions.

### Build a reviewed 3.0.4.4 bundle

1. Obtain the **original filename and bytes** for the HPE CloudEvent envelope, AP Monitoring **v1** event messages for the selected event types, and all transitive imports. Optional streams need their corresponding 3.0.4.4 definitions. Obtain a non-secret export reference, exact message/type URLs, source time semantics and units, AP identity semantics, numeric units, valid ranges, state enum meanings, and sanitized real frames for acceptance tests. The referenced public guides describe the contract but do not prove patch-level schema identity.
2. Create `site/capture/plugins/v3044/`. Preserve the vendor import tree under `proto/`. Generate Python into the bundle root. Use a pinned compiler compatible with the installed protobuf runtime, record its version, and include its standard Google protobuf include directory. Example for Bash, run from inside `v3044` with a configured `PROTOC_INCLUDE`. Compile vendor files only.

   ```bash
   mapfile -d '' definitions < <(find proto -type f -name '*.proto' -print0)
   protoc -I proto -I "$PROTOC_INCLUDE" --python_out=. "${definitions[@]}"
   ```

3. Copy `examples/3.0.4.4/adapter.py` into the bundle. Bind its `envelope` to the generated CloudEvent class. Add one decoder module per selected stream. Set `routes[local_stream][verified_event_type] = Route(generated_payload_class, mapper)`. The common unpacker validates required CloudEvent metadata, reads the data oneof, preserves envelope time as epoch nanoseconds and checks the embedded Any type name against the registered class. Verify the exact envelope against the site export. Review binary payload routes and inner discriminators before using them.
4. A mapper takes `(payload, envelope)` and yields `Observation(metric, device, value, timestamp)`. Check presence (including proto3 implicit defaults/oneofs), bounds, state transitions and units against the reviewed schema. Use the authoritative source measurement time. If only envelope time is defined, use its nanoseconds and register `ns`; reject unsupported or missing times. Record metric meaning, numeric unit, source path, aggregation and timestamp path/unit alongside the mapper. Register each approved metric in `capture.json` under `metric_units` with its **input timestamp unit** (`s`, `ms`, `us`, `ns`). Each AP/metric pair must represent one measurement per millisecond. Aggregate multiple radios/interfaces only with an explicitly approved semantic rule.
5. From the repository root, record checksums of every original proto, generated module and decoder. Review and retain the manifest and bundle in your private release artifact store. Schema drift fails startup. The manifest is an integrity comparison to your approved copy. Protect that copy with normal release controls.

   ```bash
   b=site/capture/plugins/v3044
   python tools/schema_manifest.py "$b" --source "$EXPORT_REFERENCE" --compiler "$(protoc --version)" > "$b/manifest.json"
   ```

6. Copy `config/production/streaming/capture.example.json` to `site/capture/capture.json`. Replace the entire placeholder URL, select event types, and remove unselected stream entries. The example intentionally has an empty event list. With `"ap_identity": "automatic"` (the example default), the AP mapper supplies a verified, stable AP device identifier in each observation. Discovery starts on the first valid measurement. No per-AP setup or inventory download is required. Within one CX-OP identity namespace the same identifier always produces the same Grafana label on either VM: `ap-` plus the first 32 hex characters of its UTF-8 SHA-256 digest. The mapper must identify the AP itself and use the same representation across event types. For multiple tenants, use a stable tenant-qualified AP identity if their device identifiers can overlap. Never use client, event, or session identifiers as the source. Each collector admits at most 30,000 distinct aliases over the lifetime of its local registry. With legacy configurations that omit `ap_identity`, an existing `inventory.json` keeps its explicit allowlist and labels. Set `"ap_identity": "inventory"` to require that file. Switching existing devices to automatic mode starts new series with new labels.
7. Supply a rotated token in the configured file, or use the credential object in `config/production/streaming/oauth.example.json` as `credentials`. In GreenLake Account Home use **Manage Workspace → Personal API clients**. Confirm the local token endpoint, client authentication method and any scope using that workspace's 3.0.4.4 instructions. The built-in client credentials provider supports HTTPS form exchange using `client_secret_basic` or `client_secret_post`, reads mounted secrets each exchange, shares a token across topics and renews using the returned `expires_in`. If the local issuer needs a different exchange, use your provisioner and the file provider. Replace the file atomically before expiry. Workers detect changes within about five seconds during normal processing and reconnect. The on-premises guide describes a two-hour token lifecycle. No issuer hostname or fixed expiry is embedded. Set `CXOP_CA=/config/source-ca.pem` in the Compose environment file for private source/issuer trust.
8. Deploy the same reviewed bundle to both nodes. Run the collector's offline preflight with the deployment mounts before changing roles. Regenerate the AP dashboard only after the real mappings are approved, using a Python environment with the package installed. Save the output to a temporary file first, then install it as `config/production/grafana/dashboards/access-points.json` on both nodes. Approved AP status appears as the mapper's numeric state series. Record enum meanings in its panel description and handle unknown or stale state explicitly.

   ```bash
   docker compose run --rm --no-deps collector python -c "from pathlib import Path; from cxop.config import capture; capture(Path('/config'))"
   python tools/ap_dashboard.py site/capture/capture.json --rest-inventory > /tmp/cxop-aps.json &&
     install -m 0644 /tmp/cxop-aps.json config/production/grafana/dashboards/access-points.json
   ```

## Data flow and guarantees

```text
3.0.4.4 WSS → active Python collector → CloudEvent → selected payload → validated samples
                                                  ↓
                                  local SQLite outbox, FULL sync
                                 ↙                            ↘
                      VM1 mTLS write gateway          VM2 mTLS write gateway
                      VictoriaMetrics, 365d           VictoriaMetrics, 365d
                                 ↖                            ↗
                                  HAProxy health-checked query
                                           ↑
                                  Grafana on either VM
Each node -> daily local full backup -> optional S3 periodic full + daily database deltas
```

Each socket worker groups validated frames before writing them to the outbox. It starts a commit at 64 frames, once encoded payload reaches 1 MiB, or after a 10 ms collection window from the first accepted frame, whichever comes first. A complete final frame can cross the byte threshold. The worker waits for its commit before reading another group. A graceful shutdown flushes the partial group. Abrupt termination can lose the uncommitted group on each stream. Disk scheduling and sync latency add to the collection window. WebSocket flow control is limited to four buffered frames per stream, with a 4 MiB message limit and 4,096 samples per frame. One executor serializes SQLite access. Each worker has at most one outstanding disk operation. A validated frame is committed atomically with both pending counts. Independent delivery tasks post up to 256 frames or roughly 1 MiB per batch. Each destination advances its durable cursor only after HTTP 204. The prune transaction uses the slower cursor. Any transport error or other status retains the batch and retries indefinitely with capped exponential jitter. Stop or crash between remote acceptance and local commit can produce duplicates.

VictoriaMetrics receives deterministic metric, labels, value and millisecond source timestamp at its Prometheus import endpoint. `-dedup.minScrapeInterval=1ms` collapses identical retries. If different values share one metric/labelset/millisecond, VM dedup keeps the larger value. Sub-millisecond times are floored. Validate that resolution during commissioning. A 204 acknowledges the import request. VM streaming parsers can ignore invalid or out-of-retention rows and acknowledge before all bytes are durably flushed. Monitor VM rejection counters and verify reads. [Import and deduplication](https://docs.victoriametrics.com/victoriametrics/single-server-victoriametrics/)

The default 8 GiB cap applies to the main SQLite database. Reusable free pages may keep the file at its high-water mark. Reserve an additional 1 GiB by default and space for the rollback journal and filesystem overhead on a dedicated local filesystem. An offline target pins the common backlog. At the cap, reserve threshold or disk error, the collector counts the failed group's frames and known lost samples, logs the problem and reconnects with backoff. Existing queued data stays available for drain. Undecodable frames have an unknown sample count. Counters distinguish these from known dropped samples. Reconnect, role changes and host crashes can lose in-flight frames and source events during disconnection. No HPE replay or offset guarantee was established.

See the [two-VM deployment and recovery runbook](deploy/RUNBOOK.md) for installation, sizing, verification and restore. Run package checks with Python 3.12+ using `python -m pip install -e .` and `python -m unittest discover -s tests -v`. Router tests use Google's standard protobuf types. Live source acceptance requires the release bundle and real fixtures.
## Python REST client

Use [cxop/rest.py](cxop/rest.py) to call the CX-OP gateway. The same async client powers daily AP discovery. `RestClient.request` accepts an HTTP method, a gateway-relative path, query parameters, headers and optional body bytes. Call `response.json()` for JSON or use `response.body` for binary content. Pass JSON request bodies with `json.dumps(payload).encode("utf-8")` and the appropriate Content-Type.

```python
import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

from cxop.auth import inventory_credential
from cxop.rest import RestClient

async def main():
    url = urlsplit(os.environ["CXOP_INVENTORY_URL"])
    credential = inventory_credential(Path("/config"))
    api = RestClient(f"https://{url.netloc}", credential, ca_file=os.getenv("CXOP_CA") or None)
    first_page = await api.ap_page(path=url.path)
    print(first_page["total"])

asyncio.run(main())
```

### Named GET methods for New Central

`RestClient` exposes 62 read operations from the New Central 26.09 reference. Each method returns the decoded JSON response, including any pagination metadata. Python keyword names use underscores for HPE parameters containing hyphens. Each method’s docstring links to its HPE reference for filter syntax, timestamps, limits and permissions. [Method signatures and reference links](cxop/central_gets.py)

| HPE reference section | GET methods | Example |
|---|---:|---|
| Monitoring / Access Points | 37 | `await api.get_access_points_v1(limit=100, filter="siteId eq '12345'")` |
| Monitoring / Application Visibility | 4 | `await api.list_applications_v1(site_id=site_id, start_at=start, end_at=end, limit=20)` |
| Monitoring / Clients | 6 | `await api.list_unified_clients(limit=100)` |
| Monitoring / Devices | 3 | `await api.get_devices_v1(limit=100)` |
| Troubleshooting / Access Points | 12 | `await api.get_ap_ping_result_v1(serial_number=serial, task_id=task_id)` reads an existing task result |

Call these methods on demand with the appropriate workspace client. For cursor-based operations, pass the returned cursor as `next=` to fetch the next page with the same filters. Offset-based operations expose `offset=` where documented. Daily inventory continues to poll the AP list. Availability on a CX-OP appliance depends on its release. To refresh the cloud catalog during an upgrade, run `python tools/refresh_central_gets.py` with curl installed, review the generated method changes, and compare the coverage test with the new HPE schemas. [HPE New Central API reference](https://developer.arubanetworks.com/new-central/reference/getaccesspointsv1)

For other APIs, construct one client with the appliance HTTPS base URL, including any gateway prefix, and supply the release-documented path to `request`. Reuse the same instance for sequential or concurrent calls in one event loop. Token-file and OAuth providers both implement the client’s credential interface. HTTP failures expose their status via `RestError.status`. The client sends each request once, rejects redirects, and bounds responses to 16 MiB by default. Configure `max_response_bytes` for larger file endpoints. Daily discovery owns its existing five-minute retry and complete-snapshot rules.

For operation lookup, load a release-matched OpenAPI 3 or Swagger 2 document with `EndpointCatalog(json.loads(path.read_text()))`. Its `operations` dictionary indexes the documented operations by `operationId`, falling back to `"METHOD /path"` when absent. For an operation selected from that dictionary, call `await api.request(op.method, op.bind(path_parameters), query=query_parameters)`. Supply request and response fields according to that operation’s contract. Load each service document with its proper base prefix and bundle external path-item references locally. Discovery works without a catalog. An exhaustive release-verified operation inventory requires the complete 3.0.4.4 definitions for the deployed services. [HPE API gateway guide](https://arubanetworking.hpe.com/techdocs/central-on-premises/olh/304x/GUID-D8D52C6E-66FF-44FD-880A-92B1138C243A.html)
## Multiple source workspaces

For a CX-OP appliance and multiple Central cloud workspaces, use the [multi-workspace deployment](Deploy.md#multiple-source-workspaces). Each source gets a dedicated collector, credentials, daily inventory and queue on each VM. The inventory dashboard selects the source before the school. The single-source configuration remains available for existing installations.


Grafana and the administrator guide support optional Let's Encrypt certificates on both nodes. Follow [automatic browser certificate installation](Deploy.md#automatic-browser-certificates) for DNS validation, unattended renewal and upgrade steps.

In the local emulator, open **Schools → School-001 → F01-R01-AP00001 → Logs → AP syslog** to see a TLS heartbeat from DEMO-00001. The simulator shares one network identity, so only that AP sends syslog. Run `docker compose -f compose.emulator.yaml exec -T emulator python /demo/check.py` to verify the provisioned Grafana query. Production workspaces can enable TLS, mutual TLS and legacy UDP independently. [Syslog installation](Deploy.md#receive-syslog-from-discovered-aps)
