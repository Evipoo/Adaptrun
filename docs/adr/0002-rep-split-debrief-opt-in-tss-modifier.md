# ADR-0002: Rep-Split Debrief Persistence and Opt-In Quality Load Adjustment

Structured Intervals.icu quality runs extract compact **Work Rep** summaries into `activities.payload` (`work_reps`, filtered to `is_interval_or_race` sessions with `>= 2` `WORK` intervals) to power a display-first **Rep-Split Debrief**, paired with a reversible one-shot **Quality Load Adjustment** (`next_quality_tss_modifier`, trimming main-set reps/minutes `-10% / -18% / -25%`) triggered explicitly by the athlete.

## Considered Options

- **Automatic compliance deduction or `failed_workout` archetype step-down:** Rejected because GPS glitches, traffic stops, or manual lap errors on watches would silently corrupt compliance scores or downgrade subsequent speedwork when only a light volume trim was needed.
- **Re-fetching raw lap streams on every dashboard render:** Rejected to avoid extra Intervals.icu API calls and rate-limit exposure, while omitting easy-run auto-laps keeps SQLite storage overhead minimal (~300 bytes per quality session).

## Consequences

- Automated compliance scoring and `last_quality_failed` remain untouched unless the athlete explicitly triggers an adjustment, and the one-shot TSS scale keeps the scheduled quality archetype intact while expiring automatically after the next quality run or 10 days.
- **Audit remediation note (2026-12-25):** `hot_start_pct` now compares Rep 1 against the target zone band midpoint (or explicit prescribed pace) rather than the zone slow edge, eliminating false positive hot-start trim suggestions.
