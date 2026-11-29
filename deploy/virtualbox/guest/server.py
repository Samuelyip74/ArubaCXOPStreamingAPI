"""Administration service for the two-node, isolated VirtualBox emulator profile."""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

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


def configure(cfg):
    role = cfg["role"]
    if role not in ("vm1", "vm2") or not 1 <= cfg["days"] <= 3650:
        raise ValueError("Select a node and a retention period of 1–3650 days.")
    local, peer = (ipaddress.IPv4Interface(cfg[k]) for k in ("address", "peer"))
    if local.network != peer.network or local.ip == peer.ip or not local.ip.is_private:
        raise ValueError("Use distinct private replication IPs in the same subnet.")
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
        if not cfg:
            save(STATE / "grafana-password", data["grafana"])
        password = (STATE / "grafana-password").read_text()
        save(APP / ".env", f"GRAFANA_ADMIN_PASSWORD={password}\nDEMO_VM_RETENTION_PERIOD={new['days']}d\n"
             f"EMULATOR_WORKSPACES_FILE={MANIFEST}\n")
        configure(new)
    elif path == "/api/import" and cfg.get("role") == "vm1":
        template = json.loads(TEMPLATE.read_text())
        source, = data.get("manifest", template)
        sim = source["simulation"]
        reference = dict(template[0], simulation=sim)
        if source != reference or set(sim) != {"aps", "schools", "frames_per_second"}:
            raise ValueError("Import the bundled emulator workspace schema and internal endpoints.")
        for key, limit in (("aps", 256), ("schools", 64), ("frames_per_second", 128)):
            if type(sim[key]) != int or not 1 <= sim[key] <= limit:
                raise ValueError(f"{key} must be between 1 and {limit}.")
        if sim["schools"] > sim["aps"]:
            raise ValueError("School count exceeds AP count.")
        previous = MANIFEST.read_text() if MANIFEST.exists() else None
        save(MANIFEST, json.dumps([source]))
        os.chmod(MANIFEST, 0o644)
        try:
            compose("up", "-d", "--no-build", "--force-recreate")
        except Exception:
            if previous is None:
                MANIFEST.unlink()
            else:
                save(MANIFEST, previous)
            raise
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
            if self.path == "/api/state":
                return self.reply(dict(settings=state(), imported=MANIFEST.exists(), pending=PENDING.exists()))
            pages = {"/": ("index.html", "text/html"), "/portal.js": ("portal.js", "application/javascript")}
            if self.path not in pages:
                return self.send_error(404)
            name, mime = pages[self.path]
            return self.reply((APP / "portal" / name).read_bytes(), mime=mime)
        try:
            if self.headers.get("Content-Type") != "application/json" or self.headers.get("X-CXOP") != "portal":
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 32768:
                return self.send_error(413)
            data = json.loads(self.rfile.read(size))
            with LOCK:
                action(self.path, data)
            self.reply({"ok": True})
        except (ValueError, TypeError, KeyError) as exc:
            self.reply({"error": str(exc)}, 400)
        except (OSError, subprocess.SubprocessError):
            self.reply({"error": "Apply failed. Check the node address and peer, then retry. Details are in the appliance journal."}, 502)

    do_GET = do_POST = handle_request

    def reply(self, obj, status=200, mime="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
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
    threading.Thread(target=announce, daemon=True).start()
    server = ThreadingHTTPServer(("", 9443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CERT, KEY)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()

