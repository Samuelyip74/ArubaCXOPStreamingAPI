# Deploy Aruba CX-OP telemetry and Grafana

**For automatic VM1/VM2 takeover, follow steps 1–5, 6A, then 7–10.** VM1 is the preferred initial owner of Grafana and all workspace collectors. Each node continuously runs HAProxy, its own VictoriaMetrics replica with 365-day retention, and its own backup timer. Pacemaker moves the application without a hypervisor API. For manually promoted deployments use step 6B instead of 6A.

For a first look with simulated data on one computer, follow [Try the local AP emulator](README.md#try-the-local-ap-emulator). The production steps below use different credentials, certificates and storage.

## 1. Prepare the VMs and gather the inputs

Use two Ubuntu Server 24.04 LTS VMs with systemd, independent persistent disks, synchronized clocks and DNS names reachable from both hosts **and their containers**. Run the commands in Bash as an administrator (`sudo -i`). Unless a step names a specific VM, run it on **both**. Commands assume rootful Docker, local ext4/XFS storage, and installation under `/opt/cxop`.

| Have this ready | Where you will use it |
|---|---|
| Repository clone URL and approved tag or commit | Install the same code on both nodes. Obtain these from your repository owner. |
| VM1 and VM2 DNS names and private bind IPs | Each gateway connects to both nodes on TCP 8443 using mutual TLS. Allow 8443 between the two hosts and 3000 and 8444 from operator networks to Grafana and the administrator guide. Storage 8428, query proxy 8429 and collector 9108 are internal. |
| Disk space and VM resources | Compose limits storage to 4 CPUs and 8 GiB per node, Grafana to 2 CPUs and 1 GiB, and **each workspace collector** to 2 CPUs and 1 GiB. Allow capacity for the OS, gateway, backup and filesystem cache. Size disks from measured samples and storage growth during a pilot. |
| Aruba workspace access | For each workspace obtain its HTTPS inventory URL, authorized credentials and CA trust. For streaming also obtain its WSS base URL, subscription paths, event types and matching decoder bundle. |
| Certificates and external storage | Prepare the TLS files in step 4, a persistent local backup directory and, for off-host copies, an S3 destination and AWS CLI credentials. For alert and detail tables, supply an external Loki-compatible service with its own retention, backup and access policy. |

Allow outbound HTTPS/WSS to the applicable Aruba APIs and issuer, object storage and Loki. Installation also needs access to the package repositories, container images, npm packages for Docusaurus and Python dependencies, or your internal mirrors.

### Cluster infrastructure for step 6A

- Put the two hosts in independent failure domains. Provide a floating service IP on a network supporting gratuitous ARP and IP movement between them. Map a service DNS name to it. Both Grafana certificates and gateway certificates must cover that service name as well as the applicable node name. Use the same Grafana security/encryption settings on both hosts.
- Provide an independently available shared **data block device**, formatted with a single-host filesystem such as ext4, for `/srv/cxop-ha`. Pacemaker mounts it on exactly one host. It holds Grafana and the SQLite outboxes; do not use concurrently mounted ext4 or an NFS share for these databases. Local VictoriaMetrics data, backup directories and node identity stay on their respective hosts.
- Provide separate shared SBD fencing device(s) visible by the same persistent device names from both hosts, and a watchdog capable of resetting a stalled host. The fence must actually stop the peer from making network requests as well as from writing shared storage. Independent redundant storage paths improve availability. Loss of fencing or shared storage can stop service. Validate the watchdog for the actual virtual or physical hardware. A software-only timer is insufficient for a host freeze.
- Reserve both hosts for this deployment. The agent monitors all running containers with the label `io.cxop.ha=active` on its local Docker daemon. Maintain the same release, workspace manifest, secret files, decoder bundles and TLS trust on both hosts. The passwords and source tokens remain in their private files.

Allow Corosync and pcs management traffic between the nodes on trusted networks. Configure DNS before commissioning. Include the floating DNS name in each node’s gateway and Grafana certificate.

### Install the host tools

On a **fresh Ubuntu host**, install Docker Engine, Compose v2 and the host tools. If Docker is already installed, verify `docker compose version` and install the other prerequisites. For other distributions or a host with conflicting Docker packages, use the [Docker Engine installation guide](https://docs.docker.com/engine/install/ubuntu/).

```bash
apt-get update
apt-get install -y ca-certificates curl git acl nano openssl python3 python3-venv
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${UBUNTU_CODENAME:-$VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
docker compose version
python3 --version
timedatectl status
```

## 2. Clone the repository

On each VM, enter the same repository URL and release when prompted. Use your Git credential helper or SSH key for private repositories. The Python renderer requires Python 3.12 or newer and the package dependencies.

```bash
read -rp 'Repository clone URL: ' REPO_URL
read -rp 'Approved tag or commit: ' RELEASE
git clone "$REPO_URL" /opt/cxop
cd /opt/cxop
git checkout --detach "$RELEASE"
git rev-parse HEAD
python3 -m venv .venv
.venv/bin/python -m pip install .
```

Check that both VMs print the same commit. Continue from `/opt/cxop`. Use normal readable permissions for the application checkout; protect secrets separately.

## 3. Prepare the environment file

```bash
cd /opt/cxop
test -f .env || install -m 0600 .env.example .env
nano .env
```

Set the following values in the file. Replace all example hostnames, addresses and object-storage paths. Keep the remaining outbox and commit settings from the template for the initial pilot.

| Key | VM1 | VM2 |
|---|---|---|
| `VM1_HOST`, `VM2_HOST` | Actual DNS names of both nodes | Same names in the same order |
| `BIND_IP` | Cluster: `0.0.0.0`. Manual: VM1 private IP | Cluster: `0.0.0.0`. Manual: VM2 private IP |
| `ROLE` | `standby` initially | `standby` |
| `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD` | Set the initial admin login and a strong nonempty password in the private root `.env` | Cluster: same bootstrap credentials. Manual: credentials for VM2’s database |
| `GRAFANA_PORT` | `3000` | `3000` |
| `VM_RETENTION_PERIOD` | `365d` for production metrics | Same value as VM1 |
| `DOCS_PORT` | `8444` (HTTPS administrator guide) | Same port |
| `SITE`, `DATA` | `./site`, `./data` | Same paths on its own disk |
| `COMPOSE_FILE` | `compose.yaml:.workspace-build/compose.json` | Same Linux Compose file list |
| `BACKUP_DIR`, `BACKUP_RETENTION_DAYS` | `./data/backups/vmbackup`, `7` | Own local backup disk and same policy |
| `BACKUP_S3_FULL_INTERVAL_DAYS`, `BACKUP_S3_DAILY_DELTA`, `BACKUP_S3_RETENTION_DAYS` | `7`, `true`, `30` | Same off-host policy |
| `BACKUP_S3_URI`, `BACKUP_NODE` | Optional `s3://YOUR-BUCKET/telemetry`, `vm1` | Same bucket URI, `vm2` |

All subsequent `docker compose` commands use that file list, including the backup timer. The overlay is created in step 6. **Workspace URLs, OAuth settings and streaming enablement belong in `site/workspaces.json`** for this deployment. The renderer overrides the single-source settings from `.env.example`.

For event history, also set `CXOP_LOKI_PUSH_URL` to the HTTPS push endpoint ending in `/loki/api/v1/push`, `CXOP_LOKI_QUERY_URL` to the Loki query base URL, and `CXOP_LOKI_QUERY_AUTH` to its required Authorization header value. If the writer needs a private CA, set `CXOP_LOKI_CA=/config/loki-ca.crt` and install that CA in each workspace capture directory. Grafana must independently trust the query endpoint’s certificate. Keep `.env` private.

## 4. Prepare site files, TLS and the Grafana password

The following paths correspond to the `SITE` and `DATA` values above. Mount the intended persistent disk before creating the data directories. The UID examples assume standard Docker UID mapping.

```bash
install -d -m 0700 site site/client site/gateway site/grafana site/workspaces
install -d -m 0755 data data/status
install -d -m 0700 data/storage
install -d -m 0700 -o 472 -g 472 data/grafana
df -h data
```

Install these files from your PKI or secret manager **before starting containers**. Use node-specific keys. For each server certificate, the DNS SAN must cover the name its clients use.

| File on each host | Contents |
|---|---|
| `site/client/ca.crt` | Pipeline CA chain for peer certificate verification. |
| `site/client/client.pem` | Pipeline client certificate, chain and private key in one PEM; client-auth usage. Used for collector writes, storage scrapes and gateway queries. |
| `site/gateway/server.pem` | Gateway server certificate, chain and private key in one PEM; server-auth usage for this VM’s peer DNS name. |
| `site/grafana/server.crt`, `site/grafana/server.key` | HTTPS certificate chain and matching key for the browser-facing Grafana hostname. |
| `site/backup-credentials` | Optional AWS shared credentials file for the host AWS CLI when uploading to S3. An instance role can also supply credentials. |

```bash
chmod 0600 site/client/client.pem site/gateway/server.pem site/grafana/server.key
if [ -f site/backup-credentials ]; then chmod 0600 site/backup-credentials; fi
setfacl -Rm u:10001:rX,u:99:rX site/client
setfacl -Rm u:99:rX site/gateway
setfacl -Rm u:472:rX site/grafana
```

The secret directories are mounted individually into the containers. If your storage image or Docker installation runs storage under a remapped UID, grant that UID write access to `data/storage` and read access to `site/client`.

## 5. Configure discovery for each workspace

### Multiple source workspaces

```bash
test -f site/workspaces.json || install -m 0600 config/production/workspaces.example.json site/workspaces.json
nano site/workspaces.json
```

Keep only entries for sources you own. Use identical workspace IDs and ordering on both VMs. Here is a single-workspace starting file for an issuer supporting OAuth client credentials. Replace the reserved example hosts with the URLs supplied for your deployment.

```json
[
  {
    "id": "cxop",
    "inventory_url": "https://central.example.invalid/network-monitoring/v1/aps",
    "token_endpoint": "https://issuer.example.invalid/token",
    "client_auth": "client_secret_post",
    "client_id_file": "client-id",
    "client_secret_file": "client-secret",
    "private_ca": true,
    "stream_base_url": "wss://central.example.invalid",
    "stream_enabled": false,
    "rest_metrics": ["aps", "radios", "clients", "throughput"],
    "rest_poll_seconds": 300
  }
]
```

Set `client_auth` to the method your issuer accepts. Set `private_ca` to false for an endpoint trusted by the container’s normal CA store. To use a pre-issued bearer token instead, omit `token_endpoint`, `client_auth`, `client_id_file` and `client_secret_file`, and install the raw token as `inventory-token`. Arrange rotation for file-based tokens.

For **each** entry, replace `cxop` below with its ID. Repeat on both VMs.

```bash
ws=cxop
cap="site/workspaces/$ws/capture"
install -d -m 0700 "$cap"
install -d -m 0700 -o 10001 -g 10001 "data/workspaces/$ws/outbox"
```

For OAuth, the following Bash commands prompt for both values without putting them in shell history. Run once for a new workspace. Use your secrets distributor to install the same workspace credentials on the standby.

```bash
(
  set -euC
  umask 077
  read -rsp 'Workspace client ID: ' client_id; echo
  read -rsp 'Workspace client secret: ' client_secret; echo
  test -n "$client_id" && test -n "$client_secret" || exit 1
  printf '%s\n' "$client_id" > "$cap/client-id"
  printf '%s\n' "$client_secret" > "$cap/client-secret"
)
```

Place these files **directly inside** `$cap`:

- For OAuth, create `client-id` and `client-secret`, each containing only its own raw value on one line. For bearer authentication, use `inventory-token` instead.
- With `private_ca: true`, place the source/issuer CA chain in `ca.crt`.
- For an authenticated Loki writer, put its raw bearer token in `loki-token` and its CA in `loki-ca.crt` if configured in step 3.
- Add `capture.json` and `plugins/v3044/` when enabling WSS in step 8. REST discovery can start first.

```bash
setfacl -Rm u:10001:rX "$cap"
git check-ignore -v -- .env site/workspaces.json
git ls-files -- .env site/ .workspace-build/ data/
```

The last command should print nothing. Keep credential values out of the templates under `config/`.

### Daily REST inventory

The active collector performs a complete paginated discovery, then refreshes daily. It associates the reported device name and site with a stable AP identifier. New devices, renames and moves appear after a successful refresh. An AP omitted from a complete roster is retained for a 30-day grace period, extended by subsequent accepted AP data. The measurement poller waits for the first successful inventory. Enable `ethernet` in `rest_metrics` if you need REST port identity and uplink diagnostics; measure quota and sweep duration before enabling per-port polling across 20,000 APs.

## 6A. Deploy the automatic two-node cluster

### Prepare the cluster

For a migration schedule a maintenance window. Demote all old collectors, drain their queues on **both** nodes, stop the old Grafana and all collector containers on both nodes, and verify Docker will not restart an old active container. Back up both nodes' local state before cutover.

On Ubuntu install the cluster packages on both hosts. Use the unique node names reported by `uname -n` in Corosync and SBD. Set a private `hacluster` password on both nodes for initial pcs administration.

```bash
apt-get install -y pacemaker corosync pcs resource-agents-base resource-agents-extra sbd fence-agents-sbd
systemctl enable --now pcsd
passwd hacluster
```

Have the storage administrator initialize the **dedicated empty fencing device** with the distribution's SBD procedure, allocate a slot for each node, and configure the same device(s), watchdog device and measured timeouts on both hosts in `/etc/default/sbd`. Initialize fencing metadata once only. Never initialize SBD on the application data device. Enable the SBD service before starting Pacemaker and verify watchdog operation and slot names on both hosts. Use disk-based fencing; size the Pacemaker fencing timeout above SBD's message-wait time plus execution margin. [SBD device and watchdog configuration](https://manpages.ubuntu.com/manpages/noble/en/man8/sbd.8.html) · [fence_sbd parameters](https://manpages.ubuntu.com/manpages/noble/en/man8/fence_sbd.8.html)

Collect these values in the root Bash session on both hosts. Use the node names reported by `uname -n` and persistent device paths. Confirm service DNS resolves to the reserved IPv4 address and that both nodes see the same SBD header and node slots.

```bash
read -rp 'VM1 cluster node name: ' NODE1
read -rp 'VM2 cluster node name: ' NODE2
read -rp 'Floating service DNS name: ' SERVICE_DNS
read -rp 'Floating IPv4 address: ' SERVICE_IP
read -rp 'IPv4 prefix length: ' CIDR
read -rp 'Prepared ext4 data device: ' DATA_DEVICE
read -rp 'Initialized SBD fencing device: ' SBD_DEVICE
read -rp 'Approved fencing timeout including units: ' FENCE_TIMEOUT
getent ahostsv4 "$NODE1" "$NODE2" "$SERVICE_DNS"
lsblk -o NAME,TYPE,FSTYPE,SIZE,WWN,MOUNTPOINTS
sbd -d "$SBD_DEVICE" dump
sbd -d "$SBD_DEVICE" list
```

On **one node only**, initialize the new cluster:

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

Before registering applications, check `systemctl is-active sbd` on both nodes. In the approved fencing drill, issue `pcs stonith fence "$NODE2"` from VM1. Verify VM2 actually reboots and rejoins, then test VM1 from VM2. Proceed only after both tests pass. [Ubuntu pcs reference](https://manpages.ubuntu.com/manpages/noble/man8/pcs.8.html)

### Prepare the application

1. On both hosts set `ROLE=standby` in the base `.env`, leave `COMPOSE_PROFILES` unset and keep the production Compose file list from the deployment guide. Set `BIND_IP=0.0.0.0` so Docker's gateway and Grafana ports can accept traffic arriving on the floating address. Restrict ports 8443, 8444 and 3000 using network controls that apply to Docker-published ports. Set unique per-node backup paths/identities as before.
2. With the data filesystem exclusively mounted on one host, initialize `/srv/cxop-ha/grafana` with UID 472 and mode 0700. For **every** configured workspace create `/srv/cxop-ha/workspaces/<id>/outbox` with UID 10001 and mode 0700. For migration, copy the quiesced authoritative Grafana directory and each active collector's complete quiesced outbox directory, including journal files, with ownership preserved. Reconcile any outstanding standby backlog separately. Do not merge two SQLite databases. Unmount after initialization; leave only the **empty mountpoint** on both nodes. Exclude this filesystem from automatic mounting at boot.
   Create the empty mountpoint on both nodes with `install -d /srv/cxop-ha`. On VM1 only, after verifying VM2 has no mount, initialize a **fresh** deployment as follows. Set the workspace list to the real IDs in step 5. For migration, also copy the quiesced state described above before unmounting.

```bash
(
  set -eu
  workspaces=(cxop)  # replace with all production workspace IDs
  mount -t ext4 "${DATA_DEVICE:?}" /srv/cxop-ha
  findmnt --mountpoint /srv/cxop-ha
  install -d -m 0700 -o 472 -g 472 /srv/cxop-ha/grafana
  for ws in "${workspaces[@]}"; do
    install -d -m 0700 -o 10001 -g 10001 "/srv/cxop-ha/workspaces/$ws/outbox"
  done
  umount /srv/cxop-ha
)
```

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

### Register the service group

Run once from one healthy cluster node. Set `DATA_DEVICE` to the persistent name of the prepared **data filesystem**, `SERVICE_IP` to the reserved address, `CIDR` to its prefix length, and `NODE1` to the preferred initial owner. Stage all group constraints together before publishing. These commands assume ext4.

```bash
(
set -eu
cib="$(mktemp -d)/cxop.xml"
pcs cluster cib "$cib.original"
cp "$cib.original" "$cib"
pcs -f "$cib" resource create cxop-fs ocf:heartbeat:Filesystem device="${DATA_DEVICE:?}" directory=/srv/cxop-ha fstype=ext4 op monitor interval=20s
pcs -f "$cib" resource create cxop-ip ocf:heartbeat:IPaddr2 ip="${SERVICE_IP:?}" cidr_netmask="${CIDR:?}" op monitor interval=10s
pcs -f "$cib" resource create cxop-app ocf:cxop:stack op start timeout=240s op stop timeout=180s on-fail=fence op monitor interval=15s timeout=30s meta migration-threshold=1 failure-timeout=120s resource-stickiness=100
pcs -f "$cib" resource group add cxop-service cxop-fs cxop-ip cxop-app
pcs -f "$cib" constraint location cxop-service prefers "${NODE1:?}=10"
pcs cluster cib-push "$cib" diff-against="$cib.original"
)
pcs status --full
```

The group mounts the filesystem, acquires the IP, then starts all collectors and Grafana. The agent reports ready after each expected container is healthy. A normal move stops the applications before releasing the IP and filesystem. If a node disappears or an active workload cannot be stopped safely, Pacemaker requires fencing before recovery. VM1's small initial preference and resource stickiness favor staying on VM2 after a successful takeover. Use the cluster DNS name for Grafana.

On each host run `findmnt --mountpoint /srv/cxop-ha`, `ip -4 -brief address` and `docker ps --filter label=io.cxop.ha=active`. Only the owner should have the mount, floating address and active containers. Both hosts should show healthy services in `docker compose ps storage gateway admin-guide`. Continue directly to step 7.

## 6B. Manual deployment only

```bash
cd /opt/cxop
.venv/bin/python tools/workspaces.py site/workspaces.json
chmod 0644 .workspace-build/{inventory.json,scrape.yml,haproxy.cfg}
docker compose config -q
docker compose config --services
docker compose up -d --build
docker compose ps
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/health
docker compose exec -T storage wget -qO- http://127.0.0.1:8428/metrics | grep 'flag{name="retentionPeriod"'
```

Expect `storage`, `gateway`, `admin-guide`, `grafana` and one collector per real workspace. The first collector is named `collector`; additional services use `collector-<workspace-id>`. The backup service runs on demand. Both storage instances should report `365d`. When **both** VMs are up, check scrape connectivity on each VM:

```bash
docker compose exec -T storage wget -qO- 'http://127.0.0.1:8428/api/v1/query?query=up'
```

Allow two scrape intervals. Expect both storage targets and both collector targets per workspace to return 1. If they do not, check DNS, TCP 8443, certificate names and ACLs. A healthy standby process alone does not prove source authentication.

## 7. Activate VM1 and sign in to Grafana

**Cluster:** Pacemaker already activated the owner. Leave the base role unchanged and continue to the login instructions below.

**Manual only:** Confirm VM2 has `ROLE=standby`. **On VM1 only**, change `ROLE=standby` to `ROLE=active` in `.env`, then run:

```bash
cd /opt/cxop
docker compose up -d
docker compose ps
docker compose logs --tail=50 collector
```

1. In cluster mode open `https://<service-DNS>:3000/login`. In manual mode open `https://<VM1-Grafana-DNS>:3000/login` from an operator workstation. Use the DNS name on the certificate and the port configured in step 3.
2. Sign in with the configured `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` from its private root `.env`. These settings initialize new databases. For an existing deployment, use the existing account name and see [Grafana password rotation](Runtime.md#grafana-password-rotation) to synchronize its password.
3. Open **Dashboards → CXOP → Schools**, choose the workspace and school, then click an AP name for the consolidated AP, radio and client view. After the first discovery and measurement poll, REST-backed panels should populate. Allow at least one completed usage bucket for school throughput. Stream-only panels need step 8.
4. Open **Explore**, select the **CX-OP** data source, and query `sum by(workspace)(cxop_active)`. Expect **1 per enabled production workspace** across the two nodes. Query `cxop_inventory_ap_info` for the roster, then `ap_rest_clients` for measurements if `aps` is enabled. Configure a real Grafana alert contact point and test notification delivery from the active Grafana instance.

If login works but the school selector is empty, check the active role, inventory URL, issuer permissions, private CA and complete pagination. Check `cxop_inventory_last_success_seconds` before troubleshooting panel queries. For a blank event table, check the workspace stream and the Loki write and query paths independently.

## 8. Enable real WSS telemetry

The production target is **CX-OP 3.0.4.4 AP Monitoring v1**. The repository includes a supplied AP **v1alpha1** payload and an emulator envelope. To commission AP v1, obtain the matching envelope, payload schemas and imports, exact subscription paths and event types, authorized credentials, and a sanitized frame with expected field values from the installation. REST-backed operation can continue while you obtain these.

On each VM, prepare the workspace file without overwriting an existing configuration:

```bash
ws=cxop
cap="site/workspaces/$ws/capture"
test -f "$cap/capture.json" || install -m 0600 config/production/streaming/capture.workspace.example.json "$cap/capture.json"
nano "$cap/capture.json"
```

1. The command above copies `config/production/streaming/capture.workspace.example.json` to the workspace directory on first use. Set the verified path relative to `stream_base_url`, API version, exact event types and approved numeric mappings. With a workspace stream base URL, credentials are taken from the workspace configuration. The example file has placeholders and an empty event list.
2. Install the reviewed versioned bundle at `site/workspaces/<id>/capture/plugins/v3044/`, including generated modules, adapter and checksum manifest. The adapter decodes the CloudEvent before dispatching its payload. Record the export reference and compiler version. Follow the [schema generation and adapter procedure](README.md#build-a-reviewed-3044-bundle), substituting the workspace capture directory for the single-source path. Select only streams your workspace can access. Enable optional client measurements, AP reporting and Loki delivery for their corresponding panels.
3. On both VMs set `stream_enabled` to `true` for that workspace, reapply the collector read ACL after installing files, and regenerate the overlay. **Cluster:** in a maintenance window, disable the service group with `pcs resource disable cxop-service --wait=300` and verify the group stopped. Apply the capture ACL on both hosts and use the step 6A renderer with `--ha-service-host "$SERVICE_DNS"`. Validate both overlays with `docker compose --profile ha-active config -q`, then run `pcs resource enable cxop-service --wait=300` once. Check the owner and continue to the stream checks in item 4. For new workspace routes follow the [cluster change procedure](Runtime.md#automatic-cluster-mode).

   **Manual only:** validate and recreate the service as follows.

```bash
ws=cxop
service=collector   # use collector-<id> for an additional workspace
setfacl -Rm u:10001:rX "site/workspaces/$ws/capture"
.venv/bin/python tools/workspaces.py site/workspaces.json
chmod 0644 .workspace-build/{inventory.json,scrape.yml,haproxy.cfg}
docker compose config -q
docker compose run --rm --no-deps "$service" python -c "from pathlib import Path; from cxop.config import capture; capture(Path('/config'))"
docker compose up -d --no-deps --force-recreate "$service"
```

4. In Grafana Explore check `cxop_connected{topic="ap-monitoring"}`, then `increase(cxop_messages_total{topic="ap-monitoring",outcome="decoded"}[10m])` and `increase(cxop_samples_total[10m])`. Confirm one known AP measurement and **its source timestamp** against the verified fixture or a real source report. Query each storage instance directly on its VM to verify both received the sample. Grafana’s failover endpoint alone proves only one readable copy.

## 9. Enable scheduled backups and test recovery

Provision a private, persistent `BACKUP_DIR` on each VM, preferably on a separate disk. The daily full backup bundles the node configuration and database into one compressed ZIP. Set `BACKUP_RETENTION_DAYS` for local cleanup. Allow space for retained ZIPs, an uncompressed snapshot plus its new ZIP during staging, and a temporary full-sized tar during S3 publication.

For S3, install AWS CLI, set the URI and unique node identity above, and configure the systemd service's region and credentials. Grant list, read, write, multipart upload and delete access scoped to the node prefix. The first upload is full. Subsequent uploads contain daily database changes until the next full is due. Keep recovery credentials independently accessible and encrypt backup storage because full copies contain private keys and secrets. See [backup settings and retention](Backup.md#settings). Install the units on both hosts.

```bash
cd /opt/cxop
install -m 0644 deploy/cxop-backup.service deploy/cxop-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cxop-backup.timer
systemctl start cxop-backup.service
journalctl -u cxop-backup.service -n 30 --no-pager
systemctl list-timers cxop-backup.timer
stat data/status/backup.success
```

Verify a completed `BACKUP_DIR/sets/YYYY-MM-DD.zip` on each VM. On an isolated recovery host, pass the ZIP to `python3 deploy/restore.py --local /path/to/YYYY-MM-DD.zip --output /var/tmp/cxop-recovered` using a new output directory. For S3, verify that the full recovery point and a subsequent daily delta each have a `payload.tar` and a `manifest.json`, then run the [reinstall and recovery drill](Backup.md#recover-after-a-reinstall). Confirm a known sample from after the full snapshot, and check the restored site and Grafana configuration. External Loki has its own recovery procedure.

## 10. Operate and hand over

Open **`https://<node-DNS>:8444/`** on each VM and verify the Administrator Guide loads, including its CLI Commands and Local Backup and Restore pages. Use the configured `DOCS_PORT` if it differs. The guide uses the Grafana TLS certificate and is readable by anyone who can reach its port. Limit access to the operator network. The static pages and release runbooks are served locally. Both production installation paths start the guide. To add it after updating an existing checkout, run `docker compose up -d --build --no-deps admin-guide` on each VM.

Give operators [Runtime.md](Runtime.md) with the installed release. It contains the commands for service restarts, workspace and school onboarding, backup and restore, fenced failover, and troubleshooting.

**Cluster acceptance:** during a maintenance window use `pcs node standby "$NODE1"` to move the group. Verify VM2 serves the same Grafana account and dashboard, each enabled workspace resumes collection, queued writes drain, and the same AP sample reaches both replicas. Run `pcs node unstandby "$NODE1"` to make it eligible again. Exercise owner loss, a network partition and failed fencing separately. Verify exclusive ownership, blocked recovery when fencing fails, and safe rejoin. Record recovery time and source gaps. During a replica outage, pending delivery is bounded by outbox capacity. Source events missed during reconnection may be unrecoverable. Verify the surviving node’s backup succeeds.

**Manual deployment operations**

| Situation | Action |
|---|---|
| Normal operation | Check `cxop_pending_samples`, `cxop_oldest_seconds`, replica reachability, write retries, storage use, backup age and sample cardinality. Size each replica for 365 days from measured samples/day and actual bytes/sample. The 10 GB/day estimate describes incoming stream traffic. |
| Planned promotion | Demote VM1 to standby, apply `docker compose up -d` and verify **all** its workspace subscriptions are closed. Leave its writers running to drain. Then activate VM2 and check each workspace has exactly one active collector. |
| Active VM unreachable | Fence it through the hypervisor or independently controlled source egress before promotion. Two VMs cannot establish quorum during a partition. |
| Disk loss | Local outbox entries can be lost. Rebuilt storage needs a healthy replica snapshot or backup for history. Events missed during disconnect may be unrecoverable without source replay. |
| Shutdown | Demote capture, allow pending writes to drain on both targets, then stop Compose and the backup timers. Preserve both data trees. |
| Upgrade or rollback | Record the release, schema checksums and image versions. Back up before schema/storage changes; upgrade standby first. Restore a compatible snapshot if an on-disk format has changed. Follow the [operations runbook](deploy/RUNBOOK.md). |

Sign off after operators can log in through the floating address after a cluster move (or both node addresses for manual deployment), identify a real school/AP, verify enabled measurements on both replicas, receive a test alert, restore a backup, and perform a fenced promotion. Record any dashboard sections awaiting source permissions or schemas.
