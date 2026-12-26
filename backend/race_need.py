"""How much training a race needs (docs/daily-load-allowance-design.md, section 2).

The figures come from what runners did, not from what a race requires. The evidence is good for marathon
volume, fair for half and 10 km volume and marathon long runs, and mostly judgement elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .long_run import MAX_KM
from .models import RaceGoal

AMBITIONS = ("FINISH", "STRONG", "TIME")
DEFAULT_AMBITION = "STRONG"

# Smoothly interpolated distance knots: (race_km, {ambition: (peak_week_km, longest_run_km)}, confidence)
_NEED_KNOTS = (
    (5.0,   {"FINISH": (20.0, 8.0),  "STRONG": (35.0, 12.0), "TIME": (50.0, 15.0)}, "FAIR"),
    (10.0,  {"FINISH": (25.0, 10.0), "STRONG": (40.0, 13.0), "TIME": (60.0, 16.0)}, "FAIR"),
    (21.1,  {"FINISH": (35.0, 16.0), "STRONG": (50.0, 19.0), "TIME": (70.0, 22.0)}, "GOOD"),
    (42.2,  {"FINISH": (55.0, 27.0), "STRONG": (70.0, 30.0), "TIME": (85.0, 32.0)}, "GOOD"),
    (60.0,  {"FINISH": (60.0, 30.0), "STRONG": (80.0, 32.0), "TIME": (100.0, 35.0)}, "LOW"),
    (100.0, {"FINISH": (70.0, 30.0), "STRONG": (90.0, 32.0), "TIME": (110.0, 35.0)}, "LOW"),
)
# Smoothly interpolated goal-time knots: (finish_time_min, peak_week_km)
_HALF_GOALS = ((82.0, 80.0), (90.0, 68.0), (105.0, 56.0), (120.0, 48.0), (135.0, 40.0), (150.0, 35.0))
_MARATHON_GOALS = ((175.0, 100.0), (195.0, 89.0), (225.0, 80.0), (255.0, 68.0), (285.0, 64.0))
HALF_KM, MARATHON_KM, GOAL_DISTANCE_TOLERANCE_KM = 21.1, 42.2, 1.0

PROTECTED_LONG_KM = 25.0
LONG_RACE_FRAC = 0.90
LONG_PEAK_FRAC = 0.45


@dataclass(frozen=True, slots=True)
class RaceNeed:
    peak_km: float
    long_km: float
    protected_long_km: float      # the long run has priority up to here; beyond it is only a guide
    source: str                   # AMBITION | GOAL_TIME | ATHLETE
    confidence: str               # GOOD | FAIR | LOW


def normalize_ambition(raw: Optional[str]) -> str:
    value = str(raw or "").strip().upper()
    return value if value in AMBITIONS else DEFAULT_AMBITION


def goal_table(distance_km: float):
    """The goal-time table for this distance, or None where a goal time does not set the volume."""
    if abs(distance_km - HALF_KM) <= GOAL_DISTANCE_TOLERANCE_KM:
        return _HALF_GOALS
    if abs(distance_km - MARATHON_KM) <= GOAL_DISTANCE_TOLERANCE_KM:
        return _MARATHON_GOALS
    return None


def _interp_knots(x: float, knots) -> float:
    if x <= knots[0][0]:
        return float(knots[0][1])
    if x >= knots[-1][0]:
        return float(knots[-1][1])
    for (x0, y0), (x1, y1) in zip(knots, knots[1:]):
        if x <= x1:
            t = (x - x0) / (x1 - x0) if x1 > x0 else 0.0
            return float(y0) + t * (float(y1) - float(y0))
    return float(knots[-1][1])


def _interp_levels(distance: float):
    if distance <= _NEED_KNOTS[0][0]:
        return _NEED_KNOTS[0][1], _NEED_KNOTS[0][2]
    if distance >= _NEED_KNOTS[-1][0]:
        return _NEED_KNOTS[-1][1], _NEED_KNOTS[-1][2]
    for (d0, l0, c0), (d1, l1, c1) in zip(_NEED_KNOTS, _NEED_KNOTS[1:]):
        if distance <= d1:
            t = (distance - d0) / (d1 - d0) if d1 > d0 else 0.0
            levels = {
                a: (l0[a][0] + t * (l1[a][0] - l0[a][0]), l0[a][1] + t * (l1[a][1] - l0[a][1]))
                for a in AMBITIONS
            }
            conf = c0 if t < 0.5 else c1
            return levels, conf
    return _NEED_KNOTS[-1][1], _NEED_KNOTS[-1][2]


def race_need(race: RaceGoal) -> RaceNeed:
    distance = float(race.distance_km)
    levels, confidence = _interp_levels(distance)
    ambition = normalize_ambition(race.ambition)
    peak, source = levels[ambition][0], "AMBITION"
    goals = goal_table(distance)
    if goals and race.goal_time_min:
        peak = _interp_knots(float(race.goal_time_min), goals)
        source = "GOAL_TIME"
        ambition = min(AMBITIONS, key=lambda a: abs(levels[a][0] - peak))
    if race.target_peak_km:
        peak, source = float(race.target_peak_km), "ATHLETE"
    long_target = levels[ambition][1]
    if source in ("GOAL_TIME", "ATHLETE"):
        peak_long_knots = tuple((levels[a][0], levels[a][1]) for a in AMBITIONS)
        long_target = _interp_knots(peak, peak_long_knots)
    peak = round(peak, 1)
    # Apply 0.90 * distance cap only above half-marathon distance so 5K/10K keep physiological long runs (>= distance).
    long_cap = min(MAX_KM, LONG_PEAK_FRAC * peak)
    if distance > HALF_KM:
        long_cap = min(long_cap, LONG_RACE_FRAC * distance)
    long_km = round(min(long_cap, long_target), 1)
    # Smoothly ramp protected_long_km across peak (STRONG->TIME) and distance (21.1->25 km) with no discrete cliffs.
    if distance >= 25.0:
        protected_raw = min(PROTECTED_LONG_KM, long_km)
    else:
        dist_ramp = max(0.0, min(1.0, (distance - HALF_KM) / (25.0 - HALF_KM)))
        if source in ("GOAL_TIME", "ATHLETE"):
            strong_p, time_p = levels["STRONG"][0], levels["TIME"][0]
            time_frac = max(0.0, min(1.0, (peak - strong_p) / max(1.0, time_p - strong_p)))
        else:
            time_frac = 1.0 if ambition == "TIME" else 0.0
        time_dist = max(0.0, min(1.0, (distance - 12.0) / 3.0))
        eff_frac = max(dist_ramp, time_frac * time_dist)
        protected_raw = min(PROTECTED_LONG_KM, long_km) * eff_frac
    protected = round(min(protected_raw, long_km, LONG_PEAK_FRAC * peak), 1)
    return RaceNeed(peak, long_km, protected, source, confidence)
