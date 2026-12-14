import json
import logging
import time

from prometheus_client import Counter, Gauge, Histogram

active = Gauge("cxop_active", "Configured capture role")
stream_startup_failed = Gauge("cxop_stream_startup_failed", "Streaming configuration failed to load")
connected = Gauge("cxop_connected", "Established subscription", ["topic"])
reconnect = Counter("cxop_reconnects", "Connection retries", ["topic"])
age = Gauge("cxop_last_message_age_seconds", "Seconds since last frame, -1 before first", ["topic"])
frames = Counter("cxop_messages", "Frame outcomes (received counts every frame)", ["topic", "outcome"])
volume = Counter("cxop_stream_bytes", "Received binary/text payload bytes", ["topic"])
samples = Counter("cxop_samples", "Validated numeric samples before enqueue", ["metric"])
invalid = Counter("cxop_invalid_batches", "Invalid frames with untrusted or unknown sample count")
invalid_samples = Counter("cxop_invalid_samples", "Observed invalid candidates before frame rejection")
commits = Counter("cxop_outbox_commits", "Successful ingestion transactions")
committed_frames = Counter("cxop_outbox_committed_frames", "Frames in successful ingestion transactions")
commit_latency = Histogram("cxop_outbox_commit_seconds", "SQLite enqueue and commit latency")
dropped = Counter("cxop_dropped_samples", "Validated samples lost before commit")
delayed = Counter("cxop_delayed_samples", "Source timestamp over 60 seconds behind receipt")
pending = Gauge("cxop_pending_samples", "Undelivered samples", ["target"])
oldest = Gauge("cxop_oldest_seconds", "Age since oldest pending enqueue", ["target"])
disk = Gauge("cxop_outbox_bytes", "SQLite database and journal bytes")
utilization = Gauge("cxop_outbox_utilization_ratio", "Occupied pages divided by configured byte limit")
free = Gauge("cxop_outbox_free_bytes", "Outbox filesystem available bytes")
total = Gauge("cxop_outbox_total_bytes", "Outbox filesystem total bytes")
backup = Gauge("cxop_backup_success_timestamp_seconds", "Last successful off-host backup")
requests = Counter("cxop_write_requests", "Write attempts", ["target"])
failures = Counter("cxop_write_failures", "Failed write attempts", ["target"])
retries = Counter("cxop_write_retries", "Retried write attempts", ["target"])
retried_samples = Counter("cxop_retried_samples", "Samples in retried batches", ["target"])
latency = Histogram("cxop_write_seconds", "Write attempt duration", ["target"])
_last: dict[tuple[str, str], float] = {}


def warn(event: str, scope: str = "") -> None:
    # Only callers' static categories and configured topic/target names are logged.
    key = event, scope
    now = time.monotonic()
    if now - _last.get(key, -1e12) >= 30:
        _last[key] = now
        logging.warning(json.dumps({"event": event, "scope": scope}))
