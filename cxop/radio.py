"""Join the supplied AP monitoring radio info and stats payloads before emitting metrics."""
from dataclasses import dataclass, replace
import json
import math
import re

from google.protobuf.timestamp_pb2 import Timestamp

from .schema import InvalidSample, Observation, serial_alias

FIELDS = {
    "total_utilization": "channel_utilization_percent", "tx_utilization": "tx_utilization_percent",
    "rx_utilization": "rx_utilization_percent", "non_wifi_interference": "non_wifi_interference_percent",
    "noise_floor": "noise_floor_dbm", "channel_quality": "channel_quality",
    "frame_retries": "frame_retries_percent", "frame_drops": "frame_drops_percent",
    "total_frame_retries": "frame_retries_total", "total_frame_drops": "frame_drops_total",
    "tx_bytes": "tx_bytes_total", "rx_bytes": "rx_bytes_total",
}
BANDS = {1:"2.4 GHz", 2:"5 GHz", 3:"6 GHz"}
DETAILS = ("channel","bandwidth","mode","status","transmit_power","chan_reason","eirp_reason")
PREFIXES = {"bandwidth":"CHANNEL_BANDWIDTH_", "mode":"RADIO_MODE_", "status":"STATUS_",
            "chan_reason":"CHANGE_REASON_", "eirp_reason":"CHANGE_REASON_"}
INFO_METRIC = "ap_stream_radio_info_seconds"


@dataclass(frozen=True)
class Radio:
    device: str
    slot: int
    mac: str
    band: str
    since: int
    stamp: int
    active: bool
    details: dict[str,str]
    ap: str = ""


def identity(msg):
    device = serial_alias(msg.serial_number)
    mac = msg.radio_mac_address.lower()
    if not re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", mac):
        raise InvalidSample("radio_identity")
    ts = Timestamp()
    ts.FromJsonString(msg.timestamp)
    return device, mac, ts.ToMilliseconds()


class RadioMapper:
    def __init__(self):
        self.devices = {}
        self.dirty = {}
        self.original = {}
        self.candidate = None

    def restore(self, rows):
        self.devices.clear()
        for device, slot, mac, band, since, stamp, active, details, ap in rows:
            self.devices.setdefault(device, {})[slot] = Radio(device,slot,mac,band,since,stamp,
                                                               bool(active),json.loads(details),ap)

    def info(self, msg, envelope):
        self.candidate = None
        device, mac, stamp = identity(msg)
        radios = self.devices.get(device, {})
        if msg.HasField("radio_number"):
            slot = msg.radio_number
        else:
            slot = next((n for n,r in radios.items() if r.mac == mac and r.active), -1)
        if not 0 <= slot <= 10 or msg.operation not in (1,2,3):
            raise InvalidSample("radio_slot_or_operation")
        previous = radios.get(slot)
        if previous and stamp <= previous.stamp:
            return []
        if msg.operation == 3 and (not previous or previous.mac != mac):
            return []
        if any(r.mac == mac and r.active and n != slot for n,r in radios.items()):
            raise InvalidSample("conflicting_radio_slot")
        same = previous and previous.active and previous.mac == mac
        band = BANDS.get(msg.band,"Unknown") if msg.HasField("band") else previous.band if same else "Unknown"
        details = previous.details.copy() if same else {}
        if msg.HasField("primary_chan") and 1 <= msg.primary_chan <= 233:
            details["channel"] = str(msg.primary_chan)
        elif msg.HasField("channel"):
            details["channel"] = msg.channel if re.fullmatch(r"(?:[1-9][0-9]{0,2})",msg.channel) and int(msg.channel)<=233 else "Unknown"
        for key, prefix in PREFIXES.items():
            if msg.HasField(key):
                values = msg.DESCRIPTOR.fields_by_name[key].enum_type.values_by_number
                enum = values.get(getattr(msg,key))
                details[key] = enum.name.removeprefix(prefix).replace("_"," ").lower() if enum else "unknown"
        if msg.HasField("transmit_power"):
            details["transmit_power"] = str(msg.transmit_power) if -128 <= msg.transmit_power <= 127 else "Unknown"
        if not radios and len(self.devices) >= 30000:
            raise InvalidSample("radio_ap_limit")
        since = previous.since if same and previous.band == band else stamp
        self.candidate = Radio(device,slot,mac,band,since,stamp,msg.operation != 3,details)
        return [Observation(INFO_METRIC,msg.serial_number,stamp/1000,stamp,radio=slot,band=band)]

    def accept(self, ap):
        r = replace(self.candidate, ap=ap)
        self.candidate = None
        slots = self.devices.setdefault(r.device,{})
        key = r.device,r.slot
        self.original.setdefault(key,slots.get(r.slot))
        slots[r.slot] = self.dirty[key] = r

    def settled(self, committed):
        if not committed:
            for (device,slot), previous in self.original.items():
                if previous:
                    self.devices[device][slot] = previous
                else:
                    del self.devices[device][slot]
                    if not self.devices[device]:
                        del self.devices[device]
        self.dirty.clear()
        self.original.clear()

    def stats(self, msg, envelope):
        device, mac, stamp = identity(msg)
        r = next((r for r in self.devices.get(device,{}).values() if r.mac==mac and r.active),None)
        if not r or stamp < r.since or (msg.HasField("band") and BANDS.get(msg.band,"Unknown") != r.band):
            raise InvalidSample("radio_info_missing_or_mismatched")
        result = []
        for field, suffix in FIELDS.items():
            if msg.HasField(field):
                value = getattr(msg,field)
                if not math.isfinite(value) or (suffix.endswith("_percent") and not 0 <= value <= 100):
                    raise InvalidSample("radio_measurement")
                result.append(Observation("ap_stream_radio_"+suffix,msg.serial_number,value,stamp,radio=r.slot,band=r.band))
        return result
