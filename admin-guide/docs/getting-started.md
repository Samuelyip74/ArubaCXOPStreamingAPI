---
title: Getting Started
---

Use this procedure on **two new Ubuntu Server 24.04 LTS VMs before cloning the repository**. At completion, both VMs have persistent network identities, mounted local storage, Docker and the required host tools. For automatic HA, both nodes also belong to a quorate Pacemaker cluster with tested fencing. The application filesystem resource, floating IP resource and application containers are registered later, during Installation.

For manual promotion, complete steps 1–5 and the final readiness checks. For an existing cluster or migration, inventory its resources and follow the [deployment procedure](runbooks/Deploy.md#6a-deploy-the-automatic-two-node-cluster) before changing membership or storage.

## 1. Allocate addresses, names and devices

Record the site-approved values before creating the guests. The examples below use a single IPv4 subnet; replace every example address and DNS suffix with the assigned value.

| Setting | VM1 example | VM2 example |
|---|---|---|
| Guest hostname / cluster node name | `vm1` | `vm2` |
| Physical-node DNS record | `vm1.example.invalid` → `192.0.2.11` | `vm2.example.invalid` → `192.0.2.12` |
| Node address and prefix | `192.0.2.11/24` | `192.0.2.12/24` |
| Gateway and DNS resolver | `192.0.2.1`, `192.0.2.53` | Same, for this subnet |
| Local application data | Independent disk mounted at `/srv/cxop-data` | Separate disk at the same path |
| HA service DNS and floating address | `telemetry.example.invalid` → `192.0.2.20` | Same service address; reserve once |

Reserve the floating address outside the DHCP pool. Publish both physical-node records and, for HA, the service record in site DNS. Leave the floating address unassigned until Pacemaker creates its IP resource during Installation. Record NTP servers, operator subnet, VM console access, backup destination and the [approved firewall rules](firewall-ports.md).

## 2. Create both guests and install Ubuntu

1. **In the hypervisor**, create two distinct Linux guests. Place them on separate physical failure domains where available. Attach a NIC to the approved port group or VLAN, an OS disk and the Ubuntu Server 24.04 LTS ISO to each guest. Give each guest its own MAC address. For HA, confirm that the network supports floating IPv4 ownership and gratuitous ARP.
2. Allocate resources for all workloads that can run on either node. Storage alone has a Compose limit of 4 CPUs and 8 GiB; each workspace collector has a limit of 2 CPUs and 1 GiB. Allow capacity for Grafana, the OS, backups and filesystem cache. Size data disks using the [two-VM capacity procedure](runbooks/deploy/RUNBOOK.md#operational-checks-and-capacity).
3. **On each console**, boot the installer, select the OS disk, set the unique hostname and create an administrative account. Enable OpenSSH and install the operator's SSH public key if remote administration is required. Attach the shared devices after OS installation so they cannot be selected as installation targets. [Ubuntu Server installation](https://ubuntu.com/server/docs/tutorial/basic-installation/)
4. Remove the ISO, boot from disk and sign in. Start a root Bash shell with `sudo -i`. Run `hostnamectl`, `ip -br link` and `lsblk -o NAME,SIZE,TYPE,FSTYPE,WWN,MOUNTPOINTS`. Verify the console matches the intended VM before applying its network settings.

## 3. Configure persistent networking on each VM

Perform address changes through the **hypervisor console**. Keep the console open while validating remote access.

1. Identify the actual NIC name with `ip -br link`. Inspect `netplan get` and `ls -l /etc/netplan/` to find the file that owns the interface. If the cloud platform manages network configuration, apply the settings through its persistent configuration mechanism.
2. Back up the existing configuration outside `/etc/netplan` using `cp -a /etc/netplan "/root/netplan-before-$(date +%Y%m%d-%H%M%S)"`. Edit the existing interface definition. The following is a complete single-interface **VM1** example; preserve any other interfaces or routes required by the site.

```yaml
network:
  version: 2
  renderer: networkd
  ethernets:
    ens160:
      dhcp4: false
      addresses: [192.0.2.11/24]
      routes:
        - to: default
          via: 192.0.2.1
      nameservers:
        addresses: [192.0.2.53]
        search: [example.invalid]
```

3. **On VM2**, use its detected NIC name and change `addresses` to `[192.0.2.12/24]`. Use the gateway and resolvers for its actual subnet. Set the edited YAML file's permissions to `0600`. Run `netplan generate`, then `netplan try --timeout 120`. Confirm the trial from the console after verifying the gateway route and reconnecting over SSH from the operator network. If it fails, restore the saved YAML before reboot. [Netplan static addressing and DNS](https://netplan.readthedocs.io/en/stable/examples/)
4. Set the guest hostname if necessary: `hostnamectl set-hostname vm1` on VM1 and `hostnamectl set-hostname vm2` on VM2, using the actual assigned names. Ensure both short node names and FQDNs resolve to the **physical node addresses on both guests**, including on the node itself. Correct any obsolete loopback mapping for the cluster hostname in `/etc/hosts`; retain the localhost entries. Container clients must also be able to resolve the FQDNs using DNS.
5. Enable the site's time synchronization service. On a standard Ubuntu guest using systemd time synchronization, run `timedatectl set-ntp true`. If the site supplies chrony, verify it with `chronyc tracking` and `chronyc sources -v`.

**Verification — both VMs.** Substitute the site names below. Confirm the node IP and default route, both peer addresses, the service DNS reservation for HA, and synchronized time. Compare `uname -n` with the node name allocated in step 1.

```bash
uname -n
ip -br -4 address
ip -4 route
resolvectl status
getent ahostsv4 vm1 vm2
getent ahostsv4 vm1.example.invalid vm2.example.invalid
getent ahostsv4 telemetry.example.invalid   # HA only
timedatectl status
```

## 4. Provision persistent storage

| Device | Attachment | Preparation and boot behavior |
|---|---|---|
| Local telemetry disk | One independent disk per VM | Mount persistently on its own host. This example uses `/srv/cxop-data`. |
| Backup disk, when supplied | One private destination per VM | Mount persistently outside live storage. Record its path for `BACKUP_DIR`. |
| HA application disk | Same block device visible to both VMs | Prepare ext4 once. Leave unmounted on both hosts with an empty `/srv/cxop-ha` mountpoint. Pacemaker will own it. |
| HA SBD device | Separate shared block device visible to both VMs | Reserve exclusively for SBD metadata. Leave it unformatted and unmounted. |

**Local disk — each VM.** Use `lsblk -f`, `ls -l /dev/disk/by-id/` and the hypervisor disk inventory to identify the intended device. For a **new, empty local volume**, create an ext4 filesystem with `mkfs.ext4 /dev/disk/by-id/<local-volume>` after verifying its identity. Formatting destroys existing data. For a prepared volume, inspect the existing filesystem with `blkid` and retain it.

Create the directory with `install -d /srv/cxop-data`. Obtain the filesystem UUID from `blkid`. Add one entry to `/etc/fstab` using the actual UUID and filesystem type:

```text
UUID=<local-ext4-uuid> /srv/cxop-data ext4 defaults 0 2
```

Run `findmnt --verify`, `systemctl daemon-reload`, `mount /srv/cxop-data` and `findmnt --mountpoint /srv/cxop-data`. Prepare and verify a separate backup mount similarly if planned. During Installation, set `DATA=/srv/cxop-data` and explicitly set `BACKUP_DIR` to the selected backup directory. Leave `/opt/cxop` available for Git checkout.

**Shared devices — HA only.** Confirm matching WWNs and persistent paths on both guests. On VM1 only, have the storage administrator prepare the dedicated blank application device with ext4 after confirming it is unmounted on both VMs. On both nodes, create the empty mountpoint with `install -d /srv/cxop-ha`. Keep both shared devices out of `/etc/fstab`. Confirm the SBD device and application device have different WWNs.

## 5. Install host tools and verify repository access

**Both VMs.** On fresh Ubuntu guests, install the host utilities and Docker Engine from the approved repository. The following commands use Docker's Ubuntu repository; substitute the organization's mirrors where required.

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
docker buildx version
docker info --format '{{.ServerVersion}}'
python3 --version
```

For hosts with an existing Docker installation, verify compatibility before replacing packages. Confirm Python is at least 3.12. Test the site's Git credential helper or SSH key without cloning:

```bash
read -rp 'Approved repository URL: ' REPO_URL
git ls-remote --exit-code "$REPO_URL" HEAD
```

Obtain the approved release tag or commit. Confirm access to the required package and image registries, Aruba API and issuer endpoints, and any enabled Loki and S3 endpoints. Arrange node TLS certificates, workspace credentials and backup credentials for Installation. Use the [firewall verification procedure](firewall-ports.md#verification) for the applicable paths. [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

## 6. Install the cluster software and prepare SBD

**Automatic HA only, both VMs.** Start with new guests outside any existing cluster. Attach the approved watchdog device to each guest and provide out-of-band console access for fencing tests. Use a watchdog that can reset an unresponsive guest. Install the packages and set the site's `hacluster` authentication password on both nodes:

```bash
apt-get install -y pacemaker corosync pcs resource-agents-base resource-agents-extra sbd fence-agents-sbd
systemctl enable --now pcsd
passwd hacluster
pcs --version
ls -l /dev/watchdog*
```

**VM1 only, fresh SBD device.** Record the exact node names returned by `uname -n`, the verified raw SBD device path, and the site-approved timeouts. Set the watchdog timeout from measured storage/path failover latency, and the message-wait timeout to at least twice the watchdog timeout. Allow at least twice the message-wait timeout for Pacemaker fencing, with additional time where measured delays require it. Initialization writes directly to the device. If the SBD device is already prepared, enter its actual timeout values below and inspect its header and slots; skip the create and allocate commands. [Ubuntu SBD administration](https://manpages.ubuntu.com/manpages/noble/man8/sbd.8.html)

```bash
read -rp 'VM1 node name: ' NODE1
read -rp 'VM2 node name: ' NODE2
read -rp 'Verified EMPTY SBD device under /dev/disk/by-id/: ' SBD_DEVICE
read -rp 'Approved watchdog timeout in seconds: ' WATCHDOG_SECONDS
read -rp 'Approved message-wait timeout in seconds: ' MSGWAIT_SECONDS
lsblk -o NAME,WWN,SIZE,FSTYPE,MOUNTPOINTS "${SBD_DEVICE:?}"
```

Compare the output against the fencing-device inventory. Once the storage administrator confirms the device identity, initialize **once, on VM1**, and allocate both node slots:

```bash
sbd -d "${SBD_DEVICE:?}" -1 "${WATCHDOG_SECONDS:?}" -4 "${MSGWAIT_SECONDS:?}" create
sbd -d "$SBD_DEVICE" allocate "${NODE1:?}"
sbd -d "$SBD_DEVICE" allocate "${NODE2:?}"
sbd -d "$SBD_DEVICE" dump
sbd -d "$SBD_DEVICE" list
```

**Both VMs.** Read the header and slot list from the same persistent SBD path. Confirm that both guests see the same timeouts and node names. Record each guest's actual watchdog path. Preserve these values in the deployment record; shell variables will be lost on reboot.

## 7. Create the cluster and commission fencing

**VM1 only.** Keep the application disk unmounted and the service IP unassigned. Use the node names, SBD path and watchdog timeout recorded above. This sequence assumes the watchdog has the same path on both nodes; `pcs stonith sbd enable` also supports per-node watchdog paths. Watchdog validation can reset a guest with a non-disarmable watchdog. Perform this step in the approved commissioning window with console access. [Ubuntu pcs and SBD commands](https://manpages.ubuntu.com/manpages/noble/man8/pcs.8.html)

```bash
read -rp 'Verified watchdog path on both hosts: ' WATCHDOG_DEVICE
read -rp 'Pacemaker fencing timeout including units: ' FENCE_TIMEOUT
pcs host auth "${NODE1:?}" "${NODE2:?}" -u hacluster
pcs cluster setup cxop "$NODE1" "$NODE2"
pcs stonith sbd enable device="${SBD_DEVICE:?}" watchdog="${WATCHDOG_DEVICE:?}" SBD_WATCHDOG_TIMEOUT="${WATCHDOG_SECONDS:?}"
pcs cluster start --all
pcs cluster enable --all
pcs property set stonith-enabled=true
pcs property set "stonith-timeout=${FENCE_TIMEOUT:?}"
pcs stonith create cxop-fence fence_sbd devices="$SBD_DEVICE" pcmk_host_list="$NODE1 $NODE2"
pcs status --full
pcs stonith sbd status --full
```

**Both VMs.** Run the following checks. Expect two online members, a connected peer link, quorum, active SBD and a configured fence resource. Resolve membership, watchdog or storage errors before continuing.

```bash
systemctl is-active pcsd corosync pacemaker sbd
corosync-quorumtool -s
corosync-cfgtool -s
pcs stonith config cxop-fence
```

**Fencing acceptance — one target at a time.** These commands intentionally reboot the named peer. From VM1, run `pcs stonith fence <VM2-node-name>`. Observe VM2 reboot at its console, then confirm its local data mount, network identity, SBD and cluster membership after it rejoins. From VM2, repeat against VM1 only after the cluster is healthy again. Check `pcs stonith history` and `pcs status --full`. Validate the agreed partition and fencing-delay policy in a supervised test. Keep STONITH enabled. Leave the application resource group for Installation.

## 8. Record readiness and hand off to Installation

| Check | Required result |
|---|---|
| Guest identity and network | Unique hostnames and physical IPs persist after reboot. SSH from the administration network works on each node. Peer DNS and NTP checks pass. |
| Local storage | `findmnt --mountpoint /srv/cxop-data` reports the expected local filesystem on each VM. The selected backup destination has sufficient capacity. |
| Software and checkout access | Docker is active; Compose, Buildx, Git and Python checks pass. Both hosts can read the approved repository. |
| HA only | Two cluster members are online and quorate; fencing succeeded in both directions. The service IP is reserved, and the shared application filesystem is prepared and unmounted. |
| Installation inputs | Record node names, physical addresses, service IP/prefix and DNS, mount paths, shared device IDs, timeouts, approved Git revision, certificate names and workspace credential references. |

Continue with [Installation, step 2: Clone the repository](runbooks/installation.md#2-clone-the-repository). Complete environment, TLS and workspace configuration on both VMs. For the commissioned HA pair, resume step 6A at **Prepare the application** using the recorded values. For manual promotion, follow step 6B.

If using Let's Encrypt, confirm that each VM can reach the ACME and DNS provider APIs and record the node and floating DNS names for [certificate installation](runbooks/installation.md#automatic-browser-certificates).
