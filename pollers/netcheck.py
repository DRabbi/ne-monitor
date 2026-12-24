from __future__ import annotations
"""
Network connectivity health checker.

Periodically pings a set of known-reliable external endpoints. If all fail
consistently, the Pi's internet connection is likely down — which means other
pollers are silently failing too. Logs the anomaly so the digest can report
"monitoring detected outage window 2–4pm" for context when other data is sparse.

Also sends a poke if the outage persists long enough to be actionable.

Tiering:
  poke   — connectivity lost for >= NETCHECK_FAIL_THRESHOLD consecutive checks.
  digest — logged for every anomaly window for digest context.

Recovery is also logged so the digest can report the outage window duration.
"""
import logging
import sys
import time

import requests

sys.path.append("..")
from config import NETCHECK_FAIL_THRESHOLD, NETCHECK_POLL_INTERVAL_SECONDS
from notify import notify
from store import log_event

log = logging.getLogger(__name__)

CHECK_TARGETS = [
    "https://1.1.1.1",
    "https://8.8.8.8",
    "https://www.google.com",
]

HEADERS = {
    "User-Agent": "(ne-monitor, personal use, contact: djrabin@gmail.com)",
}

_consecutive_failures = 0
_outage_start: float | None = None
_poke_sent = False


def _check_connectivity() -> bool:
    for url in CHECK_TARGETS:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=5, allow_redirects=False)
            if resp.status_code < 500:
                return True
        except Exception:
            pass
    return False


def poll_once():
    global _consecutive_failures, _outage_start, _poke_sent

    reachable = _check_connectivity()

    if reachable:
        if _outage_start is not None:
            duration_min = (time.time() - _outage_start) / 60
            log.info("Network restored after %.0f min outage", duration_min)
            log_event(
                source="net_check",
                event_id=f"recovery:{int(_outage_start)}",
                tier="digest",
                title=f"Network connectivity restored (outage ~{duration_min:.0f} min)",
                summary=(
                    f"Monitoring service lost internet connectivity for approximately "
                    f"{duration_min:.0f} minutes. Other pollers may have gaps in this window."
                ),
                url=None,
                lat=None,
                lon=None,
                magnitude=None,
                occurred_at=time.time(),
            )
        _consecutive_failures = 0
        _outage_start = None
        _poke_sent = False
        return

    _consecutive_failures += 1
    log.warning("Network check failed (consecutive failures: %d)", _consecutive_failures)

    if _outage_start is None:
        _outage_start = time.time()

    if _consecutive_failures >= NETCHECK_FAIL_THRESHOLD and not _poke_sent:
        outage_min = (time.time() - _outage_start) / 60
        log_event(
            source="net_check",
            event_id=f"outage:{int(_outage_start)}",
            tier="poke",
            title=f"Network connectivity lost ({outage_min:.0f}+ min)",
            summary=(
                "Monitoring service cannot reach external endpoints. "
                "Other pollers are likely failing silently."
            ),
            url=None,
            lat=None,
            lon=None,
            magnitude=None,
            occurred_at=_outage_start,
        )
        notify(
            "poke",
            "Network Outage Detected",
            f"NE monitor lost internet for {outage_min:.0f}+ min. Pollers are dark.",
        )
        _poke_sent = True


def run_forever(poll_interval_seconds: int = NETCHECK_POLL_INTERVAL_SECONDS):
    log.info("Starting network health checker, interval=%ss", poll_interval_seconds)
    while True:
        poll_once()
        time.sleep(poll_interval_seconds)
