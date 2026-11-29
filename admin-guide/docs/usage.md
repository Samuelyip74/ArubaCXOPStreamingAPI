---
title: How to Use the System
---

## Start a commissioned installation

Use this procedure after initial commissioning or a planned shutdown. Run host commands in `/opt/cxop`. For a new deployment, complete [Installation](runbooks/installation.md) before enabling capture.

### Pacemaker startup

1. Boot both VMs. Verify that Docker is active, the local telemetry disks are mounted and both hosts can access the shared storage devices. Retain `ROLE=standby` in the base environment.
2. Start the node-local services on **each VM** and check the local database:

```bash
cd /opt/cxop
docker compose config -q
docker compose up -d --wait storage gateway admin-guide
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health
```

3. On **one node**, inspect `pcs status --full`. If the cluster was stopped, run `pcs cluster start --all` and wait for both nodes to report online. If the group was disabled, run `pcs resource enable cxop-service --wait=300`.
4. Confirm that `cxop-fs`, `cxop-ip` and `cxop-app` have the same owner. Run `findmnt --mountpoint /srv/cxop-ha` on both nodes. Only the owner should report the shared filesystem.
5. On both VMs run `systemctl start cxop-backup.timer`. Verify that Grafana responds at the floating address and that each enabled workspace has one active collector.

### Manual startup

1. Set `ROLE=standby` in the private `.env` on both VMs. Run `docker compose up -d --wait` on each and check `docker compose ps`.
2. Confirm storage health on both VMs and verify that the peer's collectors are in standby. On the designated active VM only, set `ROLE=active` and run `docker compose up -d`.
3. Start the backup timer on both hosts. Confirm one active collector per workspace and check for fresh samples on each replica.

## Restart a service

| Service | Automatic HA | Manual deployment |
|---|---|---|
| Grafana and workspace collectors | Run `pcs resource restart cxop-app` once. It restarts the managed application together. Check ownership using `pcs status --full`. | Run `docker compose restart grafana` or `docker compose restart collector` on the intended VM. Use `docker compose config --services` for additional workspace service names. |
| Storage or gateway | Check peer query service and queue headroom. Run `docker compose restart storage` or `docker compose restart gateway` on one node. | Use the same one-node procedure. Confirm both replicas receive new samples before touching the other node. |

A restart reuses the current container configuration. To apply changed credentials, environment variables or mounts, follow the [workspace rollout](runbooks/Runtime.md#add-a-workspace-or-school) or the [HA change procedure](runbooks/Runtime.md#automatic-cluster-mode).

## Shut down the entire pair

1. Schedule an ingestion gap. On **both VMs**, stop the backup timer with `systemctl stop cxop-backup.timer`. Check `systemctl status cxop-backup.service` and wait for any running backup to finish.
2. Follow the shutdown procedure for the installed mode.

   - **Pacemaker:** Inspect and record `cxop_pending_samples` for each workspace and replica. Allow queues to drain where possible. From one node run `pcs resource disable cxop-service --wait=300`. Verify the group is stopped, the shared filesystem is unmounted and the floating IP is released. Committed pending work stays in the shared outboxes. Then run `pcs cluster stop --all` while both nodes are online.
   - **Manual:** On the active VM, change `ROLE` to `standby` and apply it with `docker compose up -d`. Verify all workspaces stopped capturing. Keep collectors, gateways and both storage instances running until pending samples reach zero for reachable destinations. Record any backlog for unavailable destinations.
3. On **each VM**, run `docker compose stop` and check `docker compose ps --all`. Preserve the data disks, queues and backup sets. If the hosts must power off, run `systemctl poweroff` on each after its containers have stopped. Follow the startup sequence above to return the pair to service.

## Sign in to Grafana

Open the Grafana login page for your deployment and use the administrator account for its database. Follow [How to Log In](login.md) for the HA and manual deployment addresses, first sign-in and password recovery.

## Use Grafana

Start with the question you need to answer. Open **Dashboards** in Grafana's navigation menu. The installation provisions two similarly named folders. **CXOP** contains the school and AP views. **CX-OP** contains inventory, ingestion diagnostics and the commissioning dashboard.

| Question | Folder and dashboard | First action |
|---|---|---|
| Which APs need attention at a school? | **CXOP → Schools** | Select **Workspace**, then **School**. Read the coverage tiles before opening **Where to investigate**. |
| What happened on one AP? | **CXOP → School → AP** | Select a linked AP name in Schools to carry the workspace, school, AP and time range into the detail view. When opening AP directly, set **Workspace**, **School** and **AP name** in order. |
| Which devices did discovery find? | **CX-OP → Grafana for Aruba Streaming API - Deployed AP inventory** | Choose **Source workspace** when present, then **School**. Match the AP identifier to the device in Central. |
| Is telemetry reaching storage? | **CX-OP → Grafana for Aruba Streaming API - Ingestion and storage** | Follow capture, decoding, queue and write activity for the same period. |
| Which numeric measurements were commissioned? | **CX-OP → Grafana for Aruba Streaming API - Access points (3.0.4.4)** | Read the commissioning notice or select an AP if the approved metric dashboard has been generated. |

Jump to the [Schools panels](#schools-dashboard), [AP panels](#ap-dashboard), [inventory and commissioning dashboards](#deployed-ap-inventory-and-access-points-dashboards), [ingestion and storage panels](#ingestion-and-storage-dashboard), or [blank-panel checks](#confirm-the-source-of-a-blank-panel).

**Set the investigation period.** Use the time picker at the top right. For a reported incident, set an absolute start and end time and record the displayed time zone. Schools and AP open on the last hour by default. Ingestion and storage opens on the last six hours. Use the refresh control for a live incident. For a past incident, keep the interval fixed while moving between dashboards.

**Read a panel.** Expand a section using its row heading. On a time series, read time left to right, hover at the point of interest and use the legend to identify the radio, channel, port or destination. Check the vertical-axis unit before comparing values. A cumulative byte or packet count can fall when a device resets its counters. A rate already expresses change per unit time. A gap means the query returned no usable observation at that time. A plotted zero is a measured or query-derived value. For a table, read the column labels and observation time before following the AP name. Use the panel menu's **Inspect → Data** where available to examine the returned values.

## Schools dashboard

Select **Workspace → School**. **Capacity hours** controls the busy-minute and recurring-pressure calculations. Choose **All hours** or **Weekdays 07–17 Singapore**. The latter includes Monday through Friday from 07:00 up to 17:00 Singapore time. The other panels retain their own reporting windows.

### School health now

| Panel | How to read it |
|---|---|
| Total APs | APs in the selected school inventory. |
| APs with no recent report | Counts rostered APs without accepted telemetry in the last 15 minutes. A status-only update counts as a report. Check Last reported data in the inventory table. |
| APs missing performance samples | Inventory APs with no streamed CPU, memory or radio channel-utilization sample in 15 minutes. An AP reporting Down can also count here. Requires at least one of these measurements enabled in the workspace. A zero-valued sample counts as received. |
| APs down | Counts APs with recent data and an explicit recent Down status. A silent AP can appear in the no-recent-report tile instead. |
| Overall client throughput | Latest completed Central usage interval (TX + RX, bits/s). Holds the reported interval average for up to 20 minutes from its source timestamp. Gaps indicate older or missing samples. |
| APs confirmed up | Percentage of the selected school inventory with a fresh Up status and recent AP data. Missing and unknown APs stay in the denominator. |
| Associated clients | Sum of AP client counts reported in the last 15 minutes. Partial when APs are silent. |
| APs with radio telemetry | Percent of inventory APs with a streamed channel-utilization sample in the past 15 minutes. |
| APs with client events (any state) | Share of inventory APs with a wireless client observation in the last 15 minutes. Includes disconnects and failed connections, even for APs currently down. |

### Where to investigate

| Panel | How to read it |
|---|---|
| APs and radios to investigate | Read Finding, Observed value, Unit and Reading age together. Findings include channel utilization ≥70%, non-Wi-Fi interference ≥15%, radio retries ≥10%, client p10 SNR below 20 dB, probe loss above zero, and uplink CRC or drop increases above zero over 15 minutes. Click the AP name to inspect its radio, path or port. An empty list is meaningful only when the relevant telemetry is present. |
| Busy radio minutes in the last 24 hours | Each observed five-minute bin counts once when every reported channel utilization is at least 70%. Sparse bins are estimates. Minutes may be spread across the day. Capacity hours applies here and to recurring pressure. Channel and client count show latest context. |
| Repeatedly busy radios in the past week | Count of completed UTC-day evaluations in the past seven days with at least 30 observed busy minutes. Capacity hours applies. Partial collection can undercount. Compare with demand and interference before changing capacity. |

### Capacity and client experience

| Panel | How to read it |
|---|---|
| Client throughput over time (latest completed interval) | Latest completed Central usage interval (TX + RX, bits/s). Holds the reported interval average for up to 20 minutes from its source timestamp. Gaps indicate older or missing samples. |
| Associated clients over time | Latest reported count per AP, summed across this school. |
| Radio utilization over time | Mean TX + RX airtime across reporting radios. Grouped by band and radio number. Missing fields are excluded. |
| Channel utilization over time | Mean channel busy percentage across reporting radios on each channel. Grouped by band and channel number. Missing fields are excluded. |
| Associated clients by radio over time | Sum of reported associated clients per polling snapshot. Grouped by band and radio number. Missing fields are excluded. |
| Associated clients by channel over time | Sum of reported associated clients per polling snapshot. Grouped by band and channel number. Missing fields are excluded. |
| Busy radios and APs with weak client signal | Two counts. One counts reporting radios at or above 70% busy. The other counts APs whose client p10 SNR is below 20 dB. Follow a rising series into the findings table. Check coverage if either falls. |
| Wireless clients needing attention | Counts of observed wireless clients in each state on APs with recent client telemetry. A failure rate requires connection-attempt counts. |
| Client frame retries, errors and drops | Sum of reported frame rates across eligible connected clients. |
| RF interference and retries | Each line shows the highest recent percentage across reporting radios for its measurement. The interference and retry peaks can come from different radios. |
| Busy radios by last known channel | Counts of observed radios at or above 70% busy. Radios with missing channel metadata are grouped separately. |
| Highest observed radio noise floor | Highest reported noise floor per band. A move from −95 to −80 dBm means more background RF energy. Compare with retries on the same band and at the same time. |

### Infrastructure and demand history

| Panel | How to read it |
|---|---|
| Uplink errors and drops | Counter increases over 15 minutes for ports identified by REST as active reporting Ethernet uplinks. Inspect cabling or switch ports for a localized increase. |
| APs with probe loss by target | Number of reporting APs with loss above zero per configured probe alias. Correlated loss suggests checking the shared path. |
| Peak associated clients · trailing 24 hours | Peak observed school demand, sampled every five minutes. Use a seven-day or longer range to compare recurring peaks. |
| Peak throughput · trailing 24 hours | Highest reported interval-average throughput in each trailing day. Compare with known circuit capacity. |
| Recurring radio pressure · trailing 24 hours | Distinct radios with at least 30 observed busy minutes inside each trailing day. Choose a multi-day time range and Capacity hours to compare school days. |

### Complete AP inventory

| Panel | How to read it |
|---|---|
| AP status and last report | Read Status alongside Last reported data and Last known status. Missing means the AP has no recent data. Unknown means recent data lacks a usable recent status. IPv4, IPv6, model and firmware come from the latest available APInfo event within 24 hours. Click Name to inspect the AP. |


**Investigate a busy classroom.** If a radio shows 45 busy minutes, that represents nine qualifying five-minute bins. They may be spread across the day. Compare the radio's client load and the school's throughput over that period, then click the AP name. High busy time with high demand warrants a capacity review. High busy time with few clients and elevated non-Wi-Fi interference warrants an RF investigation.

## AP dashboard

Confirm the workspace, school, AP and time range at the top. Expand the row for the affected subsystem. REST supplies inventory and polling measurements. Stream-dependent series require their corresponding observations. Loki supplies alert and individual client event rows.

### AP overview

| Panel | How to read it |
|---|---|
| AP uptime | Follow the device-reported uptime. A drop toward zero can indicate a restart. Correlate the timestamp with alerts and gaps in the other charts. The panel uses the source unit. |
| Overall AP throughput by radio | Combined transmit and receive data-frame throughput per radio, in bits/s, calculated from five-minute byte-counter rates. Match a peak to associated clients and airtime on that radio. |
| CPU utilization | Percentage of CPU in use. The panel prefers the streamed reading and falls back to REST. Compare sustained elevation with client load and throughput. |
| AP memory utilization | Percentage of AP memory in use, with REST fallback when streamed memory is unavailable. Compare a sustained rise and any abrupt fall with uptime. |
| Power consumption (reported units) | AP-reported power consumption. Compare changes on the same device and confirm the source unit before comparing models. |
| AP alerts | Newest 1,000 matching Loki alert events within the chosen time range. Read Time, Alert, Severity, State, Operation and Summary together. Narrow the time range around an older incident to find its events. |

### Radio health and configuration

| Panel | How to read it |
|---|---|
| Current radio utilization - selected AP | One bar per reported radio showing the latest REST utilization value. Identify the busiest radio, then use the history below to check how long the condition lasted. |
| Selected AP - channel utilization | REST channel utilization over time for the selected AP's radios. Compare like bands and look for repeated busy periods. |
| Radio airtime and non-Wi-Fi interference | Compare channel busy time, transmit airtime, receive airtime and non-Wi-Fi interference for the same radio. These percentages can overlap. Use them individually when explaining a busy channel. |
| Noise floor | Background RF energy by radio in dBm. A less negative value means higher noise. Check whether retry percentage rises at the same time. |
| Frame retries and drops | Reported percentages of frames retried or dropped by radio. Retries indicate repeated transmission attempts. Drops indicate discarded frames. |
| Channel quality score | Device-reported channel quality score. Compare changes with interference and retries. Use the source definition to interpret the scale. |
| Radio traffic - reported bytes | Transmitted and received byte counters by radio. A steeper rise indicates more traffic. For a normalized bit rate use Overall AP throughput by radio. |
| Reported retry and drop counts | Reported retry and drop counters. Look for increases during the incident and compare the percentage panel to account for traffic volume. |
| Radio details | Last reported band, channel, width, mode, status, power and change reasons per mapped radio. Check Info last reported before attributing a historical spike to the displayed channel. |

### Clients

| Panel | How to read it |
|---|---|
| Associated clients over time - selected AP | REST association count for the whole AP at each poll. Compare changes with uptime and the per-radio distribution. |
| Clients by radio - selected AP | REST associated-client counts grouped by radio. Use the legend to locate an uneven distribution hidden by the AP total. |
| Wireless clients by connection state | Most recently observed state per distinct client on this AP. States age out after 15 minutes without applicable observations. A rise in Failed or Connecting warrants checking individual events. |
| Wireless client signal quality | Median and 10th-percentile signal-to-noise ratio in dB from recent connected-client observations over five minutes. A low p10 alongside a steady median points to the weaker end of the client population. |
| Wireless client retries, drops and errors | Frame rates by direction and outcome derived from consecutive client counters. Initial reports, resets and reassociations may leave gaps. Compare retry spikes with client signal quality. |
| Individual client observations | Newest 1,000 Loki state and statistics reports. Each row is one observation, so a client can appear more than once. Read the time, client, state, SNR, band and channel. Blank fields were unavailable in that report. |

### Ethernet health

| Panel | How to read it |
|---|---|
| Ethernet frame health (%) | Compare the percentages of Ethernet frame errors, drops, CRC faults and collisions on each port. Identify the port and time before checking its cumulative counts. |
| Ethernet errors, drops, CRC and collisions (counts) | Cumulative Ethernet fault counts per port. A rising CRC count identifies new corrupt frames. A flat high count can reflect an earlier incident. |
| Ethernet packets | Reported transmitted and received packet counts per port. Compare changes in each direction across the incident and check the error series for the same port. |

### Network path quality

| Panel | How to read it |
|---|---|
| Probe packet loss | Share of probes lost per target. Repeated loss confined to one target narrows the investigation to that path or destination. |
| Probe mean opinion score | Device-reported mean opinion score per probe. A falling score indicates poorer estimated quality. Compare with loss, delay and jitter for the same target. |
| Probe latency and jitter (reported units) | Latency measures delay and jitter measures its variation. Compare each target with its baseline and confirm units from the source before applying a threshold. |

### Wireless networks and traffic

| Panel | How to read it |
|---|---|
| SSID traffic | TX and RX bytes by SSID. Compare changes across network names to locate demand. |
| Virtual AP traffic | TX and RX bytes by virtual AP. Use the virtual AP label to isolate one logical wireless interface. |
| VLAN traffic | TX and RX bytes by VLAN. Identify which VLAN's counts increased during the selected interval. |
| User role traffic | TX and RX bytes by user role. Compare the growth in each role's counters during the incident. |

### Tunnels and cellular uplink

| Panel | How to read it |
|---|---|
| Tunnel traffic | TX and RX bytes by tunnel. Compare the increase in each direction and check tunnel uptime at discontinuities. |
| Tunnel packets | TX and RX packet counts by tunnel. Compare with byte growth and uptime for the same tunnel. |
| Tunnel uptime | Tunnel uptime in seconds. A return toward zero indicates a new tunnel session or counter reset. Compare with AP uptime to distinguish a tunnel event from a device restart. |
| Cellular modem traffic | TX and RX bytes reported by the cellular modem. Look for increased cellular use during a wired uplink incident. |
| Cellular signal (reported value) | Device-reported cellular signal value. Compare with the modem's own baseline and source scale before interpreting magnitude. |
| Cellular SINR (reported value) | Device-reported signal-to-interference-plus-noise ratio. Compare the trend with cellular signal and traffic. Confirm the modem's reporting scale before comparing devices. |


### Logs

Expand **Logs → AP syslog** on the AP dashboard. Build 05's local emulator sends a certificate-verified TLS heartbeat for the first simulated AP (DEMO-00001). Select the workspace, school, AP and time range around the incident. Each line shows the collector receipt time, transport (tls or udp), severity, numeric facility, sender IPv4 address and the device's message. Compare messages with radio resets or uplink errors at the same time. The panel shows up to 1,000 recent matching messages. Narrow the time range to examine older entries. If the panel is empty, check that the workspace listener is enabled, the source IP belongs to the discovered AP and Loki is receiving data. [Verify AP syslog](runbooks/Runtime.md#verify-ap-syslog)

## Deployed AP inventory and Access points dashboards

**Deployed AP inventory → Managed APs at the selected school** lists REST-discovered devices with School, Site ID, Device name and AP identifier. In a multi-workspace installation select the workspace first. Use the identifier to distinguish devices with similar names. Presence in this table establishes inventory membership. For current status, open **Schools → Complete AP inventory** and check the timestamp.

**Access points (3.0.4.4) → AP status and measurements** initially displays commissioning instructions. When an administrator generates this dashboard from the approved capture registry, each registered metric receives its own time-series graph for the selected AP. The title is the metric name and the plotted value is the raw registered measurement. Consult that deployment's metric registry for units and counter semantics. For the standard radio and client analysis, open **CXOP → School → AP**.

## Ingestion and storage dashboard

Use this dashboard when several APs go quiet together or when one replica falls behind. Follow a message from the collector to the outbox and then to storage. Read the legend for each series. Some panels aggregate across topics, workspaces or collectors. Use the panel titles below to trace the affected stage.

### Collector, delivery and storage panels

| Panel | How to read it |
|---|---|
| Capture roles | Configured role by collector. One active collector (1) per commissioned workspace is expected. Standby is 0. Compare with subscription state to verify capture. |
| Subscription connected | An established subscription reports 1 for the topic. Check the active collector. Then verify that frames arrive and decode. |
| Reconnects per second | Five-minute average rate of reconnect attempts by topic. Repeated spikes and increasing message age indicate an unstable subscription. |
| Seconds since last message | Seconds since the last frame for each topic. −1 means the collector has yet to receive its first frame. Compare with the topic's normal reporting interval. |
| Received stream bytes per second | Inbound payload bytes per second, summed by topic over a five-minute rate window. This measures collector input, distinct from wireless client throughput. |
| Messages per second by outcome | Five-minute message rates by topic and outcome. Received counts every frame. Compare received with decoded and rejected outcomes separately to avoid double counting. |
| Samples produced per day | Rolling one-day increase in validated numeric samples, grouped by metric before queueing. Use write and backlog panels to confirm delivery. |
| Dropped or delayed samples per second | Five-minute rates of lost validated samples and late observations. A delayed sample has a source timestamp more than 60 seconds behind receipt. A dropped sample was lost before commit. |
| Samples pending by destination | Unacknowledged samples per destination. One growing series with the other draining points to the affected delivery path. |
| Oldest pending delivery | Age of the oldest pending enqueue per destination, in seconds. Rising age and count together show a backlog that is falling behind. |
| Outbox size and free space | Compare the SQLite database and journal footprint with free bytes on the outbox filesystem. Check the utilization panel for the configured queue limit. |
| Write requests, failures and retries per second | Five-minute rates of write attempts, failures and retries by destination. Rising failures plus pending samples indicate delivery trouble. |
| Write latency p95 | 95th-percentile write-attempt duration over five minutes per target and instance. A rise shows the slower end of recent writes taking longer. |
| Storage and collector reachability | Scrape result by target. 1 means the endpoint answered the scrape and 0 means it failed. Inspect the job and instance. A missing series can indicate a missing target. |
| Stored data and index bytes | VictoriaMetrics data and index bytes summed by storage instance. Compare growth on both replicas and available space. |
| Storage filesystem free space | Free bytes on each storage filesystem. Use the slope and ingestion volume to assess remaining headroom. |
| Series active this hour (all jobs) | Entries in the current-hour metric-ID cache on each replica. Use as an indicator of active series across all jobs. Sudden growth warrants checking which labels or metrics changed. |
| Storage retention by instance | The retention flag exports its configured period in the value label. Inspect each instance's labels and compare with the deployment setting. The plotted flag sample itself is not a duration. |
| Time since successful external backup | Seconds since the last recorded successful off-host backup. If no success timestamp has been recorded, the age can be extremely large. Verify the backup service journal and destination. |
| Telemetry series with samples in the last hour | Count of distinct ap_ metric series with observations in the preceding hour. Use a sudden decline as a coverage signal and check affected metrics in Explore. |
| Outbox utilization | Occupied outbox pages as a fraction of the configured byte limit, displayed as a percentage. Compare a rise with pending deliveries and filesystem free space. |
| Invalid observations per second | Five-minute rate of invalid observed sample candidates. Inspect collector outcomes and the configured decoder when this rises. |
| Retried samples per second | Number of samples in retried batches per second over five minutes. Compare with write retries to distinguish sample volume from retry request count. |
| Storage filesystem used | Total storage filesystem bytes minus free bytes per instance. Compare with stored data and index bytes because other filesystem contents also consume space. |


## Confirm the source of a blank panel

In **Explore**, select **CX-OP** and run these queries in order.

| Query | What to look for |
|---|---|
| `sum by(workspace)(cxop_active)` | One active collector per enabled workspace. Check collector scrape health on both replicas if a workspace disappears. |
| `cxop_inventory_ap_info` | The expected workspace, site and AP labels. If absent, check discovery credentials and the last successful inventory poll. |
| `cxop_connected{topic="ap-monitoring"}` | An active streaming connection when WSS is enabled. |
| `increase(cxop_messages_total{topic="ap-monitoring",outcome="decoded"}[10m])` | Decoded events during the selected period. A connected stream alone does not establish sample coverage. |

For an empty event table, select **CXOP alerts** in Explore and inspect the same workspace and time range. Check Loki read and write access independently. For missing numeric history, query each VictoriaMetrics replica directly using the [runtime procedures](runbooks/Runtime.md). To add a source or change school assignment, follow [workspace and school administration](runbooks/Runtime.md#add-a-workspace-or-school).

For sites using Let's Encrypt, monitor the node-local Certbot and publication timers and verify the served fingerprint after failover. See [Verify browser certificate renewal](runbooks/Runtime.md#verify-browser-certificate-renewal).
