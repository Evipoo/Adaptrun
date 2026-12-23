# AdaptRun

FastAPI + SQLite + vanilla ES-module running coach (`Evipoo/Adaptrun`) synced with Intervals.icu and Open-Meteo.

## Run & test

- Local server: `uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1`
- Scoped test run first: `pytest tests/test_<area>.py -q --tb=short`
- Full suite (before finishing): `pytest -q --tb=short`

## Codebase map

- `backend/` — Python engine & API:
  - `main.py` (~2.2k lines): FastAPI app, API routes, lifespan, manual sync endpoint
  - Daily plan, the only engine (ADR-0012): `schedule.py` (`assemble_adaptation_bundle()`, the single result every route reads; calendar), `daily_plan.py` (~800 lines, plans 14 days), `allowance.py` (balance, fatigue brake, comeback), `race_need.py`, `plan_risk.py`, `season.py` (phases, taper, post-race weeks), `sessions.py` (plan days to workouts), `plan_history.py` (stored plans, missed runs)
  - `periodization.py` (~1k lines): race and course helpers, volume estimates, pacing plan, race-day projection
  - `physiology.py` (~2.6k lines): ACWR, fatigue, critical speed, wellness & readiness metrics
  - `hr_zones.py` (~1.8k lines): empirical LT1/LT2 HR zones, stream scrubbing, Pa:Hr decoupling
  - `intervals_client.py` (~1.6k lines): Intervals.icu REST client, Garmin CSV import, streams & HR curves
  - `planner.py` (~1.5k lines): daily workout prescription, adaptation & heat scaling
  - `database.py` (~1.2k lines): SQLite schema, migrations, activity/stream/wellness persistence
  - `selector.py` (~400 lines): athlete state vector, stimulus recency, week progress
  - `recovery.py` (~80 lines): recovery debt, read by the fatigue brake (ADR-0008)
  - `long_run.py` (~55 lines): long-run limits and step (ADR-0009)
  - `post_race.py` (~80 lines): recovery gate and hard-session hold after races of 40 km or more (ADR-0010)
  - `mobility.py` (~825 lines), `scheduler.py` (~760 lines), `weather.py` (~670 lines), `config.py` (~600 lines)
  - `gpx_pacing.py` (~440 lines), `backtester.py` (~280 lines), `sanitizer.py` (~270 lines), `models.py` (~140 lines)
- `frontend/` — Vanilla ES modules:
  - `index.html`, `styles.css` (~2.7k lines), `app.js` (~710 lines): SPA shell & coordinator
  - `js/`: tab modules (`today.js`, `calendar.js`, `charts.js`, `hr_zones.js`, `plan.js`, `mobility.js`, `system.js`, `lab.js`, `risk_settings.js`, `daily_plan.js`), `state.js`, `api.js`
  - `vendor/`: third-party bundles (exclude from searches and reads)
- `tests/` — pytest modules named by feature/version (e.g., `test_v5120_empirical_hr_zones.py`, `test_periodization_calendar.py`, `test_physiology_sanitizer.py`, `test_planner_selector.py`, `test_sync_database_scheduler.py`, `test_api_integration.py`)
- `docs/` — design specs (`lthr-hr-zones-design.md`, `audit/physiology-evidence.md`), `adr/`, `agents/`; root `GLOSSARY.md` and `FEATURES.md` (46 KB). `docs/archive/` is finished history — don't read it as current behaviour.

## Read before editing

| Touching | Read first |
| --- | --- |
| Heat, WBGT, acclimation, weather ingest (`weather.py`, heat paths in `planner.py` / `hr_zones.py`) | `docs/adr/0003-true-hadley-wbgt-heat-model.md` (supersedes ADR-0001) |
| HR zones, LT1/LT2, Pa:Hr decoupling (`hr_zones.py`, `frontend/js/hr_zones.js`) | `docs/lthr-hr-zones-design.md` |
| Physiology metrics, CS, load caps (`physiology.py`, `periodization.py`, `sanitizer.py`) | `docs/audit/physiology-evidence.md` |
| Daily distances, growth, recovery, long runs, season (`daily_plan.py`, `allowance.py`, `race_need.py`, `season.py`, `sessions.py`, `recovery.py`, `long_run.py`) | `docs/daily-load-allowance-design.md`, then `docs/adr/0012-daily-load-allowance-replaces-weekly-targets.md` |
| Recovery after long races (`post_race.py`) | `docs/adr/0010-shared-post-race-recovery-and-hard-session-hold.md` |
| Rep-split debrief, quality-load (TSS) modifier | `docs/adr/0002-rep-split-debrief-opt-in-tss-modifier.md` |
| Stretches / mobility (`mobility.py`, `frontend/js/mobility.js`, `stretch_*.js`) | `docs/stretches-rework-design.md` |
| Drawers, info tooltips, glossary UI (`frontend/js/glossary.js`, `app.js`, `styles.css`) | `docs/ui-progressive-disclosure-spec.md` |

Tests: the non-browser suite runs in ~75s (the closed-loop daily-plan tests take most of it), so run all of it (`pytest -q -m "not browser"`) instead of guessing a subset; `-m browser` (~18s) after frontend changes.

## Context & file-reading guidelines

- **Search before reading large files:** Core backend modules (`periodization.py`, `physiology.py`, `main.py`, `hr_zones.py`, `intervals_client.py`, `planner.py`, `database.py`), `frontend/styles.css`, and `FEATURES.md` are 1k–3.3k lines. Locate exact symbols/line numbers with `rg -n` / `grep -n` first, then read only the target slice (<= 150 lines).
- **Keep command output compact:** Prefer `-q --tb=short` on pytest and narrow file paths on searches; exclude `frontend/vendor/`.
- **Load reference docs on demand:** Consult `GLOSSARY.md` for domain terms, `docs/adr/` before changing physiological or sync invariants, and search `FEATURES.md` by heading rather than reading it end-to-end.

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues for evipoo/adaptrun. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` (in place of `CONTEXT.md`) plus `docs/adr/` at the repo root. See `docs/agents/domain.md`.
