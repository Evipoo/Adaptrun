# ADR-0009: Long-Run-First Progression for Races of 42 km or More

- **Status:** Accepted (amended 2026-12-25); the 10% step and **35 km ceiling (`MAX_KM = 35.0`)** still apply (`backend/long_run.py`). Week allocation is superseded by ADR-0012.
- **Date:** 2026-12-22
- **Related:** ADR-0004 (Injury Risk), ADR-0005 (Rolling Horizon), ADR-0008 (Need-Triggered Recovery, section 8)

## Context

The long run has no plan of its own. `allocate_day_target_km()` gives it a share of whatever weekly distance is left on the day, so midweek sessions decide its length. ADR-0008 section 8 stopped it being dropped, but it still does not grow. In the owner's simulated plan (43.2 km race on 12 Feb, 56 km on 4 Apr) it goes 7.0, 11.6, 10.8, 10.8, 13.2, 10.1, 13.9 km.

Two other faults appear later in the same plan:

- **After the B-race** the weekly target jumps from 28.2 to 50.4 km in one week.
- **The race resets the long-run limit.** The 43.2 km race becomes the 30-day longest run, so the 15% single-run limit rises to 49.7 km and stops protecting anything.

## Decision

### 1. The plan sets a long-run distance for each week

For A or B races of 42 km or more, `build_periodization_plan()` adds `long_run_km` to every week. The selector, 14-day schedule, calendar and Intervals.icu push all use it. Shorter races keep today's allocation.

It starts 24 weeks before the race. Earlier than that the plan is still building general base, and an early climb would only have to be held.

`reference` is the longest **training** run in the last 30 days. Races do not count.

| Week | Long run |
|---|---|
| Build | up to `1.10 × reference` |
| First week after a short break | repeat `reference` |
| Planned recovery | `0.78 × reference` (as in ADR-0008) |
| Week before a B-race of 42 km or more | `0.60 × reference` |
| Post-race recovery | none |
| First, second week after post-race recovery (these resume from the held pre-race reference) | `0.80 ×`, then `1.00 ×` the pre-race `reference` |
| Taper | `0.70 ×`, then `0.50 ×`; none in race week |

A missed or shortened long run needs no special case: the next step starts from what was actually run. The step is 10% because [Frandsen (2025)](https://pmc.ncbi.nlm.nih.gov/articles/PMC12421110) found more overuse injuries when one run exceeded the 30-day longest by 10–30% (adjusted rate ratio 1.64, 95% CI 1.31–2.05). Steps of 1–10% were not shown to be safe: their estimate was +19% (−10% to +57%). The study looked at single runs and says its results do not cover several increases in a row, so a run of 10% steps is a judgement, not a finding. The existing 15% limit stays as the hard guard. The other multipliers are planning heuristics.

### 2. Peak and ceilings

The long run builds towards **30 km** and never goes past 35 km. In [Fokkema (2020)](https://pmc.ncbi.nlm.nih.gov/articles/PMC7496388/), marathon runners whose longest run was under 25 km finished about 13 minutes slower (95% CI 5–22), and going past 35 km was no better than 30–35 km. That is an association in 441 recreational marathon runners, not ultra runners, and may partly reflect faster runners training more.

Each week, the long run is the smallest of the table value, 45% of the weekly target, the day's `max_duration_min`, and the existing duration limits (180 minutes for a marathon, 210 for an ultra). When the day limit is what stops progress, the plan says so. The default Saturday limit of 150 minutes is about 23 km at the owner's easy pace.

### 3. The rest of the week fits around it

The long run is reserved first and the remaining distance is shared between other days. If the week would exceed 105% of its target, sessions give way in this order:

1. medium-long run
2. second quality session
3. easy-run length

### 4. Volume returns in steps after a race

After a B-race of 42 km or more, weekly volume climbs back over about three weeks: 68%, 80% and 92% of pre-race volume (planning heuristics). After two weeks of post-race recovery it starts at 80%. The volume check is not relaxed.

### 5. Say when the race is out of reach

When a race is more than twice the longest long run the plan can reach, the Plan tab says so and shows both distances. It informs only; it never changes the plan.

## Prototype results

A throwaway prototype of sections 1 and 2 (without the taper and post-race rules), on the owner's data with default settings. Km per Saturday:

| | 26 Dec | 2 Jan | 9 Jan | 16 Jan | 23 Jan | 30 Jan | 6 Feb |
|---|---|---|---|---|---|---|---|
| Today | 7.0 | 11.6 | 10.8 | 10.8 | 13.2 | 10.1 | 13.9 |
| Proposed | 12.4 | 13.9 | 15.5 | 17.0 | 18.6 | 14.7 | 10.8 |

- The readiness gates allowed every one of these runs.
- A 15% step gave the same runs up to 23 January, because the 15% guard rounds down to 5-minute steps. There is no reason to choose it over 10%.
- Without section 3, weeks overshoot: 39.7 km against a 32 km target this week, and 43.9 against 40.7 in the week of 4 January.
- Without the B-race, the long run reaches 20.1 km on 13 February and 20.7 km on 13 March. Some of those later runs were race-pace long runs that ignored the planned distance; both types must use `long_run_km`.

## Delivered results

The shipped engine on the same data gives 12.4, 13.9, 15.5, 17.0, 18.6, 13.9 and 10.8 km for the same Saturdays. Weekly totals before race week are 100–103% of target. After the B-race, weekly targets are 28.2, 34.9, 41.0 and 47.2 km, with long runs of 14.4 and 18.3 km.

## Acceptance criteria

1. No planned long run exceeds `1.10 ×` the reference, allowing for 5-minute rounding. In the two weeks after post-race recovery the reference is the one held from before the race.
2. A race never raises the reference.
3. Weekly totals stay within 105% of target when a long run is reserved.
4. After a B-race, weekly volume returns in steps, with the volume check unchanged.
5. A missed long run lowers or holds the next one. It is never made up.
6. Observed strain, amber or red readiness, and post-race recovery still remove the long run.
7. Dashboard, Calendar, `/api/simulate` and the Intervals.icu push show the same distance.
8. No long run is planned beyond 35 km.
9. Plans for races under 42 km are unchanged.

## Known limitation: 13 March stays a rest day in the reference plan

The proposal expected the stepped return to bring back the long run on 13 March. It does not, because the volume jump was not the main cause. On that Saturday the last 14 days contain two long runs, while the 14 before contain none: the race on Friday 12 February dropped out of the window the day before. Return steps from 62% to 90% of pre-race volume all left the day amber or red (43–63% modelled risk). It is 10–17% the next day.

Relaxing the check would hide real jumps, and moving the run to Sunday would hit that day's 75-minute limit. The forecast is left as it is, and will change with the training actually logged. The race warning (section 5) uses the planned long runs, so it can count one that a readiness check later removes.

## Open questions

- **Step size after several increases (implemented 2026-12-25):** `daily_plan.py` now applies a calendar-anchored 4th-week long-run hold (`HOLD_WEEK_ANCHOR`) during sustained builds.
- **Race-managed pause & smooth break decay (implemented 2026-12-25, Split 2 Option B):** `athlete.ordinary` aging pauses during `race_managed` blocks with explicit `0.80×` week-1 → `1.00×` week-2 return (`POST_RACE_WK1_LONG_MULT = 0.80`, `POST_RACE_RETURN_DAYS = 14`), `longest_recent_km` decays smoothly to `>= 0.70×` (`LONGEST_DECAY_MIN = 0.70`) instead of resetting to 0 km at day 28, hand-picked sessions enforce the race-free `longest_recent_km`/`STEP_MULT` cap, and mid-week A/B races drop `LONG` in race week.
- **Back-to-back long runs** for ultras stay manual/hand-picked only under ADR-0012.

## Alternatives considered

- **Raise the long run's share of the week.** Rejected: length would still depend on midweek sessions and would not build week to week.
- **Relax the volume check after races.** Rejected: it would hide a real jump in load.
- **Build backwards from a fixed peak distance.** Rejected: with little time it would force steps above 10%.
