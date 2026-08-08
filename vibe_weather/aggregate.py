"""Verdict computation: rain-in-radius, extremes over the forecast window."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import RAIN_THRESHOLD_MM
from .model import HourPoint, ModelForecast


@dataclass
class Verdict:
    rain: bool
    rain_sum_mm: float          # wettest point's window total
    rain_prob_max: float | None # max hourly probability across points (None if model has none)
    tmax_c: float | None
    wind_max_kmh: float | None
    gust_max_kmh: float | None
    wind_dir_deg: float | None  # direction at the max-gust hour
    covered: tuple[datetime, datetime]  # actual data coverage within the window


def window_bounds(now: datetime, window_h: int) -> tuple[datetime, datetime]:
    start = now.replace(minute=0, second=0, microsecond=0)
    return start, start + timedelta(hours=window_h)


def _in_window(series: list[HourPoint], start: datetime, end: datetime) -> list[HourPoint]:
    return [p for p in series if start <= p.t < end]


def verdict(fc: ModelForecast, start: datetime, end: datetime) -> Verdict:
    points = [fc.center, *fc.ring]
    per_point = [_in_window(s, start, end) for s in points]

    rain = any(
        (p.precip_mm or 0.0) >= RAIN_THRESHOLD_MM for series in per_point for p in series
    )
    sums = [sum(p.precip_mm or 0.0 for p in series) for series in per_point if series]
    probs = [
        p.precip_prob for series in per_point for p in series if p.precip_prob is not None
    ]

    center = per_point[0]
    temps = [p.temp_c for p in center if p.temp_c is not None]
    winds = [p.wind_kmh for p in center if p.wind_kmh is not None]
    gustiest = max(center, key=lambda p: p.gust_kmh or -1.0, default=None)
    gust_max = gustiest.gust_kmh if gustiest else None

    covered_times = [p.t for p in center]
    covered = (min(covered_times), max(covered_times)) if covered_times else (start, start)

    return Verdict(
        rain=rain,
        rain_sum_mm=max(sums) if sums else 0.0,
        rain_prob_max=max(probs) if probs else None,
        tmax_c=max(temps) if temps else None,
        wind_max_kmh=max(winds) if winds else None,
        gust_max_kmh=gust_max,
        wind_dir_deg=gustiest.wind_dir_deg if gustiest else None,
        covered=covered,
    )
