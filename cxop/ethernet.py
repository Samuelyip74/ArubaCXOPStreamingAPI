"""Poll Central's AP port inventory and per-port throughput trends."""
import asyncio
import json
import math
import re
import time
from collections import Counter
from datetime import datetime

from . import metrics
from .rest import RestClient, RestError, cursor_items
from .schema import serial_alias


def ethernet_port(row: dict) -> tuple[dict, float | None] | None:
    index = row.get("portIndex")
    if row.get("connector") != "RJ45" or type(index) != int or not 0 <= index <= 6:
        return None
    name = row.get("name")
    uplink = row.get("isUplink")
    labels = {"port": str(index), "interface": name if isinstance(name, str) and
              re.fullmatch(r"eth[0-9]{1,2}", name) else "RJ45",
              "role": ("uplink" if uplink else "non-uplink") if type(uplink) == bool else "unspecified"}
    # HPE documents bare numbers in Mbps and also shows strings such as "5 Gbps".
    match = re.fullmatch(r"(\d{1,6}(?:\.\d{1,3})?)\s*(Mbps|Gbps)?", str(row.get("speed", "")).strip(), re.I)
    capacity = None
    if match:
        speed = float(match[1]) * (1e9 if (match[2] or "").lower() == "gbps" else 1e6)
        if speed > 0:
            capacity = speed
    return labels, capacity


def trend_points(payload: dict, serial: str, index: str, now_ms: int) -> list[tuple[int, float, float]]:
    if payload.get("id") != f"{serial}/ports/{index}" or payload.get("metric") != "port_throughput":
        raise ValueError("unexpected port trend")
    graph = payload["graph"]
    keys = graph["keys"]
    if keys not in (["tx", "rx"], ["rx", "tx"]):
        raise ValueError("unexpected throughput directions")
    points = {}
    for sample in graph["samples"]:
        values = sample["data"]
        dt = datetime.fromisoformat(sample["timestamp"])
        if dt.utcoffset() is None:
            raise ValueError("missing trend timezone")
        stamp = int(dt.timestamp() * 1000)
        if (not 0 < stamp <= now_ms or len(values) != 2 or
                any(type(x) not in (float, int) or not math.isfinite(x) or x < 0 for x in values)):
            metrics.invalid_samples.inc()
            continue
        points[stamp] = values[keys.index("tx")], values[keys.index("rx")]
    return [(ts, *points[ts]) for ts in sorted(points)]


async def read_port(client, serial, ap, workspace, port, capacity, store, db, watermark):
    index = port["port"]
    result = await client.get_access_point_port_throughput_v1(serial_number=serial, port_index=index)
    now = time.time_ns() // 1_000_000
    points = trend_points(result, serial, index, now)
    labels = {"workspace": workspace, "ap": ap, **port}
    tags = ",".join(f"{k}={json.dumps(v)}" for k, v in labels.items())
    lines, produced = [], Counter()

    def add(direction, unit, val, ts):
        name = f"ap_rest_ethernet_{direction}_{unit}"
        lines.append(f"{name}{{{tags}}} {val} {ts}\n")
        produced[name] += 1

    for ts, tx, rx in points:
        if ts > watermark:
            add("tx", "bps", tx, ts)
            add("rx", "bps", rx, ts)
    # A current speed observation cannot establish the capacity of historical buckets.
    bucket = result.get("samplingIntervalInMinutes")
    if points and capacity and type(bucket) == int and bucket > 0:
        ts, tx, rx = points[-1]
        if now - ts <= min(2 * bucket, 15) * 60000:
            add("tx", "percent", tx * 100 / capacity, now)
            add("rx", "percent", rx * 100 / capacity, now)
    if lines:
        try:
            await store.call(db.put, "".join(lines).encode(), len(lines))
        except Exception:
            metrics.dropped.inc(len(lines))
            raise
        for name, count in produced.items():
            metrics.samples.labels(name).inc(count)
    return max(watermark, points[-1][0]) if points else watermark


async def poll_ethernet(client: RestClient, workspace, aliases, store, db, interval, failures, success):
    watermarks = {}
    async def devices(cursor):
        return await client.ap_page(cursor or "", limit=1000)

    while True:
        synced, rows = await store.call(db.inventory_state)
        if not synced:
            await asyncio.sleep(5)
            continue
        managed = {row[0] for row in rows}
        watermarks = {k: v for k, v in watermarks.items() if k[0] in managed}
        complete = True
        try:
            async for device in cursor_items(devices, max_items=30000):
                serial = device["serialNumber"]
                ap = aliases.get(serial) or serial_alias(serial)
                if ap not in managed:
                    continue
                try:
                    async def page(cursor):
                        return await client.get_access_point_port_list_v1(serial_number=serial, limit=10, next=cursor or None)
                    async for row in cursor_items(page, max_items=32):
                        port = ethernet_port(row)
                        if port is None:
                            continue
                        labels, capacity = port
                        key = ap, labels["port"]
                        watermarks[key] = await read_port(client, serial, ap, workspace, labels, capacity,
                                                          store, db, watermarks.get(key, 0))
                except Exception as exc:
                    complete = False
                    failures.inc()
                    metrics.warn("rest_port_poll_failed", "ethernet")
                    if isinstance(exc, RestError) and exc.status in (401, 403, 429):
                        await asyncio.sleep(60)
            if complete:
                success.set(time.time())
        except Exception:
            failures.inc()
            metrics.warn("rest_measurements_failed", "ethernet")
        await asyncio.sleep(max(300, interval))
