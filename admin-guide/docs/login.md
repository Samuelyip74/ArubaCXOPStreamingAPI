---
title: How to Log In
displayed_sidebar: administrator
---

Use the Grafana account associated with the deployed database. Determine the deployment mode and the configured `GRAFANA_PORT` before opening a session.

| Deployment | Default login URL |
|---|---|
| Pacemaker | `https://<service-DNS>:3000/login` |
| Manual promotion | `https://<VM1-Grafana-DNS>:3000/login` for VM1 |

1. From the operator network, open the URL using a DNS name on the Grafana certificate. Substitute the configured port where applicable.
2. For a newly initialized database, enter the credentials configured in `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD`. For an existing or restored database, enter the current credentials stored in Grafana.
3. Open **Dashboards / CXOP / Schools**. Select a commissioned workspace and confirm that a known school and AP appear.

If the login page is unreachable, verify cluster ownership, the published port and TLS trust. If the page loads but authentication fails, confirm which Grafana database serves the request and follow the [password rotation procedure](runbooks/Runtime.md#grafana-password-rotation).

If the browser reports an expired certificate or a name mismatch, verify the hostname and the certificate served by the current node. Follow the [runtime certificate checks](runbooks/Runtime.md#verify-browser-certificate-renewal).
