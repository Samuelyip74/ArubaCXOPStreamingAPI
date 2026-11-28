"""Transport and schema bundle loader for Central On-Premises 3.0.4.4."""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from google.protobuf.message import Message

from .schema import Envelope, Invalid

VERSION = "3.0.4.4"
STREAMS = {"ap-monitoring", "gateway", "alert", "unified-client", "aos-cx-switch"}


@dataclass(frozen=True)
class Stream:
    endpoint: str
    event_types: tuple[str, ...]
    route_key: str

    def connection(self, token: str) -> tuple[str, dict[str, str]]:
        query = urlencode({"event-types": ",".join(self.event_types)})
        return f"{self.endpoint}?{query}", {"Authorization": f"Bearer {token}"}


def stream(name: str, settings: dict, base: str = "") -> Stream:
    from .config import secure_url, stream_base_url, stream_path
    endpoint = settings["endpoint"]
    url = stream_base_url(base) + stream_path(endpoint) if base else secure_url(endpoint, "wss")
    path = urlsplit(url).path.split("/")
    events = settings["event_types"]
    version = settings["api_version"]
    alpha = name == "ap-monitoring" and version == "v1alpha1"
    version_segments = [p for p in path if re.fullmatch(r"v\d+(?:(?:alpha|beta)\d+)?", p)]
    if (name not in STREAMS or (version != "v1" and not alpha)
            or version_segments != [version]
            or any(("alpha" in p or "beta" in p) and p != version for p in path)
            or not isinstance(events, list) or not 1 <= len(events) <= 64
            or any(not isinstance(e, str) or not re.fullmatch(r"[\w.:-]{1,240}", e, re.ASCII)
                   or ("v1alpha" in e and not alpha)
                   or (alpha and re.search(r"(?:^|[.:-])v1(?=$|[.:-])", e))
                   for e in events) or len(set(events)) != len(events)):
        raise ValueError("invalid stream selection")
    return Stream(url, tuple(events), "ap-monitoring-v1alpha1" if alpha else name)


def verify_bundle(root: Path) -> None:
    manifest = json.loads((root / "manifest.json").read_text())
    if manifest["version"] != VERSION or not manifest["source"]:
        raise ValueError("schema provenance")
    files = manifest["sha256"]
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*")
              if p.suffix in {".proto", ".py"}}
    if (set(files) != actual or not any(p.endswith(".proto") for p in actual)
            or not any(p.endswith("_pb2.py") for p in actual) or "adapter.py" not in actual):
        raise ValueError("schema manifest incomplete")
    for filename, digest in files.items():
        if hashlib.sha256((root / filename).read_bytes()).hexdigest() != digest:
            raise ValueError("schema digest mismatch")


def unpack(event: Message) -> Envelope:
    """Use only with the reviewed 3.0.4.4 generated CloudEvent class."""
    if not event.id or not event.source or event.specversion != "1.0" or not event.type:
        raise Invalid("cloud_event_attributes")
    stamp = event.time.ToNanoseconds() if event.HasField("time") else None
    kind = event.WhichOneof("data")
    if kind == "proto_data":
        name = event.proto_data.TypeName()
        if not name:
            raise Invalid("missing_any_type")
        return Envelope(event.type, event.proto_data.value, stamp, name)
    if kind == "binary_data":
        return Envelope(event.type, event.binary_data, stamp)
    raise Invalid("unsupported_cloud_event_data")
