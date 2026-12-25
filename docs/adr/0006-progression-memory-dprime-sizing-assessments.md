# ADR-0006: Block Progression Memory, $D'$-Profile Sizing, Bottleneck Scoring & Automated Assessments

- **Status:** Accepted (amended 2026-12-25; horizon orchestration superseded by [ADR-0012](0012-daily-load-allowance-replaces-weekly-targets.md))
- **Date:** 2026-12-21
- **Related:** ADR-0002 (Rep-Split Debrief Opt-In TSS Modifier), ADR-0004 (Overload Risk Index), ADR-0012 (Daily Load Allowance)

## Context

After Phases 1 and 2, three core coaching loops remained static or disconnected from daily prescription:

1. `backend/planner.py` stepped interval prescriptions using discrete `run_ctl` cutoffs (`50`/`55`/`60`) with no memory of recent execution quality.
2. Empirically fitted anaerobic reserve `d_prime_m` (`HYPERBOLIC_2P`) was unused when sizing `VO2MAX` and `HILL_REPS` intervals.
3. Diagnostic signals (`compute_aerobic_efficiency_trend`, `compute_durability_profile`) were display-only, and Critical Speed / `v_m` calibration waited passively for accidental PRs.

## Decision

Introduce a pure-Python stdlib module (`backend/progression.py`) wired into `planner.py`, `selector.py`, `sessions.py`, `daily_plan.py`, `periodization.py`, and progressive-disclosure UI:

1. **Block Progression Memory (`compute_progression_memory`):**
   - Rolling 28-day history per family (`THRESHOLD`, `VO2MAX`, `TEMPO_Z3`, `HILL_REPS`) using rep-split debrief verdicts, duration completion ratio, and non-heat-confounded `pa_hr_decoupling`.
   - `STEP_UP` (`+10%` work-set scaling via `_apply_q_work_scale()`), `HOLD` (`1.00×`, mild fade / 75–90% completion / 6–7% drift), `CONSOLIDATE` (`0.90×`, moderate/severe fade / `<75%` completion / `>=7%` drift), or `BASELINE` (`1.00×`, `has_history=False` cold-start fallback).
   - Coordinated with ADR-0002 opt-in `quality_tss_scale` via `min(prog_scale, q_tss_scale)` so quality volume is never double-cut.
2. **$D'$-Profile Interval Sizing Rule Table (`compute_d_prime_interval_sizing`):**
   - Replaces the earlier Skiba cycling-watts `tau_w` formula (which collapsed when applied to running `m/s × 100`) with a documented pure-heuristic rule table keyed on empirically fitted `d_prime_m` (`cs_model == "HYPERBOLIC_2P"`, neutral fallback when uncalibrated):
     - **Low / Diesel (`D' <= 140 m`):** `VO2MAX` `3m / 3m`, `HILL_REPS` `45s / 2m`.
     - **Balanced (`140 m < D' < 230 m`):** `VO2MAX` `4m / 3m`, `HILL_REPS` `60s / 2m`.
     - **High / Anaerobic (`D' >= 230 m`):** `VO2MAX` `5m / 3–4m` (in Build/Peak), `HILL_REPS` `75s / 3m` (outside Taper/Recovery).
3. **$v_m$ vs. $E_l$ Bottleneck Profile (`compute_bottleneck_profile`):**
   - Retains the active selector nudges for `ENDURANCE_LIMITED` vs `SPEED_LIMITED` vs `BALANCED` / `INSUFFICIENT_DATA`; the 4 unread nudge keys (`MEDIUM_LONG_RUN`, `LONG_RUN`, `RACE_PACE_LONG`, `EASY_STRIDES`) were removed in S7.
4. **Automated Fitness Assessments (`ASSESSMENT_6M_MAS` & `ASSESSMENT_3K_CS`):**
   - Persisted `auto_schedule_assessments: bool = True` toggle in `backend/config.py` and Lab Calibration (`#calAutoAssessments`).
   - Tracks staleness (`>45d`) of short (`2–8.5m`, `v_m`/MAS) and long (`9.5–40m`, CS/`E_l`) model anchors. Persisted `pace_curves` rows now store `activity_id` and `activity_date`, leaving `age_days=None` for undated curve points while preserving the 45-day fetch staleness check.
   - Strictly gated behind established base (`>=8` runs in 45d spanning `>=14d`, `ctl >= 25`), GREEN readiness, outside Taper/Recovery/RTR/post-race, `>14d` before A/B races, cool weather (`wbgt_c < 18.3°C` and `pace_penalty_pct <= 1.0%`), and `>=28d` cooldown.
   - `sessions.py` / `daily_plan.py` enforce `<=1` assessment per 14-day horizon and single-source Day `0..13` parity across Dashboard, Calendar, `/api/simulate`, and Intervals.icu push. Calibration/assessment builders emit uncapped/model-targeted maximal efforts bounded by `<= dur_cap` and defer to `EASY_AEROBIC` in heat.
5. **Progressive-Disclosure UI:**
   - Zero new open cards on Today (`.progression-meta-box` inside existing collapsed `Why This Workout & Gates` drawer).
   - Lab tab adds **Performance Bottleneck & Assessments** card + `#calAutoAssessments` toggle + 4 glossary tooltips (`progression_memory`, `d_prime_sizing`, `bottleneck_profile`, `assessment_freshness`).

## Consequences & Verified Invariants

- **Zero new runtime dependencies:** `requirements.txt` remains Termux-safe (runtime deps only; `pytest` moved to `requirements-dev.txt`).
- **Cold-start safe:** sparse histories and uncalibrated CS models cleanly fall back to `BASELINE` / `BALANCED` / `not due`.
- **Single-source parity:** assessments and progression metadata flow identically through `assemble_adaptation_bundle()` in `backend/schedule.py`.
