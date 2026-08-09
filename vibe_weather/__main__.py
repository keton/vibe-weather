"""Entry point: TUI by default, --dump for a plain-text one-shot render."""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime

from rich.console import Console

from .aggregate import window_bounds
from .config import Settings, load_settings
from .geo import sample_points
from .render import render_header, render_model_panel, render_verdict_table
from .sources import fetch_all


async def _fetch(settings: Settings):
    points = sample_points(settings.lat, settings.lon, settings.radius_km, 8)
    return await fetch_all(points)


def dump(settings: Settings) -> None:
    forecasts = asyncio.run(_fetch(settings))
    console = Console()
    now = datetime.now(UTC)
    win_start, win_end = window_bounds(now, settings.window_h)
    console.print(render_header(settings, now))
    console.print(render_verdict_table(forecasts, settings))
    console.print()
    for fc in forecasts:
        console.print(render_model_panel(fc, win_start, win_end, settings))
        console.print()


def main() -> None:
    import logging

    logging.basicConfig(level=logging.CRITICAL)  # errors surface per-model in the UI
    parser = argparse.ArgumentParser(prog="vibe-weather")
    parser.add_argument("--dump", action="store_true", help="print text render and exit (no TUI)")
    parser.add_argument("--radius", type=int, default=None, help="radius in km")
    parser.add_argument("--window", type=int, default=None, help="verdict window in hours")
    args = parser.parse_args()

    settings = load_settings()  # persisted config; CLI flags override for this run
    if args.radius:
        settings.radius_km = args.radius
    if args.window:
        settings.window_h = args.window

    if args.dump:
        dump(settings)
    else:
        from .app import WeatherApp

        WeatherApp(settings).run()


if __name__ == "__main__":
    main()
