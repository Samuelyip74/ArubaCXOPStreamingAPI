"""IPv4 UDP and TLS syslog intake on the active workspace collector."""
import asyncio
from collections import Counter
import json
import re
import shutil
import socket
import ssl
import sqlite3
import time

from prometheus_client import Counter as Metric


MAX_BYTES = 8192
MAX_BATCH = 16
PRIORITY = re.compile(rb"^<([0-9]{1,3})>")
SEVERITIES = ("emergency", "alert", "critical", "error", "warning", "notice", "info", "debug")
packets = Metric("cxop_syslog_datagrams", "Received UDP syslog datagrams by admission outcome", ["outcome"])


tls_messages = Metric("cxop_syslog_tls_messages", "TLS syslog admission outcomes", ["outcome"])


def enqueue(db, workspace, batch, transport="udp"):
    """Resolve transport peers and enqueue accepted lines in one serialized store call."""
    results = Counter()
    identities = {}
    values = []
    now = time.time_ns()
    for peer, data, received in batch:
        if peer not in identities:
            rows = db.db.execute("""
                SELECT m.ap,m.site_id FROM syslog_peers s JOIN managed_aps m ON m.ap=s.ap
                WHERE s.ip=? AND m.missing_since IS NULL
                AND (s.source='rest' OR s.observed_ms>=?)
                AND EXISTS (SELECT 1 FROM inventory_poll WHERE id=1 AND synced>=?)
                LIMIT 2""", (peer, now // 1_000_000 - 86_400_000,
                             now // 1_000_000_000 - 172800)).fetchall()
            identities[peer] = rows[0] if len(rows) == 1 else None
        identity = identities[peer]
        if identity is None:
            results["unmatched"] += 1
            continue
        match = PRIORITY.match(data)
        if len(data) > MAX_BYTES or not match or (priority := int(match[1])) > 191:
            results["invalid"] += 1
            continue
        message = data[match.end():].rstrip(b"\r\n\0").decode("utf-8", "replace")
        if not message.strip():
            results["invalid"] += 1
            continue
        ap, site = identity
        line = dict(ap=ap, site_id=site, sender=peer, transport=transport, severity=SEVERITIES[priority % 8],
                    facility=priority // 8, message=message)
        values.append([str(received), json.dumps(line, separators=(",", ":"))])
    if values:
        body = json.dumps({"streams": [{"stream": {"source": "cxop_syslog", "workspace": workspace},
                                        "values": values}]}).encode()
        if (db.db.execute("SELECT count(*) FROM syslog_queue").fetchone()[0] >= 10000
                or shutil.disk_usage(db.path.parent).free < db.reserve + len(body)):
            results["queue_full"] += len(values)
        else:
            try:
                with db.db:
                    db.db.execute("INSERT INTO syslog_queue(body) VALUES (?)", (body,))
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_FULL:
                    raise
                results["queue_full"] += len(values)
            else:
                results["queued"] += len(values)
    return results


async def receive(store, db, workspace):
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        sock.bind(("0.0.0.0", 5514))
        while True:
            data, addr = await loop.sock_recvfrom(sock, MAX_BYTES + 1)
            batch = [(addr[0], data, time.time_ns())]
            while len(batch) < MAX_BATCH:
                try:
                    data, addr = sock.recvfrom(MAX_BYTES + 1)
                except BlockingIOError:
                    break
                batch.append((addr[0], data, time.time_ns()))
            outcomes = await store.call(enqueue, db, workspace, batch)
            for outcome, count in outcomes.items():
                packets.labels(outcome).inc(count)


async def read_tls_frame(reader):
    """Read one RFC 5425 octet-counted frame without buffering an unbounded prefix."""
    length = 0
    for _ in range(len(str(MAX_BYTES)) + 1):
        byte = await reader.readexactly(1)
        if byte == b" " and length:
            return await reader.readexactly(length)
        if not b"0" <= byte <= b"9" or (not length and byte == b"0"):
            break
        length = length * 10 + byte[0] - ord("0")
        if length > MAX_BYTES:
            break
    raise ValueError("invalid syslog frame length")


async def receive_tls(store, db, workspace, config):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(config / "syslog.crt", config / "syslog.key")
    client_ca = config / "syslog-client-ca.crt"
    if client_ca.exists():
        context.load_verify_locations(cafile=str(client_ca))
        context.verify_mode = ssl.CERT_REQUIRED

    clients = set()

    async def handle(reader, writer):
        task = asyncio.current_task()
        try:
            if len(clients) >= 128:
                return
            clients.add(task)
            peer = writer.get_extra_info("peername")[0]
            while True:
                async with asyncio.timeout(120):
                    message = await read_tls_frame(reader)
                outcomes = await store.call(enqueue, db, workspace,
                                            [(peer, message, time.time_ns())], "tls")
                for outcome, count in outcomes.items():
                    tls_messages.labels(outcome).inc(count)
        except ValueError:
            tls_messages.labels("invalid").inc()
        except (TimeoutError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            clients.discard(task)

    server = await asyncio.start_server(handle, "0.0.0.0", 6514, ssl=context,
                                        ssl_handshake_timeout=10, ssl_shutdown_timeout=3,
                                        limit=MAX_BYTES)
    try:
        await asyncio.Future()
    finally:
        server.close()
        for task in clients:
            task.cancel()
        await asyncio.gather(*clients, return_exceptions=True)
        await server.wait_closed()
