from __future__ import annotations
"""
Daily heartbeat — run via cron to confirm the full monitoring stack is alive.

    0 13 * * * docker exec ne-monitor python /app/heartbeat.py

13:00 UTC = 9:00 AM ET — lands in the morning before the digest.

Sends a poke ntfy notification with a brief 24hr event count summary.
If this notification stops showing up at the expected time, something is wrong:
either the Pi is offline, Docker is down, or the container has crashed.

Also pings a Healthchecks.io URL if HEALTHCHECKS_URL is set in the environment —
this is a dead man's switch: if the ping stops arriving, Healthchecks.io emails you
even if the Pi can't send ntfy notifications. Sign up free at healthchecks.io.
"""
import logging
import os
import time
from datetime import datetime, timezone

import requests

from config import DB_PATH, NTFY_TOPIC_POKE, NTFY_URL
from store import get_conn, init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("heartbeat")

HEALTHCHECKS_URL = os.environ.get("HEALTHCHECKS_URL")

HEADERS_NTFY = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
}


def event_counts_last_24h() -> dict[str, int]:
    since = time.time() - 86400
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT source, COUNT(*) as n FROM event_log WHERE occurred_at >= ? GROUP BY source ORDER BY n DESC",
            (since,),
        ).fetchall()
    return {r["source"]: r["n"] for r in rows}


def send_heartbeat():
    init_db()
    counts = event_counts_last_24h()
    total = sum(counts.values())
    now_et = datetime.fromtimestamp(time.time(), tz=timezone.utc).astimezone()
    time_str = now_et.strftime("%-I:%M %p %Z")

    if counts:
        top = ", ".join(f"{src.replace('_', ' ')}: {n}" for src, n in list(counts.items())[:5])
        summary = f"{total} events logged in last 24h — {top}"
    else:
        summary = "No events logged in last 24h — check poller logs."

    title = "NE Monitor alive"
    message = f"{time_str} | {summary}"

    try:
        resp = requests.post(
            f"{NTFY_URL.rstrip('/')}/{NTFY_TOPIC_POKE}",
            data=message.encode("utf-8"),
            headers={**HEADERS_NTFY, "Title": title, "Priority": "min"},
            timeout=10,
        )
        resp.raise_for_status()
        log.info("Heartbeat sent: %s", message)
    except Exception:
        log.exception("Failed to send heartbeat ntfy notification")

    if HEALTHCHECKS_URL:
        try:
            requests.get(HEALTHCHECKS_URL, timeout=10)
            log.info("Healthchecks.io ping sent")
        except Exception:
            log.exception("Failed to ping Healthchecks.io")


if __name__ == "__main__":
    send_heartbeat()
