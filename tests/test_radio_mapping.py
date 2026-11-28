import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cxop.outbox import Outbox
from cxop.radio import RadioMapper
from cxop.schema import InvalidSample

generated = Path(__file__).resolve().parents[1] / "schemas/3.0.4.4/generated"
with patch.object(sys, "path", [str(generated), *sys.path]):
    from ap_v1alpha1_pb2 import RadioInfo, RadioStat


class RadioMappingTests(unittest.TestCase):
    def test_multi_radio_partial_updates_delete_rollback_and_restore(self):
        m = RadioMapper()
        common = {"serial_number":"AP1", "timestamp":"2025-01-01T00:00:00Z", "band":2}
        for slot in (0,1):
            mac = f"02:00:00:00:00:0{slot}"
            msg = RadioInfo(**common,radio_mac_address=mac,operation=2,radio_number=slot,
                            transmit_power=0,primary_chan=36,mode=2)
            m.info(msg,None)
            m.accept("ap-00001")
        stat = RadioStat(**common, radio_mac_address=mac, tx_utilization=0, noise_floor=-92)
        self.assertEqual([(v.radio,v.value) for v in m.stats(stat,None)], [(1,0),(1,-92)])
        with tempfile.TemporaryDirectory() as temp:
            db = Outbox(Path(temp)/"test.sqlite", 2**21, 0)
            try:
                db.put_radio_frames([(b"data",1)],(),(),tuple(m.dirty.values()))
                m.settled(True)
                m = RadioMapper()
                m.restore(db.radio_rows())
                self.assertEqual(m.stats(stat,None)[0].band,"5 GHz")
            finally:
                db.close()
        msg.ClearField("primary_chan")
        msg.timestamp="2025-01-01T00:00:01Z"
        msg.transmit_power=13
        m.info(msg,None)
        self.assertEqual(m.candidate.details["channel"],"36")
        m.accept("ap-00001")
        m.settled(True)
        msg.operation=3
        msg.timestamp="2025-01-01T00:00:02Z"
        m.info(msg,None)
        m.accept("ap-00001")
        with self.assertRaises(InvalidSample):
            m.stats(stat,None)
        m.settled(False)
        self.assertEqual(m.stats(stat,None)[0].radio,1)
        stat.band=1
        with self.assertRaises(InvalidSample):
            m.stats(stat,None)
        stat.band=2
        stat.frame_drops=101
        with self.assertRaises(InvalidSample):
            m.stats(stat,None)
