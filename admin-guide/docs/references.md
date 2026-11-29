---
title: Component References
---

## Installed procedures

| Administrative task | Release-specific reference |
|---|---|
| Locate configuration files, exercise the emulator or use the REST client | [Project configuration and integration](runbooks/README.md) |
| Commission production nodes and verify a workspace | [Deployment](runbooks/Deploy.md) |
| Restart services, rotate credentials or diagnose missing telemetry | [Runtime operations](runbooks/Runtime.md) |
| Specify a recovery point or validate restored data | [Backup and recovery](runbooks/Backup.md) |
| Estimate capacity or recover a manually promoted pair | [Two-VM operations](runbooks/deploy/RUNBOOK.md) |
| Configure fencing, transfer ownership or test failover | [Automatic two-node failover](runbooks/deploy/ha/README.md) |

## Component manuals

| Component | Role in this installation | Upstream reference |
|---|---|---|
| Grafana | Dashboards, Explore queries, users and alerting | [Grafana documentation](https://grafana.com/docs/grafana/latest/) |
| VictoriaMetrics | Numeric telemetry storage and snapshot recovery | [Single-node storage](https://docs.victoriametrics.com/victoriametrics/single-server-victoriametrics/), [vmbackup](https://docs.victoriametrics.com/victoriametrics/vmbackup/), [vmrestore](https://docs.victoriametrics.com/victoriametrics/vmrestore/) |
| HAProxy | TLS gateway and routing to the metrics replicas | [HAProxy configuration manual](https://docs.haproxy.org/3.2/configuration.html) |
| Grafana Loki | External event history | [Loki documentation](https://grafana.com/docs/loki/latest/) |
| Docker Compose | Node-local service definitions and lifecycle | [Compose documentation](https://docs.docker.com/compose/) |
| Pacemaker | Group ownership, resource management and failover | [ClusterLabs documentation](https://clusterlabs.org/projects/pacemaker/doc/) |
| HPE Aruba Networking Central On-Premises | Inventory, authentication and telemetry source | [Central On-Premises documentation](https://arubanetworking.hpe.com/techdocs/ArubaDocPortal/content/new-portal/cop.html) |
| AWS CLI | S3 publication and retrieval | [AWS CLI S3 commands](https://docs.aws.amazon.com/cli/latest/reference/s3/) |
| Docusaurus | Builds the installed administrator guide | [Docusaurus documentation](https://docusaurus.io/docs) |
| Certbot and Let's Encrypt | Browser certificate issuance and renewal using DNS-01 | [Challenge types](https://letsencrypt.org/docs/challenge-types/), [Certbot DNS plugin](https://certbot-dns-cloudflare.readthedocs.io/en/stable/) |
