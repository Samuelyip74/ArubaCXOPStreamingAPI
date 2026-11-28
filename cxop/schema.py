"""Release extension contract. Generated modules and mappings belong to the site."""
from __future__ import annotations

import math
import hashlib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from google.protobuf.message import DecodeError, Message


class Invalid(ValueError):
    """Invalid frame or observation. Never include payloads in logs."""


class InvalidSample(Invalid):
    """A specific candidate observation was rejected."""


@dataclass(frozen=True)
class Observation:
    metric: str
    device: str
    value: int | float
    timestamp: int
    port: int | None = None
    radio: int | None = None
    band: str | None = None
    resource: str | None = None


@dataclass(frozen=True)
class Envelope:
    event_type: str
    payload: bytes
    # Adapter may carry original envelope timestamp to its observation mapper.
    timestamp: int | None = None
    type_name: str | None = None


@dataclass(frozen=True)
class Route:
    message: type[Message]
    observations: Callable[[Message, Envelope], Iterable[Observation]]


class Release(Protocol):
    version: str
    envelope: type[Message]
    unpack: Callable[[Message], Envelope]
    # stream -> CloudEvent type -> decoder.
    routes: Mapping[str, Mapping[str, Route]]



def parse(cls: type[Message], raw: bytes) -> Message:
    message = cls()
    try:
        message.ParseFromString(raw)
    except DecodeError:
        raise Invalid("protobuf") from None
    if not message.IsInitialized():
        raise Invalid("required_field")
    return message


def decode(release: Release, topic: str, raw: bytes, selected: tuple[str, ...]) -> Iterable[Observation]:
    route, message, envelope = routed_message(release, topic, raw, selected)
    return route.observations(message, envelope)


def routed_message(release: Release, topic: str, raw: bytes, selected: tuple[str, ...]):
    envelope = release.unpack(parse(release.envelope, raw))
    route = release.routes[topic].get(envelope.event_type)
    if route is None or envelope.event_type not in selected or not isinstance(envelope.payload, bytes):
        raise Invalid("event_type_or_payload")
    if envelope.type_name is not None and envelope.type_name != route.message.DESCRIPTOR.full_name:
        raise Invalid("any_type_mismatch")
    return route, parse(route.message, envelope.payload), envelope


UNITS = {"s": (1000, 1), "ms": (1, 1), "us": (1, 1000), "ns": (1, 1_000_000)}
IDENTIFIER = re.compile(r"ap-[0-9]{5}\Z")
METRIC = re.compile(r"ap_[a-z][a-z0-9_]{0,90}\Z")


def serial_alias(device: str) -> str:
    if not isinstance(device, str) or not 0 < len(device) <= 256 or not device.isprintable() or device != device.strip():
        raise InvalidSample("ap_identity")
    return "ap-" + hashlib.sha256(device.encode("utf-8")).hexdigest()[:32]


class DiscoveredAPs:
    """Owned by the AP stream worker. Persist staged aliases with their first samples."""
    def __init__(self, limit: int = 30000):
        self.limit = limit
        self.known: set[str] = set()
        self.pending: set[str] = set()

    def alias(self, device: str, new: set[str]) -> str:
        alias = serial_alias(device)
        if alias not in self.known and alias not in self.pending and alias not in new:
            if len(self.known) + len(self.pending) + len(new) >= self.limit:
                raise InvalidSample("ap_identity_limit")
            new.add(alias)
        return alias


def timestamp_ms(value: int, unit: str, now_ms: int) -> int:
    if type(value) is not int or unit not in UNITS:
        raise Invalid("timestamp")
    mul, div = UNITS[unit]
    timestamp = value * mul // div
    if not now_ms - 365 * 86400000 < timestamp <= now_ms + 60000:
        raise Invalid("timestamp_range")
    return timestamp


def sample_lines(observations: Iterable[Observation], units: dict[str, str],
                 inventory: dict[str, str] | DiscoveredAPs, now_ms: int,
                 seen: set[str] | dict[str, int] | None = None, workspace: str = "") -> list[tuple[str, str, int]]:
    result = []
    new: set[str] = set()
    validated: dict[str, int] = {}
    for item in observations:
        if len(result) >= 4096 or item.metric not in units:
            raise InvalidSample("mapping_or_limit")
        if type(item.value) not in (float, int) or not math.isfinite(item.value):
            raise InvalidSample("numeric")
        try:
            stamp = timestamp_ms(item.timestamp, units[item.metric], now_ms)
        except Invalid as exc:
            raise InvalidSample("timestamp") from exc
        if isinstance(inventory, DiscoveredAPs):
            alias = inventory.alias(item.device, new)
        else:
            alias = inventory.get(item.device)
            if alias is None:
                raise InvalidSample("unknown_device")
        scope = f',workspace="{workspace}"' if workspace else ""
        if item.port is not None:
            if type(item.port) is not int or not 0 <= item.port <= 31:
                raise InvalidSample("ethernet_port")
            scope += f',port="{item.port}"'
        if item.radio is not None:
            if type(item.radio) != int or not 0 <= item.radio <= 10 or item.band not in ("2.4 GHz","5 GHz","6 GHz","Unknown"):
                raise InvalidSample("radio_labels")
            scope += f',radio="{item.radio}",band="{item.band}"'
        if item.resource is not None:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", item.resource):
                raise InvalidSample("resource_alias")
            scope += f',resource="{item.resource}"'
        line = f'{item.metric}{{ap="{alias}"{scope}}} {item.value} {stamp}\n'
        result.append((item.metric, line, stamp))
        if seen is not None:
            validated[alias] = max(stamp, validated.get(alias, 0))
    if isinstance(inventory, DiscoveredAPs):
        inventory.pending.update(new)
    if isinstance(seen, dict):
        for alias, stamp in validated.items():
            seen[alias] = max(seen.get(alias, 0), stamp)
    elif seen is not None:
        seen.update(validated)
    return result
