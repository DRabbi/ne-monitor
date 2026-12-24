from __future__ import annotations
"""
Active wildfire incident poller — New England.

Simplified from the LA service: no evacuation zone data (no NE-equivalent of
CalEMA's ArcGIS feed exists), just the NIFC/IRWIN national fire incident feed
filtered to northeastern US states.

NE wildfires are genuinely rare and usually smaller scale than California.
Thresholds are lowered accordingly: a 50-acre fire in MA is newsworthy; in
LA County it would barely register. The NWS extreme fire weather alerts
(Red Flag equivalent → "Fire Weather Watch" / "Fire Weather Warning") are
handled in nws.py — this poller covers whether a fire has actually started.

Data source:
  NIFC/IRWIN national fire incidents (ArcGIS FeatureServer, no auth):
  https://services9.arcgis.com/RHVPKKiFTONKtxq3/arcgis/rest/services/USA_Wildfires_v1/FeatureServer/0
  Schema: IncidentName, DailyAcres, PercentContained, POOCounty, POOState,
          FireDiscoveryDateTime, IrwinID, ResidencesDestroyed

Tiering:
  critical  — ResidencesDestroyed > 0 OR DailyAcres >= FIRE_CRITICAL_MIN_ACRES
  poke      — DailyAcres >= FIRE_POKE_MIN_ACRES OR (smaller but < 50% contained)
  digest    — any other active NE fire

Re-notify: when fire doubles in size bucket or structures are first destroyed.
"""
import logging
import sys
import time

import requests

sys.path.append("..")
from config import (
    FIRE_CRITICAL_MIN_ACRES,
    FIRE_NE_STATES,
    FIRE_POLL_INTERVAL_SECONDS,
    FIRE_POKE_MIN_ACRES,
    LOCATIONS,
)
from notify import notify
from pollers.quakes import haversine_miles, nearest_location
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

FIRE_INCIDENTS_URL = (
    "https://services9.arcgis.com/RHVPKKiFTONKtxq3/arcgis/rest/services"
    "/USA_Wildfires_v1/FeatureServer/0/query"
)
FIRE_MAP_URL = "https://www.nifc.gov/fire-information/active-fire-mapping"

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
}


def classify(acres: float, pct_contained: float, residences_destroyed: int) -> str:
    if residences_destroyed > 0 or acres >= FIRE_CRITICAL_MIN_ACRES:
        return "critical"
    if acres >= FIRE_POKE_MIN_ACRES or (acres >= 10 and pct_contained < 50):
        return "poke"
    return "digest"


def poll_once():
    # Build state filter — IRWIN uses ISO 3166-2 state codes (US-MA, US-NH, etc.)
    state_filter = " OR ".join(f"POOState='{s}'" for s in FIRE_NE_STATES)
    params = {
        "where": f"({state_filter}) AND PercentContained < 100",
        "outFields": (
            "IncidentName,DailyAcres,PercentContained,POOCounty,POOState,"
            "FireDiscoveryDateTime,IrwinID,ResidencesDestroyed,FireCause"
        ),
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "json",
    }

    try:
        resp = requests.get(FIRE_INCIDENTS_URL, params=params, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch NIFC fire incidents")
        return

    for feature in data.get("features", []):
        attrs = feature.get("attributes", {})
        geom = feature.get("geometry", {})

        irwin_id = attrs.get("IrwinID") or str(attrs.get("OBJECTID", ""))
        if not irwin_id:
            continue

        lat = geom.get("y")
        lon = geom.get("x")
        loc, distance = nearest_location(lat, lon) if lat and lon else (None, 9999)

        name = attrs.get("IncidentName") or "Unknown Fire"
        state = attrs.get("POOState") or ""
        county = attrs.get("POOCounty") or ""
        acres = float(attrs.get("DailyAcres") or 0)
        pct_contained = float(attrs.get("PercentContained") or 0)
        residences = int(attrs.get("ResidencesDestroyed") or 0)
        cause = attrs.get("FireCause") or ""

        tier = classify(acres, pct_contained, residences)
        event_id = f"fire:{irwin_id}"
        title = f"Active Fire: {name}"
        loc_str = f"{county} County, {state.replace('US-', '')}"
        dist_str = f", {distance:.0f}mi from {loc['name']}" if loc else ""
        summary = (
            f"{acres:,.0f} acres, {pct_contained:.0f}% contained, {loc_str}{dist_str}"
            + (f", {residences} residences destroyed" if residences else "")
            + (f", cause: {cause}" if cause else "")
        )

        if not is_event_logged("fire_incident", event_id):
            log_event(
                source="fire_incident",
                event_id=event_id,
                tier=tier,
                title=title,
                summary=summary,
                url=FIRE_MAP_URL,
                lat=lat,
                lon=lon,
                magnitude=None,
                occurred_at=time.time(),
            )

        if tier not in ("poke", "critical"):
            continue

        acres_bucket = int(acres / 50)   # re-notify each time fire crosses 50-acre increment
        value_signature = f"acres_bucket={acres_bucket}:residences={residences}"
        last = get_last_notification("fire_incident", event_id)
        if last and last["last_value"] == value_signature:
            continue

        message = f"{acres:,.0f} acres, {pct_contained:.0f}% contained, {loc_str}{dist_str}"
        if residences:
            message += f", {residences} residences destroyed"
        notify(tier, title, message, url=FIRE_MAP_URL)
        record_notification("fire_incident", event_id, tier, value_signature)


def poll_once_wrapper():
    poll_once()


def run_forever(poll_interval_seconds: int = FIRE_POLL_INTERVAL_SECONDS):
    log.info("Starting fire incident poller (NE states), interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
