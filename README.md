# AdaptRun Engine v5.13.0

Self-hosted, local-first $N=1$ adaptive running training platform built with **FastAPI**, **SQLite (WAL mode)**, **Docker**, and a **6-tab modular vanilla JavaScript / Chart.js Progressive Web App (PWA)**.

## Core Architecture & Capabilities

- **Daily Plan From A Running Allowance (`backend/daily_plan.py`, `backend/allowance.py`, `backend/sessions.py`):** Every morning it plans the next 14 days from a load balance that refills daily and running spends. Hard limits come first: your day settings, a 10% single-run step, 7-day injury risk, rest and post-race rules. Hard days become threshold, VO2max, tempo or hill sessions by phase and recency (ADR-0012).
- **Season & Race Projection (`backend/season.py`, `backend/race_need.py`, `backend/periodization.py`):** Sets phases, tapers and post-race recovery, works out the weekly peak and longest run a race asks for, and projects elevation-adjusted race times. Weeks beyond the next 14 days are a likely range.
- **Physiology, Biometrics & Empirical N=1 Calibration (`backend/physiology.py`, `backend/sanitizer.py`):**
  - Banister EWMA Systemic Load (CTL/ATL/TSB) with dynamic seeding and multi-sport vs. running/lower-body-strength mechanical separation.
  - Chronic/acute running load ratios (`CTL`/`ATL`/`TSB`) for the Overload Risk Index (`is_calibrated: false`), $O(N)$ rolling 90-day athlete-relative strength & long-run baselines, additive fatigue scoring with collinear load capping, subjective Intervals.icu wellness distress (`feel`, `soreness`, `fatigue`), and Progressive Return-to-Run Gates.
  - 2-Parameter Hyperbolic Critical Speed ($CS + D'$) fed by whole runs, embedded intervals/laps, and synced Intervals.icu `GET /pace-curves`.
  - Complete 9-archetype automated compliance loop with 14-day adherence cue and non-destructive empirical N=1 floor suggestions.
- **Intervals.icu Two-Way Sync, Solar WBGT Weather & Unified Backtester (`backend/intervals_client.py`, `backend/scheduler.py`, `backend/weather.py`, `backend/backtester.py`):**
  - Thread-safe FastAPI lifespan scheduler with exponential error backoff (`5m -> 15m -> 30m`), morning catch-up window (`[auto_sync_hour, 10:00)`), 30-minute late-biometrics retry until 09:00, optional multi-day (`1d / 3d / 7d`) idempotent watch sync (`GET/PUT/POST/DELETE`), and optional `RACE_A/B/C` calendar import.
  - Cross-source fuzzy deduplication across Intervals.icu and Garmin CSV exports with manual RPE/niggle and state-tag preservation.
  - Open-Meteo hourly solar outdoor WBGT forecasting (`shortwave_radiation` + `wind_speed_10m`, shade fallback when unavailable) with failure caching and single-threshold WBGT `HR_ONLY` fallback (`22.3°C` default).
  - Single-source-of-truth Walk-Forward Cross-Validation backtester inheriting live calibration `EngineConfig` and invoking `evaluate_injury_risk()` (Overload Risk Index, `is_calibrated: false`).

## Quick Start (Local)
```bash
pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
# Open http://localhost:8000
# Optional: set ADAPTRUN_DEMO=1 on an empty database to seed a 730-day demo dataset
```

## Quick Start (Docker)
```bash
cp .env.example .env
docker compose up --build -d
```

## Quick Start (Windows)
- **Guided Installer:** Double-click `Install-AdaptRun.bat` to detect or install Python 3.11+, set up an isolated `.venv`, and create Desktop/Start Menu shortcuts.
- **Portable Launcher:** Double-click `start-windows.bat` to run directly in-place at `http://127.0.0.1:8000`.
- See `WINDOWS-INSTALL.md` for updater (`update-windows.bat`), uninstaller (`uninstall-windows.bat`), and `.ps1` shim details.

## Quick Start (Android / Termux)
- **Personal (this device only):** `curl -fsSL https://raw.githubusercontent.com/Evipoo/Adaptrun/main/install-termux.sh | bash -s -- --local`
- **Home server (phone + desktop share one AdaptRun):** run the same line with `--server` on an always-on tablet or phone. It listens on your network with an access token, restarts itself if it crashes, and starts on boot via Termux:Boot. Follow `ANDROID-SERVER.md` for the step-by-step setup, including the Android 13 battery and background-process settings.

## Security & Environment Variables
The API has no user accounts. By default both Quick Starts listen on localhost only, enforce `TrustedHostMiddleware`, and validate `Origin`/`Sec-Fetch-Site` on mutating `/api/*` requests even when `ADAPTRUN_AUTH_TOKEN` is unset. If you expose the port to a LAN or the internet, set `ADAPTRUN_AUTH_TOKEN` in `.env` (the UI will prompt for it once).

- **`ADAPTRUN_DEMO=1`:** Opt-in flag to populate a 730-day synthetic multi-sport demo dataset on an empty database (default startup stays empty).
- **`ADAPTRUN_ALLOW_LAN_WEBHOOKS=1`:** Opt-in flag allowing outbound notification webhooks to reach RFC1918/ULA/Tailscale (`100.64/10`) private addresses; loopback, metadata, `0.0.0.0/8`, multicast, and 3xx redirects are always blocked.
- **Scrubbed SQLite backups:** Downloaded and rolling SQLite backups (`create_sqlite_backup(..., scrub_secrets=True)`) strip plaintext `intervals_api_key` and `notification_webhook_url` and `VACUUM` freed pages. Restoring a backup onto a new instance preserves live secrets if set; otherwise re-enter your API key (and webhook URL) in **System**.

## Run Automated Regression Tests
```bash
pip install -r requirements-dev.txt
pytest -q -m "not browser" --tb=short
```
