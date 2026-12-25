# ADR-0012: A Daily Load Allowance Replaces Weekly Targets

- **Status:** Accepted (amended 2026-12-25)
- **Date:** 2026-12-23
- **Supersedes:** ADR-0005 (rolling horizon optimizer), ADR-0007's Busso recursion/taper search, ADR-0008 sections on scheduled recovery periods and the plateau notice, ADR-0009's week allocation, ADR-0011's volume allocator, optimizer, and inverse-logit risk budget
- **Keeps:** ADR-0003 (solar WBGT heat model), ADR-0004 (Overload Risk Index), ADR-0006 (progression memory, $D'$ rule table, and tests), ADR-0007's Emig–Peltonen $E_l$ indicator, ADR-0008's recovery debt and strain detector, ADR-0009's 10% long-run step and 35 km cap, ADR-0010 (post-race recovery), ADR-0011's risk ceiling and `chronic_capacity_ratio`
- **Design:** `docs/daily-load-allowance-design.md`

## Context

The planner set a weekly distance and divided it over the days. Growth and recovery came in weekly steps, and a changed day had to be repaired inside its week. The daily allowance plan was built beside it as an opt-in.

Two engines meant two answers to "what do I run today?". The owner asked for a full switch, without the four-week side-by-side trial the design had called for.

## Decision

1. **One engine, shared service.** `build_daily_plan()` sets the kind and distance of each of the next 14 days. Today, the schedule, calendar, watch, prescriptions, simulator and race projection all read that plan through `assemble_adaptation_bundle()` in `backend/schedule.py`, invoked via the shared `backend/engine_service.py` by both `backend/main.py` and `backend/scheduler.py` (4-entry LRU cache, single-flight per-key locks, identical horizon config).
2. **Weeks are a result.** `backend/season.py` decides only phases, the unified static taper (`TAPER_SHARES`: 2w `(0.78, 0.63)`, 3w `(0.80, 0.68, 0.57)`), and distance-scaled post-race weeks (`POST_RACE_SHARES_BY_WEEKS`). Weekly distances are the sum of the days, and become a range beyond 14 days.
3. **No recovery weeks are booked.** The proportional fatigue brake (`backend/allowance.py`), sustained strain (`STRAIN_SUSTAINED`), and daily readiness make days lighter when needed.
4. **The plan sets the size, `backend/sessions.py` sets the content.** It turns a hard day into threshold, VO2max, tempo, hills or a due test, based on phase, recency and the athlete's limiter. It never changes the distance, except to shorten a session after a failed one.
5. **Safety comes last and can only reduce.** Today's readiness gates still run on the finished day. Caution does not shorten a long run that the plan already kept inside the risk limits.
6. **No switch in settings.** To go back, revert the commit. Stored daily plans live in the SQLite `daily_plans` table (initialized in `database.py:init_db()`; legacy weekly settings are retained only as one-way read migrations in `apply_persisted()`).

Four faults found while wiring it up were fixed:

- A strained morning was shortened twice on the same day.
- A fixed day stayed fixed after the athlete swapped it or changed its limit.
- A hard session could be planned on a caution day.
- A run could be planned on a day whose risk already called for rest.

## What disappears

- Automatic medium-long runs, back-to-back runs, race-pace finishes in long runs. Medium-long and back-to-back sessions can still be picked by hand.
- Build rate, starting volume and plateau settings, and the mileage hold for low compliance. Risk tolerance sets growth speed.
- Moving sessions to cooler days. Heat still adjusts paces.

## Consequences

- **Audit remediation (2026-12-25):** The original replay's "3 hard days in 240" exposed the binary fatigue-brake limit cycle. `backend/allowance.py` now uses sustainable `WEEKLY_GROWTH` rates (`2.5%–6.5%`), proportional brake scaling (no wearable bonus), recalibrated `RECOVERY_DEBT_LIMITS`, and risk-gated `weekly_km(refill, n_hard)` pricing. `plan_problems()` lives in `backend/plan_checks.py` and is shared by `research/replay_daily_plan.py` and `tests/`.
- Growth and brake values are judgement, not published thresholds. The side-by-side comparison was skipped, so real use is the first test on an athlete.
- The replay (`research/replay_daily_plan.py`) checks limits, not injury outcomes.
