from __future__ import annotations
"""
Entry point. Starts all pollers as daemon threads.
"""
import logging
import threading

from config import (
    AIRNOW_POLL_INTERVAL_SECONDS,
    FIRE_POLL_INTERVAL_SECONDS,
    FLOOD_POLL_INTERVAL_SECONDS,
    MEMA_POLL_INTERVAL_SECONDS,
    NEWS_POLL_INTERVAL_SECONDS,
    NWS_POLL_INTERVAL_SECONDS,
    USGS_POLL_INTERVAL_SECONDS,
    UTILITY_POLL_INTERVAL_SECONDS,
)
from pollers import (
    airnow,
    eversource,
    fire,
    flood,
    mema,
    netcheck,
    news,
    ngrid,
    nws,
    quakes,
)
from store import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main():
    init_db()
    threads = [
        threading.Thread(target=quakes.run_forever,     args=(USGS_POLL_INTERVAL_SECONDS,), daemon=True, name="quakes"),
        threading.Thread(target=nws.run_forever,        args=(NWS_POLL_INTERVAL_SECONDS,),  daemon=True, name="nws"),
        threading.Thread(target=airnow.run_forever,     args=(AIRNOW_POLL_INTERVAL_SECONDS,), daemon=True, name="airnow"),
        threading.Thread(target=mema.run_forever,       args=(MEMA_POLL_INTERVAL_SECONDS,),  daemon=True, name="mema"),
        threading.Thread(target=fire.run_forever,       args=(FIRE_POLL_INTERVAL_SECONDS,),  daemon=True, name="fire"),
        threading.Thread(target=flood.run_forever,      args=(FLOOD_POLL_INTERVAL_SECONDS,), daemon=True, name="flood"),
        threading.Thread(target=eversource.run_forever, args=(UTILITY_POLL_INTERVAL_SECONDS,), daemon=True, name="eversource"),
        threading.Thread(target=ngrid.run_forever,      args=(UTILITY_POLL_INTERVAL_SECONDS,), daemon=True, name="ngrid"),
        threading.Thread(target=netcheck.run_forever,   daemon=True, name="netcheck"),
        threading.Thread(target=news.run_forever,       args=(NEWS_POLL_INTERVAL_SECONDS,),  daemon=True, name="news"),
        # Hudson Light and Power: no public API confirmed yet — see CLAUDE.md
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
