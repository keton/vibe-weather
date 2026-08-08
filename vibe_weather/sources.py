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

# Scheduled analysis cycles (UTC hour) and rough availability lag for Open-Meteo models.
# Open-Meteo exposes no run timestamp in the forecast response, so we estimate.
_RUN_SCHEDULES: dict[str, tuple[tuple[int, ...], int]] = {
    "ecmwf_ifs025": ((0, 6, 12, 18), 6),  # IFS open data, ingested ~6h after cycle
    "icon_eu": ((0, 6, 12, 18), 3),       # ICON-EU, ingested ~3h after cycle
}


def _estimated_run(model: str, now: datetime) -> datetime | None:
    sched = _RUN_SCHEDULES.get(model)
    if not sched:
        return None
    cycles, lag_h = sched
    best: datetime | None = None
    for h in cycles:
        run = now.replace(hour=h, minute=0, second=0, microsecond=0)
        if run + timedelta(hours=lag_h) <= now:
            if best is None or run > best:
                best = run
    if best is None:  # early morning: take yesterday's last cycle
        best = (now - timedelta(days=1)).replace(hour=cycles[-1], minute=0, second=0, microsecond=0)
    return best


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
    run_epoch = await _um_latest_run(client, spec.source_model)
    series = await asyncio.gather(*(_um_point(client, spec.source_model, run_epoch, la, lo) for la, lo in points))
    return ModelForecast(
        spec=spec,
        run_utc=datetime.fromtimestamp(run_epoch, UTC),
        run_estimated=False,
        fetched_at=datetime.now(UTC),
        center=series[0],
        ring=list(series[1:]),
    )


# ------------------------------------------------------------ Open-Meteo


async def fetch_openmeteo(
    client: httpx.AsyncClient, specs: list[ModelSpec], points: list[tuple[float, float]]
) -> list[ModelForecast]:
    params = {
        "latitude": ",".join(f"{la:.4f}" for la, _ in points),
        "longitude": ",".join(f"{lo:.4f}" for _, lo in points),
        "hourly": OPENMETEO_HOURLY,
        "models": ",".join(s.source_model for s in specs),
        "wind_speed_unit": "kmh",
        "timezone": "UTC",
        "forecast_days": 4,
    }
    r = await client.get(OPENMETEO_URL, params=params)
    r.raise_for_status()
    payload = r.json()
    locations = payload if isinstance(payload, list) else [payload]
    now = datetime.now(UTC)

    out: list[ModelForecast] = []
    for spec in specs:
        suffix = f"_{spec.source_model}"
        per_point: list[list[HourPoint]] = []
        for loc in locations:
            h = loc["hourly"]
            times = h["time"]

            def col(name: str) -> list:
                return h.get(name + suffix, [None] * len(times))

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
        out.append(
            ModelForecast(
                spec=spec,
                run_utc=_estimated_run(spec.source_model, now),
                run_estimated=True,
                fetched_at=now,
                center=per_point[0],
                ring=per_point[1:],
            )
        )
    return out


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
            return [ModelForecast(s, None, False, datetime.now(UTC), error=str(exc)) for s in specs]

    async with httpx.AsyncClient(
        timeout=HTTP_TIMEOUT_S, headers={"User-Agent": "vibe-weather/0.1 (personal tool)"}
    ) as client:
        um_specs = [s for s in MODELS if s.source == "um"]
        om_specs = [s for s in MODELS if s.source == "openmeteo"]
        tasks = [guard(fetch_um(client, s, points), [s]) for s in um_specs]
        if om_specs:
            tasks.append(guard(fetch_openmeteo(client, om_specs, points), om_specs))
        for chunk in await asyncio.gather(*tasks):
            results.extend(chunk)
    # restore registry order
    order = {s.key: i for i, s in enumerate(MODELS)}
    results.sort(key=lambda f: order[f.spec.key])
    return results
