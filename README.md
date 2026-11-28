# VayuCommand NCR (demo mode, no credentials needed)
## Windows quick start
1. Install Python 3.10+ (tick "Add python.exe to PATH").
2. Double-click **start.bat**. First run creates `.venv` and installs dependencies (internet needed, a few minutes); the browser opens automatically at http://localhost:8000 once the forecast models finish training (~30 s).
3. Sign in with a demo account, password `vayu@demo` (admin / officer_priya for the Demo Scenario page).
- `start-dev.bat` = same with auto-reload; `run-tests.bat` = core tests. Optional settings: edit `.env` (created on first run). To reinstall dependencies, delete the `.venv` folder.

## What's in the UI
- **Map & 3D** (home): live OpenStreetMap (Leaflet) with ward colours, sensors and citizen reports; a time slider (now to +72 h, with play); **geofences** (Turf.js buffers) that turn red and animate when a ward is forecast "very poor", with a count of sensors/reports inside; and a **3D fence view** (Three.js + OrbitControls) with extruded ward blocks, translucent fence walls and an OSM ground texture.
- Forecast, Actions (guided demo + tasks), Reports, Network & settings.
- Needs internet in the browser for Leaflet/Three.js/Turf (unpkg CDN) and OpenStreetMap tiles. Without it, the rest of the app still works and the map/3D areas show a message.
- Speed: forecasts and ward snapshots are cached per world state (page loads went from ~2 s to a few ms).

## Other platforms
Run: `cd backend && pip install -r requirements.txt && uvicorn app.api:app --reload` -> open http://localhost:8000 (UI) or /docs (API).
Docker: `docker build -t vayucommand . && docker run -p 8000:8000 vayucommand`
Login: pick a demo account on the sign-in screen (password `vayu@demo`). Use admin/officer for the Demo Scenario page.
Tests (merged tested core): `cd backend && PYTHONPATH=. python3 tests/test_core.py` (16 pass).
Layout: backend/app (API, sim, forecast, impact, sensors, ops, attribution...), backend/app/vayu_core (tested core: forecasting pipeline, 4 rules, SOP/complaint workflows), frontend/index.html (no build step).
Status: fixed /api/zones/geojson 500 (duplicate `name` key) and a duplicated block in api.py; all GET endpoints and the demo auto-run flow were exercised directly (FastAPI itself and the browser UI were not run in the build sandbox).
Not built: PostgreSQL/PostGIS schema, MQTT bridge, real MapLibre basemap (map is an SVG of an illustrative hex grid), live-mode data validation.
All demo data is SYNTHETIC; zones are NOT official MCD ward boundaries.
