# Automatic browser certificates (1.0.0 build 04)

## New features

- **Node-local browser certificates.** Each VM can obtain a Let's Encrypt DNS-01 certificate for Grafana and the administrator guide. Administrators can also retain their existing browser PKI.
- **Automatic publication.** The node publishes the renewed certificate and key for both HTTPS endpoints. Complete installation on both VMs and verify the served certificates after renewal and failover. [Installation](../Deploy.md#automatic-browser-certificates)

## Known issues

On an upgraded node the previous guide mount or Grafana environment can leave an older certificate in use. Apply the updated mount and watcher configuration before relying on automatic reload.
