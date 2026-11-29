---
title: Component References
---

## Installed procedures

- [Deployment and commissioning](runbooks/Deploy.md)
- [Runtime operations and troubleshooting](runbooks/Runtime.md)
- [Backup format, retention and recovery drill](runbooks/Backup.md)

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
