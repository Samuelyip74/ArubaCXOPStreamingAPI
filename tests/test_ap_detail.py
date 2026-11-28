import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from google.protobuf.any_pb2 import Any

from cxop.alerts import event_body
from cxop.ap_measurements import port_observations, system_observations
from cxop.outbox import Outbox
from cxop.schema import Envelope, Invalid, Route, serial_alias

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "schemas/3.0.4.4/generated"))
from alerts_pb2 import AlertStreamingMessage
from ap_v1alpha1_pb2 import APSystemStat, PortStat, PORT_MAX_SPEED_1000, PORT_MAX_SPEED_AUTO


class APDetailTests(unittest.TestCase):
    def test_counter_direction_and_unknown_capacity(self):
        msg = PortStat(timestamp="2025-01-01T00:00:00Z", serial_number="sim-ap",
                       port_index=2, speed=PORT_MAX_SPEED_1000, rx_bytes=10, tx_bytes=0)
        rows = list(port_observations(msg, None))
        self.assertEqual([(r.metric, r.value) for r in rows],
                         [("ap_ethernet_tx_bytes_total", 0), ("ap_ethernet_rx_bytes_total", 10),
                          ("ap_ethernet_capacity_bps", 1e9)])
        self.assertTrue(all(r.port == 2 and r.timestamp == 1735689600000 for r in rows))
        msg.speed = PORT_MAX_SPEED_AUTO
        self.assertEqual(list(port_observations(msg, None))[-1].value, 0)
        msg.port_index = 32
        with self.assertRaises(Invalid):
            list(port_observations(msg, None))

    def test_system_readings_preserve_presence(self):
        msg = APSystemStat(timestamp="2025-01-01T00:00:00Z", serial_number="sim-ap", cpu_utilization=0)
        rows = list(system_observations(msg, None))
        self.assertEqual([(r.metric, r.value) for r in rows], [("ap_cpu_utilization_percent", 0)])

    def test_alert_routing_and_projection(self):
        release = SimpleNamespace(envelope=Any, unpack=lambda a: Envelope("test", a.value, type_name=a.TypeName()),
                                  routes={"alert":{"test": Route(AlertStreamingMessage, lambda *_: ())}})
        cfg = SimpleNamespace(workspace="demo", release=release, streams={"alert":SimpleNamespace(
            route_key="alert", event_types=("test",))}, inventory={})
        msg = AlertStreamingMessage(id="test", name="Synthetic", severity="Minor", state="Active", operation="Add")
        stamp = 1735689600000
        msg.time.FromMilliseconds(stamp)
        msg.impacted_entities.device_serial.extend(["fixture-a","fixture-a","fixture-b"])
        msg.impacted_entities.client_mac.append("private-client")
        def encode():
            a = Any()
            a.Pack(msg)
            return event_body(cfg, a.SerializeToString(), stamp)
        body = encode()
        self.assertNotIn(b"fixture-", body)
        self.assertNotIn(b"private-client", body)
        stream, = json.loads(body)["streams"]
        self.assertEqual(stream["stream"], {"workspace":"demo","source":"cxop_alert"})
        self.assertEqual({json.loads(line)["ap"] for _,line in stream["values"]},
                         {serial_alias("fixture-a"),serial_alias("fixture-b")})
        msg.ClearField("impacted_entities")
        self.assertIsNone(encode())
        msg.ClearField("time")
        with self.assertRaises(Invalid):
            encode()

    def test_pending_alert_survives_restart_until_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite"
            db = Outbox(path, 2**20, 0)
            db.queue_alert(b"event")
            db.close()
            db = Outbox(path, 2**20, 0)
            try:
                row_id, body = db.next_alert()
                self.assertEqual(body, b"event")
                self.assertIsNone(db.batch("vm1"))
                db.ack_alert(row_id)
                self.assertIsNone(db.next_alert())
            finally:
                db.close()
