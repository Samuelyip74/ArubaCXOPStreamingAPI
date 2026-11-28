"""Unified Client v1 observations. Client identifiers never become series labels."""
import asyncio
import hashlib
import hmac
import os
import json
import math
import re
import shutil
import time
from collections import Counter
from dataclasses import dataclass

from . import metrics
from .outbox import Full, Outbox
from .schema import Invalid, routed_message, serial_alias, timestamp_ms

STATES = ("Unspecified", "Connecting", "Connected", "Disconnected", "Failed", "Blocked")
FIELDS = tuple(f"{direction}_{kind}_frames" for direction in ("tx", "rx")
               for kind in ("retry", "drop", "error"))
STATE_MS = 900_000
STATS_MS = 300_000


@dataclass(frozen=True)
class Event:
    key: bytes
    ap: str
    stamp: int
    state: str | None
    snr: int | None
    counters: tuple[int, ...] | None
    detail: dict | None = None


def decode_event(cfg, raw: bytes, now: int) -> Event:
    stream = cfg.streams["unified-client"]
    _, msg, envelope = routed_message(cfg.release, stream.route_key, raw, stream.event_types)
    if msg.DESCRIPTOR.full_name != "network_monitoring.clients.v1.StreamClientMessage":
        raise Invalid("client_schema")
    case = msg.WhichOneof("client_event")
    counters = None
    state = None
    if case == "client_state":
        body = msg.client_state
        details = body.client_details
        if not 0 <= details.status < len(STATES) or not 0 <= body.type <= 3:
            raise Invalid("client_enum")
        state = STATES[details.status] if body.type == 1 else "OtherType"
        # last_seen and connected_since have different meanings from event occurrence.
        stamp = timestamp_ms(envelope.timestamp, "ns", now)
    elif case == "client_stats":
        body = details = msg.client_stats
        if not body.HasField("timestamp") or not 0 <= body.timestamp.nanos < 1_000_000_000:
            raise Invalid("client_stats_time")
        stamp = timestamp_ms(body.timestamp.ToNanoseconds(), "ns", now)
        if cfg.client_cumulative:
            counters = tuple(getattr(body, field) for field in FIELDS)
    else:
        raise Invalid("client_event")
    if stamp > now + 60_000 or stamp < now - STATE_MS:
        raise Invalid("client_freshness")
    mac = details.mac_address.lower()
    if (not 0 < len(details.tenant_id) <= 256 or not details.tenant_id.isprintable()
            or not re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", mac)):
        raise Invalid("client_identity")
    key = hashlib.sha256((details.tenant_id + "\0" + mac).encode()).digest()
    ap = serial_alias(details.connected_device_serial)
    if isinstance(cfg.inventory, dict):
        ap = cfg.inventory.get(details.connected_device_serial, ap)
    snr = body.snr if cfg.client_snr and body.snr and -128 <= body.snr <= 127 else None
    detail = None
    if getattr(cfg, "client_detail", False):
        detail = {}
        if case == "client_state":
            detail["client_type"] = ("Unspecified", "Wireless", "Wired", "Remote")[body.type]
            detail["status"] = STATES[details.status]
            if body.type == 1:
                for field in ("wireless_band", "wireless_channel", "phy_type"):
                    text = getattr(body, field)
                    if text and text.isprintable() and len(text) <= 64:
                        detail[field] = text
        else:
            for field in ("tx_bytes", "rx_bytes"):
                number = getattr(body, field)
                if number:  # proto3 cannot distinguish omitted from zero
                    detail[field] = number
            if counters is not None:
                detail.update(zip(FIELDS, counters))
        if snr is not None:
            detail["snr_db"] = snr
    return Event(key, ap, stamp, state, snr, counters, detail)


def queue_detail(conn, workspace: str, observations: list[Event]) -> None:
    if not observations:
        return
    if conn.execute("SELECT count(*) FROM client_detail_queue").fetchone()[0] >= 10000:
        metrics.frames.labels("unified-client", "detail_dropped").inc(len(observations))
        metrics.warn("client_detail_queue_full", "unified-client")
        return
    conn.execute("INSERT OR IGNORE INTO client_detail_secret VALUES (1, randomblob(32))")
    secret, = conn.execute("SELECT secret FROM client_detail_secret WHERE id=1").fetchone()
    values = []
    for event in sorted(observations, key=lambda e: e.stamp):
        site = conn.execute("SELECT site_id FROM managed_aps WHERE ap=?", (event.ap,)).fetchone()
        if site is None:
            continue
        identifier = hmac.digest(secret, event.key, "sha256").hex()[:24]
        row = dict(client=identifier, ap=event.ap, site_id=site[0],
                   report="State" if event.state is not None else "Stats", **event.detail)
        values.append([str(event.stamp * 1_000_000), json.dumps(row, separators=(",", ":"))])
    if values:
        payload = {"streams": [{"stream": {"workspace":workspace, "source":"cxop_client_detail"}, "values":values}]}
        conn.execute("INSERT INTO client_detail_queue(body) VALUES (?)", (json.dumps(payload).encode(),))


def persist(db: Outbox, batch: list[Event], workspace: str = "") -> None:
    if shutil.disk_usage(db.path.parent).free < db.reserve + len(batch) * 1024:
        raise Full()
    conn = db.db
    observations = []
    with conn:
        for e in batch:
            if e.state is not None:
                applied = conn.execute("""INSERT INTO client_states VALUES (?,?,?,?,?,?)
                    ON CONFLICT(client) DO UPDATE SET ap=excluded.ap, state=excluded.state,
                    since=CASE WHEN ap=excluded.ap AND state=excluded.state THEN since ELSE excluded.since END,
                    ts=excluded.ts,snr=excluded.snr WHERE excluded.ts>ts""",
                    (e.key, e.ap, e.state, e.stamp, e.stamp, e.snr))
                if not applied.rowcount:
                    continue
            else:
                previous = conn.execute("SELECT ap,ts,counts FROM client_stats WHERE client=?", (e.key,)).fetchone()
                if previous and previous[1] >= e.stamp:
                    continue
                rates = None
                baseline = 0
                if (previous and previous[0] == e.ap and previous[2] and e.counters is not None
                        and e.stamp - previous[1] <= STATS_MS):
                    old = json.loads(previous[2])
                    if all(new >= before for new,before in zip(e.counters, old, strict=True)):
                        baseline = previous[1]
                        rates = [(new-before)*1000/(e.stamp-baseline) for new,before in zip(e.counters, old)]
                conn.execute("INSERT OR REPLACE INTO client_stats VALUES (?,?,?,?,?,?,?)",
                             (e.key,e.ap,e.stamp,e.snr,json.dumps(e.counters) if e.counters is not None else None,
                              baseline,json.dumps(rates) if rates is not None else None))
            linked = e.state is not None or conn.execute(
                "SELECT 1 FROM client_states WHERE client=? AND ap=? AND state='Connected' AND since<=?",
                (e.key, e.ap, e.stamp)).fetchone()
            if linked and e.state != "OtherType":
                conn.execute("""INSERT INTO client_active_aps SELECT ap,? FROM managed_aps WHERE ap=?
                    ON CONFLICT(ap) DO UPDATE SET ts=max(ts,excluded.ts)""", (e.stamp,e.ap))
            if e.detail is not None and workspace:
                observations.append(e)
        queue_detail(conn, workspace, observations)


def active_aps(db: Outbox, now: int) -> list[str]:
    conn = db.db
    with conn:
        conn.execute("DELETE FROM client_stats WHERE ts<?", (now-STATE_MS,))
        conn.execute("""DELETE FROM client_states WHERE ts<? AND NOT EXISTS
            (SELECT 1 FROM client_stats t WHERE t.client=client_states.client AND t.ap=client_states.ap
             AND client_states.state='Connected' AND t.ts>=?)""", (now-STATE_MS, now-STATE_MS))
        conn.execute("DELETE FROM client_active_aps WHERE ts<?", (now-STATE_MS,))
    return [r[0] for r in conn.execute("SELECT ap FROM client_active_aps JOIN managed_aps USING(ap)")]


def snapshot(db: Outbox, aps: list[str], workspace: str, now: int, snr_enabled: bool = True,
             counters_enabled: bool = True) -> Counter:
    lines = []
    produced = Counter()
    for ap in aps:
        states, signals = Counter(), Counter()
        rates = [0.] * len(FIELDS)
        newest_observation = 0
        has_rates = False
        rows = db.db.execute("""SELECT s.state,s.ts,s.since,s.snr,t.ts,t.snr,t.baseline,t.rates
            FROM client_states s LEFT JOIN client_stats t ON t.client=s.client AND t.ap=s.ap AND t.ts>=s.since
            WHERE s.ap=? AND s.state!='OtherType'""", (ap,))
        for state, ts, since, state_snr, stats_ts, stats_snr, baseline, raw_rates in rows:
            observed = max(ts, (stats_ts or 0) if state == "Connected" else 0)
            newest_observation = max(newest_observation, observed)
            if observed < now-STATE_MS:
                continue
            states[state] += 1
            if state != "Connected":
                continue
            signal = state_snr if ts >= now-STATS_MS else None
            if stats_ts and stats_ts >= now-STATS_MS:
                if stats_snr is not None and (signal is None or stats_ts >= ts):
                    signal = stats_snr
                if raw_rates and baseline >= since:
                    for i, v in enumerate(json.loads(raw_rates)):
                        rates[i] += v
                    has_rates = True
            if signal is not None:
                signals[signal] += 1

        def emit(metric, labels, val):
            tags = ",".join(f'{k}={json.dumps(v)}' for k,v in {"ap":ap,"workspace":workspace,**labels}.items())
            lines.append(f"{metric}{{{tags}}} {val} {now}\n")
            produced[metric] += 1

        if newest_observation:
            emit("ap_client_last_observation_seconds", {}, newest_observation / 1000)
        for state in STATES:
            emit("ap_client_state_count", {"state":state}, states[state])
        if signals and snr_enabled:
            for label, fraction in (("p10", .10), ("p50", .50)):
                rank = math.ceil(signals.total() * fraction)
                for signal in sorted(signals):
                    rank -= signals[signal]
                    if rank <= 0:
                        emit("ap_client_snr_db", {"quantile":label}, signal)
                        break
        if has_rates and counters_enabled:
            for field, rate in zip(FIELDS,rates):
                direction, kind, _ = field.split("_")
                emit("ap_client_frames_per_second", {"direction":direction,"kind":kind}, rate)
    if lines:
        db.put("".join(lines).encode(), len(lines))
    return produced


async def publish(cfg, store, db):
    while True:
        now = time.time_ns() // 1_000_000
        try:
            aps = await store.call(active_aps, db, now)
            for i in range(0, len(aps), 32):
                counts = await store.call(snapshot, db, aps[i:i+32], cfg.workspace, now,
                                          cfg.client_snr, cfg.client_cumulative)
                for metric, count in counts.items():
                    metrics.samples.labels(metric).inc(count)
        except Exception:
            metrics.warn("client_snapshot_failed", "unified-client")
        await asyncio.sleep(30)


async def receive(ws, cfg, last, store, db, limit, wait_seconds):
    topic = "unified-client"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    batch = []
    received = False
    size = 0
    try:
        while len(batch) < limit and size < 1 << 20 and loop.time() < deadline:
            try:
                async with asyncio.timeout_at(deadline):
                    raw = await ws.recv()
            except TimeoutError:
                break
            received = True
            last[0] = time.monotonic()
            metrics.frames.labels(topic,"received").inc()
            metrics.volume.labels(topic).inc(len(raw))
            size += len(raw)
            try:
                if not isinstance(raw, bytes):
                    raise Invalid("client_frame")
                event = decode_event(cfg, raw, time.time_ns() // 1_000_000)
            except (TypeError, ValueError, OverflowError):
                metrics.frames.labels(topic,"rejected").inc()
                metrics.warn("invalid_client_event", topic)
                continue
            metrics.frames.labels(topic,"decoded").inc()
            if not batch:
                deadline = loop.time() + wait_seconds
            batch.append(event)
    finally:
        if batch:
            try:
                await store.call(persist, db, batch, cfg.workspace if os.getenv("CXOP_LOKI_PUSH_URL") else "")
            except Exception:
                metrics.frames.labels(topic,"dropped").inc(len(batch))
                metrics.warn("client_state_commit_failed", topic)
                raise
    return received
