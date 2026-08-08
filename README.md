# vibe-weather

A terminal app for checking cycling weather around Warsaw (or anywhere, really).
It compares three forecast models side by side — **UM 4 km (ICM Warsaw)**, **ECMWF IFS**
and **ICON-EU** — and answers the questions a cyclist actually asks:

- **Will it rain in the next 12 hours?** — checked at your location *and* around it
  (20/50/100 km radius, because storms miss)
- How much rain, how likely, per hour, per model
- Wind speed, gusts and direction per hour
- Temperature per hour
- How fresh each model's forecast is

Everything is one keyboard-driven screen: hourly temperature / rain bars / wind tables
per model, a rain yes/no verdict per model, and links that open the source forecast
in your browser. No accounts, no API keys — all data sources are free and anonymous.

## Install

```bash
pipx install git+https://github.com/keton/vibe-weather.git
```

## Run

```bash
weather          # the app
weather --dump   # one-shot text output, good for scripts
```

Press `h` inside the app for all keys. Highlights: `l` searches a place
(city, district, street), `r` cycles the rain-search radius, `o` opens options
(saved to `~/.config/vibe-weather/config.json`).

## Data

- UM 4 km 60 h — [meteo.pl](https://www.meteo.pl/meteogramy) (ICM UW)
- ECMWF IFS 9 km & ICON-EU — [Open-Meteo](https://open-meteo.com/)
- Location search — [OpenStreetMap Nominatim](https://nominatim.openstreetmap.org/)

Non-commercial personal use.
