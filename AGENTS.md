# AdaptRun

FastAPI + SQLite + vanilla ES-module running coach (`Evipoo/Adaptrun`) synced with Intervals.icu and Open-Meteo.

## Run & test

- Local server: `uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1`
- Scoped test run first: `pytest tests/test_<area>.py -q --tb=short`
- Full suite (before finishing): `pytest -q --tb=short`

## Codebase map

- `backend/` — Python engine & API:
  - `main.py` (~2.2k lines): FastAPI app, API routes, lifespan, manual sync endpoint
  - `periodization.py` (~2.9k lines): macro/meso cycle & training calendar planner
  - `physiology.py` (~2.6k lines): ACWR, fatigue, critical speed, wellness & readiness metrics
  - `hr_zones.py` (~1.8k lines): empirical LT1/LT2 HR zones, stream scrubbing, Pa:Hr decoupling
  - `intervals_client.py` (~1.6k lines): Intervals.icu REST client, Garmin CSV import, streams & HR curves
  - `planner.py` (~1.5k lines): daily workout prescription, adaptation & heat scaling
  - `database.py` (~1.2k lines): SQLite schema, migrations, activity/stream/wellness persistence
  - `selector.py` (~1.1k lines): candidate workout selection & readiness gating
  - `mobility.py` (~825 lines), `scheduler.py` (~760 lines), `weather.py` (~670 lines), `config.py` (~600 lines)
  - `gpx_pacing.py` (~440 lines), `backtester.py` (~280 lines), `sanitizer.py` (~270 lines), `models.py` (~140 lines)
- `frontend/` — Vanilla ES modules:
  - `index.html`, `styles.css` (~2.7k lines), `app.js` (~710 lines): SPA shell & coordinator
  - `js/`: tab modules (`today.js`, `calendar.js`, `charts.js`, `hr_zones.js`, `plan.js`, `mobility.js`, `system.js`, `lab.js`), `state.js`, `api.js`
  - `vendor/`: third-party bundles (exclude from searches and reads)
- `tests/` — pytest modules named by feature/version (e.g., `test_v5120_empirical_hr_zones.py`, `test_periodization_calendar.py`, `test_physiology_sanitizer.py`, `test_planner_selector.py`, `test_sync_database_scheduler.py`, `test_api_integration.py`)
- `docs/` — design specs (`lthr-hr-zones-design.md`, `audit/physiology-evidence.md`), `adr/`, `agents/`; root `GLOSSARY.md` and `FEATURES.md` (46 KB)

## Context & file-reading guidelines

- **Search before reading large files:** Core backend modules (`periodization.py`, `physiology.py`, `main.py`, `hr_zones.py`, `intervals_client.py`, `planner.py`, `database.py`, `selector.py`), `frontend/styles.css`, and `FEATURES.md` are 1k–2.9k lines. Locate exact symbols/line numbers with `rg -n` / `grep -n` first, then read only the target slice (<= 150 lines).
- **Keep command output compact:** Prefer `-q --tb=short` on pytest and narrow file paths on searches; exclude `frontend/vendor/`.
- **Load reference docs on demand:** Consult `GLOSSARY.md` for domain terms, `docs/adr/` before changing physiological or sync invariants, and search `FEATURES.md` by heading rather than reading it end-to-end.

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues for evipoo/adaptrun. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` (in place of `CONTEXT.md`) plus `docs/adr/` at the repo root. See `docs/agents/domain.md`.
