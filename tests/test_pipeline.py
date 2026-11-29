import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from google.protobuf.any_pb2 import Any
from google.protobuf.wrappers_pb2 import Int64Value

from cxop.config import ap_identity, capture, targets
from cxop.outbox import Full, Outbox
from cxop.schema import DiscoveredAPs, Envelope, Invalid, Observation, Route, decode, sample_lines, timestamp_ms
from cxop.service import Store, collect, deliver, encode_frame, persist, receive_group, run_sources
from cxop.auth import OAuth, inventory_credential, read_token
from cxop.v3044 import VERSION, stream, verify_bundle


class MappingTests(unittest.TestCase):
    """Use Google well-known types exclusively to exercise the generic router."""
    def setUp(self):
        self.message = Any()
        self.message.Pack(Int64Value(value=9))
        route = Route(Int64Value, lambda value, env: [value.value])
        self.release = SimpleNamespace(envelope=Any, routes={"test": {"chosen": route}},
                                       unpack=lambda msg: Envelope("chosen", msg.value, None, msg.TypeName()))

    def test_envelope_before_payload(self):
        self.assertEqual(decode(self.release, "test", self.message.SerializeToString(), ("chosen",)), [9])

    def test_reject_unselected_or_unknown_event(self):
        raw = self.message.SerializeToString()
        for selected in [(), ("unknown",)]:
            with self.assertRaises(Invalid):
                decode(self.release, "test", raw, selected)
        self.release.routes["test"].clear()
        with self.assertRaises(Invalid):
            decode(self.release, "test", raw, ("chosen",))

    def test_corrupt_envelope_or_payload(self):
        self.message.value = b"\xff"
        for raw in [b"\xff", self.message.SerializeToString()]:
            with self.assertRaises(Invalid):
                decode(self.release, "test", raw, ("chosen",))

    def test_any_type_mismatch(self):
        self.message.Pack(Any())
        with self.assertRaises(Invalid):
            decode(self.release, "test", self.message.SerializeToString(), ("chosen",))

    def test_timestamp_units(self):
        now = 1700000000000
        for value, unit in [(now // 1000, "s"), (now, "ms"), (now * 1000 + 1, "us"),
                            (now * 1000000 + 999999, "ns")]:
            self.assertEqual(timestamp_ms(value, unit, now), now)
        for value, unit in [(now, "s"), (now, "?"), (True, "ms"), (3.2, "us"),
                            (now - 365 * 86400000, "ms")]:
            with self.assertRaises(Invalid):
                timestamp_ms(value, unit, now)

    def test_approved_mapping(self):
        data = Observation("ap_test", "internal", 0, 1700000000)
        self.assertEqual(sample_lines([data], {"ap_test": "s"}, {"internal": "ap-00001"},
                                      1700000000000)[0][1],
                         'ap_test{ap="ap-00001"} 0 1700000000000\n')

    def test_invalid_sample_batch(self):
        for name, device, value in [("other", "key", 1), ("ap_test", "unknown", 2),
                                    ("ap_test", "key", True), ("ap_test", "key", float("nan"))]:
            with self.assertRaises(Invalid):
                sample_lines([Observation(name, device, value, 1700000000)], {"ap_test": "s"},
                             {"key": "ap-00001"}, 1700000000000)


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_automatic_identity_commit_restart_and_failover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            identity = ap_identity(root, {})
            self.assertIsInstance(identity, DiscoveredAPs)
            ident = "source-ap-for-test"
            obs = Observation("ap_test", ident, 1, 1700000000)
            cfg = SimpleNamespace(release=None, inventory=identity, units={"ap_test": "s"},
                                  streams={t: SimpleNamespace(event_types=(), route_key=t) for t in ("ap-monitoring", "unified-client")})
            with patch("cxop.service.decode", return_value=[obs]), patch("cxop.service.time.time_ns", return_value=1700000000000000000):
                self.assertIsNone(encode_frame(cfg, "unified-client", b""))
                frame = encode_frame(cfg, "ap-monitoring", b"")
            alias, = identity.pending
            self.assertNotIn(ident.encode(), frame[0])
            self.assertIn(alias.encode(), frame[0])
            store = Store()
            path = root / "queue"
            db = await store.call(Outbox, path, 1 << 20, 0)
            try:
                await persist("ap-monitoring", [frame], store, db, identity)
                self.assertEqual(identity.known, {alias})
                self.assertFalse(identity.pending)
                await store.call(db.close)
                db = await store.call(Outbox, path, 1 << 20, 0)
                self.assertEqual(await store.call(db.discovered_aliases), {alias})
                for target in ("vm1", "vm2"):
                    self.assertEqual((await store.call(db.batch, target))[1:], frame)
                standby = DiscoveredAPs()
                self.assertEqual(standby.alias(ident, set()), alias)
            finally:
                await store.call(db.close)
                store.pool.shutdown()

    def test_budget_only_consumed_by_valid_frames(self):
        registry = DiscoveredAPs(limit=1)
        def lines(*devices):
            return sample_lines([Observation("ap_test", d, 1, 1700000000) for d in devices],
                                {"ap_test": "s"}, registry, 1700000000000)
        for other in ("", "bad\nfield", "another-device"):
            with self.assertRaises(Invalid):
                lines("first-device", other)
            self.assertFalse(registry.pending)
        lines("first-device", "first-device")
        with self.assertRaises(Invalid):
            lines("another-device")
        self.assertEqual(len(registry.pending), 1)

    def test_existing_inventory_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory.json").write_text('{"existing":"ap-00001"}')
            self.assertEqual(ap_identity(root, {}), {"existing": "ap-00001"})
            self.assertIsInstance(ap_identity(root, {"ap_identity": "automatic"}), DiscoveredAPs)


class QueueTests(unittest.TestCase):
    def test_standalone_releases_frames_after_one_ack(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, {"VM1_HOST": "vm1", "CXOP_STANDALONE": "true"}, clear=True):
            destinations = tuple(targets())
            self.assertEqual(destinations, ("vm1",))
            path = Path(directory) / "local.sqlite"
            db = Outbox(path, 4 << 20, 0, destinations)
            db.put(b"metric 1\n", 1)
            db.close()
            db = Outbox(path, 4 << 20, 0, destinations)
            try:
                last, _, count = db.batch("vm1")
                db.ack("vm1", last, count)
                self.assertEqual(db.db.execute("SELECT count(*) FROM frames").fetchone()[0], 0)
            finally:
                db.close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "queue"
        self.db = Outbox(self.path, 1024 * 1024, 0)
        self.addCleanup(lambda: self.db.close())

    def test_checkpoint_survives_restart(self):
        self.db.put(b"stable", 2)
        first = self.db.batch("vm1")
        self.db.ack("vm1", first[0], first[2])
        self.db.close()
        self.db = Outbox(self.path, 1024 * 1024, 0)
        self.assertIsNone(self.db.batch("vm1"))
        self.assertEqual(self.db.batch("vm2"), first)
        self.db.ack("vm2", first[0], 2)
        self.db.ack("vm2", first[0], 2)
        self.assertEqual([(t, n) for t, n, _ in self.db.stats()], [("vm1", 0), ("vm2", 0)])
        self.assertEqual(self.db.db.execute("select count(*) from frames").fetchone(), (0,))

    def test_disk_full_preserves_backlog(self):
        self.db.put(b"old", 1)
        for body in [bytes(2 << 20), b"small"]:
            if body == b"small":
                self.db.reserve = 1 << 62
            with self.assertRaises(Full):
                self.db.put(body, 2)
            self.assertEqual(self.db.batch("vm1")[1:], (b"old", 1))

    def test_batch_limits(self):
        for _ in range(257):
            self.db.put(b"x", 1)
        self.assertEqual(self.db.batch("vm2")[2], 256)

    def test_group_rollback_and_checkpoint_counts(self):
        self.db.put_many([(b"a", 1), (b"b", 3)])
        with self.assertRaises(Full):
            self.db.put_many([(b"rollback", 2), (bytes(2 << 20), 3)], ("new-alias",))
        self.assertFalse(self.db.discovered_aliases())
        for target in ("vm1", "vm2"):
            self.assertEqual(self.db.batch(target)[1:], (b"ab", 4))
        self.assertEqual([row[1] for row in self.db.stats()], [4, 4])


class CommitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store()
        self.db = await self.store.call(Outbox, Path(self.tmp.name) / "queue", 4 << 20, 0)
        self.incoming = asyncio.Queue()
        self.socket = SimpleNamespace(recv=self.incoming.get)
        self.encoded = asyncio.Event()

        def encode(cfg, topic, raw):
            self.encoded.set()
            return raw, 1

        self.enterContext(patch("cxop.service.encode_frame", side_effect=encode))

    async def asyncTearDown(self):
        await self.store.call(self.db.close)
        self.store.pool.shutdown()
        self.tmp.cleanup()

    async def group(self, limit=64, wait=1):
        return await receive_group(self.socket, None, "test", [None], self.store, self.db, limit, wait)

    async def test_single_stream_count_limit(self):
        for body in (b"a", b"b", b"c"):
            self.incoming.put_nowait(body)
        with patch.object(self.db, "put_many", wraps=self.db.put_many) as put:
            await self.group(limit=2)
            put.assert_called_once_with([(b"a", 1), (b"b", 1)])
        self.assertEqual(self.incoming.qsize(), 1)

    async def test_idle_flush_and_size_threshold(self):
        self.incoming.put_nowait(b"a")
        await asyncio.wait_for(self.group(wait=0.01), 1)
        self.incoming.put_nowait(bytes(1 << 20))
        self.incoming.put_nowait(b"next")
        await self.group()
        self.assertEqual(self.incoming.qsize(), 1)
        self.assertEqual([row[1] for row in await self.store.call(self.db.stats)], [2, 2])

    async def test_shutdown_flushes_partial_group(self):
        self.incoming.put_nowait(b"partial")
        task = asyncio.create_task(self.group())
        await self.encoded.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual((await self.store.call(self.db.batch, "vm1"))[1:], (b"partial", 1))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_starts_before_invalid_capture_and_remains_running(self):
        started = asyncio.Event()
        stream_error = asyncio.Event()
        resumed = asyncio.Event()

        async def poll(*args):
            started.set()
            await stream_error.wait()
            resumed.set()
            await asyncio.Future()

        def warn(event):
            self.assertTrue(started.is_set())
            self.assertEqual(event, "stream_configuration_failed")
            stream_error.set()

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "CXOP_STREAM_BASE_URL": "wss://test.invalid",
            "CXOP_INVENTORY_TOKEN_FILE": "inventory-token",
        }, clear=True), patch("cxop.inventory.poll", poll), patch("cxop.service.m.warn", warn):
            worker = asyncio.create_task(run_sources(Path(directory), "https://test.invalid/aps",
                                                     True, None, None, 64, 0.01))
            try:
                await asyncio.wait_for(resumed.wait(), 2)
                self.assertFalse(worker.done())
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def test_forbidden_retries_refresh_token_and_stop_per_subscription(self):
        for statuses, expected in [
            ([403, 403, 403], ["a", "b", "c"]),
            ([403, 403, 101, 403, 403, 403], ["a", "b", "c", "c", "d", "e"]),
        ]:
            with self.subTest(statuses=statuses):
                exchange = Mock(side_effect=[(value, 7200) for value in "abcde"])
                topic = "ap-monitoring"
                subscription = stream(topic, {"api_version": "v1", "endpoint": "wss://test.invalid/v1/test",
                                              "event_types": ["test.event"]})
                cfg = SimpleNamespace(credential=OAuth(exchange), streams={topic: subscription},
                                      retry_start=1, retry_max=60)
                attempts = []
                for status in statuses:
                    attempt = MagicMock()
                    if status == 403:
                        attempt.__aenter__.side_effect = InvalidStatus(Response(403, "Forbidden", {}))
                    attempts.append(attempt)
                with (patch("cxop.service.DirectConnection", side_effect=attempts) as connect,
                      patch("cxop.service.asyncio.sleep", new_callable=AsyncMock) as sleep,
                      patch("cxop.service.receive_group", side_effect=ConnectionError),
                      patch("cxop.service.m.warn") as warn):
                    await asyncio.wait_for(collect(cfg, topic, None, None, 64, 0.01), timeout=2)
                headers = [call.kwargs["additional_headers"]["Authorization"] for call in connect.call_args_list]
                self.assertEqual(headers, ["Bearer " + value for value in expected])
                self.assertEqual(sleep.await_count, len(statuses) - 1)
                warn.assert_called_with("subscription_forbidden_retries_exhausted", topic)

    async def test_inventory_renews_after_daily_idle(self):
        environment = {"CXOP_INVENTORY_TOKEN_ENDPOINT": "https://issuer.example.invalid/token",
                       "CXOP_INVENTORY_TOKEN_FILE": "unused"}
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, environment, clear=True):
            directory = Path(temp)
            (directory / "client-id").write_text("demo")
            secret = directory / "client-secret"
            secret.write_text("first")
            provider = inventory_credential(directory)
            with patch("cxop.auth.http.client.HTTPSConnection") as connect, patch("cxop.auth.time") as clock:
                clock.monotonic.side_effect = [100, 200, 86500]
                connection = connect.return_value
                response = connection.getresponse.return_value
                response.status = 200
                response.read.side_effect = [
                    json.dumps(dict(access_token=t, token_type="Bearer", expires_in=7200)).encode()
                    for t in ("one", "two")
                ]
                self.assertEqual(await provider.get(), "one")
                self.assertEqual(await provider.get(), "one")
                secret.write_text("second")
                self.assertEqual(await provider.get(), "two")
                self.assertEqual(connection.request.call_count, 2)
                self.assertEqual(connection.request.call_args.args[:3], (
                    "POST", "/token", "grant_type=client_credentials&client_id=demo&client_secret=second"))

    async def test_credentials_cached_across_topics_and_renewed(self):
        exchange = Mock(side_effect=[("one", 120), ("two", 120)])
        provider = OAuth(exchange)
        self.assertEqual(await asyncio.gather(provider.get(), provider.get()), ["one", "one"])
        provider.refresh = 0
        self.assertEqual(await provider.get(), "two")
        self.assertEqual(exchange.call_count, 2)

    async def test_rejected_token_invalidates_only_current_generation(self):
        provider = OAuth(Mock(side_effect=[("one", 120), ("two", 120)]))
        self.assertEqual(await provider.get(), "one")
        provider.rejected("one")
        self.assertEqual(await provider.get(), "two")
        provider.rejected("one")
        self.assertEqual(await provider.get(), "two")

    async def test_retry_identical_bytes_and_independent_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store()
            db = await store.call(Outbox, Path(tmp) / "queue", 1 << 20, 0)
            await store.call(db.put, b"stable", 1)
            sender = Mock(side_effect=[OSError(), None])
            with patch("cxop.service.backoff", return_value=0):
                task = asyncio.create_task(deliver("vm1", "unused", None, store, db, sender))
                try:
                    async with asyncio.timeout(3):
                        while await store.call(db.batch, "vm1"):
                            await asyncio.sleep(0.01)
                    self.assertEqual(sender.call_count, 2)
                    self.assertEqual(sender.call_args_list[0], sender.call_args_list[1])
                    self.assertIsNotNone(await store.call(db.batch, "vm2"))
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    await store.call(db.close)
                    store.pool.shutdown()


class ConfigTests(unittest.TestCase):
    def test_ap_versions_select_independent_routes(self):
        for version, key in [("v1", "ap-monitoring"), ("v1alpha1", "ap-monitoring-v1alpha1")]:
            event = "test." + version + ".state"
            settings = {"endpoint": f"wss://test.invalid/{version}/test", "api_version": version,
                        "event_types": [event]}
            selected = stream("ap-monitoring", settings)
            self.assertEqual(selected.route_key, key)
            cfg = SimpleNamespace(release=None, streams={"ap-monitoring": selected}, units={}, inventory={})
            with patch("cxop.service.decode", return_value=[]) as decoder:
                encode_frame(cfg, "ap-monitoring", b"")
                decoder.assert_called_once_with(None, key, b"", (event,))
            other = "v1" if version == "v1alpha1" else "v1alpha1"
            with self.assertRaises(ValueError):
                stream("ap-monitoring", {**settings, "event_types": ["test." + other + ".state"]})
            if version == "v1alpha1":
                with self.assertRaises(ValueError):
                    stream("gateway", settings)

    def test_stream_contract(self):
        settings = {"endpoint": "wss://test.invalid/v1/test", "api_version": "v1",
                    "event_types": ["test.one", "test.two"]}
        url, headers = stream("ap-monitoring", settings).connection("opaque")
        self.assertTrue(url.endswith("?event-types=test.one%2Ctest.two"))
        self.assertEqual(headers, {"Authorization": "Bearer opaque"})
        for key, value in [("api_version", "v1alpha1"), ("event_types", []),
                           ("endpoint", "wss://test.invalid/v1alpha1/test"),
                           ("endpoint", "ws://test.invalid/v1/test")]:
            with self.assertRaises(ValueError):
                stream("ap-monitoring", {**settings, key: value})

    def test_duplicate_destinations(self):
        with patch.dict(os.environ, {"VM1_HOST": "same", "VM2_HOST": "same"}):
            with self.assertRaises(ValueError):
                targets()

    def test_capture_requires_release_and_schemas(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "capture.json").write_text(json.dumps({"version": VERSION, "streams": {}}))
            with self.assertRaises(ValueError):
                capture(root)
            (root / "token").write_text("bad\nheader")
            with self.assertRaises(ValueError):
                read_token(root / "token")

    def test_manifest_detects_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = ["test.proto", "test_pb2.py", "adapter.py"]
            for name in names:
                (root / name).touch()
            manifest = {"version": VERSION, "source": "unit test", "sha256": {
                name: hashlib.sha256(b"").hexdigest() for name in names}}
            (root / "manifest.json").write_text(json.dumps(manifest))
            verify_bundle(root)
            (root / "test.proto").write_text("changed")
            with self.assertRaises(ValueError):
                verify_bundle(root)
