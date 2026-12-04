# Software Requirements Specification

**Grafana for Aruba Streaming API**  
Repository baseline 667ba28 · 4 December 2026 · Version 1.0.0 build 13 documentation (unreleased)

## 1. Purpose and system boundary

The system gives network operators a workspace-scoped view of schools and access points (APs) managed by Aruba Central On-Premises. An operator must be able to distinguish a device reported down from a device that has stopped reporting, inspect the measurements or events behind that conclusion, and diagnose interruptions in collection or delivery.

This specification records requirements evidenced by the checkout. Each numbered requirement has an observable acceptance condition. The references identify implementation and verification materials. Acceptance conditions describe checks to perform on a candidate deployment. Site-specific targets and evidence still needed for production acceptance appear in section 5.

| Actor or external system | Interaction |
|---|---|
| Network operator | Selects a workspace, school, AP and time range in Grafana. Investigates health, traffic, alerts and logs. |
| Deployment administrator | Commissions nodes, workspaces, credentials and storage. Controls ownership, backup, restore and upgrades. |
| Integration developer | Implements and verifies release-specific decoding against the site's Central contract and sanitized fixtures. |
| Central and managed APs | Central supplies REST inventory and optional measurements, OAuth credentials via its token service, and subscribed binary events over WSS. APs can send syslog directly to a configured receiver. |
| Storage and visualization services | VictoriaMetrics stores numeric samples. HAProxy routes storage access. Grafana presents the data. An optional Loki-compatible service stores events and detail records. |

**Operating profiles.** The production reference deployment uses two Ubuntu nodes with manual promotion or Pacemaker ownership. The VirtualBox appliance supports standalone and replicated configurations. The local Compose emulator supplies synthetic REST, OAuth, WSS and AP behavior for development and acceptance exercises.

## 2. Workspace configuration and collection

| ID | Requirement | Acceptance criterion |
|---|---|---|
| SRC-01 | Each production workspace shall have its own source settings, credential references, collector configuration and persistent queue. Production rendering shall skip simulation entries. | Render a manifest containing two production workspaces and one simulation. Inspect generated services, source settings and mounts for each production workspace and confirm the simulation is excluded. |
| SRC-02 | The active collector shall support REST discovery with WSS independently enabled or disabled. Discovery shall apply a complete paginated roster and retain an omitted AP through the documented 30-day grace period, extended by subsequent accepted AP data. | Disable streaming and complete a multi-page discovery. Confirm the roster appears, a rename or move follows the next successful refresh, and an incomplete refresh cannot retire devices. Check retention on either side of the grace boundary. |
| SRC-03 | For enabled topics the collector shall open the configured WSS endpoint with its authorized credential and selected event types, and retry interrupted subscriptions under the configured reconnect policy. | Observe the emulator receive the subscription filter. Interrupt and restore the connection. Confirm reconnect telemetry advances and newly received frames are processed. |
| SRC-04 | The collector shall load a verified release bundle and validate the envelope, selected event type, registered route and payload type before applying its mapper. AP v1 and the alpha pilot shall use their respective route keys. | Accept a matching fixture. Reject an unselected event, corrupt payload and mismatched Any type. Reject configuration with a missing route or a bundle that fails verification. |
| SRC-05 | Numeric mapping shall accept only approved metric names, finite numeric values, known timestamp units and permitted dimensions. Automatic AP enrollment on the generic decoder path shall be restricted to AP monitoring. | Submit a valid zero and confirm its stored timestamp in milliseconds. Exercise unknown metrics, nonfinite values, an out-of-range timestamp, port 32 and enrollment from a different topic. Confirm invalid input produces no sample from that frame. |

**Traceability.** See `tools/workspaces.py`, `cxop/workspace.py`, `cxop/config.py`, `cxop/auth.py`, `cxop/inventory.py`, `cxop/schema.py` and `cxop/v3044.py`. Verification starts with `tests/test_workspaces.py`, `tests/test_rest_inventory.py` and `tests/test_pipeline.py`. The production adapter template is `examples/3.0.4.4/adapter.py`.

## 3. Persistence, presentation and isolation

| ID | Requirement | Acceptance criterion |
|---|---|---|
| DAT-01 | The collector shall persist validated frames and associated staged identity state in SQLite before acknowledging a local commit. Committed pending work shall survive process restart. | Commit a frame and restart before delivery. Reopen the same outbox and verify the samples and their committed alias remain available. Exercise a failed commit and verify a staged alias is never promoted independently. |
| DAT-02 | In the two-replica profile, delivery shall track acknowledgements independently for each destination. A frame shall remain queued until both cursors pass it. A retry may replay a write whose remote success preceded a local crash. | Make one recipient unavailable. Confirm its backlog grows while the healthy recipient advances within queue capacity. Restore the failed recipient, drain the backlog and compare samples on both replicas. |
| DAT-03 | The collector shall enforce configured queue limits and disk reserve and expose dropped samples or queue failures. A shared outbox that reaches capacity can affect both delivery paths. | Exercise a full queue. Check the drop or queue-full outcome and the reported utilization. Resume delivery and verify existing committed work is recoverable. |
| UI-01 | Grafana shall list managed APs using the REST roster, including silent devices. School-to-AP navigation shall preserve workspace, school, AP and time selection as applicable. | In the default emulator locate AP00007 reported down and AP00011 missing in their assigned schools. Open AP detail from the school view and verify its selected identity and interval. |
| UI-02 | Enabled measurement sources shall support AP investigation through their provisioned panels, including device, Ethernet, radio and client measurements. Alert, detail and syslog history shall use the configured Loki data source. | With synthetic events flowing, query provisioned panels for a known AP. Check that labels and units match the source configuration and that another school's devices do not appear in the selected school's results. |
| LOG-01 | UDP and TLS syslog shall admit a direct IPv4 peer only when current discovery identifies exactly one eligible AP in the receiving workspace. Message-supplied hostnames shall have no role in attribution. | Test known, unknown, stale and ambiguous peers and a misleading hostname. Inspect the queue to verify only eligible records persist. Run the TLS emulator and provisioned AP log query, holding workspace and school constant while changing AP. Only the sending AP shall show the heartbeat. |
| OPS-01 | Operators shall be able to distinguish source silence, decoding failure and destination backlog through connection, message outcome, sample and queue metrics. | Interrupt a stream, submit an invalid frame and interrupt a storage destination separately. Compare connection state, rejected-frame count and per-destination pending samples on the pipeline dashboard. |

**Traceability.** See `cxop/service.py`, `cxop/outbox.py`, `cxop/alerts.py`, `cxop/syslog.py`, `cxop/metrics.py`, `config/production/grafana/` and `emulator/check.py`. Relevant regression suites include `tests/test_pipeline.py`, `tests/test_ap_detail.py`, `tests/test_client_stream.py` and `tests/test_syslog.py`.

## 4. Deployment, security and recovery

| ID | Requirement | Acceptance criterion |
|---|---|---|
| SEC-01 | Production source credentials and tenant configuration shall be supplied privately. Inter-node metrics writes shall use mutually authenticated TLS gateways. Browser endpoints shall present certificates valid for their configured DNS names. | Use placeholder-only tracked examples. Verify gateway access with the authorized client certificate, rejection without it and certificate validation at the operator-facing endpoints. |
| HA-01 | Exactly one owner shall initiate source collection per production workspace. Automatic takeover shall depend on safe fencing and ownership of the shared resources. Manual promotion shall require stopping or fencing the previous owner. | In a commissioned pair perform the applicable failover procedure. Verify a single active owner, service address and state volume placement, resumed collection, and independent local metrics storage. |
| BAK-01 | Each production node shall support a daily local full backup. When S3 publication is configured, it shall publish periodic fulls and intervening database deltas, completing a recovery point by publishing its manifest last. | Restore a selected local full to an isolated destination. For S3, restore a completed full-plus-delta chain and check data and configuration. Confirm an upload lacking its completion manifest is ineligible. External Loki history requires its own backup policy. |
| OPS-02 | Production metrics retention shall be verifiable on each replica. The two-VM reference configuration shall specify 365 days. | Inspect the running retention flag independently on each storage instance after deployment or restore. For an appliance using a configured retention value, compare with that appliance's setting. |
| APP-01 | The VirtualBox appliance shall support first-boot configuration, portal administrator credential setup, workspace administration, configuration backup and restore, and offline updates. | Commission a disposable guest, confirm its new portal credential works and its bootstrap credential is rejected. Exercise configuration export and same-role restore, then verify portal access and workspace inventory after an update. |

**Traceability.** See `compose.yaml`, `.env.example`, `deploy/ha/README.md`, `deploy/RUNBOOK.md`, `deploy/virtualbox/guest/`, `Backup.md`, `Deploy.md` and `Runtime.md`. Verification materials include `tests/test_backup.py`, `tests/test_cluster.py`, `tests/test_appliance_portal.py` and the build 13 release note.

## 5. Verification and production acceptance

**Repository regression.** Use Python 3.12 or later. From the repository root install the package with `python -m pip install -e .` and run `python -m unittest discover -s tests -v`. The Linux collector image starts `python -m cxop.service`. For a change to a mapper, test a present zero, an absent optional field, an invalid range and a mismatched route.

**Integrated emulator.** In a fresh checkout copy `config/emulator/topology.env.example` to `.env` and set a private, nonempty `GRAFANA_ADMIN_PASSWORD`. From the root run:

```sh
docker compose -f compose.emulator.yaml up -d --build
docker compose -f compose.emulator.yaml exec -T emulator python /demo/check.py
```

The check exercises provisioned queries, storage and AP syslog selection. Record the checkout, configuration profile and observed result. Use the same verification paths after changing a production dashboard or collector mapping.

| Commissioning decision | Evidence needed for acceptance |
|---|---|
| Live Central integration | Site-approved 3.0.4.4 endpoints, permitted event types, licenses, credentials, checksum-verified decoder and sanitized fixtures establishing field, unit and timestamp semantics. Synthetic event names apply to the emulator only. |
| Capacity and service levels | Measure fleet size, peak frame and sample rates, API quota, disk growth, commit latency and backlog drain time on target hardware. The repository calls for a 20,000-AP exercise. Sustained production throughput, latency percentiles and acceptable loss require site-approved thresholds. |
| Availability and recovery | Agree the recovery time and recovery point objectives. Record a fenced failover, a measured restore and read/write verification on the deployment. The documented build 13 appliance exercise covered setup and emulator inventory; live Aruba connectivity and automatic failover require separate evidence. |
| Site services | Confirm DNS, trust chains, storage and backup capacity, retention policy and any external Loki or S3 service. Record ownership and restore responsibilities for each external dependency. |
