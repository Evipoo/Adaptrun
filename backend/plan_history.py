"""Remembers each day's plan, so days shown as fixed stay fixed and a missed run can be asked about."""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import List, Optional, Sequence, Set

from .database import load_daily_plans, save_daily_plan

_HISTORY_LOCK = threading.RLock()
LOOKBACK_DAYS = 7
PLANNED_REST_LOOKBACK_DAYS = 28


def previous_plan(today: date, db_path: Optional[str] = None) -> Optional[dict]:
    """The last stored plan before today (never today's own earlier row)."""
    with _HISTORY_LOCK:
        stored = load_daily_plans(today - timedelta(days=LOOKBACK_DAYS), db_path)
        return next((s["plan"] for s in reversed(stored) if s["day"] < today.isoformat()), None)


def planned_rest_days(today: date, db_path: Optional[str] = None) -> Set[date]:
    """Recent days before today where the plan itself prescribed rest."""
    with _HISTORY_LOCK:
        stored = load_daily_plans(today - timedelta(days=PLANNED_REST_LOOKBACK_DAYS), db_path)
        return {
            date.fromisoformat(s["day"])
            for s in stored
            if s["day"] < today.isoformat() and not float(s.get("planned_km") or 0.0)
        }


def remember_plan(plan: dict, db_path: Optional[str] = None) -> None:
    """Stores today's plan. The run planned before today's run was logged is kept for the missed-run question."""
    with _HISTORY_LOCK:
        day = date.fromisoformat(plan["date"])
        before = next((s for s in load_daily_plans(day, db_path) if s["day"] == plan["date"]), {})
        ran = plan["days"][0]["kind"] == "DONE"
        save_daily_plan(day, {
            "day": plan["date"], "plan": {"date": plan["date"], "days": plan["days"]},
            "planned_km": before.get("planned_km") if ran else plan["days"][0]["km"],
            "missed_reason": before.get("missed_reason"),
        }, db_path)


def missed_days(today: date, metrics: Sequence[dict], db_path: Optional[str] = None) -> List[str]:
    """Recent days with a planned run, nothing logged and no reason given yet."""
    rows = {str(m["date"])[:10]: m for m in metrics}
    out = []
    for entry in load_daily_plans(today - timedelta(days=LOOKBACK_DAYS), db_path):
        row = rows.get(entry["day"])
        if (
            row and entry["day"] < today.isoformat() and entry["planned_km"] and not entry["missed_reason"]
            and not float(row.get("run_km") or 0.0) and str(row.get("state_tag") or "NORMAL").upper() == "NORMAL"
        ):
            out.append(entry["day"])
    return out


def save_missed_reason(day: date, reason: str, db_path: Optional[str] = None) -> bool:
    """Stores why a run was missed. False when no plan is stored for that day."""
    with _HISTORY_LOCK:
        entry = next((s for s in load_daily_plans(day, db_path) if s["day"] == day.isoformat()), None)
        if entry is None:
            return False
        save_daily_plan(day, {**entry, "missed_reason": reason}, db_path)
        return True
