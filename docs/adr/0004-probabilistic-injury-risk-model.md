# ADR-0004: Overload Risk Index (Uncalibrated Heuristic) & 5-Level Risk Tolerance

## Status

Accepted (2026-12-21; amended 2026-12-25 per Split 4b) — replaces legacy additive `+1` `strain_points` with an uncalibrated **Overload Risk Index** (`is_calibrated: false`), coupled ACWR terms removed from scoring, and musculoskeletal ACWR gates replaced by transparent weekly ramp caps.

## Context

AdaptRun previously aggregated heterogeneous load, autonomic, sleep, neuromuscular, and subjective triggers into equal-weight additive `+1` strain points (`>= 1` Caution, `>= 3` Rest) with a collinearity cap of `2/2` on load flags and a 4-day OR-flag adaptive deload streak. That design treated a mild ramp warning identically to suppressed `ln(RMSSD)` HRV, created brittle binary cliffs around single cutoffs, offered no athlete-facing risk-tolerance control, and lacked probabilistic evaluation (ROC-AUC / Brier score) in the walk-forward backtester.

## Decision

Perform a **full hard cutover** to a pure-Python **continuous probabilistic 7-day overuse/overload injury-risk model** (`backend/injury_risk.py`) backed by offline-calibrated cohort priors committed at `backend/priors/injury_risk_priors.json`, keeping runtime 100% pure Python (stdlib only; zero new dependencies in `requirements.txt` for Termux portability).

### Model Structure & Empirical Provenance

- **Offline calibration (`research/archive/train_injury_priors.py`, archived):** Pure-Python L2-regularized logistic regression (IRLS) fitted on the live **Lövdal et al. (2021)** DataverseNL day-approach dataset (`doi:10.34894/UWU9PV`, `data/day_approach_maskedID_timeseries.csv`, v2 lag ordering `.6` = t-1 .. unsuffixed = t-7, `-0.01` rest-day sentinels excluded):
  - **Dataset size:** `42,766` rows across `74` competitive runners (`583` injury events, `1.36%` daily incidence).
  - **5-fold athlete-grouped CV:** `OOS ROC-AUC = 0.6114` (fold AUCs `[0.6177, 0.6200, 0.6257, 0.5786, 0.6272]`), `OOS Brier = 0.013452` (Brier skill `−0.0004` vs. base rate).
  - **Raw standardized betas:** `high_intensity_share_7d = +0.3071`, `foster_monotony_7d = +0.1461`, `vol_ramp_ratio_7d = +0.0984`, `consecutive_hard_days = -0.1229`, `subjective_distress_score = -0.0364`.
  - **Honest labeling (2026-12-25):** Because raw betas were manually rescaled, clamped, or sign-overridden and remaining features are literature/guardrail heuristics, `backend/priors/injury_risk_priors.json` and `evaluate_injury_risk()` set `is_calibrated: false` and the UI labels `injury_risk_pct` as **Overload Risk Index** (`0–100`), not a calibrated injury probability. `REQUIRED_PRIOR_FEATURES` enforces `chronic_capacity_ratio` on load.
  - **Coupled ACWR removed & transparent weekly caps (Split 4b):** `sys_acwr_excess` and `mech_acwr_excess` are removed from `injury_risk.py` scoring (display-only `sys_acwr`, `mech_acwr`, `loss_acwr` telemetry keys are preserved on API payloads). `vert_acwr`/`loss_acwr` blocking gates in `planner.py` and `mobility.py` are replaced by transparent 7d vs. prior-21d weekly average ramp caps with absolute floors (`is_vert_ramp_exceeded`: `vert_7d_m > max(350, 1.45 * prior_wk_vert_m)`; `is_loss_ramp_exceeded`: `loss_7d_m > max(350, 1.35 * prior_wk_loss_m)`).
  - **24h lower-body strength boolean:** Replaces the `strength_nm_load` heuristic threshold with a binary check (`duration_min >= 25` or `rpe >= 6` or logged strength completion).
- **Single-session spike hazard (`frandsen_spike_knots`)**: Piecewise-linear log-HRR curve from **Frandsen et al. (2025, *BJSM*, N=5,205)**: `<= 1.10× → 0.0`, `1.30× → ln(1.64) = 0.4947`, `2.00× → ln(2.28) = 0.8242`, capped at `2.50× → 0.95`.
- **Literature-anchored autonomic, neuromuscular & load priors**:
  - `ln(RMSSD)` 7d Z-score (Plews et al. 2013; Buchheit 2014) and `ln(RMSSD)` CV% (Flatt & Esco 2015, 2016)
  - Resting HR Z-score, Sleep deficit (Walsh et al. 2021; Milewski et al. 2014), steady-state `Pa:Hr` decoupling (heat-gated at `WBGT >= 22.3°C`), and cardiac cost fallback
  - Heavy lower-body resistance training within 24h before quality sessions (Doma et al. 2017)
  - Foster (1998) 7-day monotony/strain (coupled Systemic ACWR was subsequently removed from scoring in Split 4b, Lolli et al. 2019 / Impellizzeri et al. 2020)
- **5-Level TrainAsONE-Style `risk_tolerance` Presets (`EngineConfig.risk_tolerance`, persisted in SQLite)**:
  - `VERY_LOW` (`0.75×`: Caution `22%`, Rest `42%`)
  - `LOW` (`0.88×`: Caution `26%`, Rest `48%`)
  - `NORMAL` (`1.00×`: Caution `30%`, Rest `55%`, default)
  - `HIGH` (`1.12×`: Caution `35%`, Rest `62%`)
  - `VERY_HIGH` (`1.25×`: Caution `40%`, Rest `70%`)
- **Non-negotiable hard safety stops** (independent of `risk_tolerance`): explicit `INJURY`/`ILLNESS` state tags, critical HRV (`hrv_z <= cfg.hrv_z_rest`), severe sleep deficit (`sleep_hours <= cfg.sleep_rest_hours`), and mandatory `0%` Post-Race Recovery days always force `severity = 2` (`REST_OVERRIDE`).

## Consequences

- `evaluate_base_readiness_strain()` and additive `strain_points` are retired across `planner.py`, `selector.py`, `periodization.py`, `backtester.py`, and the UI.
- `compute_daily_metrics()` populates continuous load/spike/monotony/intensity/subjective fields and causal `injury_risk_pct`/`injury_risk_band` on every daily row.
- `compute_adaptive_deload_status()` triggers on sustained elevated `injury_risk_pct` relative to the active `risk_tolerance` caution budget (consecutive streak OR elevated 7-day rolling mean). In `daily_plan.py`, `has_biometric_or_medical_strain()` is risk-tolerance-aware (replacing the old binary check).
- `backend/backtester.py` computes exact pure-Python Mann-Whitney U ROC-AUC and Brier score and sweeps all 5 `risk_tolerance` presets in walk-forward CV. The 4 legacy threshold sliders and `evaluate_thresholds()` were removed (tolerance-only apply; `hrv_status`/`rhr_status` sufficiency flags prevent silent zeros from appearing as healthy baselines).
- The Today Hero readiness readout displays **Overload Risk Index** (`0–100` band + index, `is_calibrated: false`) and keeps marginal driver bars inside the collapsed `Why This Workout & Gates` drawer per `docs/ui-progressive-disclosure-spec.md`.
- Online **N=1 Bayesian intercept/weight shrinkage** is out of scope.
