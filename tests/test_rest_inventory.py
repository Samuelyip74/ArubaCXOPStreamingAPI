import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from cxop.inventory import DAY, Export, snapshot
from cxop.outbox import Outbox
from cxop.schema import serial_alias


def page(serial: str, cursor: str | None) -> dict:
    return {"count": 1, "total": 2, "next": cursor, "items": [
        {"serialNumber": serial, "deviceName": "Library", "siteId": "123", "siteName": "School A"}]}


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    @patch.dict("os.environ", CXOP_INVENTORY_SITE_IDS="456,789")
    async def test_selected_sites_across_pages(self):
        first, last = page("A", "next"), page("B", None)
        first["items"][0].update(ipAddress="192.0.2.1")
        last["items"][0].update(ipAddress="192.0.2.2", siteId="456")
        addresses = set()
        result = await snapshot(AsyncMock(side_effect=[first, last]), None, addresses)
        self.assertEqual(set(result), {serial_alias("B")})
        self.assertEqual(addresses, {("192.0.2.2", serial_alias("B"))})

    @patch.dict("os.environ", CXOP_INVENTORY_SITE_IDS="456")
    def test_hidden_sites_stay_out_of_cached_metrics(self):
        view = Export()
        view.rows = [("a", "123", "North", "Lab"), ("b", "456", "South", "Gym")]
        view.status_rows = [("a", "123", True, 1000)]
        view.freshness = [("a", "123", "rest", 1000)]
        view.radios = [("a", 1, "5G", "{}", 1000)]
        self.assertEqual([sample.labels["ap"] for metric in view.collect() for sample in metric.samples], ["b"])

    async def test_cursor_and_aliases(self):
        fetch = AsyncMock(side_effect=[page("A", "opaque"), page("B", None)])
        result = await snapshot(fetch, {"A": "ap-00001"})
        self.assertEqual(set(result), {"ap-00001", serial_alias("B")})
        self.assertEqual([call.args for call in fetch.await_args_list], [("",), ("opaque",)])

    async def test_incomplete_or_repeated_page_rejected(self):
        for pages in ([page("A", None)], [page("A", "x"), page("A", None)],
                      [page("A", "x"), page("B", "x")], [page("A", "x"), TimeoutError()]):
            with self.assertRaises((ValueError, TimeoutError)):
                await snapshot(AsyncMock(side_effect=pages), None)


class ReconciliationTests(unittest.TestCase):
    def test_restart_rename_move_silent_device_and_retirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outbox"
            db = Outbox(path, 1 << 22, 0)
            db.reconcile({"a": ("1", "North", "Library"), "b": ("1", "North", "Gym")}, DAY, 30*DAY)
            moved = {"a": ("2", "South", "Gym 2")}
            db.reconcile(moved, 2*DAY, 30*DAY)
            db.close()
            db = Outbox(path, 1 << 22, 0)
            try:
                db.put_status_batch(b"report", 1, [("a", 0, 2000), ("a", 1, 1000), ("b", 1, 1900)], {"a": 2000})
                db.put_many([(b"radio", 1)], seen={"a": 2500})
                db.put_many([(b"delayed", 1)], seen={"a": 1800})
                self.assertEqual(set(db.freshness_rows()), {("a", "2", "rest", 2000), ("a", "2", "stream", 2500)})
                self.assertIn(("a", "2", 0, 2000), db.last_status_rows())
                self.assertEqual(db.inventory_state()[0], 2*DAY)
                with unittest.mock.patch("cxop.outbox.time.time", return_value=29*DAY):
                    db.put_many([(b"sample", 1)], (), ("b",))
                db.reconcile(moved, 32*DAY, 30*DAY)
                self.assertEqual(len(db.inventory_state()[1]), 2)
                db.reconcile(moved, 59*DAY, 30*DAY)
                self.assertEqual(db.inventory_state()[1], [("a", "2", "South", "Gym 2")])
                self.assertEqual(db.last_status_rows(), [("a", "2", 0, 2000)])
                db.reconcile({"b": ("1", "North", "Reinstalled")}, 60*DAY, 30*DAY)
                self.assertEqual(len(db.inventory_state()[1]), 2)
            finally:
                db.close()
