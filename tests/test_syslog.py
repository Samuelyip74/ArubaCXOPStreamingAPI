import asyncio
import json
import ssl
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from cxop.ap_reporting import Report
from cxop.inventory import DAY, snapshot
from cxop.outbox import Outbox
from cxop.syslog import MAX_BYTES, enqueue, receive_tls, read_tls_frame
from tools.workspaces import render


class SyslogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Outbox(Path(root.name) / "outbox.sqlite", 8 << 20, 0)
        self.addCleanup(self.db.close)
        self.now = int(time.time())
        self.roster = {"ap-one": ("north", "North", "Library")}
        self.peer = "192.0.2.10"

    def send(self, peer=None, data=b"<132>1 2026-01-01T10:00:00Z ap-name radio - - - link down"):
        return enqueue(self.db, "west", [(peer or self.peer, data, time.time_ns())])

    async def test_rest_discovery_and_sender_filter(self):
        fields = {"serialNumber": "A", "siteId": "north", "siteName": "North",
                  "deviceName": "Library", "ipv4": self.peer}
        fetch = AsyncMock(return_value={"count": 1, "total": 1, "items": [fields]})
        addresses = set()
        devices = await snapshot(fetch, {"A": "ap-one"}, addresses)
        self.db.reconcile(devices, self.now, 30 * DAY, addresses)
        self.assertEqual(self.send("192.0.2.99", b"<14>Library claimed sender"), {"unmatched": 1})
        self.assertIsNone(self.db.next_syslog())
        self.assertEqual(self.send(data=b"x" * (MAX_BYTES + 1)), {"invalid": 1})
        self.assertEqual(self.send(data=b"<192>bad priority"), {"invalid": 1})
        self.assertEqual(self.send(), {"queued": 1})
        row, body = self.db.next_syslog()
        stream, = json.loads(body)["streams"]
        self.assertEqual(stream["stream"], {"source": "cxop_syslog", "workspace": "west"})
        line = json.loads(stream["values"][0][1])
        self.assertEqual((line["ap"], line["site_id"], line["sender"], line["severity"], line["facility"]),
                         ("ap-one", "north", self.peer, "warning", 16))
        self.db.ack_syslog(row)
        self.assertIsNone(self.db.next_syslog())

    def test_duplicate_missing_and_stale_inventory(self):
        peers = {(self.peer, "ap-one"), (self.peer, "ap-two")}
        self.db.reconcile(dict(self.roster, **{"ap-two": ("south", "South", "Gym")}),
                          self.now, DAY, peers)
        self.assertEqual(self.send(), {"unmatched": 1})
        self.db.reconcile(self.roster, self.now - 3 * DAY, DAY, {(self.peer, "ap-one")})
        self.assertEqual(self.send(), {"unmatched": 1})
        self.db.reconcile({}, self.now, 30 * DAY)
        self.assertEqual(self.send(), {"unmatched": 1})
        self.assertIsNone(self.db.next_syslog())

    def test_stream_address_change_order_expiry_and_retirement(self):
        def report(ip, stamp):
            event = Report("A", stamp, "APInfo", {"ip_v4": ip})
            self.db.put_radio_frames([(b"", 0)], (), (), (), [("west", "ap-one", event)])

        self.db.reconcile(self.roster, self.now, DAY)
        report(self.peer, (self.now - DAY - 10) * 1000)
        self.assertEqual(self.send(), {"unmatched": 1})
        report(self.peer, self.now * 1000)
        self.assertEqual(self.send(), {"queued": 1})
        report("192.0.2.11", self.now * 1000 + 10)
        report(self.peer, self.now * 1000 + 5)
        self.assertEqual(self.send(), {"unmatched": 1})
        self.assertEqual(self.send("192.0.2.11"), {"queued": 1})
        self.db.reconcile({}, self.now, DAY)
        report("192.0.2.11", self.now * 1000 + 20)
        self.assertEqual(self.send("192.0.2.11"), {"unmatched": 1})

    def test_workspace_listener_is_opt_in_and_uses_distinct_ports(self):
        source = {"id": "west", "inventory_url": "https://west.example/aps"}
        other = dict(source, id="east", syslog_udp_port=5515)
        deployment = json.loads(render([source, other], "ha.example")["compose.json"])["services"]
        self.assertNotIn("ports", deployment["collector"])
        self.assertEqual(deployment["collector-east"]["ports"], ["${BIND_IP}:5515:5514/udp"])
        self.assertEqual(deployment["collector-east"]["profiles"], ["ha-active"])
        for invalid in (True, 0, 65536, "5514", 5515):
            with self.assertRaises(ValueError):
                render([dict(source, syslog_udp_port=invalid), other])

        tls = dict(source, syslog_tls_port=6514, syslog_udp_port=6514)
        services = json.loads(render([tls, other])["compose.json"])["services"]
        self.assertEqual(services["collector"]["ports"],
                         ["${BIND_IP}:6514:5514/udp", "${BIND_IP}:6514:6514/tcp"])
        self.assertEqual(services["collector"]["environment"]["CXOP_SYSLOG_TLS_ENABLED"], "true")
        with self.assertRaises(ValueError):
            render([tls, dict(other, syslog_tls_port=6514)])

    async def test_octet_counting_preserves_bytes_and_frame_boundaries(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"5 a\nb c3 end")
        self.assertEqual(await read_tls_frame(reader), b"a\nb c")
        self.assertEqual(await read_tls_frame(reader), b"end")
        for prefix in (b"0 ", b"01 ", b"8193 ", b"<14>text\n", b"-3 "):
            reader = asyncio.StreamReader()
            reader.feed_data(prefix)
            reader.feed_eof()
            with self.assertRaises(ValueError):
                await read_tls_frame(reader)

    async def test_mutual_tls_trust_and_discovery_are_independent(self):
        config = self.db.path.parent
        for name in ("syslog", "client"):
            subprocess.run(["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-x509", "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                            "-out", str(config / f"{name}.crt"), "-keyout", str(config / f"{name}.key")],
                           check=True, capture_output=True)
        (config / "syslog-client-ca.crt").write_bytes((config / "client.crt").read_bytes())
        self.db.reconcile(self.roster, self.now, DAY, {("127.0.0.1", "ap-one")})
        context = ssl.create_default_context(cafile=str(config / "syslog.crt"))
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        start = asyncio.start_server
        ready = asyncio.get_running_loop().create_future()

        async def start_local(handler, host, port, **kwargs):
            server = await start(handler, "127.0.0.1", 0, **kwargs)
            ready.set_result(server.sockets[0].getsockname()[1])
            return server

        class LocalStore:
            async def call(self, fn, *args):
                return fn(*args)

        with patch("cxop.syslog.asyncio.start_server", start_local):
            task = asyncio.create_task(receive_tls(LocalStore(), self.db, "west", config))
            try:
                port = await asyncio.wait_for(ready, 5)
                async def connect(peer="127.0.0.1", hostname="localhost"):
                    return await asyncio.open_connection("127.0.0.1", port, local_addr=(peer, 0),
                                                         ssl=context, server_hostname=hostname)
                with self.assertRaises((ssl.SSLError, ConnectionError)):
                    await connect()
                context.load_cert_chain(config / "client.crt", config / "client.key")
                with self.assertRaises(ssl.SSLCertVerificationError):
                    await connect(hostname="wrong.example")
                for peer in ("127.0.0.2", "127.0.0.1"):
                    _, writer = await connect(peer)
                    writer.write(b"8 <14>test")
                    await writer.drain()
                    writer.close()
                    await writer.wait_closed()
                    await asyncio.sleep(0)
                    if peer.endswith(".2"):
                        self.assertIsNone(self.db.next_syslog())
                _, body = self.db.next_syslog()
                line = json.loads(json.loads(body)["streams"][0]["values"][0][1])
                self.assertEqual((line["ap"], line["transport"], line["sender"]), ("ap-one", "tls", "127.0.0.1"))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
