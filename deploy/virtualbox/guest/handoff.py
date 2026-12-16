"""Planned appliance handoff. The hypervisor must enforce exclusive disk attachment."""
import http.client
import json
import os
import re
import ssl
import time
from pathlib import Path

ROOT = Path("/srv/cxop-transfer")
MARKER = "cxop-owner.json"


def validate(cfg):
    if cfg["initial"] not in ("active", "standby"):
        raise ValueError("Choose Active or Standby.")
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", cfg["uuid"]):
        raise ValueError("Enter the ext4 filesystem UUID in lowercase.")


def mounted(cfg):
    device = Path("/dev/disk/by-uuid") / cfg["uuid"]
    if not ROOT.is_mount():
        return False
    if not device.is_block_device() or ROOT.stat().st_dev != device.stat().st_rdev:
        raise ValueError("Unexpected disk at the application mount point.")
    return True


def profile(cfg):
    return {k: cfg[k] for k in ("uuid", "days", "grafana_port")}


def claim(cfg, run, save):
    ROOT.mkdir(parents=True, exist_ok=True)
    already = mounted(cfg)
    if not already:
        run("mount", "-t", "ext4", "-o", "nodev,nosuid,noexec", "UUID="+cfg["uuid"], str(ROOT))
    try:
        if not mounted(cfg):
            raise ValueError("Attach the selected application disk first.")
        marker = ROOT / MARKER
        if marker.exists():
            record = json.loads(marker.read_text())
            if record["profile"] != profile(cfg):
                raise ValueError("Disk, retention and Grafana port must match the Active configuration.")
            if record["owner"] not in (None, cfg["node_id"]):
                raise ValueError("The previous owner must release this disk first.")
        elif cfg["initial"] != "active" or any(p.name != "lost+found" for p in ROOT.iterdir()):
            raise ValueError("Only Active can initialize an empty, prepared ext4 disk.")
        save(marker, json.dumps(dict(profile=profile(cfg), owner=cfg["node_id"])))
    except Exception:
        if not already:
            run("umount", str(ROOT))
        raise


def owns(cfg):
    if not mounted(cfg):
        return False
    record = json.loads((ROOT / MARKER).read_text())
    return record["profile"] == profile(cfg) and record["owner"] == cfg["node_id"]


def release(cfg, compose, run, save):
    if not mounted(cfg):
        raise ValueError("No application disk mounted.")
    marker = ROOT / MARKER
    record = json.loads(marker.read_text())
    if record["profile"] != profile(cfg) or record["owner"] not in (None, cfg["node_id"]):
        raise ValueError("This node does not own the disk.")
    if compose:
        compose("down", "--remove-orphans", "--timeout", "60")
    elif cfg["phase"] == "running":
        raise ValueError("Restore the local Compose configuration before releasing the disk.")
    save(marker, json.dumps(dict(profile=profile(cfg), owner=None)))
    run("umount", str(ROOT))


def bind_volumes(spec, root=None):
    root = root or ROOT
    # Direct binds avoid Docker caching a mount across a planned release.
    for service in spec["services"].values():
        service["restart"] = "no"
        for i, mount in enumerate(service.get("volumes", [])):
            name, sep, target = mount.partition(":")
            if name in spec["volumes"]:
                directory = root / name
                directory.mkdir(exist_ok=True)
                uid = {"grafana_data": 472, "alert_data": 10001}.get(name)
                if uid:
                    os.chown(directory, uid, uid)
                service["volumes"][i] = str(directory) + sep + target
    del spec["volumes"]

def wait_for_grafana(port, cert, timeout=60, host="127.0.0.1"):
    """Check the local HTTPS endpoint against the appliance certificate."""
    context = ssl.create_default_context(cafile=str(cert))
    context.check_hostname = False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        connection = http.client.HTTPSConnection(host, port, timeout=3, context=context)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            if response.status == 200 and json.loads(response.read()).get("database") == "ok":
                return
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            connection.close()
        time.sleep(2)
    raise ValueError("Grafana did not report a healthy database. Check the HTTPS port and service logs.")
