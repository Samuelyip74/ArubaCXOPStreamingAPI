---
title: Firewall Ports
---

Use the following rules to commission a two-node production deployment. Ports are **destination ports**. Restrict each rule to the listed source and destination addresses and allow return traffic for established connections. Apply controls at a firewall that sees Docker-published traffic. Confirm the effective host ports in the site's `.env` before approving a rule.

## Operator and inter-node access

| Source | Destination | Protocol and port | Purpose |
|---|---|---|---|
| Operator network | Grafana node address in manual mode, floating service address in HA | TCP 3000, HTTPS | Grafana login, dashboards and Explore. Use `GRAFANA_PORT` if changed. |
| Operator network | Each VM's management-facing address | TCP 8444, HTTPS | Installed administrator manual. Use `DOCS_PORT` if changed. |
| Workloads on VM1 and VM2 | Both nodes' gateways, including the local node; HA collector scrape target at the service address | TCP 8443, mutual TLS | Replicated writes, queries and monitoring. Permit connections initiated from either node. |
| Workspace AP management subnet | Floating IPv4 service address (HA) or active VM (manual) | TCP for TLS (for example 6514), optional UDP (for example 5514) | Optional direct AP syslog. Preserve source IPv4 and restrict ingress to the matching AP network. |
| Authorized administration host or bastion | Management address of each VM | TCP 22 by default, SSH | Remote shell access, when enabled. Use the SSH port configured by the site. |

`BIND_IP` controls the host interfaces on which Compose publishes the application ports. An HA deployment uses `0.0.0.0` to accept traffic at the floating address. Limit permitted source networks independently of this binding.

## Automatic HA only

| Source | Destination | Protocol and port | Purpose |
|---|---|---|---|
| Each cluster node | Peer cluster address | TCP 2224 by default | `pcsd` authentication, cluster setup and management. |
| Each Corosync link address | Peer address on the same cluster link | UDP 5405 for the default single KNET link | Cluster membership and messaging. For multiple links or a custom transport, permit the ports and protocol configured in `/etc/corosync/corosync.conf`. |

SBD uses a shared block device and a watchdog. If the site presents shared disks over IP, obtain the storage protocol, target addresses and port requirements from the storage administrator. Coordinate floating-IP movement and gratuitous ARP with the network administrator. [Ubuntu Corosync configuration](https://manpages.ubuntu.com/manpages/noble/man5/corosync.conf.5.html) · [Cluster management ports](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/configuring_and_managing_high_availability_clusters/assembly_creating-high-availability-cluster-configuring-and-managing-high-availability-clusters)

## Outbound dependencies

| Source | Destination | Protocol and port | When required |
|---|---|---|---|
| Collector on either potential active node | Aruba inventory API, OAuth issuer and streaming endpoint | TCP 443 by default, HTTPS/WSS | REST discovery, token renewal and outbound WebSocket subscriptions. Use the actual endpoint ports; the proxy must support WebSocket upgrades. |
| Collector and Grafana | External Loki write and query endpoints, respectively | Configured endpoint ports, typically TCP 443 for HTTPS | When event history is enabled. |
| Backup host and recovery host | Configured S3 endpoint | TCP 443 by default, HTTPS | Off-host publication, listing and restore. |
| Nodes and their container network | Site DNS resolvers | UDP/TCP 53 | Node, service and upstream name resolution. |
| Each VM using Let's Encrypt | ACME service and authoritative DNS provider API | Outbound TCP 443 | DNS-01 issuance and renewal. The authoritative zone must publish challenge TXT records to public resolvers. |
| Each VM | Site time servers | UDP 123 | When using NTP. |
| Installation or upgrade host | Approved Git server, package and image registries or internal mirrors | Typically TCP 443; TCP 80 for HTTP mirrors or TCP 22 for SSH Git remotes as configured | Release checkout, package installation and image builds. |

## Internal and workstation ports

Keep the following production endpoints on the Compose network: TCP 8428 for VictoriaMetrics, TCP 8429 for the HAProxy query frontend, and TCP 9108 for collector metrics. Inter-node traffic uses the authenticated gateway on 8443. The emulator's Grafana maps to loopback TCP 3300 by default. The local documentation overlay serves HTTP on loopback TCP 8444 by default. Neither workstation binding requires a production network rule.

## Verification

1. On each VM, run `docker compose ps` from `/opt/cxop`. Confirm the published addresses and ports agree with the approved rules.
2. From an operator workstation, open the configured Grafana HTTPS login URL and the guide URL. Verify the certificate name and that each service responds.
3. On each VM, run the following query. Check the `up` values and the target labels for both nodes. A successful request to the local database proves local access; the target values establish whether the remote scrapes succeeded.

```bash
docker compose exec -T storage wget -qO- 'http://127.0.0.1:8428/api/v1/query?query=up'
```

4. For HA installations, check `pcs status --full` and `corosync-cfgtool -s`. Confirm that both members are online and each configured peer link is connected. If a connection fails, compare the listener, destination address, DNS result and firewall rule before changing the policy.
