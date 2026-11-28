import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from google.protobuf.any_pb2 import Any

from cxop.client_stream import Event, STATE_MS, active_aps, decode_event, persist, snapshot
from cxop.outbox import Outbox
from cxop.schema import Envelope, Invalid, Route, serial_alias

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "schemas/3.0.4.4/generated"))
from clients_pb2 import StreamClientMessage


class ClientStreamingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Outbox(Path(tmp.name)/"test.sqlite", 2**21, 0)
        self.addCleanup(self.db.close)
        self.db.reconcile({"a":("1","School","AP-A"), "b":("1","School","AP-B")}, 10, 100)
        self.now = 1_800_000_000_000

    def series(self, t):
        snapshot(self.db, active_aps(self.db, t), "scope", t)
        row = self.db.batch("vm1")
        if not row:
            return {}
        self.db.ack("vm1", row[0], row[2])
        result = {}
        for line in row[1].decode().splitlines():
            series, value, stamp = line.split()
            self.assertEqual(t, int(stamp))
            result[series] = float(value)
        return result

    def test_roam_duplicates_resets_and_expiry(self):
        t = self.now
        def state(ap, stamp):
            return Event(b"internal", ap, stamp, "Connected", 20, None)
        def stats(ap, stamp, val):
            return Event(b"internal", ap, stamp, None, 32, (val,)*6)
        persist(self.db, [state("a",t), state("a",t), stats("a",t,10), stats("a",t+1000,12)])
        def rate(ap):
            return 'ap_client_frames_per_second{ap="'+ap+'",workspace="scope",direction="tx",kind="retry"}'
        def count(ap):
            return 'ap_client_state_count{ap="'+ap+'",workspace="scope",state="Connected"}'
        s = self.series(t+1000)
        self.assertEqual((s[count("a")], s[rate("a")]),(1,2))
        freshness = 'ap_client_last_observation_seconds{ap="a",workspace="scope"}'
        self.assertEqual(self.series(t+1500)[freshness], (t+1000)/1000)
        self.assertEqual(s['ap_client_snr_db{ap="a",workspace="scope",quantile="p50"}'],32)
        persist(self.db,[state("b",t+2000), state("a",t+1500), stats("b",t+2000,100)])
        s = self.series(t+2000)
        self.assertEqual((s[count("a")], s[count("b")]), (0,1))
        self.assertNotIn(rate("b"), s)
        persist(self.db,[stats("b",t+3000,1), stats("b",t+2500,1000)])
        self.assertNotIn(rate("b"), self.series(t+3000))
        persist(self.db,[stats("b",t+4000,4)])
        self.assertEqual(self.series(t+4000)[rate("b")],3)
        self.assertEqual(self.series(t+5000+STATE_MS),{})

    def test_detail_history_is_scoped_pseudonymous_and_opt_in(self):
        t = self.now
        key = b"sensitive internal key"
        record = Event(key, "a", t, "Connected", 32, None, {"status":"Connected"})
        persist(self.db, [record, record, Event(key,"a",t,None,31,None,{"tx_bytes":120})], "demo")
        item, body = self.db.next_client_detail()
        self.assertNotIn(key, body)
        stream, = json.loads(body)["streams"]
        self.assertEqual(stream["stream"], {"workspace":"demo","source":"cxop_client_detail"})
        rows = [json.loads(line) for stamp,line in stream["values"]]
        self.assertEqual([r["report"] for r in rows], ["State","Stats"])
        self.assertEqual(rows[0]["client"], rows[1]["client"])
        self.assertEqual(rows[0]["site_id"], "1")
        self.assertNotIn("status", rows[1])
        self.db.ack_client_detail(item)
        persist(self.db,[Event(key,"a",t+1,"Connected",30,None)],"demo")
        self.assertIsNone(self.db.next_client_detail())

    def test_wireless_percentiles_and_scope(self):
        t = self.now
        persist(self.db,[Event(bytes([v]), "a", t, "Connected", v, None) for v in (8,20,30)]
                + [Event(b"other","b",t,"OtherType",70,None)])
        s = self.series(t)
        self.assertEqual(s['ap_client_snr_db{ap="a",workspace="scope",quantile="p10"}'],8)
        self.assertEqual(s['ap_client_snr_db{ap="a",workspace="scope",quantile="p50"}'],20)
        self.assertFalse(any('ap="b"' in key for key in s))

    def test_protobuf_route_timestamp_and_scalar_policy(self):
        t = self.now
        release = SimpleNamespace(envelope=Any, unpack=lambda a: Envelope("test",a.value,t*10**6,a.TypeName()),
                                  routes={"client":{"test":Route(StreamClientMessage,lambda *_:())}})
        cfg = SimpleNamespace(release=release, streams={"unified-client":SimpleNamespace(route_key="client",
                              event_types=("test",))},inventory={},client_snr=True,client_cumulative=False)
        msg = StreamClientMessage()
        stats = msg.client_stats
        stats.tenant_id,stats.mac_address,stats.connected_device_serial="demo","02:00:00:00:00:01","AP-X"
        stats.timestamp.FromMilliseconds(t-1000)
        def unpack():
            wrapper = Any()
            wrapper.Pack(msg)
            return decode_event(cfg, wrapper.SerializeToString(),t)
        event = unpack()
        self.assertEqual((event.stamp,event.snr,event.counters,event.ap),(t-1000,None,None,serial_alias("AP-X")))
        cfg.client_cumulative = True
        self.assertEqual(unpack().counters,(0,)*6)
        stats.mac_address = "invalid"
        with self.assertRaises(Invalid):
            unpack()
