# Project context for Claude Code

## What this is

A self-hosted monitoring/alerting service for weather, flooding, seismic, air
quality, utility, and civil-unrest-adjacent events across three monitored locations
in eastern Massachusetts:
  - East Boston (02128) — coastal neighborhood, Eversource territory
  - Emerson College Boston (02116) — Back Bay/Theater District
  - Hudson, MA (01749) — MetroWest, served by Hudson Light and Power

Alerts go to the user (djrabin@gmail.com). Runs on the existing Raspberry Pi
Docker stack alongside the ntfy service and weather station project.

This project was adapted from the companion `la-disaster-monitor` service
(which was monitoring Emerson's LA campus and is now paused).

## Delivery tiers

| Tier | Meaning | Delivery |
|---|---|---|
| `digest` | Below alert-worthy; trend context | Daily email via AWS SES at 9am ET |
| `poke` | Worth immediate attention, not urgent | ntfy push only |
| `critical` | Urgent, actionable now | ntfy push + SMS via AWS SNS |

## Architecture

Each source has its own module under `pollers/`, with `poll_once()` and
`run_forever(interval)`. Tiering logic is a pure `classify()` function separate
from polling/notification side effects (testable without hitting real APIs).

Multi-location: `config.LOCATIONS` is a list of dicts with name/lat/lon/zip/utility.
Pollers that need nearest-location distance call `quakes.nearest_location(lat, lon)`.

## Sources and status

**Built:**
- `pollers/quakes.py` — USGS earthquakes. Higher thresholds than LA service (M2.5 digest, M4.0 poke, M5.5 critical), 150mi radius, no cluster tracking.
- `pollers/nws.py` — NWS weather alerts for Massachusetts (`?area=MA`), filtered to Suffolk and Middlesex county UGC codes. Winter/nor'easter/flood/hurricane keywords get digest→poke bump.
- `pollers/airnow.py` — AQI for all 3 monitored zips. Fast delta (100+ pts/hr) = critical (Canadian wildfire smoke watch).
- `pollers/mema.py` — MEMA news/bulletins RSS. Replaces Cal OES from the LA service.
- `pollers/fire.py` — NIFC active fire incidents filtered to NE states. No evac zone poller (no NE equivalent of CalEMA feed exists).
- `pollers/flood.py` — USGS streamflow gauges (Assabet/Charles/Mystic) + NOAA CO-OPS Boston Harbor tidal gauge.
- `pollers/eversource.py` — Eversource outage map. **API endpoint not yet confirmed** — needs HAR capture (see TODO in file). Currently a no-op stub.
- `pollers/ngrid.py` — National Grid outage map. **Same status as Eversource** — stub pending endpoint research.
- `pollers/netcheck.py` — Connectivity health check.
- `pollers/news.py` — Four sources: local news RSS (WBUR/Boston.com/7News), Google News, Reddit (r/boston, r/massachusetts, r/newengland), and Bluesky public search API (new vs LA service).

**Not yet built / deferred:**
1. **Hudson Light and Power outage** — Municipal utility at hudsonlp.com. No public API confirmed. Likely requires HTML scraping of their outage page; check hudsonlp.com for outage reporting options.
2. **Eversource/National Grid API** — Need to do HAR capture on their outage map sites to find the actual JSON endpoints. Both are likely Kubra-based (`kubra.io` or `ets.kubra.io`).
3. **MBTA service alerts** — MBTA has a public API (`api-v3.mbta.com`) with service alerts. Free key required. Good addition for commuter context.
4. **Boston Public Health Commission** — BPHC issues health alerts. No confirmed RSS; check bphc.org.
5. **External watchdog** — Dead-man's-switch for the monitor itself (Healthchecks.io supported via `HEALTHCHECKS_URL` env var, just needs a check configured).

## Known things to verify before trusting unattended

- **Flood stage thresholds** in `config.py` are approximations. Verify against:
  - USGS WaterWatch: https://waterwatch.usgs.gov/?id=ww_flood
  - NWS AHPS Boston: https://water.noaa.gov/ahps2/hydrograph.php?gage=MAYN3&wfo=box (Assabet at Maynard)
  - NWS AHPS: https://water.noaa.gov/ahps2/hydrograph.php?gage=WALT3&wfo=box (Charles at Waltham)
- **MEMA RSS URL** (`config.MEMA_FEED_URL`) — verify it returns actual RSS. If mass.gov changed their URL structure, check the MEMA news page source for the correct feed link.
- **NWS UGC codes** (`config.NWS_COUNTY_CODES`) — verify these match the zones NWS actually uses for the monitored areas. Check: https://www.weather.gov/gis/ZoneCounty
- **AirNow API key** — needs a free key from https://docs.airnowapi.org/ (same as LA service, but get a fresh one if the old key was LA-specific).
- **AWS region** — changed to `us-east-1` (more appropriate for NE). Update the IAM policy/SES verification if needed.
- **ntfy topics** — New topics: `ne-monitor-poke` and `ne-monitor-critical`. Subscribe in the ntfy app to these (and unsubscribe from the old `la-monitor-*` topics).
- **NOAA Boston Harbor flood stages** — `FLOOD_NOAA_*_ABOVE_MHHW` values are approximations. Verify against NOAA published thresholds: https://tidesandcurrents.noaa.gov/stationhome.html?id=8443970

## Conventions

Same as LA service:
- Tiering logic is a pure `classify()` per poller — testable without real APIs or the DB.
- Dedup: key on source's natural event ID; re-notify only on material change.
- Secrets via environment variables only.
- Each poller is an independent thread started in `main.py`.
