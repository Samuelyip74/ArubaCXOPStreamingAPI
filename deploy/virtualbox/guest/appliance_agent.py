#!/usr/bin/python3
"""Pacemaker OCF agent for the entire single-writer appliance."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "/opt/cxop/portal")
import san
import server

META = """<?xml version="1.0"?>
<resource-agent name="appliance" version="1.0">
<version>1.0</version>
<longdesc lang="en">Single active database, Grafana, logs and workspace collectors on the iSCSI filesystem.</longdesc>
<shortdesc lang="en">CXOP appliance</shortdesc>
<parameters><parameter name="profile" required="1" unique="0">
<longdesc lang="en">Shared commissioning profile fingerprint</longdesc>
<shortdesc lang="en">Profile fingerprint</shortdesc>
<content type="string"/></parameter></parameters>
<actions>
<action name="start" timeout="360s"/>
<action name="stop" timeout="300s"/>
<action name="monitor" timeout="30s" interval="15s"/>
<action name="validate-all" timeout="30s"/>
<action name="meta-data" timeout="5s"/>
</actions></resource-agent>"""


def containers():
    output = subprocess.check_output([
        "docker", "ps", "--filter", "label=com.docker.compose.project=cxop-laptop",
        "--format", '{{.Label "com.docker.compose.service"}} {{.Status}}'
    ], timeout=10, text=True)
    return [line.split(maxsplit=1) for line in output.splitlines()]


def monitor(cfg):
    rows = containers()
    if not rows:
        return 7
    if (cfg.get("role") != "san" or san.signature(cfg) != os.environ.get("OCF_RESKEY_profile")
            or not san.mounted(cfg) or not server.STACK.exists()):
        return 1
    required = set(server.operations.service_names(server.STACK)) - {"init"}
    if not {"storage1", "gateway", "grafana", "loki"} <= required:
        return 1
    healthy = [name for name, status in rows if status.startswith("Up ")
               and not any(bad in status for bad in ("unhealthy", "starting", "Paused"))]
    return 0 if sorted(healthy) == sorted(required) and len(rows) == len(required) else 1


def initialize(cfg):
    if not san.mounted(cfg):
        raise ValueError("Pacemaker must mount the configured iSCSI filesystem first.")
    c = cfg["cluster"]
    if san.command("blkid", "-s", "UUID", "-o", "value", c["data_device"]).strip() != cfg["uuid"]:
        raise ValueError("Unexpected filesystem UUID.")
    san.command("systemctl", "is-active", "sbd")
    marker = san.MOUNT / ".cxop-appliance"
    if not marker.exists():
        if cfg["initial"] != "active" or any(p.name != "lost+found" for p in san.MOUNT.iterdir()):
            raise ValueError("Only the initial Active may claim an empty application filesystem.")
        server.save(marker, san.signature(cfg))
    if marker.read_text() != san.signature(cfg):
        raise ValueError("The application filesystem belongs to a different cluster profile.")
    san.ROOT.mkdir(exist_ok=True, mode=0o700)


def main(action):
    if action == "meta-data":
        print(META)
        return 0
    if action in ("monitor", "status"):
        return monitor(server.state())
    with san.exclusive(server.STATE):
        if action == "stop":
            if server.STACK.exists():
                server.compose("down", "--remove-orphans", "--timeout", "60")
            return 1 if containers() else 0
        cfg = server.state()
        if cfg.get("role") != "san" or san.signature(cfg) != os.environ.get("OCF_RESKEY_profile"):
            return 6
        if action == "validate-all":
            return 0
        if action == "start":
            initialize(cfg)
            server.recover_workspace()
            server.configure(cfg, network_settings=False, pacemaker=True)
            return monitor(cfg)
        return 3


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main(sys.argv[1]))
    except Exception as exc:
        print(f"CXOP appliance operation failed: {exc}", file=sys.stderr)
        sys.exit(1)
