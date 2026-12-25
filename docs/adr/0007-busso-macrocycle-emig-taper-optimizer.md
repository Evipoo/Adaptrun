# ADR-0007: Busso (2003) Macrocycle Optimizer & Emig–Peltonen (2020) Endurance Projection

- **Status:** Partially superseded (2026-12-25, Split 3 Option A). The Busso recursion, deload/build modulation, coordinate-search taper optimizer, and priors file are removed (`backend/season.py` uses the unified static `TAPER_SHARES` table). Only `compute_emig_endurance_factor()` (moved to `backend/periodization.py`) and anchored CS race-day projections remain active.
- **Date:** 2026-12-22
- **Related:** ADR-0004 (Overload Risk Index), ADR-0006 (Progression Memory, $D'$ Sizing & Assessments), ADR-0008 (Need-Triggered Recovery), ADR-0012 (Daily Load Allowance)

## Context

Prior to Phase 4, `build_periodization_plan()` used fixed arithmetic progression rules (`+8%/wk` cap), a rigid `3:1` deload depth (`0.78×`), and static taper tables (`0.74/0.58` for 2-week tapers, `0.80/0.65/0.50` for 3-week tapers). Meanwhile, `project_race_day_fitness_and_times()` ran a linear Coggan PMC EWMA forward simulation without modeling time-varying fatigue sensitivity under sustained training load or reporting an endurance-factor ($E_l$) readiness metric on race day.

## Decision

1. **Offline GoldenCheetah OpenData Calibration (archived at `research/archive/fetch_goldencheetah.py`, `research/archive/calibrate_busso_priors.py`):**
   - Filtered real GoldenCheetah OpenData running subset (`data/goldencheetah/activities.csv/activities.csv`, supporting both flat/nested Kaggle CSVs and OSF `osf.io/6hfpz` ZIP/JSON archives) strictly to `sport == "Run"`, `workout_time >= 900s`, `total_distance >= 2.0 km`, `4.0 < average_speed < 26.0 km/h`, and athletes with `>= 30` runs over `>= 90 days`.
   - Cohort counts: **2,398,134** total activities, **238,742** runs, **1,021** qualifying runners (**192,560** runs, **158,465** HR-bearing runs).
   - 5-fold athlete-grouped CV across **240** richest HR-bearing runners comparing Busso (2003) variable fatigue gain vs. constant-gain Banister ($k_3 = 0$) on athlete-standardized aerobic efficiency (`EF`): `oos_busso_rmse = 0.82879` vs. `oos_banister_rmse = 0.82880` (`0.00000` R² lift).
   - Because Busso added no out-of-sample predictive lift over constant-gain Banister and the calibration contained literal overrides / grid-bound time constants, the Busso optimizer module and `backend/priors/busso_emig_priors.json` were **deleted on 2026-12-25** (Split 3 Option A).
2. **Replacement — Static Taper Table & Retained Emig–Peltonen $E_l$:**
   - **Unified static taper table (`backend/season.py`):** `TAPER_SHARES = {2: (0.78, 0.63), 3: (0.80, 0.68, 0.57)}` with `RACE_WEEK_SHARE = 0.50` and distance-based `POST_RACE_SHARES_BY_WEEKS` unified across A and B races.
   - **Emig & Peltonen (2020) endurance factor (`compute_emig_endurance_factor()` in `backend/periodization.py`):** Retained as a display-only metric $E_l = \exp(0.1 / \gamma_l)$ on Plan & Races race-day projections alongside strictly anchored Critical Speed (`cs_gain_pct == 0.0`).
   - **Removed UI & payload keys:** `Busso Readiness %` strip and `busso_*` projection keys were removed from `backend/schedule.py`, `frontend/js/plan.js`, and `frontend/js/charts.js`.

## Consequences & Verified Invariants

- **Zero new runtime dependencies:** `requirements.txt` remains Termux/Android safe.
- **Honest empirical status:** Busso variable-gain recursion was retired after showing `0.00000` OOS R² lift over constant-gain Banister and containing manual overrides; calibration scripts are preserved in `research/archive/` for historical provenance only.
- **Anchored CS preserved:** `project_race_day_fitness_and_times()` keeps `cs_gain_pct == 0.0` alongside the retained Emig–Peltonen $E_l$ indicator.
