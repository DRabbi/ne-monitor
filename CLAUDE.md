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

**Built and working:**
- `pollers/quakes.py` — USGS earthquakes. Higher thresholds than LA service (M2.5 digest, M4.0 poke, M5.5 critical), 150mi radius, no cluster tracking.
- `pollers/nws.py` — NWS weather alerts for Massachusetts (`?area=MA`), filtered to Suffolk and Middlesex county UGC codes. Winter/nor'easter/flood/hurricane keywords get digest→poke bump.
- `pollers/airnow.py` — AQI for all 3 monitored zips. Fast delta (100+ pts/hr) = critical (Canadian wildfire smoke watch).
- `pollers/fire.py` — NIFC active fire incidents filtered to NE states. No evac zone poller (no NE equivalent of CalEMA feed exists).
- `pollers/flood.py` — USGS streamflow gauges (Assabet at Maynard/Charles at Waltham/Aberjona at Winchester) + NOAA CO-OPS Boston Harbor tidal gauge. Flood stages verified from NWS active alerts for Assabet (5.0ft confirmed Dec 2026). NOAA thresholds derived from NOAA datums API for station 8443970.
- `pollers/eversource.py` — **Working**: uses Eversource iFactor CDN API (confirmed via network inspection, not Kubra). Fetches `metadata.json` → `thematic_town/thematic_areas.json`. Matches by town ID prefix (`MA_BOSTON`, etc.) — no HAR capture needed.
- `pollers/ngrid.py` — Stub only. National Grid's outagemap.ma.nationalgridus.com is behind Cloudflare bot protection — simple HTTP requests get a challenge page. Needs browser automation (Playwright) to bypass.
- `pollers/netcheck.py` — Connectivity health check.
- `pollers/news.py` — Four sources: local news RSS (WBUR/Boston.com/7News), Google News, Reddit (r/boston, r/massachusetts, r/newengland), and Bluesky public search API.

**Degraded / stub:**
- `pollers/mema.py` — **Dead source**: mass.gov RSS feeds return 404 as of late 2026. Poller fails gracefully (logs and returns). Weather emergencies are covered by nws.py; local news by news.py. MEMA would add: boil water orders, governor emergency declarations, EOC activations — but there's no working programmatic source for these currently.

**Not yet built / deferred:**
1. **Hudson Light and Power outage** — Municipal utility at hudsonlp.com. No public API confirmed. Likely requires HTML scraping of their outage page; check hudsonlp.com for outage reporting options.
2. **National Grid** — Cloudflare bot protection blocks simple HTTP scraping on `outagemap.ma.nationalgridus.com`. Would need Playwright or similar to bypass.
3. **MBTA service alerts** — MBTA has a public API (`api-v3.mbta.com`) with service alerts. Free key required. Good addition for commuter context.
4. **Boston Public Health Commission** — BPHC issues health alerts. No confirmed RSS; check bphc.org.
5. **External watchdog** — Dead-man's-switch for the monitor itself (Healthchecks.io supported via `HEALTHCHECKS_URL` env var, just needs a check configured).

## Known things to verify before trusting unattended

- **Flood stage thresholds** in `config.py` — Assabet at Maynard (5.0ft flood) confirmed from NWS active Flood Warning Dec 2026. Charles at Waltham and Aberjona at Winchester stages are estimates; verify against:
  - NWS AHPS Boston: https://water.noaa.gov/ahps2/hydrograph.php?gage=MAYN3&wfo=BOX (Assabet at Maynard)
  - NWS AHPS: https://water.noaa.gov/ahps2/hydrograph.php?gage=WLTN3&wfo=BOX (Charles at Waltham)
- **NWS UGC codes** (`config.NWS_COUNTY_CODES`) — verified working (14 active MA alerts during testing Dec 2026). Check: https://www.weather.gov/gis/ZoneCounty if adding more zones.
- **AirNow API key** — reuse from la-disaster-monitor Pi environment, or get a fresh free key from https://docs.airnowapi.org/
- **AWS region** — `us-east-1`. Update IAM policy/SES verification if needed.
- **ntfy topics** — New topics: `ne-monitor-poke` and `ne-monitor-critical`. Subscribe in the ntfy app (unsubscribe from old `la-monitor-*` topics).
- **NOAA Boston Harbor flood stages** — derived from NOAA datums API for station 8443970: minor=+2.05ft, moderate=+2.93ft, major=+4.24ft above MHHW. These are NOS-published, not estimates.

## Cron jobs (Pi — user: rabbi)

Two daily jobs run against the running container. Add with `crontab -e`:

```
# NE Monitor — daily heartbeat + digest at 9:00 AM ET (13:00 UTC)
0 13 * * * docker exec ne-monitor python /app/heartbeat.py >> /home/rabbi/ne-monitor-heartbeat.log 2>&1
0 13 * * * docker exec ne-monitor python /app/digest.py >> /home/rabbi/ne-monitor-digest.log 2>&1
```

- **heartbeat.py** — sends a poke ntfy notification with the 24hr event count. If this stops arriving at 9am, the Pi or container is down.
- **digest.py** — sends a plain-text email via AWS SES to `SES_RECIPIENT` summarizing all logged events since the last run.

Both run at the same minute; they're fast enough that there's no conflict.

## ntfy subscriptions

Topics (on ntfy.sh cloud):
- `ne-monitor-poke` — immediate attention items (flood warnings, power outages, bad air quality, breaking local news)
- `ne-monitor-critical` — urgent/actionable (major flooding, hazardous AQI, M5.5+ quake, significant fire)

**iOS/Android ntfy app:**
1. Open ntfy app → tap **+** (Subscribe to topic)
2. Server: `https://ntfy.sh` (default)
3. Topic: `ne-monitor-poke` → Subscribe
4. Repeat for `ne-monitor-critical`
5. For critical: tap the topic → ⚙ Settings → set notification sound to something distinct

**Web:** ntfy.sh/ne-monitor-poke and ntfy.sh/ne-monitor-critical (browser push, no account needed)

Topics are unguessable enough for personal use but not secret — don't use them for sensitive content.

## Conventions

Same as LA service:
- Tiering logic is a pure `classify()` per poller — testable without real APIs or the DB.
- Dedup: key on source's natural event ID; re-notify only on material change.
- Secrets via environment variables only.
- Each poller is an independent thread started in `main.py`.
