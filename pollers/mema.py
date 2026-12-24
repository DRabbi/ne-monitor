from __future__ import annotations
"""
MEMA (Massachusetts Emergency Management Agency) bulletin poller.

Data source:
  mass.gov MEMA news RSS feed.
  TODO: Verify this URL — the exact RSS path on mass.gov can change.
  Primary candidate: https://www.mass.gov/orgs/massachusetts-emergency-management-agency.rss
  Fallback: https://www.mass.gov/news.rss (broader state news, filter by MEMA keywords)

  If neither works as an RSS feed, check the MEMA alerts page at:
  https://www.mass.gov/mema and look for an RSS link in the page source.

Tiering:
  critical  — trigger phrases indicating immediate protective action:
              "evacuation order", "shelter in place", "state of emergency",
              "emergency declaration", "mandatory evacuation", "do not drink"
  poke      — disaster/hazard content without critical triggers:
              "evacuation warning", "flood", "blizzard", "winter storm",
              "nor'easter", "ice storm", "power outage", "earthquake",
              "heat emergency", "governor declares", "MEMA activates"
  digest    — general preparedness, cooling/warming centers, everything else

Geographic filtering:
  MEMA covers all of MA. We only escalate to poke/critical if the item
  is relevant to eastern MA / Metro Boston. If it mentions western MA or
  specific far-away counties only, it defaults to digest. Items with no
  geographic signal (statewide) get poke credit.

Dedup key: RSS item guid (stable per post).
"""
import logging
import re
import sys
import time
import xml.etree.ElementTree as ET

import requests

sys.path.append("..")
from config import MEMA_FEED_URL, MEMA_POLL_INTERVAL_SECONDS
from notify import notify
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
}

CRITICAL_PHRASES = (
    "evacuation order",
    "mandatory evacuation",
    "shelter in place",
    "state of emergency",
    "emergency declaration",
    "presidential disaster declaration",
    "do not drink",
    "boil water",
    "water emergency",
)

POKE_PHRASES = (
    "evacuation warning",
    "flood",
    "blizzard",
    "nor'easter",
    "noreaster",
    "winter storm",
    "ice storm",
    "heavy snow",
    "storm surge",
    "coastal flood",
    "power outage",
    "power restoration",
    "widespread outage",
    "earthquake",
    "tornado",
    "hurricane",
    "tropical storm",
    "heat emergency",
    "extreme heat",
    "extreme cold",
    "governor declares",
    "governor proclaimed",
    "mema activates",
    "mema opens",
    "emergency operations",
    "eoc activated",
)

# Eastern MA / Metro Boston — these get geo credit for poke/critical escalation
EASTERN_MA_GEO_TERMS = (
    "boston",
    "cambridge",
    "somerville",
    "east boston",
    "revere",
    "winthrop",
    "quincy",
    "brookline",
    "newton",
    "waltham",
    "medford",
    "everett",
    "malden",
    "chelsea",
    "hudson",
    "marlborough",
    "framingham",
    "natick",
    "concord",
    "sudbury",
    "acton",
    "lowell",
    "worcester",
    "suffolk county",
    "middlesex county",
    "eastern massachusetts",
    "metro boston",
    "greater boston",
    "metrowest",
)

# If only these appear (without eastern MA terms), default to digest
WESTERN_MA_GEO_TERMS = (
    "springfield",
    "holyoke",
    "chicopee",
    "pittsfield",
    "northampton",
    "hampshire county",
    "hampden county",
    "berkshire",
    "pioneer valley",
    "western massachusetts",
)


def _geo_relevance(text: str) -> str:
    t = text.lower()
    has_eastern = any(term in t for term in EASTERN_MA_GEO_TERMS)
    has_western = any(term in t for term in WESTERN_MA_GEO_TERMS)

    if has_eastern:
        return "eastern"
    if has_western:
        return "western"
    return "statewide"  # no specific region — assume statewide relevance


def classify(title: str, description: str) -> str:
    combined = (title + " " + description).lower()

    if any(phrase in combined for phrase in CRITICAL_PHRASES):
        return "critical"

    geo = _geo_relevance(combined)

    if any(phrase in combined for phrase in POKE_PHRASES):
        if geo in ("eastern", "statewide"):
            return "poke"
        return "digest"  # western MA only

    return "digest"


def _parse_feed(xml_text: str) -> list[dict]:
    items = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        log.exception("Failed to parse MEMA RSS XML")
        return items

    # Support both RSS 2.0 (channel/item) and Atom (feed/entry)
    ns_atom = {"atom": "http://www.w3.org/2005/Atom"}

    # Try RSS first
    channel = root.find("channel")
    if channel is not None:
        for item in channel.findall("item"):
            def rss_text(tag):
                el = item.find(tag)
                return (el.text or "").strip() if el is not None else ""

            guid = rss_text("guid") or rss_text("link")
            title = rss_text("title")
            link = rss_text("link")
            raw_desc = rss_text("description")
            description = re.sub(r"<[^>]+>", " ", raw_desc)

            if not guid or not title:
                continue
            items.append({"guid": guid, "title": title, "link": link, "description": description})
        return items

    # Try Atom
    for entry in root.findall("atom:entry", ns_atom):
        def atom_text(tag):
            el = entry.find(f"atom:{tag}", ns_atom)
            return (el.text or "").strip() if el is not None else ""

        guid = atom_text("id")
        title = atom_text("title")
        link_el = entry.find("atom:link", ns_atom)
        link = link_el.get("href", "") if link_el is not None else ""
        raw_content = atom_text("content") or atom_text("summary")
        description = re.sub(r"<[^>]+>", " ", raw_content)

        if not guid or not title:
            continue
        items.append({"guid": guid, "title": title, "link": link, "description": description})

    return items


def poll_once():
    try:
        resp = requests.get(MEMA_FEED_URL, headers=HEADERS, timeout=15)
        resp.raise_for_status()
    except Exception:
        log.exception("Failed to fetch MEMA RSS feed from %s", MEMA_FEED_URL)
        return

    items = _parse_feed(resp.text)
    if not items:
        log.debug("MEMA RSS returned no items (may need URL verification)")

    for item in items:
        tier = classify(item["title"], item["description"])
        event_id = item["guid"]

        if not is_event_logged("mema_bulletin", event_id):
            log_event(
                source="mema_bulletin",
                event_id=event_id,
                tier=tier,
                title=item["title"],
                summary=item["description"][:500],
                url=item["link"],
                lat=None,
                lon=None,
                magnitude=None,
                occurred_at=time.time(),
            )

        if tier not in ("poke", "critical"):
            continue

        last = get_last_notification("mema_bulletin", event_id)
        if last:
            continue  # MEMA posts don't materially change after publication

        notify(tier, item["title"], item["description"][:200].strip(), url=item["link"])
        record_notification("mema_bulletin", event_id, tier)


def run_forever(poll_interval_seconds: int = MEMA_POLL_INTERVAL_SECONDS):
    log.info("Starting MEMA bulletin poller, interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
