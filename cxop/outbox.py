"""Single owner, SQLite rollback journal. Commit the whole validated frame atomically."""
import json
import shutil
import sqlite3
import time
from pathlib import Path

DESTINATIONS = ("vm1", "vm2")


class Full(Exception):
    pass


class Outbox:
    def __init__(self, path: Path, limit: int, reserve: int, destinations=DESTINATIONS):
        self.path = path
        self.reserve = reserve
        self.limit = limit
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA synchronous=FULL")
        page = self.db.execute("PRAGMA page_size").fetchone()[0]
        if limit < 16 * page or reserve < 0:
            raise ValueError("outbox limits")
        pages = self.db.execute(f"PRAGMA max_page_count={limit // page}").fetchone()[0]
        if pages > limit // page:
            raise ValueError("existing database exceeds limit")
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS radio_info(device TEXT, slot INTEGER, mac TEXT, band TEXT,
                    since INTEGER, stamp INTEGER, active INTEGER, details TEXT, ap TEXT, PRIMARY KEY(device,slot));
                CREATE TABLE IF NOT EXISTS client_states(client BLOB PRIMARY KEY, ap TEXT, state TEXT,
                    ts INTEGER, since INTEGER, snr INTEGER);
                CREATE INDEX IF NOT EXISTS client_states_ap ON client_states(ap);
                CREATE TABLE IF NOT EXISTS client_stats(client BLOB PRIMARY KEY, ap TEXT, ts INTEGER,
                    snr INTEGER, counts TEXT, baseline INTEGER, rates TEXT);
                CREATE TABLE IF NOT EXISTS client_active_aps(ap TEXT PRIMARY KEY,ts INTEGER);
                CREATE TABLE IF NOT EXISTS ap_detail_queue(id INTEGER PRIMARY KEY, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS client_detail_queue(id INTEGER PRIMARY KEY, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS client_detail_secret(id INTEGER PRIMARY KEY, secret BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS alert_queue(id INTEGER PRIMARY KEY, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS frames(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, body BLOB NOT NULL,
                    samples INTEGER NOT NULL, queued REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS cursors(
                    target TEXT PRIMARY KEY, last INTEGER NOT NULL, pending INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS discovered_aps(alias TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS managed_aps(
                    ap TEXT PRIMARY KEY, site_id TEXT, site TEXT, name TEXT,
                    missing_since INTEGER, last_sample INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS ap_freshness(ap TEXT, source TEXT, reported_ms INTEGER, PRIMARY KEY(ap,source));
                CREATE TABLE IF NOT EXISTS ap_rest_status(ap TEXT PRIMARY KEY, online INTEGER, reported_ms INTEGER);
                CREATE TABLE IF NOT EXISTS syslog_peers(
                    ap TEXT PRIMARY KEY, ip TEXT, observed_ms INTEGER, source TEXT);
                CREATE INDEX IF NOT EXISTS syslog_peers_by_ip ON syslog_peers(ip);
                CREATE TABLE IF NOT EXISTS syslog_queue(id INTEGER PRIMARY KEY, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS inventory_poll(id INTEGER PRIMARY KEY, synced INTEGER);
            """)
            existing = {row[0] for row in self.db.execute("SELECT target FROM cursors")}
            if existing and existing != set(destinations):
                raise ValueError("Existing outbox belongs to a different deployment mode")
            self.db.executemany("INSERT OR IGNORE INTO cursors VALUES (?,0,0)",
                                [(t,) for t in destinations])

    def queue_alert(self, body: bytes) -> None:
        if (len(body) > 1 << 20 or shutil.disk_usage(self.path.parent).free < self.reserve + len(body)
                or self.db.execute("SELECT count(*) FROM alert_queue").fetchone()[0] >= 10000):
            raise Full()
        with self.db:
            self.db.execute("INSERT INTO alert_queue(body) VALUES (?)", (body,))

    def next_syslog(self):
        return self.db.execute("SELECT id,body FROM syslog_queue ORDER BY id LIMIT 1").fetchone()

    def ack_syslog(self, item):
        with self.db:
            self.db.execute("DELETE FROM syslog_queue WHERE id=?", (item,))

    def next_ap_detail(self):
        return self.db.execute("SELECT id,body FROM ap_detail_queue ORDER BY id LIMIT 1").fetchone()

    def ack_ap_detail(self,item):
        with self.db:
            self.db.execute("DELETE FROM ap_detail_queue WHERE id=?", (item,))

    def next_client_detail(self) -> tuple | None:
        return self.db.execute("SELECT id,body FROM client_detail_queue ORDER BY id LIMIT 1").fetchone()

    def ack_client_detail(self, item: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM client_detail_queue WHERE id=?", (item,))

    def next_alert(self) -> tuple | None:
        return self.db.execute("SELECT id,body FROM alert_queue ORDER BY id LIMIT 1").fetchone()

    def ack_alert(self, item: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM alert_queue WHERE id=?", (item,))

    def put(self, body: bytes, count: int) -> None:
        self.put_many([(body, count)])

    def put_status_batch(self, body: bytes, count: int, reports: list[tuple], data: dict[str, int] | None = None) -> None:
        self.put_many([(body, count)], reports=reports, rest_seen=data)

    def freshness_rows(self) -> list[tuple]:
        return self.db.execute("""SELECT f.ap, m.site_id, f.source, f.reported_ms
            FROM ap_freshness f JOIN managed_aps m ON m.ap=f.ap""").fetchall()

    def last_status_rows(self) -> list[tuple]:
        return self.db.execute("""SELECT s.ap, m.site_id, s.online, s.reported_ms
            FROM ap_rest_status s JOIN managed_aps m ON m.ap=s.ap""").fetchall()

    def discovered_aliases(self) -> set[str]:
        return {row[0] for row in self.db.execute("SELECT alias FROM discovered_aps")}

    def radio_rows(self):
        return self.db.execute("SELECT * FROM radio_info").fetchall()

    def radio_details(self):
        return self.db.execute("""SELECT r.ap,slot,band,details,stamp FROM radio_info r
            JOIN managed_aps m ON r.ap=m.ap WHERE active=1""").fetchall()

    def put_radio_frames(self, frames, aliases, seen, radios, ap_reports=None):
        self.put_many(frames, aliases, seen, radios=radios, ap_reports=ap_reports)

    def put_many(self, frames: list[tuple[bytes, int]], aliases: tuple[str, ...] = (),
                 seen: tuple[str, ...] | dict[str, int] = (), reports: list[tuple] | None = None,
                 rest_seen: dict[str, int] | None = None, radios=(), ap_reports=None) -> None:
        if not frames:
            return
        if shutil.disk_usage(self.path.parent).free < self.reserve + sum(len(body) for body, _ in frames):
            raise Full()
        queued = time.time()
        count = sum(samples for _, samples in frames)
        try:
            with self.db:
                if ap_reports:
                    from .ap_reporting import queue_reports
                    for _, ap, report in ap_reports:
                        if report.kind == "APInfo" and "ip_v4" in report.fields:
                            self._set_syslog_peer(ap, report.fields["ip_v4"], report.stamp, "stream")
                    queue_reports(self.db, ap_reports)
                if radios:
                    self.db.executemany("INSERT OR REPLACE INTO radio_info VALUES (?,?,?,?,?,?,?,?,?)",
                        ((r.device,r.slot,r.mac,r.band,r.since,r.stamp,int(r.active),json.dumps(r.details),r.ap) for r in radios))
                for source, observed in (("stream", seen), ("rest", rest_seen)):
                    if isinstance(observed, dict) and observed:
                        self.db.executemany("""INSERT INTO ap_freshness SELECT ap,?,? FROM managed_aps
                            WHERE ap=? ON CONFLICT(ap,source) DO UPDATE SET
                            reported_ms=max(reported_ms,excluded.reported_ms)""",
                            ((source, stamp, ap) for ap, stamp in observed.items()))
                if reports:
                    self.db.executemany("""INSERT INTO ap_rest_status VALUES (?,?,?) ON CONFLICT(ap)
                        DO UPDATE SET online=excluded.online, reported_ms=excluded.reported_ms
                        WHERE excluded.reported_ms >= reported_ms""", reports)
                self.db.executemany("UPDATE managed_aps SET last_sample=? WHERE ap=? AND missing_since IS NOT NULL",
                                    ((int(queued), ap) for ap in seen))
                self.db.executemany("INSERT OR IGNORE INTO discovered_aps VALUES (?)",
                                    ((alias,) for alias in aliases))
                self.db.executemany("INSERT INTO frames(body,samples,queued) VALUES (?,?,?)",
                                    ((body, samples, queued) for body, samples in frames if samples))
                self.db.execute("UPDATE cursors SET pending=pending+?", (count,))
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                raise Full() from None
            raise

    def batch(self, target: str) -> tuple[int, bytes, int] | None:
        last, = self.db.execute("SELECT last FROM cursors WHERE target=?", (target,)).fetchone()
        rows = self.db.execute("SELECT id,body,samples FROM frames WHERE id>? ORDER BY id LIMIT 256",
                               (last,))
        chunks = []
        size = count = 0
        for row_id, body, samples in rows:
            if chunks and size + len(body) > 1024 * 1024:
                break
            chunks.append(body)
            size += len(body)
            count += samples
            last = row_id
        return (last, b"".join(chunks), count) if chunks else None

    def ack(self, target: str, last: int, count: int) -> None:
        with self.db:
            self.db.execute("UPDATE cursors SET last=?,pending=pending-? WHERE target=? AND last<?",
                            (last, count, target, last))
            self.db.execute("DELETE FROM frames WHERE id <= (SELECT min(last) FROM cursors)")

    def stats(self) -> list[tuple[str, int, float]]:
        return self.db.execute("""
            SELECT target,pending,coalesce((SELECT queued FROM frames
            WHERE id>last ORDER BY id LIMIT 1),0) FROM cursors
        """).fetchall()

    def utilization(self) -> float:
        used, = self.db.execute("""
            SELECT (page_count-freelist_count)*page_size
            FROM pragma_page_count, pragma_freelist_count, pragma_page_size
        """).fetchone()
        return used / self.limit

    def close(self) -> None:
        self.db.close()

    def inventory_state(self) -> tuple[int, list[tuple]]:
        row = self.db.execute("SELECT synced FROM inventory_poll WHERE id=1").fetchone()
        return (row[0] if row else 0,
                self.db.execute("SELECT ap,site_id,site,name FROM managed_aps").fetchall())

    def reconcile(self, devices: dict[str, tuple[str, str, str]], now: int, grace: int,
                  addresses: set[tuple[str, str]] | None = None) -> None:
        with self.db:
            self.db.execute("UPDATE managed_aps SET missing_since=coalesce(missing_since,?)", (now,))
            self.db.executemany("""
                INSERT INTO managed_aps(ap,site_id,site,name) VALUES (?,?,?,?)
                ON CONFLICT(ap) DO UPDATE SET site_id=excluded.site_id,site=excluded.site,
                    name=excluded.name,missing_since=NULL
            """, ((ap, *fields) for ap, fields in devices.items()))
            self.db.execute("DELETE FROM managed_aps WHERE max(missing_since,last_sample)<=?", (now-grace,))
            self.db.execute("DELETE FROM ap_freshness WHERE ap NOT IN (SELECT ap FROM managed_aps)")
            self.db.execute("DELETE FROM ap_rest_status WHERE ap NOT IN (SELECT ap FROM managed_aps)")
            if self.db.execute("SELECT count(*) FROM managed_aps").fetchone()[0] > 30000:
                raise ValueError("inventory capacity")
            self.db.execute("""DELETE FROM syslog_peers WHERE source='rest' OR ap NOT IN
                (SELECT ap FROM managed_aps WHERE missing_since IS NULL)""")
            for ip, ap in addresses or ():
                self._set_syslog_peer(ap, ip, now * 1000, "rest")
            self.db.execute("INSERT OR REPLACE INTO inventory_poll VALUES (1,?)", (now,))

    def _set_syslog_peer(self, ap, ip, observed_ms, source):
        self.db.execute("""INSERT INTO syslog_peers
            SELECT ap,?,?,? FROM managed_aps WHERE ap=? AND missing_since IS NULL
            ON CONFLICT(ap) DO UPDATE SET ip=excluded.ip, observed_ms=excluded.observed_ms,
                source=excluded.source WHERE excluded.observed_ms >= observed_ms""",
                        (ip, observed_ms, source, ap))
