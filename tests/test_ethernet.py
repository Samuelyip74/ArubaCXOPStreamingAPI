"""AP Ethernet port discovery and REST trend semantics."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cxop.ethernet import ethernet_port, read_port, trend_points


class EthernetTests(unittest.IsolatedAsyncioTestCase):
    def test_connector_identifies_ethernet_and_role_is_separate(self):
        row = dict(portIndex=2, name="eth0", connector="RJ45", isUplink=True, speed="2.5 Gbps")
        labels, speed = ethernet_port(row)
        self.assertEqual(labels, {"interface":"eth0","port":"2","role":"uplink"})
        self.assertEqual(speed, 2.5e9)
        for connector in ("USB", None, "unknown"):
            self.assertIsNone(ethernet_port(dict(row, portIndex=0, connector=connector)))
        self.assertIsNone(ethernet_port(dict(row, portIndex=7)))
        labels, speed = ethernet_port(dict(row, name="private-name", isUplink=False, speed="Auto"))
        self.assertEqual((labels["interface"], labels["role"], speed), ("RJ45","non-uplink",None))
        self.assertEqual(ethernet_port(dict(row, speed="100"))[1], 100e6)

    def test_trends_are_bound_to_device_port_and_source_time(self):
        payload = dict(metric="port_throughput", id="A/ports/2", graph=dict(keys=["rx","tx"], samples=[
            dict(timestamp="2025-01-01T00:00:00Z", data=[0, 12]),
            dict(timestamp="2025-01-01T00:01:00Z", data=[-1, 1])]))
        stamp = 1735689600000
        self.assertEqual(trend_points(payload, "A", "2", stamp+60000), [(stamp, 12, 0)])
        with self.assertRaises(ValueError):
            trend_points(payload, "A", "0", stamp)

    async def test_historical_bps_preserved_without_current_speed_assumption(self):
        payload = dict(metric="port_throughput", id="A/ports/2", samplingIntervalInMinutes=5,
                       graph=dict(keys=["tx","rx"],samples=[dict(timestamp="2025-01-01T00:00:00Z", data=[10,20])]))
        client = SimpleNamespace(get_access_point_port_throughput_v1=AsyncMock(return_value=payload))
        store = SimpleNamespace(call=AsyncMock())
        labels = {"port":"2","interface":"eth0","role":"uplink"}
        args = (client,"A","ap1","demo",labels,1e9,store,SimpleNamespace(put=object()))
        stamp = await read_port(*args, 0)
        body = store.call.await_args.args[1]
        self.assertIn(b'ap_rest_ethernet_tx_bps', body)
        self.assertNotIn(b'percent', body)
        self.assertEqual(stamp, 1735689600000)
        await read_port(*args, stamp)
        self.assertEqual(store.call.await_count, 1)
