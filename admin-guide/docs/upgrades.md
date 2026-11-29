---
title: Upgrade an Installed System
---

Use this procedure for an approved build or release on an existing production pair. Run the commands in Bash from `/opt/cxop` with host administration privileges. Both VMs must finish on the same Git commit. Schedule a maintenance window for an application update. Events missed while capture is stopped may be unavailable for replay.

## 1. Identify the update

On **each VM**, record the installed revision, running image IDs, workspace IDs and current owner. Fetch the target without changing the running checkout. Keep the shell open for subsequent steps and record the SHAs outside the checkout.

```bash
cd /opt/cxop
old_commit=$(git rev-parse HEAD)
git fetch origin --tags
read -rp 'Approved release tag or full commit SHA: ' release
new_commit=$(git rev-parse --verify "${release}^{commit}")
printf 'Installed %s\nTarget    %s\n' "$old_commit" "$new_commit"
git status --short
git diff --name-status "$old_commit" "$new_commit"
docker compose images
git ls-tree -r --name-only "$new_commit" release-note changelog
```

Confirm the target SHA on both VMs against the release record. Read the target release notes with `git show "$new_commit:release-note/FILE.md"`, substituting the listed filename. Check required intermediate versions, migrations, new settings and rollback compatibility. Preserve and reconcile local changes, including customized tracked dashboards, before checkout.

**Guide-only build.** If the release notes and file diff confirm that only the documentation or guide presentation changed, run the following on one VM at a time. Open **Production Release Notes** and **Change Log** at each node's guide URL and confirm the expected content. This completes a guide-only update.

```bash
git checkout --detach "${new_commit:?}" &&
  docker compose up -d --build --wait --no-deps admin-guide
```

## 2. Establish a recovery point and stop capture

For an application update, verify both replicas can return a known recent sample. Record pending writes by destination with `cxop_pending_samples` in Grafana Explore. For HA, run `pcs status --full` and verify both members and fencing are healthy. Record the current owner even if it is VM2.

**On both VMs**, pause scheduled backups and run the current release's backup while the HA owner still has the shared filesystem mounted.

```bash
systemctl stop cxop-backup.timer
systemctl start cxop-backup.service
systemctl show cxop-backup.service -p Result -p ExecMainStatus
journalctl -u cxop-backup.service --since=today --no-pager
```

Confirm success and the dated ZIP on each node, plus the recovery point in S3 if configured. A same-day rerun can reuse an existing ZIP. Check its timestamp and verify the owner's recovery point includes Grafana and the workspace outboxes. If a newer recovery point is required, use the site's snapshot procedure. Protect the pre-upgrade copies from retention cleanup through acceptance. Retain access to the previous software revision and images for rollback. [Backup contents and recovery](runbooks/Backup.md)

| Deployment | Stop capture before changing the checkout |
|---|---|
| Pacemaker | On one healthy member run `pcs resource disable cxop-service --wait=300`. Check `pcs status --full`. Confirm the group has stopped, the floating IP is released and neither VM reports a mount from `findmnt --mountpoint /srv/cxop-ha`. Leave the cluster and fencing online. |
| Manual promotion | On the active VM, set `ROLE=standby` in its private `.env` and run `docker compose up -d --wait`. Verify both hosts are in standby and reachable destination queues drain. On **each VM**, stop Grafana and the collectors using the commands below. Keep storage and gateways available. |

```bash
# Manual promotion only
mapfile -t collectors < <(docker compose config --services | grep -E '^collector($|-)')
docker compose stop grafana "${collectors[@]}"
```

## 3. Update one VM at a time

Complete this section on the **former standby first**, then the former owner. Proceed to the second VM after the first node's storage, gateway and guide pass their checks. Stop on any failed command.

1. Switch the existing checkout and refresh the host Python package used by the renderer.

   ```bash
   cd /opt/cxop
   git checkout --detach "${new_commit:?}"
   git rev-parse HEAD
   .venv/bin/python -m pip install .
   git diff "$old_commit" "$new_commit" -- .env.example
   ```

2. Merge required settings into the node's existing private `.env`. Preserve the workspace manifest, credentials, certificates, persistent disks and node-specific backup identity. Keep `ROLE=standby` on both hosts. Use the installed manifest path if it differs from `site/workspaces.json`. Apply any release-specific migration at the point specified in its notes.

3. Render the overlay, validate it, retrieve the release's upstream images and build local services, including the guide. Run **one block** for the installed mode.

   **Pacemaker**

   ```bash
   read -rp 'Existing floating service DNS name: ' SERVICE_DNS
   .venv/bin/python tools/workspaces.py site/workspaces.json --ha-service-host "${SERVICE_DNS:?}"
   chmod 0644 .workspace-build/{inventory.json,scrape.yml,haproxy.cfg}
   install -D -m 0755 deploy/ha/stack /usr/lib/ocf/resource.d/cxop/stack
   docker compose --profile ha-active config -q
   /usr/lib/ocf/resource.d/cxop/stack validate-all
   docker compose --profile ha-active --profile maintenance pull --ignore-buildable
   docker compose --profile ha-active build --pull
   ```

   **Manual promotion**

   ```bash
   .venv/bin/python tools/workspaces.py site/workspaces.json
   chmod 0644 .workspace-build/{inventory.json,scrape.yml,haproxy.cfg}
   docker compose config -q
   docker compose --profile maintenance pull --ignore-buildable
   docker compose build --pull
   ```

4. If the release changes installed host units, copy the updated files. For backup use `install -m 0644 deploy/cxop-backup.{service,timer} /etc/systemd/system/`. For hosts using automatic browser certificates, install changed `deploy/cxop-browser-tls.{service,timer}` files the same way. Run `systemctl daemon-reload` after replacing units. Restart the browser certificate timer if its schedule changed. Leave backup scheduling paused through the update.

5. Recreate the node-local services so they load the new images and generated mounts. Verify the storage health endpoint, inspect the scrape results, and open the guide at `https://<node-DNS>:8444/` or its configured port. Collector scrapes can be down during the planned capture outage.

   ```bash
   docker compose up -d --wait --no-deps --force-recreate storage gateway admin-guide
   docker compose ps storage gateway admin-guide
   docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health
   docker compose exec -T storage wget -qO- 'http://127.0.0.1:8428/api/v1/query?query=up'
   ```

## 4. Resume capture and accept the release

**Pacemaker:** After both VMs pass step 3, run `pcs resource enable cxop-service --wait=300` **once**. Confirm with `pcs status --full` that `cxop-fs`, `cxop-ip` and `cxop-app` have the same owner. Only that VM should report the shared mount. Pacemaker starts Grafana and the workspace collectors.

**Manual promotion:** Run `docker compose up -d --wait` on each VM while both are in standby. Verify each running collector's role. On the designated active VM only, set `ROLE=active` in `.env` and run `docker compose up -d --wait` again.

| Check | Acceptance criterion |
|---|---|
| Release | Both VMs report the approved SHA from `git rev-parse HEAD`. Both node-local guides show the expected production release note and change log. |
| Capture | In Grafana **Explore → CX-OP**, `sum by(workspace)(cxop_active)` shows one active collector per workspace. Check scrape reachability on both replicas. For enabled streams verify that decoded frames advance when source events arrive. |
| Data and dashboards | Sign in to Grafana, open **Schools**, select a known AP and check its source timestamp. Query the same new sample on each storage replica. Verify queued deliveries drain. |
| Scheduled jobs | On both VMs run `systemctl start cxop-backup.timer` and `systemctl list-timers cxop-backup.timer`. Verify the next scheduled backup succeeds. Check both certificate timers where automatic browser certificates are enabled. |

Record the accepted SHA, image IDs, maintenance interval and any telemetry gap. [Runtime verification commands](runbooks/Runtime.md#check-the-system)

## If an update fails

Keep the healthy replica available where possible. Record the failed command, host and service logs. If capture restarted, quiesce it using step 2 before reverting application state.

- **Guide-only rollback:** Check out the recorded previous SHA on the affected host, rebuild the guide with the guide-only command, and verify HTTPS access. Reconcile both nodes to the same approved revision.
- **Compatible application rollback:** Confirm that the previous software supports the current Grafana database, outboxes and metrics storage. Select the recorded previous SHA as the target on both nodes. Restore the matching configuration and host units, then repeat steps 3 and 4 with the previous release's renderer, dependencies and images. If an image tag moved, use the retained image or recorded digest. Keep the cluster group disabled or both manual hosts in standby until both nodes are prepared.
- **Incompatible or uncertain data format:** Keep affected writers stopped and preserve the failed state for diagnosis. Recover the matching pre-upgrade configuration and databases to a separate location using compatible software. Verify a known historical sample before returning the recovered state to service. Record the recovery timestamp and account for data received after it. [Local restore](local-backup.md) · [S3 restore](s3-backup.md)
