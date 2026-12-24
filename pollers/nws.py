from __future__ import annotations
"""
NWS (National Weather Service) alerts poller — New England.

Queries the NWS API for all active Massachusetts alerts, then checks whether
each alert covers any of our monitored counties (Suffolk, Middlesex). This
statewide query is simpler and more reliable than per-point queries for a
multi-location setup.

Tiering follows NWS's own severity taxonomy, with New England-specific bumps:
  Advisory                              → digest
  Watch                                 → digest (poke if urgency=Immediate)
  Warning                               → poke
  Warning + severity=Extreme            → critical

Additional NE-specific escalation (bump digest → poke):
  Nor'easter / winter storm keywords    — Blizzard Warning, Ice Storm Warning,
                                          Winter Storm Warning/Watch already
                                          map to Warning/Watch tier above;
                                          flagged here for digest bump on watches
  Flooding keywords                     — Coastal Flood, Flash Flood, Flood
  Hurricane / tropical                  — Hurricane, Tropical Storm
  Tornado                               — rare in NE but real

The LA service bumped fire-risk keywords here. We don't — fire weather is rare
enough in NE that NWS's own tiering is sufficient.
"""
import logging
import sys
import time

import requests

sys.path.append("..")
from config import (
    NWS_ALERT_AREA,
    NWS_COUNTY_CODES,
    NWS_POLL_INTERVAL_SECONDS,
)
from notify import notify
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
}

# Winter/nor'easter events that warrant a bump from digest → poke even at
# Watch/Advisory tier. These are genuinely impactful in NE even at non-Warning level.
WINTER_ESCALATION_KEYWORDS = (
    "blizzard",
    "nor'easter",
    "noreaster",
    "winter storm",
    "ice storm",
    "freezing rain",
    "sleet",
    "heavy snow",
    "wind chill",
    "extreme cold",
    "hard freeze",
)

# Flood / coastal keywords — these get the same bump.
FLOOD_ESCALATION_KEYWORDS = (
    "coastal flood",
    "storm surge",
    "flash flood",
    "flood",
    "river flood",
)

# Severe weather keywords — bump as well.
SEVERE_ESCALATION_KEYWORDS = (
    "tornado",
    "severe thunderstorm",
    "hurricane",
    "tropical storm",
)

ALL_ESCALATION_KEYWORDS = (
    WINTER_ESCALATION_KEYWORDS
    + FLOOD_ESCALATION_KEYWORDS
    + SEVERE_ESCALATION_KEYWORDS
)


def _covers_our_area(alert_props: dict) -> bool:
    """
    Returns True if the alert covers any of our monitored counties/zones.
    NWS alerts include a geocode.UGC field listing affected zone/county codes.
    """
    ugc_list = alert_props.get("geocode", {}).get("UGC", [])
    for code in ugc_list:
        if code in NWS_COUNTY_CODES:
            return True
    # Also check affected zones list (some alerts use affectedZones URLs not UGC)
    affected_zones = alert_props.get("affectedZones", [])
    for zone_url in affected_zones:
        # Zone URL ends with the zone code, e.g. ".../MAZ015"
        for code in NWS_COUNTY_CODES:
            if zone_url.endswith(code):
                return True
    return False


def classify(alert_props: dict) -> str:
    event = (alert_props.get("event") or "").lower()
    severity = (alert_props.get("severity") or "").lower()
    urgency = (alert_props.get("urgency") or "").lower()

    is_warning = "warning" in event
    is_watch = "watch" in event
    is_advisory = "advisory" in event

    if is_warning and severity == "extreme":
        return "critical"
    if is_warning:
        return "poke"
    if is_watch:
        return "poke" if urgency == "immediate" else "digest"
    if is_advisory:
        return "digest"

    return "digest"


def is_escalation_worthy(alert_props: dict) -> bool:
    """True if this alert should be bumped from digest → poke based on NE-specific keywords."""
    event = (alert_props.get("event") or "").lower()
    headline = (alert_props.get("headline") or "").lower()
    return any(kw in event or kw in headline for kw in ALL_ESCALATION_KEYWORDS)


def poll_once():
    params = {"area": NWS_ALERT_AREA, "status": "actual"}
    try:
        resp = requests.get(NWS_ALERTS_URL, params=params, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch NWS alerts")
        return

    for feature in data.get("features", []):
        props = feature.get("properties", {})
        alert_id = props.get("id") or feature.get("id")
        event = props.get("event", "Weather Alert")
        headline = props.get("headline") or event
        url = props.get("id")

        # Only process alerts that actually cover our monitored area
        if not _covers_our_area(props):
            continue

        tier = classify(props)
        escalation = is_escalation_worthy(props)

        if not is_event_logged("nws_alert", alert_id):
            log_event(
                source="nws_alert",
                event_id=alert_id,
                tier=tier,
                title=headline,
                summary=props.get("description", "")[:500],
                url=url,
                lat=None,
                lon=None,
                magnitude=None,
                occurred_at=time.time(),
            )

        # NE escalation: bump digest-tier watches/advisories for significant events
        effective_tier = tier
        if escalation and tier == "digest":
            effective_tier = "poke"

        if effective_tier not in ("poke", "critical"):
            continue

        value_signature = f"event={event}:severity={props.get('severity')}"
        last = get_last_notification("nws_alert", alert_id)
        if last and last["last_tier"] == effective_tier and last["last_value"] == value_signature:
            continue

        notify(effective_tier, event, headline, url=url)
        record_notification("nws_alert", alert_id, effective_tier, value_signature)


def run_forever(poll_interval_seconds: int = NWS_POLL_INTERVAL_SECONDS):
    log.info("Starting NWS alerts poller (area=%s), interval=%ss", NWS_ALERT_AREA, poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
