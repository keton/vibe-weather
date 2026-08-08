"""Static configuration: location, radius presets, model registry, endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field

# Most Północny (Most Marii Skłodowskiej-Curie), Warsaw — geocoded via OSM Nominatim.
DEFAULT_LAT = 52.3076
DEFAULT_LON = 20.9536
DEFAULT_NAME = "Most Północny, Warszawa"

RADIUS_PRESETS_KM = (20, 50, 100)
DEFAULT_RADIUS_KM = 20
RING_SAMPLES = 8  # points on the radius circle (N, NE, E, ...); center is added separately

DEFAULT_WINDOW_H = 12
WINDOW_CHOICES_H = (12, 24, 48)
HOURLY_SPAN_H = 48  # how many hours the per-model panels render

# Precipitation at or above this in a single hour counts as "rain".
RAIN_THRESHOLD_MM = 0.1

TZ_LOCAL = "Europe/Warsaw"


@dataclass(frozen=True)
class ModelSpec:
    key: str            # internal key
    title: str          # display name
    source: str         # data source id: "um" | "openmeteo"
    source_model: str   # model id passed to the source API
    resolution: str     # display string e.g. "4km"
    link: str           # browser deep link ({lat}/{lon} substituted)
    publish_lag_h: float  # fallback estimate: hours from ref until the run is served


def _windy(model: str) -> str:
    return "https://www.windy.com/{lat}/{lon}?{m},{lat},{lon},10".format(m=model, lat="{lat}", lon="{lon}")


MODELS: tuple[ModelSpec, ...] = (
    ModelSpec(
        key="um",
        title="UM · ICM",
        source="um",
        source_model="um4_60",
        resolution="4km",
        link="https://maps.meteo.pl/?zoom=9&lat={lat}&lng={lon}&model=0",
        publish_lag_h=3,  # no public timestamp source; UM 00Z meteograms appear ~02:30-03:00 UTC
    ),
    ModelSpec(
        key="ecmwf",
        title="ECMWF IFS",
        source="openmeteo",
        source_model="ecmwf_ifs",
        resolution="9km",
        link=_windy("ecmwf"),
        publish_lag_h=6,  # fallback; exact time comes from data.ecmwf.int Last-Modified
    ),
    ModelSpec(
        key="icon_eu",
        title="ICON-EU",
        source="openmeteo",
        source_model="icon_eu",
        resolution="6.5km",
        link=_windy("iconEu"),
        publish_lag_h=4,  # fallback; exact time comes from opendata.dwd.de listing
    ),
)

# UM meteogram JSON API (anonymous; used by https://www.meteo.pl/meteogramy).
UM_API_BASE = "https://devmgramapi.meteo.pl"

# Open-Meteo Single Runs API: same parameters as the forecast API, but with an
# explicit run= initialisation time — gives us the exact model run identity.
OPENMETEO_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
OPENMETEO_HOURLY = (
    "temperature_2m,precipitation,precipitation_probability,"
    "wind_speed_10m,wind_direction_10m,wind_gusts_10m"
)

HTTP_TIMEOUT_S = 30.0

# Persistent micro-cache for the (slow, flaky) UM available-runs endpoint.
import os as _os
from pathlib import Path as _Path

CACHE_FILE = str(
    _Path(_os.environ.get("XDG_CACHE_HOME", _Path.home() / ".cache")) / "vibe-weather" / "state.json"
)
UM_RUNS_TTL_S = 900  # revalidate at most every 15 min; runs change only 4x/day


@dataclass
class Settings:
    """Runtime-tunable settings (keybindings mutate these)."""

    lat: float = DEFAULT_LAT
    lon: float = DEFAULT_LON
    name: str = DEFAULT_NAME
    radius_km: int = DEFAULT_RADIUS_KM
    window_h: int = DEFAULT_WINDOW_H
    extra: dict = field(default_factory=dict)
