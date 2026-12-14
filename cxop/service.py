import asyncio
import http.client
import json
import logging
import os
import random
import shutil
import signal
import ssl
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from prometheus_client import start_http_server
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from . import alerts, client_stream, ap_reporting
from . import metrics as m
from .auth import Credential, credentials, inventory_credential
from .config import Capture, ap_identity, capture, targets
from .outbox import Full, Outbox
from .schema import DiscoveredAPs, Invalid, InvalidSample, decode, sample_lines, routed_message, timestamp_ms, serial_alias


def backoff(failures: int, initial: int = 1, maximum: int = 60) -> float:
    ceiling = min(maximum, initial * 2 ** min(10, failures))
    return random.uniform(ceiling / 2, ceiling)


class Store:
    """Only topic, destination and monitoring tasks submit calls, one outstanding per task."""
    def __init__(self):
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="outbox")

    async def call[T](self, fn: Callable[..., T], *args) -> T:
        return await asyncio.get_running_loop().run_in_executor(self.pool, fn, *args)


class DirectConnection(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        """Credentials are scoped to the configured endpoint."""
        return exc


def encode_frame(cfg: Capture, topic: str, raw: str | bytes, seen: dict[str, int] | None = None, reports=None) -> tuple[bytes, int] | None:
    m.frames.labels(topic, "received").inc()
    m.volume.labels(topic).inc(len(raw) if isinstance(raw, bytes) else len(raw.encode()))
    now = time.time_ns() // 1_000_000
    try:
        if not isinstance(raw, bytes):
            raise Invalid("text")
        selected = cfg.streams[topic]
        mapper = getattr(cfg.release, "radio_mapper", None) if topic == "ap-monitoring" else None
        if mapper:
            mapper.candidate = None
        report = None
        if topic == "ap-monitoring" and getattr(cfg,"ap_reporting",None) is not None:
            route,msg,envelope = routed_message(cfg.release,selected.route_key,raw,selected.event_types)
            observations = list(route.observations(msg,envelope))
            extra,report = ap_reporting.project(msg,cfg.ap_reporting)
            observations.extend(item for item in extra if item.metric in cfg.units)
        else:
            observations = decode(cfg.release, selected.route_key, raw, selected.event_types)
        inventory = cfg.inventory
        if isinstance(inventory, DiscoveredAPs) and topic != "ap-monitoring":
            inventory = {}  # Other streams cannot enroll devices into the AP registry.
        rows = sample_lines(observations, cfg.units, inventory, now, seen, getattr(cfg, "workspace", ""))
        log_only = False
        if report and reports is not None:
            timestamp_ms(report.stamp,"ms",now)
            alias = serial_alias(report.device) if isinstance(inventory,DiscoveredAPs) else inventory.get(report.device)
            if alias:
                reports.append((cfg.workspace,alias,report))
                log_only = not rows
        if mapper and mapper.candidate is not None:
            candidate = mapper.candidate
            mapper.accept(candidate.device if isinstance(inventory, DiscoveredAPs) else inventory[observations[0].device])
    except Exception as exc:
        if isinstance(exc, InvalidSample):
            m.invalid_samples.inc()
        m.invalid.inc()
        m.frames.labels(topic, "rejected").inc()
        m.warn("invalid_message" if isinstance(exc, Invalid) else "decoder_error", topic)
        return
    m.frames.labels(topic, "decoded").inc()
    if not rows:
        return (b"",0) if log_only else None
    for metric, count in Counter(row[0] for row in rows).items():
        m.samples.labels(metric).inc(count)
    late = sum(now - stamp > 60000 for _, _, stamp in rows)
    if late:
        m.delayed.inc(late)
        m.warn("delayed_samples", topic)
    return "".join(row[1] for row in rows).encode(), len(rows)


async def persist(topic: str, frames: list[tuple[bytes, int]], store: Store, db: Outbox,
                  discovery: DiscoveredAPs | None = None, seen: dict[str, int] | None = None, mapper=None, reports=None) -> None:
    try:
        with m.commit_latency.time():
            if reports or (mapper and mapper.dirty):
                await store.call(db.put_radio_frames, frames, tuple(discovery.pending) if discovery else (),
                                 seen or (), tuple(mapper.dirty.values()) if mapper else (), reports)
                if mapper:
                    mapper.settled(True)
                if discovery:
                    discovery.known.update(discovery.pending)
            elif seen is not None:
                await store.call(db.put_many, frames, tuple(discovery.pending) if discovery else (), seen)
                if discovery:
                    discovery.known.update(discovery.pending)
            elif discovery is None:
                await store.call(db.put_many, frames)
            else:
                await store.call(db.put_many, frames, tuple(discovery.pending))
                discovery.known.update(discovery.pending)
    except Exception as exc:
        if mapper:
            mapper.settled(False)
        m.dropped.inc(sum(samples for _, samples in frames))
        m.frames.labels(topic, "dropped").inc(len(frames))
        m.warn("outbox_full" if isinstance(exc, Full) else "outbox_error", topic)
        raise
    finally:
        if discovery is not None:
            discovery.pending.clear()
    m.commits.inc()
    m.committed_frames.inc(len(frames))


async def receive_group(ws, cfg: Capture, topic: str, last: list, store: Store, db: Outbox,
                        max_frames: int, wait_seconds: float) -> bool:
    """Read one bounded group. Once a commit starts, settle it before returning."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    frames = []
    size = 0
    received = False
    reports = [] if topic=="ap-monitoring" and getattr(cfg,"ap_reporting",None) is not None and os.getenv("CXOP_LOKI_PUSH_URL") else None
    seen = {} if topic == "ap-monitoring" and os.getenv("CXOP_INVENTORY_URL") else None
    try:
        while len(frames) < max_frames and size < 1 << 20 and loop.time() < deadline:
            try:
                async with asyncio.timeout_at(deadline):
                    raw = await ws.recv()
            except TimeoutError:
                break
            last[0] = time.monotonic()
            received = True
            if reports is not None:
                frame = encode_frame(cfg,topic,raw,seen,reports)
            else:
                frame = encode_frame(cfg, topic, raw) if seen is None else encode_frame(cfg, topic, raw, seen)
            if frame is not None:
                if not frames:
                    deadline = loop.time() + wait_seconds
                frames.append(frame)
                size += len(frame[0])
    finally:
        if frames:
            discovery = cfg.inventory if topic == "ap-monitoring" and isinstance(cfg.inventory, DiscoveredAPs) else None
            commit = asyncio.create_task(persist(topic, frames, store, db, discovery, seen,
                    getattr(cfg.release,"radio_mapper",None) if topic=="ap-monitoring" else None,reports))
            try:
                await asyncio.shield(commit)
            except asyncio.CancelledError:
                await asyncio.gather(commit, return_exceptions=True)
                raise
    return received


async def collect(cfg: Capture, topic: str, store: Store, db: Outbox,
                  max_frames: int, wait_seconds: float) -> None:
    failures = 0
    forbidden_retries = 0
    last = [None]
    m.connected.labels(topic).set(0)
    m.age.labels(topic).set_function(lambda: -1 if last[0] is None else time.monotonic() - last[0])
    tls = ssl.create_default_context(cafile=os.getenv("CXOP_CA") or None)
    while True:
        try:
            credential = await cfg.credential.get()
            url, headers = cfg.streams[topic].connection(credential)
            idle = getattr(cfg, "idle_timeout_seconds", None)
            async with DirectConnection(url, ssl=tls, additional_headers=headers, max_size=4 << 20,
                               max_queue=4, proxy=None, compression=None, close_timeout=3,
                               ping_interval=None if idle else 20) as ws:
                forbidden_retries = 0
                m.connected.labels(topic).set(1)
                check = time.monotonic() + 5
                opened = time.monotonic()
                while True:
                    if idle and time.monotonic() - max(opened, last[0] or opened) >= idle:
                        break
                    if time.monotonic() >= check:
                        if await cfg.credential.get() != credential:
                            break
                        check = time.monotonic() + 5
                    if topic == "unified-client" and getattr(cfg, "client_aggregation", False):
                        if await client_stream.receive(ws, cfg, last, store, db, max_frames, wait_seconds):
                            failures = 0
                        continue
                    if topic == "alert" and os.getenv("CXOP_LOKI_PUSH_URL"):
                        if await alerts.receive_alert(ws, cfg, last, store, db):
                            failures = 0
                        continue
                    if await receive_group(ws, cfg, topic, last, store, db, max_frames, wait_seconds):
                        failures = 0
        except InvalidStatus as exc:
            status = exc.response.status_code
            if status == 403:
                if forbidden_retries >= 2:
                    m.warn("subscription_forbidden_retries_exhausted", topic)
                    return
                forbidden_retries += 1
                m.warn("subscription_forbidden_retry", topic)
            if status in (401, 403):
                cfg.credential.rejected(credential)
            if status != 403:
                m.warn("subscription_upgrade_refused", topic)
        except Exception:
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            m.warn("subscription_interrupted", topic)
        finally:
            m.connected.labels(topic).set(0)
        m.reconnect.labels(topic).inc()
        await asyncio.sleep(backoff(failures, cfg.retry_start, cfg.retry_max))
        failures += 1


def post(url: str, tls: ssl.SSLContext, data: bytes) -> None:
    dest = urlsplit(url)
    conn = http.client.HTTPSConnection(dest.hostname, dest.port, timeout=15, context=tls)
    try:
        conn.request("POST", dest.path, data, {"Content-Type": "text/plain"})
        status = conn.getresponse().status
        if status != 204:
            raise OSError("write refused")
    finally:
        conn.close()


async def deliver(target: str, url: str, tls: ssl.SSLContext, store: Store, db: Outbox,
                  sender: Callable = post) -> None:
    failures = 0
    while True:
        batch = await store.call(db.batch, target)
        if batch is None:
            await asyncio.sleep(0.5)
            continue
        last, data, count = batch
        m.requests.labels(target).inc()
        if failures:
            m.retries.labels(target).inc()
            m.retried_samples.labels(target).inc(count)
        try:
            with m.latency.labels(target).time():
                await asyncio.to_thread(sender, url, tls, data)
        except Exception:
            m.failures.labels(target).inc()
            m.warn("write_retry", target)
            await asyncio.sleep(backoff(failures))
            failures += 1
            continue
        await store.call(db.ack, target, last, count)
        failures = 0


async def monitor(store: Store, db: Outbox, success: Path) -> None:
    while True:
        for target, count, queued in await store.call(db.stats):
            m.pending.labels(target).set(count)
            m.oldest.labels(target).set(max(0, time.time() - queued) if count else 0)
        m.disk.set(db.path.stat().st_size)
        m.utilization.set(await store.call(db.utilization))
        journal = Path(str(db.path) + "-journal")
        try:
            m.disk.inc(journal.stat().st_size)
        except FileNotFoundError:
            pass
        usage = shutil.disk_usage(db.path.parent)
        m.free.set(usage.free)
        m.total.set(usage.total)
        m.backup.set(success.stat().st_mtime if success.exists() else 0)
        await asyncio.sleep(5)


async def start_streams(config: Path, store: Store, db: Outbox, max_frames: int,
                        wait_seconds: float, shared: Credential | None) -> None:
    try:
        cfg = capture(config, shared)
    except Exception:
        # Site-supplied decoder imports can raise arbitrary exceptions. Keep REST polling.
        m.stream_startup_failed.set(1)
        m.warn("stream_configuration_failed")
        return
    if isinstance(cfg.inventory, DiscoveredAPs):
        cfg.inventory.known = await store.call(db.discovered_aliases)
    if mapper := getattr(cfg.release, "radio_mapper", None):
        mapper.restore(await store.call(db.radio_rows))
    async with asyncio.TaskGroup() as group:
        if cfg.client_aggregation:
            group.create_task(client_stream.publish(cfg, store, db))
        for topic in cfg.streams:
            group.create_task(collect(cfg, topic, store, db, max_frames, wait_seconds))


async def run_sources(config: Path, inventory_url: str | None, streaming: bool,
                      store: Store, db: Outbox, max_frames: int, wait_seconds: float) -> None:
    shared = None
    async with asyncio.TaskGroup() as group:
        if inventory_url:
            from .inventory import inventory_client, poll
            aliases = None
            legacy_auth = (streaming and not os.getenv("CXOP_STREAM_BASE_URL")
                           and not os.getenv("CXOP_INVENTORY_TOKEN_ENDPOINT")
                           and not os.getenv("CXOP_INVENTORY_TOKEN_FILE"))
            # Only legacy credentials and explicit device aliases depend on capture settings.
            if legacy_auth or (streaming and (config / "inventory.json").exists()):
                path = config / "capture.json"
                settings = json.loads(path.read_text()) if path.exists() else {}
                if legacy_auth and "credentials" in settings:
                    shared = credentials(settings["credentials"], config, os.getenv("CXOP_CA") or None)
                if (config / "inventory.json").exists():
                    identity = ap_identity(config, settings)
                    aliases = identity if isinstance(identity, dict) else None
            credential = inventory_credential(config, shared)
            if os.getenv("CXOP_STREAM_BASE_URL"):
                shared = credential
            client, path = inventory_client(inventory_url, credential)
            group.create_task(poll(client, path, store, db, aliases))
            if sources := os.getenv("CXOP_REST_METRICS"):
                from .rest_metrics import poll_metrics
                group.create_task(poll_metrics(client, store, db, aliases,
                                               sources.split(","), int(os.getenv("CXOP_REST_POLL_SECONDS", "300"))))
        if streaming:
            group.create_task(start_streams(config, store, db, max_frames, wait_seconds, shared))


async def main() -> None:
    role = os.environ["ROLE"]
    if role not in {"active", "standby"}:
        raise ValueError("role")
    config = Path(os.getenv("CONFIG_DIR", "/config"))
    inventory_url = os.getenv("CXOP_INVENTORY_URL")
    stream_enabled = os.getenv("CXOP_STREAM_ENABLED", "true")
    if stream_enabled not in {"true", "false"}:
        raise ValueError("invalid streaming mode")
    syslog_enabled = os.getenv("CXOP_SYSLOG_ENABLED") == "true"
    syslog_tls = os.getenv("CXOP_SYSLOG_TLS_ENABLED") == "true"
    if (syslog_enabled or syslog_tls) and not (inventory_url and os.getenv("CXOP_LOKI_PUSH_URL")):
        raise ValueError("syslog requires discovery and CXOP_LOKI_PUSH_URL")
    max_frames = int(os.getenv("COMMIT_MAX_FRAMES", "64"))
    wait_ms = int(os.getenv("COMMIT_WAIT_MS", "10"))
    if not 1 <= max_frames <= 256 or not 1 <= wait_ms <= 1000:
        raise ValueError("invalid commit limits")
    urls = targets()
    tls = ssl.create_default_context(cafile="/pki/ca.crt")
    tls.load_cert_chain("/pki/client.pem")
    store = Store()
    # Only one collector may own a workspace queue, including during rollouts.
    import fcntl
    lock = Path("/data/collector.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    db = await store.call(Outbox, Path("/data/outbox.sqlite"),
                          int(os.getenv("OUTBOX_BYTES", str(8 << 30))),
                          int(os.getenv("RESERVE_BYTES", str(1 << 30))), tuple(urls))
    m.active.set(int(role == "active"))
    server, thread = start_http_server(9108)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    try:
        async with asyncio.TaskGroup() as group:
            workers = [group.create_task(deliver(t, u, tls, store, db)) for t, u in urls.items()]
            if url := os.getenv("CXOP_LOKI_PUSH_URL"):
                workers.append(group.create_task(alerts.deliver(url, store, db)))
                workers.append(group.create_task(alerts.deliver(url, store, db, kind="client_detail")))
                workers.append(group.create_task(alerts.deliver(url, store, db, kind="ap_detail")))
                if syslog_enabled or syslog_tls or await store.call(db.next_syslog):
                    workers.append(group.create_task(alerts.deliver(url, store, db, kind="syslog")))
            workers.append(group.create_task(monitor(store, db, Path("/status/backup.success"))))
            if role == "active":
                if syslog_tls:
                    from .syslog import receive_tls
                    workers.append(group.create_task(receive_tls(store, db, os.environ["CXOP_WORKSPACE"], config)))
                if syslog_enabled:
                    from .syslog import receive
                    workers.append(group.create_task(receive(store, db, os.environ["CXOP_WORKSPACE"])))
                workers.append(group.create_task(run_sources(config, inventory_url, stream_enabled == "true",
                                                             store, db, max_frames, wait_ms / 1000)))
            await stop.wait()
            for worker in workers:
                worker.cancel()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        await store.call(db.close)
        store.pool.shutdown()
        lock.close()


if __name__ == "__main__":
    logging.basicConfig(format="%(message)s", level=logging.WARNING)
    logging.getLogger("websockets").disabled = True
    logging.getLogger("websockets.client").disabled = True
    try:
        asyncio.run(main())
    except Exception:
        m.warn("startup_or_worker_failure")
        raise SystemExit(1) from None
