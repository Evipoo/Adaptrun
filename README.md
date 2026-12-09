# AdaptRun Engine v5.12.0

Self-hosted, local-first $N=1$ adaptive running training platform built with **FastAPI**, **SQLite (WAL mode)**, **Docker**, and a **6-tab modular vanilla JavaScript / Chart.js Progressive Web App (PWA)**.

## Core Architecture & Capabilities

- **Constraint-Driven Autonomous Workout Selector (`backend/selector.py`):** Evaluates 9 running archetypes (`REST`, `EASY_AEROBIC`, `EASY_STRIDES`, `TEMPO_Z3`, `HILL_REPS`, `THRESHOLD`, `VO2MAX`, `LONG_RUN`, `RACE_PACE_LONG`) plus `RACE_EXECUTION` against per-day flexible constraints (`AUTO`, `PIN_LONG_RUN`, `PIN_SPEEDWORK`, `PIN_EASY`, `UNAVAILABLE`) and per-day duration caps, 48-hour hard/long spacing, 1-day pin lookahead, strides recency guard, 80/20 Training Intensity Distribution (TID) polarization guard, intra-week volume budgeting, and transparent candidate score breakdowns.
- **Closed-Loop Progressive Periodization & Trail/Ultra Specificity (`backend/periodization.py`, `backend/planner.py`):** Anchors 104-week macrocycles to actual 28-day rolling mileage (with monotonic post-layoff handling) and personal 60-day median `rTSS/km`, couples active week `target_km` and `target_vert_m` into daily workout durations and trail vertical gain cues without double-tapering, raises Long Run caps to 180 min (Marathon) and 210 min (Ultra) with Ultra Peak back-to-back follow-ups, and projects GAP-adjusted race times ($d_{\text{eff}} = d_{\text{km}} + (\text{elevation\_gain\_m} / 100) \times 0.8$) incorporating 90-day `Pa:Hr` durability.
- **Physiology, Biometrics & Empirical N=1 Calibration (`backend/physiology.py`, `backend/sanitizer.py`):**
  - Banister EWMA Systemic Load (CTL/ATL/TSB) with dynamic seeding and multi-sport vs. running/lower-body-strength mechanical separation.
  - Floored Systemic ACWR, uncoupled 7d/21d Mechanical ACWR, $O(N)$ rolling 90-day athlete-relative strength & long-run baselines, additive fatigue scoring with collinear load capping, subjective Intervals.icu wellness distress (`feel`, `soreness`, `fatigue`), and Progressive Return-to-Run Gates.
  - 2-Parameter Hyperbolic Critical Speed ($CS + D'$) fed by whole runs, embedded intervals/laps, and synced Intervals.icu `GET /pace-curves`.
  - Complete 9-archetype automated compliance loop with 14-day adherence auto-throttle and non-destructive empirical N=1 floor/ramp suggestions.
- **Intervals.icu Two-Way Sync, Hourly Weather & Unified Backtester (`backend/intervals_client.py`, `backend/scheduler.py`, `backend/weather.py`, `backend/backtester.py`):**
  - Thread-safe FastAPI lifespan scheduler with exponential error backoff (`5m -> 15m -> 30m`), morning catch-up window (`[auto_sync_hour, 10:00)`), 30-minute late-biometrics retry until 09:00, optional multi-day (`1d / 3d / 7d`) idempotent watch sync (`GET/PUT/POST/DELETE`), and optional `RACE_A/B/C` calendar import.
  - Cross-source fuzzy deduplication across Intervals.icu and Garmin CSV exports with manual RPE/niggle and state-tag preservation.
  - Open-Meteo run-hour hourly heat/dew-point forecasting with failure caching and auto `HR_ONLY` fallback.
  - Single-source-of-truth Walk-Forward Cross-Validation backtester inheriting live calibration `EngineConfig` and invoking `_evaluate_readiness_level()`.

## Quick Start (Local)
```bash
pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
# Open http://localhost:8000
```

## Quick Start (Docker)
```bash
cp .env.example .env
docker compose up --build -d
```

## Quick Start (Windows)
- **Guided Installer:** Double-click `Install-AdaptRun.bat` to detect or install Python 3.10+, set up an isolated `.venv`, and create Desktop/Start Menu shortcuts.
- **Portable Launcher:** Double-click `start-windows.bat` to run directly in-place at `http://127.0.0.1:8000`.
- See `WINDOWS-INSTALL.md` for updater (`update-windows.bat`), uninstaller (`uninstall-windows.bat`), and shortcut details.

## Quick Start (Android / Termux)
- **Personal (this device only):** `curl -fsSL https://raw.githubusercontent.com/Evipoo/Adaptrun/main/install-termux.sh | bash -s -- --local`
- **Home server (phone + desktop share one AdaptRun):** run the same line with `--server` on an always-on tablet or phone. It listens on your network with an access token, restarts itself if it crashes, and starts on boot via Termux:Boot. Follow `ANDROID-SERVER.md` for the step-by-step setup, including the Android 13 battery and background-process settings.

## Security
The API has no user accounts. By default both Quick Starts listen on localhost only. If you expose the port
to a LAN or the internet, set `ADAPTRUN_AUTH_TOKEN` in `.env` (the UI will prompt for it once). The SQLite
backup contains your Intervals.icu API key, so treat it as a secret.

## Run Automated Regression Tests
```bash
pytest -v
```
