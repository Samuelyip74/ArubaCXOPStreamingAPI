"""Verified, date-addressable iSCSI recovery points for the shared database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import uuid

PERIOD = 30
TAG = ".cxop-chain-v1"
NAME = re.compile(r"\d{4}-\d\d-\d\d-[0-9a-f]{32}")
HASH = re.compile("[0-9a-f]{64}")


class Broken(ValueError):
    """A dependency is missing or fails verification. I/O failures propagate separately."""


def check(ok, message):
    if not ok:
        raise Broken(message)


def parse_day(text):
    try:
        day = date.fromisoformat(text)
    except (TypeError, ValueError):
        raise Broken("Invalid recovery date") from None
    check(str(day) == text, "Expected YYYY-MM-DD")
    return day


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read_json(path, checksum=None):
    check(not path.is_symlink(), f"Unexpected link {path}")
    try:
        data = path.read_bytes()
        value = json.loads(data)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError, ValueError) as exc:
        raise Broken(f"Missing or invalid {path}") from exc
    if checksum is not None:
        check(hashlib.sha256(data).hexdigest() == checksum, f"Manifest checksum mismatch at {path}")
    check(isinstance(value, dict), f"Invalid record at {path}")
    return value


def sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def walk_error(exc):
    raise exc


def load(root):
    check(not root.is_symlink(), "Unexpected chain root link")
    head = read_json(root / "CURRENT")
    index = head.get("index")
    check(isinstance(index, dict) and hashlib.sha256(encode(index)).hexdigest() == head.get("sha256"),
          "Damaged chain index")
    name, points = index.get("chain"), index.get("points")
    check(isinstance(name, str) and NAME.fullmatch(name) and isinstance(points, dict)
          and 1 <= len(points) <= PERIOD, "Invalid chain index")
    base = parse_day(name[:10])
    for day, digest in points.items():
        check(0 <= (parse_day(day) - base).days < PERIOD and isinstance(digest, str)
              and HASH.fullmatch(digest), "Invalid chain date or hash")
    check(min(points) == str(base), "Missing full backup")
    directory = root / name
    check(managed(directory), "Missing chain directory")
    return directory, points


def payload_files(root):
    check(root.is_dir() and not root.is_symlink(), f"Missing payload {root}")
    files = {}
    # Do not follow links or silently overlook inaccessible subdirectories.
    for directory, dirs, names in root.walk(on_error=walk_error):
        for name in dirs + names:
            path = directory / name
            check(not path.is_symlink(), f"Unexpected link {path}")
        for name in names:
            path = directory / name
            check(path.is_file(), f"Not a regular file {path}")
            files[path.relative_to(root).as_posix()] = path
    return files


def validate_files(files):
    required = {"configuration/project.tar", "configuration/site.tar", "configuration/state.json"}
    check(isinstance(files, dict) and required <= files.keys() and any(k.startswith("vm/") for k in files),
          "Incomplete snapshot")
    for key, digest in files.items():
        p = PurePosixPath(key)
        check(len(p.parts) >= 2 and p.parts[0] in ("vm", "queues", "configuration")
              and ".." not in p.parts and str(p) == key and "\\" not in key and "\0" not in key
              and isinstance(digest, str) and HASH.fullmatch(digest), "Invalid inventory entry")


def verify_point(path, day, base, parent, digest, previous):
    check(path.is_dir() and not path.is_symlink(), f"Missing recovery point {day}")
    record = read_json(path / "manifest.json", digest)
    check(record.keys() == {"date", "base", "parent", "files"} and
          (record["date"], record["base"], record["parent"]) == (day, base, parent),
          f"Broken dependency at {day}")
    files = record["files"]
    validate_files(files)
    changed = {k for k, value in files.items() if previous.get(k) != value}
    payload = payload_files(path / "payload")
    check(payload.keys() == changed, f"Payload list differs from manifest at {day}")

    def verify(key):
        check(checksum(payload[key]) == files[key], f"Checksum mismatch at {day}/{key}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(verify, changed):
            pass
    print(f"Verified {'full' if parent is None else 'incremental'} {day}", flush=True)
    return files, payload


def verify_chain(directory, points, through=None):
    if through is None:
        through = max(points)
    if through not in points:
        raise ValueError(f"No recovery point for {through}")
    previous, sources, parent = {}, {}, None
    for day in sorted(points):
        previous, changes = verify_point(directory / day, day, min(points), parent, points[day], previous)
        sources.update(changes)
        sources = {key: sources[key] for key in previous}
        parent = points[day]
        if day == through:
            return previous, sources


def publish(root, directory, points):
    index = {"chain": directory.name, "points": points}
    raw = encode({"index": index, "sha256": hashlib.sha256(encode(index)).hexdigest()})
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as pointer:
        try:
            pointer.write(raw)
            pointer.flush()
            os.fsync(pointer.fileno())
            os.replace(pointer.name, root / "CURRENT")
        finally:
            Path(pointer.name).unlink(missing_ok=True)
    sync(root)
    check(load(root) == (directory, points), "Cannot read committed backup index")


def managed(path):
    return (NAME.fullmatch(path.name) and not path.is_symlink() and (path / TAG).is_file()
            and not (path / TAG).is_symlink())


def cleanup(root, current):
    for old in root.iterdir():
        if old != current and managed(old):
            shutil.rmtree(old)


def run(root, today, capture):
    """Called with the repository locked. Capture writes only changed payloads."""
    root.mkdir(exist_ok=True)
    if root.is_symlink():
        raise ValueError("Unexpected chain root link")
    # A killed process may leave a large, never-published temporary snapshot.
    for chain in root.iterdir():
        if managed(chain):
            for pending in chain.glob(".pending-*"):
                if not pending.is_symlink() and pending.is_dir():
                    shutil.rmtree(pending)
    day = str(today)
    points, previous = {}, {}
    if (root / "CURRENT").exists() or (root / "CURRENT").is_symlink():
        try:
            directory, points = load(root)
            if max(points) > day:
                raise ValueError("Backup date precedes the latest recovery point")
            if (today - parse_day(min(points))).days >= PERIOD:
                points = {}
            else:
                previous, _ = verify_chain(directory, points)
        except Broken as exc:
            print(f"Broken chain, creating a replacement full: {exc}", flush=True)
            points = {}
    if not points:
        directory = root / f"{day}-{uuid.uuid4().hex}"
        directory.mkdir()
        (directory / TAG).touch()
        sync(directory / TAG)
    if day not in points:
        base = min(points) if points else day
        parent = points[max(points)] if points else None
        with tempfile.TemporaryDirectory(dir=directory, prefix=".pending-") as tmp:
            stage = Path(tmp)
            payload = stage / "payload"
            payload.mkdir()
            files = capture(payload, previous)
            validate_files(files)
            raw = encode({"base": base, "date": day, "parent": parent, "files": files})
            digest = hashlib.sha256(raw).hexdigest()
            (stage / "manifest.json").write_bytes(raw)
            for folder, _, names in stage.walk(top_down=False, on_error=walk_error):
                for name in names:
                    sync(folder / name)
                sync(folder)
            verify_point(stage, day, base, parent, digest, previous)
            dest = directory / day
            # Only uncommitted work can occupy this date after an interrupted publication.
            if dest.exists():
                shutil.rmtree(dest)
            stage.rename(dest)
            sync(directory)
        points[day] = digest
        publish(root, directory, points)
    cleanup(root, directory)
