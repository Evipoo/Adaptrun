# ADR-0010: Shared Post-Race Recovery Rules and a 14-Day Hold on Hard Sessions

- **Status:** Accepted (amended 2026-12-26). Implemented in `backend/post_race.py`, `backend/long_run.py`, and `backend/season.py`.
- **Date:** 2026-12-22
- **Related:** ADR-0005 (Rolling Horizon), ADR-0009 (Long-Run-First Progression, section 4)

## Context

After a race of 40 km or more, a gate caps running for 7, 10 or 14 days. Its rules existed in four copies: one for logged days and three for forecasts. They disagreed. After a 43.2 km race the live app gave two rest days and the forecast one, and the forecast reached the 70% cap a day early. Races of 66 km or more differed too. A forecast made on the evening of the race did not apply the gate at all.

The gate also ended before hard running was sensible. In the owner's forecast for a 43.2 km race on 12 February, a threshold session was planned on day 11.

## Decision

1. **One set of rules.** Logged days and forecasts all use `backend/post_race.py`. The live version's caps are kept: two rest days, 45% up to 60% of the gate, then 70%. Gate length is unchanged.
2. **Hard sessions wait 14 days** after a race of 40 km or more. Speedwork, race-pace long runs, back-to-back fatigue runs, fitness assessments and calibration tests are held. Easy runs, strides and easy long runs are allowed once the gate ends. A hard session the athlete picks for today is changed to easy.

The race day is day 0, so hard sessions can return on day 15.

## Evidence

This is a safety margin. In [seven Boston Marathon runners](https://doi.org/10.1249/00005768-197901130-00003), effort at a fixed pace was still raised 6–7 days after the race and back to normal at 13–15 days. In [86 marathon runners](https://doi.org/10.1519/jsc.0000000000003167), creatine kinase took 144 hours to normalise and LDH 192 hours, while CRP was still raised at 192 hours. Only the abstracts were read. Neither study tested when to resume hard training, and the volume caps have no published source.

## Consequences

- Recovery follows race distance, not effort. A race run easily gets the same hold.
- **Amendment (2026-12-25 — distance-scaled recovery & strict enforcement):** Full recovery weeks after A/B races are unified by distance in `backend/long_run.py:post_race_recovery_weeks()` and `backend/season.py:POST_RACE_SHARES_BY_WEEKS` (`<15 km`: 0w; `15–29.9 km`: 1w at `70%`; `30–65 km`: 2w at `45% → 68%`; `>65 km`: 3w at `35% → 55% → 72%`). `daily_plan.py` and `sessions.py` strictly enforce `EASY`/`RACE_RECOVERY` across both gate and 14-day hard-session hold days (never upgrading back to `LONG`, never bypassed by calibration tests), mid-week races omit `LONG` in race week, and `_project()` preserves pre-today gates.
- **Amendment (2026-12-26 — recovery weeks after long C races):** A C race of 40 km or more now gets the same recovery weeks as an A or B race of that distance (owner decision). Recovery follows distance, not priority; before this, weekly volume could triple once the gate ended. Still true of every C race: no taper and no race-week cut. C races under 40 km have no recovery weeks. The cost is a lower peak before a later A race.
- Weekly volume steps still start on Mondays, so volume recovery still depends on the race weekday.
- In the owner's forecast, 23 February changes from threshold to easy. The first race-pace long run stays on 27 February, day 15.
