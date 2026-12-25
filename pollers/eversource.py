from __future__ import annotations
"""
Eversource power outage poller.

Eversource serves eastern Massachusetts including East Boston and the
Emerson College / Back Bay area. Their outage map (outagemap.eversource.com)
uses a custom CDN-backed API (not Kubra) with town-level outage aggregates.

API pattern (confirmed via network inspection):
  1. GET metadata.json  → returns the current timestamped data directory
  2. GET {directory}/thematic_town/thematic_areas.json
     → list of MA/CT towns with outage counts and polyline-encoded centroids

Town schema:
  {
    "id": "MA_BOSTON",        # state_TOWNNAME
    "title": "BOSTON",
    "desc": {
      "n_out": 5,             # number of outage incidents
      "cust_a": {"val": 42, "masked": false},  # customers affected (may be masked at low counts)
      "etr": "12/25 5:00 PM"  # estimated time of restoration (empty string if unknown)
    },
    "geom": {"p": ["<polyline>"], "a": ["<polyline polygon>"]}
  }

Tiering strategy:
  - PRIMARY towns (directly serve our monitored locations):
      Poke if cust_a.val >= EVERSOURCE_POKE_MIN_CUSTOMERS
      Digest always (even small outages are contextually useful)
  - ADJACENT towns (near our locations):
      Digest only
  - All other towns: skip

Primary towns:
  East Boston + Emerson College → BOSTON, REVERE, CHELSEA, EVERETT (all in/adjacent to our monitored zip)
Hudson MA is served by Hudson Light and Power (HLP), not Eversource.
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
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

EVERSOURCE_METADATA_URL = (
    "https://outagemap.eversource.com/resources/data/external"
    "/interval_generation_data/metadata.json"
)
EVERSOURCE_TOWN_URL_TEMPLATE = (
    "https://outagemap.eversource.com/resources/data/external"
    "/interval_generation_data/{directory}/thematic_town/thematic_areas.json"
)
EVERSOURCE_MAP_URL = "https://outagemap.eversource.com/"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; ne-monitor; personal use; djrabin@gmail.com)",
    "Referer": "https://outagemap.eversource.com/",
}

# Towns to actively monitor. Poke-eligible if customers >= threshold.
# These cover East Boston (02128) and Emerson College / Back Bay (02116).
PRIMARY_MA_TOWNS = {
    "MA_BOSTON",
    "MA_REVERE",
    "MA_CHELSEA",
    "MA_EVERETT",
    "MA_WINTHROP",
}

# Adjacent towns — digest-only context (significant outages nearby).
ADJACENT_MA_TOWNS = {
    "MA_CAMBRIDGE",
    "MA_SOMERVILLE",
    "MA_MEDFORD",
    "MA_MALDEN",
    "MA_QUINCY",
    "MA_BROOKLINE",
    "MA_NEWTON",
    "MA_WALTHAM",
    "MA_ARLINGTON",
}


def _get_current_directory() -> str | None:
    """Fetch the current interval directory name from metadata.json."""
    try:
        resp = requests.get(EVERSOURCE_METADATA_URL, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        return data.get("directory")
    except Exception:
        log.exception("Failed to fetch Eversource metadata")
        return None


def _fetch_town_data(directory: str) -> list[dict]:
    """Fetch the current town-level outage data."""
    url = EVERSOURCE_TOWN_URL_TEMPLATE.format(directory=directory)
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        return data.get("file_data", [])
    except Exception:
        log.exception("Failed to fetch Eversource town data from %s", url)
        return []


def poll_once():
    directory = _get_current_directory()
    if not directory:
        return

    towns = _fetch_town_data(directory)
    if not towns:
        log.debug("Eversource town data returned no entries for directory %s", directory)
        return

    for town in towns:
        town_id = town.get("id", "")
        if not town_id.startswith("MA_"):
            continue  # skip Connecticut towns — not in our monitoring area

        is_primary = town_id in PRIMARY_MA_TOWNS
        is_adjacent = town_id in ADJACENT_MA_TOWNS
        if not is_primary and not is_adjacent:
            continue

        desc = town.get("desc", {})
        n_out = int(desc.get("n_out") or 0)
        if n_out == 0:
            continue

        cust_info = desc.get("cust_a", {})
        customers = int(cust_info.get("val") or 0)
        masked = cust_info.get("masked", False)
        etr = desc.get("etr", "") or "unknown"
        town_name = town.get("title", town_id.replace("MA_", "").title())

        # Determine tier
        if is_primary and (masked or customers >= EVERSOURCE_POKE_MIN_CUSTOMERS):
            tier = "poke"
        else:
            tier = "digest"

        event_id = f"eversource:{town_id}"
        customers_str = f"{customers:,}" if not masked else f"~{customers:,} (masked)"
        title = f"Eversource Outage: {town_name.title()}, MA"
        summary = (
            f"{n_out} outage(s), {customers_str} customers affected"
            + (f", ETR: {etr}" if etr != "unknown" else "")
        )

        if not is_event_logged("eversource_outage", event_id):
            log_event(
                source="eversource_outage",
                event_id=event_id,
                tier=tier,
                title=title,
                summary=summary,
                url=EVERSOURCE_MAP_URL,
                lat=None,
                lon=None,
                magnitude=None,
                occurred_at=time.time(),
            )

        if tier != "poke":
            continue

        # Re-notify only when customer count changes meaningfully (25+ customer delta)
        value_signature = f"n_out={n_out}:cust={round(customers / 25) * 25}:etr={etr}"
        last = get_last_notification("eversource_outage", event_id)
        if last and last["last_value"] == value_signature:
            continue

        message = f"{town_name.title()}, MA: {n_out} outage(s), {customers_str} customers"
        if etr != "unknown":
            message += f", ETR {etr}"
        notify(tier, title, message, url=EVERSOURCE_MAP_URL)
        record_notification("eversource_outage", event_id, tier, value_signature)


def run_forever(poll_interval_seconds: int = UTILITY_POLL_INTERVAL_SECONDS):
    log.info("Starting Eversource outage poller, interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
