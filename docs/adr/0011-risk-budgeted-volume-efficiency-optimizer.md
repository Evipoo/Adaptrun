# ADR-0011: Risk-Budgeted Volume-Efficiency Optimizer

- **Status:** Accepted (2026-12-22); the risk ceiling and chronic capacity ratio still apply. The allocator and optimizer are superseded by ADR-0012
- **Related:** [ADR-0004](0004-probabilistic-injury-risk-model.md) (Probabilistic Injury-Risk Model), [ADR-0005](0005-rolling-horizon-beam-search-optimizer.md) (Chained 7-Day Beam-Search MPC), [ADR-0008](0008-need-triggered-recovery-replaces-3-1-cycle.md) (Need-Triggered Recovery Debt), [ADR-0009](0009-long-run-first-progression.md) (Long-Run-First Progression), [ADR-0010](0010-shared-post-race-recovery-and-hard-session-hold.md) (Post-Race Recovery Hold)

## Context

AdaptRun already scores continuous 7-day injury risk (`backend/injury_risk.py`), solves 14-day schedules via beam-search MPC (`backend/horizon_optimizer.py`), triggers macrocycle recovery by Recovery Debt (`backend/recovery.py`, ADR-0008), plans long runs first for marathon/ultra targets (`backend/long_run.py`, ADR-0009), and holds post-race intensity (`backend/post_race.py`, ADR-0010). However, daily/horizon injury risk remained **reactive** rather than inverted into a volume-maximizing budget:

1. `horizon_optimizer.py` scored candidates on pre-action `node_risk_pct` with a single fixed `est_km` per archetype.
2. `selector.py:allocate_day_target_km()` ignored Foster Monotony's `<= 1.50` zero-risk free zone and `risk_tolerance`-scaled Frandsen caps when distributing non-long weekly volume.
3. All load features in `injury_risk.py` were ratios, exposing any volume maximizer to Goodhart's Law (infinite compounding).

## Decision

Layer Phase 5 cleanly on top of ADR-0008, ADR-0009, and ADR-0010 so `risk_tolerance` directly governs maximum safe running volume per unit of injury risk (100% pure Python stdlib; zero new runtime dependencies):

1. **Inverse-Logit Load Risk Budget & Uncoupled Goodhart Guardrail (`backend/injury_risk.py`, `backend/priors/injury_risk_priors.json`, `backend/physiology.py`):**
   - Adds `chronic_capacity_ratio` (`center = 1.12, scale = 0.15, weight = 0.45, excess_only = true, clip_max = 1.3`) comparing 28-day average weekly km to the **uncoupled 365-day peak weekly km strictly prior to the current 28-day block** (`[idx-393 .. idx-28]`), keeping cold starts (`< 28` active run days) at `1.0`.
   - Adds `_logit()`, `risk_tolerance_volume_params()` across all 5 presets (`VERY_LOW..VERY_HIGH` + descriptive aliases), `compute_load_risk_budget()` (`p_op = 0.88 * caution_pct`), `load_budget` attached additively to `evaluate_injury_risk()`, and `evaluate_post_action_injury_risk()` (`pre/post/delta` risk and `km_per_risk_pct`).
2. **Monotony-Aware & Frandsen-Efficient 7-Day Volume Allocator (`backend/selector.py`):**
   - Adds `effective_single_session_cap_km()` scaling monotonically with `risk_tolerance` (`1.08 / 1.10 / 1.15 / 1.18 / 1.22×`, preserving exact `1.15×` default at `NORMAL`).
   - Adds `allocate_week_volume_plan()` redistributing Frandsen-capped overflow onto MLR/easy slots (`<= 0.95 × max_30d`) and shaping daily variance so Foster Monotony stays `<= 1.48`.
   - Preserves ADR-0009 verbatim: when `long_run_km` is set, the planned long run is returned directly and reserved before `allocate_week_volume_plan()` distributes the remaining non-long days.
   - Tightens Base/Build `tid_high_cap` to `18.0%` (`20.0%` Peak `>= 35 km`) matching `high_intensity_share_7d.center = 0.18`.
3. **Post-Action Marginal-Risk MPC with Volume Branching (`backend/horizon_optimizer.py`, `backend/periodization.py`):**
   - Transitions candidate load histories **before** scoring under a phase-aware Lagrangian objective (`alpha_phase`: `0.25` Base, `0.50` Build, `0.70` Peak, `0.85` Taper/Recovery; `lambda_risk` shadow price; operating-ceiling quadratic barrier).
   - Adds lean duration/volume tier branching (`EASY_AEROBIC`, `MEDIUM_LONG_RUN`, and `LONG_RUN` when ADR-0009 `long_run_km` is not fixed), preserves 48h `MEDIUM_LONG_RUN` spacing, advances `rec` in `COMPLETED_TODAY`, pads sparse-slice `mech_hist` from `cur_ctl * 0.65` (`< 14` rows, `cur_ctl >= 25`), and emits `day0_post_risk_pct`, `day0_delta_risk_pct`, `projected_7d_km`, `projected_7d_peak_risk_pct`, `projected_7d_monotony`, `volume_per_risk_ratio`, and `risk_budget` on `horizon_plan`.
   - Preserves ADR-0008 `recovery_debt_v1` and ADR-0009 `long_run_km` in `build_periodization_plan()` while attaching additive per-week `projected_risk_pct` and `planned_max_run_km`.
4. **Backtester Frontier & Progressive-Disclosure UI (`backend/backtester.py`, `frontend/js/{glossary,today,plan,lab}.js`, `frontend/styles.css`):**
   - Exposes `unblocked_volume_pct`, `mean_risk_pct`, and `km_per_risk_unit` across all 5 `risk_tolerance` sweep tiers.
   - Adds zero new open cards on Today: `.risk-budget-strip` renders inside the collapsed `Why This Workout & Gates` drawer; Plan `inspectWeek()` displays `Proj Risk` alongside `Long Run` / `Longest Run <=`; Lab appends `Allow Vol` and `km / Risk` columns; adds `risk_budget` and `volume_efficiency` glossary entries.

## Consequences & Verified Invariants

- **Zero new runtime dependencies:** `requirements.txt` remains unchanged.
- **Full compatibility with PRs #23–#26:** ADR-0008 need-triggered recovery debt, ADR-0009 long-run-first progression, and ADR-0010 post-race recovery hold all remain active and verified.
- **Alignment patch (2026-12-22):**
  1. Forwarded `recent_disruption` into post-action MPC `_fast_sim_risk_features()` so post-break / RTR / post-race days do not trigger phantom 2-week ramp penalties.
  2. Coupled ADR-0009 `add_long_runs()` / `long_run_context()` / `apply_long_run()` to `min(STEP_MULT, frandsen_max_ratio)` so `VERY_LOW` (`1.08×`) stays consistent across Plan, reservation, and `planner.py`.
  3. Recomputed `projected_risk_pct` after finalized `target_km`, `is_deload`, and `plan_mode` cuts so Taper, Post-Race Recovery, and Deload weeks reflect reduced load.
  4. Propagated MPC `EXTENDED` / `TRIMMED` `volume_tier` and `est_km` into `select_optimal_workout(..., forced_day_target_km=...)` (gated by `post_race_active`, `rtr_active`, ADR-0009 long-run reservation, and `crowds_out_long_run()`).
  5. Replaced dormant pre-ADR-0008 `k2_deload_trigger` / `max_build_streak` keys in `RISK_TOLERANCE_VOLUME_PARAMS` with `recovery_debt_limit` (single-sourced from `RECOVERY_DEBT_LIMITS`) and tightened `base_ramp` when `max_weekly_ramp_pct < 0.08` (`VERY_LOW`: `6.0%`, `LOW`: `7.0%`).
- **Audit fixes (2026-12-23):**
  1. `EXTENDED` sessions respect the weekly share cap (38% long run, 26% easy/MLR) and the tolerance's session cap. Monotony shaping no longer moves volume into the long run, or into or out of today: the plan is rebuilt daily, so trimming today deferred volume to the weekend every day.
  2. The session cap is floored to the minute, not to 5 minutes, which had frozen the long run at `VERY_LOW`.
  3. The 365-day peak week is carried through simulated days, so `chronic_capacity_ratio` applies to the whole horizon. `chronic_capacity_known` marks whether a real peak exists.
  4. `_lagrangian_risk_cost()` never falls as post-action risk rises.
  5. Simulations start from yesterday's hard-day streak and spike ratio, and a run already logged today updates both.
- **Known limits:** at `NORMAL`, steady compounding of about 13% a week still fits the budget because the 365-day peak follows the athlete up. Weekly volume is still set by the macro planner; the budget only adjusts single sessions.
- **Deferred work:** Online **N=1 Bayesian intercept/weight shrinkage** from athlete-specific Intervals.icu soreness/niggle outcomes remains intentionally deferred.
