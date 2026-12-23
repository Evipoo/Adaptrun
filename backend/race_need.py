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

# (longest race km, {ambition: (peak week km, longest run km)}, confidence)
_NEEDS = (
    (12.0, {"FINISH": (25.0, 10.0), "STRONG": (40.0, 13.0), "TIME": (60.0, 16.0)}, "FAIR"),
    (25.0, {"FINISH": (35.0, 16.0), "STRONG": (50.0, 19.0), "TIME": (70.0, 22.0)}, "GOOD"),
    (45.0, {"FINISH": (55.0, 27.0), "STRONG": (70.0, 30.0), "TIME": (85.0, 32.0)}, "GOOD"),
    (65.0, {"FINISH": (60.0, 30.0), "STRONG": (80.0, 32.0), "TIME": (100.0, 35.0)}, "LOW"),
    (float("inf"), {"FINISH": (70.0, 30.0), "STRONG": (90.0, 32.0), "TIME": (110.0, 35.0)}, "LOW"),
)
# Peak week of runners with that finish time: (slower than this many minutes is the next row, km)
_HALF_GOALS = ((90.0, 80.0), (105.0, 56.0), (120.0, 48.0), (135.0, 40.0), (float("inf"), 35.0))
_MARATHON_GOALS = ((180.0, 100.0), (210.0, 89.0), (240.0, 80.0), (270.0, 68.0), (float("inf"), 64.0))
HALF_KM, MARATHON_KM, GOAL_DISTANCE_TOLERANCE_KM = 21.1, 42.2, 1.0

PROTECTED_LONG_KM = 25.0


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


def race_need(race: RaceGoal) -> RaceNeed:
    distance = float(race.distance_km)
    _, levels, confidence = next(row for row in _NEEDS if distance <= row[0])
    ambition = normalize_ambition(race.ambition)
    peak, source = levels[ambition][0], "AMBITION"
    goals = goal_table(distance)
    if goals and race.goal_time_min:
        peak = next(km for under, km in goals if race.goal_time_min < under)
        source = "GOAL_TIME"
        ambition = min(AMBITIONS, key=lambda a: abs(levels[a][0] - peak))
    if race.target_peak_km:
        peak, source = float(race.target_peak_km), "ATHLETE"
    long_km = min(MAX_KM, levels[ambition][1])
    if distance > 25.0:
        protected = min(PROTECTED_LONG_KM, long_km)
    elif distance > 12.0 and ambition == "TIME":
        protected = long_km
    else:
        protected = 0.0
    return RaceNeed(peak, long_km, protected, source, confidence)
