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


def service_names(stack):
    import yaml
    return list(yaml.safe_load(stack.read_text())["services"]) if stack.exists() else []


def services(stack):
    names = service_names(stack)
    rows = []
    if names:
        lines = output("docker", "compose", "-p", "cxop-laptop", "-f", str(stack),
                       "ps", "--all", "--format", "json").strip()
        rows = json.loads(lines) if lines.startswith("[") else [json.loads(line) for line in lines.splitlines()]
    by_service = {row["Service"]: row for row in rows}
    states = []
    for name in names:
        row = by_service.get(name, {})
        states.append({"service": name, "state": row.get("State", "not created"),
                       "detail": row.get("Health") or row.get("Status") or "Awaiting workspace import"})
    portal = subprocess.run(["systemctl", "is-active", "cxop-portal.service"], capture_output=True,
                            text=True, timeout=10)
    return [{"service": "portal", "state": portal.stdout.strip() or "unknown", "detail": "systemd"}] + states


def logs(stack, source):
    if source == "portal" or source == "update":
        unit = "cxop-portal.service" if source == "portal" else "cxop-portal-update.service"
        return output("journalctl", "--no-pager", "-o", "short-iso", "-n", "100", "-u", unit)
    if source not in service_names(stack):
        raise ValueError("Select a service configured on this node.")
    return output("docker", "compose", "-p", "cxop-laptop", "-f", str(stack),
                  "logs", "--no-color", "--tail", "100", source)[-64000:]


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
