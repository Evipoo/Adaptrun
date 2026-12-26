"""Pure limit checks (oracle) for a generated 14-day plan (used by replay and tests)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Set

from .allowance import DETRAINING_FREE_DAYS, DETRAINING_PER_DAY
from .config import EngineConfig, resolve_day_constraint
from .daily_plan import (
    LONGEST_DECAY_MIN,
    MAX_WEEK_SHARE,
    MIN_RUN_KM,
    MIN_SINGLE_RUN_CAP_KM,
    NO_RACE_LONG_SHARE,
    WEEKEND_ONLY_MAX_SHARE,
)
from .long_run import MAX_KM, STEP_MULT

SAFETY_CODES = {
    "RISK",
    "REST_SAFETY",
    "SINGLE_RUN",
    "WEEK_SHARE",
    "STRAIN",
    "STRAIN_SUSTAINED",
    "COMEBACK",
    "MEDICAL",
    "DAY_LIMIT",
    "WEEK_LIMIT",
    "RACE_RECOVERY",
    "TAPER",
    "DONE",
}


def _recent_longest_km(runs: dict, day: date) -> float:
    """Longest non-race run across recent pre-break and active runs, decaying smoothly to LONGEST_DECAY_MIN (0.70x).

    Mirrors `daily_plan.longest_recent_km()` (Split 2 Option B) — no 28-day hard reset to 0 km, and
    comeback runs do not mask the decayed pre-break reference run.
    """
    longest = max((float(runs.get(day - timedelta(days=b), 0.0)) for b in range(1, 31)), default=0.0)
    # Also scan up to 120 days back for any 7+ day break and include the decayed 30-day pre-break longest.
    gap = 0
    for back in range(1, 121):
        km = float(runs.get(day - timedelta(days=back), 0.0))
        if km > 0.0:
            if gap >= 7:
                pre_start = day - timedelta(days=back)
                pre_longest = max(
                    (float(runs.get(pre_start - timedelta(days=k), 0.0)) for k in range(0, 30)),
                    default=km,
                )
                mult = max(LONGEST_DECAY_MIN, 1.0 - DETRAINING_PER_DAY * max(0, gap - DETRAINING_FREE_DAYS))
                longest = max(longest, pre_longest * mult)
                break
            gap = 0
        else:
            gap += 1
    return longest


def _monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def plan_problems(
    plan: dict,
    metrics: Sequence[dict],
    cfg: EngineConfig,
    previous: Optional[dict],
    races: Optional[Sequence] = None,
) -> List[str]:
    """Limits the plan broke, judged from one day's plan and the one before it.

    Aligns strictly with `daily_plan.py`:
      - Uses `today_max_run_km` (falling back to `run_km`) excluding race days.
      - Enforces the absolute `MAX_KM` (35 km) single-run cap alongside `STEP_MULT * longest`.
      - Applies 45% (`MAX_WEEK_SHARE`) for 3+ run days/week, 60% (`WEEKEND_ONLY_MAX_SHARE`)
        for <=2 run days/week, and 32% (`NO_RACE_LONG_SHARE`) when no race is scheduled (3+ run days).
      - Skips truncated horizon-tail weeks for weekly share and weekly-hours checks.
    """
    out: List[str] = []
    start = date.fromisoformat(plan["date"])
    plan_days = plan["days"]
    last_plan_day = start + timedelta(days=len(plan_days) - 1) if plan_days else start

    race_days: Set[date] = set()
    if races:
        race_days.update(r.race_date for r in races)
    for item in plan_days:
        if item["kind"] == "RACE":
            race_days.add(date.fromisoformat(item["date"]))

    runs: Dict[date, float] = {}
    day_totals: Dict[date, float] = {}
    for m in metrics:
        d = date.fromisoformat(str(m["date"])[:10])
        km_total = float(m.get("run_km") or 0.0)
        if km_total > 0.0:
            day_totals[d] = km_total
        if d in race_days or m.get("is_race"):
            runs[d] = 0.0
        else:
            runs[d] = float(m.get("today_max_run_km") or km_total)

    minutes: Dict[date, float] = {}
    week_km: Dict[date, float] = {}
    week_run_days: Dict[date, Set[date]] = {}
    for d, km in day_totals.items():
        if km > 0.0 and _monday_of(d) >= _monday_of(start):
            m = _monday_of(d)
            week_km[m] = week_km.get(m, 0.0) + km
            week_run_days.setdefault(m, set()).add(d)
    for item in plan_days:
        day = date.fromisoformat(item["date"])
        monday = _monday_of(day)
        if item["kind"] not in ("REST", "RACE") and item["km"] > 0.0:
            if day not in week_run_days.get(monday, set()):
                week_km[monday] = week_km.get(monday, 0.0) + item["km"]
                week_run_days.setdefault(monday, set()).add(day)

    no_race = plan.get("need") is None
    for item in plan_days:
        day = date.fromisoformat(item["date"])
        monday = _monday_of(day)
        minutes[monday] = minutes.get(monday, 0.0) + item["minutes"]
        if item["kind"] in ("REST", "DONE", "RACE"):
            continue
        rule = resolve_day_constraint(cfg, day)
        if rule["role"] == "UNAVAILABLE" or item["minutes"] > int(rule["max_duration_min"]):
            out.append(f"{item['date']}: outside the day's limits")
        longest = _recent_longest_km(runs, day)
        cap = min(MAX_KM, max(MIN_RUN_KM, STEP_MULT * longest) if longest > 0.0 else MIN_SINGLE_RUN_CAP_KM)
        if item["km"] > cap + 0.1:
            out.append(f"{item['date']}: longer than the single-run limit")
        week_complete = monday + timedelta(days=6) <= last_plan_day
        if week_complete and item["kind"] == "LONG" and item.get("code") not in ("TAPER", "RACE"):
            wk_total = week_km.get(monday, 0.0)
            n_run_days = len(week_run_days.get(monday, set()))
            if n_run_days <= 2:
                if item["km"] > WEEKEND_ONLY_MAX_SHARE * wk_total + 0.5:
                    out.append(f"{item['date']}: long run above 60% of the week")
            else:
                share_cap = NO_RACE_LONG_SHARE if no_race else MAX_WEEK_SHARE
                if item["km"] > share_cap * wk_total + 0.5:
                    pct = int(round(share_cap * 100))
                    out.append(f"{item['date']}: long run above {pct}% of the week")
        runs[day] = item["km"]

    if cfg.max_weekly_run_hours:
        full_weeks = [m for d, m in minutes.items() if d >= start and d + timedelta(days=6) <= last_plan_day]
        if any(m > cfg.max_weekly_run_hours * 60.0 + 1 for m in full_weeks):
            out.append("a week above the weekly hours limit")

    if previous and cfg.plan_keep_two_days_fixed and date.fromisoformat(previous["date"]) == start - timedelta(days=1):
        old, now = previous["days"][1], plan_days[0]
        # A new easy pace changes the minutes of an unchanged distance, and rounding the reverse.
        same_size = abs(old["minutes"] - now["minutes"]) <= 1 or abs(old["km"] - now["km"]) <= 0.2
        changed = old["kind"] != now["kind"] or not same_size
        if changed and now["kind"] != "DONE" and (now["code"] not in SAFETY_CODES or now["km"] > old["km"] + 0.2):
            out.append(f"{now['date']}: fixed day changed without a safety reason")
    return out
