"""Daily VictoriaMetrics backup and rotation. Run on the Linux Compose host."""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

OWNED = ".cxop-vmbackup.ignore"
COMPLETE = "backup_complete.ignore"


def day_key(name: str) -> date | None:
    try:
        day = date.fromisoformat(name)
    except ValueError:
        return None
    return day if day.isoformat() == name else None


def local_sets(root: Path) -> list[Path]:
    return sorted(p for p in root.iterdir() if day_key(p.name) and not p.is_symlink()
                  and p.is_dir() and (p / OWNED).is_file() and (p / COMPLETE).is_file())


def local_backup(root: Path, today: date) -> None:
    dest = root / today.isoformat()
    if dest in local_sets(root):
        return
    if dest.exists() or dest.is_symlink():
        raise ValueError("Backup date already exists without a managed completion marker")
    staging = root / ".staging"
    if staging.is_symlink() or (staging.exists() and not (staging / OWNED).is_file()):
        raise ValueError("Unexpected staging directory in backup root")
    staging.mkdir(exist_ok=True)
    (staging / OWNED).touch()
    subprocess.run(["docker", "compose", "run", "--rm", "-T", "--no-deps", "backup",
                    "-dst=fs:///backups/.staging"], check=True)
    if not (staging / COMPLETE).is_file():
        raise RuntimeError("vmbackup did not produce a completion marker")
    (staging / OWNED).touch()
    staging.rename(dest)


def destination(uri: str, node: str) -> tuple[str, str]:
    url = urlsplit(uri)
    if (url.scheme != "s3" or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", url.netloc)
            or url.query or url.fragment or not re.fullmatch(r"[A-Za-z0-9._/-]*", url.path)
            or any(part in (".", "..") for part in url.path.split("/"))
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", node)):
        raise ValueError("Invalid S3 destination or backup node name")
    prefix = "/".join(filter(None, (url.path.strip("/"), "cxop-vmbackup", node)))
    return url.netloc, prefix


def copy_s3(sets: list[Path], uri: str, node: str, cutoff: date) -> None:
    bucket, prefix = destination(uri, node)
    def listed(state: str) -> set[str]:
        ledger = f"{prefix}/{state}/"
        output = subprocess.check_output(["aws", "s3api", "list-objects-v2", "--bucket", bucket,
                                          "--prefix", ledger, "--query", "Contents[].Key", "--output", "json"])
        return {k[len(ledger):] for k in json.loads(output) or [] if k.startswith(ledger)}

    published = listed("completed")
    pending = listed("pending")
    base = f"s3://{bucket}/{prefix}"
    for path in sets:
        if path.name in published:
            continue
        target = f"{base}/{path.name}/"
        subprocess.run(["aws", "s3", "cp", str(path / OWNED), f"{base}/pending/{path.name}",
                        "--only-show-errors"], check=True)
        subprocess.run(["aws", "s3", "sync", str(path), target, "--only-show-errors",
                        "--exclude", COMPLETE, "--exclude", OWNED], check=True)
        for source, key in [(COMPLETE, target + COMPLETE), (OWNED, f"{base}/completed/{path.name}")]:
            subprocess.run(["aws", "s3", "cp", str(path / source), key, "--only-show-errors"], check=True)
        subprocess.run(["aws", "s3", "rm", f"{base}/pending/{path.name}", "--only-show-errors"], check=True)
    for name in sorted(published | pending):
        day = day_key(name)
        if day and day < cutoff:
            subprocess.run(["aws", "s3", "rm", f"{base}/{name}/", "--recursive", "--only-show-errors"], check=True)
            for ledger in ("completed", "pending"):
                subprocess.run(["aws", "s3", "rm", f"{base}/{ledger}/{name}", "--only-show-errors"], check=True)


def run_day(root: Path, today: date, days: int, uri: str, node: str) -> None:
    cutoff = today - timedelta(days=days - 1)
    local_backup(root, today)
    for path in local_sets(root):
        if date.fromisoformat(path.name) < cutoff:
            shutil.rmtree(path)
    if uri:
        copy_s3(local_sets(root), uri, node, cutoff)


def main() -> None:
    import fcntl  # The scheduled job runs on the Linux Compose host.
    os.umask(0o077)
    data = Path(os.environ["DATA"])
    root = Path(os.environ.get("BACKUP_DIR") or data / "backups/vmbackup").resolve()
    storage = (data / "storage").resolve()
    if root.is_relative_to(storage) or storage.is_relative_to(root):
        raise ValueError("Backup directory must be separate from live storage")
    root.mkdir(parents=True, exist_ok=True)
    days = int(os.environ.get("BACKUP_RETENTION_DAYS", "7"))
    if days < 1:
        raise ValueError("BACKUP_RETENTION_DAYS must be positive")
    uri = os.environ.get("BACKUP_S3_URI", os.environ.get("BACKUP_ROOT", ""))
    node = os.environ.get("BACKUP_NODE") or socket.gethostname()
    if uri:
        creds = Path(os.environ.get("SITE", "./site")) / "backup-credentials"
        if creds.is_file():
            os.environ.setdefault("AWS_SHARED_CREDENTIALS_FILE", str(creds.resolve()))
    today = datetime.now(timezone.utc).date()
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run_day(root, today, days, uri, node)
        (data / "status/backup.success").touch()


if __name__ == "__main__":
    main()
