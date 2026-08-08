"""Text rendering shared by the TUI and the --dump CLI mode.

Produces Rich Text: ANSI colors in the terminal, clickable hyperlinks where
the terminal supports OSC-8.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from rich.style import Style
from rich.text import Text

from .aggregate import Verdict, verdict, window_bounds
from .config import HOURLY_SPAN_H, TZ_LOCAL, Settings
from .model import HourPoint, ModelForecast

LOCAL = ZoneInfo(TZ_LOCAL)

COL_W = 6  # width of one hour column
LABEL_W = 6

_BARS = "▁▂▃▄▅▆▇█"
# arrows show where the wind blows TO (model dirs are "from", meteorological)
_ARROWS_TO = ("↑", "↗", "→", "↘", "↓", "↙", "←", "↖")


def _temp_style(t: float) -> str:
    if t < 0:
        return "blue"
    if t < 10:
        return "cyan"
    if t < 18:
        return "green"
    if t < 25:
        return "yellow"
    if t < 32:
        return "orange1"
    return "red"


def _wind_style(kmh: float) -> str:
    if kmh < 10:
        return "green"
    if kmh < 20:
        return "yellow"
    if kmh < 30:
        return "orange1"
    return "red bold"


def _arrow(dir_from_deg: float | None) -> str:
    if dir_from_deg is None:
        return " "
    to = (dir_from_deg + 180.0) % 360.0
    return _ARROWS_TO[int((to + 22.5) // 45) % 8]


def _compass(dir_from_deg: float | None) -> str:
    if dir_from_deg is None:
        return "—"
    names = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    return names[int((dir_from_deg + 22.5) // 45) % 8]


def _fmt(v: float | None, prec: int = 0) -> str:
    if v is None:
        return "—"
    return f"{v:.{prec}f}"


def _age(dt: datetime, now: datetime) -> str:
    """Relative age like '25m', '3h 04m', '1d 2h'."""
    mins = max(0, int((now - dt).total_seconds() // 60))
    if mins < 60:
        return f"{mins}m"
    hours = mins // 60
    if hours < 48:
        return f"{hours}h {mins % 60:02d}m"
    return f"{hours // 24}d {hours % 24}h"


def _updated_str(fc: ModelForecast, now: datetime) -> str:
    if not fc.updated_utc:
        return "—"
    return f"{_age(fc.updated_utc, now)} ago" + ("~" if fc.updated_estimated else "")


def _cell(text: str, style: str = "") -> tuple[str, str]:
    return (text, style)


def _row(label: str, cells: list[tuple[str, str]]) -> Text:
    line = Text()
    line.append(label.ljust(LABEL_W), style="bold")
    for text, style in cells:
        line.append(text.rjust(COL_W), style=style)
    return line


def _window_columns(fc: ModelForecast, span_h: int) -> list[HourPoint]:
    """Center series trimmed to the display span starting at the current hour."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    cols = [p for p in fc.center if p.t >= now][:span_h]
    return cols


def render_model_panel(fc: ModelForecast, win_start: datetime, win_end: datetime, settings: Settings) -> Text:
    spec = fc.spec
    out = Text()
    if fc.error:
        out.append(f" {spec.title} ", style="bold reverse")
        out.append(f"  ⚠ fetch failed: {fc.error}", style="red")
        return out

    run = fc.run_utc.strftime("%d/%m %H:%M") + "Z" if fc.run_utc else "—"
    header = Text()
    header.append(f" {spec.title} {spec.resolution} ", style="bold reverse")
    header.append(f"  ref {run} · updated {_updated_str(fc, datetime.now(UTC))} · src ")
    # Textual does not emit OSC-8 for Rich "link" styles; use its @click action
    # so plain mouse click works in any terminal (calls app.action_open_link).
    header.append(
        "open ↗",
        style=Style(color="cyan", underline=True, meta={"@click": f"app.open_link('{spec.key}')"}),
    )
    out.append(header)
    out.append("\n")

    cols = _window_columns(fc, HOURLY_SPAN_H)
    if not cols:
        out.append("  no data in display span", style="dim")
        return out

    hours = _row("hour", [_cell(str(p.t.astimezone(LOCAL).hour)) for p in cols])
    temps = _row(
        "temp",
        [_cell(_fmt(p.temp_c), _temp_style(p.temp_c) if p.temp_c is not None else "dim") for p in cols],
    )

    peak = max((p.precip_mm or 0.0) for p in cols)
    bar_cells: list[tuple[str, str]] = []
    for p in cols:
        v = p.precip_mm or 0.0
        if v <= 0.0 or peak <= 0.0:
            bar_cells.append(_cell("·", "dim"))
        else:
            lvl = min(len(_BARS) - 1, int(v / peak * (len(_BARS) - 1)))
            bar_cells.append(_cell(_BARS[lvl], "bold bright_blue"))
    bars = _row("rain", bar_cells)

    mm = _row(
        "mm",
        [
            _cell(_fmt(p.precip_mm, 1) if (p.precip_mm or 0) > 0 else "·", "blue" if (p.precip_mm or 0) > 0 else "dim")
            for p in cols
        ],
    )

    has_prob = any(p.precip_prob is not None for p in cols)
    prob = _row(
        "prob%",
        [
            _cell(_fmt(p.precip_prob), "magenta" if (p.precip_prob or 0) >= 50 else "")
            for p in cols
        ],
    )

    wind = _row(
        "wind",
        [
            _cell(
                _arrow(p.wind_dir_deg) + _fmt(p.wind_kmh),
                _wind_style(p.wind_kmh) if p.wind_kmh is not None else "dim",
            )
            for p in cols
        ],
    )
    gust = _row(
        "gust",
        [
            _cell(_fmt(p.gust_kmh), _wind_style(p.gust_kmh) if p.gust_kmh is not None else "dim")
            for p in cols
        ],
    )

    for line in (hours, temps, bars, mm, prob, wind, gust):
        if line is prob and not has_prob:
            continue
        # highlight verdict-window columns
        for i, p in enumerate(cols):
            if win_start <= p.t < win_end:
                start = LABEL_W + i * COL_W
                line.stylize("on grey15", start, start + COL_W)
        out.append(line)
        out.append("\n")
    out.rstrip()
    return out


def render_verdict_table(forecasts: list[ModelForecast], settings: Settings) -> Text:
    now = datetime.now(UTC)
    win_start, win_end = window_bounds(now, settings.window_h)
    out = Text()
    out.append(" VERDICT ", style="bold reverse")
    out.append(
        f"  rain within {settings.radius_km}km, next {settings.window_h}h "
        f"({win_start.astimezone(LOCAL):%a %H:00} → {win_end.astimezone(LOCAL):%a %H:00})\n"
    )
    header = f"{'':2}{'MODEL':18}{'UPDATED':14}{'RAIN?':7}{'Σmm':7}{'P%':6}{'Tmax':6}{'WIND(gust)':14}{'DIR':5}"
    out.append(header + "\n", style="bold underline")
    for fc in forecasts:
        if not fc.ok:
            line = f"{'':2}{fc.spec.title:18}{'—':14}{'ERROR':7}"
            out.append(line + "\n", style="red")
            continue
        v: Verdict = verdict(fc, win_start, win_end)
        updated = _updated_str(fc, now)
        rain_s = "YES" if v.rain else "no"
        rain_style = "bold red" if v.rain else "green"
        prob = _fmt(v.rain_prob_max) if v.rain_prob_max is not None else "—"
        wind = f"{_fmt(v.wind_max_kmh)} ({_fmt(v.gust_max_kmh)})"
        row = (
            f"{'':2}{fc.spec.title:18}{updated:14}"
        )
        out.append(row)
        out.append(f"{rain_s:7}", style=rain_style)
        out.append(
            f"{_fmt(v.rain_sum_mm, 1):7}{prob:6}{_fmt(v.tmax_c):6}{wind:14}{_compass(v.wind_dir_deg):5}\n"
        )
    out.rstrip()
    return out


def render_header(settings: Settings, fetched_at: datetime | None) -> Text:
    out = Text()
    out.append(" vibe-weather ", style="bold reverse")
    out.append(f"  {settings.name} ({settings.lat:.2f}N {settings.lon:.2f}E)")
    out.append(f"  r={settings.radius_km}km")
    out.append(f"  window={settings.window_h}h")
    if fetched_at:
        out.append(f"  · fetched {fetched_at.astimezone(LOCAL):%H:%M:%S}", style="dim")
    out.rstrip()
    return out
