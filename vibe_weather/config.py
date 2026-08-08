"""Static configuration: location, radius presets, model registry, endpoints."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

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


def _xdg(env_var: str, fallback: Path, *parts: str) -> Path:
    base = Path(os.environ.get(env_var, fallback))
    return base.joinpath("vibe-weather", *parts)


# Persistent micro-cache for the (slow, flaky) UM available-runs endpoint.
CACHE_FILE = str(_xdg("XDG_CACHE_HOME", Path.home() / ".cache", "state.json"))
UM_RUNS_TTL_S = 900  # revalidate at most every 15 min; runs change only 4x/day


@dataclass
class Settings:
    """Runtime-tunable settings (keybindings mutate these)."""

    lat: float = DEFAULT_LAT
    lon: float = DEFAULT_LON
    name: str = DEFAULT_NAME
    radius_km: int = DEFAULT_RADIUS_KM
    window_h: int = DEFAULT_WINDOW_H


def _config_file() -> Path:
    return _xdg("XDG_CONFIG_HOME", Path.home() / ".config", "config.json")


def load_settings() -> Settings:
    """Defaults overlaid with the persisted config file (missing/invalid → defaults)."""
    s = Settings()
    try:
        data = json.loads(_config_file().read_text())
    except FileNotFoundError:
        return s
    except Exception:
        log.warning("config unreadable, using defaults", exc_info=True)
        return s
    try:
        s.lat = float(data["lat"])
        s.lon = float(data["lon"])
        s.name = str(data.get("name") or DEFAULT_NAME)
        radius = int(data["radius_km"])
        if 1 <= radius <= 500:
            s.radius_km = radius
        window = int(data["window_h"])
        if window in WINDOW_CHOICES_H:
            s.window_h = window
    except (KeyError, TypeError, ValueError):
        log.warning("config has invalid fields, using them partially", exc_info=True)
    return s


def save_settings(s: Settings) -> None:
    path = _config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "lat": s.lat,
                "lon": s.lon,
                "name": s.name,
                "radius_km": s.radius_km,
                "window_h": s.window_h,
            },
            indent=2,
        )
    )
