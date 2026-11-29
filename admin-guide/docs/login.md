---
title: How to Log In
---

1. In a Pacemaker deployment, open `https://<service-DNS>:3000/login`. In manual mode, use `https://<VM1-Grafana-DNS>:3000/login`. Substitute the configured `GRAFANA_PORT` and use the hostname on the TLS certificate.
2. For a new Grafana database, sign in with the `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` set in the private root `.env`. For an existing or restored database, use its current Grafana account credentials.
3. Open **Dashboards / CXOP / Schools**. Select a known workspace and school, then check whether its APs appear.

If you cannot connect, check the service owner, DNS, port and certificate first. If Grafana rejects the password, follow the [password rotation procedure](runbooks/Runtime.md#grafana-password-rotation). Changing the environment value alone only sets the initial password for a new database.
