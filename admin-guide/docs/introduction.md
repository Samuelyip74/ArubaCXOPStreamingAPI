---
title: Introduction
slug: /
---

Grafana for Aruba Streaming API collects access-point inventory, measurements and events from authorized Aruba workspaces. This manual covers a production pair of Ubuntu servers, from VM provisioning to recovery after a node failure.

**Installed documentation:** [Version 1.0.0 build 13 (unreleased)](runbooks/release-note/2026-11-29-1.0.0-build-13.md).

## System architecture

![Build 05 HA architecture. The active workspace collector admits syslog only from a uniquely discovered AP, queues it in SQLite and sends it to Loki for Grafana. Metrics go to both VictoriaMetrics replicas. Each VM backs up independently.](pathname:///img/system-architecture.png)

[Open the full-resolution architecture diagram (PNG)](pathname:///img/system-architecture.png)

In automatic HA mode, the active collectors initiate REST and WSS connections to Aruba Central. They write metrics to both nodes through mutually authenticated gateways. Grafana queries through its local HAProxy endpoint, which prefers VM1 and uses VM2 when VM1 is unavailable. For AP syslog, the collector matches the direct sender IPv4 address against discovery in the receiving workspace. It drops unknown, stale or ambiguous matches before writing to disk. Accepted messages enter the SQLite outbox for delivery to external Loki. Grafana queries Loki when an operator opens **AP → Logs → AP syslog**. [Configure syslog and certificates](runbooks/installation.md#receive-syslog-from-discovered-aps)

After fencing a failed owner, Pacemaker can move the floating IP, shared filesystem, Grafana and collectors to the surviving node. Pending writes for an unavailable replica stay in the SQLite outbox for retry. Each node retains its own metrics disk and local backup destination.

| Component | Responsibility |
|---|---|
| Workspace collector | Discovers APs through REST, receives subscribed events over WSS and queues writes in a persistent SQLite outbox. |
| VictoriaMetrics and HAProxy | Each node stores a telemetry replica. The gateways authenticate inter-node requests and provide Grafana with a query endpoint. |
| Grafana | Displays school and AP dashboards and evaluates provisioned alerts. External Loki supplies event history when configured. |
| Backup service | Creates a daily full ZIP on each node and optionally publishes periodic full backups and daily database deltas to S3. |

## Deployment modes

In automatic HA mode, Pacemaker assigns Grafana, the workspace collectors, the shared filesystem and the service address to one node. In manual mode, the operator confirms that the previous active collector is stopped or fenced before promoting its peer. Both modes maintain independent telemetry storage on each node.

## Operating procedures

- **Commission a new pair.** Review [Prerequisites](prerequisites.md) and [Firewall Ports](firewall-ports.md), provision the VMs under [Getting Started](getting-started.md), then complete [Installation](runbooks/installation.md).
- **Operate an installed pair.** Use [How to Use the System](usage.md) for service control, Grafana access and telemetry verification.
- **Recover a node.** Select [Local Backup and Restore](local-backup.md) for a dated ZIP or [S3 Backup and Restore](s3-backup.md) for a published recovery point.
- **Upgrade an installed pair.** Follow [Upgrade an Installed System](upgrades.md) and review the [Production Release Notes](runbooks/releases.md) and the [Change Log](runbooks/changes.md) for the installed and target releases.

The installation chapter includes [optional Let's Encrypt setup](runbooks/installation.md#automatic-browser-certificates) for browser access to Grafana and this guide.
