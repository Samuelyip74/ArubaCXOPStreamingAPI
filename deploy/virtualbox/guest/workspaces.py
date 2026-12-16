"""Workspace manifests, private credential directories and laptop collector services."""
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import tempfile
from pathlib import Path

import yaml
from cxop.workspace import workspace_environment

IMAGE = "cxop-emulator-python:local"
PORTAL = Path(__file__).resolve().parent


def validate(sources, template):
    if not isinstance(sources, list) or not 1 <= len(sources) <= 32:
        raise ValueError("Supply a list of 1–32 workspaces.")
    ids = set()
    for source in sources:
        env = environment(source)
        scope = env["CXOP_WORKSPACE"]
        if scope in ids:
            raise ValueError("Duplicate workspace ID.")
        ids.add(scope)
        if "simulation" in source or scope == "emulator":
            sim = source.get("simulation", {})
            if source != dict(template, simulation=sim) or set(sim) != set(template["simulation"]):
                raise ValueError("Use the bundled emulator endpoints and simulation fields.")
            for key, limit in (("aps", 256), ("schools", 64), ("frames_per_second", 128)):
                if type(sim[key]) != int or not 1 <= sim[key] <= limit:
                    raise ValueError(f"{key} must be between 1 and {limit}.")
            if sim["schools"] > sim["aps"]:
                raise ValueError("School count exceeds AP count.")
        else:
            if source.get("stream_enabled") and not env["CXOP_STREAM_BASE_URL"]:
                raise ValueError("Supply a WSS base URL before enabling streaming.")
            if "syslog_udp_port" in source or "syslog_tls_port" in source:
                raise ValueError("Published AP syslog listeners require the production workspace deployment.")


def bindings(state):
    path = state / "workspace-bindings.json"
    return json.loads(path.read_text()) if path.exists() else {}


def identity(source):
    return [source.get(k) for k in ("inventory_url", "token_endpoint", "stream_base_url", "private_ca",
                                    "client_auth", "client_id_file", "client_secret_file")]


def config_dir(state, source, refs):
    entry = refs.get(source["id"], {})
    if entry.get("identity") != identity(source):
        raise ValueError(f"Enter credentials for {source['id']} and its selected endpoints.")
    return state / "workspace-credentials" / entry["revision"]


def environment(source):
    source = source.copy()
    sites = source.pop("site_ids", [])
    if (not isinstance(sites, list) or len(sites) > 500
            or any(not isinstance(site, str) or not site or len(site) > 256 or not site.isprintable()
                   or site.strip() != site or "," in site or "$" in site for site in sites)
            or len(sites) != len(set(sites))):
        raise ValueError("Use up to 500 distinct, nonempty site IDs.")
    env = workspace_environment(source)
    if sites:
        env["CXOP_INVENTORY_SITE_IDS"] = ",".join(sites)
    env.update(CXOP_CLIENT_ID_FILE="client-id", CXOP_CLIENT_SECRET_FILE="client-secret")
    return env


def profile_mounts(state, source):
    if not source.get("stream_enabled"):
        return []
    profile = state / "stream-profiles" / source["id"]
    if not (profile / "capture.json").is_file() or not (profile / "plugins/v3044/manifest.json").is_file():
        raise ValueError(f"Install the approved capture.json and decoder profile for {source['id']} first.")
    return [f"{profile}/capture.json:/config/capture.json:ro", f"{profile}/plugins:/config/plugins:ro"]


def prepare(state, source, values, refs):
    """Stage secrets in a new directory. The caller switches references after validation."""
    required = {"client-id", "client-secret"} if source.get("token_endpoint") else {"inventory-token"}
    if source.get("private_ca"):
        required.add("ca.crt")
    if not isinstance(values, dict) or set(values) - required:
        raise ValueError("Credential fields do not match the workspace authentication mode.")
    existing = None
    if refs.get(source["id"], {}).get("identity") == identity(source):
        existing = config_dir(state, source, refs)
    profile_mounts(state, source)
    if existing and not any(values.values()) and all((existing / key).is_file() for key in required):
        return
    parent = state / "workspace-credentials"
    parent.mkdir(mode=0o700, exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=parent))
    try:
        for key in required:
            value = values.get(key)
            if not value and existing and (existing / key).is_file():
                value = (existing / key).read_text()
            if not isinstance(value, str) or not value:
                raise ValueError(f"Supply {key} for {source['id']}.")
            if key == "ca.crt":
                ssl.create_default_context(cadata=value)
            elif len(value) > 16384 or any(ord(c) < 33 or ord(c) > 126 for c in value):
                raise ValueError(f"Invalid {key}.")
            path = directory / key
            path.write_text(value)
            path.chmod(0o440)
            os.chown(path, 0, 10001)
        os.chown(directory, 0, 10001)
        directory.chmod(0o750)
        refs[source["id"]] = {"identity": identity(source), "revision": directory.name}
    except Exception:
        shutil.rmtree(directory)
        raise


def collect_unused(state, refs):
    parent = state / "workspace-credentials"
    used = {entry["revision"] for entry in refs.values()}
    if parent.exists():
        for directory in parent.iterdir():
            if directory.is_dir() and directory.name not in used:
                shutil.rmtree(directory)


def probe(state, source, refs, inventory):
    directory = config_dir(state, source, refs)
    args = ["docker", "run", "--rm", "--pull=never", "--read-only", "--cap-drop=ALL",
            "-i", "-v", f"{directory}:/config:ro", "-v", f"{PORTAL}/probe.py:/probe.py:ro"]
    for mount in profile_mounts(state, source):
        args += ["-v", mount]
    args += [IMAGE, "python", "/probe.py", "inventory" if inventory else "profile"]
    result = subprocess.run(args, input=json.dumps(environment(source)), capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError("Collector check failed. Verify endpoints, credentials, CA trust and any streaming profile.")
    return json.loads(result.stdout)


def artifact(state, name, contents):
    root = state / "workspace-runtime"
    root.mkdir(exist_ok=True)
    path = root / (name + "-" + hashlib.sha256(contents.encode()).hexdigest()[:20])
    if not path.exists():
        temp = path.with_suffix(".new")
        temp.write_text(contents)
        temp.chmod(0o644)
        temp.replace(path)
    return path


def render(spec, app, state, sources, template):
    services = spec["services"]
    simulated = next((s for s in sources if "simulation" in s), None)
    demo_file = artifact(state, "demo", json.dumps([simulated or template]))
    for name in ("init", "emulator", "collector"):
        mounts = services[name]["volumes"]
        services[name]["volumes"] = [f"{demo_file}:/demo-workspaces.json:ro" if ":/demo-workspaces.json:" in m else m for m in mounts]
    if not simulated:
        del services["emulator"], services["collector"]
    refs = bindings(state)
    targets = []
    for source in sources:
        scope = source["id"]
        name = "collector"
        if "simulation" not in source:
            name = "collector-" + scope
            config = config_dir(state, source, refs)
            outbox = state / "workspace-outboxes" / scope
            outbox.mkdir(parents=True, exist_ok=True)
            os.chown(outbox, 10001, 10001)
            mounts = [f"{config}:/config:ro", f"{outbox}:/data", "pki:/pki:ro"]
            services[name] = {
                "image": IMAGE, "pull_policy": "never", "command": ["python", "-m", "cxop.service"],
                "depends_on": {"gateway": {"condition": "service_started"}, "init": {"condition": "service_completed_successfully"}},
                "environment": dict(environment(source), ROLE="active", VM1_HOST="vm1", VM2_HOST="vm2",
                                    CXOP_LOKI_PUSH_URL="http://loki:3100/loki/api/v1/push"),
                "volumes": mounts + profile_mounts(state, source),
                "healthcheck": {"test": ["CMD", "python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:9108/metrics',timeout=3).close()"], "interval":"30s"}
            }
        targets.append({"targets": [name + ":9108"], "labels": {"workspace": scope}})
    scrape = yaml.safe_load((app / "config/emulator/storage/scrape.yml").read_text())
    scrape["scrape_configs"][0]["static_configs"] = targets
    path = artifact(state, "scrape", yaml.safe_dump(scrape))
    services["storage1"]["volumes"] = ["replica1:/storage", f"{path}:/etc/scrape.yml:ro"]
