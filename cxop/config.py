from __future__ import annotations

import importlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from .endpoints import secure_url, stream_base_url, stream_path, workspace_id

from google.protobuf.message import Message

from .schema import IDENTIFIER, METRIC, UNITS, DiscoveredAPs, Release
from .auth import Credential, credentials, inventory_credential
from .v3044 import VERSION, Stream, stream, verify_bundle



@dataclass(frozen=True)
class Capture:
    release: Release
    streams: dict[str, Stream]
    credential: Credential
    retry_start: int
    retry_max: int
    units: dict[str, str]
    inventory: dict[str, str] | DiscoveredAPs
    workspace: str = ""
    client_aggregation: bool = False
    client_cumulative: bool = False
    client_snr: bool = False
    client_detail: bool = False
    ap_reporting: dict | None = None
    idle_timeout_seconds: int | None = None


def capture(config_dir: Path, credential: Credential | None = None) -> Capture:
    cfg = json.loads((config_dir / "capture.json").read_text())
    if cfg["version"] != VERSION or not isinstance(cfg["streams"], dict) or not cfg["streams"]:
        raise ValueError("release or streams")
    base = os.getenv("CXOP_STREAM_BASE_URL", "")
    if base and "credentials" in cfg:
        raise ValueError("workspace streaming credentials are configured in workspaces.json")
    streams = {name: stream(name, spec, base) for name, spec in cfg["streams"].items()}
    bundle = config_dir / "plugins" / "v3044"
    verify_bundle(bundle)
    sys.path.insert(0, str(bundle))
    release = importlib.import_module("v3044.adapter").release
    if not isinstance(release.envelope, type) or not issubclass(release.envelope, Message):
        raise ValueError("missing generated CloudEvent message")
    if release.version != VERSION or any(
        not set(s.event_types) <= release.routes.get(s.route_key, {}).keys() for s in streams.values()
    ):
        raise ValueError("missing approved decoder")
    first, maximum = cfg["reconnect"]["initial_seconds"], cfg["reconnect"]["max_seconds"]
    idle = cfg["reconnect"].get("idle_timeout_seconds")
    if idle is not None and (type(idle) is not int or not 30 <= idle <= 3600):
        raise ValueError("stream idle timeout")
    if type(first) is not int or type(maximum) is not int or not 1 <= first <= maximum <= 300:
        raise ValueError("reconnect range")
    if credential is None:
        credential = (inventory_credential(config_dir) if base else
                      credentials(cfg["credentials"], config_dir, os.getenv("CXOP_CA") or None))
    units = cfg["metric_units"]
    if (not isinstance(units, dict) or len(units) > 256
            or any(not METRIC.fullmatch(k) or v not in UNITS for k, v in units.items())):
        raise ValueError("metric configuration")
    inventory = ap_identity(config_dir, cfg)
    workspace = os.getenv("CXOP_WORKSPACE")
    client = cfg.get("client_measurements", {})
    if (not isinstance(client, dict) or set(client) - {"frame_counters", "snr_unit", "detail_table"}
            or type(client.get("detail_table", False)) != bool
            or client.get("frame_counters") not in (None, "cumulative")
            or client.get("snr_unit") not in (None, "dB")
            or ("client_measurements" in cfg and "unified-client" not in streams)):
        raise ValueError("invalid unified client measurements")
    from .ap_reporting import validate_settings
    reporting = validate_settings(cfg["ap_reporting"]) if "ap_reporting" in cfg else None
    if reporting is not None and ("ap-monitoring" not in streams or any(
            unit != "ms" for name,unit in units.items() if name.startswith("ap_monitor_"))):
        raise ValueError("AP reporting requires AP monitoring and millisecond timestamps")
    return Capture(release, streams, credential, first, maximum, units, inventory,
                   workspace_id(workspace) if workspace else "", "client_measurements" in cfg, client.get("frame_counters") == "cumulative",
                   client.get("snr_unit") == "dB", client.get("detail_table", False), reporting, idle)


def ap_identity(directory: Path, cfg: dict) -> dict[str, str] | DiscoveredAPs:
    path = directory / "inventory.json"
    mode = cfg.get("ap_identity", "inventory" if path.exists() else "automatic")
    if mode == "automatic":
        return DiscoveredAPs()
    if mode != "inventory":
        raise ValueError("ap_identity")
    inventory = json.loads(path.read_text())
    if (not isinstance(inventory, dict) or not 0 < len(inventory) <= 30000
            or any(not k or len(k) > 256 or not IDENTIFIER.fullmatch(v) for k, v in inventory.items())
            or len(set(inventory.values())) != len(inventory)):
        raise ValueError("inventory")
    return inventory


def targets() -> dict[str, str]:
    result = {}
    if "CXOP_SHARED_HOST" in os.environ:
        if os.getenv("CXOP_STANDALONE") == "true":
            raise ValueError("conflicting storage modes")
        names = ("shared",)
    else:
        names = ("vm1",) if os.getenv("CXOP_STANDALONE") == "true" else ("vm1", "vm2")
    for name in names:
        host = os.environ["CXOP_SHARED_HOST" if name == "shared" else f"{name.upper()}_HOST"]
        if not host or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in host):
            raise ValueError("target DNS name")
        result[name] = secure_url(f"https://{host}:8443/api/v1/import/prometheus", "https")
    if len(set(result.values())) != len(names):
        raise ValueError("distinct destinations required")
    return result
