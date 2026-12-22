# ADR-0007: Busso (2003) Macrocycle Optimizer & Emig–Peltonen (2020) Endurance Projection

- **Status:** Accepted; its deload and build-modulation decisions are superseded by ADR-0008. The taper search and race-day projection still apply.
- **Date:** 2026-12-22
- **Related:** ADR-0004 (Probabilistic Injury-Risk Model), ADR-0005 (Chained 7-Day Beam-Search MPC), ADR-0006 (Progression Memory, $D'$ Sizing & Assessments)

## Context

Prior to Phase 4, `build_periodization_plan()` used fixed arithmetic progression rules (`+8%/wk` cap), a rigid `3:1` deload depth (`0.78×`), and static taper tables (`0.74/0.58` for 2-week tapers, `0.80/0.65/0.50` for 3-week tapers). Meanwhile, `project_race_day_fitness_and_times()` ran a linear Coggan PMC EWMA forward simulation without modeling time-varying fatigue sensitivity under sustained training load or reporting an endurance-factor ($E_l$) readiness metric on race day.

## Decision

1. **Offline GoldenCheetah OpenData Calibration (`research/fetch_goldencheetah.py`, `research/calibrate_busso_priors.py`):**
   - Filtered real GoldenCheetah OpenData running subset (`data/goldencheetah/activities.csv/activities.csv`, supporting both flat/nested Kaggle CSVs and OSF `osf.io/6hfpz` ZIP/JSON archives) strictly to `sport == "Run"`, `workout_time >= 900s`, `total_distance >= 2.0 km`, `4.0 < average_speed < 26.0 km/h`, and athletes with `>= 30` runs over `>= 90 days`.
   - Cohort counts: **2,398,134** total activities, **238,742** runs, **1,021** qualifying runners (**192,560** runs, **158,465** HR-bearing runs).
   - 5-fold athlete-grouped CV across **240** richest HR-bearing runners comparing Busso (2003) variable fatigue gain vs. constant-gain Banister ($k_3 = 0$) on athlete-standardized aerobic efficiency (`EF`): `oos_busso_rmse = 0.82879` vs. `oos_banister_rmse = 0.82880`.
   - Fitted parameters stored in `backend/priors/busso_emig_priors.json`: `tau_1 = 32.0`, `tau_2 = 7.0`, `tau_3 = 3.0`, `k_1 = 1.0`, `k_2_0 = 0.570841`, `k_3 = 0.0020527`, cohort-derived `k2_ratio_ref = 1.533`, `k2_ratio_cap = 1.983` (`cohort_median_daily_load = 22.26`, `cohort_p95_daily_load = 52.39`).
   - Emig & Peltonen (2020) endurance decay fitted across **321** runners with paired `20–40m` and `>=60m` runs: `gamma_l_median = 0.07513` (`IQR 0.05623–0.10103`), `el_median = 3.7852`.
2. **Pure-Python Macrocycle & Taper Engine (`backend/macrocycle_optimizer.py`):**
   - Implements discrete Busso (2003) recursion ($g_t$, $s_t$, $k_{2,t} = k_{2,0} + k_3 s_t$, $h_t$, $p_t = k_1 g_t - h_t$) with zero third-party dependencies.
   - **Adaptive deload multiplier (`0.72–0.84×`)** driven by `busso_k2_ratio` and the athlete's 5-level `risk_tolerance` (supporting both `VERY_LOW..VERY_HIGH` and descriptive aliases).
   - **Build-step modulation (`0.65–1.05×`)** moderating weekly step size as fatigue-gain sensitivity accumulates while preserving CTL/volume safety caps.
   - **Coordinate-search taper optimizer** (`L = 2` for `<= 65 km`, `L = 3` for `> 65 km`) modeling Mujika & Padilla (2003) intensity-preserving tapering (`>= 95%` fitness retention while volume drops progressively, e.g., `78%/63%` at `52 km/wk` yielding TSB `+19.5` and `79%/67%/58%` at `88 km/wk` ultra volumes).
   - **Emig & Peltonen (2020) endurance factor** $E_l = \exp(0.1 / \gamma_l)$ responding monotonically to weekly volume, 90-day steady `Pa:Hr` drift, aerobic base (CTL), and taper freshness.
3. **Clean Cutover & Horizon Invariance (`backend/periodization.py`):**
   - `build_periodization_plan()` cleanly replaces hardcoded `+8%/wk` step rules, rigid `0.78×` deloads, and static taper tables with cycle-scoped Busso calls, resetting Busso state cleanly after post-race recovery so `16w == 26w == 52w` remain strictly invariant on overlapping weeks.
   - Preserves all overrides/guards (`starting_weekly_km_override`, `single_week_rebound_target_km`, `time_ceiling_km`, `target_peak_km`, `compliance_throttle`, B-race/qualifier recovery multipliers, and `10K < Marathon < Ultra` peak ordering).
4. **Race-Day Projection with Anchored Critical Speed:**
   - `project_race_day_fitness_and_times()` preserves `cs_gain_cap_pct == 0.0`, `cs_gain_pct == 0.0`, and anchored `projected_cs_pace_sec_km` (zero speculative `CTL → CS` gain per `docs/audit/physiology-evidence.md`).
   - Adds `busso_performance_index`, `busso_fatigue_gain_k2`, `busso_readiness_delta_pct`, and `emig_endurance_el` to both `realistic_85` and `ceiling_100` scenarios.
5. **Progressive-Disclosure UI (Plan & Races Only):**
   - Zero new open cards on Today.
   - Adds `.busso-meta-box` in `inspectWeek()`, `.busso-projection-strip` in `renderRaceDayProjection()`, enriched `#macroChart` tooltips, and 3 glossary entries (`busso_model`, `emig_endurance`, `adaptive_taper`).

## Consequences & Verified Invariants

- **Zero new runtime dependencies:** `requirements.txt` remains unchanged (5 packages, Termux/Android safe).
- **Grounded in real athlete data:** no synthetic/fabricated priors; `research/calibrate_busso_priors.py` reproduces `backend/priors/busso_emig_priors.json` directly from `data/goldencheetah/`.
- **Anchored CS preserved:** `test_15_race_day_simulator_has_zero_speculative_cs_gain` passes alongside all macrocycle, horizon invariance, and UI regression tests.
