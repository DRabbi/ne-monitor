from __future__ import annotations
"""
Daily digest job — run once per day via crontab on the Pi:

    0 13 * * * docker exec ne-monitor python /app/digest.py

13:00 UTC = 9:00 AM ET — lands mid-morning.

Queries the event_log for everything since the last digest run (or 25 hours
if first run), groups by source, and sends a plain-text summary via AWS SES.

Covers:
  - NWS weather alerts (digest tier — watches, advisories)
  - AQI readings (trend: min/max/avg across all monitored locations)
  - Flood gauge readings (digest tier — approaching action stage)
  - MEMA bulletins at digest tier
  - Fire incidents at digest tier
  - Eversource / National Grid area outages
  - News / social signals (local RSS, Google News, Reddit, Bluesky)
  - Network health anomalies

Does NOT re-surface poke/critical events — those were already pushed in real time.
Digest is trend/context only.
"""
import logging
import re
import time
from datetime import datetime, timezone

import boto3

from config import AWS_REGION, DB_PATH, SES_RECIPIENT, SES_SENDER
from store import get_conn, get_last_digest_run, init_db, record_digest_run

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("digest")

DEFAULT_LOOKBACK_HOURS = 25


# ---------------------------------------------------------------------------
# Data gathering
# ---------------------------------------------------------------------------

def fetch_events(period_start: float, period_end: float) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM event_log
            WHERE occurred_at >= ? AND occurred_at < ?
            AND id IN (
                SELECT MAX(id) FROM event_log
                WHERE occurred_at >= ? AND occurred_at < ?
                GROUP BY source, event_id
            )
            ORDER BY source, occurred_at ASC
            """,
            (period_start, period_end, period_start, period_end),
        ).fetchall()
    return [dict(r) for r in rows]


def group_by_source(events: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for e in events:
        groups.setdefault(e["source"], []).append(e)
    return groups


# ---------------------------------------------------------------------------
# Section formatters
# ---------------------------------------------------------------------------

def _fmt_time(epoch: float) -> str:
    dt = datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone()
    return dt.strftime("%-I:%M %p %Z")


def _fmt_date(epoch: float) -> str:
    dt = datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone()
    return dt.strftime("%b %-d")


def section_quakes(events: list[dict]) -> str:
    if not events:
        return "EARTHQUAKES\n  No seismic activity within monitoring radius.\n"

    lines = [f"EARTHQUAKES ({len(events)} event(s))"]
    for e in sorted(events, key=lambda x: x.get("magnitude") or 0, reverse=True):
        mag = e.get("magnitude")
        mag_str = f"M{mag:.1f}" if mag else "M?"
        lines.append(f"  {mag_str} — {e['title']} at {_fmt_time(e['occurred_at'])}")
        if e.get("url"):
            lines.append(f"    {e['url']}")

    return "\n".join(lines) + "\n"


def section_nws(events: list[dict]) -> str:
    digest_events = [e for e in events if e["tier"] == "digest"]
    if not digest_events:
        return "NWS WEATHER ALERTS\n  No digest-tier alerts in this period.\n"

    lines = [f"NWS WEATHER ALERTS ({len(digest_events)} advisories/watches)"]
    for e in digest_events:
        lines.append(f"  • {e['title']} ({_fmt_time(e['occurred_at'])})")
        if e.get("url"):
            lines.append(f"    {e['url']}")
    return "\n".join(lines) + "\n"


def section_airnow(events: list[dict]) -> str:
    if not events:
        return "AIR QUALITY (AQI)\n  No AQI readings logged in this period.\n"

    aqis = []
    for e in events:
        m = re.search(r"AQI\s+(\d+)", e.get("summary") or e.get("title") or "")
        if m:
            aqis.append(int(m.group(1)))

    lines = ["AIR QUALITY (AQI)"]
    if aqis:
        lines.append(f"  Range: {min(aqis)}–{max(aqis)}  |  Avg: {sum(aqis) // len(aqis)}")
    for e in [ev for ev in events if ev["tier"] == "digest"]:
        lines.append(f"  • {e['title']} ({_fmt_time(e['occurred_at'])})")
    if not any(e["tier"] == "digest" for e in events):
        lines.append("  No significant changes in this period.")
    return "\n".join(lines) + "\n"


def section_flood(usgs_events: list[dict], coastal_events: list[dict]) -> str:
    all_flood = usgs_events + coastal_events
    digest_events = [e for e in all_flood if e["tier"] == "digest"]
    if not digest_events:
        return "FLOODING\n  No elevated gauge readings in this period.\n"

    lines = [f"FLOODING ({len(digest_events)} gauge reading(s) above normal)"]
    for e in digest_events:
        lines.append(f"  • {e['title']} — {e.get('summary', '')[:120]}")
        if e.get("url"):
            lines.append(f"    {e['url']}")
    return "\n".join(lines) + "\n"


def section_mema(events: list[dict]) -> str:
    digest_events = [e for e in events if e["tier"] == "digest"]
    if not digest_events:
        return "MEMA BULLETINS\n  No bulletins in this period.\n"

    lines = [f"MEMA BULLETINS ({len(digest_events)} items)"]
    for e in digest_events:
        lines.append(f"  • {e['title']}")
        if e.get("url"):
            lines.append(f"    {e['url']}")
    return "\n".join(lines) + "\n"


def section_fire(events: list[dict]) -> str:
    digest_events = [e for e in events if e["tier"] == "digest"]
    if not digest_events:
        return "FIRE INCIDENTS\n  No active fires in NE states in this period.\n"

    lines = [f"FIRE INCIDENTS ({len(digest_events)} active)"]
    for e in digest_events:
        lines.append(f"  • {e['title']}")
        if e.get("summary"):
            lines.append(f"    {e['summary'][:120]}")
        if e.get("url"):
            lines.append(f"    {e['url']}")
    return "\n".join(lines) + "\n"


def section_utilities(eversource_events: list[dict], ngrid_events: list[dict]) -> str:
    all_outages = eversource_events + ngrid_events
    digest_events = [e for e in all_outages if e["tier"] == "digest"]
    if not digest_events:
        return "UTILITY OUTAGES\n  No area outages in this period.\n"

    lines = [f"UTILITY OUTAGES ({len(digest_events)} event(s))"]
    for e in digest_events:
        lines.append(f"  • {e['title']} — {e.get('summary', '')[:100]}")
    return "\n".join(lines) + "\n"


NEWS_SOURCES = ("news_wbur", "news_bostoncom", "news_7news", "news_google",
                "news_reddit", "news_bluesky")
NEWS_TOP_N = 15
BSKY_TOP_N = 5


def section_news(groups: dict[str, list[dict]]) -> str:
    local_events = []
    for src in ("news_wbur", "news_bostoncom", "news_7news"):
        local_events.extend(groups.get(src, []))
    google_events = groups.get("news_google", [])
    reddit_events = groups.get("news_reddit", [])
    bsky_events = groups.get("news_bluesky", [])

    if not any([local_events, google_events, reddit_events, bsky_events]):
        return "NEWS / SOCIAL SIGNALS\n  No relevant items in this period.\n"

    lines = ["NEWS / SOCIAL SIGNALS"]

    if local_events:
        poke_count = sum(1 for e in local_events if e["tier"] == "poke")
        header = f"  Local News — {len(local_events)} item(s)"
        if poke_count:
            header += f", {poke_count} flagged"
        lines.append(header + ":")
        for e in sorted(local_events, key=lambda x: x["occurred_at"], reverse=True)[:NEWS_TOP_N]:
            flag = " [!]" if e["tier"] == "poke" else ""
            lines.append(f"    • {e['title']}{flag}")
            if e.get("url"):
                lines.append(f"      {e['url']}")

    if google_events:
        lines.append(f"  Google News — {len(google_events)} item(s):")
        for e in sorted(google_events, key=lambda x: x["occurred_at"], reverse=True)[:10]:
            flag = " [!]" if e["tier"] == "poke" else ""
            lines.append(f"    • {e['title']}{flag}")

    if reddit_events:
        lines.append(f"  Reddit — {len(reddit_events)} post(s):")
        for e in sorted(reddit_events, key=lambda x: x["occurred_at"], reverse=True)[:5]:
            lines.append(f"    • {e['title']}")
            if e.get("url"):
                lines.append(f"      {e['url']}")

    if bsky_events:
        lines.append(f"  Bluesky — {len(bsky_events)} post(s) (last 2hr only):")
        for e in sorted(bsky_events, key=lambda x: x["occurred_at"], reverse=True)[:BSKY_TOP_N]:
            lines.append(f"    • {e['title'][:100]}")

    return "\n".join(lines) + "\n"


def section_netcheck(events: list[dict]) -> str:
    if not events:
        return "NETWORK HEALTH\n  No connectivity anomalies detected.\n"

    lines = [f"NETWORK HEALTH ({len(events)} anomaly event(s))"]
    for e in events:
        lines.append(f"  • {e['title']} ({_fmt_time(e['occurred_at'])})")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Email assembly
# ---------------------------------------------------------------------------

def build_email(period_start: float, period_end: float, events: list[dict]) -> tuple[str, str]:
    date_str = _fmt_date(period_end)
    start_str = _fmt_time(period_start)
    end_str = _fmt_time(period_end)
    subject = f"NE Monitor Digest — {date_str}"

    groups = group_by_source(events)
    total = len(events)

    header = (
        f"New England Monitor — Daily Digest\n"
        f"{date_str}  |  {start_str} – {end_str} ET\n"
        f"{total} events logged\n"
        f"{'─' * 50}\n\n"
    )

    body = header
    body += section_nws(groups.get("nws_alert", [])) + "\n"
    body += section_flood(groups.get("flood_usgs", []), groups.get("flood_noaa_coastal", [])) + "\n"
    body += section_utilities(groups.get("eversource_outage", []), groups.get("ngrid_outage", [])) + "\n"
    body += section_mema(groups.get("mema_bulletin", [])) + "\n"
    body += section_fire(groups.get("fire_incident", [])) + "\n"
    body += section_airnow(groups.get("airnow_aqi", [])) + "\n"
    body += section_quakes(groups.get("usgs_quake", [])) + "\n"
    body += section_news(groups) + "\n"
    body += section_netcheck(groups.get("net_check", [])) + "\n"
    body += "─" * 50 + "\n"
    body += "Poke/critical alerts were delivered in real time and are not repeated here.\n"

    return subject, body


# ---------------------------------------------------------------------------
# Send via SES
# ---------------------------------------------------------------------------

def send_ses(subject: str, body: str) -> bool:
    if not SES_SENDER or not SES_RECIPIENT:
        log.warning("SES_SENDER or SES_RECIPIENT not set — printing digest to stdout only")
        print(f"\nSubject: {subject}\n\n{body}")
        return False

    try:
        client = boto3.client("ses", region_name=AWS_REGION)
        client.send_email(
            Source=SES_SENDER,
            Destination={"ToAddresses": [SES_RECIPIENT]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {"Text": {"Data": body, "Charset": "UTF-8"}},
            },
        )
        log.info("Digest sent via SES to %s", SES_RECIPIENT)
        return True
    except Exception:
        log.exception("Failed to send digest via SES")
        return False


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run():
    init_db()

    now = time.time()
    last = get_last_digest_run()

    if last:
        period_start = last["period_end"]
        log.info("Resuming from last digest run at %s", _fmt_time(last["ran_at"]))
    else:
        period_start = now - DEFAULT_LOOKBACK_HOURS * 3600
        log.info("First run — covering last %d hours", DEFAULT_LOOKBACK_HOURS)

    period_end = now
    events = fetch_events(period_start, period_end)
    log.info("Found %d events in period", len(events))

    subject, body = build_email(period_start, period_end, events)
    send_ses(subject, body)
    record_digest_run(period_start, period_end, len(events))


if __name__ == "__main__":
    run()
