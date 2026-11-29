---
title: Prerequisites
---

| Prepare | Acceptance check |
|---|---|
| Two Ubuntu Server 24.04 LTS VMs with independent persistent storage, synchronized time and DNS | Each VM and its containers can resolve both node names. Reserve capacity for telemetry, queues and backup staging. |
| Docker Engine, Compose v2 with BuildKit, Git, Python 3.12+, venv, ACL tools and GNU tar | Run `docker compose version`, `python3 --version` and `timedatectl status`. The guide builds inside Docker. Permit image, npm and Python package downloads or use internal mirrors. |
| Operator and peer connectivity | Allow peer TCP 8443 for mutual TLS. Allow operator access to Grafana (default 3000) and the guide (default 8444). Install node certificates that cover the names operators use. |
| A real Aruba workspace | Obtain inventory and OAuth endpoints, client credentials, required CA chains and permissions. To enable WSS, obtain the release-matched schemas and a verified capture configuration. |
| Recovery storage | Allocate a private backup disk per VM. For S3, provide a bucket, AWS CLI and credentials usable by the timer and by a recovery host. |

Automatic HA additionally requires a floating IP and DNS name, an exclusively mounted shared data filesystem, separate SBD fencing storage and a tested watchdog. Use the detailed [host preparation and package commands](runbooks/Deploy.md#1-prepare-the-vms-and-gather-the-inputs).
