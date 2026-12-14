"""Render the two-node Compose overlay for a trusted, multi-workspace operations team."""
import argparse
from copy import deepcopy
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cxop.workspace import workspace_environment
from deploy.shared import ROOTS, queue_limits, validate_volumes

PRODUCTION = ROOT / "config/production"
BUILD = ".workspace-build"


def render(sources: list, ha_service_host: str | None = None, shared=None) -> dict[str, str]:
    if shared is not None:
        if (not ha_service_host or not isinstance(shared, dict)
                or set(shared) - {"volumes", "queue_weights"}):
            raise ValueError("shared storage requires HA service DNS and a storage configuration")
        validate_volumes(shared.get("volumes"))
        ha_service_host = ha_service_host.lower()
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
    overlay = {"services": services}
    files = {"inventory.json": json.dumps(dashboard, indent=2)}
    if shared is not None:
        overlay["x-cxop-shared"] = shared["volumes"]
        configure_shared(services, shared, ha_service_host)
        scrape = scrape.replace("'%{VM1_HOST}:8443', '%{VM2_HOST}:8443'", f"'{ha_service_host}:8443'")
        # Grafana talks to the local owner. Gateway readiness is independent of database health.
        gateway = gateway.split("  default_backend replicas")[0].replace(
            "  bind :8429", "  bind :8429\n  http-request return status 200 if { path /gateway-ready }")
        gateway += "  default_backend local_storage\n"
        files["pipeline.yaml"] = shared_alerts()
    return {**files, "compose.json": json.dumps(overlay, indent=2), "scrape.yml": scrape,
            "haproxy.cfg": gateway + "\n" + "\n\n".join(backends) + "\n"}


def configure_shared(services, shared, host):
    collectors = [spec for name, spec in services.items() if name.startswith("collector")]
    limits = queue_limits([s["environment"]["CXOP_WORKSPACE"] for s in collectors],
                          shared.get("queue_weights"))
    for spec in collectors:
        env = spec["environment"]
        scope = env["CXOP_WORKSPACE"]
        env.update(CXOP_SHARED_HOST=host, OUTBOX_BYTES=str(limits[scope]), RESERVE_BYTES="100000000000")
        spec["volumes"][-1] = ha_mount(f"workspaces/{scope}/outbox", "/data", "queue")
        spec["volumes"].append(ha_mount("status", "/status", read_only=True))
    services["gateway"].update(profiles=["ha-active"], restart="no", labels={"io.cxop.ha": "active"},
                               healthcheck={"test": ["CMD", "wget", "-qO", "/dev/null",
                                                     "http://127.0.0.1:8429/gateway-ready"]})
    services["storage"].update(profiles=["ha-active"], restart="no", labels={"io.cxop.ha": "database"},
                               healthcheck={"start_period": "10m"})
    services["storage"]["volumes"].append(ha_mount("storage", "/storage", "database"))
    services["backup"] = {"labels": {"io.cxop.snapshot": "shared"},
                          "volumes": [ha_mount("storage", "/storage", "database", read_only=True),
                                      ha_mount("vmbackup", "/backups", "backup")]}
    services["grafana"]["volumes"].append(
        f"./{BUILD}/pipeline.yaml:/etc/grafana/provisioning/alerting/pipeline.yaml:ro")


def shared_alerts():
    config = json.loads((PRODUCTION / "grafana/provisioning/alerting/pipeline.yaml").read_text())
    rules = config["groups"][0]["rules"]
    templates = {r["uid"]: r for r in rules}
    for key, title, metric, warning, critical in (
        ("disk", "Database space used", "(1 - vm_free_disk_space_bytes / vm_total_disk_space_bytes)", .7, .8),
        ("queue", "Queue filesystem used", "(1 - cxop_outbox_free_bytes / cxop_outbox_total_bytes)", .6, .8),
        ("capacity", "Workspace queue used", "cxop_outbox_utilization_ratio", .6, .8),
        ("lag", "Oldest queued sample", "cxop_oldest_seconds", 900, 3600),
    ):
        rule = templates["cxop-" + key]
        warn = deepcopy(rule)
        warn["uid"] += "-warning"
        rules.append(warn)
        for item, threshold, severity in [(warn, warning, "warning"), (rule, critical, "critical")]:
            limit = f"{threshold // 60} min" if key == "lag" else f"{threshold:.0%}"
            item["title"] = item["annotations"]["summary"] = f"{title} at least {limit}"
            item["labels"]["severity"] = severity
            item["data"][0]["model"]["expr"] = f"{metric} >= bool {threshold}"
    return json.dumps(config, indent=2)


def ha_mount(subdir: str, target: str, volume="state", read_only=False) -> dict:
    root = "/srv/cxop-backup" if volume == "backup" else ROOTS[volume].as_posix()
    return {"type": "bind", "source": f"{root}/{subdir}", "target": target, "read_only": read_only,
            "bind": {"create_host_path": False}}


def write_overlay(dest, sources, host, storage_path):
    previous = dest / "compose.json"
    shared = None
    if storage_path is not None:
        shared = json.loads(storage_path.read_text(encoding="utf-8-sig"))
        if not isinstance(shared, dict):
            raise ValueError("shared storage file must contain an object")
    elif previous.exists() and "x-cxop-shared" in json.loads(previous.read_text(encoding="utf-8")):
        raise ValueError("existing single-database installation requires --shared-storage")
    files = render(sources, host, shared)
    dest.mkdir(exist_ok=True)
    for name, content in files.items():
        (dest / name).write_text(content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--ha-service-host", help="Render Pacemaker-managed services and scrape via VIP DNS")
    parser.add_argument("--shared-storage", type=Path, help="Single-owner database volume UUIDs and queue weights")
    args = parser.parse_args()
    write_overlay(ROOT / BUILD, json.loads(args.manifest.read_text(encoding="utf-8-sig")),
                  args.ha_service_host, args.shared_storage)

