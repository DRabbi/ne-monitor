from __future__ import annotations
"""
Eversource power outage poller.

Eversource is the primary electric utility for eastern Massachusetts, including
East Boston and Boston/Emerson College.

Their outage map (outagemap.eversource.com) is powered by Kubra Storm Center.
The Kubra pattern:
  1. Call the "currentState" endpoint to get the CDN path for current data.
  2. Fetch cluster_areas.json from that CDN path — individual outage clusters
     with centroid lat/lon, customers affected, and estimated restoration time.

Both endpoints require no authentication and are publicly accessible.

TODO: Confirm the exact Kubra instance UUID by doing a HAR capture:
  1. Open Chrome DevTools > Network tab, filter by "kubra"
  2. Load https://outagemap.eversource.com
  3. Find the first XHR to kubra.io — it will be the currentState endpoint.
     Copy the full URL to get the instance and view UUIDs.
  Then set KUBRA_INSTANCE_ID and KUBRA_VIEW_ID below.

Tiering:
  Within EVERSOURCE_LOCATION_RADIUS_MILES of any monitored location
    AND >= EVERSOURCE_POKE_MIN_CUSTOMERS customers    → poke
  Within EVERSOURCE_AREA_RADIUS_MILES of any location → digest
  Beyond area radius                                   → skip
"""
import logging
import sys
import time

import requests

sys.path.append("..")
from config import (
    EVERSOURCE_AREA_RADIUS_MILES,
    EVERSOURCE_LOCATION_RADIUS_MILES,
    EVERSOURCE_POKE_MIN_CUSTOMERS,
    UTILITY_POLL_INTERVAL_SECONDS,
)
from notify import notify
from pollers.quakes import nearest_location
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

# TODO: set these after HAR capture of outagemap.eversource.com
KUBRA_INSTANCE_ID = None   # e.g. "2ed73631-a66b-4b6c-aa2a-1f789e6d9e21"
KUBRA_VIEW_ID = None       # e.g. "8ed4b3f0-..."

KUBRA_STATE_URL_TEMPLATE = (
    "https://kubra.io/stormcenter/api/v1/stormcenters/{instance_id}"
    "/views/{view_id}/currentState"
)

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
    "Referer": "https://outagemap.eversource.com/",
}

OUTAGE_MAP_URL = "https://outagemap.eversource.com/"


def _get_cluster_data_url() -> str | None:
    """
    Calls the Kubra currentState endpoint to get the CDN URL for cluster data.
    Returns the cluster_areas.json URL, or None on failure.
    """
    url = KUBRA_STATE_URL_TEMPLATE.format(
        instance_id=KUBRA_INSTANCE_ID,
        view_id=KUBRA_VIEW_ID,
    )
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch Kubra currentState for Eversource")
        return None

    # Navigate to the interval_generation_data CDN prefix
    # Schema: data.interval_generation_data → CDN path prefix
    try:
        cdn_prefix = data["data"]["interval_generation_data"]
    except (KeyError, TypeError):
        log.warning("Unexpected Kubra currentState response schema: %s", list(data.keys()))
        return None

    return f"{cdn_prefix.rstrip('/')}/public/cluster-1/cluster_areas.json"


def classify(distance_miles: float, customers: int) -> str | None:
    if distance_miles <= EVERSOURCE_LOCATION_RADIUS_MILES and customers >= EVERSOURCE_POKE_MIN_CUSTOMERS:
        return "poke"
    if distance_miles <= EVERSOURCE_AREA_RADIUS_MILES:
        return "digest"
    return None


def poll_once():
    if KUBRA_INSTANCE_ID is None or KUBRA_VIEW_ID is None:
        log.debug(
            "Eversource Kubra UUIDs not configured — "
            "do a HAR capture of outagemap.eversource.com and set "
            "KUBRA_INSTANCE_ID and KUBRA_VIEW_ID in pollers/eversource.py"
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
        log.exception("Failed to fetch Eversource cluster data from %s", cluster_url)
        return

    # cluster_areas.json schema (Kubra standard):
    # List of outage cluster objects, each with:
    #   latitude, longitude, customersAffected, etr, etrType, clusterID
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

        event_id = f"eversource:{cluster_id}"
        title = f"Eversource Outage near {loc['name']}"
        summary = (
            f"{customers:,} customers, ETR: {etr}"
            + (f" ({etr_type})" if etr_type else "")
            + f", {distance:.1f}mi from {loc['name']}"
        )

        if not is_event_logged("eversource_outage", event_id):
            log_event(
                source="eversource_outage",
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
        last = get_last_notification("eversource_outage", event_id)
        if last and last["last_tier"] == tier and last["last_value"] == value_signature:
            continue

        message = f"{loc['name']} area: {customers:,} customers, ETR {etr}"
        notify(tier, title, message, url=OUTAGE_MAP_URL)
        record_notification("eversource_outage", event_id, tier, value_signature)


def run_forever(poll_interval_seconds: int = UTILITY_POLL_INTERVAL_SECONDS):
    log.info("Starting Eversource outage poller, interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
