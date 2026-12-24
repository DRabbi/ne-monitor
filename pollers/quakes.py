from __future__ import annotations
"""
USGS earthquake poller — simplified for New England.

New England is seismically quiet compared to California. The main seismic zones
are in northern NE (NH/ME/VT) and the Boston area. Strategy:
  - Higher magnitude thresholds — M2.5 to log, M4.0 to poke.
  - Larger monitoring radius (150mi) — NE quakes are rarer but felt more broadly.
  - No cluster tracking — in NE, any cluster IS the signal (baseline ≈ 0).
  - Otherwise identical logic to the LA service: MMI-based tiering when
    ShakeMap data resolves, magnitude+distance fallback while it lags.
  - Distance to nearest monitored location is used rather than a single campus point.
"""
import logging
import math
import sys
import time

import requests

sys.path.append("..")
from config import (
    LOCATIONS,
    QUAKE_CRITICAL_MIN_MAG,
    QUAKE_CRITICAL_MIN_MMI,
    QUAKE_DIGEST_MIN_MAG,
    QUAKE_POKE_MIN_MAG,
    QUAKE_POKE_MIN_MAG_FAR,
    QUAKE_POKE_MIN_MMI,
    QUAKE_RADIUS_MILES,
    USGS_FEED_URL,
)
from notify import notify
from store import get_last_notification, log_event, record_notification, is_event_logged

log = logging.getLogger(__name__)

EARTH_RADIUS_MILES = 3958.8


def haversine_miles(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def nearest_location(lat: float, lon: float) -> tuple[dict, float]:
    """Returns (location_dict, distance_miles) for the nearest monitored location."""
    best = None
    best_dist = float("inf")
    for loc in LOCATIONS:
        d = haversine_miles(lat, lon, loc["lat"], loc["lon"])
        if d < best_dist:
            best_dist = d
            best = loc
    return best, best_dist


def classify(mag: float, mmi, distance_miles: float) -> str | None:
    """Returns 'critical', 'poke', 'digest', or None (below digest threshold)."""
    if mag is None:
        return None

    if mag >= QUAKE_CRITICAL_MIN_MAG:
        return "critical"

    if mmi is not None:
        if mmi >= QUAKE_CRITICAL_MIN_MMI:
            return "critical"
        if mmi >= QUAKE_POKE_MIN_MMI:
            return "poke"
    else:
        near_threshold = QUAKE_POKE_MIN_MAG if distance_miles <= 30 else QUAKE_POKE_MIN_MAG_FAR
        if mag >= near_threshold:
            return "poke"

    if mag >= QUAKE_DIGEST_MIN_MAG:
        return "digest"

    return None


def poll_once():
    try:
        resp = requests.get(USGS_FEED_URL, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch USGS feed")
        return

    for feature in data.get("features", []):
        props = feature.get("properties", {})
        geom = feature.get("geometry", {})
        coords = geom.get("coordinates", [None, None, None])
        lon, lat = coords[0], coords[1]
        if lat is None or lon is None:
            continue

        loc, distance = nearest_location(lat, lon)
        if distance > QUAKE_RADIUS_MILES:
            continue

        event_id = feature.get("id")
        mag = props.get("mag")
        mmi = props.get("mmi")
        title = props.get("title", "Earthquake")
        url = props.get("url")
        occurred_at = (props.get("time") or 0) / 1000.0

        tier = classify(mag, mmi, distance)
        if tier is None:
            continue

        if not is_event_logged("usgs_quake", event_id):
            log_event(
                source="usgs_quake",
                event_id=event_id,
                tier=tier,
                title=title,
                summary=f"M{mag} at {distance:.0f}mi from {loc['name']}, MMI={mmi}",
                url=url,
                lat=lat,
                lon=lon,
                magnitude=mag,
                occurred_at=occurred_at,
            )

        if tier not in ("poke", "critical"):
            continue

        value_signature = f"mag={mag}:mmi={mmi}"
        last = get_last_notification("usgs_quake", event_id)
        if last and last["last_tier"] == tier and last["last_value"] == value_signature:
            continue

        message = (
            f"M{mag} earthquake {distance:.0f}mi from {loc['name']}"
            + (f" (est. MMI {mmi})" if mmi is not None else "")
        )
        notify(tier, title, message, url=url)
        record_notification("usgs_quake", event_id, tier, value_signature)


def run_forever(poll_interval_seconds: int):
    log.info("Starting USGS quake poller, interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
