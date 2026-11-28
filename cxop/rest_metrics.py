"""Paginated REST observations for the Schools overview and consolidated AP dashboard."""
import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, datetime
import json
import math
import os
import re
import time

from prometheus_client import Counter as PromCounter, Gauge

from . import metrics
from .ethernet import poll_ethernet
from .rest import RestClient, cursor_items
from .schema import serial_alias

STATES = ("Connected", "Connecting", "Disconnected", "Failed", "Blocked", "Other")
failures = PromCounter("cxop_rest_snapshot_failures", "Failed REST measurement polls", ["source"])
last_success = Gauge("cxop_rest_snapshot_last_success_seconds", "Last complete measurement poll", ["source"])


def value(row: dict, field: str, maximum: int | float, integer: bool = False) -> float | int | None:
    raw = row.get(field)
    if raw is None:
        return None
    try:
        if isinstance(raw, bool) or (integer and not isinstance(raw, int)):
            raise ValueError
        num = raw if integer else float(raw)
        if not math.isfinite(num) or not 0 <= num <= maximum:
            raise ValueError
        return num
    except (TypeError, ValueError, OverflowError):
        metrics.invalid_samples.inc()
        return None


def device_samples(source: str, row: dict, ap: str):
    labels = {"ap": ap}
    if source == "radios":
        radio = value(row, "radioNumber", 10, integer=True)
        if radio is None:
            return
        labels["radio"] = str(radio)
        fields = [("channelUtilization", "ap_rest_radio_utilization_percent", 100, False),
                  ("clientCount", "ap_rest_radio_clients", 2**63-1, True)]
    else:
        if row.get("status") in ("ONLINE", "OFFLINE"):
            yield "ap_rest_online", labels, int(row["status"] == "ONLINE")
        fields = [("cpuUtilization", "ap_rest_cpu_percent", 100, False),
                  ("memoryUtilization", "ap_rest_memory_percent", 100, False),
                  ("clientCount", "ap_rest_clients", 2**63-1, True)]
    for field, metric, maximum, integer in fields:
        v = value(row, field, maximum, integer)
        if v is not None:
            yield metric, labels, v


class RadioSummary:
    """Aggregate only the fields each reporting radio actually supplied."""

    def __init__(self) -> None:
        self.sums = Counter()
        self.counts = Counter()

    def observe(self, site: str, row: dict) -> None:
        band = row.get("band")
        radio = value(row, "radioNumber", 10, integer=True)
        if radio is None or band not in ("2.4 GHz", "5 GHz", "6 GHz"):
            return
        slot = str(radio)
        channel = str(row.get("channel", ""))
        clients = value(row, "clientCount", 2**63 - 1, integer=True)
        def add(metric, group, key, number):
            if number is not None:
                bucket = (metric, site, band, group, key)
                self.sums[bucket] += number
                self.counts[bucket] += 1

        tx = value(row, "txUtilization", 100)
        rx = value(row, "rxUtilization", 100)
        if tx is not None and rx is not None and tx + rx <= 100:
            add("radio_utilization_percent", "radio", slot, tx + rx)
        add("radio_clients", "radio", slot, clients)
        if re.fullmatch(r"[1-9][0-9]{0,2}", channel) and int(channel) <= 233:
            add("channel_utilization_percent", "channel", channel, value(row, "channelUtilization", 100))
            add("channel_clients", "channel", channel, clients)

    def samples(self):
        for bucket, total in self.sums.items():
            metric, site, band, group, key = bucket
            number = total / self.counts[bucket] if metric.endswith("_percent") else total
            yield "cxop_school_" + metric, {"site_id": site, "band": band, group: key}, number


def usage_samples(payload: dict, site: str, now: int):
    """Convert completed source buckets to average bits/s at their source timestamp."""
    seconds = {"5 mins": 300, "3 hours": 10800}.get(payload.get("interval"))
    keys = payload.get("keys")
    if not seconds or keys not in (["txUsage", "rxUsage"], ["rxUsage", "txUsage"]):
        raise ValueError("unsupported usage response")
    for sample in payload["samples"]:
        dt = datetime.fromisoformat(sample["ts"])
        if dt.utcoffset() is None:
            raise ValueError("missing usage timezone")
        stamp = int(dt.timestamp() * 1000)
        if stamp <= 0 or stamp > (now - seconds) * 1000:
            continue
        data = sample["data"]
        if len(data) != 2 or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in data):
            metrics.invalid_samples.inc()
            continue
        yield "cxop_school_client_throughput_bps", {"site_id": site}, sum(data) * 8 / seconds, stamp


async def poll_usage(client: RestClient, workspace: str, store, db, interval: int) -> None:
    while True:
        synced, rows = await store.call(db.inventory_state)
        if synced:
            for site in sorted({row[1] for row in rows} - {"unassigned"}):
                try:
                    now = int(time.time())
                    start = datetime.fromtimestamp(now - max(1200, interval + 600), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                    escaped = site.replace("'", "''")
                    result = await client.get_clients_usage(filter=f"siteId eq '{escaped}' and timestamp gt {start}")
                    samples = list(usage_samples(result, site, now))
                    if samples:
                        lines = "".join(f'{name}{{site_id={json.dumps(site)},workspace={json.dumps(workspace)}}} {v} {ts}\n'
                                        for name, _, v, ts in samples)
                        await store.call(db.put, lines.encode(), len(samples))
                        metrics.samples.labels(samples[0][0]).inc(len(samples))
                except Exception:
                    failures.labels("throughput").inc()
                    metrics.warn("rest_measurements_failed", "throughput")
                    continue
                last_success.labels("throughput").set(time.time())
        await asyncio.sleep(max(300, interval) if synced else 5)


async def observations(source: str, client: RestClient, inventory: dict[str, str], aliases: dict,
                       sites: set[str]) -> AsyncIterator[tuple]:
    method = {"aps": client.get_access_points_v1, "radios": client.get_radio_list_v1,
              "clients": client.list_unified_clients}[source]
    async def fetch(cursor):
        return await method(limit=1000, next=cursor or None)
    summary = RadioSummary()
    counts = Counter()
    async for row in cursor_items(fetch, max_items={"aps": 30000, "radios": 330000, "clients": 1000000}[source]):
        if source == "clients":
            site = str(row.get("siteId") or "unassigned")
            if site in sites:
                state = row.get("status")
                counts[site, state if state in STATES else "Other"] += 1
        else:
            serial = row["serialNumber"]
            ap = aliases.get(serial) or serial_alias(serial)
            if ap in inventory:
                if source == "radios" and inventory[ap] == str(row.get("siteId")):
                    summary.observe(inventory[ap], row)
                for sample in device_samples(source, row, ap):
                    yield sample
    for sample in summary.samples():
        yield sample
    if source == "clients":
        for site in sites:
            for state in STATES:
                yield "cxop_rest_client_records", {"site_id": site, "state": state}, counts[site, state]


async def write_snapshot(source: str, client: RestClient, inventory: dict[str, str], aliases: dict,
                         sites: set[str], workspace: str, store, db) -> None:
    stamp = time.time_ns() // 1_000_000
    lines = []
    produced = Counter()
    reports = []
    observed = {}
    async def flush():
        try:
            body = "".join(lines).encode()
            if observed:
                await store.call(db.put_status_batch, body, len(lines), reports, observed)
            else:
                await store.call(db.put, body, len(lines))
        except Exception:
            metrics.dropped.inc(len(lines))
            raise
        for name, count in produced.items():
            metrics.samples.labels(name).inc(count)
        lines.clear()
        produced.clear()
        reports.clear()
        observed.clear()

    async for metric, labels, number in observations(source, client, inventory, aliases, sites):
        if "ap" in labels:
            observed[labels["ap"]] = stamp
        if metric == "ap_rest_online":
            reports.append((labels["ap"], number, stamp))
        if workspace:
            labels["workspace"] = workspace
        tags = ",".join(f"{key}={json.dumps(v, ensure_ascii=False)}" for key, v in labels.items())
        lines.append(f"{metric}{{{tags}}} {number} {stamp}\n")
        if metric == "ap_rest_online" and number == 1:
            lines.append(f"ap_rest_last_up_seconds{{{tags}}} {stamp / 1000} {stamp}\n")
            produced["ap_rest_last_up_seconds"] += 1
        produced[metric] += 1
        if len(lines) >= 1000:
            await flush()
    if lines:
        await flush()


async def poll_metrics(client: RestClient, store, db, aliases: dict | None,
                       sources: list[str], interval: int) -> None:
    workspace = os.getenv("CXOP_WORKSPACE", "")
    async with asyncio.TaskGroup() as tasks:
        if "ethernet" in sources:
            tasks.create_task(poll_ethernet(client, workspace, aliases or {}, store, db, interval,
                                            failures.labels("ethernet"), last_success.labels("ethernet")))
        if "throughput" in sources:
            tasks.create_task(poll_usage(client, workspace, store, db, interval))
        tasks.create_task(poll_snapshots(client, store, db, aliases, [s for s in sources if s not in {"ethernet", "throughput"}],
                                         interval, workspace))


async def poll_snapshots(client, store, db, aliases, sources, interval, workspace):
    while True:
        synced, rows = await store.call(db.inventory_state)
        if not synced:
            await asyncio.sleep(5)
            continue
        inventory = {row[0]: row[1] for row in rows}
        sites = {row[1] for row in rows}
        for source in sources:
            try:
                await write_snapshot(source, client, inventory, aliases or {}, sites, workspace, store, db)
                last_success.labels(source).set(time.time())
            except Exception:
                failures.labels(source).inc()
                metrics.warn("rest_measurements_failed", source)
        await asyncio.sleep(interval)
