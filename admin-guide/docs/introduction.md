---
title: Introduction
slug: /
---

This guide is for administrators operating the two-node Aruba Central On-Premises telemetry deployment. Use it to commission a workspace, verify that an access point is reporting, and recover a node after disk loss.

## How a measurement reaches Grafana

The active collector discovers APs through REST and receives enabled streaming events over WSS. It buffers writes in a SQLite outbox and delivers numeric samples to VictoriaMetrics on both nodes. Grafana queries the replicas through HAProxy. Event history uses an external Loki service when configured.

## Choose your starting point

- **New installation:** gather the [prerequisites](prerequisites.md) and follow [installation](installation.md).
- **Existing installation:** [check system health](getting-started.md), [sign in](login.md), then [verify an AP](usage.md).
- **Replacement node:** choose [local ZIP recovery](local-backup.md) or [S3 full and delta recovery](s3-backup.md).

In automatic HA mode, Pacemaker owns Grafana and the collectors. Both nodes run storage, a gateway, the administrator guide and their own backup timer. In manual mode, operators fence the former active collector before promoting its peer.
