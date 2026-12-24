from __future__ import annotations
"""
National Grid power outage poller.

National Grid (ngrid.com) serves parts of Massachusetts including Worcester,
MetroWest, and portions of central/eastern MA that border our Hudson MA location.

Same Kubra Storm Center platform as Eversource — identical architecture,
different UUIDs. See pollers/eversource.py for the full Kubra pattern explanation.

TODO: Confirm the exact Kubra instance UUID by doing a HAR capture:
  1. Open Chrome DevTools > Network tab, filter by "kubra"
  2. Load https://ngrid.com/outages (may redirect to a Kubra-hosted subdomain)
  3. Select the Massachusetts region if prompted
  4. Find the first XHR to kubra.io — that's the currentState URL.
     Copy the full URL to get the instance and view UUIDs.
  Then set KUBRA_INSTANCE_ID and KUBRA_VIEW_ID below.

Note: National Grid serves both NY and NE regions; the instance UUID is
region-specific. When capturing the HAR, ensure you are on the
Massachusetts/New England view (not the New York view).

Tiering: same as eversource.py (NGRID_ config constants).
"""
import logging
import sys
import time

import requests

sys.path.append("..")
from config import (
    NGRID_AREA_RADIUS_MILES,
    NGRID_LOCATION_RADIUS_MILES,
    NGRID_POKE_MIN_CUSTOMERS,
    UTILITY_POLL_INTERVAL_SECONDS,
)
from notify import notify
from pollers.quakes import nearest_location
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

# TODO: set these after HAR capture of ngrid.com/outages (MA region)
KUBRA_INSTANCE_ID = None
KUBRA_VIEW_ID = None

KUBRA_STATE_URL_TEMPLATE = (
    "https://kubra.io/stormcenter/api/v1/stormcenters/{instance_id}"
    "/views/{view_id}/currentState"
)

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
    "Referer": "https://ngrid.com/",
}

OUTAGE_MAP_URL = "https://ngrid.com/outages"


def _get_cluster_data_url() -> str | None:
    url = KUBRA_STATE_URL_TEMPLATE.format(
        instance_id=KUBRA_INSTANCE_ID,
        view_id=KUBRA_VIEW_ID,
    )
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch Kubra currentState for National Grid")
        return None

    try:
        cdn_prefix = data["data"]["interval_generation_data"]
    except (KeyError, TypeError):
        log.warning("Unexpected Kubra currentState response schema: %s", list(data.keys()))
        return None

    return f"{cdn_prefix.rstrip('/')}/public/cluster-1/cluster_areas.json"


def classify(distance_miles: float, customers: int) -> str | None:
    if distance_miles <= NGRID_LOCATION_RADIUS_MILES and customers >= NGRID_POKE_MIN_CUSTOMERS:
        return "poke"
    if distance_miles <= NGRID_AREA_RADIUS_MILES:
        return "digest"
    return None


def poll_once():
    if KUBRA_INSTANCE_ID is None or KUBRA_VIEW_ID is None:
        log.debug(
            "National Grid Kubra UUIDs not configured — "
            "do a HAR capture of ngrid.com/outages and set "
            "KUBRA_INSTANCE_ID and KUBRA_VIEW_ID in pollers/ngrid.py"
        )
        return

    cluster_url = _get_cluster_data_url()
    if not cluster_url:
        return

    try:
        resp = requests.get(cluster_url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch National Grid cluster data")
        return

    clusters = data if isinstance(data, list) else data.get("outages", [])

    for cluster in clusters:
        lat = cluster.get("latitude")
        lon = cluster.get("longitude")
        if lat is None or lon is None:
            continue

        customers = int(cluster.get("customersAffected") or 0)
        cluster_id = cluster.get("clusterID") or cluster.get("id") or f"{lat:.4f},{lon:.4f}"
        etr = cluster.get("etr") or "Unknown ETR"
        etr_type = cluster.get("etrType") or ""

        loc, distance = nearest_location(lat, lon)
        tier = classify(distance, customers)
        if tier is None:
            continue

        event_id = f"ngrid:{cluster_id}"
        title = f"National Grid Outage near {loc['name']}"
        summary = (
            f"{customers:,} customers, ETR: {etr}"
            + (f" ({etr_type})" if etr_type else "")
            + f", {distance:.1f}mi from {loc['name']}"
        )

        if not is_event_logged("ngrid_outage", event_id):
            log_event(
                source="ngrid_outage",
                event_id=event_id,
                tier=tier,
                title=title,
                summary=summary,
                url=OUTAGE_MAP_URL,
                lat=lat,
                lon=lon,
                magnitude=None,
                occurred_at=time.time(),
            )

        if tier != "poke":
            continue

        value_signature = f"customers={customers}:etr={etr}"
        last = get_last_notification("ngrid_outage", event_id)
        if last and last["last_tier"] == tier and last["last_value"] == value_signature:
            continue

        message = f"{loc['name']} area: {customers:,} customers, ETR {etr}"
        notify(tier, title, message, url=OUTAGE_MAP_URL)
        record_notification("ngrid_outage", event_id, tier, value_signature)


def run_forever(poll_interval_seconds: int = UTILITY_POLL_INTERVAL_SECONDS):
    log.info("Starting National Grid outage poller, interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
