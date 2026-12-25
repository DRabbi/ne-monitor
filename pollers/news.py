from __future__ import annotations
"""
News and social media signal poller — New England.

Four sources, ordered roughly by signal quality:

1. Local news RSS (WBUR, Boston.com, 7News)
   Verified local reporting — highest quality, slowest to update.
   These are the most credible source for local incidents. Poke-eligible
   for proximity + emergency keyword matches.

2. Google News RSS
   Keyword-filtered searches for Boston/NE area emergency topics.
   Poke-eligible if article has both a proximity term AND an emergency keyword.

3. Reddit (r/boston, r/massachusetts, r/newengland)
   User-generated content — fast but unverified. Always digest-only.
   Good for early signal on local incidents before news orgs publish.

4. Bluesky (public search API, no auth required)
   Real-time social signal. The AT Protocol public search endpoint returns
   recent posts matching a query. Fast, broad coverage, but noisy.
   Always digest-only. Useful for trending local incidents.

Tiering philosophy (conservative — unverified public sources):
  poke   — from local news RSS or Google News only, with both proximity
           AND an emergency keyword confirmed. These sources self-verify.
  digest — Reddit and Bluesky posts; Google News without strong proximity.
           Corroboration from an official source (NWS, MEMA) is required
           before treating these as actionable.

Re-notify: never — each matched item is a one-time signal.
"""
import email.utils
import logging
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
import re

import requests

sys.path.append("..")
from config import NEWS_POLL_INTERVAL_SECONDS
from notify import notify
from store import get_last_notification, is_event_logged, log_event, record_notification

log = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
}

# ---------------------------------------------------------------------------
# Shared keyword sets
# ---------------------------------------------------------------------------

EMERGENCY_KEYWORDS = (
    "fire",
    "evacuation",
    "evacuate",
    "blaze",
    "flames",
    "explosion",
    "hazmat",
    "haz-mat",
    "rescue",
    "structure fire",
    "building fire",
    "brush fire",
    "power outage",
    "blackout",
    "eversource",
    "national grid",
    "flooding",
    "flood",
    "storm surge",
    "nor'easter",
    "noreaster",
    "blizzard",
    "ice storm",
    "road closure",
    "water main",
    "boil water",
    "do not drink",
    "water contamination",
    "water emergency",
    "disease outbreak",
    "health emergency",
    "shelter in place",
    "lockdown",
    "shooting",
    "active shooter",
    "bomb threat",
    "mema",
    "emergency alert",
    "emergency declaration",
    "state of emergency",
)

# Terms that confirm geographic proximity to our monitored locations.
# Applied to news/Google sources — broad enough to catch relevant articles
# but specific enough to filter out non-local content.
PROXIMITY_TERMS = (
    "east boston",
    "eastie",
    "emerson college",
    "hudson, ma",
    "hudson ma",
    "back bay",
    "downtown boston",
    "boston harbor",
    "charlestown",
    "south boston",
    "roxbury",
    "dorchester",
    "revere",
    "winthrop",
    "chelsea",
    "everett",
    "somerville",
    "cambridge",
    "medford",
    "malden",
    "quincy",
    "framingham",
    "natick",
    "marlborough",
    "metrowest",
    "sudbury",
    "concord",
    "acton",
    "maynard",
    "stow",
    "assabet",
    "charles river",
    "mystic river",
    "mbta",
    "logan airport",
    "boston, ma",
    "boston, mass",
    "greater boston",
)

# ---------------------------------------------------------------------------
# Local news RSS
# ---------------------------------------------------------------------------

LOCAL_NEWS_FEEDS = [
    {
        "name": "WBUR",
        "url": "https://www.wbur.org/rss",
        "source_key": "news_wbur",
    },
    {
        "name": "Boston.com",
        "url": "https://www.boston.com/feed/",
        "source_key": "news_bostoncom",
    },
    {
        "name": "7News Boston",
        "url": "https://whdh.com/feed/",
        "source_key": "news_7news",
    },
]

SKIP_KEYWORDS = (
    "red sox",
    "celtics",
    "bruins",
    "patriots",
    "new england patriots",
    "nba",
    "nhl",
    "mlb",
    "nfl",
    "sports",
    "obituary",
    "obituaries",
    "real estate",
    "weather forecast",   # routine forecasts ≠ emergency alerts
)


def _classify_local_news(title: str, description: str) -> str | None:
    text = (title + " " + description).lower()

    if any(kw in text for kw in SKIP_KEYWORDS):
        return None

    has_emergency = any(kw in text for kw in EMERGENCY_KEYWORDS)
    has_proximity = any(kw in text for kw in PROXIMITY_TERMS) or "boston" in text

    if has_emergency and has_proximity:
        return "poke"
    if has_emergency:
        return "digest"
    return None


def poll_local_news():
    for feed in LOCAL_NEWS_FEEDS:
        try:
            resp = requests.get(feed["url"], headers=HEADERS, timeout=15)
            resp.raise_for_status()
        except Exception:
            log.exception("Failed to fetch %s RSS", feed["name"])
            continue

        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            log.exception("Failed to parse %s RSS", feed["name"])
            continue

        channel = root.find("channel")
        if channel is None:
            continue

        for item in channel.findall("item"):
            def _text(tag):
                el = item.find(tag)
                return (el.text or "").strip() if el is not None else ""

            title = _text("title")
            link = _text("link")
            description = re.sub(r"<[^>]+>", " ", _text("description"))
            guid = _text("guid") or link
            pub_date_str = _text("pubDate")

            try:
                pub_epoch = email.utils.parsedate_to_datetime(pub_date_str).timestamp()
            except Exception:
                pub_epoch = time.time()

            # Only process articles from the last 24 hours
            if time.time() - pub_epoch > 86400:
                continue

            tier = _classify_local_news(title, description)
            if tier is None:
                continue

            source_key = feed["source_key"]
            if is_event_logged(source_key, guid):
                continue

            log_event(
                source=source_key,
                event_id=guid,
                tier=tier,
                title=f"[{feed['name']}] {title}",
                summary=description[:400],
                url=link,
                lat=None,
                lon=None,
                magnitude=None,
                occurred_at=pub_epoch,
            )

            if tier != "poke":
                continue

            last = get_last_notification(source_key, guid)
            if last:
                continue

            # Only push for articles < 2 hours old on first startup
            if time.time() - pub_epoch > 7200:
                record_notification(source_key, guid, tier, title)
                continue

            notify("poke", f"{feed['name']}: Breaking", title, url=link)
            record_notification(source_key, guid, tier, title)


# ---------------------------------------------------------------------------
# Google News RSS
# ---------------------------------------------------------------------------

GNEWS_QUERIES = [
    "East Boston emergency",
    "East Boston flooding",
    "East Boston fire",
    "Boston power outage Eversource",
    "Hudson MA emergency",
    "Hudson MA flooding",
    "Boston nor'easter storm damage",
    "Boston blizzard flooding",
    "MEMA Massachusetts emergency",
    "Emerson College Boston",
    "Boston water main break",
    "Boston boil water advisory",
    "Boston hazmat",
    "Massachusetts disease outbreak health alert",
    "Assabet River flooding",
    "Charles River flooding",
]

GNEWS_BASE = "https://news.google.com/rss/search"


def _gnews_url(query: str) -> str:
    params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    return f"{GNEWS_BASE}?{urllib.parse.urlencode(params)}"


def _strip_google_redirect(url: str) -> str:
    m = re.search(r"url=([^&]+)", url)
    if m:
        return urllib.parse.unquote(m.group(1))
    return url


def _classify_gnews(title: str, description: str, query: str) -> str | None:
    text = (title + " " + description).lower()

    # Emerson-specific: any result is digest-worthy
    if "emerson" in query.lower():
        return "digest"

    has_proximity = any(kw in text for kw in PROXIMITY_TERMS) or "boston" in text
    has_emergency = any(kw in text for kw in EMERGENCY_KEYWORDS)

    if has_proximity and has_emergency:
        return "poke"
    if has_emergency:
        return "digest"
    return None


def poll_gnews():
    for query in GNEWS_QUERIES:
        time.sleep(3)  # Google News rate limit: space out queries to avoid 429
        url = _gnews_url(query)
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            resp.raise_for_status()
        except Exception:
            log.exception("Failed to fetch Google News RSS for query: %s", query)
            continue

        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            log.exception("Failed to parse Google News RSS for query: %s", query)
            continue

        channel = root.find("channel")
        if channel is None:
            continue

        for item in channel.findall("item"):
            def _text(tag):
                el = item.find(tag)
                return (el.text or "").strip() if el is not None else ""

            title = _text("title")
            link = _strip_google_redirect(_text("link"))
            description = _text("description")
            pub_date_str = _text("pubDate")
            guid = link

            try:
                pub_epoch = email.utils.parsedate_to_datetime(pub_date_str).timestamp()
            except Exception:
                pub_epoch = time.time()

            if time.time() - pub_epoch > 172800:   # 48 hours
                continue

            tier = _classify_gnews(title, description, query)
            if tier is None:
                continue

            if is_event_logged("news_google", guid):
                continue

            log_event(
                source="news_google",
                event_id=guid,
                tier=tier,
                title=title,
                summary=description[:400],
                url=link,
                lat=None,
                lon=None,
                magnitude=None,
                occurred_at=pub_epoch,
            )

            if tier != "poke":
                continue

            last = get_last_notification("news_google", guid)
            if last:
                continue

            if time.time() - pub_epoch > 7200:
                record_notification("news_google", guid, tier, title)
                continue

            notify("poke", f"News: {query}", title, url=link)
            record_notification("news_google", guid, tier, title)


# ---------------------------------------------------------------------------
# Reddit
# ---------------------------------------------------------------------------

REDDIT_SUBREDDITS = ["boston", "massachusetts", "newengland"]

REDDIT_KEYWORDS = EMERGENCY_KEYWORDS + (
    "storm",
    "outage",
    "mbta",
    "charlie card",
    "road closed",
    "bridge closed",
    "downed tree",
    "downed wire",
    "snow emergency",
    "parking ban",
    "emerson",
    "eversource",
    "national grid",
)

REDDIT_PROXIMITY = (
    "east boston",
    "eastie",
    "boston",
    "back bay",
    "cambridge",
    "somerville",
    "charlestown",
    "south boston",
    "southie",
    "dorchester",
    "roxbury",
    "revere",
    "chelsea",
    "everett",
    "medford",
    "hudson",
    "framingham",
    "natick",
    "marlborough",
    "metrowest",
    "worcester",
)


def poll_reddit():
    for sub in REDDIT_SUBREDDITS:
        url = f"https://www.reddit.com/r/{sub}/new.rss?limit=25"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            resp.raise_for_status()
        except Exception:
            log.exception("Failed to fetch Reddit r/%s RSS", sub)
            continue

        try:
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            root = ET.fromstring(resp.text)
            entries = root.findall("atom:entry", ns)
        except ET.ParseError:
            log.exception("Failed to parse Reddit r/%s RSS", sub)
            continue

        for entry in entries:
            def _atext(tag):
                el = entry.find(f"atom:{tag}", ns)
                return (el.text or "").strip() if el is not None else ""

            post_id = _atext("id")
            title = _atext("title")
            content = re.sub(r"<[^>]+>", " ", _atext("content"))
            link_el = entry.find("atom:link", ns)
            post_url = link_el.get("href", "") if link_el is not None else ""

            pub_str = _atext("published") or _atext("updated")
            try:
                from datetime import datetime, timezone
                pub_epoch = datetime.fromisoformat(pub_str.replace("Z", "+00:00")).timestamp()
            except Exception:
                pub_epoch = time.time()

            if time.time() - pub_epoch > 7200:   # only last 2 hours
                continue

            text = (title + " " + content).lower()

            if not any(kw in text for kw in REDDIT_KEYWORDS):
                continue

            # r/newengland covers a broad area; require geographic proximity
            if sub == "newengland" and not any(kw in text for kw in REDDIT_PROXIMITY):
                continue

            if is_event_logged("news_reddit", post_id):
                continue

            log_event(
                source="news_reddit",
                event_id=post_id,
                tier="digest",
                title=f"[r/{sub}] {title}",
                summary=content[:400],
                url=post_url,
                lat=None,
                lon=None,
                magnitude=None,
                occurred_at=pub_epoch,
            )
            # Reddit is always digest — no push notifications


# ---------------------------------------------------------------------------
# Bluesky (AT Protocol public search, no auth required)
# ---------------------------------------------------------------------------
#
# Public search endpoint: https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts
# Params: q (query string), limit (1-100), sort (top|latest)
# Returns: {"posts": [{uri, cid, author.handle, record.text, record.createdAt, ...}]}
# Rate limit: generous for read (3000/5min per IP), no auth required.
#
# Used as an early-warning social signal for trending local incidents.
# Always digest-only — unverified user content.

BSKY_SEARCH_URL = "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts"

BSKY_QUERIES = [
    "east boston flooding",
    "east boston fire",
    "boston power outage",
    "eversource outage",
    "national grid outage",
    "boston noreaster",
    "boston blizzard",
    "boston flooding",
    "hudson ma storm",
    "mbta shutdown",
    "boston emergency",
]


def _classify_bsky(text: str) -> bool:
    """Returns True if post is worth logging."""
    t = text.lower()
    has_emergency = any(kw in t for kw in EMERGENCY_KEYWORDS)
    # Bluesky queries are specific enough that any match with an emergency keyword
    # is worth logging. No proximity check needed — queries handle targeting.
    return has_emergency


def poll_bluesky():
    for query in BSKY_QUERIES:
        params = {"q": query, "limit": 25, "sort": "latest"}
        try:
            resp = requests.get(BSKY_SEARCH_URL, params=params, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            log.exception("Failed to fetch Bluesky search for query: %s", query)
            continue

        for post in data.get("posts", []):
            try:
                record = post.get("record", {})
                text = record.get("text", "")
                created_at = record.get("createdAt", "")
                uri = post.get("uri", "")
                handle = post.get("author", {}).get("handle", "unknown")

                # Convert URI to a web URL (bsky.app)
                # URI format: at://did:plc:xxx/app.bsky.feed.post/rkey
                post_url = ""
                if uri.startswith("at://"):
                    parts = uri.replace("at://", "").split("/")
                    if len(parts) >= 3:
                        did = parts[0]
                        rkey = parts[-1]
                        post_url = f"https://bsky.app/profile/{handle}/post/{rkey}"

                try:
                    from datetime import datetime, timezone
                    pub_epoch = datetime.fromisoformat(
                        created_at.replace("Z", "+00:00")
                    ).timestamp()
                except Exception:
                    pub_epoch = time.time()

                # Only process posts from the last 2 hours
                if time.time() - pub_epoch > 7200:
                    continue

                if not _classify_bsky(text):
                    continue

                event_id = uri
                if is_event_logged("news_bluesky", event_id):
                    continue

                log_event(
                    source="news_bluesky",
                    event_id=event_id,
                    tier="digest",
                    title=f"[@{handle}] {text[:100]}",
                    summary=text[:400],
                    url=post_url,
                    lat=None,
                    lon=None,
                    magnitude=None,
                    occurred_at=pub_epoch,
                )
                # Bluesky is always digest — no push notifications

            except Exception:
                log.debug("Error parsing Bluesky post, skipping", exc_info=True)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def poll_once():
    poll_local_news()
    poll_gnews()
    poll_reddit()
    poll_bluesky()


def run_forever(poll_interval_seconds: int = NEWS_POLL_INTERVAL_SECONDS):
    log.info("Starting news/social poller (local RSS + Google News + Reddit + Bluesky), interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
