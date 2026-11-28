"""Selected fields of the supplied network_monitoring.ap.v1alpha1 schema."""
from ipaddress import IPv4Address, IPv6Address
import json
import math
import re
from dataclasses import dataclass
from google.protobuf.timestamp_pb2 import Timestamp

from .schema import Observation, InvalidSample

# Maps an event family to the one dimension approved for its numeric series.
GROUPS = {"IPProbeStat": ("probe", "ip"), "TunnelStat": ("tunnel", "tunnel_name"),
          "TunnelInfo": ("tunnel", "tunnel_name"), "VapStat": ("vap", "bssid"),
          "SsidStat": ("ssid", "ssid"), "RoleStat": ("role", "user_role"), "VlanStat": ("vlan", "vlan")}
FAMILIES = {"APSystemStat":"system","APInfo":"device","PortStat":"port","ModemStat":"modem",
            "IPProbeStat":"probe","TunnelStat":"tunnel","TunnelInfo":"tunnel",
            "SsidStat":"ssid","VapStat":"vap","RoleStat":"role","VlanStat":"vlan"}
TRAFFIC = ("tx_bytes","rx_bytes")
NUMERIC = {
    "APSystemStat": ("power_consumption",), "APInfo": ("uptime",),
    "PortStat": ("tx_pkts","rx_pkts","total_frame_errors","frame_error","total_frame_drops","frame_drops",
                 "total_crc","crc","total_collision","collision"),
    "ModemStat": (*TRAFFIC,"cellular_signal","cellular_sinr"),
    "IPProbeStat": ("loss_percentage","latency","jitter","mos"),
    "TunnelInfo": ("uptime",), "TunnelStat": (*TRAFFIC,"tx_pkts","rx_pkts"),
    **{name:TRAFFIC for name in ("VapStat","RoleStat","SsidStat","VlanStat")},
}
RECORDS = {
    "APInfo": "operation model firmware_version drt_version country_code mode operating_mode elected_role mesh_mode current_uplink_inuse down_reason modem_status",
    "RadioInfo": "operation radio_number band band_range primary_chan secondary_chan bandwidth eirp eirp_resolution ht_type phy_type spatial_stream radio_type antenna",
    "WlanInfo": "operation essid vlan wlan_op_mode wlan_type wlan_band status",
    "VapInfo": "operation essid bssid",
    "PortInfo": "operation port_index port_name status admin_state operate_state type mode speed duplex vlan_mode access_vlan native_vlan allowed_vlan is_uplink",
    "TunnelInfo": "operation index tunnel_name crypto_type status active uptime peer_name",
    "IPProbeStat": "ip owner src_interface tunnel_index tunnel_name status loss_percentage latency jitter mos",
    "TunnelStat": "tunnel_name tunnel_index tun_type tx_bytes rx_bytes tx_pkts rx_pkts",
    "VapStat": "essid bssid tx_bytes rx_bytes", "SsidStat": "ssid tx_bytes rx_bytes",
    "RoleStat": "user_role tx_bytes rx_bytes", "VlanStat": "vlan tx_bytes rx_bytes",
}
PERCENT = {"frame_error","frame_drops","crc","collision","loss_percentage"}


def validate_settings(settings):
    if not isinstance(settings, dict) or set(settings) - {v[0] for v in GROUPS.values()}:
        raise ValueError("invalid AP reporting dimensions")
    for mapping in settings.values():
        if (not isinstance(mapping,dict) or len(mapping)>64 or
                any(not isinstance(k,str) or not 0<len(k)<=256 or not isinstance(v,str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}",v) for k,v in mapping.items())
                or len(set(mapping.values())) != len(mapping)):
            raise ValueError("invalid AP resource aliases")
    return settings


@dataclass
class Report:
    device: str
    stamp: int
    kind: str
    fields: dict


def metric_name(name, field):
    return f"ap_monitor_{FAMILIES[name]}_{field}"


def detail_value(msg, key):
    d = msg.DESCRIPTOR.fields_by_name[key]
    if d.is_repeated:
        vals = list(getattr(msg,key))[:64]
        return ", ".join(map(str,vals)) if vals else None
    if not msg.HasField(key):
        return None
    val = getattr(msg,key)
    if d.enum_type:
        enum = d.enum_type.values_by_number.get(val)
        return enum.name if enum else None
    if isinstance(val,str) and (len(val)>256 or not val.isprintable()):
        return None
    return val


def project(msg, scopes):
    name = msg.DESCRIPTOR.name
    if (msg.DESCRIPTOR.full_name != "network_monitoring.ap.v1alpha1."+name
            or name not in NUMERIC and name not in RECORDS):
        return [], None
    stamp = Timestamp()
    stamp.FromJsonString(msg.timestamp)
    ms = stamp.ToMilliseconds()
    resource = None
    if name in GROUPS:
        family, key = GROUPS[name]
        if msg.HasField(key):
            identity = str(getattr(msg,key))
            if name == "IPProbeStat":
                identity = "|".join([identity, str(msg.owner), str(msg.src_interface),
                                     str(msg.tunnel_index), msg.tunnel_name])
            resource = scopes.get(family,{}).get(identity)
    port = None
    if name == "PortStat":
        if not msg.HasField("port_index") or not 0 <= msg.port_index <= 31:
            raise InvalidSample("port_index")
        port = msg.port_index
    samples = []
    if name not in GROUPS or resource:
        for field in NUMERIC.get(name, ()):
            if msg.HasField(field):
                val = getattr(msg,field)
                if not math.isfinite(val) or (field in PERCENT and not 0<=val<=100):
                    raise InvalidSample("ap_measurement")
                samples.append(Observation(metric_name(name,field),msg.serial_number,val,ms,port=port,resource=resource))
    fields = {}
    for field in RECORDS.get(name,"").split():
        val = detail_value(msg,field)
        if val is not None:
            fields[field] = val
    if name == "APInfo":
        for key, address_type in (("ip_v4", IPv4Address), ("ip_v6", IPv6Address)):
            if msg.HasField(key):
                try:
                    fields[key] = str(address_type(getattr(msg, key)))
                except ValueError:
                    pass  # Keep the other reported fields when an address is malformed.
    if name == "APInfo" and msg.HasField("cluster") and msg.cluster.HasField("name"):
        fields["cluster_name"] = msg.cluster.name[:256]
    if resource and fields:
        fields["resource"] = resource
    return samples, Report(msg.serial_number,ms,name,fields) if fields else None


def queue_reports(conn, reports):
    if not reports:
        return
    from . import metrics
    if conn.execute("SELECT count(*) FROM ap_detail_queue").fetchone()[0]>=10000:
        metrics.warn("ap_detail_queue_full","ap-monitoring")
        metrics.frames.labels("ap-monitoring","detail_dropped").inc(len(reports))
        return
    streams = {}
    for workspace, ap, report in sorted(reports,key=lambda r:r[2].stamp):
        site = conn.execute("SELECT site_id FROM managed_aps WHERE ap=?", (ap,)).fetchone()
        if site:
            fields = dict(ap=ap,site_id=site[0],report=report.kind,**report.fields)
            if report.kind == "APInfo":
                fields["observed_ms"] = report.stamp
            streams.setdefault((workspace, report.kind, site[0] if report.kind == "APInfo" else ""),[]).append(
                [str(report.stamp*1_000_000),json.dumps(fields,separators=(",",":"))])
    if streams:
        body = {"streams":[{"stream":{"source":"cxop_ap_report","workspace":w,"kind":k,**({"school":school} if school else {})},"values":values}
                           for (w,k,school),values in streams.items()]}
        conn.execute("INSERT INTO ap_detail_queue(body) VALUES (?)",(json.dumps(body).encode(),))
