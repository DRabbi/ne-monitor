"""
Shared configuration for the New England monitoring service.
Values pulled from environment variables where secrets/deployment-specific,
hardcoded where they're just tuning parameters you'll want to tweak in code review.
"""
import os

# ---- Monitored locations ----
# Each entry is a dict of name, lat, lon, zip (used for AirNow/NWS), and
# the primary utility serving that address. Distance calculations throughout
# use the nearest location as the reference point.
LOCATIONS = [
    {
        "name": "East Boston",
        "lat": 42.3736,
        "lon": -71.0379,
        "zip": "02128",
        "utility": "eversource",
    },
    {
        "name": "Emerson College Boston",
        "lat": 42.3519,
        "lon": -71.0652,
        "zip": "02116",
        "utility": "eversource",
    },
    {
        "name": "Hudson MA",
        "lat": 42.3917,
        "lon": -71.5661,
        "zip": "01749",
        "utility": "hlp",        # Hudson Light and Power (municipal)
    },
]

# ---- NWS query area ----
# NWS alerts are queried at the state level and filtered by county UGC code.
# Suffolk County = Boston / East Boston. Middlesex County = Hudson / surroundings.
NWS_ALERT_AREA = "MA"
# UGC codes for our counties of interest; alerts covering these get surfaced.
# MAZ = zone codes; MAC = county codes. Full list: https://www.weather.gov/gis/ZoneCounty
NWS_COUNTY_CODES = {
    "MAZ015",  # Suffolk County (Boston, East Boston)
    "MAZ011",  # Eastern Middlesex (Cambridge, Medford, Somerville area)
    "MAZ013",  # Central Middlesex / MetroWest (Hudson, Marlborough, etc.)
    "MAC017",  # Middlesex County (county-level alerts)
    "MAC025",  # Suffolk County (county-level alerts)
}

# ---- Earthquake thresholds ----
# Thresholds are higher than the LA service — NE is seismically quieter, so
# only genuinely notable quakes are worth surfacing. No cluster tracking since
# the baseline is effectively zero (a cluster IS the signal in NE).
QUAKE_RADIUS_MILES = 150         # larger radius — NE quakes less frequent but felt more broadly
QUAKE_DIGEST_MIN_MAG = 2.5       # log for digest (felt by some people)
QUAKE_POKE_MIN_MAG = 4.0         # fallback when MMI not yet available
QUAKE_POKE_MIN_MAG_FAR = 4.5     # fallback for events in the outer radius
QUAKE_CRITICAL_MIN_MAG = 5.5     # always critical regardless of MMI
QUAKE_POKE_MIN_MMI = 3           # roughly Modified Mercalli III — perceptible indoors
QUAKE_CRITICAL_MIN_MMI = 6       # roughly Modified Mercalli VI — strong shaking

# ---- Notification config (secrets via env) ----
NTFY_URL = os.environ.get("NTFY_URL", "http://ntfy:80")
NTFY_TOPIC_POKE = os.environ.get("NTFY_TOPIC_POKE", "ne-monitor-poke")
NTFY_TOPIC_CRITICAL = os.environ.get("NTFY_TOPIC_CRITICAL", "ne-monitor-critical")

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
SNS_CRITICAL_PHONE_NUMBER = os.environ.get("SNS_CRITICAL_PHONE_NUMBER")
SES_SENDER = os.environ.get("SES_SENDER")
SES_RECIPIENT = os.environ.get("SES_RECIPIENT")

# ---- Eversource outage ----
# Serves East Boston and Emerson College Boston. Outage centroid within
# location radius = directly relevant (poke). Within area radius = context (digest).
EVERSOURCE_LOCATION_RADIUS_MILES = 1.5
EVERSOURCE_AREA_RADIUS_MILES = 5.0
EVERSOURCE_POKE_MIN_CUSTOMERS = 200   # lower than LADWP — NE outages are smaller scale

# ---- National Grid outage ----
# Serves MetroWest and central MA (overlaps with Eversource in some areas).
NGRID_LOCATION_RADIUS_MILES = 1.5
NGRID_AREA_RADIUS_MILES = 5.0
NGRID_POKE_MIN_CUSTOMERS = 200

# ---- Hudson Light and Power ----
# Municipal utility serving only Hudson, MA. No public outage API confirmed.
# A simple webpage scraper is used if available; otherwise this poller is a stub.
HLP_LOCATION_RADIUS_MILES = 2.0  # HLP serves a small area, tight radius

# ---- Fire / wildfire ----
# NE wildfires are smaller scale — lower acreage thresholds than the LA service.
# No evac zone API covers NE, so we monitor NIFC fire incidents only.
FIRE_NE_STATES = ("US-MA", "US-NH", "US-VT", "US-ME", "US-CT", "US-RI", "US-NY", "US-NJ")
FIRE_EVAC_LOCATION_RADIUS_MILES = 10.0
FIRE_POKE_MIN_ACRES = 50         # much lower than LA; 50-acre NE fire is significant
FIRE_CRITICAL_MIN_ACRES = 500    # 500-acre NE fire is a major incident
FIRE_POLL_INTERVAL_SECONDS = 600

# ---- Flooding ----
# USGS streamflow gauge site numbers for rivers near our monitored locations.
# Flood stages (in feet) sourced from USGS WaterWatch / NWS AHPS — verify these
# against current NWS published stages before trusting unattended.
#
# Stage tiers:
#   action  → poke (river rising, potential impact)
#   flood   → poke (flood stage reached)
#   major   → critical (major flooding in progress)
#
# If action_stage is None for a gauge, we skip action-stage alerting for it.
FLOOD_GAUGES = [
    {
        "site_no": "01097300",
        "name": "Assabet River at Hudson",
        "near_location": "Hudson MA",
        "action_stage": 10.0,   # TODO: verify against NWS AHPS — https://water.noaa.gov/ahps2/hydrograph.php?gage=HUDN3&wfo=box
        "flood_stage": 12.0,
        "major_stage": 15.0,
    },
    {
        "site_no": "01097000",
        "name": "Assabet River at Maynard",
        "near_location": "Hudson MA",
        "action_stage": 11.0,   # TODO: verify — https://water.noaa.gov/ahps2/hydrograph.php?gage=MAYN3&wfo=box
        "flood_stage": 13.5,
        "major_stage": 16.0,
    },
    {
        "site_no": "01104500",
        "name": "Charles River at Waltham",
        "near_location": "Boston",
        "action_stage": 9.0,    # TODO: verify — https://water.noaa.gov/ahps2/hydrograph.php?gage=WALT3&wfo=box
        "flood_stage": 11.0,
        "major_stage": 14.0,
    },
    {
        "site_no": "01102500",
        "name": "Mystic River at Medford",
        "near_location": "East Boston",
        "action_stage": 6.0,    # TODO: verify — https://water.noaa.gov/ahps2/hydrograph.php?gage=MEDF3&wfo=box
        "flood_stage": 8.0,
        "major_stage": 10.0,
    },
]

# NOAA CO-OPS Boston Harbor tidal gauge (station 8443970) — coastal flooding
# relevant to East Boston. Stage values in feet above MHHW (mean higher high water).
# A positive reading means water is above MHHW; flood impact starts around +1.5–2.0ft.
FLOOD_NOAA_BOSTON_STATION = "8443970"
FLOOD_NOAA_ACTION_ABOVE_MHHW = 1.5    # TODO: verify against NOAA published thresholds
FLOOD_NOAA_FLOOD_ABOVE_MHHW = 2.5
FLOOD_NOAA_MAJOR_ABOVE_MHHW = 4.0

FLOOD_POLL_INTERVAL_SECONDS = 900   # 15 min; river gauges update every 15 min

# ---- MEMA ----
# Massachusetts Emergency Management Agency news/bulletins RSS.
# TODO: Verify this URL — mass.gov RSS URL structure may change.
MEMA_FEED_URL = "https://www.mass.gov/rss/news?tid[]=606"
# tid=606 is MEMA's organization ID in the mass.gov CMS.
# If this URL stops working, check the MEMA news page source for the RSS link:
#   https://www.mass.gov/orgs/massachusetts-emergency-management-agency
MEMA_POLL_INTERVAL_SECONDS = 600

# ---- Network health check ----
NETCHECK_POLL_INTERVAL_SECONDS = 300
NETCHECK_FAIL_THRESHOLD = 3

# ---- News / social signals ----
NEWS_POLL_INTERVAL_SECONDS = 600

# ---- Polling intervals ----
USGS_FEED_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson"
USGS_POLL_INTERVAL_SECONDS = 120   # slightly longer than LA; NE quakes less frequent
NWS_POLL_INTERVAL_SECONDS = 300
AIRNOW_POLL_INTERVAL_SECONDS = 3600
UTILITY_POLL_INTERVAL_SECONDS = 300  # 5 min for outage maps

# ---- State ----
DB_PATH = os.environ.get("DB_PATH", "/data/monitor.db")
