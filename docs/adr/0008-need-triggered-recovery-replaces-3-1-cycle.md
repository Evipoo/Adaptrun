# ADR-0008: Need-Triggered Recovery Replaces the 3:1 Cycle

- **Status:** Accepted (amended 2026-12-25); recovery debt and the strain detector still apply inside the daily plan's fatigue brake. Scheduled recovery periods, the plateau notice, and `POST /api/recovery/plateau` are superseded/removed by ADR-0012.
- **Date:** 2026-12-22
- **Supersedes:** the deload and build-modulation decisions in ADR-0007, and the "Keep" ruling on the 3:1 cycle in `docs/audit/physiology-evidence.md` (Model 3)
- **Related:** ADR-0004 (Injury Risk), ADR-0005 (Rolling Horizon)

## Context

The Phase 1–4 rework was meant to move AdaptRun from a 3:1 train/deload calendar towards TrainAsONE-style planning. No document said that the 3:1 cadence had to go. ADR-0007 replaced only the deload *depth* (`0.78×` became `0.72–0.84×`), so the cadence survived:

1. **Fixed trigger.** `build_periodization_plan()` deloads when `build_weeks_in_cycle >= 3`. With no race, that is weeks 4, 8, 12 … 52 at every `risk_tolerance`.
2. **Observed strain is ignored.** Fresh and badly strained histories with equal mileage give identical weekly targets. `compute_adaptive_deload_status()` reaches only the daily selector, and the simulated days after today reset its flag to `False`.
3. **Steady running is penalised.** `estimate_cycle_position()` counts any week that was not cut back as a build week. After 4–12 steady 40 km weeks, every plan opens with a 30.9 km deload, and repeats it each Monday until the athlete complies.
4. **Busso adds no measured value here.** Out-of-sample RMSE is `0.82879`, against `0.82880` for constant-gain Banister. The k₂ ratio mostly reflects the current week's load, and reaches its cap near 80 km/week at the default 6.8 TSS/km.

TrainAsONE's FAQ describes overload followed by a "recovery payback" of much lower volume. Recovery itself therefore stays; only its trigger changes. This rests on search excerpts of [its volume FAQ](https://trainasone.com/faqs/2026/why-is-my-planned-training-volume-unstable). Its algorithm is not public, so "like TrainAsONE" is not an acceptance criterion. The criteria below are.

## Decision

### 1. Recovery is triggered by need, never by a week count

Remove `build_weeks_in_cycle` and `estimate_cycle_position()`. A recovery period starts automatically when either condition holds:

- **Recovery debt** reaches the limit for the athlete's `risk_tolerance`.
- **Observed strain:** `compute_adaptive_deload_status()` recommends a deload.

The athlete can also start one from the plateau notice (section 6). Race-driven reductions (taper, race week, post-race, B-race) keep their own rules and reduce debt like any other low-load days.

### 2. Recovery debt measures load above what the athlete has absorbed

```
debt_t    = max(0, debt_(t-1) · exp(-1/τ_debt) + acute_t / chronic_(t-1) - 1)
chronic_t = chronic_(t-1) + (1 - exp(-1/τ_chronic)) · (acute_t - chronic_(t-1))
acute_t   = mean daily running load over the last 7 days
```

- `acute` is a 7-day mean because raw daily load made an ordinary hard/easy week look like overload.
- Only running load counts, because planned weeks contain only running.
- Completed days use logged load, and future days use planned load. `chronic` has a floor so that low-volume athletes do not accrue debt from tiny absolute changes.
- Steady load accrues no lasting debt. Faster ramps accrue it sooner. A missed or easy week pays it down.
- Higher `risk_tolerance` means a higher debt limit.

Debt is a planning heuristic, not a validated physiological quantity. Code, UI and docs must say so.

### 3. Observed strain changes the plan, not just today

When the detector recommends a deload, the recovery period starts that day, even mid-week. It lowers the remaining volume of the current week and rebuilds the following weeks. Strain cannot be forecast, so the plan assumes it lasts 7 days in total, or 2 more days if it has already lasted longer. The 14-day horizon carries the recovery state forward instead of resetting it.

**The detector no longer counts intensity share.** Replaying the owner's history, it recommended a deload on 557 of 1,056 days (53%). The top driver was `high_intensity_share_7d`, which alone exceeds the 30% caution level in an ordinary week with quality sessions. Leaving it out of this signal gives 69 days (6.5%). It still counts in daily readiness and injury risk.

### 4. Recovery ends when debt is repaid (superseded by ADR-0012 fatigue brake)

In the daily-plan engine (`backend/allowance.py`), recovery is no longer a booked multi-day period. Instead, the proportional fatigue brake scales daily refill and growth smoothly based on `debt / debt_limit` (`BRAKE_START = 0.75`, `BRAKE_FULL = 1.25`, `BRAKE_DEPTH = 0.30`). Recovery debt is a smoothed ACWR-adjacent planning heuristic (not a validated physiological quantity), and `athlete.ordinary` aging pauses during `race_managed`, medical, rest, and comeback days. Observed sustained strain (`STRAIN_SUSTAINED`) carries the hold length forward consistently in `daily_plan.py` and `/api/simulate` (which now accepts `previous_plan`/`planned_rest_days`).

### 5. Busso leaves build and deload decisions

Remove `compute_busso_build_modulation()` and the k₂ input to deload depth. Build steps keep their existing `ramp_cap`, and debt decides when to stop building. Volume holds for the first full week after a recovery week before it steps up again. The Busso taper search and race-day display are unchanged here. Reconsider Busso only if it beats Banister out of sample by a margin agreed beforehand.

### 6. Long plateaus prompt the athlete, who decides

Debt fades on a plateau, so a long steady stretch would otherwise pass without comment. After 6 weeks with no low-load period, the app shows a notice with a suggested recovery load and two actions:

- **Rebuild to suggested load** starts a recovery period from today, or tomorrow if today's run is logged. It then rebuilds the current and following weeks through the same path as an automatic recovery.
- **Keep current plan** changes nothing and hides the notice for 2 weeks.

Rules:

- A low-load period is any 7 consecutive days at or below 85% of `chronic`. Taper, race recovery, illness and missed training all count.
- The suggested load uses the same `0.72–0.84×` range as section 4. The notice shows current and suggested weekly km and the number of days before the athlete commits.
- Because plateau debt is near zero, an accepted recovery lasts 7 days instead of waiting for debt to fall. It extends only if the detector is active.
- The choice is stored, so daily rebuilds and syncs keep it. The athlete can undo it, which restores the normal plan for the remaining days.
- The notice is hidden during recovery, taper, race week and post-race recovery.
- The wording says this is a precaution based on time at steady load, not a detected problem.

The 6 weeks, 85% and 2 weeks are planning heuristics. The 6-week check may only show the notice. It never changes the plan by itself, so it is not a return of the week counter.

### 7. A short break does not count as lost capacity

*Added 2026-12-22, after a real week off cut the owner's projected peak from 58 to 50 km/week.*

A short break is 7 consecutive days, on any weekdays, below 45% of the volume of the two consistent weeks before it. Longer layoffs (about 11 days or more) and breaks with injury, illness, return-to-run or race days do not qualify and still re-anchor on reduced volume.

- **Volume:** the first week back is 85% of the pre-break anchor, the second is 100%, then building resumes. After that, the break is cut out of the history used for the anchor. The pre-break anchor is the one the planner would have used the day the break began.
- **Debt:** `chronic` does not fall during the break or the 6 days after it, while the break is still in the 7-day mean. Debt still decays. Without this, returning to normal volume registered as overload.

The cost is the two weeks not spent building, which cannot be recovered under the same ramp cap. The 85%, 45% and hold length are planning heuristics.

### 8. Long runs survive short breaks and planned recovery

*Added 2026-12-22. In a simulated plan for a 43 km race seven weeks away, two of seven Saturday long runs were dropped.*

- **Short breaks:** the simulators' 2-week volume check now uses the same missed-week exemption as the logged metric (`rebound_volume_ref_14d()`). Before, returning to normal volume after a week off was forecast as a spike of up to +96%, which blocked the long run. Layoffs of two weeks or more, and breaks with injury, illness, return-to-run or post-race days, still count in full.
- **Planned recovery:** the long run is shortened to at most `0.78×` the longest run of the last 30 days, instead of being replaced by an easy run. The weekly target is unchanged, so the distance moves between days.
- **Still removed:** when strain is observed that day, readiness is amber or red, in post-race recovery, or when the cap is shorter than the 45-minute minimum long run. Quality, race-pace long runs and medium-long runs stay blocked throughout recovery.

The `0.78×` cap reuses the suggested recovery depth and is a planning heuristic. This keeps the long run in the plan each week; it does not make it progress faster.

## Calibration

Chosen values (`backend/recovery.py`, recalibrated 2026-12-25 for Split 1 Option B sustainable `WEEKLY_GROWTH` rates): `τ_debt = 14` days, `τ_chronic = 28` days, and these limits (calibrated above `58 · WEEKLY_GROWTH · margin / BRAKE_START` so steady on-plan builds keep `brake == 1.0`):

| Risk tolerance | VERY_LOW | LOW | NORMAL | HIGH | VERY_HIGH |
|---|---|---|---|---|---|
| Debt limit | 2.40 | 3.40 | 4.35 | 5.30 | 6.30 |

**How they were chosen.** The first values (`τ_debt = 21`, `NORMAL = 2.5`) recovered *more* than 3:1 did: a 30 km/week runner building for 89 km spent 30% of days recovering and peaked at 59 km/week instead of 92. The chosen values had to keep `NORMAL` below the old 25% of days, in roughly week-long blocks, and still let a faster ramp reach a higher peak.

| Plan (`NORMAL`) | Recovery days before taper | Recovery starts in week | Peak km/week (3:1 plan) |
|---|---|---|---|
| 30 km/week → 89 km, 26 weeks | 21% | 8, 13, 17, 21 | 78 (92) |
| 25 km/week → 21.1 km, 16 weeks | 16% | 8, 13 | 45 (49) |
| 45 km/week → 42.2 km, 20 weeks | 0% | none | 70 (70) |
| 60 km/week → 56 km, 24 weeks | 0% | none | 93 (93) |

The last two plans hit their volume cap early and then hold, so debt never reaches the `NORMAL` limit. Only strain or the plateau notice brings recovery there.

**Plausibility check.** An archived recovery-debt replay script (no longer in the live repo; see `research/archive/`) replayed logged history. On the owner's 2.9 years, `NORMAL` gives 15 recovery periods (5.2 a year), covering 15% of days. Injury outcomes were not examined. This is one athlete whose training did not follow the plan, so it shows the output is plausible, not that it prevents injury.

## Acceptance criteria

1. No code path starts recovery from a count of weeks without the athlete's confirmation. The `3:1` wording is gone from code, UI and current docs.
2. Twelve steady weeks with no strain do not produce a recovery period in the current week.
3. Fresh and strained histories with equal mileage give different targets for the current week and the next.
4. With all else equal, a faster ramp or lower `risk_tolerance` never delays the first recovery, and changes its timing in at least one reference scenario.
5. A missed week during a build delays the next recovery, or leaves it unchanged.
6. A recommended deload lowers planned volume across the following 7 days, not only today.
7. Rebuilding the plan daily with on-plan training does not flip recovery on and off.
8. Overlapping weeks stay identical for 16-, 26- and 52-week horizons.
9. Dashboard, Calendar, `/api/simulate` and the Intervals.icu push agree on recovery days.
10. The plateau notice alone leaves every target unchanged. Accepting it lowers planned load to the previewed amount, survives a daily rebuild, and can be undone.
11. A planned recovery period keeps a shortened long run, while observed strain removes it.

Tests that assert week 4 is a deload are replaced by these, not loosened. The first is `test_v401_progressive_macrocycle_mileage_wave_loading`.

## Consequences

- Recovery weeks can move as training is logged. The UI must show why days were lightened (`STRAIN_SUSTAINED` + `strain_reasons` in `today.js` / `daily_plan.js`).
- Future weeks have no HRV, sleep or soreness data, so forecast fatigue braking depends on planned load alone.
- The legacy Monday–Sunday deload heuristics (`_is_deload_week()`, `pre_deload_baseline_km()`, `robust_build_anchor_km()`) and `POST /api/recovery/plateau` have been removed under ADR-0012.
- `missed_signal_days` in `backend/allowance.py` pauses recovery-signal streak tracking on a single unrecorded night and resets on a second consecutive missed night.
- In the API, `optimizer_mode`, `busso_multiplier` and `busso_rationale` were replaced by `plan_mode`, `volume_multiplier` and `plan_rationale`.
- Runners who build from low volume to a long ultra peak lower than under 3:1 (see Calibration). A higher `risk_tolerance` raises that peak.

## Alternatives considered

- **Delete deloads entirely.** Rejected: it removes recovery from sustained ramps and does not match TrainAsONE's described approach.
- **Vary the cadence by risk (2:1, 3:1, 4:1).** Rejected: it is still a calendar and still ignores the athlete's response.
- **Trigger on injury risk alone.** Rejected: future weeks lack biometric inputs, so long-range plans would rarely include recovery.
- **Keep a maximum number of weeks between recoveries.** Rejected as a trigger because it brings the counter back. The plateau notice in section 6 covers the same risk with the athlete's consent.

## Out of scope

A follow-up ADR should cover planning on rolling 7–28 day load instead of Monday–Sunday quotas, along with the remaining fixed rules: `ramp_cap`, phase boundaries and volume caps, race week at `0.50×`, and session shares of weekly volume. Until then, weekly progression will still feel partly rule-based.
