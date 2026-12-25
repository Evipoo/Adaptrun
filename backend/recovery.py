"""Recovery debt: how far recent running load has outrun what the athlete is used to (ADR-0008, ADR-0012).

The daily plan reads it to hold growth when debt is high. It no longer schedules recovery weeks.
Recovery debt is a planning heuristic, not a validated physiological quantity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from typing import Dict, Optional, Sequence, Tuple

from .config import normalize_risk_tolerance

TAU_CHRONIC_DAYS = 28.0
TAU_DEBT_DAYS = 14.0
_K_CHRONIC = 1.0 - math.exp(-1.0 / TAU_CHRONIC_DAYS)
_D_DEBT = math.exp(-1.0 / TAU_DEBT_DAYS)

# Debt at which running stops growing. Calibrated above 58 * WEEKLY_GROWTH * margin / BRAKE_START
# so steady on-plan builds do not oscillate against the fatigue brake. Plausibility heuristic,
# not evidence of injury reduction.
RECOVERY_DEBT_LIMITS: Dict[str, float] = {
    "VERY_LOW": 2.40,
    "LOW": 3.40,
    "NORMAL": 4.35,
    "HIGH": 5.30,
    "VERY_HIGH": 6.30,
}
SUGGESTED_MULT = 0.78


@dataclass(frozen=True, slots=True)
class RecoveryState:
    chronic: float
    debt: float
    recent: Tuple[float, ...]          # last 7 daily loads
    floor: float

    @property
    def acute(self) -> float:
        return sum(self.recent) / len(self.recent)


def debt_limit(risk_tolerance: Optional[str]) -> float:
    return RECOVERY_DEBT_LIMITS[normalize_risk_tolerance(risk_tolerance)]


def steady_state(daily_load: float, floor: float) -> RecoveryState:
    load = max(0.0, float(daily_load))
    return RecoveryState(chronic=max(load, floor), debt=0.0, recent=(load,) * 7, floor=floor)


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
