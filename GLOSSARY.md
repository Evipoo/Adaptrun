# AdaptRun Engine

An N=1 adaptive running training system that adjusts daily workouts, pacing, and macrocycle load from physiological, environmental, and execution signals.

## Environmental Adaptation

**Heat Stress**:
The instantaneous thermal burden of an outdoor running environment, determined by combining ambient temperature and dew point.
_Avoid_: Weather penalty, heat index

**Heat Exposure**:
A qualifying outdoor run of sufficient duration under elevated **Heat Stress** that contributes to building **Heat Acclimation**.
_Avoid_: Hot run, heat session

**Heat Acclimation**:
An athlete's rolling physiological adaptation to running under **Heat Stress**, built from recent **Heat Exposures** and decaying during cool or rest periods; it dampens pace slowdown without lowering hydration needs or safety fallbacks.
_Avoid_: Heat fitness, summer readiness

**Condition Advisory**:
A non-destructive weather guidance signal covering wind and precipitation that recommends optimal run timing, effort-based pacing, or treadmill substitution without silently downgrading the planned workout archetype.
_Avoid_: Weather override, storm cancel

## Interval Execution

**Work Rep**:
A structured high-effort segment within a quality running session, evaluated via grade-adjusted pacing independently of warmup, cooldown, and recovery segments.
_Avoid_: Auto-lap, best effort, split

**Rep-Split Debrief**:
A post-workout coaching breakdown of pacing and heart-rate consistency across a quality session's **Work Reps**, displayed alongside explicit athlete-triggered coaching actions rather than silent compliance or load overrides.
_Avoid_: Interval score, rep compliance

**Quality Load Adjustment**:
A one-shot, reversible target-TSS scaling modifier applied to the athlete's next quality workout at their explicit request from a **Rep-Split Debrief**; it scales main-set work volume without downgrading the workout archetype and expires after the next quality run or 10 days.
_Avoid_: Quality downgrade, auto-stepdown


## Lactate Threshold & Empirical Heart Rate Zones

- **LT1 (First Lactate / Aerobic Threshold)**: The upper heart-rate boundary of steady aerobic metabolism (Zone 2 ceiling). Estimated empirically from steady non-interval runs (`>= 45 min`, `<= 25 m/km` unstreamed or `<= 40 m/km` when GAP/grade telemetry is cached) using asymmetric heat gating: runs whose internal **Pa:Hr Decoupling** stays below `5%` remain valid **Lower Bound Verified** (`LOWER_BOUND`) evidence up to `WBGT < 27.8°C`, while outdoor `>= 5%` drifting ceiling runs require verified `WBGT < 22.3°C` (or `22.3–25.7°C` `YELLOW` heat when `>= 80%` heat-acclimated on the run's own date) and are excluded when weather is unknown; indoor/treadmill drift runs stay eligible, and isolated drift outliers contradicted by a stronger cluster of stable runs at or above their HR are dropped, with a `365d` seasonal fallback at `MEDIUM` confidence when fewer than 3 qualifying runs occur within 180 days.
- **LT2 (Second Lactate Threshold / LTHR)**: Maximal Lactate Steady State / lactate turnpoint separating tempo endurance from supra-threshold work (Zone 4 ceiling). Derived via a 4-tier hierarchy: recent formal lab/field test (`<= 90d`) > sustained `90d` peak HR (`max(0.95*20m, 0.98*30m, 1.00*60m)`) > `365d` stale fallback > `88%` Heart Rate Reserve cold start.
- **HR Curve**: Best sustained average heart-rate duration profile ingested from Intervals.icu (`/athlete/{id}/hr-curves`) and cross-checked with compacted local stream rolling windows (`15s`, `30s`, `20m`, `30m`, `60m`).
- **Pa:Hr Decoupling**: Ratio comparing second-half vs first-half aerobic efficiency (`GAP m/s` divided by heart rate) after trimming the first `10 min` warmup and skipping stationary samples (`< 1.0 m/s`), used to gate endurance durability and pinpoint `LT1`. In activity sanitization, outdoor runs at shade `WBGT >= 22.3°C` (`YELLOW`+) whose decoupling exceeds the `5%` alert are **heat-confounded** (`pa_hr_valid = False`, `pa_hr_heat_confounded = True`) and add no readiness strain (neither the Pa:Hr nor the cardiac-cost fallback point); stable `<= 5%` warm runs stay valid.


## Readiness & Probabilistic Injury Risk

**Injury Risk Score**:
The estimated 7-day probability (`0–100%`) of overload or overuse injury computed by `backend/injury_risk.py` from continuous single-session spike ratios (Frandsen 2025), 7-day high-intensity share, Foster monotony/strain, consecutive hard days, volume ramp ratio, subjective distress (Lövdal 2021 priors), and autonomic/sleep/neuromuscular biometrics; replaces legacy additive `+1` strain points.
_Avoid_: Strain points, binary readiness score

**Risk Tolerance**:
A 5-level persisted athlete preference (`VERY_LOW`, `LOW`, `NORMAL`, `HIGH`, `VERY_HIGH`) that sets the Caution and Rest injury-risk thresholds (`22%/42%` through `40%/70%`) without relaxing hard medical, critical-HRV, severe-sleep, or mandatory post-race recovery stops.
_Avoid_: Injury override, aggression multiplier

**Foster Monotony & Strain**:
A 7-day training variability measure (`mean / max(stdev, 1.0)` on daily systemic load when `>= 3` active days, capped at `10.0`) paired with cumulative strain (`sum(7d load) * monotony`), capturing flat, repetitive loading that elevates overtraining and injury risk (Foster 1998).
_Avoid_: Load variance, weekly fatigue ratio

**Rolling Horizon Optimizer (Beam-Search MPC)**:
Pure-Python chained 7-day beam-search Model Predictive Controller (`backend/horizon_optimizer.py`, `W=16, K=4`) that jointly optimizes training stimulus, 7-day Open-Meteo WBGT/storm/wind forecasts, Phase 1 probabilistic injury risk, recovery spacing, and soft-flexible user pins across Days `0..13` as the single source of truth for Today, 14-day schedule, Calendar, What-If Simulator, and Intervals.icu 1/3/7-day push.
_Avoid_: Greedy daily scheduler, black-box solver

**Soft-Flexible Pin Shift**:
An automatic horizon-level move of a user-pinned `PIN_SPEEDWORK` or `PIN_LONG_RUN` day to an eligible `AUTO` day within the same Mon–Sun week when severe weather (outdoor `RED`/`BLACK` WBGT, heavy rain/storm, or `>= 3.0°C` cooler relief from `>= 24.0°C` WBGT) or elevated injury risk makes the pinned day suboptimal; strictly anchored under normal conditions and surfaced as `SHIFTED` (distinct from manual `SWAPPED` date overrides).
_Avoid_: Manual swap, hard pin override

**Block Progression Memory**:
Rolling 28-day quality execution tracker (`backend/progression.py`) per workout family (`THRESHOLD`, `VO2MAX`, `TEMPO_Z3`, `HILL_REPS`) that steps volume up `+12%` (`STEP_UP`) on clean execution, holds (`HOLD`) on borderline sessions, or consolidates `-10%` (`CONSOLIDATE`) on fade/cut-short/high-drift runs — coordinated via `min()` with any opt-in ADR-0002 `quality_tss_scale`.
_Avoid_: CTL cutoff tiers, manual progression bump

**Skiba $D'$ ($W'_{\text{bal}}$) Interval Sizing**:
Individualized rep and recovery jog sizing for `VO2MAX` (`3–5m` reps) and `HILL_REPS` (`45–75s` reps) targeting `~50%` anaerobic reserve ($D'$) depletion when `cs_model == "HYPERBOLIC_2P"` is empirically fitted; neutral fallback when uncalibrated.
_Avoid_: Fixed 4x4m template

**$v_m$ vs. $E_l$ Bottleneck Profile**:
Endurance (`E_l`) vs. aerobic speed/power (`v_m`) limiter classification combining 90-day steady `Pa:Hr` drift, heat-adjusted EF trend, and 28-day volume relative to target race distance, feeding bounded nudges into workout selection.
_Avoid_: Weakness score

**Automated Fitness Assessment (`ASSESSMENT_6M_MAS` / `ASSESSMENT_3K_CS`)**:
Horizon-scheduled `6-Minute MAS` or `3.2 km CS` calibration test triggered only when short or long CS model anchors exceed `45d` staleness for an established (`>=8` runs in 45d, `CTL >= 25`) GREEN runner outside Taper/Deload/Recovery and `>14d` from A/B races (`auto_schedule_assessments`, opt-out in Lab).
_Avoid_: Surprise time trial

**Busso (2003) Fatigue-Gain Ratio (`k₂` ratio)**:
Nonlinear variable dose-response ratio `k_{2,t} / k_{2,0}` calibrated offline on 1,021 GoldenCheetah OpenData runners (192,560 runs) tracking how strongly additional training load increases fatigue under sustained accumulation (`backend/macrocycle_optimizer.py`).
_Avoid_: Fixed fatigue multiplier

**Recovery Debt**:
Planning heuristic for load above what the athlete is used to: the excess of 7-day mean running load over chronic load, fading over about 14 days (`backend/recovery.py`, ADR-0008). Reaching the limit for the athlete's `risk_tolerance` starts a Recovery Period. Not a validated physiological quantity.
_Avoid_: Fatigue score, build-week count

**Recovery Period**:
At least 4 days at `0.72–0.84×` normal volume, started by Recovery Debt, observed strain, or the athlete accepting a Plateau Notice. It can start or end on any day, and never starts in taper, race or post-race weeks.
_Avoid_: Deload every 4th week

**Plateau Notice**:
Suggestion shown after 6 weeks without a low-load period. It changes nothing unless the athlete chooses "Rebuild to suggested load", which can be undone.
_Avoid_: Automatic deload

**Adaptive Taper**:
Coordinate-search 2w/3w taper optimizer replacing static taper tables while preserving `>= 95%` intensity-adjusted fitness retention (Mujika & Padilla 2003).
_Avoid_: Fixed taper table

**Emig–Peltonen (2020) Endurance Factor ($E_l$)**:
Dimensionless aerobic durability metric `E_l = exp(0.1 / gamma_l)` derived from volume, 90-day `Pa:Hr` drift, CTL, and taper freshness; surfaced on Plan & Races race-day projections alongside strictly anchored Critical Speed (`cs_gain_pct == 0.0`).
_Avoid_: Speculative CTL-to-CS boost

**Risk Budget**:
Controllable load log-odds headroom derived by inverting the active `risk_tolerance` operating ceiling (`0.88 × caution_pct`) after subtracting today's exogenous biometric, subjective, and neuromuscular risk contributions (`backend/injury_risk.py`).
_Avoid_: Static risk cap

**Chronic Capacity Ratio**:
28-day average weekly running volume divided by the athlete's uncoupled 365-day peak weekly volume strictly prior to the current 28-day block (`[idx-393 .. idx-28]`); penalizes volume above `1.12×` to prevent Goodhart's Law compounding against ratio-only risk models.
_Avoid_: Total mileage cap

**Foster Monotony Projection**:
Forward 7-day ratio `mean(TSS_7d) / stdev(TSS_7d)` kept `≤ 1.48` by convex variance-widening inside `allocate_week_volume_plan()` so easy/MLR/long days stay polarized without burning monotony log-odds.
_Avoid_: Flat daily mileage

**Volume per Unit Risk (`km / Risk`)**:
Efficiency metric measuring unblocked/projected running distance accumulated per unit of 7-day injury probability across the rolling horizon optimizer and Lab 5-tier backtester sweep.
_Avoid_: Raw mileage score
