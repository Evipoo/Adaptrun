# AdaptRun Engine

An N=1 adaptive running training system that adjusts daily workouts, pacing, and macrocycle load from physiological, environmental, and execution signals.

## Environmental Adaptation

**Heat Stress**:
The instantaneous thermal burden of an outdoor running environment, measured via solar outdoor **WBGT** (`0.7*Tnwb + 0.2*Tg + 0.1*Ta` from Open-Meteo radiation and wind, falling back to shade WBGT when radiation is absent or indoor) mapped to ACSM exertional heat-stress bands.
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

- **LT1 (First Lactate / Aerobic Threshold)**: The upper heart-rate boundary of steady aerobic metabolism (Zone 2 ceiling). Estimated empirically from steady non-interval runs (`>= 45 min`, `<= 25 m/km` unstreamed or `<= 40 m/km` when GAP/grade telemetry is cached) using the **bracket-edge estimator** (midpoint of top-2 robust cool stable HRs below drift floor and drift floor; `LOWER_BOUND` upward-only) and asymmetric heat gating: `WARM_STABLE` (`WBGT 22.3–27.8°C`) runs are excluded from the stable edge whenever cool stable runs exist and cannot lower LT1; outdoor `>= 5%` drifting ceiling runs require verified `WBGT < 22.3°C` (or `22.3–25.7°C` `YELLOW` heat when `>= 80%` heat-acclimated on the run's own date). Indoor/treadmill drift runs stay eligible, isolated drift outliers are filtered, and a `365d` seasonal fallback at `MEDIUM` confidence applies when fewer than 3 qualifying runs occur within 180 days.
- **LT2 (Second Lactate Threshold / LTHR)**: Maximal Lactate Steady State / lactate turnpoint separating tempo endurance from supra-threshold work (Zone 4 ceiling). Derived via a 4-tier hierarchy: recent formal lab/field test (`<= 90d`) > sustained `90d` peak HR (`max(0.95*20m, 0.98*30m, 1.00*60m)`) passing the **maximality gate** (race/test tag, SE-passing CS `>= 0.97*(CS+D'/t)`, or `>= 0.90*HRmax`) > `365d` stale fallback > `88%` Heart Rate Reserve cold start.
- **HR Curve**: Best sustained average heart-rate duration profile ingested from Intervals.icu (`/athlete/{id}/hr-curves`) and cross-checked with compacted local stream rolling windows (`15s`, `30s`, `20m`, `30m`, `60m`).
- **Pa:Hr Decoupling**: Within-run weighted OLS regression of heart rate on grade-adjusted speed and normalized time (`HR = b0 + b1*GAP + b2*t_norm`; `pa_hr_pct = 100 * b2 / mean_hr`) after moving-time warmup/cooldown trimming and centered 60s smoothing (constant-pace/collinear fallback: `mean_hr_2 - mean_hr_1`), used to gate endurance durability and pinpoint `LT1`. Streamless Intervals.icu decoupling is capped at `MEDIUM` LT1 weight. In activity sanitization, outdoor runs at `WBGT >= 22.3°C` (`YELLOW`+) whose decoupling exceeds `5%` are **heat-confounded** (`pa_hr_valid = False`, `pa_hr_heat_confounded = True`) and add no readiness strain; stable `<= 5%` warm runs stay valid.

## Readiness & Overload Risk Index

**Overload Risk Index** *(legacy payload key: `injury_risk_pct`)*:
An uncalibrated `0–100` heuristic index (`is_calibrated: false`) computed by `backend/injury_risk.py` from single-session spike ratios (Frandsen 2025), 7-day high-intensity share, Foster monotony/strain, consecutive hard days, volume ramp ratio, subjective distress, `chronic_capacity_ratio`, and uncoupled autonomic/sleep/24h-strength biometrics. **Not a calibrated injury probability.** Coupled `sys_acwr_excess` and `mech_acwr_excess` terms were removed from scoring in Split 4b; display-only ACWR keys remain on API payloads.
_Avoid_: Calibrated injury probability, strain points, binary readiness score

**Risk Tolerance**:
A 5-level persisted athlete preference (`VERY_LOW`, `LOW`, `NORMAL`, `HIGH`, `VERY_HIGH`) that sets the Caution and Rest injury-risk thresholds (`22%/42%` through `40%/70%`) without relaxing hard medical, critical-HRV, severe-sleep, or mandatory post-race recovery stops.
_Avoid_: Injury override, aggression multiplier

**Foster Monotony & Strain**:
A 7-day training variability measure (`mean / max(stdev, 1.0)` on daily systemic load when `>= 3` active days, capped at `10.0`) paired with cumulative strain (`sum(7d load) * monotony`), capturing flat, repetitive loading that elevates overtraining and injury risk (Foster 1998).
_Avoid_: Load variance, weekly fatigue ratio

**Daily Plan**:
The next 14 days, each with a kind (easy, long, hard, rest, race) and a distance, rebuilt every morning (`backend/daily_plan.py`, ADR-0012). The single source for Today, the schedule, the calendar and the watch.
_Avoid_: Weekly target, macrocycle allocation

**Running Allowance**:
A balance of training load that refills daily and running spends. It holds at most 3 days of refill (up to 6 days for weekend-only schedules). Hard running costs 1.5 times as much per km (`backend/allowance.py`).
_Avoid_: Mileage budget, weekly budget

**Fatigue Brake**:
The part of the daily refill withheld while Recovery Debt is high: linear from `75%` to `125%` of the debt limit, up to `30%` depth, scaling growth proportionally with no wearable mileage bonus (`backend/allowance.py`).
_Avoid_: Deload

**Season**:
The weeks ahead with their phase, unified static taper (`TAPER_SHARES`), and distance-scaled post-race rules (`backend/season.py`). Its distances are sums of planned days, or a range beyond 14 days.
_Avoid_: Macrocycle target

**Block Progression Memory**:
Rolling 28-day quality execution tracker (`backend/progression.py`) per workout family (`THRESHOLD`, `VO2MAX`, `TEMPO_Z3`, `HILL_REPS`) that steps work-set volume up `+10%` (`STEP_UP` via `_apply_q_work_scale`) on clean execution, holds (`HOLD`) on borderline sessions, or consolidates `-10%` (`CONSOLIDATE`) on fade/cut-short/high-drift runs — coordinated via `min()` with any opt-in ADR-0002 `quality_tss_scale`.
_Avoid_: CTL cutoff tiers, manual progression bump

**$D'$-Profile Interval Sizing**:
Heuristic rule-table sizing in `backend/progression.py:compute_d_prime_interval_sizing()` keyed on empirically fitted `d_prime_m` (`<=140 m` Low / Diesel, `140–230 m` Balanced, `>=230 m` High / Anaerobic) for `VO2MAX` (`3–5m` reps) and `HILL_REPS` (`45–75s` reps); replaces the retired Skiba cycling-watts `tau_w` formula.
_Avoid_: Fixed 4x4m template, Skiba W'bal cycling formula

**$v_m$ vs. $E_l$ Bottleneck Profile**:
Endurance (`E_l`) vs. aerobic speed/power (`v_m`) limiter classification combining 90-day steady `Pa:Hr` drift, heat-adjusted EF trend, and 28-day volume relative to target race distance (`backend/progression.py`). The 4 unread legacy nudge keys were removed in S7.
_Avoid_: Weakness score

**Automated Fitness Assessment (`ASSESSMENT_6M_MAS` / `ASSESSMENT_3K_CS`)**:
Automatically scheduled `6-Minute MAS` or `3.2 km CS` calibration test triggered only when short or long CS model anchors exceed `45d` staleness for an established (`>=8` runs in 45d, `CTL >= 25`) GREEN runner in cool weather (`WBGT < 18.3°C`, `pace_penalty_pct <= 1.0%`), outside Taper/Recovery, and `>14d` from A/B races (`auto_schedule_assessments`, opt-out in Lab).
_Avoid_: Surprise time trial

**Recovery Debt**:
Planning heuristic for load above what the athlete is used to: the excess of 7-day mean running load over chronic load, fading over about 14 days (`backend/recovery.py`, ADR-0008). Limits are calibrated to `(2.40, 3.40, 4.35, 5.30, 6.30)` across `VERY_LOW..VERY_HIGH` so steady builds keep `brake == 1.0`. Not a validated physiological quantity.
_Avoid_: Fatigue score, build-week count

**Emig–Peltonen (2020) Endurance Factor ($E_l$)**:
Dimensionless aerobic durability metric `E_l = exp(0.1 / gamma_l)` (`backend/periodization.py:compute_emig_endurance_factor()`) derived from volume, 90-day `Pa:Hr` drift, CTL, and taper freshness; surfaced on Plan & Races race-day projections alongside strictly anchored Critical Speed (`cs_gain_pct == 0.0`).
_Avoid_: Speculative CTL-to-CS boost

**Chronic Capacity Ratio**:
28-day average weekly running volume divided by the athlete's uncoupled 365-day peak weekly volume strictly prior to the current 28-day block (`[idx-393 .. idx-28]`); penalizes volume above `1.12×` to prevent Goodhart's Law compounding (`backend/injury_risk.py`, enforced in `REQUIRED_PRIOR_FEATURES`).
_Avoid_: Total mileage cap

**Volume per Unit Risk (`km / Risk`)**:
Efficiency metric measuring unblocked running distance per unit of Overload Risk Index in the Lab 5-tier backtester sweep.
_Avoid_: Raw mileage score

_Retired terms (removed 2026-12-25): **Busso Fatigue-Gain Ratio (`k2` ratio)**, **Adaptive Taper** (replaced by static `TAPER_SHARES` in `backend/season.py`), and **Risk Budget** (inverse-logit `load_budget` removed in S5)._
