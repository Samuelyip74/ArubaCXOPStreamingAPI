---
title: CLI Commands
---

Run production commands from `/opt/cxop` on the intended node. For role-sensitive checks, first establish whether the installation uses Pacemaker or manual promotion.

| Task | Command | Expected result |
|---|---|---|
| Validate configuration | `docker compose config -q` | Exit status zero |
| List configured services | `docker compose config --services` | Storage, gateway, Grafana, administrator guide and the configured workspace collectors |
| Inspect running containers | `docker compose ps --all` | Healthy services for this node's role |
| Find the HA owner | `pcs status --full` | One owner for the active service group |
| Check the first collector | `docker compose exec -T collector printenv CXOP_WORKSPACE ROLE` | Intended workspace and role |
| Read recent collector logs | `docker compose logs --since=15m --tail=100 collector` | Current source, decode and delivery status |
| Check the local metrics database | `docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health` | Healthy response |
| Check the backup schedule | `systemctl list-timers cxop-backup.timer` | Next scheduled run |
| Run the backup now | `systemctl start cxop-backup.service` | Successful service exit |
| Inspect the last backup | `systemctl show cxop-backup.service -p Result -p ExecMainStatus` | Success and status zero |
| Inspect restore options | `python3 deploy/restore.py --help` | Local ZIP and S3 recovery options |
| Rebuild the installed guide | `docker compose up -d --build --no-deps admin-guide` | Healthy guide at the configured docs port |

For additional collectors, substitute the service name from the rendered overlay. For restarts, failover or returning a node to service, use the [runtime runbook](runbooks/Runtime.md).
