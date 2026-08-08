"""Textual TUI: verdict table + per-model hourly panels."""

from __future__ import annotations

import webbrowser
from datetime import UTC, datetime

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from .aggregate import window_bounds
from .config import MODELS, RADIUS_PRESETS_KM, WINDOW_CHOICES_H, Settings
from .geo import sample_points
from .model import ModelForecast
from .render import COL_W, LABEL_W, render_header, render_model_panel, render_verdict_table
from .sources import fetch_all

_CONTENT_W = LABEL_W + 48 * COL_W + 2  # panel text width in cells


class RadiusScreen(ModalScreen[int | None]):
    """Small modal asking for a custom radius in km."""

    CSS = """
    RadiusScreen { align: center middle; }
    #radius-box { width: 40; height: auto; border: solid $primary; background: $surface; padding: 1 2; }
    """

    def compose(self) -> ComposeResult:
        yield Input(placeholder="radius in km (1–500)", id="radius-box")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        try:
            value = int(event.value)
            if not 1 <= value <= 500:
                raise ValueError
        except ValueError:
            event.input.placeholder = "invalid — enter km as integer"
            event.input.value = ""
            return
        self.dismiss(value)


class WeatherApp(App):
    CSS = """
    #main { overflow-x: auto; overflow-y: auto; }
    #header, #status, #keys { width: 100%; height: auto; }
    #verdict { width: 100%; height: auto; margin-top: 1; }
    .panel { height: auto; margin-top: 1; }
    #status { color: $text-muted; }
    """

    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("r", "refresh", "refresh"),
        Binding("1", "radius_preset(0)", "r=20"),
        Binding("2", "radius_preset(1)", "r=50"),
        Binding("3", "radius_preset(2)", "r=100"),
        Binding("4", "radius_custom", "r=custom"),
        Binding("w", "cycle_window", "window"),
        Binding("u", "open_link('um')", "UM ↗"),
        Binding("e", "open_link('ecmwf')", "ECMWF ↗"),
        Binding("i", "open_link('icon_eu')", "ICON ↗"),
        Binding("left", "scroll_left", "◂", show=False),
        Binding("right", "scroll_right", "▸", show=False),
        Binding("home", "scroll_home", show=False),
        Binding("end", "scroll_end", show=False),
    ]

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.forecasts: list[ModelForecast] = []
        self.fetched_at: datetime | None = None
        self.loading = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="main"):
            yield Static(id="header")
            yield Static(id="status")
            yield Static(id="verdict")
            for spec in MODELS:
                yield Static(id=f"panel-{spec.key}", classes="panel")
            yield Static(
                "\\[q]uit  \\[r]efresh  \\[1]20 \\[2]50 \\[3]100 \\[4]custom km  \\[w]indow 12/24/48h  "
                "\\[u/e/i] open UM/ECMWF/ICON source  \\[←/→] scroll hours",
                id="keys",
            )

    def on_mount(self) -> None:
        for spec in MODELS:
            panel = self.query_one(f"#panel-{spec.key}", Static)
            panel.styles.min_width = _CONTENT_W
        self.action_refresh()

    # ---------------------------------------------------------- actions

    def action_refresh(self) -> None:
        if self.loading:
            return
        self.loading = True
        self.query_one("#status", Static).update(
            f"fetching {len(MODELS)} models × 9 points (r={self.settings.radius_km}km)…"
        )
        self.run_worker(self._load(), exclusive=True)

    def action_radius_preset(self, idx: int) -> None:
        radius = RADIUS_PRESETS_KM[idx]
        if radius != self.settings.radius_km:
            self.settings.radius_km = radius
            self.action_refresh()

    def action_radius_custom(self) -> None:
        def done(value: int | None) -> None:
            if value and value != self.settings.radius_km:
                self.settings.radius_km = value
                self.action_refresh()

        self.push_screen(RadiusScreen(), done)

    def action_cycle_window(self) -> None:
        choices = WINDOW_CHOICES_H
        idx = choices.index(self.settings.window_h) if self.settings.window_h in choices else 0
        self.settings.window_h = choices[(idx + 1) % len(choices)]
        self._render_all()  # data unchanged — re-render only

    def action_open_link(self, key: str) -> None:
        spec = next((s for s in MODELS if s.key == key), None)
        if not spec:
            return
        url = spec.link.format(lat=self.settings.lat, lon=self.settings.lon)
        try:
            if not webbrowser.open(url):
                raise RuntimeError("no browser")
        except Exception:
            self.query_one("#status", Static).update(f"could not open browser — {url}")

    def action_scroll_left(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_left(animate=False)

    def action_scroll_right(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_right(animate=False)

    def action_scroll_home(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_home(animate=False)

    def action_scroll_end(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_end(animate=False)

    # ---------------------------------------------------------- data flow

    async def _load(self) -> None:
        points = sample_points(
            self.settings.lat, self.settings.lon, self.settings.radius_km, 8
        )
        try:
            self.forecasts = await fetch_all(points)
            self.fetched_at = datetime.now(UTC)
            errors = [f.spec.title for f in self.forecasts if f.error]
            status = (
                "partial failure: " + ", ".join(errors) if errors else ""
            )
        except Exception as exc:  # total failure (network down etc.)
            status = f"fetch failed: {exc}"
        self.loading = False
        self.query_one("#status", Static).update(status)
        self._render_all()

    def _render_all(self) -> None:
        if not self.forecasts:
            return
        win_start, win_end = window_bounds(datetime.now(UTC), self.settings.window_h)
        self.query_one("#header", Static).update(render_header(self.settings, self.fetched_at))
        self.query_one("#verdict", Static).update(render_verdict_table(self.forecasts, self.settings))
        for fc in self.forecasts:
            self.query_one(f"#panel-{fc.spec.key}", Static).update(
                render_model_panel(fc, win_start, win_end, self.settings)
            )
