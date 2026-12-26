"""The race calendar: which phase each week is in, and how races scale normal volume (ADR-0012).

`build_season()` lays out weeks without distances. `backend/daily_plan.py` plans the running from the taper,
race and post-race shares found here, and `add_volumes()` then writes its weekly distances back for display.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import List, Optional, Sequence

from .allowance import WEEKLY_GROWTH
from .config import EngineConfig
from .long_run import post_race_recovery_weeks
from .models import RaceGoal
from .periodization import (
    classify_course_profile, compute_weekly_time_budget_km, estimate_current_weekly_km,
    estimate_historical_peak_weekly_km, estimate_tss_per_km, get_primary_upcoming_race,
)

MIN_WEEKS, MAX_WEEKS = 16, 104
RACE_WEEK_SHARE = 0.50
# Unified static taper multipliers (oldest -> closest to race week), shared with daily_plan.py (Split 3A).
TAPER_SHARES = {
    2: (0.78, 0.63),
    3: (0.80, 0.68, 0.57),
}
# Post-race recovery volume shares keyed by recovery-week count (M-17, unified across race priorities).
POST_RACE_SHARES_BY_WEEKS = {
    0: (),
    1: (0.70,),
    2: (0.45, 0.68),
    3: (0.35, 0.55, 0.72),
}
POST_RACE_SHARES = POST_RACE_SHARES_BY_WEEKS[2]
POST_ULTRA_SHARES = POST_RACE_SHARES_BY_WEEKS[3]
LONG_ULTRA_KM = 65.0

# Phase by weeks to the A race: (weeks beyond the taper, phase, focus, key sessions)
_BUILD_PHASES = (
    (4, "Peak / Specific", "Longest runs, threshold intervals and race fuelling.", "Long run | Threshold | VO2max"),
    (12, "Build", "Lactate threshold, hill strength and a growing long run.", "Threshold | Hill repeats | Long run"),
    (22, "General Prep", "Aerobic base, hill repeats, strides and durability.", "Easy + strides | Hill repeats | Long run"),
)
_FOUNDATION = ("Long-Term Foundation", "Consistent aerobic running and strides.", "Easy | Strides | Hills")
_NO_RACE = ("General Base", "Aerobic durability.", "Easy + strides | Tempo | Long run")

# Weekly climbing relative to the race's metres per km.
_VERT_SHARE = {"Race Week (A)": 0.25, "Post-Race Recovery": 0.20, "Peak / Specific": 1.0, "Build": 0.85}


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _is_ultra(race: RaceGoal) -> bool:
    return float(race.distance_km) > LONG_ULTRA_KM


def _weeks_between(start: date, end: date) -> int:
    return (_monday(end) - _monday(start)).days // 7


def _course(race: Optional[RaceGoal]) -> dict:
    distance = float(race.distance_km) if race else 21.1
    gain = float(race.elevation_gain_m or 0.0) if race else 0.0
    loss = float(race.effective_elevation_loss_m()) if race else 0.0
    terrain = str(race.terrain or "ROAD").upper() if race else "ROAD"
    profile = classify_course_profile(distance, gain, loss, terrain)
    climb = max(gain / distance, 18.0 if terrain == "TRAIL" else 10.0) if profile != "FLAT" else 0.0
    return {"distance": distance, "gain": gain, "loss": loss, "terrain": terrain, "profile": profile,
            "climb_per_km": climb, "descent_per_km": max(loss / distance, climb) if climb else 0.0}


def _week_rules(monday: date, today: date, races: Sequence[RaceGoal]) -> dict:
    """Phase, mode and share of normal volume for one week."""
    a_races = [r for r in races if r.priority.upper() == "A"]
    other_races = [r for r in races if r.priority.upper() != "A"]
    this_week = [r for r in races if _monday(r.race_date) == monday]

    if any(r.priority.upper() == "A" and r.race_date >= today for r in this_week):
        return {"phase": "Race Week (A)", "plan_mode": "race", "volume_multiplier": RACE_WEEK_SHARE,
                "focus": "Freshness for race day.", "key_sessions": "Short easy runs | Race",
                "plan_rationale": "Race week: half of normal running before the race."}

    # Mid-week A-race already completed earlier this week: keep the race week label instead of
    # retroactively relabeling it as Post-Race Recovery week 1 (which gave an extra week).
    if any(r.priority.upper() == "A" and r.race_date < today for r in this_week):
        return {"phase": "Race Week (A)", "plan_mode": "post_race", "volume_multiplier": RACE_WEEK_SHARE,
                "focus": "Post-race recovery for the remainder of race week.", "key_sessions": "Rest / easy recovery",
                "plan_rationale": "Race completed earlier this week; full recovery weeks start Monday."}

    for r in sorted(a_races, key=lambda r: r.race_date, reverse=True):
        n_rec = post_race_recovery_weeks(r)
        if n_rec <= 0:
            continue
        shares = POST_RACE_SHARES_BY_WEEKS[n_rec]
        since = _weeks_between(r.race_date, monday)
        if 1 <= since <= len(shares):
            share = shares[since - 1]
            return {"phase": "Post-Race Recovery", "plan_mode": "post_race", "volume_multiplier": share,
                    "focus": "Recovery. Easy running only.", "key_sessions": "Easy runs only",
                    "plan_rationale": f"Recovering from {r.name}: {share:.0%} of normal running."}

    ahead = [r for r in a_races if r.race_date >= max(today, monday)]
    race = min(ahead, key=lambda r: r.race_date, default=None)
    if race is None:
        phase, focus, sessions = _NO_RACE
    else:
        weeks_out, length = _weeks_between(monday, race.race_date), 3 if _is_ultra(race) else 2
        if weeks_out <= length:
            shares = TAPER_SHARES[length]
            share = shares[length - weeks_out]
            mult_txt = "/".join(f"{int(round(m * 100))}%" for m in shares)
            return {"phase": "Taper", "plan_mode": "taper", "volume_multiplier": share,
                    "focus": "Less running, a touch of intensity, so you arrive fresh.",
                    "key_sessions": "Short threshold | Easy + strides",
                    "plan_rationale": f"Static {length}w taper ({mult_txt}): {int(round(share * 100))}% of normal running."}
        phase, focus, sessions = next(
            (row[1:] for row in _BUILD_PHASES if weeks_out <= length + row[0]), _FOUNDATION)

    # B and C races keep their place in the build phase; recovery weeks follow post_race_recovery_weeks().
    after = next(
        (r for r in other_races if post_race_recovery_weeks(r) > 0 and r.race_date < monday
         and 1 <= _weeks_between(r.race_date, monday) <= post_race_recovery_weeks(r)),
        None,
    )
    if after is not None:
        phase, focus, sessions = f"Post-{after.priority.upper()}-Race Recovery", f"Recovery from {after.name}.", "Easy runs only"
    elif any(r.priority.upper() == "B" for r in this_week):
        phase, focus, sessions = "B-Race Week", "Easy days before and after the race.", "Easy runs | Race"
    return {"phase": phase, "plan_mode": "build", "volume_multiplier": None, "focus": focus,
            "key_sessions": sessions, "plan_rationale": ""}


def build_season(races: Sequence[RaceGoal], today: date, metrics: Sequence[dict], cfg: EngineConfig,
                 zones: Optional[dict] = None, horizon_weeks: int = 52) -> dict:
    """Weeks from this Monday with their phase and race rules. Distances are None until `add_volumes()`."""
    first = _monday(today)
    races = sorted((r for r in races if r.race_date >= first - timedelta(weeks=4)), key=lambda r: r.race_date)
    tss_per_km = estimate_tss_per_km(list(metrics))
    budget_km = compute_weekly_time_budget_km(cfg, zones) or 160.0
    weeks: List[dict] = []
    for i in range(max(MIN_WEEKS, min(MAX_WEEKS, int(horizon_weeks)))):
        monday = first + timedelta(weeks=i)
        rules = _week_rules(monday, today, races)
        race = next((r for r in races if r.priority.upper() == "A" and r.race_date >= max(today, monday)), None)
        weeks.append({
            "week_num": i + 1, "start_date": monday.isoformat(), **rules,
            "course_profile": _course(race)["profile"],
            "target_km": None, "low_km": None, "target_tss": None, "long_run_km": None,
            "target_vert_m": 0, "target_loss_m": 0,
            "races": [
                {"race_id": r.race_id, "name": r.name, "priority": r.priority, "distance_km": r.distance_km,
                 "elevation_gain_m": r.elevation_gain_m, "elevation_loss_m": r.effective_elevation_loss_m(),
                 "terrain": r.terrain, "is_qualifier": bool(r.is_qualifier), "date": r.race_date.isoformat()}
                for r in races if _monday(r.race_date) == monday and r.race_date >= today
            ],
        })
    primary = _course(get_primary_upcoming_race(list(races), today=today))
    return {
        "horizon_weeks": len(weeks),
        "risk_tolerance": cfg.risk_tolerance,
        "tss_per_km": tss_per_km,
        "weekly_growth_pct": round(100.0 * WEEKLY_GROWTH[cfg.risk_tolerance], 1),
        "current_weekly_km": round(estimate_current_weekly_km(list(metrics)), 1) if metrics else None,
        "historical_peak_km": estimate_historical_peak_weekly_km(list(metrics)),
        "max_weekly_run_hours": cfg.max_weekly_run_hours,
        "weekly_time_budget_km": round(budget_km, 1),
        "active_phase": weeks[0]["phase"],
        "target_race_distance_km": primary["distance"], "target_race_terrain": primary["terrain"],
        "target_race_elevation_gain_m": round(primary["gain"]), "target_race_elevation_loss_m": round(primary["loss"]),
        "target_race_course_profile": primary["profile"],
        "weeks": weeks,
    }


def add_volumes(season: dict, plan: dict, races: Sequence[RaceGoal], today: Optional[date] = None) -> None:
    """Writes the daily plan's weekly distances and daily loads (races included) into the season, in place."""
    season["day_loads"] = {d["date"]: d["load"] for d in [*plan["days"], *plan.get("outline", [])]}
    by_week = {w["week_start"]: w for w in plan["forecast"]}
    for week in season["weeks"]:
        found = by_week[week["start_date"]]
        km, monday = found["high_km"], date.fromisoformat(week["start_date"])
        cutoff = max(today, monday) if today is not None else monday
        course = _course(min((r for r in races if r.priority.upper() == "A" and r.race_date >= cutoff),
                             key=lambda r: r.race_date, default=None))
        share = _VERT_SHARE.get(week["phase"], 0.45 if week["phase"] == "Taper" else 0.65)
        week.update(
            target_km=km, low_km=found["low_km"], target_tss=found["load"], long_run_km=found["long_km"],
            target_vert_m=int(round(km * course["climb_per_km"] * share / 25.0) * 25),
            target_loss_m=int(round(km * course["descent_per_km"] * share / 25.0) * 25),
        )
    weeks = season["weeks"]
    season.update(
        peak_projected_km=max(w["target_km"] for w in weeks),
        peak_projected_vert_m=max(w["target_vert_m"] for w in weeks),
        active_week_target_km=weeks[0]["target_km"], active_week_target_vert_m=weeks[0]["target_vert_m"],
        active_week_target_loss_m=weeks[0]["target_loss_m"],
    )
