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


def password_file(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    save(STATE / "login", salt.hex() + " " + digest.hex())


def compose(*args):
    run("docker", "compose", "-p", "cxop-laptop", "-f", str(STACK), *args)


def validate_node(cfg):
    if set(cfg) != {"role", "address", "peer", "days"} or type(cfg["days"]) is not int:
        raise ValueError("Invalid node configuration.")
    role = cfg["role"]
    if role not in ("vm1", "vm2") or not 1 <= cfg["days"] <= 3650:
        raise ValueError("Select a node and a retention period of 1–3650 days.")
    local, peer = (ipaddress.IPv4Interface(cfg[k]) for k in ("address", "peer"))
    if local.network != peer.network or local.ip == peer.ip or not local.ip.is_private:
        raise ValueError("Use distinct private replication IPs in the same subnet.")
    return local, peer


def configure(cfg, network_settings=True):
    local, peer = validate_node(cfg)
    role = cfg["role"]
    password = (STATE / "grafana-password").read_text()
    save(APP / ".env", f"GRAFANA_ADMIN_PASSWORD={password}\nDEMO_VM_RETENTION_PERIOD={cfg['days']}d\n"
         f"EMULATOR_WORKSPACES_FILE={MANIFEST}\n")
    if network_settings:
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
        save(APP / "appliance-gateway.cfg", conf.replace("storage2:8428", f"{peer.ip}:8428"))
        gateway["volumes"][0] = "./appliance-gateway.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro"
        os.chmod(APP / "appliance-gateway.cfg", 0o644)
        grafana = services["grafana"]
        grafana["ports"] = ["3000:3000"]
        grafana["environment"].update(GF_AUTH_ANONYMOUS_ENABLED="false", GF_SERVER_PROTOCOL="https",
                                      GF_SERVER_CERT_FILE="/tls/server.crt", GF_SERVER_CERT_KEY="/tls/server.key")
        grafana["volumes"] += [f"{CERT}:/tls/server.crt:ro", f"{STATE}/grafana.key:/tls/server.key:ro"]
        if MANIFEST.exists():
            workspaces.render(spec, APP, STATE, json.loads(MANIFEST.read_text()), json.loads(TEMPLATE.read_text())[0])
    for name, service in spec["services"].items():
        if name != "init":
            service["restart"] = "unless-stopped"
    save(STACK, yaml.safe_dump(spec))
    compose("config", "-q")
    if role == "vm2" or MANIFEST.exists():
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


def network(data):
    if PENDING.exists():
        raise ValueError("Confirm the pending address change or wait for rollback.")
    setting = {"dhcp4": True}
    if data.get("address"):
        addr = ipaddress.IPv4Interface(data["address"])
        gateway = ipaddress.IPv4Address(data["gateway"])
        if gateway not in addr.network:
            raise ValueError("Gateway must be in the management subnet.")
        dns = [str(ipaddress.IPv4Address(x.strip())) for x in data["dns"].split(",")]
        setting = {"dhcp4": False, "addresses": [str(addr)], "routes": [{"to": "default", "via": str(gateway)}],
                   "nameservers": {"addresses": dns}}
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
    pending = STATE / "workspace-pending.json"
    if pending.exists():
        previous = json.loads(pending.read_text())
        save(STATE / "workspace-bindings.json", json.dumps(previous["bindings"]))
        if previous["manifest"] is None:
            if STACK.exists():
                compose("down")
            MANIFEST.unlink(missing_ok=True)
        else:
            save(MANIFEST, json.dumps(previous["manifest"]))
        configure(state(), network_settings=False)
        pending.unlink()


def manage_workspace(data, test):
    incoming = data.get("manifest", json.loads(TEMPLATE.read_text()))
    if isinstance(incoming, dict):
        incoming = [incoming]
    validate_manifest(incoming)
    previous = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else None
    merged = {s["id"]: s for s in previous or []}
    merged.update({s["id"]: s for s in incoming})
    manifest = list(merged.values())
    validate_manifest(manifest)
    creds = data.get("credentials", {})
    if not isinstance(creds, dict) or set(creds) - {s["id"] for s in incoming if "simulation" not in s}:
        raise ValueError("Choose credentials matching a live workspace.")
    refs = workspaces.bindings(STATE)
    pending = STATE / "workspace-pending.json"
    if pending.exists():
        raise ValueError("Restart the portal to recover the previous workspace configuration.")
    try:
        for source in incoming:
            if "simulation" not in source:
                workspaces.prepare(STATE, source, creds.get(source["id"], {}), refs)
                if test or source.get("stream_enabled"):
                    workspaces.probe(STATE, source, refs, test)
        if test:
            return
        save(pending, json.dumps({"manifest": previous, "bindings": workspaces.bindings(STATE)}))
        try:
            save(STATE / "workspace-bindings.json", json.dumps(refs))
            save(MANIFEST, json.dumps(manifest))
            os.chmod(MANIFEST, 0o644)
            configure(state(), network_settings=False)
        except Exception:
            recover_workspace()
            raise
        pending.unlink()
    finally:
        if not pending.exists():
            workspaces.collect_unused(STATE, workspaces.bindings(STATE))


def backup():
    cfg = state()
    if not cfg:
        raise ValueError("Commission this node before creating a backup.")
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
        if cfg["role"] != "vm1":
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
    if path == "/api/setup":
        if cfg and cfg["role"] != data["role"]:
            raise ValueError("Node identity is fixed after commissioning.")
        if not cfg:
            validate_password(data["grafana"])
        new = {k: data[k] for k in ("role", "address", "peer", "days")}
        if type(new["days"]) != int:
            raise ValueError("Retention must be a whole number of days.")
        validate_node(new)
        if not cfg:
            save(STATE / "grafana-password", data["grafana"])
        configure(new)
    elif path in ("/api/import", "/api/test-workspace") and cfg.get("role") == "vm1":
        manage_workspace(data, path == "/api/test-workspace")
    elif path == "/api/service-action":
        operations.control(STACK, data["service"], data["operation"])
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
        if not 4 <= len(data["password"]) <= 96:
            raise ValueError("Use a password of 4–96 characters.")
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
        if route.path == "/api/services":
            return self.reply(operations.services(STACK))
        if route.path == "/api/logs":
            return self.reply({"text": operations.logs(STACK, query.get("source", ["portal"])[0])})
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
            return self.reply(dict(settings=state(), imported=MANIFEST.exists(), pending=PENDING.exists(),
                                   workspaces=json.loads(MANIFEST.read_text()) if MANIFEST.exists() else [],
                                   template=json.loads(TEMPLATE.read_text())[0], release=operations.RELEASE, services=operations.service_names(STACK)))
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
    recover_workspace()
    recover_restore()
    threading.Thread(target=announce, daemon=True).start()
    server = ThreadingHTTPServer(("", 9443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CERT, KEY)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()

