# Automatic two-node failover

For a single VictoriaMetrics database on iSCSI use [Shared database installation](../../Deploy.md#shared-database-installation) and [Shared database operations](../../Runtime.md#shared-database-operations). Only the cluster preparation and fencing checks below apply to that mode.

For two replicas, use this procedure to assign Grafana and all workspace collectors to one owner in a two-node Pacemaker cluster. Corosync provides membership, SBD and the watchdog provide fencing, and Pacemaker manages the shared filesystem and floating service address. Verify both fencing paths before registering the application group.

The following table identifies the resources that move after a confirmed owner failure.

| Function | Normal placement | After VM1 is fenced |
|---|---|---|
| REST discovery, OAuth, WSS, decoding and outbox writers for every workspace | Active on VM1 | Started on VM2 using the same inventory, client state and pending queues |
| Grafana, account database, provisioned dashboards and alerts | Active on VM1 at the service DNS name | Same address and persistent database on VM2; browser connections may reconnect |
| VictoriaMetrics, HAProxy | One on each host, continuously | VM2 accepts reads and writes; writes for VM1 wait in the outbox |
| Local backups and optional S3 uploads | Scheduled independently on each host | VM2 continues protecting its own replica; it cannot back up VM1's unavailable disk |

## Infrastructure contract

- Put the two hosts in independent failure domains. Provide a floating service IP on a network supporting gratuitous ARP and IP movement between them. Map a service DNS name to it. Both Grafana certificates and gateway certificates must cover that service name as well as the applicable node name. Use the same Grafana security/encryption settings on both hosts.
- Provide an independently available shared **data block device**, formatted with a single-host filesystem such as ext4, for `/srv/cxop-ha`. Pacemaker mounts it on exactly one host. It holds Grafana and the SQLite outboxes; do not use concurrently mounted ext4 or an NFS share for these databases. Local VictoriaMetrics data, backup directories and node identity stay on their respective hosts.
- Provide separate shared SBD fencing device(s) visible by the same persistent device names from both hosts, and a watchdog capable of resetting a stalled host. The fence must actually stop the peer from making network requests as well as from writing shared storage. Independent redundant storage paths improve availability. Loss of fencing or shared storage can stop service. Validate the watchdog for the actual virtual or physical hardware. A software-only timer is insufficient for a host freeze.
- Reserve both hosts for this deployment. The agent monitors all running containers with the label `io.cxop.ha=active` on its local Docker daemon. Maintain the same release, workspace manifest, secret files, decoder bundles and TLS trust on both hosts. The passwords and source tokens remain in their private files.

## Prepare the cluster

If the cluster was commissioned before repository checkout, verify quorum and fencing, then resume at [Prepare the application](../../Deploy.md#prepare-the-application) with the recorded node, service and storage values.

Use the production VM, TLS, credential and storage setup in [Deploy.md](../../Deploy.md). For a fresh HA deployment skip the manual activation step. For a migration schedule a maintenance window. Demote all old collectors, drain their queues on **both** nodes, stop the old Grafana and all collector containers on both nodes, and verify Docker will not restart an old active container. Back up both nodes' local state before cutover.

On Ubuntu install the cluster packages on both hosts. Use the unique node names reported by `uname -n` in Corosync and SBD. Set a private `hacluster` password on both nodes for initial pcs administration.

```bash
apt-get install -y pacemaker corosync pcs resource-agents-base resource-agents-extra sbd fence-agents-sbd
systemctl enable --now pcsd
passwd hacluster
```

Have the storage administrator initialize the **dedicated empty fencing device** with the distribution's SBD procedure, allocate a slot for each node, and configure the same device(s), watchdog device and measured timeouts on both hosts in `/etc/default/sbd`. Initialize fencing metadata once only. Never initialize SBD on the application data device. Enable the SBD service before starting Pacemaker and verify watchdog operation and slot names on both hosts. Use disk-based fencing; allow at least twice SBD's message-wait time for the Pacemaker fencing timeout and account for measured delays. [SBD device and watchdog configuration](https://manpages.ubuntu.com/manpages/noble/en/man8/sbd.8.html) · [fence_sbd parameters](https://manpages.ubuntu.com/manpages/noble/en/man8/fence_sbd.8.html)

From one node, set real values for the shell variables in the following commands. For a **new** cluster:

```bash
pcs host auth "$NODE1" "$NODE2" -u hacluster
pcs cluster setup cxop "$NODE1" "$NODE2"
pcs cluster start --all
pcs cluster enable --all
pcs property set stonith-enabled=true
pcs property set "stonith-timeout=${FENCE_TIMEOUT:?}"
pcs stonith create cxop-fence fence_sbd devices="${SBD_DEVICE:?}" pcmk_host_list="$NODE1 $NODE2"
pcs status --full
```

Use your distribution's two-node Corosync settings and verify them with `corosync-quorumtool -s`. Exercise fencing **in both directions** in a supervised maintenance window with the application stopped. Confirm the target actually reboots, and verify the survivor can still reach storage. Also test a network partition; both nodes can attempt to fence one another. Configure and test a suitable fencing delay policy if needed to favor one survivor. Leave STONITH enabled.

## Prepare the application

1. On both hosts set `ROLE=standby` in the base `.env`, leave `COMPOSE_PROFILES` unset and keep the production Compose file list from the deployment guide. Set `BIND_IP=0.0.0.0` so Docker's gateway and Grafana ports can accept traffic arriving on the floating address. Restrict ports 8443, 8444 and 3000 using network controls that apply to Docker-published ports. Set unique per-node backup paths/identities as before.
2. With the data filesystem exclusively mounted on one host, initialize `/srv/cxop-ha/grafana` with UID 472 and mode 0700. For **every** configured workspace create `/srv/cxop-ha/workspaces/<id>/outbox` with UID 10001 and mode 0700. For migration, copy the quiesced authoritative Grafana directory and each active collector's complete quiesced outbox directory, including journal files, with ownership preserved. Reconcile any outstanding standby backlog separately. Do not merge two SQLite databases. Unmount after initialization; leave only the **empty mountpoint** on both nodes. Exclude this filesystem from automatic mounting at boot.
3. On both hosts render the HA variant and install the same OCF agent. Reuse the HA rendering command after every workspace change. Onboarding a workspace also requires its shared outbox directory.

```bash
cd /opt/cxop
: "${SERVICE_DNS:?set the DNS name of the floating address}"
.venv/bin/python tools/workspaces.py site/workspaces.json --ha-service-host "$SERVICE_DNS"
chmod 0644 .workspace-build/{inventory.json,scrape.yml,haproxy.cfg}
install -D -m 0755 deploy/ha/stack /usr/lib/ocf/resource.d/cxop/stack
docker compose --profile ha-active config -q
docker compose --profile ha-active build
docker compose up -d storage gateway admin-guide
/usr/lib/ocf/resource.d/cxop/stack validate-all
```

The HA overlay gives the cluster-owned services a separate Compose profile, an active role for collectors, shared bind mounts and Docker restart policy `no`. The two VictoriaMetrics instances scrape **storage** at both physical node addresses and **collectors** at the floating address. Monitor the backup timer locally on both nodes; the collector backup-success metric follows the active host. Do not manually start the active profile or run a second active collector.

## Register the service group

Run once from one healthy cluster node. Set `DATA_DEVICE` to the persistent name of the prepared **data filesystem**, `SERVICE_IP` to the reserved address, `CIDR` to its prefix length, and `NODE1` to the preferred initial owner. Stage all group constraints together before publishing. These commands assume ext4.

```bash
cib="$(mktemp -d)/cxop.xml"
pcs cluster cib "$cib"
pcs -f "$cib" resource create cxop-fs ocf:heartbeat:Filesystem device="${DATA_DEVICE:?}" directory=/srv/cxop-ha fstype=ext4 op monitor interval=20s
pcs -f "$cib" resource create cxop-ip ocf:heartbeat:IPaddr2 ip="${SERVICE_IP:?}" cidr_netmask="${CIDR:?}" op monitor interval=10s
pcs -f "$cib" resource create cxop-app ocf:cxop:stack op start timeout=240s op stop timeout=180s on-fail=fence op monitor interval=15s timeout=30s meta migration-threshold=1 failure-timeout=120s resource-stickiness=100
pcs -f "$cib" resource group add cxop-service cxop-fs cxop-ip cxop-app
pcs -f "$cib" constraint location cxop-service prefers "${NODE1:?}=10"
pcs cluster cib-push "$cib" --config
pcs status --full
```

The group mounts the filesystem, acquires the IP, then starts all collectors and Grafana. The agent reports ready after each expected container is healthy. A normal move stops the applications before releasing the IP and filesystem. If a node disappears or an active workload cannot be stopped safely, Pacemaker requires fencing before recovery. VM1's small initial preference and resource stickiness favor staying on VM2 after a successful takeover. Use the cluster DNS name for Grafana.

## Acceptance before production

On the owner, check all expected workspace connections, an AP source timestamp and the shared Grafana account. Run `findmnt /srv/cxop-ha` and `docker ps --filter label=io.cxop.ha=active` on **both** nodes. Exactly one node should own both the filesystem and the active containers.

Test a planned move, owner power loss, network partition, failed fencing and return of the former owner. Record takeover time and source gap. Verify failed or unverifiable fencing blocks unsafe promotion, old collectors do not restart after reboot, the same Grafana URL and accounts work, pending queues survive, VM2 backup succeeds and VM1 catches up after recovery. Loss of the entire shared state volume requires restore. With only one running node, new metrics have a single available replica until the other returns. Source replay remains release-dependent.

For Let's Encrypt, issue an independent certificate on each VM containing its node name and the floating DNS name. After a planned move, check the fingerprint on Grafana against the new owner's lineage. Follow the [certificate installation procedure](../../Deploy.md#automatic-browser-certificates).
