"""Daily complete-snapshot AP inventory, owned by the active collector."""
import asyncio
from ipaddress import IPv4Address
import json
from .radio import DETAILS
import os
import time
from collections.abc import Awaitable, Callable
from functools import partial
from urllib.parse import urlsplit

from prometheus_client import Counter, Gauge, REGISTRY
from prometheus_client.core import GaugeMetricFamily

from .auth import Credential
from .config import secure_url
from .metrics import warn
from .rest import AP_LIST, RestClient, cursor_items
from .schema import serial_alias

DAY = 86400
failures = Counter("cxop_inventory_poll_failures", "Incomplete inventory synchronizations")
last_success = Gauge("cxop_inventory_last_success_seconds", "Last committed complete REST inventory")


def label(value: str | None, fallback: str) -> str:
    if value is None or value == "":
        return fallback
    if not isinstance(value, str) or len(value) > 256 or not value.isprintable():
        raise ValueError("invalid inventory field")
    return value


def selected_sites() -> set[str]:
    return set(filter(None, os.getenv("CXOP_INVENTORY_SITE_IDS", "").split(",")))


async def snapshot(fetch: Callable[[str], Awaitable[dict]], aliases: dict[str, str] | None,
                   addresses: set[tuple[str, str]] | None = None) -> dict:
    devices = {}
    serials = set()
    sites = selected_sites()
    async for item in cursor_items(fetch, max_items=30000):
        serial = item["serialNumber"]
        hashed = serial_alias(serial)
        if serial in serials:
            raise ValueError("duplicate inventory serial")
        serials.add(serial)
        site_id = label(item["siteId"], "unassigned")
        if sites and site_id not in sites:
            continue
        ap = hashed if aliases is None else aliases.get(serial, hashed)
        if addresses is not None:
            for key in ("ipv4", "ipv4Address", "ipAddress"):
                value = item.get(key)
                if isinstance(value, str):
                    try:
                        address = IPv4Address(value)
                    except ValueError:
                        continue
                    if not address.is_unspecified and not address.is_multicast:
                        addresses.add((str(address), ap))
                        break
        devices[ap] = (site_id, label(item["siteName"], site_id), label(item["deviceName"], ap))
    return devices



class Export:
    rows: list[tuple] = []

    status_rows: list[tuple] = []
    freshness: list[tuple] = []
    radios: list[tuple] = []

    def collect(self):
        # Reconciliation retains missing APs during the grace period, even after a scope change.
        sites = selected_sites()
        visible = {row[0] for row in self.rows if row[1] in sites} if sites else None
        metric = GaugeMetricFamily("cxop_inventory_ap_info", "Managed AP from daily REST inventory",
                                   labels=["ap", "site_id", "site", "ap_name"])
        for row in self.rows:
            if visible is not None and row[0] not in visible:
                continue
            metric.add_metric(row, 1)
        yield metric
        status = GaugeMetricFamily("cxop_inventory_ap_last_report_seconds", "Last REST AP status observation",
                                   labels=["ap", "site_id", "last_status"])
        for ap, site, online, stamp in self.status_rows:
            if visible is not None and ap not in visible:
                continue
            status.add_metric([ap, site, "Up" if online else "Down"], stamp / 1000)
        yield status
        data = GaugeMetricFamily("cxop_inventory_ap_data_seconds", "Latest accepted AP telemetry observation",
                                 labels=["ap", "site_id", "source"])
        for ap, site, source, stamp in self.freshness:
            if visible is not None and ap not in visible:
                continue
            data.add_metric([ap, site, source], stamp / 1000)
        yield data
        radios = GaugeMetricFamily("cxop_inventory_radio_info", "Latest reported radio configuration",
                                   labels=["ap","radio","band",*DETAILS])
        for ap,slot,band,fields,stamp in self.radios:
            if visible is not None and ap not in visible:
                continue
            details = json.loads(fields)
            radios.add_metric([ap,str(slot),band,*[details.get(key,"Unknown") for key in DETAILS]],stamp/1000)
        yield radios


def inventory_client(url: str, credential: Credential) -> tuple[RestClient, str]:
    dest = urlsplit(secure_url(url, "https"))
    prefix = dest.path.removesuffix(AP_LIST) if dest.path.endswith(AP_LIST) else ""
    client = RestClient(f"https://{dest.netloc}{prefix}", credential, ca_file=os.getenv("CXOP_CA") or None)
    return client, dest.path.removeprefix(prefix)


async def poll(client: RestClient, path: str, store, db, aliases: dict | None) -> None:
    fetch = partial(client.ap_page, path=path)
    view = Export()
    REGISTRY.register(view)

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(refresh_status(view, store, db))
        tasks.create_task(refresh_inventory(view, store, db, fetch, aliases))


async def refresh_status(view: Export, store, db) -> None:
    while True:
        view.status_rows = await store.call(db.last_status_rows)
        view.freshness = await store.call(db.freshness_rows)
        view.radios = await store.call(db.radio_details)
        await asyncio.sleep(30)


async def refresh_inventory(view: Export, store, db, fetch, aliases) -> None:
    synced, view.rows = await store.call(db.inventory_state)
    last_success.set(synced)
    while True:
        await asyncio.sleep(max(0, min(DAY, synced + DAY - time.time())))
        try:
            addresses = set()
            devices = await snapshot(fetch, aliases, addresses)
            await store.call(db.reconcile, devices, int(time.time()), 30 * DAY, addresses)
            synced, view.rows = await store.call(db.inventory_state)
            last_success.set(synced)
        except Exception:
            failures.inc()
            warn("inventory_poll_failed")
            await asyncio.sleep(300)
