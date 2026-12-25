"""Remembers each day's plan, so days shown as fixed stay fixed and a missed run can be asked about."""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import List, Optional, Sequence, Set

from .database import load_daily_plans, save_daily_plan

_HISTORY_LOCK = threading.RLock()
LOOKBACK_DAYS = 7
PLANNED_REST_LOOKBACK_DAYS = 28


def _fallback_planned_day(day: date, stored: Sequence[dict]) -> Optional[dict]:
    """Most recent prior stored plan's 14-day schedule entry covering `day`."""
    iso = day.isoformat()
    for s in reversed(stored):
        if s["day"] < iso:
            match = next((d for d in (s.get("plan") or {}).get("days", []) if d.get("date") == iso), None)
            if match is not None:
                return match
    return None


def previous_plan(today: date, db_path: Optional[str] = None) -> Optional[dict]:
    """The last stored plan before today (never today's own earlier row)."""
    with _HISTORY_LOCK:
        stored = load_daily_plans(today - timedelta(days=LOOKBACK_DAYS), db_path)
        return next((s["plan"] for s in reversed(stored) if s["day"] < today.isoformat() and s.get("plan")), None)


def planned_rest_days(today: date, db_path: Optional[str] = None) -> Set[date]:
    """Recent days before today where the plan itself prescribed rest."""
    with _HISTORY_LOCK:
        window_start = today - timedelta(days=PLANNED_REST_LOOKBACK_DAYS)
        stored = load_daily_plans(window_start - timedelta(days=14), db_path)
        by_day = {s["day"]: s for s in stored if s["day"] < today.isoformat()}
        out: Set[date] = set()
        for back in range(PLANNED_REST_LOOKBACK_DAYS, 0, -1):
            d = today - timedelta(days=back)
            iso = d.isoformat()
            if iso in by_day:
                if not float(by_day[iso].get("planned_km") or 0.0):
                    out.add(d)
            else:
                fb = _fallback_planned_day(d, stored)
                if fb is not None and not float(fb.get("km") or 0.0):
                    out.add(d)
        return out


def remember_plan(plan: dict, db_path: Optional[str] = None) -> bool:
    """Stores today's plan when changed. Returns True if a SQLite write occurred.

    The run planned before today's run was logged is kept for the missed-run question.
    """
    with _HISTORY_LOCK:
        day = date.fromisoformat(plan["date"])
        before = next((s for s in load_daily_plans(day, db_path) if s["day"] == plan["date"]), None)
        ran = plan["days"][0]["kind"] == "DONE"
        prior = before or {}
        new_plan = {"date": plan["date"], "days": plan["days"]}
        new_planned_km = prior.get("planned_km") if ran else plan["days"][0]["km"]
        new_missed = prior.get("missed_reason")
        if (
            before is not None
            and before.get("plan") == new_plan
            and before.get("planned_km") == new_planned_km
            and before.get("missed_reason") == new_missed
        ):
            return False
        save_daily_plan(day, {
            "day": plan["date"], "plan": new_plan,
            "planned_km": new_planned_km,
            "missed_reason": new_missed,
        }, db_path)
        return True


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
    """Stores why a run was missed. Falls back to the most recent prior stored plan's 14-day schedule."""
    with _HISTORY_LOCK:
        iso = day.isoformat()
        stored = load_daily_plans(day - timedelta(days=14), db_path)
        entry = next((s for s in stored if s["day"] == iso), None)
        if entry is None:
            fb = _fallback_planned_day(day, stored)
            if fb is None:
                return False
            entry = {"day": iso, "plan": None, "planned_km": float(fb.get("km") or 0.0), "missed_reason": reason}
            save_daily_plan(day, entry, db_path)
            return True
        save_daily_plan(day, {**entry, "missed_reason": reason}, db_path)
        return True
