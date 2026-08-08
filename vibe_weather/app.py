"""Textual TUI: verdict table + per-model hourly panels."""

from __future__ import annotations

import webbrowser
from datetime import UTC, datetime

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from .aggregate import window_bounds
from .config import MODELS, RADIUS_PRESETS_KM, WINDOW_CHOICES_H, Settings
from .geo import sample_points
from .model import ModelForecast
from .render import COL_W, LABEL_W, render_header, render_model_panel, render_verdict_table
from .sources import fetch_all, geocode

_CONTENT_W = LABEL_W + 48 * COL_W + 2  # panel text width in cells


HELP_TEXT = """\
 [bold]vibe-weather — keys[/]

   [bold cyan]q[/]        quit
   [bold cyan]r[/]        cycle rain-search radius: 20 → 50 → 100 km
   [bold cyan]1/2/3[/]    set radius directly (20/50/100 km)
   [bold cyan]4[/]        custom radius (km)
   [bold cyan]R[/]        refresh all models now
   [bold cyan]l[/]        location search (place name, ↑↓ pick, Enter)
   [bold cyan]w[/]        verdict window: 12 → 24 → 48 h
   [bold cyan]u / e / i[/]  open source in browser: UM / ECMWF / ICON-EU
   [bold cyan]h[/]        this help (any key closes)
   [bold cyan]← →[/]      scroll hours · [bold cyan]↑ ↓[/] PgUp PgDn scroll models
   [bold cyan]Esc[/]      close dialogs

 [bold]mouse[/]  wheel scrolls · clicking [underline]open ↗[/] in a model header
           opens its source forecast in the browser

 [bold]reading the table[/]
   RAIN?   ≥0.1 mm in any hour at the centre or 8 ring points
   Σmm     wettest point's window total · P%: max probability (UM only)
   WIND    max sustained (max gust) km/h · DIR: at the gust-peak hour
   UPDATED when the run's data was published (~ = estimate, UM only)
"""


class HelpScreen(ModalScreen[None]):
    """Keybinding cheat-sheet overlay; any key dismisses it."""

    CSS = """
    HelpScreen { align: center middle; }
    #help-box { width: 74; height: auto; border: solid $primary; background: $surface; padding: 1 2; }
    """

    def compose(self) -> ComposeResult:
        yield Static(HELP_TEXT, id="help-box")

    def on_key(self, event) -> None:
        event.stop()
        self.dismiss(None)


class LocationScreen(ModalScreen[tuple[float, float, str] | None]):
    """Place-name search → pick a result → new forecast center point."""

    CSS = """
    LocationScreen { align: center middle; }
    #loc-input { width: 60; }
    #loc-results { width: 60; height: auto; max-height: 10; border: solid $primary; }
    """

    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("up", "move_highlight(-1)", show=False),
        Binding("down", "move_highlight(1)", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.results: list[tuple[float, float, str]] = []
        self._debounce = None

    def compose(self) -> ComposeResult:
        yield Input(placeholder="place name, e.g. Otwock, Truskaw…", id="loc-input")
        yield OptionList(id="loc-results")

    def on_mount(self) -> None:
        self.query_one("#loc-input", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_move_highlight(self, delta: int) -> None:
        """↑/↓ move the result highlight while the input keeps focus."""
        if not self.results:
            return
        options = self.query_one("#loc-results", OptionList)
        if options.highlighted is None:
            options.highlighted = 0 if delta > 0 else len(self.results) - 1
        else:
            options.highlighted = max(0, min(len(self.results) - 1, options.highlighted + delta))

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._debounce:
            self._debounce.stop()
        query = event.value.strip()
        if len(query) >= 2:
            self._debounce = self.set_timer(0.35, lambda: self.run_worker(self._search(query), exclusive=True))

    async def _search(self, query: str) -> None:
        try:
            self.results = await geocode(query)
        except Exception:
            self.results = []
        options = self.query_one("#loc-results", OptionList)
        options.clear_options()
        options.add_options([Option(label, id=str(i)) for i, (_, _, label) in enumerate(self.results)])
        options.highlighted = 0 if self.results else None

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if self.results:
            idx = self.query_one("#loc-results", OptionList).highlighted or 0
            self.dismiss(self.results[min(idx, len(self.results) - 1)])

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id is not None:
            self.dismiss(self.results[int(event.option.id)])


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
    #main { overflow-x: auto; overflow-y: auto; height: 1fr; }
    #header, #status { width: 100%; height: auto; }
    #verdict { width: 100%; height: auto; }
    .panel { height: auto; }
    #status { color: $text-muted; height: auto; }
    #keys { dock: bottom; width: 100%; height: 1; background: $boost; color: $text; }
    """

    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("r", "cycle_radius", "radius"),
        Binding("R", "refresh", "refresh"),
        Binding("h", "help", "help"),
        Binding("question_mark", "help", show=False),
        Binding("1", "radius_preset(0)", "r=20"),
        Binding("2", "radius_preset(1)", "r=50"),
        Binding("3", "radius_preset(2)", "r=100"),
        Binding("4", "radius_custom", "r=custom"),
        Binding("w", "cycle_window", "window"),
        Binding("l", "location", "location"),
        Binding("u", "open_link('um')", "UM ↗"),
        Binding("e", "open_link('ecmwf')", "ECMWF ↗"),
        Binding("i", "open_link('icon_eu')", "ICON ↗"),
        Binding("left", "scroll_left", "◂", show=False),
        Binding("right", "scroll_right", "▸", show=False),
        Binding("up", "scroll_up", show=False),
        Binding("down", "scroll_down", show=False),
        Binding("pageup", "scroll_page_up", show=False),
        Binding("pagedown", "scroll_page_down", show=False),
        Binding("home", "scroll_home", show=False),
        Binding("end", "scroll_end", show=False),
    ]

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.forecasts: list[ModelForecast] = []
        self.panel_texts: dict[str, object] = {}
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
            "\\[q]uit \\[r]adius \\[R]efresh \\[l]ocation \\[w]indow "
            "\\[u/e/i] source ↗ \\[←→↑↓] scroll \\[h]elp",
            id="keys",
        )

    def on_mount(self) -> None:
        for spec in MODELS:
            panel = self.query_one(f"#panel-{spec.key}", Static)
            panel.styles.min_width = _CONTENT_W
        self.action_refresh()

    # ---------------------------------------------------------- actions

    def _set_status(self, text: str) -> None:
        status = self.query_one("#status", Static)
        status.update(text)
        status.styles.display = "block" if text else "none"

    def action_refresh(self) -> None:
        if self.loading:
            return
        self.loading = True
        self._set_status(f"fetching {len(MODELS)} models × 9 points (r={self.settings.radius_km}km)…")
        self.run_worker(self._load(), exclusive=True)

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_cycle_radius(self) -> None:
        presets = RADIUS_PRESETS_KM
        try:
            idx = presets.index(self.settings.radius_km)
            nxt = presets[(idx + 1) % len(presets)]
        except ValueError:
            nxt = presets[0]  # custom value → back to first preset
        self.settings.radius_km = nxt
        self.action_refresh()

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

    def action_location(self) -> None:
        def done(res: tuple[float, float, str] | None) -> None:
            if res:
                lat, lon, name = res
                self.settings.lat, self.settings.lon = lat, lon
                self.settings.name = name.split(",")[0]  # short form for the header
                self.action_refresh()

        self.push_screen(LocationScreen(), done)

    def action_open_link(self, key: str) -> None:
        spec = next((s for s in MODELS if s.key == key), None)
        if not spec:
            return
        url = spec.link.format(lat=self.settings.lat, lon=self.settings.lon)
        try:
            if not webbrowser.open(url):
                raise RuntimeError("no browser")
        except Exception:
            self._set_status(f"could not open browser — {url}")

    def action_scroll_left(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_left(animate=False)

    def action_scroll_right(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_right(animate=False)

    def action_scroll_up(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_up(animate=False)

    def action_scroll_down(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_down(animate=False)

    def action_scroll_page_up(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_page_up(animate=False)

    def action_scroll_page_down(self) -> None:
        self.query_one("#main", VerticalScroll).scroll_page_down(animate=False)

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
        self._set_status(status)
        self._render_all()

    def _render_all(self) -> None:
        if not self.forecasts:
            return
        win_start, win_end = window_bounds(datetime.now(UTC), self.settings.window_h)
        self.query_one("#header", Static).update(render_header(self.settings, self.fetched_at))
        self.query_one("#verdict", Static).update(render_verdict_table(self.forecasts, self.settings))
        for fc in self.forecasts:
            text = render_model_panel(fc, win_start, win_end, self.settings)
            self.panel_texts[fc.spec.key] = text
            self.query_one(f"#panel-{fc.spec.key}", Static).update(text)
        self.query_one("#keys", Static).update(
            f"\\[q]uit \\[r]adius={self.settings.radius_km}km \\[R]efresh \\[l]ocation "
            f"\\[w]indow={self.settings.window_h}h \\[u/e/i] source ↗ \\[←→↑↓] scroll \\[h]elp"
        )
