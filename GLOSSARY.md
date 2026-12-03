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
