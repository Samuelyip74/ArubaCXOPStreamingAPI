---
title: Getting Started
---

Open `https://<node-DNS>:8444/` on the operator network. Use a name covered by the node's Grafana TLS certificate. If your installation sets `DOCS_PORT`, substitute that port. The guide is readable independently of a Grafana session.

## Check a running installation

On each node, open Bash in the installed checkout and run:

```bash
cd /opt/cxop
docker compose ps --all
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health
systemctl list-timers cxop-backup.timer
```

Expect healthy storage, gateway and `admin-guide` services on each VM and a scheduled next backup. In a Pacemaker installation, use `pcs status --full` to identify the owner of the application group. Check Grafana and collectors there.

Next, [log in](login.md) and verify a known school and AP. If you are commissioning a fresh host, start with [Installation](installation.md).
