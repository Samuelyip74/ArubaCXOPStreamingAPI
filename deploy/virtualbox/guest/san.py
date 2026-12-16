"""Pacemaker-managed appliance on dedicated iSCSI data and SBD LUNs."""
import hashlib
import ipaddress
import json
import re
import shutil
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path
from xml.etree import ElementTree

import cluster
from cluster import command

MOUNT = Path("/srv/cxop-ha")
ROOT = MOUNT / "appliance"
AGENT = "/usr/lib/ocf/resource.d/cxop/appliance"
COROSYNC = Path("/etc/corosync/corosync.conf")
INITIATOR = Path("/etc/iscsi/initiatorname.iscsi")


def settings(data):
    initial = data["initial"]
    if initial not in ("active", "standby"):
        raise ValueError("Choose an initial role.")
    local = data["node1" if initial == "active" else "node2"]
    cfg = cluster.profile(dict(data, local=local))
    if any(not re.fullmatch("[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]", cfg[key]) for key in ("node1", "node2")):
        raise ValueError("Use distinct short lowercase hostnames.")
    if any(not re.fullmatch(r"/dev/disk/by-id/scsi-[a-zA-Z0-9_.:+-]+", cfg[k])
           for k in ("data_device", "sbd_device")):
        raise ValueError("Use whole iSCSI LUNs with persistent /dev/disk/by-id/scsi- names.")
    if not re.fullmatch(r"iqn\.[0-9]{4}-[0-9]{2}\.[a-zA-Z0-9.:-]{1,210}", data["target"]):
        raise ValueError("Enter the target IQN.")
    cfg["target"] = data["target"]
    for key in ("portal", "ip1", "ip2"):
        ip = ipaddress.IPv4Address(data[key])
        if ip.is_unspecified or ip.is_loopback or ip.is_multicast:
            raise ValueError("Supply routable node and storage IPv4 addresses.")
        cfg[key] = str(ip)
    vip = ipaddress.IPv4Interface(cfg["vip"])
    if "/" not in cfg["vip"] or len({cfg["ip1"], cfg["ip2"], cfg["portal"], str(vip.ip)}) != 4:
        raise ValueError("Use distinct node, storage and floating addresses with a VIP prefix.")
    if not re.fullmatch(r"/dev/watchdog[0-9]*", data["watchdog"]):
        raise ValueError("Enter a watchdog device.")
    if type(data["days"]) != int or not 1 <= data["days"] <= 3650:
        raise ValueError("Choose retention of 1 to 3650 days.")
    if data["grafana_port"] in (2224, 3260, 3121, 5403):
        raise ValueError("Choose a Grafana port outside the cluster and storage ports.")
    return dict(role="san", phase="configured", cluster=cfg, initial=initial, watchdog=data["watchdog"],
                days=data["days"], grafana_port=data["grafana_port"])


def signature(cfg):
    common = {k: v for k, v in cfg["cluster"].items() if k != "local"}
    common.update(days=cfg["days"], grafana_port=cfg["grafana_port"], uuid=cfg["uuid"])
    return hashlib.sha256(json.dumps(common, sort_keys=True).encode()).hexdigest()


def archive_sample():
    """Ubuntu installs a standalone Corosync example, never overwrite site configuration."""
    if not COROSYNC.exists():
        return
    conffiles = command("dpkg-query", "-W", "-f=${Conffiles}", "corosync")
    checksum = hashlib.md5(COROSYNC.read_bytes(), usedforsecurity=False).hexdigest()
    if not any(line.split() == [str(COROSYNC), checksum] for line in conffiles.splitlines()):
        raise ValueError("Existing Corosync configuration differs from the Ubuntu sample.")
    COROSYNC.rename(COROSYNC.with_suffix(".conf.cxop-example"))


def installed(cfg):
    c = cfg["cluster"]
    if COROSYNC.exists():
        raise ValueError("An existing Corosync configuration requires operator review.")
    if socket.gethostname() != c["local"]:
        command("hostnamectl", "set-hostname", c["local"])
    units = ("corosync.service", "pacemaker.service", "sbd.service")
    masks = [unit for unit in units if not Path("/run/systemd/system", unit).exists()]
    command("apt-get", "update")
    if masks:
        command("systemctl", "mask", "--runtime", *masks)
    try:
        command("apt-get", "install", "-y", "--no-install-recommends", *cluster.PACKAGES,
                "open-iscsi", "sg3-utils", "e2fsprogs")
    finally:
        if masks:
            command("systemctl", "unmask", "--runtime", *masks)
    command("systemctl", "disable", *units)
    archive_sample()
    # A cloned base image may ship an initiator name. Generate one per fresh VM.
    if any(Path("/sys/class/iscsi_session").glob("session*")) or any(Path("/etc/iscsi/nodes").glob("*")):
        raise ValueError("Existing iSCSI sessions or node definitions require operator review.")
    initiator = command("iscsi-iname").strip()
    if not initiator.startswith("iqn."):
        raise ValueError("Unable to generate a unique initiator name.")
    INITIATOR.write_text("InitiatorName=" + initiator + "\n")
    command("systemctl", "enable", "iscsid")
    command("systemctl", "restart", "iscsid")
    command("systemctl", "enable", "--now", "pcsd")
    command("systemctl", "enable", "open-iscsi")
    cfg["initiator"] = next((line.partition("=")[2] for line in INITIATOR.read_text().splitlines()
                             if line.startswith("InitiatorName=")), "")
    if not cfg["initiator"]:
        raise ValueError("Configure a unique iSCSI initiator IQN.")
    cfg["phase"] = "installed"


def connect(c):
    portal = c["portal"] + ":3260"
    node = ("iscsiadm", "-m", "node", "-T", c["target"], "-p", portal)
    if subprocess.run([*node, "-o", "show"], capture_output=True).returncode:
        command("iscsiadm", "-m", "discovery", "-t", "sendtargets", "-p", portal)
    command(*node, "-o", "update", "-n", "node.startup", "-v", "automatic")
    result = subprocess.run([*node, "--login"], capture_output=True, timeout=120)
    if result.returncode not in (0, 15):
        raise ValueError("iSCSI login failed. Check initiator ACLs and the target portal.")
    command("udevadm", "settle", "--timeout=60")
    paths = list(Path("/dev/disk/by-path").glob("ip-"+portal+"-iscsi-"+c["target"]+"-lun-*"))
    for key in ("data_device", "sbd_device"):
        dev = Path(c[key])
        if not dev.is_block_device() or not any(re.fullmatch(r"\d+", p.name.split("-lun-")[-1])
                                                and dev.samefile(p) for p in paths):
            raise ValueError("Both persistent devices must be whole LUNs on the selected iSCSI target.")
        if command("lsblk", "-nr", "-o", "MOUNTPOINTS", str(dev)).strip():
            raise ValueError("Remove any local mounts. Pacemaker must exclusively manage storage.")
    cluster.devices(c)
    return command("blkid", "-s", "UUID", "-o", "value", c["data_device"]).strip()


def password(data):
    value = data.get("password", "")
    if not isinstance(value, str) or not 12 <= len(value) <= 256 or any(x in value for x in "\n\r:\x00"):
        raise ValueError("Enter the shared pcsd password, 12 to 256 characters without line breaks or colons.")
    return value


def prepare(cfg, data, save):
    c = cfg["cluster"]
    password(data)
    if COROSYNC.exists():
        raise ValueError("Never reconfigure storage on an existing cluster.")
    cfg["uuid"] = connect(c)
    if not cfg["uuid"]:
        raise ValueError("Missing application filesystem UUID.")
    cluster.prepare_sbd(c, dict(password=data["password"], watchdog=cfg["watchdog"]), save)
    MOUNT.mkdir(parents=True, exist_ok=True)
    command("install", "-D", "-m", "0755", str(Path(__file__).with_name("appliance_agent.py")), AGENT)
    for unit in ("corosync", "sbd"):
        drop = Path("/etc/systemd/system", unit+".service.d", "cxop.conf")
        drop.parent.mkdir(parents=True, exist_ok=True)
        save(drop, "[Unit]\nWants=network-online.target open-iscsi.service\nAfter=network-online.target open-iscsi.service\n")
    drop = Path("/etc/systemd/system/pacemaker.service.d/cxop.conf")
    drop.parent.mkdir(parents=True, exist_ok=True)
    save(drop, "[Unit]\nWants=docker.service\nAfter=docker.service open-iscsi.service\n")
    command("systemctl", "daemon-reload")
    cfg["phase"] = "prepared"


def authenticate(name, ip, data):
    command("pcs", "host", "auth", name, "addr="+ip, "-u", "hacluster", stdin=password(data)+"\n")


def bootstrap(cfg, data, save, save_file):
    c = cfg["cluster"]
    if cfg["initial"] != "active" or cfg["phase"] not in ("prepared", "created"):
        raise ValueError("Only the initial Active can create the cluster.")
    if cfg["phase"] == "prepared":
        # Refuse a second bootstrap before a new cluster could mount an in-use LUN.
        listing = command("debugfs", "-R", "ls -p /", c["data_device"])
        entries = {row.split("/")[5] for row in listing.splitlines() if row.count("/") >= 6}
        if not {".", ".."} <= entries or entries - {".", "..", "lost+found", ""}:
            raise ValueError("Initial Active needs an empty ext4 filesystem. Join an existing cluster as Standby.")
        if COROSYNC.exists():
            raise ValueError("Cluster configuration already exists. Review it before recovery.")
        authenticate(c["node1"], c["ip1"], data)
        command("pcs", "cluster", "setup", "cxop", c["node1"], "addr="+c["ip1"], "--enable")
        cfg["phase"] = "created"
        save()
    if not online():
        cluster.prepare_sbd(c, {"watchdog": cfg["watchdog"]}, save_file)
        command("systemctl", "enable", "sbd")
        command("pcs", "cluster", "start", "--all", "--wait=120")
    command("systemctl", "is-active", "sbd")
    if not command("corosync-quorumtool", "-s").strip():
        raise ValueError("Cluster quorum is unavailable.")
    cluster.stage(c, False, appliance=signature(cfg))
    cluster.stage(c, True, appliance=signature(cfg))
    cfg["phase"] = "registered"


def online():
    return bool(shutil.which("pcs")) and subprocess.run(
        ["systemctl", "is-active", "--quiet", "pacemaker"], timeout=10).returncode == 0


def status(cfg):
    result = dict(owner="", members=[], eligible=[], paired=False, local_owner=False)
    if cfg["phase"] not in ("prepared", "created", "registered") or not online():
        return result
    c = cfg["cluster"]
    xml = ElementTree.fromstring(command("pcs", "status", "xml"))
    options = xml.find("./summary/cluster_options")
    if options is None or options.get("stonith-enabled") != "true" or options.get("maintenance-mode") == "true":
        return result
    fence = xml.find(".//resource[@id='cxop-fence']")
    if fence is None or fence.get("role") != "Started" or fence.get("failed") == "true":
        return result
    nodes = xml.findall(".//nodes/node")
    result["members"] = [n.get("name") for n in nodes]
    result["eligible"] = [n.get("name") for n in nodes if n.get("online") == "true"
                          and all(n.get(k) != "true" for k in ("unclean", "standby", "maintenance", "pending"))]
    result["paired"] = set(result["eligible"]) == {c["node1"], c["node2"]}
    owners = set()
    for resource in ("cxop-fs", "cxop-ip", "cxop-app"):
        r = xml.find(f".//resource[@id='{resource}']")
        if (r is None or r.get("role") != "Started" or r.get("failed") == "true"
                or r.get("managed") != "true" or r.get("blocked") == "true"):
            return result
        hosts = r.findall("node")
        if len(hosts) != 1:
            return result
        owners.add(hosts[0].get("name"))
    if len(owners) == 1 and owners.issubset(result["eligible"]):
        result["owner"] = owners.pop()
        result["local_owner"] = result["owner"] == c["local"] and mounted(cfg)
    return result


def mounted(cfg):
    device = Path(cfg["cluster"]["data_device"])
    return MOUNT.is_mount() and device.is_block_device() and MOUNT.stat().st_dev == device.stat().st_rdev


@contextmanager
def exclusive(state):
    import fcntl
    with (state/"san.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def operate(cfg, data, path, save):
    if data.get("confirmed") is not True:
        raise ValueError("Confirm the displayed prerequisites.")
    step = data.get("step")
    c = cfg["cluster"]
    def persist():
        save(path, json.dumps(cfg))
    if step == "install" and cfg["phase"] == "configured":
        installed(cfg)
    elif step == "prepare" and cfg["phase"] == "installed":
        prepare(cfg, data, save)
    elif step == "start":
        bootstrap(cfg, data, persist, save)
    elif step == "join":
        current = status(cfg)
        if (cfg["initial"] != "active" or not current["local_owner"]
                or current["members"] != [c["node1"]] or data.get("signature") != signature(cfg)):
            raise ValueError("Verify the running initial owner and the prepared Standby profile code.")
        watchdog = data.get("watchdog", "")
        if not re.fullmatch(r"/dev/watchdog[0-9]*", watchdog):
            raise ValueError("Enter the tested Standby watchdog path.")
        authenticate(c["node2"], c["ip2"], data)
        command("pcs", "cluster", "node", "add", c["node2"], "addr="+c["ip2"],
                "watchdog="+watchdog, "device="+c["sbd_device"], "--enable", "--start", "--wait=180")
        cluster.cluster_config(c)
    elif step == "test":
        current = status(cfg)
        if not current["paired"] or not current["local_owner"]:
            raise ValueError("Run the drill on the current owner with both nodes online and eligible.")
        peer = c["node2"] if c["local"] == c["node1"] else c["node1"]
        try:
            command("pcs", "node", "standby", c["local"], "--wait=480")
            if status(cfg)["owner"] != peer:
                raise ValueError("The peer has not taken over. Review cluster status.")
        finally:
            command("pcs", "node", "unstandby", c["local"], "--wait=180")
        if status(cfg)["owner"] != peer:
            raise ValueError("Ownership changed during verification. Review cluster status.")
    else:
        raise ValueError("Stage unavailable on this node.")
    persist()
