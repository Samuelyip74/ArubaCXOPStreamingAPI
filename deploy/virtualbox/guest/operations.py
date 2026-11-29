"""Read-only diagnostics and optical media updates for the local laptop appliance."""
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PORTAL = Path(__file__).resolve().parent
RELEASE = json.loads((PORTAL / "release.json").read_text())
PACKAGE = "cxop-appliance-portal"
DOCS = {"deployment": "Deploy.md", "runtime": "Runtime.md", "backup": "Backup.md", "release": "Release.md"}


def output(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=30, text=True, errors="replace")


def compose_command(stack, cluster=False):
    if cluster:
        return ["docker", "compose", "-f", str(stack.parent / "compose.yaml"), "-f",
                str(stack.parent / ".workspace-build/compose.json"), "--profile", "ha-active"]
    return ["docker", "compose", "-p", "cxop-laptop", "-f", str(stack)]


def service_names(stack, cluster=False):
    import yaml
    if cluster:
        if not (stack.parent / ".workspace-build/compose.json").exists():
            return []
        return output(*compose_command(stack, True), "config", "--services").splitlines()
    return list(yaml.safe_load(stack.read_text())["services"]) if stack.exists() else []


UNITS = {"portal": "cxop-portal.service", "docker": "docker.service", "containerd": "containerd.service",
         "network": "systemd-networkd.service", "update": "cxop-portal-update.service",
         "backup-job": "cxop-backup.service", "backup-timer": "cxop-backup.timer"}


def cluster_owned(service, cluster):
    return cluster and (service == "grafana" or service == "collector" or service.startswith("collector-"))


def control(stack, service, operation, cluster=False):
    if service == "backup-job" and operation == "run now":
        output("systemctl", "--no-block", "start", UNITS[service])
    elif service == "docker" and operation == "reload":
        output("systemctl", "reload", UNITS[service])
    elif service in ("docker", "portal") and operation == "restart" and not (cluster and service == "docker"):
        units = [UNITS[service]] if service == "portal" else [UNITS["docker"], UNITS["portal"]]
        output("systemd-run", "--on-active=2s", "--collect", "/usr/bin/systemctl", "restart", *units)
    elif service in service_names(stack, cluster) and service not in ("init", "backup"):
        if cluster_owned(service, cluster):
            if operation != "restart HA group":
                raise ValueError("Pacemaker owns this service.")
            output("pcs", "resource", "restart", "cxop-app")
        elif operation == "restart":
            output(*compose_command(stack, cluster), "restart", service)
        elif operation == "reload configuration":
            subprocess.run([*compose_command(stack, cluster), "up", "-d", "--no-build", "--no-deps",
                            "--force-recreate", service], check=True, timeout=180)
        else:
            raise ValueError("Unavailable service action.")
    else:
        raise ValueError("Unavailable service action.")


def services(stack, cluster=False):
    rows = []
    try:
        names = service_names(stack, cluster)
        if names:
            lines = output(*compose_command(stack, cluster), "ps", "--all", "--format", "json").strip()
            rows = json.loads(lines) if lines.startswith("[") else [json.loads(line) for line in lines.splitlines()]
    except subprocess.SubprocessError:
        names = [] if cluster else service_names(stack)
        unavailable = True
    else:
        unavailable = False
    states = []
    for name in dict.fromkeys([*names, *(r["Service"] for r in rows)]):
        instances = [r for r in rows if r["Service"] == name] or [{}]
        for row in instances:
            actions = []
            if name in names and name not in ("init", "backup") and row:
                actions = ["restart HA group"] if cluster_owned(name, cluster) else ["reload configuration", "restart"]
            states.append({"service": name, "container": row.get("Name", ""),
                           "state": row.get("State", "unknown" if unavailable else "not created"),
                           "actions": actions, "detail": row.get("Health") or row.get("Status") or "Awaiting startup"})
    for name, unit in UNITS.items():
        status = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=10)
        actions = {"docker": ["reload"] if cluster else ["reload", "restart"], "portal": ["restart"],
                   "backup-job": ["run now"] if (stack.parent / ".env").exists() else []}.get(name, [])
        states.append({"service": name, "state": status.stdout.strip() or "unknown", "detail": unit, "actions": actions})
    return states


def logs(stack, source, cluster=False):
    journal = ["journalctl", "--no-pager", "-o", "short-iso", "-n", "100"]
    if source in UNITS:
        return output(*journal, "-u", UNITS[source])[-64000:]
    if source in ("system", "kernel"):
        return output(*journal, *(["-k"] if source == "kernel" else []))[-64000:]
    if source not in service_names(stack, cluster):
        raise ValueError("Select a service configured on this node.")
    return output(*compose_command(stack, cluster), "logs", "--no-color", "--tail", "100", source)[-64000:]


def media(state, expected=None):
    """The hypervisor operator selects trusted installation media outside the guest."""
    device = Path("/dev/sr0")
    if not device.exists():
        raise ValueError("Attach the CXOP portal release ISO to the first optical drive.")
    with tempfile.TemporaryDirectory() as directory:
        mount = Path(directory)
        subprocess.run(["mount", "-t", "iso9660", "-o", "ro,nodev,nosuid,noexec", str(device), directory],
                       check=True, timeout=10)
        try:
            package = mount / "portal.deb"
            if package.is_symlink() or not package.is_file() or package.stat().st_size > 32 * 1024 * 1024:
                raise ValueError("This disc does not contain a supported portal package.")
            if output("dpkg-deb", "-f", str(package), "Package").strip() != PACKAGE:
                raise ValueError("Incorrect package identity.")
            version = output("dpkg-deb", "-f", str(package), "Version").strip()
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-[0-9]+", version):
                raise ValueError("Invalid release version.")
            with package.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            installed = f"{RELEASE['version']}-{RELEASE['build']}"
            newer = subprocess.run(["dpkg", "--compare-versions", version, "gt", installed]).returncode == 0
            if expected is not None:
                if not newer or expected != digest:
                    raise ValueError("Check the disc again and select a newer release.")
                target = state / "portal-update.deb"
                shutil.copyfile(package, target.with_suffix(".tmp"))
                target.with_suffix(".tmp").replace(target)
                subprocess.run(["systemd-run", "--collect", "--unit=cxop-portal-update",
                                "/usr/bin/dpkg", "--install", str(target)], check=True, timeout=15)
            return {"version": version, "sha256": digest, "newer": newer}
        finally:
            subprocess.run(["umount", directory], check=True, timeout=10)
