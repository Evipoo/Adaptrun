# ADR-0012: A Daily Load Allowance Replaces Weekly Targets

- **Status:** Accepted
- **Date:** 2026-12-23
- **Supersedes:** ADR-0005 (rolling horizon optimizer), ADR-0008 sections on scheduled recovery periods and the plateau notice, ADR-0009's week allocation, ADR-0011's volume allocator and optimizer
- **Keeps:** ADR-0003 (heat), ADR-0004 (injury risk), ADR-0006 (progression and tests), ADR-0007 (taper search and race-day projection), ADR-0008's recovery debt and strain detector, ADR-0009's 10% long-run step, ADR-0010 (post-race recovery), ADR-0011's risk ceiling and chronic capacity ratio
- **Design:** `docs/daily-load-allowance-design.md`

## Context

The planner set a weekly distance and divided it over the days. Growth and recovery came in weekly steps, and a changed day had to be repaired inside its week. The daily allowance plan was built beside it as an opt-in.

Two engines meant two answers to "what do I run today?". The owner asked for a full switch, without the four-week side-by-side trial the design had called for.

## Decision

1. **One engine.** `build_daily_plan()` sets the kind and distance of each of the next 14 days. Today, the schedule, calendar, watch, prescriptions, simulator and race projection all read that plan through `assemble_adaptation_bundle()` in `backend/schedule.py`.
2. **Weeks are a result.** `backend/season.py` decides only phases, the taper and post-race weeks. Weekly distances are the sum of the days, and become a range beyond 14 days.
3. **No recovery weeks are booked.** The fatigue brake, sustained strain and daily readiness make days lighter when needed.
4. **The plan sets the size, `backend/sessions.py` sets the content.** It turns a hard day into threshold, VO2max, tempo, hills or a due test, based on phase, recency and the athlete's limiter. It never changes the distance, except to shorten a session after a failed one.
5. **Safety comes last and can only reduce.** Today's readiness gates still run on the finished day. Caution does not shorten a long run that the plan already kept inside the risk limits.
6. **No switch in settings.** To go back, revert the commit. The old settings and the `shadow_plans` table are ignored, not deleted.

Four faults found while wiring it up were fixed:

- A strained morning was shortened twice on the same day.
- A fixed day stayed fixed after the athlete swapped it or changed its limit.
- A hard session could be planned on a caution day.
- A run could be planned on a day whose risk already called for rest.

## What disappears

- Automatic medium-long runs, back-to-back runs, race-pace finishes in long runs. Medium-long and back-to-back sessions can still be picked by hand.
- Build rate, starting volume and plateau settings, and the mileage hold for low compliance. Risk tolerance sets growth speed.
- Moving sessions to cooler days. Heat still adjusts paces.

## Consequences

- An athlete whose risk sits above the caution level gets few hard sessions, because a hard day needs a clear morning. In a replay of the owner's 240 days from April to December 2026, only 3 days were hard.
- Growth and brake values are judgement, not published thresholds. The side-by-side comparison was skipped, so real use is the first test on an athlete.
- The replay (`research/replay_daily_plan.py`) checks limits, not injury outcomes.
