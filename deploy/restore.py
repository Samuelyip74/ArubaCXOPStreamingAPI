"""Recover a shared filesystem chain, replica full or S3 chain to a new directory."""
import argparse
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import zipfile

if __package__:
    from . import backup
else:
    import backup


def replay(store, work, base, through):
    dates = [(b, d) for b, d in store.dates() if through is None or d <= through]
    if base is None and dates:
        base = dates[-1][0]
    chain = [day for b, day in dates if b == base]
    if not chain or chain[0] != base:
        raise ValueError("No completed full backup for the selected node and date")
    previous = {}
    parent = None
    for day in chain:
        prefix = f"{base}/{day}/"
        record = store.read(prefix + backup.MANIFEST)
        if (record["base"], record["date"], record["parent"]) != (base, day, parent):
            raise ValueError(f"Broken backup chain at {day}, last verified date {parent}")
        files = backup.inventory(record["files"], day == base)
        changed = {k for k in files if previous.get(k) != files[k]}
        for key in previous.keys() - files.keys():
            (work / key).unlink()
        payload = work / "payload.tar"
        store.get(prefix + "payload.tar", payload)
        with tarfile.open(payload, "r:") as archive:
            for entry in archive:
                if entry.name not in changed or not entry.isfile():
                    raise ValueError(f"Unexpected archive member at {day}")
                changed.remove(entry.name)
                target = work / entry.name
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(entry) as source, target.open("wb") as dest:
                    shutil.copyfileobj(source, dest)
                if backup.digest(target) != files[entry.name]:
                    raise ValueError(f"Checksum mismatch for {day}/{entry.name}")
        if changed:
            raise ValueError(f"Missing files at {day}")
        payload.unlink()
        previous = {k: v for k, v in files.items() if not k.startswith("configuration/")}
        parent = day
        print(f"Verified {'full' if day == base else 'delta'} {day}", flush=True)
    return base, parent


def restore_configuration(source, output):
    config = source / "configuration"
    for name in ("project", "site"):
        target = output / name
        target.mkdir()
        backup.command("tar", "--acls", "--xattrs", "--numeric-owner", "-xf", config / (name + ".tar"), "-C", target)
    shutil.copyfile(config / "state.json", output / "state.json")
    if (config / "grafana.db").is_file():
        grafana = output / "state/grafana"
        grafana.mkdir(parents=True)
        shutil.copyfile(config / "grafana.db", grafana / "grafana.db")
    if (source / "queues").exists():
        shutil.copytree(source / "queues", output / "state", dirs_exist_ok=True)


def materialize(source, output):
    restore_configuration(source, output)
    storage = output / "storage"
    storage.mkdir()
    backup.command("docker", "run", "--rm", "-v", f"{source / 'vm'}:/backup:ro", "-v",
                   f"{storage}:/restore", "victoriametrics/vmrestore:v1.157.0",
                   "-src=fs:///backup", "-storageDataPath=/restore")


def restore_chain(root, through, work, result):
    import fcntl
    with (root / ".lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        directory, points = backup.chains.load(root / "chains")
        files, sources = backup.chains.verify_chain(directory, points, through)
        # Resolve versions in order, then copy only the selected versions. Never hardlink
        # a writable database to its recovery media or stage a second copy of the database.
        for key, source in sources.items():
            dest = result / "storage" / key[3:] if key.startswith("vm/") else work / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
            if backup.digest(dest) != files[key]:
                raise ValueError(f"Restore verification failed for {key}")
        restore_configuration(work, result)
        return through or max(points)


def restore(args):
    os.umask(0o077)
    target = args.output.absolute()
    if target.exists() or target.is_symlink():
        raise ValueError("Choose a new recovery output directory")
    native = getattr(args, "native", None)
    if native and (args.full or args.through or args.node or target.resolve().is_relative_to(native.resolve())):
        raise ValueError("Use --native with a separate output directory and no date or node selector")
    if args.local and (args.full or args.through):
        raise ValueError("Use --chain or --s3 to select a recovery date")
    chain = getattr(args, "chain", None)
    if chain and (args.full or args.node or target.resolve().is_relative_to(chain.resolve())):
        raise ValueError("Use --chain with a separate output path and optional --through date")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        work = Path(tmp)
        result = work / "result"
        result.mkdir()
        if native:
            import fcntl
            with (native / ".lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                path, record = backup.rotation.load(native / "native")
                backup.rotation.verify(path, record)
                materialize(path / "payload", result)
                result.rename(target)
            print(f"Recovered {record['slot']} from {record['date']} to {target}")
            return
        if chain:
            day = restore_chain(chain, args.through, work, result)
            result.rename(target)
            print(f"Recovered shared database and configuration for {day} to {target}")
            return
        if args.local:
            source = args.local.resolve()
            if source.is_file():
                with zipfile.ZipFile(source) as archive:
                    date = backup.zip_date(archive)
                    if date is None:
                        raise ValueError("Unrecognized local backup ZIP")
                    files = backup.inventory(json.loads(archive.read(backup.MANIFEST)), True)
                    names = archive.namelist()
                    if len(names) != len(files) + 1 or set(names) != files.keys() | {backup.MANIFEST}:
                        raise ValueError("ZIP file list differs from manifest")
                    source = work / str(date)
                    for name in [*files, backup.MANIFEST]:
                        dest = source / name
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(name) as member, dest.open("xb") as out:
                            shutil.copyfileobj(member, out)
            files = backup.inventory(json.loads((source / backup.MANIFEST).read_text()), True)
            actual = {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()}
            if actual - {backup.MANIFEST, backup.OWNED} != files.keys():
                raise ValueError("Local file list differs from manifest")
            for name, checksum in files.items():
                if backup.digest(source / name) != checksum:
                    raise ValueError(f"Checksum mismatch for {name}")
            base = day = source.name
        else:
            if not args.node:
                raise ValueError("--node must identify the source VM")
            source = work / "snapshot"
            source.mkdir()
            for value in [args.full, args.through]:
                if value and not backup.day_key(value):
                    raise ValueError("Use YYYY-MM-DD for recovery dates")
            base, day = replay(backup.S3(args.s3, args.node), source, args.full, args.through)
        materialize(source, result)
        result.rename(target)
    print(f"Recovered configuration from {base} and database from {day} to {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--local", type=Path, help="local full backup ZIP or legacy full backup directory")
    source.add_argument("--native", type=Path, help="shared backup root with native/CURRENT and .lock")
    source.add_argument("--chain", type=Path, help="shared backup root containing chains/ and .lock")
    source.add_argument("--s3", help="original BACKUP_S3_URI")
    parser.add_argument("--node", help="original BACKUP_NODE")
    parser.add_argument("--full", help="select a specific S3 full backup date")
    parser.add_argument("--through", help="exact UTC date for --chain, latest eligible UTC date for S3")
    parser.add_argument("--output", required=True, type=Path, help="new directory on recovery disk")
    restore(parser.parse_args())
