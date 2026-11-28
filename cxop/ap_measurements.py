"""Mappings for supplied AP PortStat, for sources verified to emit cumulative byte counts."""
from google.protobuf.timestamp_pb2 import Timestamp

from .schema import InvalidSample, Observation


def port_observations(message, envelope):
    if not message.HasField("port_index") or not 0 <= message.port_index <= 31:
        raise InvalidSample("ethernet_port")
    timestamp = Timestamp()
    timestamp.FromJsonString(message.timestamp)
    def observation(metric, value):
        return Observation(metric, message.serial_number, value, timestamp.ToMilliseconds(), message.port_index)

    for field in ("tx_bytes", "rx_bytes"):
        if message.HasField(field):
            yield observation(f"ap_ethernet_{field}_total", getattr(message, field))
    if message.HasField("speed"):
        speeds = message.DESCRIPTOR.fields_by_name["speed"].enum_type.values_by_number
        descriptor = speeds.get(message.speed)
        mbps = descriptor.name.removeprefix("PORT_MAX_SPEED_") if descriptor else ""
        if mbps in {"10", "100", "1000", "2500", "5000", "10000"}:
            yield observation("ap_ethernet_capacity_bps", int(mbps) * 1_000_000)
            return
    # Clear a previously reported capacity when the source switches to Auto.
    yield observation("ap_ethernet_capacity_bps", 0)


def system_observations(message, envelope):
    """Map the supplied APSystemStat percentages to the production AP dashboard."""
    stamp = Timestamp()
    stamp.FromJsonString(message.timestamp)
    for field in ("cpu_utilization", "memory_utilization"):
        if message.HasField(field):
            number = getattr(message, field)
            if not 0 <= number <= 100:
                raise InvalidSample("system_percentage")
            yield Observation("ap_" + field + "_percent", message.serial_number, number, stamp.ToMilliseconds())
