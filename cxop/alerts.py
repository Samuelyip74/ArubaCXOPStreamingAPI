"""Queue sanitized AP alert events independently of numeric measurements."""
import asyncio
import http.client
import json
import os
import ssl
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import metrics
from .schema import Invalid, routed_message, serial_alias, timestamp_ms


def event_body(cfg, raw: bytes, now_ms: int) -> bytes | None:
    selected = cfg.streams["alert"]
    _, alert, _ = routed_message(cfg.release, selected.route_key, raw, selected.event_types)
    if (alert.DESCRIPTOR.full_name != "network_notifications.alerts.v1.AlertStreamingMessage"
            or not alert.id or len(alert.id) > 128 or not alert.HasField("time")
            or not 0 <= alert.time.nanos < 1_000_000_000
            or len(alert.impacted_entities.device_serial) > 256
            or not alert.name or len(alert.name) > 255 or len(alert.summary) > 1024
            or alert.severity not in {"Info", "Warning", "Minor", "Major", "Critical"}
            or alert.state not in {"Active", "Deferred", "Cleared"}
            or alert.operation not in {"Add", "Update", "Delete"}):
        raise Invalid("alert_fields")
    stamp = alert.time.ToNanoseconds()
    timestamp_ms(stamp, "ns", now_ms)
    devices = set()
    for serial in alert.impacted_entities.device_serial:
        alias = serial_alias(serial)
        devices.add(cfg.inventory.get(serial, alias) if isinstance(cfg.inventory, dict) else alias)
    if not devices:
        return None
    # One log entry per association. Only workspace and source are indexed in Loki.
    values = []
    for ap in sorted(devices):
        line = dict(ap=ap, event_id=alert.id, severity=alert.severity, state=alert.state,
                    operation=alert.operation, name=alert.name, summary=alert.summary)
        values.append([str(stamp), json.dumps(line, separators=(",", ":"))])
    body = json.dumps({"streams": [{"stream": {"source": "cxop_alert", "workspace": cfg.workspace},
                                    "values": values}]}).encode()
    if len(body) > 1024 * 1024:
        raise Invalid("alert_size")
    return body


async def receive_alert(ws, cfg, last, store, db) -> bool:
    try:
        async with asyncio.timeout(5):
            raw = await ws.recv()
    except TimeoutError:
        return False
    last[0] = time.monotonic()
    metrics.frames.labels("alert", "received").inc()
    metrics.volume.labels("alert").inc(len(raw))
    try:
        if not isinstance(raw, bytes):
            raise Invalid("alert_frame")
        body = event_body(cfg, raw, time.time_ns() // 1_000_000)
    except (ValueError, TypeError, OverflowError):
        metrics.frames.labels("alert", "rejected").inc()
        metrics.warn("invalid_alert", "alert")
        return True
    metrics.frames.labels("alert", "decoded").inc()
    if body:
        try:
            await store.call(db.queue_alert, body)
        except Exception:
            metrics.frames.labels("alert", "dropped").inc()
            metrics.warn("alert_queue_failed", "alert")
            raise
    return True


def push(url: str, body: bytes) -> None:
    dest = urlsplit(url)
    if dest.username or dest.password or dest.query or dest.fragment or not dest.hostname:
        raise ValueError("invalid alert sink")
    headers = {"Content-Type": "application/json"}
    if dest.scheme == "https":
        conn = http.client.HTTPSConnection(dest.hostname, dest.port, timeout=15,
                                           context=ssl.create_default_context(cafile=os.getenv("CXOP_LOKI_CA") or None))
        token = Path("/config/loki-token")
        if token.exists():
            headers["Authorization"] = "Bearer " + token.read_text().strip()
    elif url == "http://loki:3100/loki/api/v1/push" and os.getenv("CXOP_WORKSPACE") == "emulator":
        conn = http.client.HTTPConnection("loki", 3100, timeout=15)
    else:
        raise ValueError("alert sink requires HTTPS")
    try:
        conn.request("POST", dest.path, body, headers)
        if conn.getresponse().status != 204:
            raise OSError("alert delivery refused")
    finally:
        conn.close()


async def deliver(url: str, store, db, *, client_detail: bool = False, ap_detail: bool = False) -> None:
    next_item = db.next_client_detail if client_detail else db.next_alert
    acknowledge = db.ack_client_detail if client_detail else db.ack_alert
    if ap_detail:
        next_item, acknowledge = db.next_ap_detail, db.ack_ap_detail
    delay = 1
    while True:
        row = await store.call(next_item)
        if not row:
            await asyncio.sleep(1)
            continue
        try:
            await asyncio.to_thread(push, url, row[1])
        except Exception:
            metrics.warn("ap_detail_write_retry" if ap_detail else "client_detail_write_retry" if client_detail else "alert_write_retry",
                         "ap-monitoring" if ap_detail else "unified-client" if client_detail else "alert")
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)
        else:
            await store.call(acknowledge, row[0])
            delay = 1
