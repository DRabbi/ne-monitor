from __future__ import annotations
"""
Flooding poller — USGS streamflow gauges + NOAA coastal tide gauge.

Two sources cover the two main flooding hazard types in the monitored area:

1. USGS Instantaneous Values API (waterservices.usgs.gov)
   Real-time stage readings (gage height in feet) for rivers near our
   monitored locations. Gauges and their flood stage thresholds are defined
   in config.py — verify those values against current NWS AHPS published
   stages before trusting unattended:
     https://water.noaa.gov/ahps2/hydrograph.php?gage=<id>&wfo=box

   Rivers monitored:
     - Assabet River at Maynard (near Hudson MA) — spring floods, storm runoff
     - Charles River at Waltham (near Boston) — chronic flooding history
     - Mystic River at Medford (near East Boston) — tidal influence + storms

2. NOAA CO-OPS Boston Harbor tidal gauge (station 8443970)
   Current water level relative to MHHW (Mean Higher High Water). East Boston
   is a coastal neighborhood — storm surge during nor'easters can cause street
   flooding even without a river breach.

Tiering for both sources:
  approaching action stage    → digest (early warning, track it)
  at or above action stage    → poke
  at or above flood stage     → poke
  at or above major flood     → critical

Re-notify: when stage crosses into a higher tier bucket. Flapping suppressed:
won't re-poke if still at the same stage tier as last notification.

USGS IV API docs: https://waterservices.usgs.gov/rest/IV-Service.html
NOAA CO-OPS API docs: https://api.tidesandcurrents.noaa.gov/api/prod/
"""
import logging
import sys
import time

import requests

sys.path.append("..")
from config import (
    FLOOD_GAUGES,
    FLOOD_NOAA_ACTION_ABOVE_MHHW,
    FLOOD_NOAA_BOSTON_STATION,
    FLOOD_NOAA_FLOOD_ABOVE_MHHW,
    FLOOD_NOAA_MAJOR_ABOVE_MHHW,
    FLOOD_POLL_INTERVAL_SECONDS,
)
from notify import notify
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

USGS_IV_URL = "https://waterservices.usgs.gov/nwis/iv/"
NOAA_COOPS_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
}

NOAA_WATER_LEVEL_URL = "https://tidesandcurrents.noaa.gov/stationhome.html?id=8443970"
USGS_GAUGE_URL_TEMPLATE = "https://waterdata.usgs.gov/nwis/uv?site_no={site_no}"


def _classify_stage(
    current_ft: float,
    action: float | None,
    flood: float,
    major: float,
) -> str | None:
    """
    Returns tier based on current stage relative to defined thresholds.
    Returns None if below approach threshold.
    """
    approach_threshold = (action - 1.0) if action is not None else (flood - 2.0)

    if current_ft >= major:
        return "critical"
    if current_ft >= flood:
        return "poke"
    if current_ft >= (action if action is not None else flood):
        return "poke"
    if current_ft >= approach_threshold:
        return "digest"
    return None


def _stage_bucket(current_ft: float, gauge: dict) -> str:
    """String key for re-notify suppression — only re-alert when tier changes."""
    major = gauge["major_stage"]
    flood = gauge["flood_stage"]
    action = gauge.get("action_stage")

    if current_ft >= major:
        return "major"
    if current_ft >= flood:
        return "flood"
    if action is not None and current_ft >= action:
        return "action"
    return f"normal:{int(current_ft)}"   # inch-granularity bucket below action stage


# ---------------------------------------------------------------------------
# USGS river gauges
# ---------------------------------------------------------------------------

def poll_usgs_gauge(gauge: dict):
    site_no = gauge["site_no"]
    params = {
        "format": "json",
        "sites": site_no,
        "parameterCd": "00065",   # gage height in feet
        "siteStatus": "active",
    }
    try:
        resp = requests.get(USGS_IV_URL, params=params, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch USGS gauge %s", site_no)
        return

    try:
        ts_list = data["value"]["timeSeries"]
        if not ts_list:
            log.debug("No time series data for USGS site %s", site_no)
            return
        ts = ts_list[0]
        values = ts.get("values", [{}])[0].get("value", [])
        if not values:
            log.debug("No values for USGS site %s", site_no)
            return
        latest = values[-1]
        current_ft = float(latest["value"])
        observed_at_str = latest.get("dateTime", "")
    except (KeyError, IndexError, ValueError) as e:
        log.warning("Could not parse USGS response for site %s: %s", site_no, e)
        return

    tier = _classify_stage(
        current_ft,
        gauge.get("action_stage"),
        gauge["flood_stage"],
        gauge["major_stage"],
    )
    if tier is None:
        return

    name = gauge["name"]
    event_id = f"usgs_gauge:{site_no}"
    gauge_url = USGS_GAUGE_URL_TEMPLATE.format(site_no=site_no)
    summary = (
        f"{name}: {current_ft:.2f}ft"
        f" (action={gauge.get('action_stage')}ft, flood={gauge['flood_stage']}ft, major={gauge['major_stage']}ft)"
    )

    if not is_event_logged("flood_usgs", event_id):
        log_event(
            source="flood_usgs",
            event_id=event_id,
            tier=tier,
            title=f"Flood Watch: {name}",
            summary=summary,
            url=gauge_url,
            lat=None,
            lon=None,
            magnitude=None,
            occurred_at=time.time(),
        )

    if tier not in ("poke", "critical"):
        return

    bucket = _stage_bucket(current_ft, gauge)
    last = get_last_notification("flood_usgs", event_id)
    if last and last["last_value"] == bucket:
        return   # already notified at this stage level

    tier_label = {
        "critical": "Major Flooding",
        "poke": "Flood Stage",
    }.get(tier, "Elevated")

    title = f"{tier_label}: {name}"
    message = f"Stage {current_ft:.2f}ft"
    if tier == "critical":
        message += f" (major flood stage {gauge['major_stage']}ft)"
    elif current_ft >= gauge["flood_stage"]:
        message += f" (flood stage {gauge['flood_stage']}ft)"
    elif gauge.get("action_stage") and current_ft >= gauge["action_stage"]:
        message += f" (action stage {gauge['action_stage']}ft)"
    near = gauge.get("near_location")
    if near:
        message += f" — near {near}"

    notify(tier, title, message, url=gauge_url)
    record_notification("flood_usgs", event_id, tier, bucket)


# ---------------------------------------------------------------------------
# NOAA CO-OPS Boston Harbor (coastal / storm surge)
# ---------------------------------------------------------------------------

def poll_noaa_coastal():
    """
    Polls the Boston Harbor tidal gauge for current water level.
    Returns the latest reading relative to MHHW (Mean Higher High Water).
    A reading above MHHW + threshold indicates storm surge / coastal flooding.
    """
    params = {
        "station": FLOOD_NOAA_BOSTON_STATION,
        "product": "water_level",
        "datum": "MHHW",           # stage relative to Mean Higher High Water
        "time_zone": "LST/LDT",
        "units": "english",        # feet
        "format": "json",
        "range": 2,                # last 2 hours of 6-min readings
    }
    try:
        resp = requests.get(NOAA_COOPS_URL, params=params, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        log.exception("Failed to fetch NOAA CO-OPS data for station %s", FLOOD_NOAA_BOSTON_STATION)
        return

    readings = data.get("data", [])
    if not readings:
        log.debug("No NOAA CO-OPS data returned for station %s", FLOOD_NOAA_BOSTON_STATION)
        return

    # Use the most recent reading
    try:
        latest = readings[-1]
        water_level_ft = float(latest["v"])
    except (KeyError, IndexError, ValueError) as e:
        log.warning("Could not parse NOAA CO-OPS response: %s", e)
        return

    # Determine tier relative to MHHW thresholds
    if water_level_ft >= FLOOD_NOAA_MAJOR_ABOVE_MHHW:
        tier = "critical"
    elif water_level_ft >= FLOOD_NOAA_FLOOD_ABOVE_MHHW:
        tier = "poke"
    elif water_level_ft >= FLOOD_NOAA_ACTION_ABOVE_MHHW:
        tier = "poke"
    elif water_level_ft >= FLOOD_NOAA_ACTION_ABOVE_MHHW - 0.5:
        tier = "digest"
    else:
        return  # below monitoring threshold

    event_id = f"noaa_coastal:{FLOOD_NOAA_BOSTON_STATION}"
    station_url = NOAA_WATER_LEVEL_URL
    summary = (
        f"Boston Harbor water level: {water_level_ft:+.2f}ft above MHHW"
        f" (action={FLOOD_NOAA_ACTION_ABOVE_MHHW:+.1f}ft, "
        f"flood={FLOOD_NOAA_FLOOD_ABOVE_MHHW:+.1f}ft, "
        f"major={FLOOD_NOAA_MAJOR_ABOVE_MHHW:+.1f}ft)"
    )

    if not is_event_logged("flood_noaa_coastal", event_id):
        log_event(
            source="flood_noaa_coastal",
            event_id=event_id,
            tier=tier,
            title="Boston Harbor Storm Surge",
            summary=summary,
            url=station_url,
            lat=42.3601,
            lon=-71.0489,
            magnitude=None,
            occurred_at=time.time(),
        )

    if tier not in ("poke", "critical"):
        return

    # Re-notify bucket: round to nearest 0.5ft to avoid flapping
    bucket = f"{round(water_level_ft * 2) / 2:.1f}"
    last = get_last_notification("flood_noaa_coastal", event_id)
    if last and last["last_value"] == bucket:
        return

    tier_label = "Storm Surge Critical" if tier == "critical" else "Storm Surge Alert"
    title = f"{tier_label}: Boston Harbor"
    message = f"Water level {water_level_ft:+.2f}ft above MHHW — coastal flooding possible near East Boston"

    notify(tier, title, message, url=station_url)
    record_notification("flood_noaa_coastal", event_id, tier, bucket)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def poll_once():
    for gauge in FLOOD_GAUGES:
        poll_usgs_gauge(gauge)
    poll_noaa_coastal()


def run_forever(poll_interval_seconds: int = FLOOD_POLL_INTERVAL_SECONDS):
    log.info(
        "Starting flood poller (%d USGS gauges + NOAA coastal), interval=%ss",
        len(FLOOD_GAUGES),
        poll_interval_seconds,
    )
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
