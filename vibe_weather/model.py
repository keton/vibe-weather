"""Normalized forecast data structures shared by all sources."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .config import ModelSpec


@dataclass
class HourPoint:
    """One timestep of one point. Times are tz-aware UTC."""

    t: datetime
    temp_c: float | None = None
    precip_mm: float | None = None
    precip_prob: float | None = None  # percent 0-100
    wind_kmh: float | None = None
    wind_dir_deg: float | None = None
    gust_kmh: float | None = None


@dataclass
class ModelForecast:
    """Per-model result: center series + ring series (ring used for rain verdict)."""

    spec: ModelSpec
    run_utc: datetime | None  # model reference (initialisation) time
    run_estimated: bool
    fetched_at: datetime
    updated_utc: datetime | None = None  # when the run's data was actually published
    updated_estimated: bool = True       # False = exact timestamp from the origin server
    center: list[HourPoint] = field(default_factory=list)
    ring: list[list[HourPoint]] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.center)
