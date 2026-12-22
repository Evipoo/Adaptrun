"""Recovery rules for the days after a race of 40 km or more (ADR-0010).

The logged metrics and every forecast read the same rules from here, so they cannot disagree.
Lengths and volume caps are deliberate safety margins, not published values.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

LONG_RACE_KM = 40.0
REST_DAYS = 2
# Hard sessions wait this many days. In seven marathon runners, effort at a set pace was still raised 6-7 days
# after the race and back to normal at 13-15 days (doi:10.1249/00005768-197901130-00003). A small study, so a margin.
HARD_SESSION_HOLD_DAYS = 14


def gate_days(race_km: float) -> int:
    """Days of capped, easy-only running after a race of this distance (0 = no gate)."""
    if race_km < LONG_RACE_KM:
        return 0
    return 14 if race_km >= 66.0 else (10 if race_km >= 50.0 else 7)


def volume_cap(day_n: int, total_days: int) -> float:
    if day_n <= REST_DAYS:
        return 0.0
    return 0.45 if day_n <= math.ceil(total_days * 0.6) else 0.70


@dataclass(frozen=True, slots=True)
class LongRace:
    """The most recent race of 40 km or more."""

    day: date
    total_days: int

    @classmethod
    def from_metrics(cls, metrics: dict, today: date) -> Optional["LongRace"]:
        """Reads the race back from a daily-metrics row, or from its gate day when the row has no race date."""
        total = int(metrics.get("last_long_race_gate_days") or 0)
        if metrics.get("last_long_race_date") and total > 0:
            return cls(date.fromisoformat(str(metrics["last_long_race_date"])), total)
        if metrics.get("post_race_recovery_active"):
            total = int(metrics.get("post_race_total_days") or 0)
            return cls(today - timedelta(days=int(metrics.get("post_race_day") or 0)), total)
        return None


def gate_active(race: Optional[LongRace], d: date) -> bool:
    return race is not None and 1 <= (d - race.day).days <= race.total_days


def hard_sessions_held(race: Optional[LongRace], d: date) -> bool:
    return race is not None and 1 <= (d - race.day).days <= HARD_SESSION_HOLD_DAYS


def metric_fields(race: Optional[LongRace], d: date) -> dict:
    """The post-race part of a daily-metrics row for day `d`."""
    active = gate_active(race, d)
    held = hard_sessions_held(race, d)
    day_n = (d - race.day).days if race is not None else 0
    return {
        "post_race_recovery_active": active,
        "post_race_day": day_n if active else 0,
        "post_race_total_days": race.total_days if active else 0,
        "post_race_volume_cap_pct": volume_cap(day_n, race.total_days) if active else 1.0,
        "post_race_hard_hold": held,
        "post_race_hard_hold_until": (race.day + timedelta(days=HARD_SESSION_HOLD_DAYS)).isoformat() if held else None,
    }
