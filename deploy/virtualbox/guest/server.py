"""Administration service for the two-node, isolated VirtualBox emulator profile."""
import base64
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from urllib.parse import parse_qs, urlsplit

import yaml

import cluster
import handoff
import san
import backup_settings
import operations
import workspaces

APP = Path("/opt/cxop")
STATE = Path("/var/lib/cxop")
SETTINGS = STATE / "settings.json"
MANIFEST = STATE / "workspace.json"
STACK = APP / "appliance-compose.yaml"
TEMPLATE = APP / "config/emulator/workspaces.json"
LOCK = threading.Lock()
NET = Path("/etc/netplan/91-cxop-management.yaml")
PENDING = STATE / "network-previous"
CERT = STATE / "portal.crt"
KEY = STATE / "portal.key"


def run(*args):
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL, timeout=600)


def save(path, data):
    temp = path.with_suffix(path.suffix + ".new")
    temp.write_text(data)
    temp.replace(path)


def state():
    return json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}


def validate_password(value):
    if not re.fullmatch(r"[a-zA-Z0-9_.@+!-]{4,96}", value):
        raise ValueError("Use 4–96 letters, digits or _.@+!- for the Grafana password.")


def authorized(header):
    try:
        user, password = base64.b64decode(header.removeprefix("Basic "), validate=True).decode().split(":", 1)
    except (ValueError, UnicodeError):
        return False
    stored = STATE / "login"
    salt, digest = stored.read_text().split()
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return user == "admin" and hmac.compare_digest(actual.hex(), digest)


def validate_portal_password(value):
    if not isinstance(value, str) or not 4 <= len(value) <= 96:
        raise ValueError("Enter a portal administrator password of 4 to 96 characters.")


def password_file(password, filename="login"):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    save(STATE / filename, salt.hex() + " " + digest.hex())


def compose(*args):
    run("docker", "compose", "-p", "cxop-laptop", "-f", str(STACK), *args)


def grafana_port(value):
    if type(value) != int or not 1 <= value <= 65535 or value in {22, 8443, 8444, 8428, 9443}:
        raise ValueError("Choose a Grafana TCP port from 1 to 65535 that is available on this node.")
    return value


def validate_node(cfg):
    cfg = cfg.copy()
    grafana_port(cfg.pop("grafana_port", 3000))
    if cfg.get("role") == "handoff":
        handoff.validate(cfg)
        if type(cfg["days"]) != int or not 1 <= cfg["days"] <= 3650:
            raise ValueError("Choose a retention period of 1 to 3650 days.")
        return None, None
    if cfg.get("role") == "standalone":
        if set(cfg) != {"role", "days"} or type(cfg["days"]) is not int or not 1 <= cfg["days"] <= 3650:
            raise ValueError("Standalone requires retention of 1 to 3650 days.")
        return None, None
    if set(cfg) != {"role", "address", "peer", "days"} or type(cfg["days"]) is not int:
        raise ValueError("Invalid node configuration.")
    role = cfg["role"]
    if role not in ("vm1", "vm2") or not 1 <= cfg["days"] <= 3650:
        raise ValueError("Select a node and a retention period of 1–3650 days.")
    local, peer = (ipaddress.IPv4Interface(cfg[k]) for k in ("address", "peer"))
    if local.network != peer.network or local.ip == peer.ip or not local.ip.is_private:
        raise ValueError("Use distinct private replication IPs in the same subnet.")
    return local, peer


def workspace_paths(cfg):
    if cfg.get("role") == "san":
        return san.ROOT, san.ROOT / "workspace.json"
    if cfg.get("role") == "handoff":
        return handoff.ROOT, handoff.ROOT / "workspace.json"
    return STATE, MANIFEST


def configure(cfg, network_settings=True, pacemaker=False):
    managed = cfg["role"] == "san"
    if managed:
        if not pacemaker or not san.mounted(cfg):
            raise ValueError("Only Pacemaker can start this appliance.")
        local, peer = None, None
    else:
        local, peer = validate_node(cfg)
    root, manifest_path = workspace_paths(cfg)
    planned = cfg["role"] == "handoff"
    if planned and not handoff.owns(cfg):
        raise ValueError("Start the application on the current disk owner first.")
    role = "standalone" if planned or managed else cfg["role"]
    password = (STATE / "grafana-password").read_text()
    save(APP / ".env", f"GRAFANA_ADMIN_PASSWORD={password}\nDEMO_VM_RETENTION_PERIOD={cfg['days']}d\n"
         f"EMULATOR_WORKSPACES_FILE={manifest_path if manifest_path.exists() else TEMPLATE}\n")
    if network_settings and peer:
        path = Path("/etc/netplan/92-cxop-peer.yaml")
        save(path, yaml.safe_dump({"network": {"version": 2, "ethernets": {
            "enp0s8": {"addresses": [str(local)], "optional": True}}}}))
        run("netplan", "apply")
        run("hostnamectl", "set-hostname", "cxop-" + role)
    spec = yaml.safe_load((APP / "compose.emulator.yaml").read_text())
    services = spec["services"]
    if role == "vm2":
        storage = services["storage2"]
        storage["ports"] = [f"{local.ip}:8428:8428"]
        storage["command"] = [item for item in storage["command"] if "promscrape" not in item]
        storage["volumes"] = ["replica2:/storage"]
        spec["services"] = {"storage2": storage}
    else:
        services.pop("storage2")
        gateway = services["gateway"]
        gateway["depends_on"].pop("storage2")
        conf = (APP / "config/emulator/gateway/haproxy.cfg").read_text()
        if peer:
            conf = conf.replace("storage2:8428", f"{peer.ip}:8428")
        else:
            conf = conf.partition("\nbackend second\n")[0] + "\n"
            conf = conf.replace("    use_backend second if { hdr(host) -i vm2:8443 }\n", "")
            gateway["networks"]["default"]["aliases"] = ["vm1"]
            spec["volumes"].pop("replica2")
        gateway_file = APP / "appliance-gateway.cfg"
        if not gateway_file.exists() or gateway_file.read_text() != conf:
            save(gateway_file, conf)
        gateway["volumes"][0] = "./appliance-gateway.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro"
        os.chmod(APP / "appliance-gateway.cfg", 0o644)
        grafana = services["grafana"]
        grafana["ports"] = [f"{cfg.get('grafana_port', 3000)}:3000"]
        grafana["environment"].update(GF_AUTH_ANONYMOUS_ENABLED="false", GF_SERVER_PROTOCOL="https",
                                      GF_SERVER_CERT_FILE="/tls/server.crt", GF_SERVER_CERT_KEY="/tls/server.key")
        grafana["volumes"] += [f"{CERT}:/tls/server.crt:ro", f"{STATE}/grafana.key:/tls/server.key:ro"]
        if planned or managed or manifest_path.exists():
            sources = json.loads(manifest_path.read_text()) if manifest_path.exists() else []
            workspaces.render(spec, APP, root, sources, json.loads(TEMPLATE.read_text())[0])
        # HAProxy resolves storage1 at startup. A new scrape file recreates
        # storage1 with a potentially different IP, so refresh the gateway too.
        scrape = services["storage1"]["volumes"][1]
        gateway["labels"] = {"io.cxop.scrape": hashlib.sha256(scrape.encode()).hexdigest()}
    for name, service in spec["services"].items():
        if role == "standalone" and (name == "collector" or name.startswith("collector-")):
            service["environment"].pop("VM2_HOST", None)
            service["environment"]["CXOP_STANDALONE"] = "true"
            service["volumes"].append(f"{APP}/portal/production/cxop:/app/cxop:ro")
        if name != "init":
            service["restart"] = "unless-stopped"
    if managed:
        handoff.bind_volumes(spec, root)
        vip = str(ipaddress.IPv4Interface(cfg["cluster"]["vip"]).ip)
        grafana["ports"] = [f"{vip}:{cfg['grafana_port']}:3000"]
    elif planned:
        handoff.bind_volumes(spec)
    save(STACK, yaml.safe_dump(spec))
    compose("config", "-q")
    if planned or managed:
        compose("up", "-d", "--no-build", "--remove-orphans", "--wait", "--wait-timeout", "150")
        if managed:
            handoff.wait_for_grafana(cfg["grafana_port"], CERT, timeout=140, host=vip)
            return
        handoff.wait_for_grafana(cfg["grafana_port"], CERT)
        cfg["phase"] = "running"
    elif role == "vm2" or MANIFEST.exists():
        compose("up", "-d", "--no-build", "--remove-orphans")
    save(SETTINGS, json.dumps(cfg))


def restore_network():
    if PENDING.exists():
        before = PENDING.read_text()
        if before:
            save(NET, before)
        else:
            NET.unlink(missing_ok=True)
        run("netplan", "apply")
        PENDING.unlink()


def network_settings(data):
    setting = {"dhcp4": True}
    if data.get("address"):
        addr = ipaddress.IPv4Interface(data["address"])
        gateway = ipaddress.IPv4Address(data["gateway"])
        if gateway not in addr.network:
            raise ValueError("Gateway must be in the management subnet.")
        dns = [str(ipaddress.IPv4Address(x.strip())) for x in data["dns"].split(",")]
        setting = {"dhcp4": False, "addresses": [str(addr)], "routes": [{"to": "default", "via": str(gateway)}],
                   "nameservers": {"addresses": dns}}
    return setting


def network(data):
    if PENDING.exists():
        raise ValueError("Confirm the pending address change or wait for rollback.")
    setting = network_settings(data)
    save(PENDING, NET.read_text() if NET.exists() else "")
    save(NET, yaml.safe_dump({"network": {"version": 2, "ethernets": {"uplink": setting}}}))
    def revert():
        with LOCK:
            restore_network()
    timer = threading.Timer(120, revert)
    timer.daemon = True
    timer.start()
    run("netplan", "apply")


def validate_manifest(manifest):
    workspaces.validate(manifest, json.loads(TEMPLATE.read_text())[0])


def recover_workspace():
    root, manifest_path = workspace_paths(state())
    pending = root / "workspace-pending.json"
    if pending.exists():
        previous = json.loads(pending.read_text())
        save(root / "workspace-bindings.json", json.dumps(previous["bindings"]))
        if previous["manifest"] is None:
            if state().get("role") != "san" and STACK.exists():
                compose("down")
            manifest_path.unlink(missing_ok=True)
        else:
            save(manifest_path, json.dumps(previous["manifest"]))
        if state().get("role") != "san":
            configure(state(), network_settings=False)
        pending.unlink()


def manage_workspace(data, test):
    root, manifest_path = workspace_paths(state())
    incoming = data.get("manifest", json.loads(TEMPLATE.read_text()))
    if isinstance(incoming, dict):
        incoming = [incoming]
    validate_manifest(incoming)
    previous = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    merged = {s["id"]: s for s in previous or []}
    merged.update({s["id"]: s for s in incoming})
    manifest = list(merged.values())
    validate_manifest(manifest)
    creds = data.get("credentials", {})
    if not isinstance(creds, dict) or set(creds) - {s["id"] for s in incoming if "simulation" not in s}:
        raise ValueError("Choose credentials matching a live workspace.")
    refs = workspaces.bindings(root)
    pending = root / "workspace-pending.json"
    if pending.exists():
        raise ValueError("Restart the portal to recover the previous workspace configuration.")
    try:
        for source in incoming:
            if "simulation" not in source:
                workspaces.prepare(root, source, creds.get(source["id"], {}), refs)
                if test or source.get("stream_enabled"):
                    workspaces.probe(root, source, refs, test)
        if test:
            return
        save(pending, json.dumps({"manifest": previous, "bindings": workspaces.bindings(root)}))
        try:
            save(root / "workspace-bindings.json", json.dumps(refs))
            save(manifest_path, json.dumps(manifest))
            os.chmod(manifest_path, 0o644)
            if state().get("role") != "san":
                configure(state(), network_settings=False)
        except Exception:
            recover_workspace()
            raise
        pending.unlink()
    finally:
        if not pending.exists():
            workspaces.collect_unused(root, workspaces.bindings(root))


def backup():
    cfg = state()
    if not cfg:
        raise ValueError("Commission this node before creating a backup.")
    if cfg["role"] == "handoff":
        raise ValueError("Back up the released application disk while offline.")
    if cfg["role"] in ("cluster", "san"):
        raise ValueError("Use the cluster backup procedure in the Administrator Guide.")
    return {"format": "cxop-settings-v1", "node": cfg,
            "workspace": json.loads(MANIFEST.read_text()) if MANIFEST.exists() else None}


def restore(payload):
    before = backup()
    if payload.get("format") != before["format"] or set(payload) != set(before):
        raise ValueError("Choose a CXOP configuration backup.")
    cfg = payload["node"]
    validate_node(cfg)
    if cfg["role"] != before["node"]["role"]:
        raise ValueError("The backup belongs to a different node role.")
    manifest = payload["workspace"]
    if manifest is not None:
        if cfg["role"] not in ("vm1", "standalone"):
            raise ValueError("A replica cannot import a workspace.")
        validate_manifest(manifest)
        for source in manifest:
            if "simulation" not in source:
                workspaces.config_dir(STATE, source, workspaces.bindings(STATE))
    elif before["workspace"] is not None:
        raise ValueError("This backup predates workspace commissioning. Restore it on a fresh node.")
    save(STATE / "before-restore.json", json.dumps(before))
    pending = STATE / "restore-pending.json"
    save(pending, json.dumps(before))
    try:
        apply_backup(payload)
    except Exception:
        recover_restore()
        raise
    pending.unlink()


def recover_restore():
    pending = STATE / "restore-pending.json"
    if pending.exists():
        apply_backup(json.loads(pending.read_text()))
        pending.unlink()


def apply_backup(snapshot):
    workspace = snapshot["workspace"]
    if workspace is None:
        if MANIFEST.exists():
            compose("down")
        MANIFEST.unlink(missing_ok=True)
    else:
        save(MANIFEST, json.dumps(workspace))
        os.chmod(MANIFEST, 0o644)
    configure(snapshot["node"])
    if workspace is not None:
        compose("up", "-d", "--no-build", "--force-recreate")


def action(path, data):
    cfg = state()
    management = data.get("management") if path in ("/api/setup", "/api/ha") and not cfg else None
    if management is not None:
        network_settings(management)
        if PENDING.exists():
            raise ValueError("Confirm the pending address change before commissioning.")
    if cfg.get("role") == "san":
        if path == "/api/san":
            if PENDING.exists():
                raise ValueError("Confirm management networking first.")
            return san.operate(cfg, data, SETTINGS, save)
        if path in ("/api/import", "/api/test-workspace"):
            test = path == "/api/test-workspace"
            with san.exclusive(STATE):
                if not san.status(cfg)["local_owner"]:
                    raise ValueError("Only the current Pacemaker owner can manage workspaces.")
                manage_workspace(data, test)
            if not test:
                san.command("pcs", "resource", "restart", "cxop-app", "--wait=720")
            return
        if path not in ("/api/password", "/api/confirm"):
            raise ValueError("Pacemaker controls this appliance. Use the cluster workflow.")
    if cfg.get("role") == "handoff":
        if path == "/api/handoff":
            if PENDING.exists() or data.get("confirmed") is not True:
                raise ValueError("Confirm network settings and the disk handoff prerequisites.")
            if data.get("operation") == "release":
                handoff.release(cfg, compose if STACK.exists() else None, run, save)
                cfg["phase"] = "released"
                save(SETTINGS, json.dumps(cfg))
                STACK.unlink(missing_ok=True)
            elif data.get("operation") == "start":
                handoff.claim(cfg, run, save)
                recover_workspace()
                configure(cfg)
            else:
                raise ValueError("Choose start or release.")
            return
        if path in ("/api/import", "/api/test-workspace"):
            if cfg["phase"] != "running" or not handoff.owns(cfg):
                raise ValueError("Manage workspaces on the running owner.")
            return manage_workspace(data, path == "/api/test-workspace")
        if path in ("/api/setup", "/api/service-action", "/api/backup-settings", "/api/restore"):
            raise ValueError("Use System Settings for planned HA operations.")
    if path == "/api/backup-settings":
        if not cfg:
            raise ValueError("Commission this node before scheduling backups.")
        return backup_settings.update(STATE, data)
    first_setup = not cfg and (path == "/api/setup" or (path == "/api/ha" and data.get("step") == "prepare"))
    if first_setup:
        validate_portal_password(data.get("portal_password"))
    if path == "/api/ha":
        if cfg and cfg["role"] != "cluster":
            raise ValueError("Deployment mode is fixed after commissioning.")
        if data.get("step") == "prepare" and (not cfg or "grafana" in data):
            cluster.profile(data)
            grafana_port(data.get("grafana_port", 3000))
            validate_password(data["grafana"])
            save(STATE / "grafana-password", data["grafana"])
        pending_login = STATE / "firstboot-login"
        if first_setup:
            password_file(data["portal_password"], pending_login.name)
        cluster.commission(data, STATE, APP, save)
        rotated = data.get("step") == "prepare" and pending_login.exists()
        if rotated:
            pending_login.replace(STATE / "login")
        if management is not None and (management.get("address") or NET.exists()):
            network(management)
        return {"portal_password_changed": rotated}
    if path == "/api/setup":
        if cfg and cfg["role"] != data["role"]:
            raise ValueError("Node identity is fixed after commissioning.")
        if not cfg:
            validate_password(data["grafana"])
        if data["role"] == "san":
            grafana_port(data["grafana_port"])
            new = san.settings(data)
            save(STATE / "grafana-password", data["grafana"])
            password_file(data["portal_password"])
            save(SETTINGS, json.dumps(new))
            if management is not None and (management.get("address") or NET.exists()):
                network(management)
            return
        fields = ("role", "days") if data["role"] == "standalone" else ("role", "address", "peer", "days")
        if data["role"] == "handoff":
            fields = ("role", "days", "initial", "uuid")
        new = {k: data[k] for k in fields}
        if new["role"] == "handoff":
            new["node_id"] = secrets.token_hex(16)
        if type(new["days"]) != int:
            raise ValueError("Retention must be a whole number of days.")
        new["grafana_port"] = grafana_port(data.get("grafana_port", cfg.get("grafana_port", 3000)))
        validate_node(new)
        if not cfg:
            save(STATE / "grafana-password", data["grafana"])
        if new["role"] == "handoff":
            new["phase"] = "ready"
            save(SETTINGS, json.dumps(new))
        else:
            configure(new)
        if first_setup:
            password_file(data["portal_password"])
        if management is not None and (management.get("address") or NET.exists()):
            network(management)
    elif path in ("/api/import", "/api/test-workspace") and cfg.get("role") in ("vm1", "standalone"):
        manage_workspace(data, path == "/api/test-workspace")
    elif path == "/api/service-action":
        operations.control(STACK, data["service"], data["operation"], cfg.get("role") == "cluster")
    elif path == "/api/restore":
        restore(data["backup"])
    elif path == "/api/check-update":
        return operations.media(STATE)
    elif path == "/api/install-update":
        digest = data["sha256"]
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Check the release before installing.")
        return operations.media(STATE, digest)
    elif path == "/api/password":
        validate_portal_password(data.get("password"))
        password_file(data["password"])
    elif path == "/api/network":
        network(data)
    elif path == "/api/confirm":
        PENDING.unlink(missing_ok=True)
    else:
        raise ValueError("Action unavailable for this node.")


class Handler(BaseHTTPRequestHandler):
    def handle_request(self):
        if not authorized(self.headers.get("Authorization", "")):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="CXOP Administration"')
            self.end_headers()
            return
        if self.command == "GET":
            try:
                return self.read_page()
            except (ValueError, KeyError) as exc:
                return self.reply({"error": str(exc)}, 400)
            except (OSError, subprocess.SubprocessError):
                return self.reply({"error": "Could not read the local service or installed file."}, 503)
        try:
            if self.headers.get("Content-Type") != "application/json" or self.headers.get("X-CXOP") != "portal":
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 524288:
                return self.send_error(413)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object.")
            with LOCK:
                result = action(self.path, data)
            self.reply(result or {"ok": True})
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            self.reply({"error": str(exc)}, 400)
        except (OSError, subprocess.SubprocessError):
            self.reply({"error": "Operation failed. Check the selected media or service and review Logs."}, 502)

    def read_page(self):
        route = urlsplit(self.path)
        query = parse_qs(route.query)
        if route.path == "/api/cluster-status" and state().get("role") in ("cluster", "san"):
            if not cluster.shutil.which("pcs"):
                return self.reply({"text": "Cluster tools are pending installation."})
            status = subprocess.run(["pcs", "status", "--full"], capture_output=True, text=True, timeout=20)
            return self.reply({"text": status.stdout.strip() or "Cluster is offline or awaiting initialization."})
        if route.path == "/api/backup-settings":
            return self.reply(backup_settings.public(backup_settings.read(STATE)))
        if route.path == "/api/services":
            role = state().get("role")
            rows = operations.services(STACK, role == "cluster")
            if role in ("handoff", "san"):
                for row in rows:
                    row["actions"] = []
            return self.reply(rows)
        if route.path == "/api/logs":
            return self.reply({"text": operations.logs(STACK, query.get("source", ["portal"])[0], state().get("role") == "cluster")})
        if route.path == "/api/backup":
            with LOCK:
                return self.reply(backup(), download="cxop-settings.json")
        if route.path.startswith("/administrator/"):
            root = (APP / "portal/administrator").resolve()
            page = (root / route.path[len("/administrator/"):]).resolve()
            if page.is_dir():
                page = page / "index.html"
            if not page.is_relative_to(root) or not page.is_file():
                return self.send_error(404)
            return self.reply(page.read_bytes(), mime=mimetypes.guess_type(page.name)[0] or "application/octet-stream")
        if route.path.startswith("/guide/"):
            filename = operations.DOCS[route.path.removeprefix("/guide/")]
            return self.reply((APP / "portal/docs" / filename).read_bytes(), mime="text/plain; charset=utf-8")
        if self.path == "/api/state":
            cfg = state()
            _, manifest = workspace_paths(cfg)
            if cfg.get("role") == "san":
                try:
                    cfg["status"] = san.status(cfg)
                except (OSError, ValueError, subprocess.SubprocessError, cluster.ElementTree.ParseError):
                    cfg["status"] = {"unavailable": True}
                if "uuid" in cfg:
                    cfg["signature"] = san.signature(cfg)
                if not cfg["status"].get("local_owner"):
                    return self.reply(dict(settings=cfg, imported=False, pending=PENDING.exists(),
                                           workspaces=[], release=operations.RELEASE, services=[]))
            if cfg.get("role") == "handoff":
                cfg["attached"] = handoff.mounted(cfg)
                if cfg["phase"] == "running" and not handoff.owns(cfg):
                    cfg["phase"] = "offline"
            return self.reply(dict(settings=cfg, imported=manifest.exists(), pending=PENDING.exists(),
                                   workspaces=json.loads(manifest.read_text()) if manifest.exists() else [],
                                   template=json.loads(TEMPLATE.read_text())[0], release=operations.RELEASE, services=operations.service_names(STACK, state().get("role") == "cluster")))
        pages = {"/": ("index.html", "text/html"), "/portal.js": ("portal.js", "application/javascript"),
                 "/theme.css": ("theme.css", "text/css")}
        if self.path not in pages:
            return self.send_error(404)
        name, mime = pages[self.path]
        return self.reply((APP / "portal" / name).read_bytes(), mime=mime)

    do_GET = do_POST = handle_request

    def reply(self, obj, status=200, mime="application/json", download=None):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)


def announce():
    last = ""
    while True:
        links = json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show", "enp0s3"]))
        for address in links[0]["addr_info"]:
            ip = address["local"]
            if ip != last:
                for dev in ("/dev/tty1", "/dev/ttyS0"):
                    try:
                        with open(dev, "w") as out:
                            print(f"CXOP management https://{ip}:9443/", file=out)
                    except OSError:
                        pass
                last = ip
        time.sleep(5)


if __name__ == "__main__":
    if not (STATE / "login").exists():
        password_file("admin")
    if not KEY.exists() or not CERT.exists():
        run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "365",
            "-subj", "/CN=CXOP appliance", "-keyout", str(KEY), "-out", str(CERT))
    (STATE / "grafana.key").write_bytes(KEY.read_bytes())
    os.chown(STATE / "grafana.key", 472, 472)
    os.chmod(CERT, 0o644)
    restore_network()
    if state().get("role") not in ("handoff", "san"):
        recover_workspace()
    recover_restore()
    threading.Thread(target=announce, daemon=True).start()
    server = ThreadingHTTPServer(("", 9443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CERT, KEY)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()

