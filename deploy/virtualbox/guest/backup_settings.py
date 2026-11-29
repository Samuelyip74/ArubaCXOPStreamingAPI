"""Private appliance backup policy and entry point for the daily systemd job."""
import json
import os
import re
import importlib.util
import subprocess
import tempfile
from pathlib import Path

import backup

DEFAULT = dict(enabled=False, local_days=7, s3=False, remote_days=30, bucket="", prefix="", region="", auth="role")


def read(state):
    path = state / "backup-policy.json"
    return json.loads(path.read_text()) if path.exists() else DEFAULT.copy()


def public(policy):
    return {k: policy[k] for k in DEFAULT} | {"has_credentials": bool(policy.get("secret_key"))}


def policy(data, previous):
    result = {k: data[k] for k in DEFAULT}
    if any(type(result[k]) is not bool for k in ("enabled", "s3")):
        raise ValueError("Select a backup schedule and destination.")
    for k in ("local_days", "remote_days"):
        if type(result[k]) is not int or not 1 <= result[k] <= 3650:
            raise ValueError("Retention must be 1 to 3650 whole days.")
    if not result["s3"]:
        return result | dict(bucket="", prefix="", region="", auth="role")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", result["bucket"]):
        raise ValueError("Enter the S3 bucket name without s3://.")
    backup.S3("s3://" + result["bucket"] + "/" + result["prefix"], "validation")
    if not re.fullmatch(r"[a-z0-9-]{1,63}", result["region"]):
        raise ValueError("Enter an AWS region.")
    if result["auth"] == "role":
        return result
    if result["auth"] != "keys":
        raise ValueError("Select an IAM role or access key.")
    reuse = all(previous.get(k) == result[k] for k in ("bucket", "region", "auth"))
    if not any(data.get(k) for k in ("access_key", "secret_key", "session_token")) and reuse:
        data = previous
    for key in ("access_key", "secret_key", "session_token"):
        value = data.get(key, "")
        if not re.fullmatch(r"[!-~]{0,8192}", value) or (not value and key != "session_token"):
            raise ValueError("Enter the access key ID and secret together.")
        result[key] = value
    return result


def write(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(value, f)
    os.replace(f.name, path)


def update(state, data):
    path = state / "backup-policy.json"
    previous = read(state)
    new = policy(data, previous)
    if new["enabled"] and new["s3"] and importlib.util.find_spec("boto3") is None:
        subprocess.run(["apt-get", "update"], check=True, timeout=600)
        subprocess.run(["apt-get", "install", "-y", "--no-install-recommends", "python3-boto3"], check=True, timeout=600)
    write(path, new)
    try:
        subprocess.run(["systemctl", "enable" if new["enabled"] else "disable", "--now", "cxop-backup.timer"],
                       check=True, timeout=60)
    except Exception:
        write(path, previous)
        raise
    return public(new)


def appliance_snapshot(stage, data, site):
    role = json.loads((site / "settings.json").read_text())["role"]
    number = "2" if role == "vm2" else "1"
    container = subprocess.check_output(["docker", "compose", "-p", "cxop-laptop", "-f", "appliance-compose.yaml",
                                         "ps", "-q", "storage"+number], text=True).strip()
    if not container:
        raise ValueError("Start local metrics storage before running a data backup.")
    backup.command("docker", "run", "--rm", "--network", "container:"+container,
                   "-v", "cxop-laptop_replica"+number+":/storage:ro", "-v", str(stage)+":/backup",
                   "victoriametrics/vmbackup:v1.157.0", "-storageDataPath=/storage",
                   "-snapshot.createURL=http://127.0.0.1:8428/snapshot/create", "-dst=fs:///backup/vm")
    config = stage / "configuration"
    config.mkdir()
    backup.command("tar", "-cf", config / "project.tar", ".env", "appliance-compose.yaml", "config/emulator")
    names = ("settings.json", "workspace.json", "workspace-bindings.json", "workspace-credentials",
             "stream-profiles", "grafana-password", "portal.crt", "portal.key", "login")
    backup.command("tar", "-cf", config / "site.tar", "-C", site, "--", *(n for n in names if (site/n).exists()))
    for volume, source, dest in (("grafana_data", "grafana.db", config/"grafana.db"),
                                 ("workspace_outbox", "outbox.sqlite", stage/"queues/emulator/outbox.sqlite")):
        if role == "vm2":
            break
        result = subprocess.run(["docker", "volume", "inspect", "--format", "{{.Mountpoint}}", "cxop-laptop_"+volume],
                                capture_output=True, text=True)
        if result.returncode == 0:
            db = Path(result.stdout.strip()) / source
            if db.is_file():
                backup.sqlite_copy(db, dest)
    for db in site.glob("workspace-outboxes/*/outbox.sqlite"):
        backup.sqlite_copy(db, stage/"queues"/db.parent.name/"outbox.sqlite")
    (config/"state.json").write_text(json.dumps({"ha": False, "shared_state_available": True, "role":role}))


class Bucket(backup.S3):
    def __init__(self, uri, node):
        import boto3
        super().__init__(uri, node)
        self.objects = boto3.resource("s3").Bucket(self.bucket)

    def dates(self):
        return self.completed_dates(obj.key for obj in self.objects.objects.filter(Prefix=self.prefix))

    def read(self, key):
        return json.loads(self.objects.Object(self.prefix + key).get()["Body"].read())

    def put(self, path, key):
        self.objects.upload_file(str(path), self.prefix + key)

    def expire(self, base):
        if not backup.day_key(base):
            raise ValueError("Invalid backup chain")
        for response in self.objects.objects.filter(Prefix=self.prefix + base + "/").delete():
            if response.get("Errors"):
                raise RuntimeError("S3 retention deletion failed")


def run_job(state):
    role = json.loads((state / "settings.json").read_text())["role"]
    p = read(state)
    if (state / "backup-policy.json").exists():
        os.environ.update(BACKUP_RETENTION_DAYS=str(p["local_days"]), BACKUP_S3_RETENTION_DAYS=str(p["remote_days"]),
                          BACKUP_S3_URI=("s3://"+p["bucket"]+"/"+p["prefix"]) if p["s3"] else "")
        if p["s3"]:
            for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
                os.environ.pop(key, None)
            os.environ["AWS_SHARED_CREDENTIALS_FILE"] = "/dev/null"
            os.environ["AWS_DEFAULT_REGION"] = p["region"]
            if p["auth"] == "keys":
                os.environ.update(AWS_ACCESS_KEY_ID=p["access_key"], AWS_SECRET_ACCESS_KEY=p["secret_key"])
                if p["session_token"]:
                    os.environ["AWS_SESSION_TOKEN"] = p["session_token"]
    if role == "cluster":
        backup.main(store_factory=Bucket if (state / "backup-policy.json").exists() else None)
    else:
        os.environ.update(DATA=str(state/"backup-data"), SITE=str(state), BACKUP_DIR="/var/backups/cxop",
                          BACKUP_NODE=Path("/etc/machine-id").read_text().strip())
        (state/"backup-data/status").mkdir(parents=True, exist_ok=True)
        backup.main(appliance_snapshot, Bucket)


if __name__ == "__main__":
    run_job(Path("/var/lib/cxop"))
