---
title: How to Use the System
---

## Find an access point

Open **Dashboards / CXOP / Schools** in Grafana. Select the workspace, then the school and AP. Set the time range to a period when the AP was reporting. REST inventory supplies the roster. Panels based on streaming measurements also need a verified schema and active subscription.

## Confirm the source of a blank panel

In **Explore**, select **CX-OP** and run these queries in order.

| Query | What to look for |
|---|---|
| `sum by(workspace)(cxop_active)` | One active collector per enabled workspace. Check collector scrape health on both replicas if a workspace disappears. |
| `cxop_inventory_ap_info` | The expected workspace, site and AP labels. If absent, check discovery credentials and the last successful inventory poll. |
| `cxop_connected{topic="ap-monitoring"}` | An active streaming connection when WSS is enabled. |
| `increase(cxop_messages_total{topic="ap-monitoring",outcome="decoded"}[10m])` | Decoded events during the selected period. A connected stream alone does not establish sample coverage. |

For an empty event table, check Loki read and write access independently. For missing numeric history, query each VictoriaMetrics replica directly using the [runtime procedures](runbooks/Runtime.md). To add a source or change school assignment, follow [workspace and school administration](runbooks/Runtime.md#add-a-workspace-or-school).
