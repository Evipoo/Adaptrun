# ADR-0006: Block Progression Memory, Skiba $D'$ Sizing, Bottleneck Scoring & Automated Assessments

- **Status:** Accepted
- **Date:** 2026-12-21
- **Related:** ADR-0002 (Rep-Split Debrief Opt-In TSS Modifier), ADR-0004 (Probabilistic Injury-Risk Model), ADR-0005 (Chained 7-Day Beam-Search MPC)

## Context

After Phases 1 and 2, three core coaching loops remained static or disconnected from daily prescription:

1. `backend/planner.py` stepped interval prescriptions using discrete `run_ctl` cutoffs (`50`/`55`/`60`) with no memory of recent execution quality.
2. Empirically fitted anaerobic reserve `d_prime_m` (`HYPERBOLIC_2P`) was unused when sizing `VO2MAX` and `HILL_REPS` intervals.
3. Diagnostic signals (`compute_aerobic_efficiency_trend`, `compute_durability_profile`) were display-only, and Critical Speed / `v_m` calibration waited passively for accidental PRs.

## Decision

Introduce a pure-Python stdlib module (`backend/progression.py`) wired seamlessly into `planner.py`, `selector.py`, `horizon_optimizer.py`, `periodization.py`, and progressive-disclosure UI:

1. **Block Progression Memory (`compute_progression_memory`):**
   - Rolling 28-day history per family (`THRESHOLD`, `VO2MAX`, `TEMPO_Z3`, `HILL_REPS`) using rep-split debrief verdicts, duration completion ratio, and non-heat-confounded `pa_hr_decoupling`.
   - `STEP_UP` (`1.12×`, clean execution), `HOLD` (`1.00×`, mild fade / 75–90% completion / 6–7% drift), `CONSOLIDATE` (`0.90×`, moderate/severe fade / `<75%` completion / `>=7%` drift), or `BASELINE` (`1.00×`, `has_history=False` cold-start fallback).
   - Coordinated with ADR-0002 opt-in `quality_tss_scale` via `min(prog_scale, q_tss_scale)` so quality volume is never double-cut.
2. **Skiba $D'$ ($W'_{\text{bal}}$) Interval Sizing (`compute_d_prime_interval_sizing`):**
   - Active whenever `zones_info["cs_model"] == "HYPERBOLIC_2P"` (neutral fallback when uncalibrated).
   - Targets `~50%` $D'$ depletion per rep and Skiba recovery reconstitution: `VO2MAX` (`3–5m` reps / `2–4m` jog) and `HILL_REPS` (`45s` / `60s` / `75s` reps, `2–3m` jog down).
3. **$v_m$ vs. $E_l$ Bottleneck Profile (`compute_bottleneck_profile`):**
   - Closes display-only EF/durability loops into bounded selector nudges: `ENDURANCE_LIMITED` (`+8` MLR, `+6` LR/RPL/Tempo, `-5` VO2max), `SPEED_LIMITED` (`+8` Threshold/VO2max, `+6` Hills, `+4` Strides), or `0.0` when `BALANCED` / `INSUFFICIENT_DATA`.
4. **Automated Fitness Assessments (`ASSESSMENT_6M_MAS` & `ASSESSMENT_3K_CS`):**
   - Persisted `auto_schedule_assessments: bool = True` toggle in `backend/config.py` and Lab Calibration (`#calAutoAssessments`).
   - Tracks staleness (`>45d`) of short (`2–8.5m`, `v_m`/MAS) and long (`9.5–40m`, CS/`E_l`) model anchors.
   - Strictly gated behind established base (`>=8` runs in 45d spanning `>=14d`, `ctl >= 25`), GREEN readiness, outside Taper/Deload/Recovery/RTR/post-race, `>14d` before A/B races, and `>=28d` cooldown.
   - `horizon_optimizer.py` enforces `<=1` assessment per 14-day horizon via `horizon_assessment_done`, treats assessments as `1.0×` weather-sensitive high-intensity sessions (avoiding RED/BLACK heatwaves), and maintains single-source Day `0..13` parity across Dashboard, Calendar, `/api/simulate`, and Intervals.icu push.
5. **Progressive-Disclosure UI:**
   - Zero new open cards on Today (`.progression-meta-box` inside existing collapsed `Why This Workout & Gates` drawer).
   - Lab tab adds **Performance Bottleneck & Assessments** card + `#calAutoAssessments` toggle + 4 glossary tooltips (`progression_memory`, `d_prime_sizing`, `bottleneck_profile`, `assessment_freshness`).

## Consequences & Verified Invariants

- **Zero new dependencies:** `requirements.txt` remains unchanged (5 packages, Termux-safe).
- **Cold-start safe:** sparse histories and uncalibrated CS models cleanly fall back to `BASELINE` / `BALANCED` / `not due`.
- **Single-source parity:** assessments and progression metadata flow identically through `assemble_adaptation_bundle()`, `build_14day_schedule()`, and `build_training_calendar()`.
