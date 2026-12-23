"""Side-by-side trial of the daily allowance plan (docs/daily-load-allowance-design.md, section 7).

Each morning the new plan is stored next to what the current engine prescribed. Nothing here changes a
prescription; `follow_plan.py` does that for an athlete who opts in. Remove this module when the engine is switched.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import List, Optional, Sequence

from .config import EngineConfig, resolve_day_constraint
from .daily_plan import MAX_WEEK_SHARE, build_daily_plan
from .database import load_shadow_plans, save_shadow_plan
from .long_run import STEP_MULT
from .models import RaceGoal

SAFETY_CODES = {"RISK", "REST_SAFETY", "SINGLE_RUN", "STRAIN", "COMEBACK", "MEDICAL", "DAY_LIMIT", "WEEK_LIMIT",
                "RACE_RECOVERY", "DONE"}
TRIAL_DAYS = 28
LOOKBACK_DAYS = 7


def current_engine_day(bundle: dict) -> dict:
    """What the engine in charge prescribed for today."""
    item = bundle["adaptation"]
    today = next(iter((bundle.get("precomputed_horizon") or {}).get("days") or []), {})
    kind = item["adapted_type"]
    minutes = 0 if kind == "REST" else int(item["workout"].get("duration_min") or 0)
    planned = float(today.get("est_dur_min") or 0.0)
    pace = planned / float(today["est_km"]) if planned and today.get("est_km") else 5.5
    return {"type": kind, "minutes": minutes, "km": round(minutes / pace, 1)}


def record_shadow_plan(today: date, metrics: Sequence[dict], zones: dict, cfg: EngineConfig, races: Sequence[RaceGoal],
                       bundle: dict, db_path: Optional[str] = None) -> dict:
    """Builds and stores today's side-by-side entry."""
    stored = load_shadow_plans(today - timedelta(days=LOOKBACK_DAYS), db_path)
    ran = bundle["adaptation"].get("status") == "COMPLETED_TODAY"
    new = build_daily_plan(today, metrics, zones, cfg, races, bundle["periodization"]["weeks"],
                           previous=stored[-1]["new"] if stored else None, ran_today=ran)
    same_day = stored[-1] if stored and stored[-1]["day"] == today.isoformat() else None
    before = next((s for s in reversed(stored) if s is not same_day), None)
    entry = {
        "day": today.isoformat(),
        # Once today's run is logged the engine no longer reports what it had prescribed.
        "current": same_day["current"] if ran and same_day else None if ran else current_engine_day(bundle),
        "new": new,
        # The new plan for today as it stood before the run.
        "planned": same_day["planned"] if ran and same_day else None if ran else new["days"][0],
        "followed": cfg.follow_daily_plan,
        "problems": plan_problems(new, metrics, cfg, before["new"] if before else None),
        "missed_reason": (same_day or {}).get("missed_reason"),
    }
    save_shadow_plan(today, entry, db_path)
    return entry


def plan_problems(plan: dict, metrics: Sequence[dict], cfg: EngineConfig, previous: Optional[dict]) -> List[str]:
    """Breaches of the design's rejection tests that can be judged from one day's plan (tests 2, 3 and 5)."""
    out = []
    start = date.fromisoformat(plan["date"])
    runs = {date.fromisoformat(str(m["date"])[:10]): float(m.get("run_km") or 0.0) for m in metrics}
    minutes = {}
    for item in plan["days"]:
        day = date.fromisoformat(item["date"])
        monday = day - timedelta(days=day.weekday())
        minutes[monday] = minutes.get(monday, 0) + item["minutes"]
        if item["kind"] in ("REST", "DONE", "RACE"):
            continue
        rule = resolve_day_constraint(cfg, day)
        if rule["role"] == "UNAVAILABLE" or item["minutes"] > int(rule["max_duration_min"]):
            out.append(f"{item['date']}: outside the day's limits")
        # 30 training days plus a break of up to 27: the window the plan itself may look back over.
        longest = max((km for d, km in runs.items() if day - timedelta(days=57) <= d < day), default=0.0)
        if item["km"] > max(5.0, STEP_MULT * longest) + 0.1:
            out.append(f"{item['date']}: longer than the single-run limit")
        if item["kind"] == "LONG" and item["km"] > MAX_WEEK_SHARE * plan["allowance"]["weekly_km"] * 1.15:
            out.append(f"{item['date']}: long run above 45% of the week")
        runs[day] = item["km"]
    if cfg.max_weekly_run_hours:
        full_weeks = [m for d, m in minutes.items() if d > start]
        if any(m > cfg.max_weekly_run_hours * 60.0 + 1 for m in full_weeks):
            out.append("a week above the weekly hours limit")
    if previous and cfg.plan_keep_two_days_fixed and date.fromisoformat(previous["date"]) == start - timedelta(days=1):
        old, now = previous["days"][1], plan["days"][0]
        # A new easy pace changes the minutes of an unchanged distance, and rounding the reverse.
        same_size = abs(old["minutes"] - now["minutes"]) <= 1 or abs(old["km"] - now["km"]) <= 0.2
        changed = old["kind"] != now["kind"] or not same_size
        if changed and now["kind"] != "DONE" and (now["code"] not in SAFETY_CODES or now["km"] > old["km"] + 0.2):
            out.append(f"{now['date']}: fixed day changed without a safety reason")
    return out


def _was_a_run_day(entry: dict) -> bool:
    if entry.get("followed"):
        return (entry.get("planned") or {}).get("km", 0.0) > 0.0
    return (entry["current"] or {}).get("type", "REST") != "REST"


def missed_days(stored: Sequence[dict], metrics: Sequence[dict], today: date) -> List[str]:
    """Recent days with a prescribed run, nothing logged and no reason given yet."""
    rows = {str(m["date"])[:10]: m for m in metrics}
    out = []
    for entry in stored:
        row = rows.get(entry["day"])
        if (
            row and entry["day"] < today.isoformat() and not entry.get("missed_reason")
            and _was_a_run_day(entry)
            and not float(row.get("run_km") or 0.0)
            and str(row.get("state_tag") or "NORMAL").upper() == "NORMAL"
        ):
            out.append(entry["day"])
    return out


def comparison(stored: Sequence[dict], metrics: Sequence[dict]) -> dict:
    """Day-by-day comparison of both engines with what was run."""
    ran = {str(m["date"])[:10]: float(m.get("run_km") or 0.0) for m in metrics}
    days = []
    for entry in stored:
        new = entry["planned"]
        days.append({
            "day": entry["day"], "current": entry["current"], "ran_km": round(ran.get(entry["day"], 0.0), 1),
            "new": new and {k: new[k] for k in ("kind", "km", "minutes", "code", "reason", "risk_pct")},
            "problems": entry["problems"],
        })
    return {
        "days": days, "trial_days": TRIAL_DAYS, "days_recorded": len(days),
        "problem_count": sum(len(d["problems"]) for d in days),
    }
