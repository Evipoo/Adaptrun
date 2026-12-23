# ADR-0005: Chained 7-Day Beam-Search MPC Rolling Horizon Optimizer

- **Status:** Superseded by ADR-0012
- **Date:** 2026-12-21
- **Related:** ADR-0003 (True Hadley WBGT Heat Model), ADR-0004 (Probabilistic Injury-Risk Model)

## Context

Previously, AdaptRun selected Day 0 greedily in `backend/selector.py:select_optimal_workout()` and then executed duplicated greedy day-by-day loops in `build_14day_schedule()` and `build_training_calendar()`. This caused three core limitations relative to modern adaptive coaching engines (e.g., TrainAsONE):

1. **Myopic single-day decisions:** Day 0 could not look ahead across a 7-day forecast window to move quality or long runs away from severe heat/storms or elevated injury risk.
2. **Legacy heat-band mismatch:** `selector.py:1048` and `periodization.py:2177` checked legacy `"HOT"`/`"EXTREME"` strings while `weather.py` emits ACSM WBGT bands (`GREEN`–`BLACK`), preventing live forecast-driven shifting.
3. **Duplicated multi-day simulation paths:** `build_14day_schedule()` and `build_training_calendar()` maintained separate loops, and `push-today` / `scheduler.py` omitted `heat_acclimation_pct` and `quality_tss_scale`.

## Decision

Introduce a pure-Python stdlib **chained 7-day beam-search Model Predictive Controller (MPC)** (`backend/horizon_optimizer.py`) as the single source of truth for Days `0..13`:

1. **Chained 7-day horizon rollout:**
   - **Window 1 (Days `0..6`)** optimizes with real Open-Meteo `forecast_7d` WBGT/rain/wind data (`forecast_days=7`; `forecast_5d` retained as `forecast_7d[:5]` alias).
   - **Window 2 (Days `7..13`)** seeds from Window 1's winning terminal state with neutral weather.
   - **Cross-window boundary lookahead** penalizes finishing Day 6 hard/long directly before a Day 7 `PIN_LONG_RUN`/`PIN_SPEEDWORK` (unless Day 7 is weather-stressed).
   - Calendar Weeks 3+ (`Days 14+`) continue with fast greedy forward simulation from the solved state.
2. **Shared hard-gate parity:**
   - Extracted `evaluate_day_candidates()` in `backend/selector.py` so the beam enforces identical safety gates (`UNAVAILABLE`, `PIN_EASY`, `RACE_EXECUTION`, 48h pre-race shakeout, `COMPLETED_TODAY`, `planned_override`, `scheduled_calibration_test`, RED/hard safety overrides, RTR, post-race recovery, 48h spacing, `heavy_strength_yesterday`, duration caps, vert/loss ACWR, downhill 14d A-race guard, B2B/MLR gates — keeping `MEDIUM_LONG_RUN`'s 1-day pin protection active).
   - Matched recency transition frame verbatim to `periodization._advance_recency` (`1` = "yesterday").
3. **Regime-aware soft-flexible pins (`PIN_SPEEDWORK` & `PIN_LONG_RUN`):**
   - Under normal weather and low risk, both pins remain strictly anchored (`PIN_LONG_RUN: +42`, `PIN_SPEEDWORK: +36`, `PIN_EASY: +22`), preserving `test_v565`, `test_v41`, and `test_b2b_gating_budget`.
   - Under severe weather (outdoor `RED`/`BLACK` WBGT, legacy `EXTREME`, `is_heavy_rain_or_storm`, or `wbgt_c >= 24.0` with an eligible same-week `AUTO` day `>= 3.0°C` cooler WBGT) or elevated injury risk (`risk_pct >= caution_pct` or hard-blocked Day 0), pin adherence softens to `+18` and `allow_lr_week_shift` unlocks for that Mon–Sun week (enforcing `<= 1` Long Run per week).
   - `indoor_treadmill=True` zeroes all weather penalties so climate-controlled runs never shift for outdoor forecasts.
4. **Beam-search parameters & Phase 1 coupling:**
   - Immutable `HorizonState` (`@dataclass(slots=True)`), beam width `W = 16`, diverse top-`K = 4` branching, dominance deduplication (top 2 per physiological state bucket).
   - Continuous Phase 1 injury-risk penalty (`_risk_penalty`, exempting `B2B_FATIGUE_RUN` from the load-only caution barrier while retaining the `rest_pct` red barrier; preserving `prior_active_days >= 6` cold-start ramp guard).
5. **Single-source wiring & progressive-disclosure UI:**
   - `assemble_adaptation_bundle()` calls `solve_14day_horizon()` once and attaches `precomputed_horizon`; `build_14day_schedule()`, `build_training_calendar()`, `GET /api/dashboard`, `GET /api/calendar`, `POST /api/simulate`, `POST /api/intervals/push-today`, and `backend/scheduler.py` all consume the same trajectory (push/scheduler now also forward `heat_acclimation_pct` and `quality_tss_scale`).
   - UI adds zero new open cards on Today: `.horizon-shift-box` and a 7-day sequence pill strip live inside the existing collapsed `Why This Workout & Gates` drawer; Plan & Calendar distinguish automatic `SHIFTED` moves from manual `SWAPPED` overrides and render 7-day forecast badges (`weather_forecast_7d`).

## Consequences & Verified Invariants

- **Termux / zero-dependency preserved:** `requirements.txt` remains unchanged (5 packages).
- **Fast pure-Python solve:** measured **37.4 ms** for a chained 14-day `solve_14day_horizon()` solve (budget `< 150ms`).
- **Consistency & safety:** Day `0..13` `workout_type`, `duration_min`, and `horizon_shifted` match identically across Dashboard, Calendar, `/api/simulate`, and 7-day Intervals.icu push.
- **Backward compatibility:** `forecast_5d` and existing `selection_rationale` keys remain intact.
