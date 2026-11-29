# Automatic browser certificates (1.0.0 build 04)

Grafana and the administrator guide can use a node-local Let's Encrypt certificate issued through DNS-01. Administrators can retain their existing browser PKI. Existing installations adopting automatic renewal must apply the updated guide mount and Grafana environment before relying on hot reload. Follow [Installation](../Deploy.md#automatic-browser-certificates) on both VMs and verify the browser endpoints after renewal and failover.
