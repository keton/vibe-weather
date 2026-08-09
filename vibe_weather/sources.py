"""Async data source clients: UM meteogram API and Open-Meteo."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from .config import (
    CACHE_FILE,
    HTTP_TIMEOUT_S,
    MODELS,
    OPENMETEO_HOURLY,
    OPENMETEO_URL,
    UM_API_BASE,
    UM_RUNS_TTL_S,
    ModelSpec,
)
from .model import HourPoint, ModelForecast

log = logging.getLogger(__name__)

# Both ECMWF IFS and ICON-EU initialise at 00/06/12/18 UTC.
_OM_CYCLE_H = (0, 6, 12, 18)

# Variables a model does not carry in the Single Runs archive.
# precipitation_probability is ensemble-derived and not archived per run:
# ECMWF 400s the whole call, ICON-EU returns all-null. UM keeps its own
# pcpttlprob_point, so probability display is UM-only.
_OM_UNSUPPORTED: dict[str, frozenset[str]] = {
    "ecmwf_ifs": frozenset({"precipitation_probability"}),
    "icon_eu": frozenset({"precipitation_probability"}),
}

_DWD_ICON_EU_LISTING = "https://opendata.dwd.de/weather/nwp/icon-eu/grib/{cycle:02d}/t_2m/"
_DWD_LINE_RE = re.compile(
    r"single-level_(\d{10})_\d+_T_2M[^<]*</a>\s*(\d{2}-[A-Za-z]{3}-\d{4} \d{2}:\d{2})"
)
# last timestep of the IFS HRES open-data product; its Last-Modified ≈ run fully published.
# 00/12Z runs go to 360h, 06/18Z only to 144h.
_ECMWF_LAST_STEP = "https://data.ecmwf.int/forecasts/{d:%Y%m%d}/{h}z/ifs/0p25/oper/{d:%Y%m%d%H}0000-{step}-oper-tf.bufr"


async def _icon_eu_published(client: httpx.AsyncClient, run: datetime) -> datetime:
    """Exact publish time from DWD's open-data server listing (newest file of the run)."""
    r = await client.get(_DWD_ICON_EU_LISTING.format(cycle=run.hour))
    r.raise_for_status()
    stamps = [
        datetime.strptime(ts, "%d-%b-%Y %H:%M").replace(tzinfo=UTC)
        for run_id, ts in _DWD_LINE_RE.findall(r.text)
        if run_id == run.strftime("%Y%m%d%H")
    ]
    if not stamps:
        raise RuntimeError("run not found in DWD listing")
    return max(stamps)


async def _ecmwf_published(client: httpx.AsyncClient, run: datetime) -> datetime:
    """Exact publish time: Last-Modified of the final-step file on ECMWF open data."""
    step = "360h" if run.hour in (0, 12) else "144h"
    r = await client.head(_ECMWF_LAST_STEP.format(d=run, h=f"{run.hour:02d}", step=step))
    r.raise_for_status()
    return parsedate_to_datetime(r.headers["last-modified"])


async def _om_published(client: httpx.AsyncClient, model: str, run: datetime) -> datetime | None:
    """Best-effort exact publish time; None → caller falls back to a lag estimate."""
    try:
        if model == "icon_eu":
            return await _with_retry(lambda: _icon_eu_published(client, run))
        if model == "ecmwf_ifs":
            return await _with_retry(lambda: _ecmwf_published(client, run))
    except Exception as exc:
        log.warning("publish-time probe failed for %s: %s", model, exc)
    return None


async def _om_latest_run(client: httpx.AsyncClient, model: str, now: datetime) -> datetime:
    """Probe 6-hourly cycles backwards until one returns data — the exact latest run."""
    latest = now.replace(minute=0, second=0, microsecond=0)
    latest = latest.replace(hour=(latest.hour // 6) * 6)
    for back in range(0, 8):  # walk back up to 2 days
        run = latest - timedelta(hours=6 * back)
        r = await client.get(
            OPENMETEO_URL,
            params={
                "latitude": 52.0,
                "longitude": 21.0,
                "hourly": "temperature_2m",
                "models": model,
                "run": run.strftime("%Y-%m-%dT%H:%M"),
                "forecast_days": 1,
            },
        )
        if r.status_code == 200:
            hourly = r.json().get("hourly", {})
            temps = hourly.get("temperature_2m", [])
            # a run mid-ingestion returns the hourly shell with all-null values —
            # only accept runs that actually carry data
            if any(v is not None for v in temps):
                return run
    raise RuntimeError(f"no available run found for {model}")


async def fetch_openmeteo(
    client: httpx.AsyncClient, spec: ModelSpec, points: list[tuple[float, float]]
) -> ModelForecast:
    now = datetime.now(UTC)
    run = await _om_latest_run(client, spec.source_model, now)
    published = await _om_published(client, spec.source_model, run)
    hourly = ",".join(
        v for v in OPENMETEO_HOURLY.split(",") if v not in _OM_UNSUPPORTED.get(spec.source_model, ())
    )
    params = {
        "latitude": ",".join(f"{la:.4f}" for la, _ in points),
        "longitude": ",".join(f"{lo:.4f}" for _, lo in points),
        "hourly": hourly,
        "models": spec.source_model,
        "run": run.strftime("%Y-%m-%dT%H:%M"),
        "wind_speed_unit": "kmh",
        "timezone": "UTC",
        "forecast_days": 4,
    }
    r = await client.get(OPENMETEO_URL, params=params)
    r.raise_for_status()
    payload = r.json()
    locations = payload if isinstance(payload, list) else [payload]

    per_point: list[list[HourPoint]] = []
    for loc in locations:
        h = loc["hourly"]
        times = h["time"]

        def col(name: str) -> list:
            return h.get(name, [None] * len(times))

        temp, precip = col("temperature_2m"), col("precipitation")
        prob, wind, wdir, gust = (
            col("precipitation_probability"),
            col("wind_speed_10m"),
            col("wind_direction_10m"),
            col("wind_gusts_10m"),
        )
        per_point.append(
            [
                HourPoint(
                    t=datetime.fromisoformat(times[i]).replace(tzinfo=UTC),
                    temp_c=temp[i],
                    precip_mm=precip[i],
                    precip_prob=prob[i],
                    wind_kmh=wind[i],
                    wind_dir_deg=wdir[i],
                    gust_kmh=gust[i],
                )
                for i in range(len(times))
            ]
        )
    return ModelForecast(
        spec=spec,
        run_utc=run,
        run_estimated=False,
        fetched_at=now,
        updated_utc=published or run + timedelta(hours=spec.publish_lag_h),
        updated_estimated=published is None,
        center=per_point[0],
        ring=per_point[1:],
    )


async def _with_retry(coro_factory, attempts: int = 2, backoff_s: float = 1.0):
    """Retry transient HTTP failures (the UM dev API occasionally stalls)."""
    for attempt in range(attempts):
        try:
            return await coro_factory()
        except (httpx.HTTPError, httpx.TimeoutException):
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(backoff_s * (attempt + 1))


# ---------------------------------------------------------------- UM (ICM)


def _load_cache() -> dict:
    try:
        return json.loads(Path(CACHE_FILE).read_text())
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    try:
        Path(CACHE_FILE).parent.mkdir(parents=True, exist_ok=True)
        Path(CACHE_FILE).write_text(json.dumps(cache))
    except Exception:
        log.warning("cache write failed", exc_info=True)


async def _um_latest_run(client: httpx.AsyncClient, model: str) -> int:
    """Latest UM run epoch. The /available endpoint is intermittently slow
    (observed 10-30s), so results are cached on disk and stale cache is
    preferred over a hang."""
    cache = _load_cache()
    entry = cache.get(f"um_runs_{model}", {})
    runs = entry.get("runs", [])
    age = datetime.now(UTC).timestamp() - entry.get("fetched", 0)
    if runs and age < UM_RUNS_TTL_S:
        return max(runs)
    try:
        r = await client.get(f"{UM_API_BASE}/meteorograms/available", timeout=45.0)
        r.raise_for_status()
        runs = r.json()[model]
        cache[f"um_runs_{model}"] = {"runs": runs, "fetched": datetime.now(UTC).timestamp()}
        _save_cache(cache)
        return max(runs)
    except Exception:
        if runs:  # stale beats nothing
            log.warning("UM run list refresh failed; using cache (%ds old)", int(age))
            return max(runs)
        raise


async def _um_point(client: httpx.AsyncClient, model: str, run_epoch: int, lat: float, lon: float) -> list[HourPoint]:
    r = await client.post(
        f"{UM_API_BASE}/meteorograms/{model}",
        json={"date": run_epoch, "point": {"lat": lat, "lon": lon}},
    )
    r.raise_for_status()
    data = r.json()["data"]
    temp = data["airtmp_point"]
    t0 = int(temp["first_timestamp"])  # API sometimes returns these as strings
    step = int(temp["interval"])
    n = len(temp["data"])

    def col(field: str, scale: float = 1.0) -> list[float | None]:
        f = data.get(field)
        if not f:
            return [None] * n
        return [None if v is None else v * scale for v in f["data"][:n]]

    precip = col("pcpttl_aver")            # kg/m2 == mm
    prob = col("pcpttlprob_point")
    wind = col("wind10_sd_true_prev_point", 3.6)
    wdir = col("wind10_dr_deg_true_prev_point")
    gust = col("wind_gust_max", 3.6)
    temps = col("airtmp_point")

    return [
        HourPoint(
            t=datetime.fromtimestamp(t0 + i * step, UTC),
            temp_c=temps[i],
            precip_mm=precip[i],
            precip_prob=prob[i],
            wind_kmh=wind[i],
            wind_dir_deg=wdir[i],
            gust_kmh=gust[i],
        )
        for i in range(n)
    ]


async def fetch_um(client: httpx.AsyncClient, spec: ModelSpec, points: list[tuple[float, float]]) -> ModelForecast:
    run_epoch = await _with_retry(lambda: _um_latest_run(client, spec.source_model))
    series = await asyncio.gather(
        *(_with_retry(lambda la=la, lo=lo: _um_point(client, spec.source_model, run_epoch, la, lo)) for la, lo in points)
    )
    return ModelForecast(
        spec=spec,
        run_utc=datetime.fromtimestamp(run_epoch, UTC),
        run_estimated=False,
        fetched_at=datetime.now(UTC),
        # ICM exposes no publish timestamp; ref + typical lag, marked estimated
        updated_utc=datetime.fromtimestamp(run_epoch, UTC) + timedelta(hours=spec.publish_lag_h),
        updated_estimated=True,
        center=series[0],
        ring=list(series[1:]),
    )



# ------------------------------------------------------------ orchestration

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

_UA = {"User-Agent": "vibe-weather/0.1 (personal TUI tool)"}


def _nominatim_label(x: dict) -> str:
    """Human label from structured address, e.g. 'Światowida, Białołęka, Warszawa, Polska'.

    Context fields (district → place → municipality → county → state) are added
    only when they differ from the result's own name, capped at two — that's what
    keeps 'Pruszków' the city and 'Pruszków' the villages apart.
    """
    addr = x.get("address") or {}
    parts = [p.strip() for p in x["display_name"].split(",")]
    main = addr.get("road") or addr.get("pedestrian") or addr.get("hamlet") or parts[0]
    contexts = [
        addr.get("city_district")
        or addr.get("suburb")
        or addr.get("quarter")
        or addr.get("neighbourhood")
        or addr.get("borough"),
        addr.get("city") or addr.get("town") or addr.get("village"),
        addr.get("municipality"),
        addr.get("county"),
        addr.get("state"),
    ]
    seq: list[str] = [main]
    for ctx in contexts:
        if ctx and ctx != main and ctx not in seq:
            seq.append(ctx)
        if len(seq) == 3:  # main + at most two context parts
            break
    country = addr.get("country") or (parts[-1] if parts else "")
    if country and country not in seq:
        seq.append(country)
    return ", ".join(seq)


async def _geocode_nominatim(client: httpx.AsyncClient, query: str, count: int) -> list[tuple[float, float, str]]:
    """OSM Nominatim: cities AND districts/suburbs/addresses (GeoNames lacks those)."""
    r = await client.get(
        NOMINATIM_URL, params={"q": query, "format": "json", "limit": count, "addressdetails": 1}
    )
    r.raise_for_status()
    out: list[tuple[float, float, str]] = []
    for x in r.json():
        label = _nominatim_label(x)
        if all(label != existing for _, _, existing in out):  # e.g. town + gmina boundary duplicates
            out.append((float(x["lat"]), float(x["lon"]), label))
    return out


async def _geocode_openmeteo(client: httpx.AsyncClient, query: str, count: int) -> list[tuple[float, float, str]]:
    r = await client.get(
        GEOCODING_URL,
        params={"name": query, "count": count, "language": "pl", "format": "json"},
    )
    r.raise_for_status()
    out = []
    for x in r.json().get("results", []):
        parts = [x["name"], x.get("admin1"), x.get("country")]
        label = ", ".join(p for p in parts if p)
        out.append((float(x["latitude"]), float(x["longitude"]), label))
    return out


async def geocode(query: str, count: int = 6) -> list[tuple[float, float, str]]:
    """Place name → [(lat, lon, display name)]. Nominatim primary (covers
    districts like Białołęka), Open-Meteo/GeoNames as fallback provider."""
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, headers=_UA) as client:
        try:
            results = await _geocode_nominatim(client, query, count)
        except Exception:
            log.warning("nominatim failed, falling back to open-meteo", exc_info=True)
            results = []
        if results:
            return results
        return await _geocode_openmeteo(client, query, count)


async def fetch_all(points: list[tuple[float, float]]) -> list[ModelForecast]:
    """Fetch every configured model; per-model failures degrade to an error block."""
    results: list[ModelForecast] = []
    async def guard(coro, specs: list[ModelSpec]) -> list[ModelForecast]:
        try:
            res = await coro
            return res if isinstance(res, list) else [res]
        except Exception as exc:
            msg = str(exc) or type(exc).__name__  # httpx timeout str() is empty
            log.warning("fetch failed for %s: %s", [s.key for s in specs], msg)
            return [ModelForecast(s, None, False, datetime.now(UTC), error=msg) for s in specs]

    async with httpx.AsyncClient(
        timeout=HTTP_TIMEOUT_S, headers={"User-Agent": "vibe-weather/0.1 (personal tool)"}
    ) as client:
        tasks = []
        for s in MODELS:
            if s.source == "um":
                tasks.append(guard(fetch_um(client, s, points), [s]))
            elif s.source == "openmeteo":
                tasks.append(guard(fetch_openmeteo(client, s, points), [s]))
        for chunk in await asyncio.gather(*tasks):
            results.extend(chunk)
    # restore registry order
    order = {s.key: i for i, s in enumerate(MODELS)}
    results.sort(key=lambda f: order[f.spec.key])
    return results
