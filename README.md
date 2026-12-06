# JMA-WX-Bridge

Local proxy server acting as a drop-in replacement for:
- **Open-Meteo `/v1/forecast`** (weather forecasts)
- **NOAA NWS `/alerts/active.atom`** (weather warnings/advisories, tornado warning info, designated river flood forecasts, and tsunami warnings/advisories)
- **USGS FDSN `/fdsnws/event/1/query`** (earthquakes in QuakeML 1.2)
- **USGS HANS `/hans-public/api/volcano/getCapElevated`** (elevated volcano alerts, merged with USGS)

All Japan requests are served from locally cached Japan Meteorological Agency (JMA) feeds in SQLite (WAL mode) so data remains available even during WAN outages, while non-Japan coordinates fall through transparently to Open-Meteo / NOAA / USGS with stale-if-error caching.

## Requirements

- **OS:** Linux or macOS (works on x86_64 and ARM64, e.g., Raspberry Pi / Apple Silicon)
- **Python:** `>= 3.12` (managed automatically if you use `uv`)
- **Package Manager:** [`uv`](https://docs.astral.sh/uv/) (recommended), or any PEP 621-compatible tool (`pip install -e .`)
- **Database:** SQLite 3 (included in Python's standard library; no external DB server needed)
- **Network:** Outbound HTTPS access to:
  - `www.jma.go.jp` (one-time setup for Class10s/Tsunami GeoJSON + Volcano catalog, periodic standing volcano alert snapshots, and optional R8 warning reconciliation)
  - `www.data.jma.go.jp` (official JMA Public XML feeds: `regular.xml`, `extra.xml`/`extra_l.xml`, `eqvol.xml`/`eqvol_l.xml`, and one-time `jma_multilingual.xlsx` download)
  - `api.open-meteo.com`, `api.weather.gov`, `earthquake.usgs.gov`, `volcanoes.usgs.gov` (optional, for non-Japan passthrough / volcano merge)

## Setup

1. **Install `uv`** (if not already installed):

   ```bash
   # macOS (Homebrew)
   brew install uv

   # Linux / macOS (official installer)
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. **Clone and install dependencies** (creates `.venv/` and installs Python + packages):

   ```bash
   git clone <your-repo-url> JMA-WX-Bridge
   cd JMA-WX-Bridge
   uv sync
   ```

3. **Fetch official JMA static datasets** (downloads Class10s polygons, Tsunami forecast region coastlines, Volcano coordinates, and JMA's official multilingual JA→EN dictionary into `src/jma_wx_bridge/geo/data/`, all gitignored so JMA data is not redistributed in the repository):

   ```bash
   uv run python scripts/fetch_jma_geojson.py
   ```

4. **Verify installation** (optional):

   ```bash
   uv run pytest -v
   ```

## Run

```bash
uv run uvicorn jma_wx_bridge.main:app --host 0.0.0.0 --port 8000
```

Sanity checks:

```bash
curl -s http://127.0.0.1:8000/healthz
curl -s "http://127.0.0.1:8000/alerts/active.atom?point=35.70,139.63"
curl -s "http://127.0.0.1:8000/fdsnws/event/1/query?format=xml&latitude=35.70&longitude=139.63&maxradiuskm=100&minmagnitude=1.5&starttime=2026-11-30"
curl -s "http://127.0.0.1:8000/hans-public/api/volcano/getCapElevated"
```

## Connecting `meshing-around`

Point `meshing-around`'s upstream URLs to your local `JMA-WX-Bridge` instance (e.g., `http://127.0.0.1:8000`):

| Feature | `meshing-around` File | Bridge Endpoint |
| --- | --- | --- |
| Weather Forecast | `modules/wx_meteo.py` (`url = ...`) | `http://127.0.0.1:8000/v1/forecast` |
| Weather / River / Tornado / Tsunami Alerts | `modules/locationdata.py` (`getWeatherAlertsNOAA` & `getActiveWeatherAlertsDetailNOAA`) | `http://127.0.0.1:8000/alerts/active.atom?point=` |
| Earthquakes | `modules/locationdata.py` (`checkUSGSEarthQuake`) | `http://127.0.0.1:8000/fdsnws/event/1/query?...` |
| Volcanoes | `modules/locationdata.py` (`get_volcano_usgs`) | `http://127.0.0.1:8000/hans-public/api/volcano/getCapElevated` |

> **Note for `meshing-around` users:** When `UseMeteoWxAPI = True` is set in `config.ini`, `mesh_bot.py` (`handle_wxalert`) contains an early guard `if my_settings.use_meteo_wxApi: return "wxalert is not supported"` that disables interactive `alert`/`wxalert` commands (even though scheduled `wxAlertBroadcastEnabled = True` broadcasts still work). Remove that guard in `mesh_bot.py` to enable interactive `alert` / `wxalert` commands alongside Open-Meteo forecasts.

### Running as a Background Service

#### Option 1: `systemd` User Service (Linux)

Create `~/.config/systemd/user/jma-wx-bridge.service`:

```ini
[Unit]
Description=JMA-WX-Bridge (JMA Weather & Disaster Alert Proxy)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/path/to/JMA-WX-Bridge
ExecStart=/path/to/JMA-WX-Bridge/.venv/bin/uvicorn jma_wx_bridge.main:app --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

Enable and start it (plus `enable-linger` so it stays running after you log out):

```bash
systemctl --user daemon-reload
systemctl --user enable --now jma-wx-bridge
sudo loginctl enable-linger "$USER"
journalctl --user -u jma-wx-bridge -f
```

#### Option 2: `launchd` User Agent (macOS)

Create `~/Library/LaunchAgents/local.jma-wx-bridge.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>local.jma-wx-bridge</string>
  <key>WorkingDirectory</key>
  <string>/path/to/JMA-WX-Bridge</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/JMA-WX-Bridge/.venv/bin/uvicorn</string>
    <string>jma_wx_bridge.main:app</string>
    <string>--host</string>
    <string>127.0.0.1</string>
    <string>--port</string>
    <string>8000</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/tmp/jma-wx-bridge.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/jma-wx-bridge.err.log</string>
</dict>
</plist>
```

Load it:

```bash
launchctl load -w ~/Library/LaunchAgents/local.jma-wx-bridge.plist
```

#### Option 3: Quick Portable Background (`tmux` or `nohup`)

```bash
# Using tmux
tmux new-session -d -s jma-wx-bridge 'uv run uvicorn jma_wx_bridge.main:app --host 127.0.0.1 --port 8000'

# Or using nohup
nohup uv run uvicorn jma_wx_bridge.main:app --host 127.0.0.1 --port 8000 > jma-wx-bridge.log 2>&1 &
```

### Environment Variables (`JMA_WX_*`)

| Variable | Default | Description |
| --- | --- | --- |
| `JMA_WX_DB_PATH` | `jma_wx_bridge.db` | SQLite WAL cache file path |
| `JMA_WX_GEOJSON_PATH` | *(bundled)* | Optional custom Class10s GeoJSON override |
| `JMA_WX_TSUNAMI_GEOJSON_PATH` | *(bundled)* | Optional custom Tsunami coastline GeoJSON override |
| `JMA_WX_VOLCANO_CATALOG_PATH` | *(bundled)* | Optional custom Volcano catalog JSON override |
| `JMA_WX_DICTIONARY_PATH` | *(bundled)* | Optional custom JA→EN dictionary JSON override |
| `JMA_WX_POLL_INTERVAL_MINUTES` | `20` | JMA `regular.xml` forecast poll interval |
| `JMA_WX_ALERT_POLL_INTERVAL_SECONDS` | `60` | JMA `extra.xml` / `eqvol.xml` disaster poll interval |
| `JMA_WX_VOLCANO_POLL_INTERVAL_MINUTES` | `10` | Standing volcano alert snapshot poll interval |
| `JMA_WX_CACHE_RETENTION_DAYS` | `3` | Days before cached weather forecasts are pruned |
| `JMA_WX_EARTHQUAKE_RETENTION_DAYS` | `14` | Days before cached earthquakes are pruned (must be ≥ 7 for USGS 7-day queries) |
| `JMA_WX_ALERT_MIN_LEVEL` | `2` | Minimum alert level in `/alerts/active.atom` (`2`=Advisories+, `3`=Warnings+, `4`=Urgent+, `5`=Emergency+). Also overridable per request via `?min_level=` |
| `JMA_WX_ALERT_LANGUAGE` | `en` | Alert/earthquake/volcano output language (`en` or `ja`). Also overridable per request via `?lang=` |
| `JMA_WX_TSUNAMI_COASTAL_RADIUS_KM` | `30.0` | Distance (km) from JMA tsunami forecast coastlines within which tsunami alerts surface |
| `JMA_WX_ENABLE_BACKGROUND_POLL` | `true` | Toggle all background JMA pollers |
| `JMA_WX_ENABLE_DISASTER_POLL` | `true` | Toggle background disaster poller (`extra.xml` / `eqvol.xml`) |
| `JMA_WX_ENABLE_R8_JSON_RECONCILE` | `false` | Optional reconciliation against JMA `bosai/warning/data/r8/{office}.json` snapshots |
| `JMA_WX_ENABLE_VOLCANO_JSON_POLL` | `true` | Poll JMA `bosai/volcano/data/warning.json` for standing multi-year volcano warnings |
| `JMA_WX_OPEN_METEO_BASE_URL` | `https://api.open-meteo.com/v1/forecast` | Upstream Open-Meteo endpoint |
| `JMA_WX_NOAA_ALERTS_BASE_URL` | `https://api.weather.gov/alerts/active.atom` | Upstream NOAA Active Alerts endpoint |
| `JMA_WX_USGS_QUAKE_BASE_URL` | `https://earthquake.usgs.gov/fdsnws/event/1/query` | Upstream USGS FDSN Earthquake endpoint |
| `JMA_WX_USGS_VOLCANO_BASE_URL` | `https://volcanoes.usgs.gov/hans-public/api/volcano/getCapElevated` | Upstream USGS HANS Volcano endpoint |

## Data Sources & Compatibility

### Weather Forecasts (`/v1/forecast`)

For coordinates inside Japan, JMA-WX-Bridge combines two JMA forecast feeds from `regular.xml` in SQLite (WAL mode):

- **Short-term (`VPFD51` / 府県天気予報, issued at 05:00, 11:00, 17:00 JST):** Provides 6-hour precipitation probability (`PoP`), weather codes, and station min/max temperatures for days 1–2. Recent historical reports are retained so earlier same-day values are preserved after the 17:00 issuance.
- **Weekly (`VPFW50` / 府県週間天気予報, issued at 11:00, 17:00 JST):** Backfills official daily weather codes, daily `PoP`, and station min/max temperatures for days 2–7.
- **Non-null numeric guarantees:** Numeric `daily`, `hourly`, and `current` fields always resolve cleanly so strict Open-Meteo clients such as `meshing-around` never encounter `null` values.

### Natural Disaster Alerts (`/alerts/active.atom`, `/fdsnws/event/1/query`, `/hans-public/api/volcano/getCapElevated`)

- **Weather Warnings (`VPWW55`–`VPWW61` R8 + `VPWW53` fallback):** Supports JMA's May 2026 (Reiwa 8) 5-level phenomenon-split warnings (including Level 4 Urgent Warnings `危険警報` and separate Landslide codes) while falling back to `VPWW53` if needed.
- **Tornado Warning Information (`VPHW50`/`VPHW51`):** Mapped by Class10s area with automatic `ValidDateTime` expiry.
- **Designated River Flood Forecasts (`VXKO*`):** Mapped to affected prefectural offices (Levels 2–5), cleared automatically on code `10` or cancellation.
- **Tsunami Warnings & Advisories (`VTSE41`):** Matched against JMA's 66 official Tsunami Forecast Region coastlines (`tsunami.json`) within `JMA_WX_TSUNAMI_COASTAL_RADIUS_KM` and sorted at the very top of `/alerts/active.atom`.
- **Earthquakes (`VXSE53` + `VXSE52`):** Deduplicated by `Head/EventID` (`VXSE53` supersedes `VXSE52`), retained for 14 days, Haversine-filtered by `maxradiuskm`, and formatted in QuakeML 1.2 with official JMA English epicenter names, Max Shindo, depth, and tsunami status.
- **Volcanoes (`VFVO50` + `bosai/volcano/data/warning.json`):** Standing elevated Japanese volcanoes (Alert Level 2–5) translated into USGS HANS JSON and merged with upstream USGS US volcanoes.
- **Drill & Test Rejection:** Every JMA XML parser enforces `<Control><Status> == "通常"`, discarding `"訓練"` (drill) and `"試験"` (test) telegrams.

## Test & Lint

```bash
uv run pytest -v
uv run ruff check .
```

## Disclaimer

### Data Source's Terms and Conditions

This script uses [Public XML Feed from JMA](https://xml.kishou.go.jp/xmlpull.html) and [JMA Multilingual Dictionary](https://www.data.jma.go.jp/developer/multilingual.html).

Terms and Conditions for all informations are applied correspondingly to theirs.

### Always refer reliable, primary source for critical applications/situations

Although this script uses data from JMA (Japan Meteorological Agency)'s Public service,
no certainty nor reliability is guaranteed by any means.

Use reliable source directly for any critical applications and/or situations:
  - [JMA Official Website](https://www.jma.go.jp/bosai/#lang=en)
  - [NHK World Japan: National Weather Forecast](https://www3.nhk.or.jp/nhkworld/news/weather/)
  - [NHK AM/FM Broadcast Frequency List](https://www.nhk.or.jp/radio/info/frequency.html)

### License

This script is licensed under GNU GENERAL PUBLIC LICENSE Version 3 (GPLv3).
Refer LICENSE for full text.

### General Terms

Nobody is responsible for any bricked devices, dead SD cards, thermonuclear wars, or for you getting fired because the weather forecast provided by this service turned out to be wrong and you forgot to bring an umbrella on a rainy day. Nor are we responsible if you end up drenched in sweat during dangerously hot summer weather. (Seriously, be careful out there!)
