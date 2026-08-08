"""Async data source clients: UM meteogram API and Open-Meteo."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx

from .config import (
    HTTP_TIMEOUT_S,
    MODELS,
    OPENMETEO_HOURLY,
    OPENMETEO_URL,
    UM_API_BASE,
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
        if r.status_code == 200 and "hourly" in r.json():
            return run
    raise RuntimeError(f"no available run found for {model}")


async def fetch_openmeteo(
    client: httpx.AsyncClient, spec: ModelSpec, points: list[tuple[float, float]]
) -> ModelForecast:
    now = datetime.now(UTC)
    run = await _om_latest_run(client, spec.source_model, now)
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


async def _um_latest_run(client: httpx.AsyncClient, model: str) -> int:
    r = await client.get(f"{UM_API_BASE}/meteorograms/available")
    r.raise_for_status()
    runs = r.json()[model]
    return max(runs)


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
        center=series[0],
        ring=list(series[1:]),
    )



# ------------------------------------------------------------ orchestration

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"


async def geocode(query: str, count: int = 6) -> list[tuple[float, float, str]]:
    """Place name → [(lat, lon, display name)] via Open-Meteo geocoding (no key)."""
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as client:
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


async def fetch_all(points: list[tuple[float, float]]) -> list[ModelForecast]:
    """Fetch every configured model; per-model failures degrade to an error block."""
    results: list[ModelForecast] = []
    async def guard(coro, specs: list[ModelSpec]) -> list[ModelForecast]:
        try:
            res = await coro
            return res if isinstance(res, list) else [res]
        except Exception as exc:
            log.warning("fetch failed for %s: %s", [s.key for s in specs], exc)
            msg = str(exc) or type(exc).__name__  # httpx timeout str() is empty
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
