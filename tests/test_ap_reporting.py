import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cxop.ap_reporting import project, validate_settings
from cxop.outbox import Outbox
from cxop.schema import InvalidSample

generated = Path(__file__).resolve().parents[1]/"schemas/3.0.4.4/generated"
with patch.object(sys,"path",[str(generated),*sys.path]):
    from ap_v1alpha1_pb2 import APInfo, IPProbeStat, PortStat, SsidStat

COMMON = dict(serial_number="fixture-ap",timestamp="2025-01-01T00:00:00Z")


class APReportingTests(unittest.TestCase):
    def test_groups_and_absent_numeric_fields(self):
        msg = SsidStat(**COMMON,ssid="unapproved",tx_bytes=0)
        rows,event = project(msg, {})
        self.assertFalse(rows)
        self.assertEqual(event.fields,{"ssid":"unapproved","tx_bytes":0})
        rows,_ = project(msg,{"ssid":{"unapproved":"staff"}})
        self.assertEqual([(r.metric,r.resource,r.value,r.timestamp) for r in rows],
                         [("ap_monitor_ssid_tx_bytes","staff",0,1735689600000)])
        with self.assertRaises(ValueError):
            validate_settings({"ssid":{"a":"staff","b":"staff"}})

    def test_probe_identity_and_port_validation(self):
        msg = IPProbeStat(**COMMON,ip="192.0.2.1",owner=2,src_interface=20,loss_percentage=0)
        mapping={"probe":{"192.0.2.1|2|20|0|":"gateway"}}
        rows,_=project(msg,mapping)
        self.assertEqual(rows[0].resource,"gateway")
        msg.src_interface=30
        self.assertFalse(project(msg,mapping)[0])
        with self.assertRaises(InvalidSample):
            project(PortStat(**COMMON,port_index=1,crc=101),{})

    def test_report_queue_survives_restart_and_respects_membership(self):
        msg=APInfo(**COMMON,model="demo",ip_v4="192.0.2.17",ip_v6="invalid",modem_status=False)
        rows,event=project(msg,{})
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"outbox.sqlite"
            db=Outbox(path,2**21,0)
            db.reconcile({"ap1":("1","School","Device")},1,100)
            db.put_radio_frames([(b"",0)],(),(),(),[("test","ap1",event),("test","ap2",event)])
            db.close()
            db=Outbox(path,2**21,0)
            try:
                rid,body=db.next_ap_detail()
                stream,=json.loads(body)["streams"]
                self.assertEqual(stream["stream"],{"source":"cxop_ap_report","workspace":"test","kind":"APInfo","school":"1"})
                value,=stream["values"]
                self.assertEqual(json.loads(value[1])["ip_v4"],"192.0.2.17")
                self.assertNotIn("ip_v6",json.loads(value[1]))
                self.assertIs(json.loads(value[1])["modem_status"],False)
                self.assertEqual(json.loads(value[1])["site_id"],"1")
                self.assertIsNone(db.batch("vm1"))
                db.ack_ap_detail(rid)
                self.assertIsNone(db.next_ap_detail())
            finally:
                db.close()
