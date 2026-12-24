from __future__ import annotations
"""
AirNow AQI poller — New England, multi-location.

Same logic as the LA service. All three monitored zip codes are polled so we
get local readings for East Boston (02128), downtown Boston (02116), and
Hudson MA (01749). AQI can vary meaningfully across the region, especially
during Canadian wildfire smoke events (which have been a real recurring
hazard in NE in recent summers).

Standard AQI category mapping:
  Good / Moderate                      → digest (or None — not logged)
  Unhealthy for Sensitive Groups        → digest
  Unhealthy or worse                    → poke
  Hazardous                             → critical
  Fast delta (100+ pts in lookback)     → critical (likely active fire smoke front)

AirNow requires a free API key — set AIRNOW_API_KEY in the environment.
See: https://docs.airnowapi.org/
"""
import logging
import os
import sys
import time

import requests

sys.path.append("..")
from config import AIRNOW_POLL_INTERVAL_SECONDS, LOCATIONS
from notify import notify
from store import get_last_notification, log_event, record_notification

log = logging.getLogger(__name__)

AIRNOW_URL = "https://www.airnowapi.org/aq/observation/zipCode/current/"
AIRNOW_API_KEY = os.environ.get("AIRNOW_API_KEY")

CATEGORY_TIER = {
    "Good": None,
    "Moderate": None,
    "Unhealthy for Sensitive Groups": "digest",
    "Unhealthy": "poke",
    "Very Unhealthy": "poke",
    "Hazardous": "critical",
}

FAST_DELTA_THRESHOLD = 100


def classify(category_name: str, aqi: int, previous_aqi) -> str | None:
    tier = CATEGORY_TIER.get(category_name, "digest")
    if previous_aqi is not None and aqi - previous_aqi >= FAST_DELTA_THRESHOLD:
        return "critical"
    return tier


def _poll_zip(zip_code: str, location_name: str):
    if not AIRNOW_API_KEY:
        log.warning("AIRNOW_API_KEY not set, skipping AirNow poll")
        return

    params = {
        "format": "application/json",
        "zipCode": zip_code,
        "distance": 25,
        "API_KEY": AIRNOW_API_KEY,
    }
    try:
        resp = requests.get(AIRNOW_URL, params=params, timeout=15)
        resp.raise_for_status()
        observations = resp.json()
    except Exception:
        log.exception("Failed to fetch AirNow data for zip %s", zip_code)
        return

    for obs in observations:
        parameter = obs.get("ParameterName")
        aqi = obs.get("AQI")
        category = (obs.get("Category") or {}).get("Name")
        if aqi is None or category is None:
            continue

        event_id = f"{zip_code}:{parameter}"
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
            title=f"AQI ({parameter}): {category} — {location_name}",
            summary=f"AQI {aqi} near {location_name} ({zip_code})",
            url="https://www.airnow.gov/",
            lat=None,
            lon=None,
            magnitude=None,
            occurred_at=time.time(),
        )

        if tier is None:
            continue

        if last and last["last_tier"] == (tier or "digest") and last.get("last_value") == str(aqi):
            continue

        if tier in ("poke", "critical"):
            message = f"AQI {aqi} ({category}) near {location_name}"
            notify(tier, f"Air Quality: {parameter}", message, url="https://www.airnow.gov/")

        record_notification("airnow_aqi", event_id, tier or "digest", str(aqi))


def poll_once():
    for loc in LOCATIONS:
        _poll_zip(loc["zip"], loc["name"])


def run_forever(poll_interval_seconds: int = AIRNOW_POLL_INTERVAL_SECONDS):
    log.info("Starting AirNow poller (%d locations), interval=%ss", len(LOCATIONS), poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
