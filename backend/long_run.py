"""Long-run-first progression for A and B races of 42 km or more (ADR-0009).

Each week of the plan gets its own long-run distance, and the rest of the week is fitted around it.
`reference` is always the longest *training* run in the last 30 days: a race never raises it.

The multipliers are planning heuristics. The 10% step is a judgement based on a single-run finding
(Frandsen 2025), not a proven safe rate of progression.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Sequence

from .config import EngineConfig, resolve_day_constraint
from .models import RaceGoal
from .recovery import SUGGESTED_MULT

MIN_RACE_KM = 42.0
# Beyond this the plan is still building general base, and an early climb would only have to be held.
MAX_WEEKS_OUT = 24
REFERENCE_DAYS = 30
STEP_MULT = 1.10
PRE_B_RACE_MULT = 0.60
RETURN_MULTS = (0.80, 1.00)
TAPER_MULTS = (0.70, 0.50)
PEAK_KM = 30.0
MAX_KM = 35.0
MAX_WEEK_SHARE = 0.45
WEEK_OVERSHOOT = 1.05
# Weekly volume in the weeks after post-race recovery, as a share of pre-race volume.
RETURN_VOLUME_MULTS = (0.68, 0.80, 0.92)
OUT_OF_REACH_RATIO = 2.0

_FALLBACK_SHARE = 0.32  # long-run share assumed where this progression does not apply
_FALLBACK_KM = 10.0     # first long run when there is no training run to build on
_POST_RACE_PHASES = ("Post-Race Recovery", "Post-B-Race Recovery")


@dataclass(frozen=True)
class LongRunSettings:
    """Athlete limits the plan needs: which day the long run is on, how long it may be, and easy pace."""

    cfg: Optional[EngineConfig] = None
    z2_sec_km: float = 330.0

    def day_for_week(self, monday: date) -> tuple:
        """Returns `(long-run date, max minutes)`: the pinned day, else the longest free day, weekend first."""
        if self.cfg is None:
            return monday + timedelta(days=5), None
        best = None
        for i in (5, 6, 4, 3, 2, 1, 0):
            d = monday + timedelta(days=i)
            day = resolve_day_constraint(self.cfg, d)
            minutes = int(day["max_duration_min"])
            if day["role"] == "UNAVAILABLE" or minutes <= 0:
                continue
            if day["role"] == "PIN_LONG_RUN":
                return d, minutes
            if day["role"] == "AUTO" and (best is None or minutes > best[1]):
                best = (d, minutes)
        return best or (None, None)


def long_run_settings(cfg: EngineConfig, zones_info: Optional[dict]) -> LongRunSettings:
    z2 = next((z for z in (zones_info or {}).get("zones", []) if z["zone"] == "Z2"), None)
    pace = (float(z2["pace_fast_sec"]) + float(z2["pace_slow_sec"])) / 2.0 if z2 else 330.0
    return LongRunSettings(cfg=cfg, z2_sec_km=pace)


def is_long_race(race: RaceGoal) -> bool:
    return race.priority.upper() in ("A", "B") and float(race.distance_km) >= MIN_RACE_KM


def post_race_recovery_weeks(race: RaceGoal) -> int:
    """Full weeks of post-race recovery the plan schedules after the race week."""
    dist = float(race.distance_km)
    if race.priority.upper() == "A":
        return 3 if dist > 65.0 else 2
    if race.priority.upper() == "B":
        return 2 if dist >= 50.0 else (1 if dist >= 40.0 else 0)
    return 0


def return_week(race: RaceGoal, monday: date) -> Optional[int]:
    """Which week back after post-race recovery this is (1 = first), or None before that.

    Callers rule out weeks the plan itself labels as recovery, so a week the plan has already opened up
    counts as the first one.
    """
    since_race = (monday - _monday(race.race_date)).days // 7
    n = since_race - post_race_recovery_weeks(race)
    return max(1, n) if since_race >= 1 and n >= 0 else None


def return_volume_mult(race: RaceGoal, monday: date) -> Optional[float]:
    """Share of pre-race weekly volume for this week back, or None once volume is fully restored.

    A second recovery week already reaches the first step, so those plans start on the next one.
    """
    n = return_week(race, monday)
    if n is None:
        return None
    step = n - 1 + max(0, post_race_recovery_weeks(race) - 1)
    return RETURN_VOLUME_MULTS[step] if step < len(RETURN_VOLUME_MULTS) else None


def training_runs(daily_metrics: Optional[List[dict]], race_dates: Iterable[date]) -> Dict[date, float]:
    """Longest run per logged day, leaving out races."""
    excluded = set(race_dates)
    runs: Dict[date, float] = {}
    for m in daily_metrics or []:
        try:
            d = date.fromisoformat(str(m["date"])[:10])
        except (KeyError, ValueError, TypeError):
            continue
        runs[d] = float(m.get("today_max_run_km") or 0.0)
        if m.get("post_race_recovery_active") and int(m.get("post_race_day") or 0) == 1:
            excluded.add(d - timedelta(days=1))  # a race that was never entered as a goal
    return {d: km for d, km in runs.items() if km > 0.0 and d not in excluded}


def reference_km(runs: Dict[date, float], day: date) -> float:
    """Longest training run in the 30 days before `day`."""
    return max((runs.get(day - timedelta(days=i), 0.0) for i in range(1, REFERENCE_DAYS + 1)), default=0.0)


def reference_from_history(max_run_hist: Sequence[float], day: date, race_dates: Iterable[date]) -> float:
    """`reference_km` for the simulators, whose history is a list of daily maxima ending the day before `day`."""
    excluded = set(race_dates)
    return max(
        (km for i, km in enumerate(reversed(max_run_hist[-REFERENCE_DAYS:]), 1)
         if day - timedelta(days=i) not in excluded),
        default=0.0,
    )


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _floor1(km: float) -> float:
    return math.floor(km * 10.0 + 1e-6) / 10.0


def add_long_runs(
    weeks: List[dict],
    races: List[RaceGoal],
    daily_metrics: Optional[List[dict]],
    today: date,
    target_race_km: float,
    settings: Optional[LongRunSettings] = None,
    first_week_back: bool = False,
    step_mult: Optional[float] = None,
) -> dict:
    """Adds `long_run_km` and its companions to every week in place, and returns the plan's long-run outlook.

    `long_run_km` is None where this progression does not apply and 0.0 where no long run is planned.
    """
    settings = settings or LongRunSettings()
    eff_step = STEP_MULT if step_mult is None else min(STEP_MULT, max(1.01, float(step_mult)))
    race_dates = {r.race_date for r in races}
    runs = training_runs(daily_metrics, race_dates)
    long_races = sorted((r for r in races if is_long_race(r)), key=lambda r: r.race_date)
    recovering_races = [r for r in races if post_race_recovery_weeks(r) > 0]
    race_cap_min = 210 if target_race_km >= 50.0 else (180 if target_race_km >= 35.0 else 150)
    day_limited: List[tuple] = []

    for idx, wk in enumerate(weeks):
        monday = date.fromisoformat(wk["start_date"])
        day, day_min = settings.day_for_week(monday)
        target = float(wk["target_km"])
        wk.update(long_run_km=None, long_run_date=day.isoformat() if day else None,
                  long_run_floor_km=None, long_run_limit=None)
        reference = reference_km(runs, day) if day else 0.0
        governed = any(
            0 <= (_monday(r.race_date) - monday).days // 7 <= MAX_WEEKS_OUT for r in long_races
        )
        if not governed:
            km = _FALLBACK_SHARE * target
            planned = min(km, eff_step * reference) if reference else min(km, _FALLBACK_KM)
        elif day is None:
            wk["long_run_km"] = planned = 0.0
        else:
            planned, floor_km, limit = _week_long_run(
                wk, idx, monday, day, day_min, reference, runs, long_races, recovering_races,
                race_cap_min, settings.z2_sec_km, first_week_back, step_mult=eff_step,
            )
            wk.update(long_run_km=planned, long_run_floor_km=floor_km, long_run_limit=limit)
            if limit == "day_limit":
                day_limited.append((day, day_min, planned))
        already_ran = day == today and any(
            str(m.get("date"))[:10] == today.isoformat() and float(m.get("run_km") or 0.0) > 0.0
            for m in (daily_metrics or [])[-2:]
        )
        if day is not None and day >= today and not already_ran and day not in race_dates and planned > 0.0:
            runs[day] = max(runs.get(day, 0.0), planned)

    return _outlook(weeks, long_races, race_dates, runs, today, day_limited, step_mult=eff_step)


def _week_long_run(
    wk: dict, idx: int, monday: date, day: date, day_min: Optional[int], reference: float,
    runs: Dict[date, float], long_races: List[RaceGoal], recovering_races: List[RaceGoal],
    race_cap_min: int, z2_sec_km: float, first_week_back: bool,
    step_mult: float = STEP_MULT,
) -> tuple:
    """Returns `(km, floor_km, limit)` for one week where the progression applies."""
    phase = str(wk.get("base_phase") or wk["phase"])
    races_this_week = [r for r in long_races if _monday(r.race_date) == monday]
    if races_this_week or phase == "Race Week (A)" or phase in _POST_RACE_PHASES:
        return 0.0, None, None

    # First weeks after post-race recovery resume from the pre-race reference, not from the race.
    floor_km = None
    return_mult = None
    past = [r for r in recovering_races if _monday(r.race_date) < monday]
    if past:
        last = max(past, key=lambda r: r.race_date)
        n = return_week(last, monday)
        if n is not None and n <= len(RETURN_MULTS):
            held = reference_km(runs, last.race_date)
            if held > 0.0:
                reference = max(reference, held)
                floor_km = round(held, 2)
                return_mult = RETURN_MULTS[n - 1]

    limits: Dict[str, float] = {}
    if reference <= 0.0:
        limits["step"] = min(_FALLBACK_KM, _FALLBACK_SHARE * float(wk["target_km"]))
    elif phase == "Taper":
        weeks_to_race = min(
            ((_monday(r.race_date) - monday).days // 7 for r in long_races if _monday(r.race_date) > monday),
            default=1,
        )
        limits["taper"] = TAPER_MULTS[-1 if weeks_to_race <= 1 else 0] * reference
    elif return_mult is not None:
        limits["return"] = return_mult * reference
    elif idx == 0 and first_week_back:
        limits["return"] = reference
    else:
        limits["step"] = step_mult * reference
        limits["peak"] = max(PEAK_KM, min(reference, MAX_KM))

    if reference > 0.0:
        if day.isoformat() in (wk.get("recovery_days") or []) or "Mini-Taper" in phase:
            limits["recovery"] = SUGGESTED_MULT * reference
        if any(
            r.priority.upper() == "B" and _monday(r.race_date) == monday + timedelta(days=7) for r in long_races
        ):
            limits["pre_race"] = PRE_B_RACE_MULT * reference
    limits["week_share"] = MAX_WEEK_SHARE * float(wk["target_km"])
    limits["max"] = MAX_KM
    limits["race_duration"] = race_cap_min * 60.0 / z2_sec_km
    if day_min is not None:
        limits["day_limit"] = day_min * 60.0 / z2_sec_km
    limit = min(limits, key=limits.get)
    return _floor1(limits[limit]), floor_km, limit


def _outlook(
    weeks: List[dict], long_races: List[RaceGoal], race_dates: set, runs: Dict[date, float],
    today: date, day_limited: List[tuple],
    step_mult: float = STEP_MULT,
) -> dict:
    """Longest long run the plan reaches before each race, and what the athlete should know about it."""
    end = date.fromisoformat(weeks[-1]["start_date"]) + timedelta(days=7) if weeks else today
    out, warnings = [], []
    for race in (r for r in long_races if today <= r.race_date < end):
        longest = max(
            (km for d, km in runs.items() if today - timedelta(days=REFERENCE_DAYS) <= d < race.race_date),
            default=0.0,
        )
        out_of_reach = longest > 0.0 and float(race.distance_km) > OUT_OF_REACH_RATIO * longest
        out.append({
            "name": race.name, "date": race.race_date.isoformat(), "distance_km": race.distance_km,
            "longest_run_km": round(longest, 1), "out_of_reach": out_of_reach,
        })
        if out_of_reach:
            warnings.append(
                f"{race.name} is {race.distance_km:g} km, but the longest training run this plan reaches before it "
                f"is {longest:.1f} km. Treat it as a big jump: run it easily, or choose a shorter distance."
            )
    if day_limited:
        day, minutes, km = day_limited[0]
        warnings.append(
            f"Your {day.strftime('%A')} limit of {minutes} minutes holds the long run at about {km:.0f} km "
            f"from {day.day} {day.strftime('%b')}. Raise the limit to let it grow."
        )
    return {
        "applies": any(wk["long_run_km"] is not None for wk in weeks),
        "races": out,
        "warnings": warnings,
        "race_dates": sorted(d.isoformat() for d in race_dates),
        "step_mult": round(step_mult, 3),
    }


def long_run_context(day: date, periodization: Optional[dict]) -> Optional[dict]:
    """The planned long run for `day`'s week, or None where the progression does not apply."""
    monday = _monday(day).isoformat()
    wk = next((w for w in (periodization or {}).get("weeks", []) if w.get("start_date") == monday), None)
    if wk is None or wk.get("long_run_km") is None:
        return None
    outlook = (periodization or {}).get("long_run_outlook") or {}
    return {
        "km": float(wk["long_run_km"]),
        "date": date.fromisoformat(wk["long_run_date"]) if wk.get("long_run_date") else None,
        "floor_km": float(wk.get("long_run_floor_km") or 0.0),
        "race_dates": [date.fromisoformat(d) for d in outlook["race_dates"]],
        "step_mult": float(outlook.get("step_mult") or STEP_MULT),
    }


def apply_long_run(state_vector: dict, day: date, context: Optional[dict], training_max_km: float) -> None:
    """Puts the week's long run into a day's state, so every caller allocates and caps it the same way."""
    if context is None:
        return
    reference = round(max(training_max_km, context["floor_km"]), 2)
    if reference > 0.0:
        state_vector["max_run_30d_km"] = reference
    progress = state_vector.get("week_progress")
    if progress is None:
        return
    eff_step = min(STEP_MULT, max(1.01, float(context.get("step_mult") or STEP_MULT)))
    km = context["km"]
    if reference > 0.0:
        km = min(km, _floor1(eff_step * reference))
    days_since = int((state_vector.get("stimulus_recency") or {}).get("days_since_long_run", 30))
    progress["long_run_km"] = km
    progress["long_run_pending"] = bool(
        km > 0.0 and context["date"] is not None and context["date"] > day and days_since > day.weekday()
    )
