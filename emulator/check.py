"""Run inside the emulator container to verify storage and Grafana provisioning."""
import json
import re
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen


def fetch(url: str) -> dict:
    with urlopen(url, timeout=3) as response:
        return json.load(response)


def verify_syslog(dashboard):
    from cxop.schema import serial_alias

    template = next(p for p in dashboard["panels"] if p["title"] == "AP syslog")["targets"][0]["expr"]
    end = time.time_ns()
    for serial in ("DEMO-00001", "DEMO-00002"):
        # Hold school and workspace constant so the negative check tests the AP filter.
        expr = template.replace("$workspace", "emulator").replace("$site", "1").replace("$name", serial_alias(serial))
        args = urlencode({"query": expr, "start": end - 120_000_000_000, "end": end})
        rows = fetch("http://grafana:3000/api/datasources/proxy/uid/cxop-alerts"
                     f"/loki/api/v1/query_range?{args}")["data"]["result"]
        messages = [line for stream in rows for _, line in stream["values"]]
        if serial == "DEMO-00001":
            if not any("tls info" in line and "Simulated AP heartbeat" in line for line in messages):
                raise ValueError("waiting for TLS syslog from the discovered emulator AP")
        elif messages:
            raise ValueError("syslog escaped AP selection")


def check() -> None:
    dashboards = []
    for uid, title in (("cxop-simulator", "AP"),
                       ("cxop-schools", "Schools")):
        provisioned = fetch(f"http://grafana:3000/api/dashboards/uid/{uid}")
        folder = "CXOP" if title == "Schools" else "School"
        if provisioned["meta"]["folderTitle"] != folder or provisioned["dashboard"]["title"] != title:
            raise ValueError("unexpected Grafana dashboard folder or title")
        dashboards.append(provisioned["dashboard"])
    if not any(p["title"] == "AP status and last report" for p in dashboards[-1]["panels"]):
        raise ValueError("waiting for the school status table")
    dashboard = dashboards[0]
    verify_syslog(dashboard)
    site_query = next((v.get("query") for v in dashboard.get("templating", {}).get("list", [])
                       if v["name"] == "site"), None)
    if site_query != 'query_result(max by(site,site_id) (cxop_inventory_ap_info{workspace="$workspace"}))':
        raise ValueError("waiting for REST school selector")
    if not {"workspace", "site", "name"} <= {v["name"] for v in dashboard.get("templating", {}).get("list", [])}:
        raise ValueError("waiting for the school operations dashboard")
    for host in ("http://storage1:8428", "http://storage2:8428",
                 "http://grafana:3000/api/datasources/proxy/uid/cxop-vm"):
        def query(expr: str) -> list:
            args = urlencode({"query": expr})
            return fetch(f"{host}/api/v1/query?{args}")["data"]["result"]

        fresh = query("topk(1, (last_over_time(ap_demo_reported_up{workspace='emulator'}[1m]) == 1) "
                      "* on(ap) group_left(site_id,site,ap_name) cxop_inventory_ap_info{workspace='emulator'})")
        if not fresh:
            raise ValueError("waiting for school inventory and recent samples")
        labels = fresh[0]["metric"]
        variable = next(v for v in dashboard["templating"]["list"] if v["name"] == "name")
        selector = re.fullmatch(r"query_result\((.+)\)", variable["query"])
        if not selector or not any(row["metric"].get("ap_name") == labels["ap_name"]
                                   for row in query(selector[1].replace("$workspace", "emulator").replace("$site", labels["site_id"]))):
            raise ValueError("waiting for REST name selector")
        for page in dashboards:
            for panel in page["panels"]:
                for target in panel.get("targets", []):
                    expr = target["expr"].replace("$workspace", "emulator").replace("$site", labels["site_id"]).replace("$name", labels["ap"]).replace("$schedule", "0")
                    if panel["title"] == "AP syslog":
                        continue  # Checked through the Grafana Loki proxy for two explicit AP selections.
                    if target.get("datasource", {}).get("type") == "loki":
                        if "grafana" in host:
                            end = time.time_ns()
                            if page["uid"] == "cxop-schools" and target.get("queryType") == "instant":
                                args = urlencode({"query": expr, "time": end})
                                details = fetch("http://grafana:3000/api/datasources/proxy/uid/cxop-alerts"
                                                f"/loki/api/v1/query?{args}")["data"]["result"]
                                roster = query('cxop_inventory_ap_info{workspace="emulator",site_id="' + labels["site_id"] + '"}')
                                members = {row["metric"]["ap"] for row in roster}
                                if not details or any(row["metric"]["ap"] not in members for row in details):
                                    raise ValueError("waiting for school inventory details")
                                if not any(all(row["metric"].get(k) for k in ("ipv4", "ipv6", "model", "firmware"))
                                           for row in details):
                                    raise ValueError("waiting for reported AP device information")
                                continue
                            args = urlencode({"query": expr, "start": end - 1800_000_000_000, "end": end})
                            logs = fetch("http://grafana:3000/api/datasources/proxy/uid/cxop-alerts"
                                         f"/loki/api/v1/query_range?{args}")["data"]["result"]
                            entries = [json.loads(line) for stream in logs for _, line in stream["values"]]
                            if not entries or any(e["ap"] != labels["ap"] for e in entries):
                                raise ValueError("waiting for selected AP events: " + panel["title"])
                            if panel["title"] == "Individual client observations":
                                if not all(e.get("site_id") == labels["site_id"] and e.get("client") for e in entries):
                                    raise ValueError("unscoped individual client observation")
                                if not any("tx_bytes" in e and "tx_retry_frames" in e for e in entries):
                                    raise ValueError("waiting for simulated client statistics")
                        continue
                    if target.get("range"):
                        end = int(time.time())
                        args = urlencode({"query": expr, "start": end - 1800, "end": end, "step": 30})
                        values = fetch(f"{host}/api/v1/query_range?{args}")["data"]["result"]
                    else:
                        values = query(expr)
                    # Findings and busy minutes legitimately have no rows at healthy schools.
                    if page["uid"] == "cxop-schools" and panel["id"] in {14, 15, 28} and not values:
                        continue
                    if not values:
                        raise ValueError("waiting for samples: " + panel["title"])
                    for row in values:
                        tags = row["metric"]
                        if page["uid"] != "cxop-schools" and tags.get("ap") != labels["ap"]:
                            raise ValueError("panel returned data outside the selected AP")
                        if tags.get("site") != labels["site"] and tags.get("site_id") != labels["site_id"]:
                            raise ValueError("dashboard query returned data outside the selected school")


if __name__ == "__main__":
    deadline = time.monotonic() + 90
    while True:
        try:
            check()
            break
        except (URLError, TimeoutError, ValueError, KeyError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
    print("Schools overview and School detail panels returned scoped samples through both replicas and Grafana.")
