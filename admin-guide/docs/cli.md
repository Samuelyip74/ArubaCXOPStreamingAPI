---
title: CLI Commands
---

Run these commands from `/opt/cxop` on the indicated production node. Use a shell with Docker access. Backup service and Pacemaker administration require the appropriate host privileges.

## Configuration and health checks

| Task | Command | Expected result |
|---|---|---|
| Validate configuration | `docker compose config -q` | Exit status zero |
| List configured services | `docker compose config --services` | Storage, gateway, Grafana, administrator guide and the configured workspace collectors |
| Inspect running containers | `docker compose ps --all` | Healthy services for this node's role |
| Find the HA owner | `pcs status --full` | One owner for the active service group |
| Check the first collector | `docker compose exec -T collector printenv CXOP_WORKSPACE ROLE` | Intended workspace and role |
| Read recent collector logs | `docker compose logs --since=15m --tail=100 collector` | Current source, decode and delivery status |
| Check the local metrics database | `docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health` | Healthy response |

## Backup and restore

| Task | Command | Expected result |
|---|---|---|
| Check the backup schedule | `systemctl list-timers cxop-backup.timer` | Next scheduled run |
| Run the backup now | `systemctl start cxop-backup.service` | Successful service exit |
| Inspect the last backup | `systemctl show cxop-backup.service -p Result -p ExecMainStatus` | Success and status zero |
| Inspect restore options | `python3 deploy/restore.py --help` | Local ZIP and S3 recovery options |

## Service control

| Task | Command | Expected result |
|---|---|---|
| Start node-local HA services | `docker compose up -d --wait storage gateway admin-guide` | Healthy storage and gateway on both VMs |
| Restart the HA application | `pcs resource restart cxop-app` | One owner for Grafana and the collectors |
| Restart manual Grafana | `docker compose restart grafana` | Grafana login and Schools dashboard respond |
| Shut down both nodes | Follow the [full shutdown sequence](usage.md#shut-down-the-entire-pair) | Application releases ownership before storage stops |

For additional collectors, substitute the service name from the rendered overlay. For restarts, failover or returning a node to service, use the [runtime runbook](runbooks/Runtime.md).

For Let's Encrypt deployments, run `certbot renew --cert-name cxop-browser --dry-run` to test renewal and `systemctl start cxop-browser-tls.service` to publish the current lineage. Follow the [endpoint verification procedure](runbooks/Runtime.md#verify-browser-certificate-renewal).
