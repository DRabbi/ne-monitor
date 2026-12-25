from __future__ import annotations
"""
AirNow AQI poller — New England, multi-location.

NOTE: The old zip-code observation API was retired October 1, 2026.
This poller uses the AirNow Data API (/aq/data/) with a bounding box
query covering all three monitored locations in a single request.

API: https://airnowapi.org/aq/data/
  Params: startDate, endDate (UTC, YYYY-MM-DDTHH), parameters, BBOX, dataType, format, API_KEY
  Response: [{Latitude, Longitude, UTC, Parameter, AQI, Category (1-6), Unit}, ...]

Category numbers:
  1 = Good (0-50)
  2 = Moderate (51-100)
  3 = Unhealthy for Sensitive Groups (101-150)
  4 = Unhealthy (151-200)
  5 = Very Unhealthy (201-300)
  6 = Hazardous (301+)

Tiering:
  Good / Moderate                      → not logged
  Unhealthy for Sensitive Groups (3)   → digest
  Unhealthy or worse (4-5)             → poke
  Hazardous (6)                        → critical
  Fast delta (100+ pts/hr)             → critical (likely active fire smoke front)

AirNow requires a free API key — set AIRNOW_API_KEY in the environment.
See: https://docs.airnowapi.org/
"""
import logging
import os
import sys
import time
from datetime import datetime, timezone

import requests

sys.path.append("..")
from config import AIRNOW_POLL_INTERVAL_SECONDS, LOCATIONS
from notify import notify
from store import get_last_notification, log_event, record_notification

log = logging.getLogger(__name__)

AIRNOW_DATA_URL = "https://airnowapi.org/aq/data/"
AIRNOW_API_KEY = os.environ.get("AIRNOW_API_KEY")

# Bounding box covering all three monitored locations (Boston + Hudson MA)
# West, South, East, North — generous enough to pick up nearby monitors
AIRNOW_BBOX = "-71.65,42.30,-70.90,42.45"

FAST_DELTA_THRESHOLD = 100

# Category number → (tier, label)
CATEGORY_INFO = {
    1: (None,      "Good"),
    2: (None,      "Moderate"),
    3: ("digest",  "Unhealthy for Sensitive Groups"),
    4: ("poke",    "Unhealthy"),
    5: ("poke",    "Very Unhealthy"),
    6: ("critical","Hazardous"),
}


def classify(category: int, aqi: int, previous_aqi) -> str | None:
    tier, _ = CATEGORY_INFO.get(category, ("digest", "Unknown"))
    if previous_aqi is not None and aqi - previous_aqi >= FAST_DELTA_THRESHOLD:
        return "critical"
    return tier


def _nearest_location_name(lat: float, lon: float) -> str:
    """Return the name of the nearest monitored location to this observation."""
    best = min(
        LOCATIONS,
        key=lambda loc: (loc["lat"] - lat) ** 2 + (loc["lon"] - lon) ** 2,
    )
    return best["name"]


def poll_once():
    if not AIRNOW_API_KEY:
        log.warning("AIRNOW_API_KEY not set, skipping AirNow poll")
        return

    now_utc = datetime.now(timezone.utc)
    # Request last 2 hours so we always get the most recent reading
    start_dt = now_utc.replace(minute=0, second=0, microsecond=0)
    start_str = start_dt.strftime("%Y-%m-%dT%H")
    end_str = now_utc.strftime("%Y-%m-%dT%H")
    if start_str == end_str:
        # Same hour — go back one more to ensure we get data
        from datetime import timedelta
        start_str = (start_dt - timedelta(hours=1)).strftime("%Y-%m-%dT%H")

    params = {
        "startDate": start_str,
        "endDate": end_str,
        "parameters": "PM25,OZONE",
        "BBOX": AIRNOW_BBOX,
        "dataType": "A",          # actual observations
        "format": "application/json",
        "verbose": 0,
        "nowcastonly": 1,
        "includerawconcentrations": 0,
        "API_KEY": AIRNOW_API_KEY,
    }
    try:
        resp = requests.get(AIRNOW_DATA_URL, params=params, timeout=15)
        resp.raise_for_status()
        observations = resp.json()
    except Exception:
        log.exception("Failed to fetch AirNow data")
        return

    if not observations:
        log.debug("AirNow returned no observations for BBOX %s", AIRNOW_BBOX)
        return

    # Keep only the most recent reading per (lat, lon, parameter)
    latest: dict[tuple, dict] = {}
    for obs in observations:
        key = (round(obs["Latitude"], 4), round(obs["Longitude"], 4), obs["Parameter"])
        if key not in latest or obs["UTC"] > latest[key]["UTC"]:
            latest[key] = obs

    for obs in latest.values():
        lat = obs["Latitude"]
        lon = obs["Longitude"]
        aqi = obs.get("AQI")
        category = obs.get("Category")
        parameter = obs.get("Parameter", "?")

        if aqi is None or category is None:
            continue

        location_name = _nearest_location_name(lat, lon)
        _, category_label = CATEGORY_INFO.get(category, ("digest", "Unknown"))

        event_id = f"{lat:.4f},{lon:.4f}:{parameter}"
        last = get_last_notification("airnow_aqi", event_id)
        previous_aqi = None
        if last and last.get("last_value"):
            try:
                previous_aqi = int(last["last_value"])
            except (TypeError, ValueError):
                pass

        tier = classify(category, aqi, previous_aqi)

        log_event(
            source="airnow_aqi",
            event_id=event_id,
            tier=tier or "digest",
            title=f"AQI ({parameter}): {category_label} — near {location_name}",
            summary=f"AQI {aqi} ({parameter}) at {lat:.3f},{lon:.3f} near {location_name}",
            url="https://www.airnow.gov/",
            lat=lat,
            lon=lon,
            magnitude=None,
            occurred_at=time.time(),
        )

        if tier is None:
            continue

        if last and last["last_tier"] == tier and last.get("last_value") == str(aqi):
            continue

        if tier in ("poke", "critical"):
            message = f"AQI {aqi} ({category_label}) near {location_name}"
            notify(tier, f"Air Quality: {parameter}", message, url="https://www.airnow.gov/")

        record_notification("airnow_aqi", event_id, tier, str(aqi))


def run_forever(poll_interval_seconds: int = AIRNOW_POLL_INTERVAL_SECONDS):
    log.info("Starting AirNow poller (bbox query), interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
