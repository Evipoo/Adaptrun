# Daily load allowance: design

- **Status:** Built, and the only engine since 2026-12-23 (ADR-0012).
- **Supersedes and keeps:** see ADR-0012.

## Goal

Each day gets the run that best serves the race, paid for from a load allowance. The weekly total is a result, not an input.

The injury-risk budget cannot do this alone. Filled to its limit, it let a steady 50 km/week runner exceed 110 km/week within 8 weeks at every tolerance, including Very Low. It stays as a separate hard stop.

## 1. The allowance

The allowance is a balance of training load. It refills daily and running spends it. Hard running costs more per km than easy running.

| Rule | Value | Basis |
|---|---|---|
| Daily refill | `R`, starting at the load you currently absorb per day | |
| Growth of `R` | 2.5 / 4.0 / 5.5 / 7.0 / 8.5% a week, Very Low to Very High (`WEEKLY_GROWTH`) | Even 1.5% brackets capped below 20%/2wk (Damsted 2019) and <2×/8wk, compounded daily as `(1 + g * brake_factor)^(1/7)` |
| When `R` grows | When the last 7 days averaged at least 90% of `R`, with `brake_factor > 0`, no comeback, and no active strain | Proportional growth scaling replaces the binary `brake >= 1.0` gate; strain-day loads (`refill_cap < 1.0` / `strained`) are share-normalized in `recent` with the delta stored in `race_extra` so growth resumes without a 3–5d hangover |
| Fatigue brake | Single-knob linear brake: refill falls by up to 30% as recovery debt goes from 75% to 125% of its limit (`BRAKE_START=0.75, BRAKE_FULL=1.25, BRAKE_DEPTH=0.30`). **No wearable mileage bonus** — biometrics act strictly as downward safety gates | Debt from ADR-0008 (`RECOVERY_DEBT_LIMITS`: 2.40 / 3.85 / 5.25 / 6.65 / 8.10); calibrated above `58g · margin / BRAKE_START` so steady on-plan builds keep `brake == 1.0` |
| Poor sleep or HRV | Refill ×0.6 that day | Heuristic |
| Maximum balance | 3 days of refill (`MAX_BALANCE_DAYS = 3.0`), raised up to **6 days** (`MAX_WEEKEND_BALANCE_DAYS = 6.0`) for weekend-only runners based on `usual_break_days` | Allows a long run or weekend running without piling up unbounded rest |

`R` stops growing at the race need (section 2). Growth is still an assumed rate, but it is continuous, can be saved up, and pauses when training is not absorbed. It is not a weekly step.

Risk tolerance changes growth speed and the injury-risk ceiling. The single-run limit is at most 10% above the longest run of the last 30 days at every tolerance.

**Prototype, 50 km/week start, no upper limit.** The real workout selector was not used.

| Tolerance | Week 1 | Week 8 | Week 16 |
|---|---|---|---|
| Very Low | 52 | 62 | 76 |
| Low | 53 | 67 | 86 |
| Normal | 53 | 72 | 95 |
| High | 53 | 77 | 108 |
| Very High | 53 | 83 | 124 |

Rejected: a ceiling on 7-day against 42-day load. It let week 1 jump from 50 to between 66 and 77 km at modest settings.

### Growth evidence

No study identifies a best or safe weekly rate, or supports a different rate per tolerance level.

| Study | Finding on weekly change |
|---|---|
| [Buist 2008](https://doi.org/10.1177/0363546507307505), randomised, 532 novices | About 10% against 24% a week: injuries 20.8% and 20.3% |
| [Frandsen 2025](https://pmc.ncbi.nlm.nih.gov/articles/PMC12421110/), 5,205 runners | No link with week-to-week change. A single run more than 10% beyond the 30-day longest: 64% higher injury rate |
| [Damsted 2019](https://doi.org/10.2519/jospt.2019.8541), 261 half-marathon trainees | 20–60% rises: more injuries than under 20% at day 21, no significant difference at days 56 and 98 |
| [Nielsen 2014](https://doi.org/10.2519/jospt.2014.5164), 874 novices | Over 30%: more distance-related injuries, not statistically significant (HR 1.59, 0.96–2.66) |
| [New York City Marathon 2023](https://doi.org/10.1136/bjsports-2022-105670), 735 runners | More days with 7-day load at least 1.5 × the 28-day average: slightly more injuries |

- 3–7% is therefore cautious by the evidence. The slower end is a preference, not a proven protection. The trials were short and mostly low mileage, so they do not show that 10–24% can be sustained for months or at high mileage.
- In the original prototype the binary brake (`brake >= 1.0`) created a limit cycle where the brake, not the rate, set the pace. The 2026-12-25 remediation (Split 1 Option B) switched to proportional `brake_factor` growth scaling, recalibrated `RECOVERY_DEBT_LIMITS`, removed the wearable mileage bonus, and priced `weekly_km(refill, n_hard)` by actual allowed hard-day frequency so all-easy / risk-gated / 2-day runners grow instead of detraining. On 2026-12-27, `WEEKLY_GROWTH` was widened to even 1.5% brackets (`2.5–8.5%`) with proportionally scaled `RECOVERY_DEBT_LIMITS` (`2.40–8.10`).
- Starting at 75% of the debt limit with the recalibrated limits keeps steady on-plan builds at `brake == 1.0`, and the 8-week rise stays strictly below doubling at every tolerance (`1.085^8 ≈ 1.92×`, +17.7%/2wk).
- The strongest finding concerns single runs, so the 10% cap applies at every tolerance (owner decision, 2026-12-23).
- The cap can slow a build. At 40 km/week with a longest run of 11 km, it trailed a 15% cap by up to 4.7 km and caught up in week 11 of a 16-week marathon build. Starting from 14 km, the gap closed by week 6. [Mockup](https://claude.ai/artifact/JwdijkhYhotCkEUV3v9jyC) (private to the owner).
- Long runs are rounded to the minute, never above the cap. Rounding to 5 minutes cut growth to about 8% a week in the current engine.

## 2. What the race needs

The athlete picks an ambition per race. Values are the **peak** week and the longest run. The longest run is a flexible guide (see Long runs below).

| Race | Finish well | Run strongly | Chase a time | Evidence |
|---|---|---|---|---|
| Up to 12 km | 25 / 10 km | 40 / 13 km | 60 / 16 km | Volume fair; long run judgement |
| Half (12–25 km) | 35 / 16 km | 50 / 19 km | 70 / 22 km | Volume good; long run: only 22 km is supported |
| Marathon (25–45 km) | 55 / 27 km | 70 / 30 km | 85 / 32 km | Volume good; long run fair |
| Ultra 45–65 km | 60 / 30 km | 80 / 32 km | 100 / 35 km | Judgement |
| Ultra over 65 km | 70 / 30 km | 90 / 32 km | 110 / 35 km | Weak; long run judgement; nothing solid beyond 100 km |

- **Goal time:** for a half or marathon it replaces the ambition's peak week. The longest run comes from the ambition column with the nearest peak week.

| Half goal | Peak week | Marathon goal | Peak week |
|---|---|---|---|
| Under 1:30 | 80 km | Under 3:00 | 100 km (data: 121, capped by judgement) |
| 1:30–1:45 | 56 km | 3:00–3:30 | 89 km |
| 1:45–2:00 | 48 km | 3:30–4:00 | 80 km |
| 2:00–2:15 | 40 km | 4:00–4:30 | 68 km |
| Over 2:15 | 35 km | Over 4:30 | 64 km |

- The athlete's own `target_peak_km` overrides both. Weekly hours cap everything.
- Someone already above the need holds their volume, and gains go into quality.
- If the peak week or the protected long run cannot be reached in time, the plan says so early and shows what is realistic. It never speeds up the build.
- Ultra rows are labelled low confidence in the app.
- There is no race-pace distance target: no good basis was found. Workout selection keeps that job.
- **Smooth interpolation (`backend/race_need.py`):** Distance knots (`5 / 10 / 21.1 / 42.2 / 60 / 100 km`) and goal-time knots (`_HALF_GOALS`, `_MARATHON_GOALS`) are interpolated smoothly rather than stepped at bracket boundaries, and the target long run is capped by `min(MAX_KM=35.0, 0.90 * distance_km, 0.45 * peak_km)`.
- **Long-run build plateau & hold:** Build targets hold near `peak / 1.26` (`PEAK_PLATEAU_DIV`) until the final `5` ramp weeks (`PEAK_RAMP_WEEKS`), with a calendar-anchored 4th-week long-run hold (`HOLD_WEEK_ANCHOR`). When an upcoming B-race falls before the A-race within 24 weeks, the build ceiling before that B-race is floored at the B-race's `peak_km` (still capped by `weekly_cap_km`, `WEEKLY_GROWTH`, and injury risk).
- **Continuous hard-session ramp:** The 1st hard session ramps continuously from `20 → 30 km/week`; the 2nd ramps from `40 → 50 km/week`.
- **No race:** the athlete picks Maintain (default) or Build. Build grows slowly up to the weekly hours limit.

### Long runs

**Just enough growth.** Each week the long run grows by the steady rate that reaches its target one week before the build ends, recalculated weekly:

`rate = (target / longest run in the last 30 days) ^ (1 / weeks left)`

- Never more than 10% beyond the longest **training** run of the last 30 days (races excluded), or **45% of the week** (`MAX_WEEK_SHARE = 0.45`) for 3+ run days — raised to **60% (`WEEKEND_ONLY_MAX_SHARE = 0.60`)** for 2-day/weekend-only schedules. Beyond the protected distance, long runs keep at least **50% of the week** when capped by `min(ceiling, cap, 0.50 * week_km)` in `week_shape()`, and easy runs get the rest.
- From 40 km/week and a 14 km longest run, growth is about 6% a week. Missing the week 5 and week 10 long runs, the prototype still reached 30 km.

**Protected distance.** Below it, the long run has priority. Above it, the long run grows only while the week's other runs average at least 80% of their length at the start of the build.

| Race | Protected up to |
|---|---|
| Marathon and ultra | 25 km, or the target if lower |
| Half, "chase a time" | 22 km |
| Other half, and up to 12 km | None |

- Only a missed protected distance triggers a warning, with a longer build or lower ambition suggested. Missing a guide does not.
- The 80% floor, 45% ceiling and ultra protection are judgement. A strict "never shorten other runs" rule was rejected: it froze the long run of anyone already at peak volume.

### Volume and long-run evidence

These sources show what runners did, not what a race requires. Faster runners also train more.

- [Vickers & Vertosick 2016](https://link.springer.com/article/10.1186/s13102-016-0052-y), raw data: 2,160 of 2,303 runners had usable mileage. Peak week was a median 1.26 × the typical week. The goal-time table uses median peak weeks for runners whose longest race was that distance. Against times predicted from shorter races, marathoners peaking at 48–64 km were 9.3% slower and those at 80–97 km 5.8% slower; half marathoners 3.0% and 1.5%.
- [Fokkema 2020](https://pmc.ncbi.nlm.nih.gov/articles/PMC7496388/): marathoners averaging over 65 km/week were faster, under 40 km slower. Adjusted for volume and pace, a longest run under 25 km went with a 13.4-minute slower marathon than 30–35 km; 25–30 km with 6.4 minutes (not quite significant); over 35 km showed no clear difference. For the half, over 21 km went with a 3.9-minute faster finish than 15–21 km; under 15 km showed no difference.
- [161 km race](https://pmc.ncbi.nlm.nih.gov/articles/PMC5609674/), 26 runners: finishers' longest run was 56 km, non-finishers' 38 km. The app keeps its 35 km cap, so its ultra long runs are not evidence-based.
- [Training intensity of 119,452 marathoners](https://repository.londonmet.ac.uk/9883/3/The_TID_of_recreational_runners_-_v3_-_clean.pdf): average 45 km/week over 16 weeks.
- [100 km racers](https://pmc.ncbi.nlm.nih.gov/articles/PMC4425319/) averaged 70 km/week and [2018 Comrades runners](https://pmc.ncbi.nlm.nih.gov/articles/PMC12327882/) 54 km/week. Converting to peaks with the marathon ratio is an assumption.

## 3. Choosing each day

Never overridden: rest days, long-run day, maximum weekly hours, maximum daily time. The system may change the number of run days and hard sessions, with at most two hard sessions a week and never on consecutive days.

Each day the planner schedules the next 14 days so the balance never goes below zero and every day stays under the Overload Risk Index ceiling and single-run limit. For races of 42 km or more, the long run is protected alongside hard sessions (`protect_long = race is not None and float(race.distance_km) >= 42.0`); easy days take the rest.

**Stability setting ("keep today fixed" / `plan_keep_two_days_fixed`):** When on (default), previously shown today and tomorrow are held fixed unless safety (medical, post-race recovery, risk limit, strain) reduces them to shorter, easier, or rest. When off, any day may change until today's run has started. Later changes under 10% are ignored.

**Extra running** spends the balance, so later easy days shrink and the long run is protected.

## 4. Missed days and breaks

After a missed day the app asks why. The question can be skipped.

| Situation | Allowance |
|---|---|
| 1–2 days, rest, busy or skipped | Keeps refilling; the coming days are recalculated |
| Ill or injured, any length | No refill |
| 3 or more days, any reason | Counts as a break |

After a break, the plan returns to the pre-break level, not to an average that includes the break. Non-medical breaks use a smooth continuous curve (`COMEBACK_KNOTS`) scaled by `risk_tolerance` (`VERY_LOW: 1.25×`, `LOW: 1.10×`, `NORMAL: 1.00×`, `HIGH: 0.80×`, `VERY_HIGH: 0.65×`), with `easy_only_days` / `easy_only_runs` scaled proportionally; **medical breaks** keep the conservative step table (`COMEBACK_STEPS`: `3–6d → 85%/7d`, `7–13d → 60%/21d`, `14+d → 45%/35d`, `7` easy-only days) regardless of `risk_tolerance`:

| Days off (non-medical, `NORMAL` baseline) | First refill | Back to full refill after | Easy-only days |
|---|---|---|---|
| 3 | 90% | 4 days | 3 |
| 7 | 75% | 10 days | 5 |
| 10 | 61% | 18 days | 7 |
| 14 | 55% | 22 days | 7 |
| 28+ | 45% | 35 days | 7 |

- Beyond day 13, `R` falls smoothly by 1% for each day past 13 (`DETRAINING_FREE_DAYS = 13`, `DETRAINING_PER_DAY = 0.01`), down to a floor of `max(COLD_START_WEEKLY_KM = 20.0, 0.50 * pre_break_R)` (`DETRAINING_MIN_KEEP = 0.50`) — **no 27→28d cliff** (Split 2 Option B).
- Over 63 days off, the floor stays at `max(COLD_START_WEEKLY_KM = 20.0, 0.50 * pre_break_R)` while `longest_recent_km` decays smoothly to `>= 0.70×` (`LONGEST_DECAY_MIN = 0.70`) instead of resetting to 0 km.
- On return from a break, the break's lead-in zero days are stripped from `recent` and each comeback day appends share-normalized load (`min(load / max(comeback.share, 0.25), 6.0 * refill)`) to `recent`, so growth resumes immediately once the comeback completes when training is absorbed (and stays paused if comeback runs are under-run).
- The first easy-only runs back (up to 3) are easy, with no long run and no hard session during the easy-only window. If the long-run day falls there, it becomes an easy run.
- The fatigue baseline and longest-run reference are held through the break. Without this, a 10-day break still had not recovered to its pre-break week by week 16. With it, the prototype was back in week 8, after a break in weeks 4–5.
- **The injury score needs a matching rule.** After 10 days off, the prototype's score peaked at 58% because the rebuild was compared with the break's low mileage. For breaks of up to 27 days, load ratios compare against the held baseline (reduced by the same 1% a day). Every other risk factor still applies, and medical return-to-run limits (50%, then 75%) still win.
- If time runs out, the peak is lower. The taper is not shortened.

### Rules added while building

Replaying the owner's logged training exposed gaps in the rules above. Runners who follow a plan exactly never triggered them. All values are judgement.

| Gap | Rule |
|---|---|
| Overspending could stop all running for weeks | The balance never falls below −1 day of refill, and is repaid over the next 7 days. Sustained overload is left to the fatigue brake. Only the larger of the brake and the repayment applies on a day, because both measure the same running |
| Rest the plan itself asked for was treated as a break | Days spent repaying, and planned rest, do not count towards a break (capped at `MAX_PLANNED_GAP_DAYS = 7`); medical zero-run days earn no refill even on negative balance |
| Saved allowance after time off | At most 1 day |
| `R` drifted above real training, or lagged below it | At most 1.05 × the highest 7-day average of the last 28 ordinary days, and at least the 28-day average; `athlete.ordinary` aging pauses during `race_managed` blocks with explicit `0.80×` week-1 → `1.00×` week-2 return (ADR-0009) |
| Regular rest days looked like breaks | A break is 3 days off, or one more than the gap the athlete regularly takes (up to 7) |
| Saved allowance could make one week jump | Any 7 planned days cost at most 1.05 × 7 × `R`, and no week exceeds the race peak |
| Which runs shrink first | Easy runs to half, then long and hard runs to half, then all. A long or hard run cut below 70% becomes easy (`MIN_HARD_MIN = 25` min) |
| Run days | The athlete's recent number of runs. Missed runs move to days left in the week. Another run is added only when easy runs would grow by over 40% |
| Runs too short to be worth it | Under 3 km becomes rest |
| Around a race | At most 5 km the day before; easy only for 2 days after; mid-week A/B races omit `LONG` in race week |
| A long C race raised the allowance for weeks | A C race still has no taper or race-week cut. Its load counts in full as fatigue, spending and a week absorbed, but as one normal day in the 28-day averages that can raise `R` |
| Volume jumped back a week after a long C race | A C race of 40 km or more gets the same recovery weeks as an A or B race (ADR-0010, owner decision 2026-12-26); shorter C races get none. Days inside the post-race gate save up no allowance in the forecast, as already in logged history |

"Tomorrow" becomes fixed on the morning it is first shown as tomorrow (`plan_history.remember_plan()`). The 1st hard session ramps continuously from `20 → 30 km/week`, and the 2nd from `40 → 50 km/week`.

## 5. Recovery and taper

Scheduled recovery weeks go. Lighter days come from the fatigue brake and appear as a note such as "lighter for the next 4 days". Pre-race taper and post-race recovery remain fixed rules. The observed-strain detector stays as a safety reduction.

## 6. Screens

- **Today:** just the run, a one-line reason, the allowance, today's limit, and the next four days. On a restricted day the reason itself states the limit ("Up to 5 km, or rest").
- **Plan:** a likely weekly range that widens further out, with the race need marked. Exact distances only for the next 14 days.
- **Race form:** ambition, optional goal time, and the resulting need.
- Mockups: [Today card](https://claude.ai/artifact/XrX2UiFHy8TiRYguvzeFfE), [allowance](https://claude.ai/artifact/YT1Vdi9HL5hMNDTMkL7p9M) (private to the owner).

## 7. Checks

`research/replay_daily_plan.py` replays past data through the engine and reports broken limits. `tests/test_daily_plan.py` follows the plan for months. These check behaviour; they cannot show injury outcomes. The owner chose to skip the planned four-week side-by-side comparison.

Reject if any of these happens in simulation or real use:

1. Volume more than doubles in 8 weeks.
2. A limit the athlete set is broken.
3. A long run exceeds its single-run limit or 45% of the week.
4. The plan does not recover from a break although there was time.
5. A fixed day changes for any reason other than safety.
