# AdaptRun

FastAPI + SQLite + vanilla ES-module running coach (`Evipoo/Adaptrun`) synced with Intervals.icu and Open-Meteo.

## Run & test

- Local server: `uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1`
- Live Docker container: `docker compose up --build -d` (rebuilds `adaptrun-engine` on `127.0.0.1:8000`; `backend/` and `frontend/` are baked into the image, so rebuild after verified code changes so the live app updates immediately)
- Scoped test run first: `pytest tests/test_<area>.py -q --tb=short`
- Full suite (before finishing): `pytest -q --tb=short`

## Codebase map

- `backend/` — Python engine & API:
  - `main.py` (~2.4k lines): FastAPI app, API routes, lifespan, manual sync, security/CSRF/TrustedHost guards
  - `engine_service.py` (~290 lines): shared 4-entry single-flight LRU engine-state service used by both `main.py` and `scheduler.py`
  - Daily plan, the only engine (ADR-0012): `schedule.py` (~615 lines, `assemble_adaptation_bundle()`, the single result every route reads; calendar), `daily_plan.py` (~1.4k lines, plans 14 days), `allowance.py` (~400 lines, balance, proportional fatigue brake, smooth break decay/comeback), `race_need.py` (~110 lines), `plan_risk.py` (~200 lines), `season.py` (~240 lines, phases, unified static `TAPER_SHARES`, distance-scaled post-race weeks), `sessions.py` (~460 lines, plan days to workouts), `plan_history.py` (~110 lines, stored `daily_plans`, missed runs), `plan_checks.py` (~155 lines, shared `plan_problems()` oracle)
  - `periodization.py` (~1.1k lines): race and course helpers, volume estimates, pacing plan, race-day projection, `compute_emig_endurance_factor()`
  - `physiology.py` (~3.1k lines): ACWR/weekly vert-loss caps, fatigue, inverse-time CS OLS, wellness & readiness metrics, vitals distributions, heat acclimation
  - `injury_risk.py` (~510 lines): uncalibrated Overload Risk Index (`is_calibrated: false`), `chronic_capacity_ratio`, Frandsen spike knots (ADR-0004)
  - `progression.py` (~485 lines): 28d block progression memory, $D'$-profile rule-table sizing, bottleneck profile, assessment readiness (ADR-0006)
  - `hr_zones.py` (~2.3k lines): empirical LT1/LT2 HR zones (bracket-edge LT1, maximality LT2 gate), stream scrubbing, regression Pa:Hr decoupling
  - `intervals_client.py` (~1.8k lines): Intervals.icu REST client, Garmin CSV import, streams & HR curves
  - `planner.py` (~1.6k lines): daily workout prescription, adaptation & unified WBGT heat scaling
  - `database.py` (~1.7k lines): SQLite schema (10 tables incl. `daily_plans`), `PRAGMA user_version = 2` ordered migrations, `BEGIN IMMEDIATE` upserts, scrubbed atomic backups/restores
  - `selector.py` (~380 lines): athlete state vector, stimulus recency, week progress, risk-aware strain helper
  - `recovery.py` (~80 lines): recovery debt, read by the fatigue brake (ADR-0008)
  - `long_run.py` (~60 lines): long-run limits (`MAX_KM = 35.0`), 10% step, unified A/B `post_race_recovery_weeks()` (ADR-0009)
  - `post_race.py` (~75 lines): recovery gate and hard-session hold after races of 40 km or more (ADR-0010)
  - `mobility.py` (~900 lines), `scheduler.py` (~965 lines), `weather.py` (~1.0k lines, solar outdoor WBGT), `config.py` (~955 lines, `_BOUNDS`, `ENGINE_KEYS`)
  - `gpx_pacing.py` (~570 lines), `backtester.py` (~365 lines), `sanitizer.py` (~335 lines), `models.py` (~175 lines)
- `research/` — `replay_daily_plan.py` (uses `backend/plan_checks.py`) and `archive/` (historical calibration/fetch scripts; see `research/archive/README.md`)
- `frontend/` — Vanilla ES modules:
  - `index.html`, `styles.css` (~1.5k lines), `app.js` (~740 lines): SPA shell & coordinator
  - `js/`: tab modules (`today.js`, `calendar.js`, `charts.js`, `hr_zones.js`, `plan.js`, `mobility.js`, `system.js`, `lab.js`, `risk_settings.js`, `daily_plan.js`, `stretch_figure.js`, `stretch_diagrams.js`, `glossary.js`), `state.js`, `api.js`
  - `vendor/`: third-party bundles (exclude from searches and reads)
- `tests/` — pytest modules named by feature/version (e.g., `test_v5120_empirical_hr_zones.py`, `test_periodization_calendar.py`, `test_physiology_sanitizer.py`, `test_planner_selector.py`, `test_sync_database_scheduler.py`, `test_api_integration.py`)
- `docs/` — live design specs (`daily-load-allowance-design.md`, `lthr-hr-zones-design.md`, `stretches-rework-design.md`, `ui-progressive-disclosure-spec.md`), `audit/physiology-evidence.md`, `adr/`, `agents/`; root `GLOSSARY.md` and `FEATURES.md`. `docs/archive/` is finished history — don't read it as current behaviour.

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
