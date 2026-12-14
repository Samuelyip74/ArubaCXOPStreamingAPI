import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from cxop.schema import Invalid, decode

root = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(root / "emulator"), str(root / "schemas/3.0.4.4/generated"), *sys.path]):
    from adapter import EVENT, INFO, RADIO, RADIO_INFO, release
    from emulator.server import frame
    from demo_oauth import Tokens
    from ap_v1alpha1_pb2 import APInfo


class SimulatorTests(unittest.TestCase):
    def test_emulated_access_token_expiry_and_signature(self):
        issuer = Tokens()
        with patch("demo_oauth.time.time", return_value=100):
            token = issuer.issue()
            self.assertTrue(issuer.valid(token))
            self.assertFalse(issuer.valid(token + "a"))
            self.assertFalse(Tokens().valid(token))
        with patch("demo_oauth.time.time", return_value=7300):
            self.assertFalse(issuer.valid(token))

    def test_ap_info_still_transmits_zone_and_device_name(self):
        from google.protobuf.any_pb2 import Any
        packet = Any.FromString(frame(INFO, 7, 1700000000123, 3, True))
        info = APInfo()
        self.assertTrue(packet.Unpack(info))
        self.assertEqual((info.zone, info.device_name), ("School-001", "F01-R03-AP00007"))

    def observations(self, event, up=True):
        packet = frame(event, 7, 1700000000123, 3, up)
        return list(decode(release, "ap-monitoring-v1alpha1", packet, (event,)))

    def test_explicit_down_is_a_zero_observation(self):
        obs, = self.observations(INFO, False)
        self.assertEqual((obs.metric, obs.value, obs.device, obs.timestamp),
                         ("ap_demo_reported_up", 0, "DEMO-00007", 1700000000123))

    def test_radio_measurements_have_distinct_metrics(self):
        from cxop.radio import FIELDS
        mapper = release.radio_mapper
        mapper.restore([])
        self.addCleanup(mapper.restore, [])
        self.observations(RADIO_INFO)
        mapper.accept(mapper.candidate.device)
        mapper.settled(True)
        rows = self.observations(RADIO)
        self.assertEqual({r.metric for r in rows}, {"ap_stream_radio_" + suffix for suffix in FIELDS.values()})
        self.assertTrue(all(r.radio == 1 and r.band == "5 GHz" for r in rows))
        self.assertLess(next(r.value for r in rows if r.metric.endswith("noise_floor_dbm")), 0)

    def test_subscription_excludes_other_payload_types(self):
        packet = frame(RADIO, 1, 1700000000123, 3, True)
        with self.assertRaises(Invalid):
            decode(release, "ap-monitoring-v1alpha1", packet, (EVENT,))
