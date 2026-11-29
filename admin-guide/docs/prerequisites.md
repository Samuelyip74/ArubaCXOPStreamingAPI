---
title: Prerequisites
---

Confirm the following inputs before provisioning the production nodes. Record node-specific values separately from settings shared by both VMs.

| Requirement | Acceptance criterion |
|---|---|
| Compute and storage | Two Ubuntu Server 24.04 LTS guests, each with an OS disk and independent persistent telemetry storage. Size disks for measured ingestion, retention, queue growth and backup staging. |
| Network identity | Unique hostnames and stable addresses. Both hosts and their containers can resolve both node names. Time synchronization is available on both VMs. |
| Release and tools | Access to the approved Git release, Docker Engine, Compose v2 with BuildKit, Python 3.12+, venv, GNU tar and ACL tools. The installation procedure includes the host package commands. |
| TLS material | Peer CA chain and client credentials for mutual TLS, gateway server certificates and a Grafana certificate and key for each node. For Let's Encrypt, arrange a registered DNS zone, automated DNS update credentials and an ACME contact email. Certificate names must cover the DNS names clients use. |
| Aruba workspace | Authorized inventory and token endpoints, client credentials and CA trust. For streaming, obtain the WSS endpoint, subscriptions, event types and schemas matching the appliance release. |
| Backup destination | Private persistent storage for local ZIPs. For S3, obtain the destination prefix, one source identifier per node, AWS CLI credentials for the timer and independent recovery access. |

## Additional requirements for automatic failover

Reserve a floating service IP and DNS name. Provide an exclusively mounted shared filesystem for Grafana and outboxes, a separate SBD fencing device and a tested watchdog. Record persistent device identifiers on both nodes. Use the [capacity and placement reference](runbooks/deploy/RUNBOOK.md#operational-checks-and-capacity) when allocating resources.

## Network approval

Provide the network administrator with the node addresses, service IP, operator subnet and upstream endpoints. Review the [firewall rule matrix](firewall-ports.md) before provisioning.
