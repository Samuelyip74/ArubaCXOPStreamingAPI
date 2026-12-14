"""Publish one verified native vmbackup image, alternating independent fulls every 30 UTC days."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

if __package__:
    from . import chains
else:
    import chains

SLOTS = ("backup-A", "backup-B")
TAG = ".cxop-native-v1"
DRAFT = ".unpublished"
COMPLETE = "vm/backup_complete.ignore"
METADATA = "vm/backup_metadata.ignore"
PART = re.compile(r"(vm/.+)/([A-F0-9]{16})_([A-F0-9]{16})_([A-F0-9]{16})")


def managed(path):
    return (re.fullmatch("[0-9a-f]{32}", path.name) and not path.is_symlink()
            and (path / TAG).is_file() and not (path / TAG).is_symlink())


def load(root, pointer=None):
    """Resolve only a committed, internally consistent generation under a known slot."""
    check = chains.check
    check(not root.is_symlink(), "Unsafe native repository")
    if pointer is None:
        pointer = chains.read_json(root / "CURRENT")
    slot, generation = pointer.get("slot"), pointer.get("generation")
    check(slot in SLOTS and isinstance(generation, str) and re.fullmatch("[0-9a-f]{32}", generation)
          and isinstance(pointer.get("sha256"), str), "Invalid native backup pointer")
    path = root / slot / generation
    check(not path.parent.is_symlink() and managed(path), "Missing native backup generation")
    record = chains.read_json(path / "manifest.json", pointer["sha256"])
    check(record.get("slot") == slot and record.get("generation") == generation
          and record.get("date") == pointer.get("date") and record.get("base") == pointer.get("base"),
          "Native backup identity mismatch")
    base, day = chains.parse_day(record.get("base")), chains.parse_day(record.get("date"))
    check(0 <= (day - base).days < chains.PERIOD, "Invalid native backup dates")
    files = record.get("files")
    chains.validate_files(files)
    check({COMPLETE, METADATA, "configuration/grafana.db"} <= files.keys()
          and any(k.startswith("vm/data/") for k in files), "Incomplete native backup")
    return path, record


def contents(path, record):
    files = chains.payload_files(path / "payload")
    chains.check(files.keys() == record["files"].keys(), "Native backup files differ from manifest")
    return files


def verify(path, record):
    files = contents(path, record)

    def validate(key):
        chains.check(chains.checksum(files[key]) == record["files"][key], f"Damaged backup file {key}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(validate, files):
            pass


def seed(payload, current):
    """Link only immutable native chunks. vmbackup can unlink them but cannot write them."""
    if current is None:
        return
    for key, source in contents(*current).items():
        if PART.fullmatch(key) and source.parent.name not in ("parts.json", "appliedRetention.txt"):
            chains.check(not source.stat().st_mode & 0o222, f"Writable previous chunk {key}")
            dest = payload / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.link(source, dest)


def source_hash(path, offset, length):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        stream.seek(offset)
        while length:
            block = stream.read(min(4 << 20, length))
            if not block:
                raise RuntimeError(f"Short snapshot file {path}")
            sha.update(block)
            length -= len(block)
    return sha.hexdigest()


def validate_capture(payload, snapshot, current, state):
    """Check v1.157 native chunk coverage and bytes against the snapshot or trusted prior SHA."""
    files = chains.payload_files(payload)
    if (not {COMPLETE, METADATA} <= files.keys() or not any(k.startswith("vm/data/") for k in snapshot)
            or {k for k in files if not k.startswith("vm/")} != state.keys()):
        raise RuntimeError("Missing vmbackup completion files, telemetry or application state")
    offsets = dict.fromkeys(snapshot, 0)
    sizes = {k: path.stat().st_size for k, path in snapshot.items()}
    parts = {}
    for key in sorted(files):
        if key in state or key in (COMPLETE, METADATA):
            continue
        match = PART.fullmatch(key)
        if not match:
            raise RuntimeError(f"Unexpected vmbackup file {key}")
        name = match[1]
        size, offset, length = (int(match[i], 16) for i in (2, 3, 4))
        if (sizes.get(name) != size or offsets[name] != offset or files[key].stat().st_size != length
                or offset + length > size or (size and not length)):
            raise RuntimeError(f"Invalid vmbackup chunk {key}")
        offsets[name] += length
        parts[key] = (name, offset, length)
    if offsets != sizes or set(sizes) != {p[0] for p in parts.values()}:
        raise RuntimeError("Native backup does not cover the complete snapshot")

    def compare(key):
        path = files[key]
        expected = state.get(key)
        reused = False
        if key in parts:
            name, offset, length = parts[key]
            if current and key in current[1]["files"] and path.samefile(current[0] / "payload" / key):
                reused = True
                expected = current[1]["files"][key]
            else:
                expected = source_hash(snapshot[name], offset, length)
                path.chmod(0o400)
        if not reused:
            chains.sync(path)
        actual = chains.checksum(path)
        if expected is not None and actual != expected:
            if reused:
                raise chains.Broken(f"Corrupt reused chunk {key}")
            raise RuntimeError(f"New backup checksum mismatch for {key}")
        return key, actual

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(compare, files))


def publish(root, path, record):
    raw = chains.encode(record)
    (path / "manifest.json").write_bytes(raw)
    chains.sync(path / "manifest.json")
    chains.sync(path / TAG)
    for folder, _, _ in path.walk(top_down=False, on_error=chains.walk_error):
        chains.sync(folder)
    chains.sync(path.parent)
    pointer = {k: record[k] for k in ("slot", "generation", "base", "date")}
    pointer["sha256"] = hashlib.sha256(raw).hexdigest()
    chains.check(load(root, pointer) == (path, record),
                 "Native backup manifest readback failed")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
        try:
            tmp.write(chains.encode(pointer))
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, root / "CURRENT")
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    chains.sync(root)
    chains.check(load(root) == (path, record), "Native backup publication failed")
    (path / DRAFT).unlink()
    chains.sync(path)


def retire(root, keep, drafts_only=False):
    for slot in SLOTS:
        for path in (root / slot).iterdir():
            if (path != keep and managed(path)
                    and (not drafts_only or (path / DRAFT).is_file())):
                shutil.rmtree(path)


def run(root, today, capture):
    """Caller holds the backup lock. No old image is modified or retired during capture."""
    for folder in (root, *(root / slot for slot in SLOTS)):
        if folder.is_symlink():
            raise ValueError(f"Unsafe backup directory {folder}")
        folder.mkdir(exist_ok=True)
    current = None
    slot = SLOTS[0]
    try:
        if (root / "CURRENT").exists() or (root / "CURRENT").is_symlink():
            pointer = chains.read_json(root / "CURRENT")
            if pointer.get("slot") in SLOTS:
                slot = pointer["slot"]
            current = load(root, pointer)
            path, record = current
            # Power loss after the atomic switch can leave the new pointer and draft flag.
            (path / DRAFT).unlink(missing_ok=True)
            retire(root, path, drafts_only=True)
            last = chains.parse_day(record["date"])
            if today < last:
                raise ValueError("Clock precedes the last successful backup")
            if today == last:
                verify(*current)
                retire(root, path)
                print(f"Verified existing {slot} for {last}", flush=True)
                return
            if (today - chains.parse_day(record["base"])).days >= chains.PERIOD:
                slot = SLOTS[1 - SLOTS.index(slot)]
                current = None
        else:
            retire(root, None, drafts_only=True)
    except chains.Broken as exc:
        print(f"Damaged backup, taking independent full: {exc}", flush=True)
        slot = SLOTS[1 - SLOTS.index(slot)]
        current = None

    while True:
        path = root / slot / uuid.uuid4().hex
        path.mkdir()
        (path / TAG).touch()
        (path / DRAFT).touch()
        kind = "incremental" if current else "full"
        print(f"Starting native {kind} in {slot} for {today}", flush=True)
        try:
            payload = path / "payload"
            payload.mkdir()
            seed(payload, current)
            files = capture(payload, current)
        except chains.Broken as exc:
            shutil.rmtree(path)
            if not current:
                raise
            print(f"Cannot reuse existing backup, taking independent full: {exc}", flush=True)
            slot = SLOTS[1 - SLOTS.index(slot)]
            current = None
            continue
        except BaseException:
            shutil.rmtree(path)
            raise
        record = {"slot": slot, "generation": path.name, "date": str(today),
                  "base": current[1]["base"] if current else str(today), "files": files}
        publish(root, path, record)
        print(f"Verified and published native {kind} in {slot} for {today}", flush=True)
        retire(root, path)
        return
