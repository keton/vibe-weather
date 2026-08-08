# AGENTS.md

Guidance for coding agents working on this repo.

## What this is

Terminal (TUI) multi-model weather comparison for cycling trips. Python 3.11+,
Textual 8, httpx. Single package `vibe_weather/`, console script `weather`.

## Layout

| file | role |
|---|---|
| `config.py` | constants, model registry (`ModelSpec`), `Settings`, XDG config/cache paths, `load_settings`/`save_settings` |
| `model.py` | `HourPoint` (one timestep), `ModelForecast` (center + ring series, run/update times, error) |
| `geo.py` | great-circle destination point; `sample_points` = center + 8-point ring |
| `sources.py` | all HTTP: UM meteogram API, Open-Meteo single-runs, publish-time probes, geocoding |
| `aggregate.py` | `Verdict` computation over the time window |
| `render.py` | Rich `Text` builders shared by TUI and `--dump` (colors, bars, arrows, links) |
| `app.py` | Textual app: main screen, modals (location/options/radius/help/list-picker) |
| `__main__.py` | CLI: TUI default, `--dump`, `--radius/--window` overrides |

## Data sources — the load-bearing details

**UM 4km 60h (ICM)** — anonymous JSON behind https://www.meteo.pl/meteogramy:
`GET $UM_API_BASE/meteorograms/available` → run epochs per model;
`POST $UM_API_BASE/meteorograms/um4_60` with `{"date": epoch, "point": {"lat","lon"}}`.
Fields: `airtmp_point` °C, `pcpttl_aver` kg/m² (=mm), `pcpttlprob_point` %,
`wind10_sd_true_prev_point` m/s, `wind10_dr_deg_true_prev_point` °,
`wind_gust_max` m/s (converted ×3.6). `first_timestamp`/`interval` may be **strings** — cast.
Host is literally `devmgramapi` — unofficial and **intermittently slow** (10–45 s stalls on
`/available`): cached on disk (`UM_RUNS_TTL_S`), stale cache preferred over hang, point
POSTs retried once. There is **no publish timestamp** — `updated` is ref+lag, shown with `~`.
The paid api.meteo.pl has only COAMPS/WRF, never UM (UKMO licence).

**ECMWF IFS / ICON-EU** — Open-Meteo **Single Runs API**
(`https://single-runs-api.open-meteo.com/v1/forecast`). Why single-runs and not the main
forecast API: it takes an explicit `run=`, giving exact run identity, and `ecmwf_ifs` is
native 9 km HRES (main API's `ecmwf_ifs025` is 0.25° open data). Latest run found by probing
6-hourly cycles backwards until one returns 200 (`_om_latest_run`).
**`precipitation_probability` is NOT archived per run** (ensemble-derived): ECMWF 400s the
whole request, ICON-EU returns all-null — both excluded via `_OM_UNSUPPORTED`; probability
is effectively UM-only. Multi-location via comma-joined lat/lon works.

**Publish ("updated") times** — probed from origin servers, exact unless marked `~`:
- ICON-EU: newest file timestamp in `opendata.dwd.de/weather/nwp/icon-eu/grib/{HH}/t_2m/` listing
- ECMWF: `Last-Modified` of `…/ifs/0p25/oper/{run}-360h-oper-tf.bufr` (final step) on data.ecmwf.int
- UM: none exists → `ref + publish_lag_h` estimate. Keep the `~` marker honest.
- Probe failures fall back to the estimate (429s happen under repeated testing — expected).

**Geocoding** — Nominatim primary (`addressdetails=1`; covers districts/streets — GeoNames
doesn't), Open-Meteo geocoding fallback. Labels are built from structured address fields
(`_nominatim_label`), NOT by chopping `display_name`. Nominatim policy: ≤1 req/s + UA header;
searches are debounced — keep it that way.

## Domain rules

- Rain verdict: ≥0.1 mm (`RAIN_THRESHOLD_MM`) in any hour of the window at center **or** any
  of 8 ring points. Σmm = wettest point's window total. Wind = center point only.
- Wind arrows point where wind blows TO (model dirs are meteorological "from" — +180°).
- `run_utc` = reference/init time; `updated_utc` = publish time. Never conflate (user cares).
- Display times local (`Europe/Warsaw`); run/ref times UTC with `Z`.

## Textual gotchas already hit (don't rediscover)

- Rich `link` styles are stripped by the compositor — clickable links use
  `Style(meta={"@click": "app.action('arg')"})`.
- Strings with `[brackets]` passed to `Static.update()` are markup — escape `\[` or they vanish.
- Verify rendered content via `app.export_screenshot()` text, not `Static.content` (stale);
  spaces in SVG are `&#160;` — decode before asserting.
- `OptionList` skips disabled options when moving highlight; set `highlighted` after
  `add_options` (default is None).
- httpx timeout exceptions have empty `str()` — use `type(exc).__name__` fallback.

## Verification workflow (no test suite — intentional)

Live smoke tests with `python -m vibe_weather --dump`, and headless TUI tests via
`app.run_test(size=(w,h))` + `pilot` (press keys, click at offsets computed from stored
`app.panel_texts` spans, assert on state and on decoded `export_screenshot()` text).
`app.save_screenshot(path)` gives an SVG for visual review. Network access is assumed;
tests hit real APIs — that's the point, the app is a thin client of moving external services.

## Conventions

- venv at `./.venv`; run via `./.venv/bin/python -m vibe_weather`.
- Git checkpoints per logical change, imperative messages (`feat:`, `fix:`, `ui:`, `chore:`).
- Degrade per model on fetch failure (error block), never crash the whole render.
- Don't add dependencies without discussion; boring stdlib-first.
