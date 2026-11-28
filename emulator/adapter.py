"""Demo protocol only. The WebSocket frame is a serialized protobuf Any."""
from google.protobuf.any_pb2 import Any
from google.protobuf.timestamp_pb2 import Timestamp

from ap_v1alpha1_pb2 import APInfo, APSystemStat, RadioStat, RadioInfo, PortStat
from clients_pb2 import StreamClientMessage
import ap_v1alpha1_pb2 as ap_proto
from alerts_pb2 import AlertStreamingMessage
from cxop.radio import RadioMapper
from cxop.ap_measurements import port_observations
from cxop.schema import Envelope, Invalid, Observation, Route
from cxop.v3044 import VERSION

EVENT = "demo.ap.system-stats"
INFO = "demo.ap.info"
RADIO = "demo.ap.radio-stats"
RADIO_INFO = "demo.ap.radio-info"
PORT = "demo.ap.port-stats"
ALERT = "demo.alert.changed"
CLIENT = "demo.client.observation"
EVENT_TYPES = {cls.DESCRIPTOR.full_name: name for cls, name in
               ((APSystemStat, EVENT), (APInfo, INFO), (RadioStat, RADIO), (RadioInfo, RADIO_INFO), (PortStat, PORT), (AlertStreamingMessage, ALERT), (StreamClientMessage, CLIENT))}

# These subscription identifiers belong only to the local emulator.
EXTRA = {f"demo.ap.{name.lower()}": getattr(ap_proto,name) for name in (
    "VapInfo","PortInfo","WlanInfo","TunnelInfo","VapStat","ModemStat","TunnelStat",
    "IPProbeStat","RoleStat","SsidStat","VlanStat")}
EVENT_TYPES.update({cls.DESCRIPTOR.full_name:event for event,cls in EXTRA.items()})


def unpack(frame: Any) -> Envelope:
    if frame.Is(StreamClientMessage.DESCRIPTOR):
        msg = StreamClientMessage()
        frame.Unpack(msg)
        # Synthetic state frames carry their event time here in the demo Any envelope.
        stamp = msg.client_state.client_details.last_seen.ToNanoseconds() if msg.HasField("client_state") else None
        return Envelope(CLIENT, frame.value, stamp, frame.TypeName())
    return Envelope(EVENT_TYPES.get(frame.TypeName(), ""), frame.value, type_name=frame.TypeName())


def observations(stat: APSystemStat | APInfo, envelope: Envelope):
    stamp = Timestamp()
    stamp.FromJsonString(stat.timestamp)
    if isinstance(stat, APInfo):
        if stat.HasField("status"):
            yield Observation("ap_demo_reported_up", stat.serial_number,
                              int(stat.status), stamp.ToMilliseconds())
            if stat.status:
                yield Observation("ap_demo_last_up_seconds", stat.serial_number,
                                  stamp.ToMilliseconds() / 1000, stamp.ToMilliseconds())
        return
    fields = ("cpu_utilization", "memory_utilization")
    for field in fields:
        if stat.HasField(field):
            value = getattr(stat, field)
            if not 0 <= value <= 100:
                raise Invalid("demo_percentage")
            yield Observation(f"ap_demo_{field}_percent", stat.serial_number,
                              value, stamp.ToMilliseconds())


class DemoRelease:
    radio_mapper = RadioMapper()
    version = VERSION
    envelope = Any
    unpack = staticmethod(unpack)
    routes = {"ap-monitoring-v1alpha1": {
        **{event:Route(cls,lambda *_: ()) for event,cls in EXTRA.items()},
        EVENT: Route(APSystemStat, observations), INFO: Route(APInfo, observations),
        RADIO_INFO: Route(RadioInfo, radio_mapper.info), RADIO: Route(RadioStat, radio_mapper.stats), PORT: Route(PortStat, port_observations),
    }, "unified-client": {CLIENT: Route(StreamClientMessage, lambda *_: ())}, "alert": {ALERT: Route(AlertStreamingMessage, lambda message, envelope: ())}}


release = DemoRelease()
