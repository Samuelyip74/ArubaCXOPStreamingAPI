import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cxop.rest_metrics import RadioSummary, device_samples, observations, usage_samples
from cxop.workspace import workspace_environment


class RestDashboardTests(unittest.IsolatedAsyncioTestCase):
    def test_radios_keep_independent_ids_and_missing_fields(self):
        first = list(device_samples("radios", {"radioNumber": 0, "channelUtilization": "70"}, "ap1"))
        second = list(device_samples("radios", {"radioNumber": 1, "channelUtilization": "nan",
                                                "clientCount": 0}, "ap1"))
        self.assertEqual(first, [("ap_rest_radio_utilization_percent", {"ap": "ap1", "radio": "0"}, 70)])
        self.assertEqual(second, [("ap_rest_radio_clients", {"ap": "ap1", "radio": "1"}, 0)])
        self.assertEqual(list(device_samples("radios", {"radioNumber": 11, "clientCount": 5}, "ap1")), [])

    async def test_client_counts_are_complete_and_site_scoped(self):
        pages = [{"count": 1, "total": 2, "next": "cursor",
                  "items": [{"siteId": "1", "status": "Connected", "clientName": "private"}]},
                 {"count": 1, "total": 2, "items": [{"siteId": "unknown", "status": "Connected"}]}]
        client = SimpleNamespace(list_unified_clients=AsyncMock(side_effect=pages),
                                 get_access_points_v1=None, get_radio_list_v1=None)
        rows = [row async for row in observations("clients", client, {}, {}, {"1"})]
        self.assertEqual(sum(n for _, _, n in rows), 1)
        self.assertIn(("cxop_rest_client_records", {"site_id": "1", "state": "Connected"}, 1), rows)
        self.assertTrue(all(labels.keys() == {"site_id", "state"} for _, labels, _ in rows))
        client.list_unified_clients.assert_awaited_with(limit=1000, next="cursor")
        client.list_unified_clients.side_effect = [pages[0], TimeoutError()]
        partial = []
        with self.assertRaises(TimeoutError):
            async for row in observations("clients", client, {}, {}, {"1"}):
                partial.append(row)
        self.assertEqual(partial, [])

    def test_school_radio_groups_and_incomplete_fields(self):
        summary = RadioSummary()
        common = dict(radioNumber=1, band="5 GHz", channel="36", clientCount=4,
                      txUtilization="10", rxUtilization="20", channelUtilization="60")
        summary.observe("1", common)
        summary.observe("1", dict(common, radioNumber=2, channelUtilization="30", clientCount=0))
        summary.observe("2", dict(common, channel="private", clientCount=None))
        rows = list(summary.samples())
        self.assertIn(("cxop_school_channel_utilization_percent", {"site_id":"1","band":"5 GHz","channel":"36"},45), rows)
        self.assertIn(("cxop_school_channel_clients", {"site_id":"1","band":"5 GHz","channel":"36"},4), rows)
        self.assertEqual(sum(n for m, tags, n in rows if tags["site_id"] == "2" and m.endswith("clients")), 0)
        self.assertFalse(any("private" in tags.values() for _, tags, _ in rows))

    def test_completed_usage_bucket_uses_source_time(self):
        data = dict(interval="5 mins", keys=["rxUsage","txUsage"], samples=[
            dict(ts="2025-01-01T00:00:00Z", data=[150, 225]),
            dict(ts="2025-01-01T00:05:00Z", data=[0, 10]),
            dict(ts="2025-01-01T00:00:00Z", data=[-1, 0])])
        self.assertEqual(list(usage_samples(data, "13", 1735689900)),
                         [("cxop_school_client_throughput_bps", {"site_id":"13"}, 10, 1735689600000)])
        with self.assertRaises(ValueError):
            list(usage_samples(dict(data, interval="unknown"), "13", 1735689900))

    def test_validate_poll_configuration(self):
        config = {"id": "one", "inventory_url": "https://one.invalid/network-monitoring/v1/aps"}
        for settings in ({"rest_metrics": ["other"]}, {"rest_metrics": ["aps", "aps"]}, {"rest_poll_seconds": 2}):
            with self.assertRaises(ValueError):
                workspace_environment(dict(config, **settings))
