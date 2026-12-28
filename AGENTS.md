# AdaptRun

FastAPI + SQLite + vanilla ES-module running coach (`Evipoo/Adaptrun`) synced with Intervals.icu and Open-Meteo.

## Run & test

- Local server: `uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1`
- Live Docker container: `docker compose up --build -d` (`backend/` and `frontend/` are baked into `adaptrun-engine` on `127.0.0.1:8000`; rebuild after verified changes)
- Tests: run the full non-browser suite (`pytest -q -m "not browser" --tb=short`, ~75s) rather than guessing a subset; add `pytest -q -m browser --tb=short` (~18s) after `frontend/` changes.

## Codebase map

- `backend/` — Python engine & API:
  - **API, sync & storage:** `main.py` (FastAPI routes, lifespan, CSRF/TrustedHost guards), `engine_service.py` (shared 4-entry single-flight LRU state), `database.py` (SQLite schema/migrations/backups), `intervals_client.py` (Intervals.icu & Garmin CSV), `scheduler.py`, `config.py`, `models.py`
  - **Daily plan engine (ADR-0012, the only engine):** `schedule.py` (`assemble_adaptation_bundle()`, the single result every route reads), `daily_plan.py`, `allowance.py`, `race_need.py`, `plan_risk.py`, `season.py`, `sessions.py`, `plan_history.py`, `plan_checks.py`, `recovery.py`, `long_run.py`, `post_race.py`
  - **Physiology, prescription & simulation:** `physiology.py`, `periodization.py`, `injury_risk.py`, `progression.py`, `hr_zones.py`, `planner.py`, `selector.py`, `weather.py`, `mobility.py`, `gpx_pacing.py`, `backtester.py`, `sanitizer.py`
- `frontend/` — Vanilla ES-module SPA (`index.html`, `styles.css`, `app.js`, `js/*.js`); exclude `frontend/vendor/` from searches and reads.
- `tests/` — pytest modules (`-m browser` for Playwright UI tests).
- `research/` — `replay_daily_plan.py` and `archive/` (historical scripts).
- `docs/` — live design specs, `audit/physiology-evidence.md`, `adr/`, and `agents/`; root `GLOSSARY.md` (in place of `CONTEXT.md`) and `FEATURES.md`. Do not read `docs/archive/` as current behavior.

## Read before editing

| Touching | Read first |
| --- | --- |
| Heat, WBGT, acclimation, weather ingest (`weather.py`, heat paths in `planner.py` / `hr_zones.py`) | `docs/adr/0003-true-hadley-wbgt-heat-model.md` (solar WBGT, supersedes ADR-0001) |
| Overload Risk Index, weekly vert/loss caps (`injury_risk.py`, `physiology.py`) | `docs/adr/0004-probabilistic-injury-risk-model.md` |
| Progression memory, $D'$ rule table, assessments (`progression.py`, `planner.py`) | `docs/adr/0006-progression-memory-dprime-sizing-assessments.md` |
| HR zones, LT1/LT2, Pa:Hr decoupling (`hr_zones.py`, `frontend/js/hr_zones.js`) | `docs/lthr-hr-zones-design.md` |
| Physiology metrics, CS, load caps (`physiology.py`, `periodization.py`, `sanitizer.py`) | `docs/audit/physiology-evidence.md` |
| Daily distances, growth, recovery, long runs, season (`daily_plan.py`, `allowance.py`, `race_need.py`, `season.py`, `sessions.py`, `recovery.py`, `long_run.py`, `plan_checks.py`) | `docs/daily-load-allowance-design.md`, then `docs/adr/0012-daily-load-allowance-replaces-weekly-targets.md` |
| Recovery after long races (`post_race.py`) | `docs/adr/0010-shared-post-race-recovery-and-hard-session-hold.md` |
| Rep-split debrief, quality-load (TSS) modifier | `docs/adr/0002-rep-split-debrief-opt-in-tss-modifier.md` |
| Stretches / mobility (`mobility.py`, `frontend/js/mobility.js`, `stretch_*.js`) | `docs/stretches-rework-design.md` |
| Drawers, info tooltips, glossary UI (`frontend/js/glossary.js`, `app.js`, `styles.css`) | `docs/ui-progressive-disclosure-spec.md` |

## Working conventions

- **Search before reading large files:** Locate symbols with `rg -n` / `grep -n` and read targeted slices (<= 150 lines) in large files (`main.py`, `physiology.py`, `periodization.py`, `hr_zones.py`, `intervals_client.py`, `planner.py`, `database.py`, `daily_plan.py`, `frontend/styles.css`, `FEATURES.md`).
- **Keep command output compact:** Use `-q --tb=short` on pytest, narrow search paths, and exclude `frontend/vendor/`.
- **Docs & issue conventions:** Load `GLOSSARY.md` (`docs/agents/domain.md`) and `FEATURES.md` on demand; follow `docs/agents/issue-tracker.md` and `docs/agents/triage-labels.md` for GitHub issues.
