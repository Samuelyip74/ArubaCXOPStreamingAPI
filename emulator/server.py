"""Local authenticated WSS source of synthetic AP observations."""
import asyncio
from datetime import UTC, datetime
import json
import math
import os
import re
import socket
import ssl
import time
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from google.protobuf.any_pb2 import Any
from google.protobuf.timestamp_pb2 import Timestamp
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from adapter import EXTRA, ALERT, CLIENT, EVENT, INFO, PORT, RADIO, RADIO_INFO
from clients_pb2 import StreamClientMessage
from alerts_pb2 import AlertStreamingMessage
from uuid import NAMESPACE_URL, uuid5
from demo_oauth import Tokens, issuer
from ap_v1alpha1_pb2 import APInfo, APSystemStat, PortStat, PORT_MAX_SPEED_1000, RadioInfo, RadioStat, EVENT_OPERATION_UPDATE, RADIO_BAND_5GHZ


def ap_ipv4(index):
    if index == 1:
        return socket.gethostbyname(socket.gethostname())
    return f"10.42.{index // 254}.{1 + index % 254}"


async def send_syslog():
    tls = ssl.create_default_context(cafile="/keys/syslog-ca.crt")
    while True:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection("collector", 6514, ssl=tls), timeout=10)
            try:
                while True:
                    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
                    message = f"<134>1 {timestamp} DEMO-00001 emulator - AP_HEALTH - Simulated AP heartbeat".encode()
                    writer.write(str(len(message)).encode() + b" " + message)
                    await writer.drain()
                    await asyncio.sleep(5)
            finally:
                writer.close()
                await writer.wait_closed()
        except (OSError, TimeoutError):
            await asyncio.sleep(2)


def display_name(index: int, schools: int) -> str:
    room = (index - 1) // schools
    return f"F{room // 20 + 1:02d}-R{room % 20 + 1:02d}-AP{index:05d}"


def school_zone(index: int, schools: int) -> str:
    return f"School-{(index - 1) % schools + 1:03d}"


def extra_message(cls, common, index, now_ms, up):
    name = cls.DESCRIPTOR.name
    t = now_ms // 1000
    phase = t / 30 + index
    ssid = "Demo-Learning"
    bssid = f"0a:00:00:00:{index >> 8:02x}:{index & 255:02x}"
    traffic = dict(tx_bytes=t*(1100+index),rx_bytes=t*(2300+index))
    settings = {
        "PortInfo": dict(port_index=1+index%2,port_name="eth0",status=1,admin_state=True,
                         operate_state=up,type=2,mode=3,speed=3,duplex=2,vlan_mode=1,
                         access_vlan=20,native_vlan=20,allowed_vlan="20,30",is_uplink=True),
        "WlanInfo": dict(essid=ssid,vlan="20",wlan_op_mode=1,wlan_type=1,wlan_band=1,status=up),
        "VapInfo": dict(essid=ssid,bssid=bssid),
        "TunnelInfo": dict(index=1,tunnel_name="Demo-Tunnel",crypto_type=1,status=3,active=True,
                           uptime=t%86400,peer_name="demo-gateway"),
        "TunnelStat": dict(tunnel_index=1,tunnel_name="Demo-Tunnel",tun_type=1,tx_pkts=t*3,rx_pkts=t*7,**traffic),
        "VapStat": dict(essid=ssid,bssid=bssid,**traffic),
        "ModemStat": dict(cellular_signal=-75+round(5*math.sin(phase)),cellular_sinr=18+round(3*math.sin(phase)),**traffic),
        "IPProbeStat": dict(owner=2,ip="192.0.2.1",src_interface=20,tunnel_index=1,tunnel_name="Demo-Tunnel",
                            status=1,loss_percentage=int(2+2*math.sin(phase)),latency=int(14+5*math.sin(phase)),
                            jitter=int(3+2*math.cos(phase)),mos=4),
        "RoleStat": dict(user_role="Demo-Student",**traffic),"SsidStat": dict(ssid=ssid,**traffic),
        "VlanStat":dict(vlan=20,**traffic)}
    fields = settings[name]
    if name.endswith("Info"):
        fields["operation"] = EVENT_OPERATION_UPDATE
    return cls(**common,**fields)


def frame(event: str, index: int, now_ms: int, schools: int, up: bool, slot: int = 1) -> bytes:
    stamp = Timestamp()
    stamp.FromMilliseconds(now_ms)
    phase = now_ms / 15000 + index
    common = dict(timestamp=stamp.ToJsonString(), tenant_id="simulation",
                  serial_number=f"DEMO-{index:05d}",
                  mac_address=f"02:00:00:00:{index >> 8:02x}:{index & 255:02x}")
    if event in EXTRA:
        stat = extra_message(EXTRA[event],common,index,now_ms,up)
    elif event == ALERT:
        minute = now_ms // 60000
        active = minute % 2 == 0
        stat = AlertStreamingMessage(
            id=str(uuid5(NAMESPACE_URL, f"demo/{index}/{minute}")),
            alert_id=str(uuid5(NAMESPACE_URL, f"demo/{index}/uplink")),
            time=stamp, severity="Warning", state="Active" if active else "Cleared",
            name="Simulated uplink warning", operation="Add" if active else "Update",
            tenant_id="0" * 32, tenant_name="Emulator", category="Network", device_type="AP",
            config_scope="Site", summary="Simulated Ethernet uplink observation.")
        stat.impacted_entities.device_serial.append(common["serial_number"])
    elif event == PORT:
        t = now_ms / 1000
        # Integrals of positive, periodic byte rates on one simulated 1 Gbps port.
        stat = PortStat(**common, port_index=1 + index % 2, speed=PORT_MAX_SPEED_1000,
                        tx_bytes=int(3e6 * t - 1e7 * math.cos(t / 10 + index)),
                        rx_bytes=int(6e6 * t - 3e7 * math.cos(t / 15 + index)),
                        tx_pkts=int(t*100),rx_pkts=int(t*280),total_frame_errors=int(t//23),frame_error=0.05,
                        total_frame_drops=int(t//17),frame_drops=0.08,total_crc=int(t//31),crc=0.03,
                        total_collision=int(t//79),collision=0.01)
    elif event == INFO:
        stat = APInfo(**common, operation=EVENT_OPERATION_UPDATE, status=up,
                      device_name=display_name(index, schools), zone=school_zone(index, schools),
                      ip_v4=ap_ipv4(index), ip_v6=f"2001:db8:42::{index:x}",
                      model="Demo AP", firmware_version="demo-1.0",drt_version="demo",country_code="SG",
                      uptime=now_ms//1000%86400,mode=1,operating_mode=1,elected_role=1,mesh_mode=1,
                      current_uplink_inuse=1,down_reason=0 if up else 2,modem_status=up)
        stat.cluster.name = "Demo cluster"
    elif event in (RADIO_INFO, RADIO):
        radio = dict(**common, band=("RADIO_BAND_24GHZ","RADIO_BAND_5GHZ")[slot],
                     radio_mac_address=f"06:00:00:{index >> 8:02x}:{index & 255:02x}:{slot:02x}")
        if event == RADIO_INFO:
            channel = ((1,6,11),(36,44,149))[slot][((index-1)//schools)%3]
            stat = RadioInfo(**radio, operation=EVENT_OPERATION_UPDATE, radio_number=slot,
                             channel=str(channel), primary_chan=channel, transmit_power=14+slot*3,
                             bandwidth=("CHANNEL_BANDWIDTH_20MHZ","CHANNEL_BANDWIDTH_80MHZ")[slot],
                             status="STATUS_UP" if up else "STATUS_DOWN", mode="RADIO_MODE_CLIENT_ACCESS",
                             chan_reason="CHANGE_REASON_ARM", eirp_reason="CHANGE_REASON_AP_CONFIG",
                             radio_type=3,antenna=1,band_range=1,ht_type=7 if slot==0 else 9,
                             phy_type=3 if slot==0 else 2,eirp=18+slot,eirp_resolution=10,
                             spatial_stream="2x2:2")
            if slot == 1 and index % 4 == 0:
                stat.bandwidth = 6  # 80+80 MHz
                stat.secondary_chan = 149
        else:
            phase += slot
            busy = int((66 if index % 5 == 0 else 32) + 12*slot + 8*math.sin(phase))
            retries = 5 + 2*slot + 3*math.cos(phase)
            seconds = now_ms // 1000
            stat = RadioStat(**radio, total_utilization=busy, tx_utilization=busy//3,
                             rx_utilization=busy//4, non_wifi_interference=2+int(2*(1+math.sin(phase))),
                             noise_floor=-96+slot*3+int(3*math.sin(phase)),channel_quality=100-busy//3,
                             frame_retries=retries, frame_drops=retries/8,
                             tx_bytes=seconds*(12500+1000*slot), rx_bytes=seconds*(42000+3000*slot),
                             total_frame_retries=seconds*(2+slot), total_frame_drops=seconds//(6-slot))
    else:
        stat = APSystemStat(**common, cpu_utilization=45 + 30 * math.sin(phase),
                            memory_utilization=60 + 10 * math.cos(phase / 2),power_consumption=13 + math.sin(phase))
    envelope = Any()
    envelope.Pack(stat)
    return envelope.SerializeToString()


def client_frames(ap: int, slot: int, count: int, schools: int, now_ms: int):
    now = now_ms / 1000
    start = (ap - 1) % schools + 1
    members = (count - start) // schools + 1
    # One wireless client per AP moves to another AP at its school every two minutes.
    origin = start + (((ap-start)//schools + int(now//120)) % members) * schools if slot == 0 else ap
    identity = (origin - 1) * 6 + slot
    mac = f"02:00:00:{identity >> 16:02x}:{(identity >> 8) & 255:02x}:{identity & 255:02x}"
    connected = 3 + int(now//60 + ap) % 3 if ap % 7 else 0
    status = 3  # disconnected
    if slot < connected:
        status = 2  # connected
    elif ap % 7:
        status = (1, 3, 4, 5)[(slot + int(now//30) + ap) % 4]
    snr = round(26 + 8 * math.sin(now / 35 + ap) + slot * 2)
    serial = f"DEMO-{ap:05d}"
    state = StreamClientMessage()
    body = state.client_state
    body.type = 1
    details = body.client_details
    details.mac_address, details.tenant_id = mac, "simulation"
    details.site_id, details.connected_device_serial = str(start), serial
    details.status = status
    details.last_seen.FromMilliseconds(now_ms)
    if status == 2:
        body.wireless_band = ("2.4 GHz", "5 GHz")[slot % 2]
        body.wireless_channel = ("6 (20 MHz)", "36 (80 MHz)")[slot % 2]
        body.phy_type = "802.11ax"
        body.snr = snr
    envelope = Any()
    envelope.Pack(state)
    yield envelope.SerializeToString()
    if status != 2:
        return
    stats = StreamClientMessage()
    body = stats.client_stats
    body.mac_address, body.tenant_id = mac, "simulation"
    body.site_id, body.connected_device_serial = str(start), serial
    body.timestamp.FromMilliseconds(now_ms)
    body.snr = snr
    # Synthetic cumulative frame counts reset hourly. Directions have distinct rates.
    elapsed = now % 3600
    body.tx_bytes = int(elapsed * (slot + 1) * 25000)
    body.rx_bytes = int(elapsed * (slot + 2) * 60000)
    for i, kind in enumerate(("retry", "drop", "error")):
        for j, direction in enumerate(("tx", "rx")):
            base = (slot + 2) * (j + 1) / (i + 1)**2
            setattr(body, f"{direction}_{kind}_frames", int(base * (elapsed + 3 * math.sin(elapsed/10))))
    envelope.Pack(stats)
    yield envelope.SerializeToString()


def rest_row(resource: str, index: int, schools: int, now: float) -> dict:
    per_ap = {"aps": 1, "radios": 2, "clients": 6}[resource]
    ap, slot = divmod(index - 1, per_ap)
    ap += 1
    site = str((ap - 1) % schools + 1)
    online = ap % 7 != 0
    clients = (3 + int(now // 60 + ap) % 3) if online else 0
    serial = f"DEMO-{ap:05d}"
    phase = now / 15 + ap
    if resource == "clients":
        state = "Connected" if slot < clients else ("Failed" if slot == 5 and online else "Disconnected")
        return dict(siteId=site, connectedDeviceSerial=serial, status=state)
    if resource == "radios":
        busy = (35 + 20 * slot + 10 * math.sin(phase)) if online else 0
        return dict(siteId=site, serialNumber=serial, radioNumber=slot,
                    band=("2.4 GHz", "5 GHz")[slot], channel=str(((1, 6, 11), (36, 44, 149))[slot][((ap - 1) // schools) % 3]),
                    txUtilization=str(round(busy * .35)), rxUtilization=str(round(busy * .25)),
                    channelUtilization=str(round(busy)), clientCount=(clients + slot) // 2)
    return dict(serialNumber=serial, ipv4=ap_ipv4(ap), deviceName=display_name(ap, schools),
                siteId=site, siteName=school_zone(ap, schools), status="ONLINE" if online else "OFFLINE",
                clientCount=clients, cpuUtilization=round(45 + 30 * math.sin(phase)),
                memoryUtilization=round(60 + 10 * math.cos(phase / 2)))


async def main() -> None:
    count = int(os.getenv("DEMO_APS", "12"))
    rate = float(os.getenv("DEMO_FRAMES_PER_SECOND", "4"))
    if not 1 <= count <= 20000 or not 0.1 <= rate <= 1000:
        raise ValueError("DEMO_APS must be 1..20000 and DEMO_FRAMES_PER_SECOND 0.1..1000")
    tokens = Tokens()
    inventory = urlsplit(os.environ["CXOP_INVENTORY_URL"])
    base = urlsplit(os.environ["CXOP_STREAM_BASE_URL"])
    schools = int(os.getenv("DEMO_SCHOOLS", "3"))
    if not 1 <= schools <= 20000:
        raise ValueError("DEMO_SCHOOLS must be 1..20000")
    def authorize(ws: ServerConnection, req: Request) -> Response | None:
        url = urlsplit(req.path)
        headers = req.headers.get_all("Authorization")
        if len(headers) != 1 or not headers[0].startswith("Bearer ") or not tokens.valid(headers[0][7:]):
            return ws.respond(401, "Demo credential required")
        monitoring = inventory.path.rsplit("/", 1)[0]
        sizes = {inventory.path: count, monitoring + "/radios": count * 2, monitoring + "/clients": count * 6}
        port_path = re.fullmatch(re.escape(inventory.path) + r"/DEMO-([0-9]{5})/ports(?:/([0-6])/throughput-trends)?", url.path)
        if port_path:
            ap = int(port_path[1])
            if not 1 <= ap <= count:
                return ws.respond(404, "Unknown AP")
            rows = [dict(name="usb0", connector="USB", portIndex=0, isUplink=False, speed="Auto"),
                    dict(name="eth0", connector="RJ45", portIndex=1 + ap % 2, isUplink=True, speed="1 Gbps")]
            if ap % 4 == 0:
                rows.append(dict(name="eth1", connector="RJ45", portIndex=3, isUplink=False, speed="100"))
            if port_path[2] is None:
                payload = dict(items=rows, count=len(rows), total=len(rows), next=None)
            else:
                port = int(port_path[2])
                if not any(row["portIndex"] == port and row["connector"] == "RJ45" for row in rows):
                    return ws.respond(404, "Unknown Ethernet port")
                end = int(time.time()) // 300 * 300
                scale = 0.1 if port == 3 else 1
                samples = []
                for stamp in range(end - 10500, end + 1, 300):
                    tx = 3e6 - 1e7 * (math.cos(stamp / 10 + ap) - math.cos((stamp-300) / 10 + ap)) / 300
                    rx = 6e6 - 3e7 * (math.cos(stamp / 15 + ap) - math.cos((stamp-300) / 15 + ap)) / 300
                    samples.append(dict(timestamp=datetime.fromtimestamp(stamp, UTC).isoformat(),
                                        data=[v * 8 * scale if ap % 7 else 0 for v in (tx, rx)]))
                payload = dict(metric="port_throughput", id=f"DEMO-{ap:05d}/ports/{port}",
                               samplingIntervalInMinutes=5, graph=dict(keys=["tx","rx"], samples=samples))
            result = ws.respond(200, json.dumps(payload))
            del result.headers["Content-Type"]
            result.headers["Content-Type"] = "application/json"
            return result
        if url.path == monitoring + "/clients-usage":
            condition = parse_qs(url.query).get("filter", [""])[0]
            match = re.fullmatch(r"siteId eq '([1-9][0-9]*)' and timestamp gt ([0-9TZ:-]+)", condition)
            if not match or int(match[1]) > schools:
                return ws.respond(400, "Unknown demo usage filter")
            site = int(match[1])
            end = int(time.time()) // 300 * 300
            start = int(datetime.fromisoformat(match[2]).timestamp())
            samples = []
            for ts in range(max(end - 86400, start // 300 * 300 + 300), end, 300):
                volume = sum(int(300 * (100000 + 20000 * math.sin(ts / 900 + ap)))
                             for ap in range(site, count + 1, schools) if ap % 7)
                samples.append({"ts": datetime.fromtimestamp(ts, UTC).isoformat(), "data": [volume, 2 * volume]})
            result = ws.respond(200, json.dumps({"keys": ["txUsage", "rxUsage"], "interval": "5 mins", "samples": samples}))
            del result.headers["Content-Type"]
            result.headers["Content-Type"] = "application/json"
            return result
        if url.path in sizes:
            total = sizes[url.path]
            params = parse_qs(url.query)
            try:
                start = int(params.get("next", ["1"])[0])
                limit = min(1000, int(params.get("limit", ["20"])[0]))
                if not 1 <= start <= total or limit < 1:
                    raise ValueError
            except ValueError:
                return ws.respond(400, "Invalid pagination")
            end = min(total + 1, start + limit)
            items = [rest_row(url.path.rsplit("/", 1)[1], i, schools, time.time()) for i in range(start, end)]
            result = ws.respond(200, json.dumps(dict(items=items, count=len(items), total=total,
                                                      next=str(end) if end <= total else None)))
            del result.headers["Content-Type"]
            result.headers["Content-Type"] = "application/json"
            return result
        filters = parse_qs(url.query).get("event-types", [])
        allowed = {base.path.rstrip("/") + "/v1alpha1/demo": {EVENT, INFO, RADIO_INFO, RADIO, PORT, *EXTRA},
                   base.path.rstrip("/") + "/v1/demo-alerts": {ALERT},
                   base.path.rstrip("/") + "/v1/demo-clients": {CLIENT}}
        if len(filters) != 1 or not set(filters[0].split(",")) <= allowed.get(url.path, set()):
            return ws.respond(404, "Unknown demo subscription")
        return None

    async def stream(ws: ServerConnection) -> None:
        selected = parse_qs(urlsplit(ws.request.path).query)["event-types"][0].split(",")
        index = 1
        try:
            if selected == [CLIENT]:
                while True:
                    for ap in range(1, count + 1):
                        for slot in range(6):
                            for raw in client_frames(ap, slot, count, schools, time.time_ns() // 1_000_000):
                                await ws.send(raw)
                            await asyncio.sleep(1 / rate)
            if selected == [ALERT]:
                while True:
                    stamp = time.time_ns() // 1_000_000
                    for ap in range(1, count + 1):
                        await ws.send(frame(ALERT, ap, stamp, schools, True))
                        await asyncio.sleep(1 / rate)
                    await asyncio.sleep(60)
            while True:
                # Every eleventh AP is known to inventory but silent. Every seventh
                # reports down. Neither emits system or radio stats while unavailable.
                up = index % 7 != 0
                for event in selected:
                    if index % 11 == 0 or (not up and event not in (INFO,RADIO_INFO)):
                        continue
                    for slot in (0,1) if event in (RADIO_INFO,RADIO) else (0,):
                        await ws.send(frame(event, index, time.time_ns() // 1_000_000, schools, up, slot))
                        await asyncio.sleep(1 / rate)
                index = index % count + 1
        except ConnectionClosed:
            return

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain("/keys/server.crt", "/keys/server.key")
    with issuer(tls, tokens) as oauth:
        thread = Thread(target=oauth.serve_forever, daemon=True)
        thread.start()
        try:
            async with serve(stream, "0.0.0.0", base.port or 443, ssl=tls, process_request=authorize,
                             compression=None, max_queue=1):
                await send_syslog()
        finally:
            oauth.shutdown()
            thread.join()


if __name__ == "__main__":
    asyncio.run(main())
