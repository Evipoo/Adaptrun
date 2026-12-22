"""Need-triggered recovery periods (ADR-0008).

Replaces the 3:1 build/deload counter. One day-by-day state machine is used for both logged
history and the planned future, so rebuilding a plan replays the same decisions.

Recovery debt is a planning heuristic, not a validated physiological quantity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .config import EngineConfig, normalize_risk_tolerance

TAU_CHRONIC_DAYS = 28.0
TAU_DEBT_DAYS = 14.0
_K_CHRONIC = 1.0 - math.exp(-1.0 / TAU_CHRONIC_DAYS)
_D_DEBT = math.exp(-1.0 / TAU_DEBT_DAYS)

# Debt at which a recovery period starts. Chosen so the default setting plans less recovery than the old
# 3:1 cycle (25% of days) in roughly week-long blocks, then plausibility-checked against one athlete's
# history (research/replay_recovery_debt.py). Not evidence of injury reduction.
RECOVERY_DEBT_LIMITS: Dict[str, float] = {
    "VERY_LOW": 1.75,
    "LOW": 2.25,
    "NORMAL": 2.75,
    "HIGH": 3.25,
    "VERY_HIGH": 3.75,
}
RELEASE_FRACTION = 0.7
MIN_RECOVERY_DAYS = 4
MANUAL_RECOVERY_DAYS = 7
PROLONGED_RECOVERY_DAYS = 14
STRAIN_FORECAST_DAYS = 7

MULT_MIN, MULT_MAX = 0.72, 0.84
SUGGESTED_MULT = 0.78

# Plateau notice heuristics: these only ever prompt the athlete, never change the plan.
PLATEAU_NOTICE_DAYS = 42
LOW_LOAD_FRACTION = 0.85
PLATEAU_SNOOZE_DAYS = 14

_ROLE_WEIGHTS = {
    "PIN_LONG_RUN": 0.32,
    "PIN_SPEEDWORK": 0.20,
    "AUTO": 0.16,
    "PIN_EASY": 0.14,
    "UNAVAILABLE": 0.0,
}
UNIFORM_WEEK = (1.0 / 7.0,) * 7


@dataclass(frozen=True, slots=True)
class RecoveryState:
    chronic: float
    debt: float
    recent: Tuple[float, ...]          # last 7 daily loads
    floor: float
    active: bool = False
    trigger: Optional[str] = None      # LOAD_DEBT | STRAIN | ATHLETE
    start: Optional[date] = None
    multiplier: float = 1.0

    @property
    def acute(self) -> float:
        return sum(self.recent) / len(self.recent)

    def days_active(self, day: date) -> int:
        """1 on the first recovery day; 0 when not recovering."""
        return (day - self.start).days + 1 if self.active and self.start else 0


def debt_limit(risk_tolerance: Optional[str]) -> float:
    return RECOVERY_DEBT_LIMITS[normalize_risk_tolerance(risk_tolerance)]


def steady_state(daily_load: float, floor: float) -> RecoveryState:
    load = max(0.0, float(daily_load))
    return RecoveryState(chronic=max(load, floor), debt=0.0, recent=(load,) * 7, floor=floor)


def recovery_multiplier(debt: float, limit: float, strained: bool) -> float:
    """Recovery-day volume multiplier: deeper with more debt, deeper again when strain is observed."""
    raw = MULT_MAX - 0.06 * (debt / max(limit, 1e-6)) - (0.06 if strained else 0.0)
    return round(max(MULT_MIN, min(MULT_MAX, raw)), 3)


def normalize_athlete_recovery(raw) -> Optional[dict]:
    """Validates a stored athlete-accepted recovery: `{"start": iso, "end": iso (exclusive)}`."""
    if not isinstance(raw, dict):
        return None
    try:
        start = date.fromisoformat(str(raw.get("start"))[:10])
        end = date.fromisoformat(str(raw.get("end"))[:10])
    except ValueError:
        return None
    end = min(end, start + timedelta(days=MANUAL_RECOVERY_DAYS))
    return {"start": start.isoformat(), "end": end.isoformat()} if end >= start else None


def decide_day(
    state: RecoveryState,
    day: date,
    limit: float,
    strained: bool = False,
    athlete_recovery: Optional[dict] = None,
    race_managed: bool = False,
) -> RecoveryState:
    """Decides whether `day` is a recovery day, from load before `day` and strain on `day`."""
    off = replace(state, active=False, trigger=None, start=None, multiplier=1.0)
    if race_managed:
        return off  # taper, race and post-race weeks keep their own rules

    accepted = normalize_athlete_recovery(athlete_recovery)
    if accepted:
        a_start, a_end = date.fromisoformat(accepted["start"]), date.fromisoformat(accepted["end"])
        if a_start <= day < a_end:
            if state.active:
                return state
            return replace(state, active=True, trigger="ATHLETE", start=day, multiplier=SUGGESTED_MULT)
        if day == a_end and state.active and state.trigger == "ATHLETE" and not strained:
            return off

    if state.active:
        done = state.days_active(day) > MIN_RECOVERY_DAYS and state.debt <= limit * RELEASE_FRACTION
        return off if done and not strained else state
    if strained or state.debt >= limit:
        return replace(
            state,
            active=True,
            trigger="STRAIN" if strained else "LOAD_DEBT",
            start=day,
            multiplier=recovery_multiplier(state.debt, limit, strained),
        )
    return off


def absorb_load(state: RecoveryState, load: float, hold_chronic: bool = False) -> RecoveryState:
    """Advances debt and chronic load by one completed or planned day.

    A 7-day mean is compared with chronic load, so the normal hard/easy pattern inside a steady
    week does not register as overload. `hold_chronic` stops chronic load falling (short breaks only).
    """
    recent = state.recent[1:] + (max(0.0, float(load)),)
    acute = sum(recent) / 7.0
    debt = max(0.0, state.debt * _D_DEBT + acute / max(state.chronic, state.floor) - 1.0)
    chronic = max(state.floor, state.chronic + _K_CHRONIC * (acute - state.chronic))
    if hold_chronic:
        chronic = max(chronic, state.chronic)
    return replace(state, recent=recent, debt=debt, chronic=chronic)


def daily_run_loads(daily_metrics: Optional[Sequence[dict]], tss_per_km: float) -> Dict[date, float]:
    """Running load per logged day. Cross-training is excluded because planned weeks only contain running."""
    out: Dict[date, float] = {}
    for m in daily_metrics or []:
        try:
            d = date.fromisoformat(str(m["date"])[:10])
        except (KeyError, ValueError, TypeError):
            continue
        tss = m.get("run_tss")
        out[d] = float(tss) if tss is not None else float(m.get("run_km") or 0.0) * tss_per_km
    return out


def replay_history(
    loads: Dict[date, float],
    until: date,
    limit: float,
    floor: float,
    fallback_daily_load: float,
    strain_days: Iterable[date] = (),
    athlete_recovery: Optional[dict] = None,
    race_managed_days: Iterable[date] = (),
    hold_chronic_days: Iterable[date] = (),
) -> Tuple[RecoveryState, List[dict]]:
    """Replays logged days strictly before `until`. Returns the state and a per-day log."""
    past = sorted(d for d in loads if d < until)
    if not past:
        return steady_state(fallback_daily_load, floor), []
    strained, managed, held = set(strain_days), set(race_managed_days), set(hold_chronic_days)
    head = [loads.get(past[0] + timedelta(days=i), 0.0) for i in range(min(14, (until - past[0]).days))]
    state = steady_state(sum(head) / len(head), floor)
    log: List[dict] = []
    day = past[0]
    while day < until:
        state = decide_day(state, day, limit, day in strained, athlete_recovery, day in managed)
        decided = state
        state = absorb_load(state, loads.get(day, 0.0), hold_chronic=day in held)
        log.append({
            "date": day,
            "recovery": decided.active,
            "trigger": decided.trigger,
            "multiplier": decided.multiplier,
            "debt": state.debt,
            "chronic": state.chronic,
            "low_load": state.acute <= LOW_LOAD_FRACTION * state.chronic,
        })
        day += timedelta(days=1)
    return state, log


def week_load_weights(cfg: Optional[EngineConfig]) -> Tuple[float, ...]:
    """Share of weekly volume expected on each weekday (Mon..Sun), from the athlete's day roles."""
    constraints = getattr(cfg, "day_constraints", None) or {}
    raw = [_ROLE_WEIGHTS.get(str((constraints.get(str(i)) or {}).get("role", "AUTO")), 0.16) for i in range(7)]
    total = sum(raw)
    return tuple(x / total for x in raw) if total > 0 else UNIFORM_WEEK


def days_since_low_load(log: Sequence[dict]) -> Optional[int]:
    """Days since the last 7-day low-load window, or None when history is too short to say."""
    for back, row in enumerate(reversed(log)):
        if row["low_load"]:
            return back
    return len(log) if len(log) >= PLATEAU_NOTICE_DAYS else None
