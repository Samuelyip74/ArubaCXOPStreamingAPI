---
title: Installation
---

Follow the [complete installation procedure](runbooks/Deploy.md) from the same release on both hosts. Start in standby and commission one active collector per workspace.

| Stage | Procedure and checkpoint |
|---|---|
| Install the release | [Clone the approved tag or commit](runbooks/Deploy.md#2-clone-the-repository) into `/opt/cxop` and install the Python dependencies. Check that both hosts report the same commit. |
| Configure each VM | [Prepare the private environment](runbooks/Deploy.md#3-prepare-the-environment-file), set its role, addresses, storage and backup settings, then [install TLS files](runbooks/Deploy.md#4-prepare-site-files-tls-and-the-grafana-password). |
| Register the sources | [Configure workspace discovery](runbooks/Deploy.md#5-configure-discovery-for-each-workspace). Keep IDs and ordering identical on both nodes. |
| Start services | Choose [automatic HA](runbooks/Deploy.md#6a-deploy-the-automatic-two-node-cluster) or [manual promotion](runbooks/Deploy.md#6b-manual-deployment-only). Each path renders the appropriate workspace overlay and starts the guide on both nodes. |
| Commission and hand over | [Activate and verify Grafana](runbooks/Deploy.md#7-activate-vm1-and-sign-in-to-grafana), commission any required WSS sources, then [enable and test backups](runbooks/Deploy.md#9-enable-scheduled-backups-and-test-recovery). |

## Verify the installed guide

```bash
cd /opt/cxop
docker compose ps admin-guide
docker compose logs --tail=30 admin-guide
```

Open `https://<node-DNS>:8444/` from an operator workstation and follow the CLI commands link. An existing installation can add the guide after updating its checkout with `docker compose up -d --build --no-deps admin-guide` on each host.
