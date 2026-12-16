"""Commission the production Pacemaker profile. Never format, mount or fence a disk here."""
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from xml.etree import ElementTree


PACKAGES = ("pacemaker", "pacemaker-cli-utils", "corosync", "pcs", "resource-agents-base", "resource-agents-extra",
            "sbd", "fence-agents-sbd")
AGENT = "/usr/lib/ocf/resource.d/cxop/stack"


def command(*args, stdin=None, cwd=None):
    result = subprocess.run(args, input=stdin or "", capture_output=True, text=True, timeout=900,
                            cwd=cwd, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    if result.returncode:
        raise ValueError(f"{args[0]} failed during {args[1]}. Check the node journal and HA prerequisites.")
    return result.stdout


def profile(data):
    cfg = {k: data[k] for k in ("node1", "node2", "local", "data_device", "sbd_device", "vip", "dns", "timeout")}
    for key in ("node1", "node2", "dns"):
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}", cfg[key]):
            raise ValueError("Enter valid node and service DNS names.")
    if cfg["local"] not in (cfg["node1"], cfg["node2"]) or len({cfg["dns"], cfg["node1"], cfg["node2"]}) != 3:
        raise ValueError("Select the local node and distinct node and service names.")
    for key in ("data_device", "sbd_device"):
        if not re.fullmatch(r"/dev/disk/by-id/[A-Za-z0-9_.:+-]+", cfg[key]):
            raise ValueError("Use persistent /dev/disk/by-id/ paths for both shared devices.")
    if cfg["data_device"] == cfg["sbd_device"] or not re.fullmatch(r"[1-9][0-9]{0,4}s", cfg["timeout"]):
        raise ValueError("Use distinct shared devices and a measured fencing timeout in seconds, such as 120s.")
    vip = ipaddress.IPv4Interface(cfg["vip"])
    if vip.ip.is_multicast or vip.ip.is_loopback or vip.ip.is_unspecified:
        raise ValueError("Enter the reserved service IPv4 address and prefix.")
    return cfg


def devices(cfg):
    data, fence = (Path(cfg[key]) for key in ("data_device", "sbd_device"))
    if not all(p.is_block_device() for p in (data, fence)) or data.samefile(fence):
        raise ValueError("Attach separate prepared shared data and fencing devices.")
    if command("blkid", "-s", "TYPE", "-o", "value", str(data)).strip() != "ext4":
        raise ValueError("The application device must contain the prepared ext4 filesystem.")
    header = command("sbd", "-d", str(fence), "dump")
    wait = re.search(r"Timeout\s*\(msgwait\)\s*:\s*(\d+)", header)
    if not wait or int(cfg["timeout"][:-1]) < 2 * int(wait[1]):
        raise ValueError("Fencing timeout must be at least twice the SBD message-wait time.")
    slots = {row.split()[1] for row in command("sbd", "-d", str(fence), "list").splitlines() if len(row.split()) >= 2}
    if not {cfg["node1"], cfg["node2"]} <= slots:
        raise ValueError("Both node slots must exist on the selected SBD device.")


def cluster_config(cfg):
    xml = ElementTree.fromstring(command("cibadmin", "--query"))
    nodes = {n.get("uname") for n in xml.findall("./configuration/nodes/node")}
    if nodes != {cfg["node1"], cfg["node2"]}:
        raise ValueError("The active cluster membership differs from the selected nodes.")
    status = ElementTree.fromstring(command("pcs", "status", "xml"))
    online = {n.get("name") for n in status.findall(".//nodes/node")
              if n.get("online") == "true" and n.get("unclean") != "true" and n.get("standby") != "true"}
    if nodes != online:
        raise ValueError("Both selected nodes must be online and eligible before continuing.")
    return xml


def prepare_sbd(cfg, data, save):
    watchdog = data.get("watchdog", "")
    if not re.fullmatch(r"/dev/watchdog[0-9]*", watchdog) or not Path(watchdog).is_char_device():
        raise ValueError("Select the tested hardware watchdog device for this node.")
    path = Path("/etc/default/sbd")
    values = {"SBD_DEVICE": cfg["sbd_device"], "SBD_WATCHDOG_DEV": watchdog, "SBD_PACEMAKER": "yes"}
    old = path.read_text() if path.exists() else ""
    if subprocess.run(["systemctl", "is-active", "--quiet", "sbd"]).returncode == 0:
        for key in ("SBD_DEVICE", "SBD_WATCHDOG_DEV"):
            if not re.search(rf"^{key}=[\"']?{re.escape(values[key])}[\"']?\s*$", old, re.M):
                raise ValueError("Active SBD configuration differs. Verify the running cluster before continuing.")
    else:
        lines = [line for line in old.splitlines() if line.partition("=")[0] not in values]
        lines.extend(f'{key}="{value}"' for key, value in values.items())
        save(path, "\n".join(lines)+"\n")
    password = data.get("password", "")
    if password:
        if not 12 <= len(password) <= 256 or any(c in password for c in "\r\n\x00:"):
            raise ValueError("Use a pcsd password of 12 to 256 characters without colons or line breaks.")
        command("chpasswd", stdin="hacluster:"+password+"\n")


def stage(cfg, activate, appliance=None):
    """Publish a CIB diff, preventing concurrent unrelated CIB changes from being overwritten."""
    with tempfile.TemporaryDirectory() as tmp:
        original, staged = (str(Path(tmp) / name) for name in ("before.xml", "after.xml"))
        command("pcs", "cluster", "cib", original)
        shutil.copyfile(original, staged)
        xml = ElementTree.parse(original)
        expected_nodes = {cfg["node1"]} if appliance else {cfg["node1"], cfg["node2"]}
        if {n.get("uname") for n in xml.findall("./configuration/nodes/node")} != expected_nodes:
            raise ValueError("The cluster membership has changed.")
        def pcs(*args):
            command("pcs", "-f", staged, *args)
        fence = xml.find(".//primitive[@id='cxop-fence']")
        if fence is not None:
            params = {n.get("name"): n.get("value") for n in fence.findall("./instance_attributes/nvpair")}
            if (fence.get("class") != "stonith" or fence.get("type") != "fence_sbd"
                    or params.get("devices") != cfg["sbd_device"]
                    or set(params.get("pcmk_host_list", "").split()) != {cfg["node1"], cfg["node2"]}):
                raise ValueError("Existing fence resource differs from the selected SBD configuration.")
        if not activate:
            if appliance:
                pcs("property", "set", "no-quorum-policy=stop", "startup-fencing=true")
            pcs("property", "set", "stonith-enabled=true", "stonith-timeout=" + cfg["timeout"])
            if fence is None:
                pcs("stonith", "create", "cxop-fence", "fence_sbd", "devices="+cfg["sbd_device"],
                    "pcmk_host_list="+cfg["node1"]+" "+cfg["node2"])
        else:
            if fence is None or xml.find(".//cluster_property_set/nvpair[@name='stonith-enabled'][@value='true']") is None:
                raise ValueError("Enable and test the configured SBD fence before activation.")
            vip = ipaddress.IPv4Interface(cfg["vip"])
            agent = "appliance" if appliance else "stack"
            group = xml.find(".//group[@id='cxop-service']")
            if group is not None:
                resources = group.findall("primitive")
                identity = [(r.get("id"), r.get("provider"), r.get("type")) for r in resources]
                expected = [("cxop-fs", "heartbeat", "Filesystem"), ("cxop-ip", "heartbeat", "IPaddr2"),
                            ("cxop-app", "cxop", agent)]
                if identity == expected and (not appliance or resources[2].find(
                        f"./instance_attributes/nvpair[@name='profile'][@value='{appliance}']") is not None):
                    fs, ip = [{n.get("name"): n.get("value") for n in r.findall("./instance_attributes/nvpair")}
                              for r in resources[:2]]
                    if (fs.get("device") == cfg["data_device"] and fs.get("directory") == "/srv/cxop-ha"
                            and fs.get("fstype") == "ext4" and ip.get("ip") == str(vip.ip)
                            and ip.get("cidr_netmask") == str(vip.network.prefixlen)):
                        return
                raise ValueError("The existing service group differs from the commissioning profile.")
            pcs("resource", "create", "cxop-fs", "ocf:heartbeat:Filesystem", "device="+cfg["data_device"],
                "directory=/srv/cxop-ha", "fstype=ext4", "op", "monitor", "interval=20s")
            pcs("resource", "create", "cxop-ip", "ocf:heartbeat:IPaddr2", "ip="+str(vip.ip),
                "cidr_netmask="+str(vip.network.prefixlen), "op", "monitor", "interval=10s")
            pcs("resource", "create", "cxop-app", "ocf:cxop:"+agent,
                *(["profile="+appliance] if appliance else []),
                "op", "start", "timeout=360s" if appliance else "timeout=240s",
                "op", "stop", "timeout=300s" if appliance else "timeout=180s", "on-fail=fence", "op", "monitor", "interval=15s", "timeout=30s",
                "meta", "migration-threshold=1", "failure-timeout=120s", "resource-stickiness=100")
            pcs("resource", "group", "add", "cxop-service", "cxop-fs", "cxop-ip", "cxop-app")
            pcs("constraint", "location", "cxop-service", "prefers", cfg["node1"]+"=10")
        command("pcs", "cluster", "cib-push", staged, "diff-against="+original)


def commission(data, state, app, save):
    step = data.get("step")
    path = state / "settings.json"
    settings = json.loads(path.read_text()) if path.exists() else {}
    if step == "prepare":
        cfg = profile(data)
        if settings and settings.get("phase") != "preparing" and cfg != settings.get("cluster"):
            raise ValueError("Deployment identity is already reserved on this node.")
        if settings.get("phase") not in (None, "preparing", "packages installed"):
            raise ValueError("This node has already completed package preparation.")
        if socket.gethostname() != cfg["local"]:
            if shutil.which("pcs") or Path("/etc/corosync/corosync.conf").exists():
                raise ValueError("Select the actual hostname of the existing cluster node.")
            command("hostnamectl", "set-hostname", cfg["local"])
        settings = dict(role="cluster", cluster=cfg, phase="preparing", grafana_port=data.get("grafana_port", settings.get("grafana_port", 3000)))
        save(path, json.dumps(settings))
        command("cp", "-an", str(app / "portal/production") + "/.", str(app))
        command("apt-get", "update")
        units = ["corosync.service", "pacemaker.service", "sbd.service"]
        fresh = not shutil.which("corosync")
        masks = [u for u in units if fresh and not Path("/run/systemd/system", u).exists()]
        if masks:
            command("systemctl", "mask", "--runtime", *masks)
        try:
            command("apt-get", "install", "-y", "--no-install-recommends", *PACKAGES)
        finally:
            if masks:
                command("systemctl", "unmask", "--runtime", *masks)
        command("systemctl", "enable", "--now", "pcsd")
        settings["phase"] = "packages installed"
    else:
        cfg = settings.get("cluster")
        if not cfg:
            raise ValueError("Prepare this node first.")
        devices(cfg)
        if step == "node" and settings["phase"] in ("packages installed", "node ready"):
            if not (app / ".env").is_file() or not (app / "site/workspaces.json").is_file():
                raise ValueError("Install the production site profile, private .env and workspace credentials on both nodes.")
            if (state / "grafana-password").is_file():
                env = app / ".env"
                lines = [line for line in env.read_text().splitlines()
                         if line.partition("=")[0].strip() not in {"GRAFANA_PORT", "GRAFANA_ADMIN_PASSWORD"}]
                lines += ["GRAFANA_PORT=" + str(settings.get("grafana_port", 3000)),
                          "GRAFANA_ADMIN_PASSWORD=" + (state / "grafana-password").read_text()]
                save(env, "\n".join(lines) + "\n")
            prepare_sbd(cfg, data, save)
            command("python3", "tools/workspaces.py", "site/workspaces.json", "--ha-service-host", cfg["dns"], cwd=app)
            for filename in ("inventory.json", "scrape.yml", "haproxy.cfg"):
                (app / ".workspace-build" / filename).chmod(0o644)
            command("install", "-D", "-m", "0755", str(app / "deploy/ha/stack"), AGENT)
            Path("/srv/cxop-ha").mkdir(exist_ok=True)
            compose = ["docker", "compose", "-f", "compose.yaml", "-f", ".workspace-build/compose.json"]
            command(*compose, "--profile", "ha-active", "config", "-q", cwd=app)
            command(*compose, "--profile", "ha-active", "build", cwd=app)
            command(*compose, "up", "-d", "storage", "gateway", "admin-guide", cwd=app)
            command(AGENT, "validate-all")
            command("systemctl", "enable", "sbd")
            settings["phase"] = "node ready"
        elif step == "bootstrap" and cfg["local"] == cfg["node1"] and settings["phase"] == "node ready":
            if data.get("confirmed") is not True:
                raise ValueError("Confirm node preparation and tested watchdogs on both hosts.")
            password = data.get("password", "")
            if not password or len(password) > 256 or any(c in password for c in "\r\n\x00"):
                raise ValueError("Enter the pcsd hacluster password configured on both nodes.")
            command("pcs", "host", "auth", cfg["node1"], cfg["node2"], "-u", "hacluster", stdin=password+"\n")
            command("pcs", "cluster", "setup", "cxop", cfg["node1"], cfg["node2"], "--enable", "--start", "--wait=120")
        elif step in ("fence", "activate") and cfg["local"] == cfg["node1"]:
            if settings["phase"] not in (("node ready", "fence configured") if step == "fence" else ("fence configured",)):
                raise ValueError("Complete the previous commissioning stage first.")
            command("systemctl", "is-active", "sbd")
            cluster_config(cfg)
            if data.get("confirmed") is not True:
                raise ValueError("Confirm the prerequisites shown for this stage.")
            stage(cfg, step == "activate")
            settings["phase"] = "group registered" if step == "activate" else "fence configured"
        else:
            raise ValueError("This stage is unavailable on the selected node.")
    save(path, json.dumps(settings))
