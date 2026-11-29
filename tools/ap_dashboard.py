"""Print a single-AP dashboard using only the local approved metric registry."""
import json
import argparse
from pathlib import Path

from cxop.schema import METRIC, UNITS

parser = argparse.ArgumentParser()
parser.add_argument("capture", type=Path)
parser.add_argument("--rest-inventory", action="store_true")
parser.add_argument("--workspaces", action="store_true",
                    help="scope AP telemetry and inventory to the selected source workspace")
args = parser.parse_args()
cfg = json.loads(args.capture.read_text())
metrics = cfg["metric_units"]
if cfg["version"] != "3.0.4.4" or not metrics or any(
        not METRIC.fullmatch(k) or v not in UNITS for k, v in metrics.items()):
    raise SystemExit("Approved 3.0.4.4 measurements required")
ds = {"type": "prometheus", "uid": "cxop-vm"}
panels = [{"id": i + 1, "type": "timeseries", "title": name, "datasource": ds,
           "targets": [{"refId": "A", "expr": name + '{ap="$ap"}', "datasource": ds}],
           "gridPos": {"x": i % 2 * 12, "y": i // 2 * 7, "w": 12, "h": 7}}
          for i, name in enumerate(sorted(metrics))]
variables = [{"name": "ap", "type": "query", "datasource": ds, "refresh": 1,
              "multi": False, "includeAll": False, "query": 'label_values({__name__=~"ap_.+"}, ap)'}]
if args.rest_inventory or args.workspaces:
    inventory = Path(__file__).resolve().parents[1] / "config/production/grafana/dashboards/inventory.json"
    if args.workspaces:
        inventory = Path(__file__).resolve().parents[1] / ".workspace-build/inventory.json"
    selectors = json.loads(inventory.read_text())["templating"]["list"]
    scope = 'workspace="$workspace",' if args.workspaces else ""
    variables[0].update(label="Access point", refresh=2,
                        query='query_result(max by(ap,ap_name) (cxop_inventory_ap_info{' + scope + 'site_id="$site"}))',
                        regex=r'/ap="(?<value>[^"]+)",\s*ap_name="(?<text>[^"]+)"/')
    variables = selectors + variables
    if args.workspaces:
        for name, panel in zip(sorted(metrics), panels, strict=True):
            panel["targets"][0]["expr"] = name + '{workspace="$workspace",ap="$ap"}'
print(json.dumps({"uid": "cxop-aps", "title": "Grafana for Aruba Streaming API - Access points (3.0.4.4)", "schemaVersion": 39,
                  "templating": {"list": variables},
                  "panels": panels}, indent=2))
