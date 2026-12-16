# Deploy Grafana for Aruba Streaming API

This procedure applies to [Version 1.0.0 build 10 (unreleased)](release-note/2026-11-29-1.0.0-build-10.md). Before deploying, review **New features** and **Known issues** in the target release note. For the laptop portal, follow the VirtualBox commissioning procedure below.

Install the same approved release on VM1 and VM2. For one database on external iSCSI, follow [Shared database installation](#shared-database-installation). The two existing procedures below retain independent VictoriaMetrics replicas on each node.

| Deployment | Installation sequence | Initial owner |
|---|---|---|
| Automatic HA | Steps 1 through 5, **6A**, then 7 through 10 | Pacemaker starts Grafana and all workspace collectors on the preferred node, VM1. |
| Manual promotion | Steps 1 through 5, **6B**, then 7 through 10 | The operator activates VM1 after verifying standby status on VM2. |

Use **Administrator Guide → Introduction → System architecture** to identify shared and node-local services. For syslog deployments, trace the AP-to-collector connection and the separate collector-to-Loki path before assigning ports and firewall rules.

For new hosts, complete the [VM and cluster preparation procedure](admin-guide/docs/getting-started.md) before cloning. If both nodes have passed its readiness checks, begin at **step 2**. At step 3 set `DATA` and `BACKUP_DIR` to the prepared paths. For a precommissioned HA pair, continue step 6A at **Prepare the application**.

For a single-host evaluation with simulated devices, use the [local AP emulator procedure](README.md#try-the-local-ap-emulator).

## 1. Prepare the VMs and gather the inputs

For the single-database variant read [Shared database installation](#shared-database-installation) before preparing any disks. Its volume layout and cluster commands replace the per-node storage instructions.

Use two Ubuntu Server 24.04 LTS VMs with systemd, independent persistent disks, synchronized clocks and DNS names reachable from both hosts **and their containers**. Run the commands in Bash as an administrator (`sudo -i`). Unless a step names a specific VM, run it on **both**. Commands assume rootful Docker, local ext4/XFS storage, and installation under `/opt/cxop`.

| Required input | Deployment use |
|---|---|
| Repository clone URL and approved tag or commit | Install the same code on both nodes. Obtain these from your repository owner. |
| VM1 and VM2 DNS names and private bind IPs | Each gateway connects to both nodes on TCP 8443 using mutual TLS. Allow 8443 between the two hosts and 3000 and 8444 from operator networks to Grafana and the administrator guide. Storage 8428, query proxy 8429 and collector 9108 are internal. |
| Disk space and VM resources | Compose limits storage to 4 CPUs and 8 GiB per node, Grafana to 2 CPUs and 1 GiB, and **each workspace collector** to 2 CPUs and 1 GiB. Allow capacity for the OS, gateway, backup and filesystem cache. Size disks from measured samples and storage growth during a pilot. |
| Aruba workspace access | For each workspace obtain its HTTPS inventory URL, authorized credentials and CA trust. For streaming also obtain its WSS base URL, subscription paths, event types and matching decoder bundle. |
| Certificates and external storage | Prepare the TLS files in step 4, a persistent local backup directory and, for off-host copies, an S3 destination and AWS CLI credentials. For alert and detail tables, supply an external Loki-compatible service with its own retention, backup and access policy. |

Approve the [firewall port matrix](admin-guide/docs/firewall-ports.md) for the selected deployment mode. Verify outbound access from both nodes to the Aruba API, issuer and enabled S3 or Loki endpoints. Installation also needs access to the package repositories, container images, npm packages for Docusaurus and Python dependencies, or your internal mirrors.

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

For an existing installation, follow [Upgrade an Installed System](admin-guide/docs/upgrades.md) for the backup, rollout, verification and rollback sequence.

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

The following examples use `SITE=./site` and `DATA=./data`. If the local disk is mounted at `/srv/cxop-data`, substitute that absolute path for `data` in the host commands throughout this procedure. Compose uses the values from `.env`. Mount the intended persistent disk before creating the data directories. The UID examples assume standard Docker UID mapping.

```bash
install -d -m 0700 site site/client site/gateway site/grafana site/workspaces
install -d -m 0755 data data/status
install -d -m 0700 data/storage
install -d -m 0700 -o 472 -g 472 data/grafana
df -h data
```

Prepare the following files **before starting containers**. Use your private PKI for the pipeline. Apply the pipeline permissions on both VMs. Use node-specific keys. For each server certificate, the DNS SAN must cover the name its clients use.

| File on each host | Contents |
|---|---|
| `site/client/ca.crt` | Pipeline CA chain for peer certificate verification. |
| `site/client/client.pem` | Pipeline client certificate, chain and private key in one PEM; client-auth usage. Used for collector writes, storage scrapes and gateway queries. |
| `site/gateway/server.pem` | Gateway server certificate, chain and private key in one PEM; server-auth usage for this VM’s peer DNS name. |
| `site/grafana/server.crt`, `site/grafana/server.key` | HTTPS certificate chain and matching key for the browser-facing Grafana hostname. |
| `site/backup-credentials` | Optional AWS shared credentials file for the host AWS CLI when uploading to S3. An instance role can also supply credentials. |

```bash
chmod 0600 site/client/client.pem site/gateway/server.pem
if [ -f site/backup-credentials ]; then chmod 0600 site/backup-credentials; fi
setfacl -Rm u:10001:rX,u:99:rX site/client
setfacl -Rm u:99:rX site/gateway
```

The secret directories are mounted individually into the containers. If your storage image or Docker installation runs storage under a remapped UID, grant that UID write access to `data/storage` and read access to `site/client`.

Choose **one browser TLS method** for Grafana and the administrator guide. Run the chosen procedure as root on each VM from `/opt/cxop`. Substitute the configured `SITE` path and actual DNS names. In HA, each certificate must cover both the local node name and the floating service name.

| Certificate method | Choose this when | Renewal owner |
|---|---|---|
| [CA-issued SSL/TLS certificate](#ca-issued-ssltls-certificate) | Your organization or commercial CA issues server certificates. | Administrator or enterprise PKI |
| [Let's Encrypt](#automatic-browser-certificates) | You control public DNS and can automate DNS-01 validation. | Certbot and the node-local publisher |
| [Self-signed certificate](#self-signed-certificate) | You administer the clients and can distribute trust, for example in an isolated lab. | Administrator |

### CA-issued SSL/TLS certificate

1. **Generate a node key and certificate signing request (CSR).** Run in Bash. Set the node name separately on VM2. Omit the floating DNS entry for deployments accessed exclusively by node name. If your PKI has already supplied a matching key and certificate, begin at step 2 with the supplied PEM files.

   ```bash
   umask 077
   work=$(mktemp -d /root/browser-tls.XXXXXX)
   node=vm1.example.com
   sans="DNS:$node,DNS:telemetry.example.com"
   openssl req -new -newkey rsa:3072 -noenc -sha256 \
     -keyout "$work/server.key" -out "$work/server.csr" \
     -subj "/CN=$node" -addext "subjectAltName=$sans"
   ```

2. **Obtain the signed certificate.** Submit the CSR to the CA, request TLS server authentication and specify the DNS names above. Keep the private key on the node. Save the returned PEM leaf certificate as `$work/leaf.pem`, any issuing intermediates as `$work/intermediates.pem` in leaf-to-root order, and the trusted root obtained from your PKI as `$work/root.pem`. Verify the issued certificate and assemble the chain served to clients.

   ```bash
   openssl verify -purpose sslserver -verify_hostname "$node" \
     -CAfile "$work/root.pem" -untrusted "$work/intermediates.pem" "$work/leaf.pem" &&
     cat "$work/leaf.pem" "$work/intermediates.pem" > "$work/server.crt"
   ```

   For a directly root-signed leaf, omit `-untrusted "$work/intermediates.pem"` and copy the verified leaf to `$work/server.crt`. For an enterprise CA, provision the issuing PKI's trusted root on operator workstations. Continue with [Install the manual certificate pair](#install-the-manual-certificate-pair).

<a id="automatic-browser-certificates"></a>

### Let's Encrypt with automatic renewal

Complete this procedure as root **on each Ubuntu VM** to use Let's Encrypt for Grafana and the administrator guide. Each VM maintains its own private key and Certbot lineage named `cxop-browser`. Use a node DNS name in a registered domain you control. In a cluster, also include the floating service DNS name on both certificates. The browser can resolve these names to private addresses. DNS-01 validation requires public authoritative DNS TXT records and outbound HTTPS access to Let's Encrypt and the DNS provider. It requires no inbound HTTP listener. Continue using the private pipeline CA for gateway and collector mutual TLS.

1. **Install Certbot and authorize DNS updates.** This example uses Cloudflare authoritative DNS. For another provider, install its automated Certbot DNS plugin and use its credential and propagation options in step 2. Manual TXT entry cannot support unattended renewal. Create a token restricted to DNS editing for the required zone. Store it in the host secret manager and provision the file on each VM. [Cloudflare plugin instructions](https://certbot-dns-cloudflare.readthedocs.io/en/stable/)

   ```bash
   cd /opt/cxop
   apt-get update
   apt-get install -y certbot python3-certbot-dns-cloudflare acl openssl
   install -d -m 0700 /etc/letsencrypt/secrets
   touch /etc/letsencrypt/secrets/cloudflare.ini
   chmod 0600 /etc/letsencrypt/secrets/cloudflare.ini
   nano /etc/letsencrypt/secrets/cloudflare.ini
   ```

   Enter one line, replacing the placeholder with the zone token.

   ```ini
   dns_cloudflare_api_token = REPLACE_WITH_ZONE_TOKEN
   ```

2. **Issue the certificate.** In Bash, replace the email and DNS names. Change the node name on VM2. Omit the second domain for a manual installation accessed only by node name. Complete initial issuance on one VM before starting the other. The first command using `certonly` tests the challenge against staging. The second obtains the trusted certificate.

   ```bash
   names=(-d vm1.example.com -d telemetry.example.com)
   options=(--cert-name cxop-browser --non-interactive --agree-tos --email admin@example.com
            --dns-cloudflare --dns-cloudflare-credentials /etc/letsencrypt/secrets/cloudflare.ini
            --dns-cloudflare-propagation-seconds 60)
   certbot certonly --dry-run "${options[@]}" "${names[@]}" &&
     certbot certonly "${options[@]}" "${names[@]}"
   certbot certificates --cert-name cxop-browser
   ```

3. **Enable renewal and publication.** On an existing deployment first take a full backup of the current node. The first publication adopts `SITE/grafana/server.crt` and `server.key`, replacing those entries with managed links. Run the following from the installed checkout after configuring `SITE` in `.env`. Certbot's distribution timer renews the lineage when due. The project timer checks the local lineage every five minutes, validates the pair, grants Grafana read access and reloads a running guide after publication. Grafana checks the files every minute. Neither timer moves the cluster group.

   ```bash
   cd /opt/cxop
   install -m 0644 deploy/cxop-browser-tls.{service,timer} /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now certbot.timer
   systemctl start cxop-browser-tls.service
   systemctl enable --now cxop-browser-tls.timer
   certbot renew --cert-name cxop-browser --dry-run
   systemctl list-timers --all certbot.timer cxop-browser-tls.timer
   ```

4. **Apply and verify.** For a new installation, continue with step 5 and verify the endpoints after startup. On an existing installation recreate the guide on each node with `docker compose up -d --build --no-deps admin-guide` to apply the directory mount. In manual mode run `docker compose up -d --no-deps grafana` on each node to apply its certificate watcher. In cluster mode update both checkouts first, then run `pcs resource restart cxop-app` once during a maintenance window. Verify the certificate on each guide and on the Grafana service DNS name using the [runtime checks](Runtime.md#verify-browser-certificate-renewal).

### Self-signed certificate

On each VM, generate a fresh key and self-signed TLS server certificate. In this example the certificate is valid for 365 days. Set the node DNS name for the current VM and include the floating DNS name when using HA.

```bash
umask 077
work=$(mktemp -d /root/browser-tls.XXXXXX)
node=vm1.example.com
sans="DNS:$node,DNS:telemetry.example.com"
openssl req -x509 -newkey rsa:3072 -noenc -sha256 -days 365 \
  -keyout "$work/server.key" -out "$work/server.crt" \
  -subj "/CN=$node" -addext "subjectAltName=$sans" \
  -addext "basicConstraints=critical,CA:FALSE" \
  -addext "keyUsage=critical,digitalSignature,keyEncipherment" \
  -addext "extendedKeyUsage=serverAuth"
openssl x509 -in "$work/server.crt" -noout -fingerprint -sha256 -enddate
```

Distribute **only the public certificate** from each VM through the site's trusted channel. Match its SHA-256 fingerprint against the value recorded on that VM. Configure each operator client to trust the certificates for these endpoints. For command-line access, a PEM file containing both public certificates can be passed to `curl --cacert`. For browser access, use the site's supported browser trust policy. Record the expiry and distribute replacement trust before rotating either certificate.

### Install the manual certificate pair

Use this step for CA-issued and self-signed certificates on a **new installation**. Keep the same root Bash session and `work` directory used above. Check the certificate dates, server names and key pair before copying. For HA also run `openssl x509 -in "$work/server.crt" -noout -checkhost telemetry.example.com` and confirm the service name matches. If the certificate files already exist, use the [runtime rotation procedure](Runtime.md#verify-browser-certificate-renewal) for the active certificate method.

```bash
(
  set -euo pipefail
  tls=site/grafana
  openssl x509 -in "$work/server.crt" -noout -dates -ext subjectAltName -checkend 0
  openssl x509 -in "$work/server.crt" -noout -checkhost "$node"
  openssl x509 -in "$work/server.crt" -pubkey -noout > "$work/cert-public.pem"
  openssl pkey -in "$work/server.key" -pubout > "$work/key-public.pem"
  cmp "$work/cert-public.pem" "$work/key-public.pem"
  install -m 0600 "$work/server.key" "$tls/server.key"
  install -m 0644 "$work/server.crt" "$tls/server.crt"
  setfacl -m u:472:rx "$tls"
  setfacl -m u:472:r "$tls/server.key" "$tls/server.crt"
)
```

After the services start, test both URLs from an operator workstation. Use each node name for its guide and the floating name for HA Grafana. For a CA already trusted on the workstation, use the commands as shown. For a private CA or self-signed certificate, add `--cacert /path/to/trusted-browser-certs.pem` to each command with the appropriate public trust bundle. Confirm both requests succeed and open both URLs in the operator's browser.

```bash
curl --fail --silent --show-error --output /dev/null https://vm1.example.com:8444/
curl --fail --silent --show-error --output /dev/null https://telemetry.example.com:3000/api/health
```

## 5. Configure discovery for each workspace

### Multiple source workspaces

```bash
test -f site/workspaces.json || install -m 0600 config/production/workspaces.example.json site/workspaces.json
nano site/workspaces.json
```

Keep only entries for sources you own. Use identical workspace IDs and ordering on both VMs. Use the following configuration for a single workspace whose issuer supports OAuth client credentials. Replace the reserved example hosts with the URLs supplied for your deployment.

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

### Receive syslog from discovered APs

Enable Loki ingestion and queries as described in step 3. Add `"syslog_tls_port": 6514` to the existing workspace entry in `site/workspaces.json` on both VMs. Each enabled workspace needs its own available host TCP port. The listener runs only on the active collector. To also accept legacy UDP, set `syslog_udp_port` separately (for example 5514). Omitting a setting disables that transport.

1. On each VM, obtain a PEM server certificate chain and matching unencrypted key for the **DNS name configured on the APs**. For HA include the floating service DNS name on both nodes' certificates. For manual promotion provision the names used after promotion. Install these files into the workspace capture directory, replacing these example paths and workspace ID.

   ```bash
   cap=site/workspaces/YOUR_WORKSPACE/capture
   install -m 0644 /secure/staging/server-chain.pem "$cap/syslog.crt"
   install -m 0600 /secure/staging/server-key.pem "$cap/syslog.key"
   setfacl -m u:10001:rx "$cap"
   setfacl -m u:10001:r "$cap/syslog.crt" "$cap/syslog.key"
   ```

2. Install the issuing CA on the AP and enable certificate and hostname verification. For **mutual TLS**, provision each AP with its client certificate and key, and install the trusted client CA bundle as `$cap/syslog-client-ca.crt` with read permission for UID 10001. Presence of this file makes client certificates mandatory for that workspace. With server authentication alone, discovery and the network source address identify the AP.
3. Configure the AP to send **syslog over TLS/TCP** to the chosen DNS name and workspace port. Use RFC 5425 octet-counted framing and TLS 1.2 or later. Allow traffic only from the workspace's AP management network. Preserve direct source IPv4 addresses across the network. Shared NAT and syslog relays cannot identify individual APs reliably. UDP traffic uses its own ingress rule and does not authenticate or encrypt messages. [RFC 5425](https://www.rfc-editor.org/rfc/rfc5425)
4. Render and deploy using step 6A or 6B. Existing installations should follow [Upgrade an Installed System](admin-guide/docs/upgrades.md) to build the new collector and apply the port mapping. After rotating any syslog certificate, key or client CA, restart the collector using the deployment's service-control procedure. The browser certificate publisher manages Grafana and the guide separately.

The collector admits a message only if its network source IPv4 address matches exactly one AP in that workspace's latest complete REST inventory. It learns addresses from the REST AP record or a recent APInfo report for a rostered AP. After upgrading, allow the next successful inventory poll or an eligible APInfo report to populate address mappings. Payload hostnames and serial numbers cannot register devices. Accepted messages are buffered in the workspace outbox and sent to Loki. In Grafana, open **Schools → AP name → Logs → AP syslog** to verify a message from a discovered AP. [Runtime checks](Runtime.md#verify-ap-syslog)

## Shared database installation

Use this alternative for two Ubuntu production VMs with one VictoriaMetrics database. Complete the host, DNS, private PKI, credentials and workspace preparation in steps 1–5. Skip local data directory creation, the replica overlay, per-node storage startup and the resource registration in 6A/6B. Use the cluster preparation portion of 6A through the supervised fencing tests. Install the same checkout at `/opt/cxop` on both hosts. The VirtualBox portal and emulator keep their existing layouts.

### Size and identify the volumes

Budget **120 TB usable** after array overhead for 5 TB/month and 365 days with no compression credit. These decimal allocations are planning targets, separate from backups, OS, SBD and external Loki.

| Filesystem | Usable size | Purpose |
|---|---:|---|
| `/srv/cxop-data` | 100 TB | One 60 TB history, 5 TB partition overlap, 6 TB indexes, 5 TB temporary activity and 24 TB headroom |
| `/srv/cxop-queue` | 2 TB | Workspace SQLite outboxes, including inventory and journals |
| `/srv/cxop-ha` | 1 TB | Grafana and shared backup status |
| Unallocated | 17 TB | Expansion after the load test |

Present three distinct ext4 filesystems through redundant iSCSI paths to both nodes. Verify 64-bit ext4 support at this size, multipath WWIDs, unique filesystem UUIDs and usable capacity with `multipath -ll`, `lsblk -f` and `df -B1`. Configure persistent sessions before cluster startup. Exclude all three filesystems from boot automount. Use separate SBD devices and tested fencing on both hosts. Never mount the same filesystem on two nodes. If migrating, first follow the cutover instructions below.

On each node create **empty** mount points with `install -d /srv/cxop-data /srv/cxop-queue /srv/cxop-ha`. During commissioning mount the three verified devices exclusively on one isolated node with the group stopped. Check each with `findmnt --mountpoint` before creating subdirectories. Run as root with standard Docker UID mapping.

```bash
install -d -m 0700 /srv/cxop-data/storage
install -d -m 0755 /srv/cxop-ha/status
install -d -m 0700 -o 472 -g 472 /srv/cxop-ha/grafana
read -rp 'Workspace ID: ' ws
install -d -m 0700 -o 10001 -g 10001 "/srv/cxop-queue/workspaces/$ws/outbox"
```

Repeat the last two commands per production workspace. Unmount all three before Pacemaker takes ownership. In the private `.env` on both hosts set the following values, retain both physical host names and leave `COMPOSE_PROFILES` unset. The gateway certificate on each host must cover the floating DNS name. Verify the containers can reach it on 8443.

```dotenv
COMPOSE_FILE=compose.yaml:.workspace-build/compose.json
ROLE=standby
BIND_IP=0.0.0.0
DATA=/srv/cxop-data
VM_RETENTION_PERIOD=365d
BACKUP_DIR=/srv/cxop-backup/vmbackup
BACKUP_SHARED_MODE=native-ab
BACKUP_FS_UUID=00000000-0000-4000-8000-000000000004
BACKUP_S3_URI=
```

Create identical `site/shared-storage.json` files. Replace the example filesystem UUIDs and workspace IDs. Use positive integer weights proportional to measured peak queued bytes per second. Omit `queue_weights` to split equally. If present it must cover every production workspace exactly once.

```json
{
  "volumes": {
    "database": "00000000-0000-4000-8000-000000000001",
    "queue": "00000000-0000-4000-8000-000000000002",
    "state": "00000000-0000-4000-8000-000000000003"
  },
  "queue_weights": {"workspace-a": 3, "workspace-b": 1}
}
```

The renderer divides 1,000,000,000,000 bytes across collectors, with at least 1 GiB each. This example sets limits of 750 GB and 250 GB. Each collector checks the same 100 GB free-space floor on the queue filesystem. These values override the legacy `OUTBOX_BYTES` and `RESERVE_BYTES` settings. Allow space for inventory, other queued records, SQLite overhead and filesystem reserves. Check existing file sizes before reducing any workspace limit.

### Prepare both nodes

Use this renderer command **every time** a workspace or volume changes. Stop the group before replacing live overlays. The current OCF agent imports `/opt/cxop/deploy/shared.py`. Keep the checkout root-owned. Install the backup unit even when its timer is disabled so the database stop action can cancel an in-flight job.

```bash
cd /opt/cxop
.venv/bin/python tools/workspaces.py site/workspaces.json --ha-service-host "${SERVICE_DNS:?}" --shared-storage site/shared-storage.json
chmod 0644 .workspace-build/{inventory.json,scrape.yml,haproxy.cfg,pipeline.yaml}
install -D -m 0755 deploy/ha/stack /usr/lib/ocf/resource.d/cxop/stack
install -m 0644 deploy/cxop-backup.{service,timer} /etc/systemd/system/
install -m 0644 deploy/ha/cxop-backup-owner.service /etc/systemd/system/
install -D -m 0644 deploy/ha/backup-retry.conf /etc/systemd/system/cxop-backup.service.d/retry.conf
systemctl daemon-reload
systemctl disable --now cxop-backup.timer
docker compose --profile ha-active config -q
docker compose --profile ha-active build
docker compose pull storage gateway grafana
docker compose up -d admin-guide
/usr/lib/ocf/resource.d/cxop/stack validate-all
OCF_RESKEY_component=database /usr/lib/ocf/resource.d/cxop/stack validate-all
```

### Register the shared group

On one node with tested fencing, use a new cluster configuration with no old CXOP resources. Set `STATE_DEVICE`, `QUEUE_DEVICE` and `DB_DEVICE` to stable multipath block device paths matching the UUIDs. Set `SERVICE_IP` and `CIDR` as in 6A. Review the staged configuration before publishing.

```bash
cib="$(mktemp -d)/cxop.xml"
pcs cluster cib "$cib"
pcs -f "$cib" resource create cxop-fs ocf:heartbeat:Filesystem device="${STATE_DEVICE:?}" directory=/srv/cxop-ha fstype=ext4 op monitor interval=20s
pcs -f "$cib" resource create cxop-queue-fs ocf:heartbeat:Filesystem device="${QUEUE_DEVICE:?}" directory=/srv/cxop-queue fstype=ext4 op monitor interval=20s
pcs -f "$cib" resource create cxop-ip ocf:heartbeat:IPaddr2 ip="${SERVICE_IP:?}" cidr_netmask="${CIDR:?}" op monitor interval=10s
pcs -f "$cib" resource create cxop-app ocf:cxop:stack component=active op start timeout=240s op stop timeout=180s on-fail=fence op monitor interval=15s timeout=30s
pcs -f "$cib" resource create cxop-db-fs ocf:heartbeat:Filesystem device="${DB_DEVICE:?}" directory=/srv/cxop-data fstype=ext4 op monitor interval=20s
pcs -f "$cib" resource create cxop-db ocf:cxop:stack component=database op start timeout=900s op stop timeout=240s on-fail=fence op monitor interval=15s timeout=30s
pcs -f "$cib" resource group add cxop-service cxop-fs cxop-queue-fs cxop-ip cxop-app cxop-db-fs cxop-db
pcs -f "$cib" resource config
pcs cluster cib-push "$cib" --config
pcs status --full
```

The collector, gateway and Grafana start before the database. The collector can queue while the last group member restarts locally. A group move or fencing can still interrupt capture. Verify [shared database operations](Runtime.md#shared-database-operations) before enabling real traffic. For step 8 rerender with **both** flags above and manage services only through Pacemaker. Replace step 9 with [shared database backups](Backup.md#shared-database-backups).

### Attach one shared backup LUN

Use a protected, separate iSCSI filesystem visible to both hosts. Replace the example `BACKUP_FS_UUID` on both hosts with its lowercase filesystem UUID. Set `BACKUP_DEVICE` to its persistent multipath device path. Keep S3 empty. Exclude this filesystem from automount and create the empty mount point with `install -d /srv/cxop-backup` on each host. The owner creates `vmbackup/` after checking the mount. Never mount ext4 concurrently.

When upgrading, wait for active jobs to finish, install the units above and disable standalone scheduling on both hosts. Preserve older per-host ZIPs independently. The first run creates a fresh full. The shared mode uses a fixed 30-day cycle regardless of `BACKUP_RETENTION_DAYS`. Only install the retry drop-in for this mode.

Set `BACKUP_SHARED_MODE=native-ab` on both nodes and run `docker compose --profile maintenance pull backup` from `/opt/cxop` on each. An unset mode also selects native rotation for shared installations. To keep date-addressable chains set `BACKUP_SHARED_MODE=chain` before upgrading. Native rotation retains only the latest verified point. Budget extra space for existing `chains/` until you have restored and tested the new full and archived older history separately.

Plan for **200 TB usable** on the backup SAN assuming two 75 TB images during rollover, 10 TB working space and 40 TB reserve. Confirm actual sizes including application state, filesystem overhead and growth. Keep both slots on one filesystem supporting hard links. Benchmark full transfer and daily verification on the 10 Gb/s path using the [native rotation procedure](Backup.md#native-ab-rotation).

After the database group is healthy, run once on one node. The backup group follows the database. Its owner unit starts the timer after mount and stops the timer and job before unmount. Keep the owner unit under Pacemaker control.

```bash
cib="$(mktemp -d)/backup.xml"
pcs cluster cib "$cib"
pcs -f "$cib" resource create cxop-backup-fs ocf:heartbeat:Filesystem device="${BACKUP_DEVICE:?}" directory=/srv/cxop-backup fstype=ext4 op monitor interval=20s
pcs -f "$cib" resource create cxop-backup-owner systemd:cxop-backup-owner op stop timeout=210s on-fail=fence op monitor interval=30s
pcs -f "$cib" resource group add cxop-backups cxop-backup-fs cxop-backup-owner
pcs -f "$cib" constraint colocation add cxop-backups with cxop-db INFINITY influence=false
pcs -f "$cib" constraint order start cxop-db then start cxop-backups
pcs -f "$cib" resource config
pcs cluster cib-push "$cib" --config
pcs status --full
```

Verify `findmnt --mountpoint /srv/cxop-backup -o TARGET,SOURCE,UUID` and `systemctl is-active cxop-backup.timer` on the owner only. Test a supervised move and confirm the new host sees the same `native/CURRENT` generation. Check the first full and next incremental and perform a [restore drill](Backup.md#restore-the-latest-native-backup).

### Migrate an existing pair

1. Schedule downtime. Preserve verified recovery points, old configuration and the cluster CIB. Quiesce input, wait for both destinations to drain on every workspace and verify which replica has complete history. Resolve divergent histories before proceeding. This procedure does not merge databases.
2. Stop timers and active backups, disable the old service group and stop the old Compose services on both nodes using the old overlay. Verify no writers remain. Retire the old CXOP resources before registering the new group. Preserve all old volumes for rollback.
3. Restore the selected consistent database into the new `/srv/cxop-data/storage` on the isolated commissioning host. Preserve Grafana data and ownership. For each stopped outbox, set `OLD_OUTBOX` to the original SQLite file and `ws` to the matching workspace. Run `.venv/bin/python tools/convert_outbox.py "$OLD_OUTBOX" "/srv/cxop-queue/workspaces/$ws/outbox/outbox.sqlite"` then `chown 10001:10001 "/srv/cxop-queue/workspaces/$ws/outbox/outbox.sqlite"`. The tool copies the database, preserves inventory and changes drained delivery cursors to `shared`. It refuses pending telemetry and existing destinations.
4. Unmount the prepared volumes and follow the shared setup above. For rollback, stop the new group and verify exclusive release. Preserve new telemetry and queues for reconciliation before restoring the old checkout, agent, overlay, volumes and cluster configuration. Never run both deployments against the source at once.

## 6A. Deploy the automatic two-node cluster

### Prepare the cluster

For a migration schedule a maintenance window. Demote all old collectors, drain their queues on **both** nodes, stop the old Grafana and all collector containers on both nodes, and verify Docker will not restart an old active container. Back up both nodes' local state before cutover.

On Ubuntu install the cluster packages on both hosts. Use the unique node names reported by `uname -n` in Corosync and SBD. Set a private `hacluster` password on both nodes for initial pcs administration.

```bash
apt-get install -y pacemaker corosync pcs resource-agents-base resource-agents-extra sbd fence-agents-sbd
systemctl enable --now pcsd
passwd hacluster
```

Have the storage administrator initialize the **dedicated empty fencing device** with the distribution's SBD procedure, allocate a slot for each node, and configure the same device(s), watchdog device and measured timeouts on both hosts in `/etc/default/sbd`. Initialize fencing metadata once only. Never initialize SBD on the application data device. Enable the SBD service before starting Pacemaker and verify watchdog operation and slot names on both hosts. Use disk-based fencing; allow at least twice SBD's message-wait time for the Pacemaker fencing timeout and account for measured delays. [SBD device and watchdog configuration](https://manpages.ubuntu.com/manpages/noble/en/man8/sbd.8.html) · [fence_sbd parameters](https://manpages.ubuntu.com/manpages/noble/en/man8/fence_sbd.8.html)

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

**Already commissioned with Getting Started:** Keep the existing cluster, fence resource and SBD metadata. Verify both nodes are online and run the following in the root Bash sessions used for application setup. Enter values from the commissioning record, including the **application** disk ID for `DATA_DEVICE`.

```bash
pcs status --full
read -rp 'VM1 cluster node name: ' NODE1
read -rp 'Floating service DNS name: ' SERVICE_DNS
read -rp 'Reserved floating IPv4 address: ' SERVICE_IP
read -rp 'IPv4 prefix length: ' CIDR
read -rp 'Prepared shared ext4 application device: ' DATA_DEVICE
```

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

The production target is **Aruba Central On-Premises 3.0.4.4 AP Monitoring v1**. The repository includes a supplied AP **v1alpha1** payload and an emulator envelope. To commission AP v1, obtain the matching envelope, payload schemas and imports, exact subscription paths and event types, authorized credentials, and a sanitized frame with expected field values from the installation. REST-backed operation can continue while you obtain these.

### Prepare the Aruba workspace

1. In HPE GreenLake Account Home, select the intended workspace. Under **Manage Workspace / Personal API clients**, create or obtain a client authorized for the workspace APIs. Record the client ID, secret, issuer's token endpoint and accepted client authentication method. Install the credentials in the workspace capture directory as shown in step 5. [HPE API Gateway](https://arubanetworking.hpe.com/techdocs/central-on-premises/olh/304x/GUID-D8D52C6E-66FF-44FD-880A-92B1138C243A.html)
2. Verify the required Advanced subscriptions for the managed devices and allow time for entitlement changes. Use the source workspace's WSS service address. HPE documents workspace-level streaming over WSS and the subscription requirements. [HPE Streaming API](https://arubanetworking.hpe.com/techdocs/central-on-premises/olh/304x/GUID-9E71CED8-87AF-4BD2-AB91-E76FADDF10DB.html)
3. Obtain the authorized AP Monitoring subscription path, exact CloudEvent types, envelope and payload schemas for **your appliance release**. Record a known AP identifier, field, units and timestamp for acceptance. On both VMs, use the WSS service origin for `stream_base_url` in `site/workspaces.json`. Keep the per-stream path, event list and API version in the workspace's `capture.json`. The shipped placeholder path and empty event list must be replaced before activation.

### Install and verify the capture configuration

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

For a local workstation without production TLS files, use Docker Compose 2.24.4 or newer and the loopback-only overlay. Run `docker compose -f compose.yaml -f compose.docs-local.yaml up -d --build --no-deps admin-guide`, then open **http://127.0.0.1:8444/**. To retain this mode for subsequent Compose commands, append `compose.docs-local.yaml` to the workstation's existing `COMPOSE_FILE` list in its private `.env` (semicolon separator on Windows, colon on Linux). The overlay only changes the guide service.

For new installations, read **Prerequisites** before following the VM build in **Getting Started**. During handover, open **Component References / Installed procedures**, **Production Release Notes** and **Change Log** in the installed guide. Verify the expected release and latest dated entries. The image includes the project README, deployment, runtime, backup, two-VM operations and HA manuals, plus the Markdown in `release-note/` and the daily files in `changelog/`.

At handover, provide the release-matched [runtime procedures](Runtime.md) and record the designated operator for failover, backup monitoring and recovery.

During dashboard acceptance, open **How to Use the System → Use Grafana** in the Administrator Guide. Follow a school inventory entry to the AP dashboard and verify the same workspace, AP and time range before checking a reported measurement.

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

## VirtualBox laptop appliance

Use the unsigned Ubuntu Minimal 24.04 amd64 OVA with the Windows deployment profile. The lab runs the collector, emulator, Grafana and first metrics replica on VM1 and the second metrics replica on VM2. The Windows laptop profile uses one virtual CPU per guest. Allow 4 GiB RAM for VM1, 1.25 GiB for VM2 and a dynamically allocated 20 GiB disk per guest. Connect Windows to a trusted Wi-Fi LAN that allows bridged clients to obtain DHCP leases and communicate with the laptop.

Double-click **Deploy CXOP Pair.cmd** beside the OVA to start both guests and print their management URLs. For a different interface or VM name prefix, use the PowerShell equivalent from the project root. Both guests receive fresh MAC addresses. Adapter 1 bridges to Wi-Fi and adapter 2 connects only to the pair's private VirtualBox network.

```powershell
.\deploy\virtualbox\deploy-pair.ps1 -Image .\artifacts\virtualbox\CXOP-Laptop-unsigned.ova -Interface 'Wi-Fi'
```

Open the two HTTPS URLs printed by the deployment profile. Each appliance generates its own self-signed certificate. Sign in with the supplied lab portal administrator credentials. On VM2 select **VM2 · Metrics replica**, enter the initial Grafana credential requested by the wizard and commission the node. On VM1 select **VM1 · Collector and Grafana**, choose compatible private addresses and retention, and set the Grafana administrator password. Import the bundled workspace or upload the provided emulator manifest on VM1. Choose **Open Schools in Grafana**, log in with the Grafana credential, and choose an emulator school.

To build a fresh unsigned image, use Windows PowerShell, VirtualBox, Node/npm, Docker Desktop with Ubuntu WSL integration, and Ubuntu WSL with qemu-img, gdisk, cloud-guest-utils, the Ubuntu cloud image signing keyring, and ext4 tools. Make the image versions from compose.emulator.yaml available to the WSL Docker daemon. Run `.\deploy\virtualbox\build.ps1` from the project root. The builder verifies Ubuntu's signed checksum, stages application files and cached containers, and creates the OVA and SHA-256 file under artifacts/virtualbox. Use a fresh output directory for a subsequent build.

### Install build 10 and subsequent portal updates

Build with Windows PowerShell from the repository root using a fresh destination, for example `.\deploy\virtualbox\build.ps1 -OutputDirectory .\artifacts\virtualbox\1.0.0-build-10`. The builder also requires WSL dpkg-deb and genisoimage. It produces the OVA, its deployment launcher and the **CXOP-portal-1.0.0-build-10.iso** optical disc.

For a fresh pair, deploy the OVA, then open **System Settings** on VM2 and VM1. Check **Software Update** on each guest for the installed version. For a configured build 06 pair, preserve both guests before upgrading. An administrator with guest root access can attach the trusted disc, mount it read-only and run the following on each guest. This installs only the management application. The appliance service restarts and retains its existing settings and credentials.

```bash
mkdir -p /mnt/cxop-release
mount -t iso9660 -o ro,nodev,nosuid,noexec /dev/sr0 /mnt/cxop-release
dpkg --install /mnt/cxop-release/portal.deb
umount /mnt/cxop-release
```

If build 06 has no guest administrative login, deploy the build 08 OVA as a separate pair with a distinct VM name prefix and commission it before retiring the old pair. A newly commissioned pair starts a fresh telemetry history. From build 07 onward, attach the new ISO through VirtualBox **Devices → Optical Drives**. Add an optical drive under Storage with the guest powered off if necessary. Open **Software Update**, check the package, verify its SHA-256 against the portal.deb entry in the trusted release checksum file, and install. Refresh after restart and check the installed build on both nodes.

### Configure live and emulator workspaces

Sign into VM1, commission it under **System Settings**, then open **Workspace Configuration**. Create a live workspace with its HTTPS inventory URL and bearer token, or supply an OAuth issuer, client ID and client secret. Supply the PEM CA chain when private trust is required. Start with streaming disabled to validate inventory independently. For WSS, install the approved production capture.json and plugins/v3044 directory under `/var/lib/cxop/stream-profiles/<workspace-id>/` with read access for UID 10001. The existing production decoder preparation procedure applies. Then enable streaming and set the verified WSS base URL.

Import the same JSON manifest objects used by the production workspace configuration, or use the bundled emulator manifest. Enter live credentials separately for each imported ID. The appliance keeps them in private node-local files. Use the inventory connection test to verify the HTTPS request before applying. The laptop profile uses its internal replication gateway and keeps the VM1 collector role fixed.


### Select the first-boot deployment mode

Open **System Settings** on the uncommissioned appliance and select a deployment mode. For a single VM, launch **Deploy CXOP Standalone.cmd** beside the OVA. It imports one guest with a Wi-Fi bridge. Select **Standalone**, enter local retention and the Grafana password, then configure a workspace. This mode uses one local metrics store and one delivery cursor.

#### Build 15 Pacemaker HA with shared iSCSI

Use two independently imported, uncommissioned Build 15 guests. Allocate at least 4 GiB RAM per VM and reliable bridged networking. Reserve a floating IPv4 address and a DNS record pointing to it. Give each node a unique short hostname and a stable address reachable by pcsd and Corosync. Configure the heartbeat addresses on the hosts before setup or use the reserved management addresses. Keep management, cluster and storage traffic on trusted networks. Allow TCP 9443 to the node portals, TCP 2224 between nodes, Corosync UDP traffic, TCP 3260 to storage and the configured Grafana HTTPS port to the VIP. Both guests need Ubuntu package access.

Provide a dedicated iSCSI target with initiator ACLs on one IPv4 portal. Expose the same two distinct whole LUNs with identical stable SCSI IDs on both nodes. Supply a new empty ext4 filesystem and a separate initialized SBD disk with both node slots. Use the fencing preparation and watchdog tests in section 6A. Both guests need tested watchdog devices that can reset an unresponsive VM. Standard VirtualBox guests may lack them. Provision a supported platform before commissioning. Never mount either LUN through fstab, attach a movable VDI, or disable fencing. This wizard supports single-path TCP 3260 and target ACLs. It does not provision CHAP or multipath.

1. Boot Active, open its HTTPS portal on port 9443 and choose **High availability** then **Active / Standby (Pacemaker and shared iSCSI)** and **Active**. Enter the node names, target IPv4 and IQN, persistent data and SBD paths under `/dev/disk/by-id/scsi-*`, tested watchdog and timeout, retention, addressing, Grafana and local portal credentials. Apply and sign in again. Confirm any static management change.
2. Choose **Install cluster and iSCSI tools**. Authorize the displayed initiator IQN on storage. Enter a shared pcsd hacluster password and select **Connect LUNs and prepare node**. The portal configures automatic login and checks the target paths, filesystem and SBD slots. It never formats storage.
3. On the initial Active only, choose **Start application with Pacemaker**. The one-member cluster has no redundancy yet. Wait for the service owner to appear. Add workspaces and site IDs, then open Schools at the floating DNS name. Install approved live stream profiles under `/srv/cxop-ha/appliance/stream-profiles/<workspace-id>/` on the owner. Trust the node certificates through your approved process before use.
4. Boot Standby and repeat setup with **Standby**, its own network and portal credentials, the same shared settings, a local tested watchdog and the same pcsd password. Authorize its distinct initiator. Keep both VMs running. After preparation copy its profile code into **Join prepared Standby** on Active and enter the Standby watchdog path and pcsd password. The existing member performs the authenticated pcs join.
5. Confirm both nodes are eligible. Complete the [Build 15 takeover checks](Runtime.md#verify-build-15-iscsi-takeover) before production use. Existing Build 14 appliances keep their original mode. A portal update alone does not migrate or convert their storage.

#### Build 14 legacy planned failover

The following disk-transfer procedure applies only to Build 14. Use the Build 15 procedure for new shared iSCSI installations. Use separate management addresses and a single trusted, movable virtual disk with one empty ext4 filesystem. Record its filesystem UUID with `lsblk -f` on the provisioning host. The portal never formats disks. Enforce exclusive attachment in the hypervisor. Do not use multiattach, disk clones, snapshots that roll back ownership, or an automatic mount. This profile involves downtime and requires a working owner for release. Choose automatic HA below for unattended takeover.

1. Attach the data disk to Active only. Boot that VM and open `https://<active-management-ip>:9443/` from the console announcement. On a fresh image sign in with the initial portal credentials supplied for the appliance on a restricted network.
2. Select **High availability** then **Active / Standby (planned failover)** and **Active**. Enter the ext4 UUID, retention, management settings, Grafana HTTPS port and password, and a new portal password. Review carefully before applying. Sign in again and confirm any static address within two minutes.
3. In **System Settings**, confirm exclusive attachment and choose **Start application**. This mounts the disk at `/srv/cxop-transfer`, starts storage and Grafana, then checks Grafana database health.
4. Open **Workspace Configuration** and add an emulator workspace with a school count, or a live workspace with inventory URL, credentials and optional comma-separated site IDs. Blank selects all sites. For live streaming install the approved capture and decoder under `/srv/cxop-transfer/stream-profiles/<workspace-id>/` on the mounted disk. Test the live connection, save and select **Open Schools in Grafana**. Verify a workspace, school and current data.
5. Boot the second VM without the data disk. Repeat firstboot with **Standby**, its own management and portal settings, and the same filesystem UUID, retention, Grafana port and initial Grafana password. Leave the application stopped until the [planned failover test](Runtime.md#test-planned-appliance-failover).

#### Automatic failover

For **High availability (automatic)**, prepare two distinct nodes, resolvable names, a reserved service IP and DNS record, a shared ext4 application disk, an initialized separate SBD disk with slots for both nodes, and tested hardware watchdogs. The Windows pair launcher provides the guests and networking. Attach the shared devices separately. Prepare the production private site files and shared Grafana and outbox directories following section 6A. The laptop emulator workspace format is for standalone, planned failover and fixed-role operation.

Run **Prepare automatic HA on this node** on each host. The wizard installs cluster packages from Ubuntu and enables pcsd. Supply the tested watchdog path and the hacluster password on each node, then validate the devices and prepare the base services. On the preferred node create the cluster, or continue with the existing matching cluster. Configure SBD fencing, perform the supervised two-way fencing tests from section 6A, then register the failover group. Verify successful ownership using **Read cluster status** and the floating address.

**Replicated laptop pair (fixed roles)** preserves the build 08 workflow for the emulator and dual writes. Existing installations retain their commissioned topology.

### First-boot stepper

Open System Settings and complete Deployment mode, Network addresses, Grafana and Portal administrator password. Enter and confirm the password for this node’s admin account, review the settings, then apply. Sign in again with the new portal password. DHCP is the default on the bridged management interface. For static addressing, reconnect at the new address and confirm within two minutes. An automatic HA installation continues with the cluster preparation stages on each host. Use matching Grafana settings on both HA nodes. Grafana uses port 3000 by default. For a custom port, allow it on the management network and update any VirtualBox NAT forwarding rule for a localhost preview.

The package installs the backup service and timer. Enable daily execution under Backup and Restore after commissioning. The OVA preloads the pinned victoriametrics/vmbackup image and AWS SDK. An optical upgrade downloads missing backup dependencies on first use. Enabling S3 requires the AWS SDK and either an IAM role or credentials authorized for the selected bucket and prefix.

On a fresh node the portal shows only System Settings and Documentation. Complete the first-boot wizard to open the runtime menus. For automatic HA, complete the preferred node through group registration and the second node through node preparation.

For the build 13 VirtualBox acceptance run, VM2 and VM1 were imported from the build 10 OVA and each received the build 13 portal update before commissioning. Both obtained DHCP addresses on the Windows Wi-Fi bridge. Choose the replicated laptop pair and commission VM2 first to reproduce this test.

For a fresh build 13 deployment, open `artifacts/virtualbox/1.0.0-build-13/` and double-click **Deploy CXOP Pair.cmd** or **Deploy CXOP Standalone.cmd**. Keep the launchers, PowerShell scripts and `CXOP-Laptop-unsigned.ova` together. The OVA includes build 13. The separate ISO upgrades an existing appliance.

## Offline handover documents

The checkout includes an offline administrator manual at `output/pdf/Administrator-Guide.pdf` and a software requirements specification at `Software-Requirements-Specification.md`. Include both when handing over an installation.

### Show a live workspace beside the workstation emulator

Use a separate collector for the live workspace, with its own capture directory, workspace ID and writable outbox. The live and emulator collectors can share the workstation gateway and storage replicas. Configure both replicas to scrape each collector's inventory exporter on port 9108 with its matching workspace label. Keep OAuth files and the workspace-specific decoder in the private site directory. For New Central AP device statistics, match the protobuf Any type advertised by the workspace as well as the event type and API version.

The commissioned workstation stores its additional service and scrape mounts in `site/compose.live.json`. From the repository root, build its collector with `docker build -t cxop-live-local:local .`, then start the combined stack with `docker compose -f compose.emulator.yaml -f site/compose.live.json up -d`. On a fresh outbox volume, first run `docker compose -f compose.emulator.yaml -f site/compose.live.json run --rm --no-deps --user 0 collector-central-a chown 10001:10001 /data`. See [runtime verification](Runtime.md#verify-live-workstation-ap-statistics).

The workstation live profile subscribes to AP device statistics and the v1 alerts endpoint at `/network-notifications/v1/alert-events`. Use the alert event type `com.hpe.greenlake.network-notifications.v1.alerts` with its matching decoder. The private overlay includes `live-alert-sink`, a TLS proxy to local Loki. Its private PEM is under `site/live-alert-sink/`; install its public certificate as `loki-ca.crt` in the workspace capture directory, readable by UID 10001. Renew the certificate and recreate the proxy before expiry.

### Build 14 appliance candidate

Use the unsigned OVA from the build 14 output directory for both new appliances. Compare its SHA-256 hash with the adjacent checksum file before importing. Keep the optical drive and add a free SATA port for the separate application disk.

The guide image excludes local dependency and build directories. The appliance refreshes its metrics gateway automatically when workspace changes recreate storage.
