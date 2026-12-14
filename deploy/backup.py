"""Native A/B backups, legacy shared chains or replica snapshots on the Linux Compose host."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import tarfile
import tempfile
import zipfile
from urllib.parse import urlsplit

if __package__:
    from . import chains, rotation, shared
else:
    import chains, rotation, shared

OWNED = ".cxop-vmbackup.ignore"
COMPLETE = "backup_complete.ignore"
MANIFEST = "manifest.json"
ZIP_TAG = b"CX-OP local full v1 "


def day_key(name):
    try:
        day = date.fromisoformat(name)
    except ValueError:
        return None
    return day if day.isoformat() == name else None


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def command(*args):
    subprocess.run(args, check=True)


def sqlite_copy(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)


def overlay_services():
    overlay = Path(".workspace-build/compose.json")
    if ".workspace-build/compose.json" in os.environ.get("COMPOSE_FILE", "").split(":"):
        return json.loads(overlay.read_text())
    if overlay.is_file() and "x-cxop-shared" in json.loads(overlay.read_text()):
        raise ValueError("shared storage backup requires the generated Compose overlay")
    return {}


def capture_config(stage, data, site):
    files = [".env", "config/production"]
    if Path(".workspace-build").exists():
        files.append(".workspace-build")
    for name in os.environ.get("COMPOSE_FILE", "compose.yaml").split(":"):
        path = Path(name).resolve().relative_to(Path.cwd())
        if not any(path == Path(item) or Path(item) in path.parents for item in files):
            files.append(str(path))
    config = stage / "configuration"
    config.mkdir()
    tar_options = ["tar", "--acls", "--xattrs", "--dereference"]
    command(*tar_options, "-cf", config / "project.tar", "-C", ".", "--", *files)
    # Archive the active, self-contained PEM pair while the publisher holds still.
    command("flock", "--shared", site, *tar_options, "--exclude=./grafana/.le-current",
            "--exclude=./grafana/.le-a", "--exclude=./grafana/.le-b", "--exclude=./grafana/.le-stage-*",
            "-cf", config / "site.tar", "-C", site, "--", ".")

    overlay = overlay_services()
    ha = bool(overlay and "ha-active" in overlay["services"]["grafana"].get("profiles", []))
    state = shared.ROOTS["state"] if ha else data
    queues = state
    if "x-cxop-shared" in overlay:
        shared.require_mounts(overlay["x-cxop-shared"], shared.ROOTS)
        queues = shared.ROOTS["queue"]
    available = not ha or state.is_mount()
    if available:
        grafana = state / "grafana/grafana.db"
        if grafana.is_file():
            sqlite_copy(grafana, config / "grafana.db")
        for queue in [queues / "outbox/outbox.sqlite", *queues.glob("workspaces/*/outbox/outbox.sqlite")]:
            if queue.is_file():
                sqlite_copy(queue, stage / "queues" / queue.relative_to(queues))
        if ha and not state.is_mount():
            raise RuntimeError("HA shared state moved during backup")
    (config / "state.json").write_text(json.dumps({"ha": ha, "shared_state_available": available,
                                                  "shared_database": "x-cxop-shared" in overlay}))


def inventory(files, full):
    required = {"vm/" + COMPLETE}
    if full:
        required.update({"configuration/project.tar", "configuration/site.tar", "configuration/state.json"})
    if not isinstance(files, dict) or not required.issubset(files):
        raise ValueError("Incomplete backup manifest")
    for key, checksum in files.items():
        path = PurePosixPath(key)
        if (len(path.parts) < 2 or path.parts[0] not in ("configuration", "vm", "queues")
                or (not full and path.parts[0] == "configuration")
                or ".." in path.parts or str(path) != key or "\\" in key
                or not re.fullmatch(r"[0-9a-f]{64}", checksum)):
            raise ValueError("Invalid backup manifest entry")
    return files


def zip_date(archive):
    tag = archive.comment
    if tag.startswith(ZIP_TAG):
        return day_key(tag[len(ZIP_TAG):].decode("ascii", errors="replace"))
    return None


def managed_zip(path):
    if path.suffix != ".zip" or not day_key(path.stem) or not path.is_file() or path.is_symlink():
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            return zip_date(archive) == day_key(path.stem) and MANIFEST in archive.namelist()
    except zipfile.BadZipFile:
        return False


def local_sets(root):
    return sorted(p for p in root.iterdir() if managed_zip(p) or (
        day_key(p.name) and not p.is_symlink() and p.is_dir() and (p / OWNED).is_file()))


def production_snapshot(stage, data, site):
    command("docker", "compose", "run", "--rm", "-T", "--no-deps", "backup",
            "-dst=fs:///backups/sets/.staging/vm")
    if not (stage / "vm" / COMPLETE).is_file():
        raise RuntimeError("vmbackup did not complete")
    capture_config(stage, data, site)


def snapshot_api(operation):
    raw = subprocess.check_output(["docker", "compose", "exec", "-T", "storage", "wget", "-qO-",
                                   "http://127.0.0.1:8428/snapshot/" + operation])
    result = json.loads(raw)
    if result.get("status") != "ok":
        raise RuntimeError("VictoriaMetrics snapshot operation failed")
    return result


def snapshot_files(storage, name):
    # The native snapshot contains relative links into data/*/snapshots/<name>.
    # Resolve only those links and never archive the live data tree.
    root = storage / "snapshots" / name
    if not root.is_dir() or root.is_symlink() or not (root / "data").is_dir():
        raise RuntimeError("Incomplete VictoriaMetrics snapshot")
    for folder, dirs, names in root.walk(follow_symlinks=True, on_error=chains.walk_error):
        for child in dirs + names:
            path = folder / child
            if path.is_symlink():
                target = path.resolve(strict=True)
                if (child not in dirs or not target.is_relative_to(storage)
                        or target.parts[-2:] != ("snapshots", name) or target == root):
                    raise ValueError(f"Unexpected VictoriaMetrics snapshot link {path}")
        for child in names:
            path = folder / child
            if not path.is_file():
                raise ValueError(f"Invalid snapshot file {path}")
            yield "vm/" + path.relative_to(root).as_posix(), path


def capture_state(payload, data, site):
    capture_config(payload, data, site)
    files = {key: digest(path) for key, path in chains.payload_files(payload).items()
             if not key.startswith("vm/")}
    services = overlay_services()["services"]
    required = {"configuration/grafana.db"}
    for service, spec in services.items():
        if service.startswith("collector"):
            scope = spec["environment"]["CXOP_WORKSPACE"]
            required.add(f"queues/workspaces/{scope}/outbox/outbox.sqlite")
    if not required <= files.keys():
        raise RuntimeError("Missing Grafana or workspace state, refusing incomplete backup")
    return files


def capture_native(payload, current, root, data, site):
    state = capture_state(payload, data, site)
    name = snapshot_api("create")["snapshot"]
    if not re.fullmatch(r"[0-9]{14}-[0-9A-Fa-f]+", name):
        raise RuntimeError("Unexpected snapshot identifier")
    print(f"Reading VictoriaMetrics snapshot {name}", flush=True)
    try:
        source = dict(snapshot_files(data / "storage", name))
        dest = (payload / "vm").relative_to(root).as_posix()
        # Override the service's automatic snapshot URL to keep this same snapshot
        # available for verification. Drop DAC override so linked chunks stay read-only.
        command("docker", "compose", "run", "--rm", "-T", "--no-deps", "--cap-drop", "ALL",
                "--label", "io.cxop.snapshot=shared",
                "--entrypoint", "/vmbackup-prod", "backup", "-storageDataPath=/storage",
                f"-snapshotName={name}", f"-dst=fs:///backups/{dest}")
        return rotation.validate_capture(payload, source, current, state)
    finally:
        snapshot_api("delete?snapshot=" + name)


def capture_increment(payload, previous, data, site):
    files = capture_state(payload, data, site)
    for key in files:
        if previous.get(key) == files[key]:
            (payload / key).unlink()

    def transfer(item):
        key, source = item
        dest = payload / key
        # Stream new parts directly to backup storage. No second full-sized staging copy.
        if key in previous and digest(source) == previous[key]:
            return key, previous[key]
        dest.parent.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256()
        with source.open("rb") as src, dest.open("xb") as out:
            while chunk := src.read(4 << 20):
                sha.update(chunk)
                out.write(chunk)
        return key, sha.hexdigest()

    name = snapshot_api("create")["snapshot"]
    if not re.fullmatch(r"[0-9]{14}-[0-9A-Fa-f]+", name):
        raise RuntimeError("Unexpected snapshot identifier")
    print(f"Reading VictoriaMetrics snapshot {name}", flush=True)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            files.update(pool.map(transfer, snapshot_files(data / "storage", name)))
        if not any(key.startswith("vm/data/") for key in files):
            raise RuntimeError("Refusing an empty telemetry snapshot")
    finally:
        snapshot_api("delete?snapshot=" + name)
    return files


def local_backup(root, today, data, site, snapshot=production_snapshot):
    dest = root / f"{today}.zip"
    if managed_zip(dest):
        return dest
    if dest.exists() or dest.is_symlink():
        raise ValueError(f"Unexpected backup destination {dest}")
    legacy = root / str(today)
    if (legacy / OWNED).is_file() and (legacy / MANIFEST).is_file() and not legacy.is_symlink():
        return legacy
    stage = root / ".staging"
    if stage.exists():
        if stage.is_symlink() or not (stage / OWNED).is_file():
            raise ValueError("Unexpected staging directory")
        shutil.rmtree(stage)
    stage.mkdir()
    (stage / OWNED).touch()
    snapshot(stage, data, site)
    if not (stage / "vm" / COMPLETE).is_file():
        raise RuntimeError("vmbackup did not complete")
    inventory = {p.relative_to(stage).as_posix(): digest(p) for p in stage.rglob("*")
                 if p.is_file() and p != stage / OWNED}
    (stage / MANIFEST).write_text(json.dumps(inventory, sort_keys=True))
    # Build inside staging so interrupted writes never appear as a completed date.
    bundle = stage / "full.zip"
    with zipfile.ZipFile(bundle, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1,
                         strict_timestamps=False) as archive:
        archive.comment = ZIP_TAG + str(today).encode("ascii")
        for name in [*inventory, MANIFEST]:
            archive.write(stage / name, name)
    bundle.rename(dest)
    shutil.rmtree(stage)
    return dest


class S3:
    def __init__(self, uri, node):
        url = urlsplit(uri)
        if (url.scheme != "s3" or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", url.netloc)
                or url.query or url.fragment or not re.fullmatch(r"[A-Za-z0-9._/-]*", url.path)
                or any(part in (".", "..") for part in url.path.split("/"))
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", node)):
            raise ValueError("Invalid S3 destination or node")
        self.bucket = url.netloc
        self.prefix = "/".join(filter(None, (url.path.strip("/"), "cxop-vmbackup", node, "chains"))) + "/"
        self.uri = f"s3://{self.bucket}/{self.prefix}"

    def dates(self):
        output = subprocess.check_output(["aws", "s3api", "list-objects-v2", "--bucket", self.bucket,
                                          "--prefix", self.prefix, "--query", "Contents[].Key", "--output", "json"])
        return self.completed_dates(json.loads(output) or [])

    def completed_dates(self, keys):
        dates = []
        for key in keys:
            parts = key.removeprefix(self.prefix).split("/")
            if len(parts) == 3 and parts[2] == MANIFEST and all(day_key(s) for s in parts[:2]):
                dates.append(tuple(parts[:2]))
        return sorted(dates)

    def read(self, key):
        return json.loads(subprocess.check_output(["aws", "s3", "cp", self.uri + key, "-", "--only-show-errors"]))

    def put(self, path, key):
        command("aws", "s3", "cp", path, self.uri + key, "--only-show-errors")

    def get(self, key, path):
        command("aws", "s3", "cp", self.uri + key, path, "--only-show-errors")

    def expire(self, base):
        command("aws", "s3", "rm", self.uri + base + "/", "--recursive", "--only-show-errors")


def publish(store, path, dates, interval, deltas=True):
    day = path.stem
    if dates and day <= dates[-1][1]:
        return
    full = not dates or (day_key(day) - day_key(dates[-1][0])).days >= interval
    if not full and not deltas:
        return
    base, parent = (day, None) if full else dates[-1]
    previous = {} if full else store.read(f"{base}/{parent}/{MANIFEST}")["files"]
    prefix = f"{base}/{day}/"
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        payload = Path(tmp) / "payload.tar"
        # Read changed members directly from a ZIP, or from a pre-upgrade directory.
        with (zipfile.ZipFile(path) if path.is_file() else nullcontext()) as bundle:
            source = zipfile.Path(bundle) if bundle else path
            files = inventory(json.loads((source / MANIFEST).read_bytes()), True)
            if not full:
                files = {k: v for k, v in files.items() if not k.startswith("configuration/")}
                state = json.loads((source / "configuration/state.json").read_bytes())
                if not state["shared_state_available"]:
                    # Losing the HA mount does not mean the outboxes were deleted.
                    files.update({k: v for k, v in previous.items() if k.startswith("queues/")})
            with tarfile.open(payload, "w") as archive:
                for key, checksum in files.items():
                    if previous.get(key) != checksum:
                        entry = tarfile.TarInfo(key)
                        entry.size = bundle.getinfo(key).file_size if bundle else (path / key).stat().st_size
                        with (source / key).open("rb") as member:
                            archive.addfile(entry, member)
        record = {"date": day, "base": base, "parent": parent, "files": files}
        manifest = Path(tmp) / MANIFEST
        manifest.write_text(json.dumps(record))
        store.put(payload, prefix + "payload.tar")
        store.put(manifest, prefix + MANIFEST)
    dates.append((base, day))


def positive(name, default):
    value = int(os.environ.get(name, default))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


def main(snapshot=production_snapshot, store_factory=None):
    import fcntl
    os.umask(0o077)
    data = Path(os.environ["DATA"]).resolve()
    site = Path(os.environ.get("SITE", "./site")).resolve()
    root = Path(os.environ.get("BACKUP_DIR") or data / "backups/vmbackup").resolve()
    overlay = overlay_services()
    status = data / "status"
    uri = os.environ.get("BACKUP_S3_URI", os.environ.get("BACKUP_ROOT", ""))
    if "x-cxop-shared" in overlay:
        if not shared.OWNER.is_file():
            print("Skipping backup on non-owner")
            return
        shared.require_mounts(overlay["x-cxop-shared"], shared.ROOTS)
        backup_uuid = os.environ.get("BACKUP_FS_UUID")
        if backup_uuid in overlay["x-cxop-shared"].values():
            raise ValueError("Backup requires a separate filesystem")
        shared.require_device(shared.BACKUP, backup_uuid)
        if (uri or not shared.BACKUP.is_mount() or root != shared.BACKUP / "vmbackup"
                or data != shared.ROOTS["database"]):
            raise ValueError("shared database requires mounted /srv/cxop-backup, matching DATA and no S3")
        status = shared.ROOTS["state"] / "status"
    for source in [site, data / "storage", Path("config/production").resolve(), Path(".workspace-build").resolve()]:
        if root.is_relative_to(source) or source.is_relative_to(root):
            raise ValueError("Backup directory overlaps a backup source")
    root.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).date()
    cutoff = today - timedelta(days=positive("BACKUP_RETENTION_DAYS", 7) - 1)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if "x-cxop-shared" in overlay:
            mode = os.environ.get("BACKUP_SHARED_MODE", "native-ab")
            if mode == "native-ab":
                rotation.run(root / "native", today,
                             lambda payload, current: capture_native(payload, current, root, data, site))
            elif mode == "chain":
                chains.run(root / "chains", today,
                           lambda payload, previous: capture_increment(payload, previous, data, site))
            else:
                raise ValueError("BACKUP_SHARED_MODE must be native-ab or chain")
            (status / "backup.success").touch()
            return
        sets = root / "sets"
        sets.mkdir(exist_ok=True)
        local_backup(sets, today, data, site, snapshot)
        for directory, marker in [(sets, MANIFEST), (root, COMPLETE)]:
            for path in local_sets(directory):
                if path.stem >= str(cutoff):
                    continue
                if directory == sets and path.is_file():
                    path.unlink()
                elif (path / marker).is_file():
                    shutil.rmtree(path)
        if uri:
            creds = site / "backup-credentials"
            if creds.is_file():
                os.environ.setdefault("AWS_SHARED_CREDENTIALS_FILE", str(creds))
            store = (store_factory or S3)(uri, os.environ.get("BACKUP_NODE") or socket.gethostname())
            dates = store.dates()
            interval = positive("BACKUP_S3_FULL_INTERVAL_DAYS", 7)
            remote_cutoff = today - timedelta(days=positive("BACKUP_S3_RETENTION_DAYS", 30) - 1)
            deltas = os.environ.get("BACKUP_S3_DAILY_DELTA", "true").lower()
            if deltas not in ("true", "false"):
                raise ValueError("BACKUP_S3_DAILY_DELTA must be true or false")
            for path in local_sets(sets):
                publish(store, path, dates, interval, deltas == "true")
            for base in sorted({b for b, _ in dates} - {dates[-1][0]}):
                if max(day for b, day in dates if b == base) < str(remote_cutoff):
                    store.expire(base)
        (status / "backup.success").touch()


if __name__ == "__main__":
    def cancel_job(signum, frame):
        # Let native snapshot and staging cleanup run during a Pacemaker stop.
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, cancel_job)
    main()
