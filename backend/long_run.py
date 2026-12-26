"""Limits for long runs, and how long recovery takes after a race (ADR-0009, ADR-0012).

The 10% step is a judgement based on a single-run finding (Frandsen 2025), not a proven safe rate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from .config import EngineConfig, resolve_day_constraint
from .models import RaceGoal
from .post_race import LONG_RACE_KM

# Beyond this the plan is still building general base, and an early climb would only have to be held.
MAX_WEEKS_OUT = 24
REFERENCE_DAYS = 30
STEP_MULT = 1.10
TAPER_MULTS = (0.70, 0.50)
MAX_KM = 35.0


@dataclass(frozen=True)
class LongRunSettings:
    """Athlete limits the plan needs: which day the long run is on and how long it may be."""

    cfg: Optional[EngineConfig] = None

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


def post_race_recovery_weeks(race: RaceGoal) -> int:
    """Full weeks of post-race recovery the plan schedules after the race week.

    The same for every priority, except that a C race under 40 km is trained straight through.
    """
    dist = float(race.distance_km)
    if dist < (15.0 if race.priority.upper() in ("A", "B") else LONG_RACE_KM):
        return 0
    if dist < 30.0:
        return 1
    if dist <= 65.0:
        return 2
    return 3
