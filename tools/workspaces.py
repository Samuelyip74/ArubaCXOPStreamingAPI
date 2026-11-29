"""Render the two-node Compose overlay for a trusted, multi-workspace operations team."""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cxop.workspace import workspace_environment

PRODUCTION = ROOT / "config/production"
BUILD = ".workspace-build"


def render(sources: list, ha_service_host: str | None = None) -> dict[str, str]:
    if ha_service_host is not None and not re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", ha_service_host):
        raise ValueError("invalid HA service hostname")
    if not isinstance(sources, list) or not 1 <= len(sources) <= 32:
        raise ValueError("configure 1 to 32 workspaces")
    services = {}
    targets = []
    acls = []
    routes = []
    backends = []
    ids = set()
    syslog_ports = set()
    for source in sources:
        env = workspace_environment(source)
        scope = env["CXOP_WORKSPACE"]
        if scope in ids:
            raise ValueError("duplicate workspace ID")
        ids.add(scope)
        if "simulation" in source:
            continue  # Local Compose owns the emulator and its private Docker network.
        service = "collector" if "collector" not in services else f"collector-{scope}"
        services[service] = {
            "environment": env,
            "volumes": [f"${{SITE}}/workspaces/{scope}/capture:/config:ro",
                        f"${{DATA}}/workspaces/{scope}/outbox:/data"],
        }
        for setting, protocol, internal_port, flag in (
                ("syslog_udp_port", "udp", 5514, "CXOP_SYSLOG_ENABLED"),
                ("syslog_tls_port", "tcp", 6514, "CXOP_SYSLOG_TLS_ENABLED")):
            if setting in source:
                port = source[setting]
                if (protocol, port) in syslog_ports:
                    raise ValueError(f"syslog {protocol} ports must be unique per workspace")
                syslog_ports.add((protocol, port))
                services[service].setdefault("ports", []).append(f"${{BIND_IP}}:{port}:{internal_port}/{protocol}")
                env[flag] = "true"
        if service != "collector":
            services[service]["extends"] = {"file": "compose.yaml", "service": "collector"}
        if ha_service_host:
            services[service]["environment"]["ROLE"] = "active"
            services[service]["volumes"][-1] = ha_mount(f"workspaces/{scope}/outbox", "/data")
        path = f"/collector-metrics/{scope}"
        peers = [f"{ha_service_host}:8443"] if ha_service_host else ["%{VM1_HOST}:8443", "%{VM2_HOST}:8443"]
        targets.append({"targets": peers,
                        "labels": {"workspace": scope, "__metrics_path__": path}})
        acls.append(f"  acl monitor path {path}")
        routes.append(f"  use_backend scrape-{scope} if {{ path {path} }}")
        backends.append(f"backend scrape-{scope}\n  http-request set-path /metrics\n"
                        f"  server exporter {service}:9108 resolvers docker init-addr none")

    if not services:
        raise ValueError("no production workspaces; use compose.emulator.yaml for simulation")
    gateway = (PRODUCTION / "gateway/haproxy.cfg").read_text()
    gateway = gateway.replace("  # workspace scrape ACLs", "\n".join(acls))
    gateway = gateway.replace("  # workspace scrape routes", "\n".join(routes))
    scrape = (PRODUCTION / "storage/scrape.yml").read_text().replace(
        "static_configs: *nodes", "static_configs: " + json.dumps(targets))
    services["gateway"] = {"volumes": [f"./{BUILD}/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro"]}
    services["storage"] = {"volumes": [f"./{BUILD}/scrape.yml:/etc/scrape.yml:ro"]}
    dashboard = json.loads((PRODUCTION / "grafana/dashboards/inventory.json").read_text())
    variables = dashboard["templating"]["list"]
    school = variables[0]
    school["query"] = 'query_result(max by(site,site_id) (cxop_inventory_ap_info{workspace="$workspace"}))'
    variables.insert(0, {"name": "workspace", "label": "Source workspace", "type": "query",
                         "datasource": school["datasource"], "refresh": 1, "multi": False,
                         "includeAll": False, "query": 'label_values(up{job="collector"}, workspace)'})
    dashboard["panels"][0]["targets"][0]["expr"] = (
        'max by(site,site_id,ap_name,ap) (cxop_inventory_ap_info{workspace="$workspace",site_id="$site"})')
    services["grafana"] = {"volumes": [f"./{BUILD}/inventory.json:/dashboards/inventory.json:ro"]}
    if ha_service_host:
        services["grafana"]["volumes"].append(ha_mount("grafana", "/var/lib/grafana"))
        for name, spec in services.items():
            if name == "grafana" or name.startswith("collector"):
                spec.update(profiles=["ha-active"], restart="no", labels={"io.cxop.ha": "active"})
    return {"compose.json": json.dumps({"services": services}, indent=2),
            "inventory.json": json.dumps(dashboard, indent=2), "scrape.yml": scrape,
            "haproxy.cfg": gateway + "\n" + "\n\n".join(backends) + "\n"}


def ha_mount(subdir: str, target: str) -> dict:
    return {"type": "bind", "source": f"/srv/cxop-ha/{subdir}", "target": target,
            "bind": {"create_host_path": False}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--ha-service-host", help="Render Pacemaker-managed services and scrape via VIP DNS")
    args = parser.parse_args()
    files = render(json.loads(args.manifest.read_text(encoding="utf-8-sig")), args.ha_service_host)
    dest = ROOT / BUILD
    dest.mkdir(exist_ok=True)
    for name, content in files.items():
        (dest / name).write_text(content, encoding="utf-8", newline="\n")

