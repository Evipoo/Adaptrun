"""Workouts for an athlete who chose to run by the daily allowance plan (setting `follow_daily_plan`).

Turns the plan's days into the same structures the current engine sends to Intervals.icu. Race days stay with
the current engine, which already builds the race-pace workout.
"""

from __future__ import annotations

import re
from datetime import date
from typing import List, Optional

from .models import RaceGoal
from .planner import build_structured_workout, parse_workout_steps

WORKOUT_TYPES = {"EASY": "EASY_AEROBIC", "LONG": "LONG_RUN", "HARD": "THRESHOLD", "REST": "REST"}
SHORTFALL_MIN = 3                # a warm-up is lengthened when the session is shorter than planned by this much
_WARMUP = re.compile(r"(Warmup\n- )(\d+)(m )")


def _workout(day: dict, bundle: dict, race: Optional[RaceGoal], heat_pct: float = 0.0, modality: str = "HYBRID",
             treadmill: bool = False) -> dict:
    kind = WORKOUT_TYPES[day["kind"]]
    km, minutes = float(day["km"]), int(day["minutes"])
    race_km = float(race.distance_km) if race else 21.1
    phase = bundle["periodization"]["active_phase"]
    if kind == "LONG_RUN":
        phase = "Base"  # steady: the plan does not pay for the faster finish the builder adds in later phases
        race_km = max(50.0, race_km)  # the plan has set the length: lift the builder's shorter-race ceiling
    out = build_structured_workout(
        kind, bundle["zones"], modality=modality, current_ctl=float(bundle["metrics"][-1].get("run_ctl") or 50.0),
        target_race_distance_km=race_km,
        macrocycle_phase=phase, heat_pace_penalty_pct=heat_pct,
        max_duration_cap_min=max(20, minutes), day_target_km=km or None, indoor_treadmill=treadmill,
        enable_fueling_cues=bundle["cfg"].enable_fueling_cues,
    )
    if kind == "REST":
        return out
    short = minutes - int(out["duration_min"])
    if kind == "THRESHOLD" and short >= SHORTFALL_MIN:
        syntax, found = _WARMUP.subn(lambda m: f"{m[1]}{int(m[2]) + short}{m[3]}", out["intervals_icu_syntax"], count=1)
        if found:
            out.update(intervals_icu_syntax=syntax, duration_min=minutes, steps=parse_workout_steps(syntax, minutes))
            out["summary"] = re.sub(r"^(\d+)m WU", lambda m: f"{int(m[1]) + short}m WU", out["summary"])
    name = {"EASY_AEROBIC": "Easy run", "LONG_RUN": "Long run"}.get(kind, out["title"])
    out["title"] = f"{name} {round(km, 1):g} km"
    return out


def followed_adaptation(plan: dict, bundle: dict) -> dict:
    """The day's adaptation with the daily plan's workout in place of the current engine's.

    Unchanged once today's run is logged, and on a race day.
    """
    current, today = bundle["adaptation"], plan["days"][0]
    if current.get("status") == "COMPLETED_TODAY" or today["kind"] not in WORKOUT_TYPES:
        return current
    kind = WORKOUT_TYPES[today["kind"]]
    heat = float((current.get("weather_adjustment") or {}).get("pace_penalty_pct") or 0.0)
    workout = _workout(today, bundle, _race(plan, bundle), heat * (0.5 if kind == "THRESHOLD" else 1.0),
                       current["modality"], bool(current.get("indoor_treadmill")))
    return {**current, "planned_type": kind, "adapted_type": kind, "status": "AS_PLANNED", "severity": 0,
            "triggers": [today["reason"]], "workout": workout, "cross_train_substitute": None}


def followed_schedule(plan: dict, bundle: dict, adaptation: dict, days: int) -> List[dict]:
    """Calendar entries for the next `days` days, without a finished day or race days after today."""
    out = []
    for i, day in enumerate(plan["days"][:days]):
        if day["kind"] == "DONE" or (i and day["kind"] not in WORKOUT_TYPES):
            continue
        kind = WORKOUT_TYPES.get(day["kind"], adaptation["adapted_type"])
        workout = adaptation["workout"] if i == 0 else _workout(day, bundle, _race(plan, bundle), modality=bundle["cfg"].training_modality)
        out.append({"date": day["date"], "workout_type": kind, "title": workout["title"],
                    "intervals_icu_syntax": workout["intervals_icu_syntax"]})
    return out


def _race(plan: dict, bundle: dict) -> Optional[RaceGoal]:
    wanted = (plan.get("need") or {}).get("race_id")
    return next((r for r in bundle["races"] if r.race_id == wanted and r.race_date >= date.fromisoformat(plan["date"])), None)
