"""Replays logged training through the plan, one morning at a time, and checks its limits.

Usage:
    python -m research.replay_daily_plan activities.json wellness.json [--races events.json]
        [--start 2026-05-01] [--end 2026-12-22] [--jobs 4]

Each morning the plan sees only what was logged before that day, and the athlete then does what was
actually logged. This checks behaviour; it cannot show what the plan would have done to injuries.
Two things are not reconstructed: settings are the defaults, and the races are today's list.

The inputs are raw Intervals.icu API responses. They are personal data: keep them outside the repository.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from typing import List, Optional, Sequence

from backend.config import EngineConfig, resolve_day_constraint
from backend.daily_plan import MAX_WEEK_SHARE, build_daily_plan
from backend.intervals_client import IntervalsClient, parse_intervals_activity, parse_intervals_wellness_row
from backend.long_run import STEP_MULT
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.sanitizer import sanitize_activity
from backend.season import build_season

SAFETY_CODES = {"RISK", "REST_SAFETY", "SINGLE_RUN", "STRAIN", "COMEBACK", "MEDICAL", "DAY_LIMIT", "WEEK_LIMIT",
                "RACE_RECOVERY", "TAPER", "DONE"}


def load(activities: str, wellness: str, events: str | None, cfg: EngineConfig):
    with open(activities, encoding="utf-8") as fh:
        acts = [sanitize_activity(a, cfg) for a in map(parse_intervals_activity, json.load(fh)) if a]
    with open(wellness, encoding="utf-8") as fh:
        well = [w for w in map(parse_intervals_wellness_row, json.load(fh)) if w]
    first = min(a.activity_date for a in acts)
    races = []
    if events:
        client = IntervalsClient("0", "unused")
        with open(events, encoding="utf-8") as fh:
            raw = json.load(fh)
        client._request = lambda *args, **kwargs: raw  # parse the saved response; nothing is fetched
        races = client.fetch_race_events(first, first)
    return acts, [w for w in well if w.day >= first], races


def _recent_longest_km(runs: dict, day: date) -> float:
    """Longest run in the last 57 days, stopping at any 28+ day zero-km rebuild break."""
    zero_streak = 0
    longest = 0.0
    for back in range(1, 58):
        d = day - timedelta(days=back)
        km = float(runs.get(d, 0.0))
        if km > 0.0:
            zero_streak = 0
            if km > longest:
                longest = km
        else:
            zero_streak += 1
            if zero_streak >= 28:
                break
    return longest


def _monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def plan_problems(plan: dict, metrics: Sequence[dict], cfg: EngineConfig, previous: Optional[dict]) -> List[str]:
    """Limits the plan broke, judged from one day's plan and the one before it."""
    out = []
    start = date.fromisoformat(plan["date"])
    runs = {date.fromisoformat(str(m["date"])[:10]): float(m.get("run_km") or 0.0) for m in metrics}
    minutes = {}
    week_km: dict = {}
    week_run_days: dict = {}
    for d, km in runs.items():
        if km > 0.0 and _monday_of(d) >= _monday_of(start):
            m = _monday_of(d)
            week_km[m] = week_km.get(m, 0.0) + km
            week_run_days.setdefault(m, set()).add(d)
    for item in plan["days"]:
        day = date.fromisoformat(item["date"])
        monday = _monday_of(day)
        if item["kind"] not in ("REST", "RACE") and item["km"] > 0.0:
            if day not in week_run_days.get(monday, set()):
                week_km[monday] = week_km.get(monday, 0.0) + item["km"]
                week_run_days.setdefault(monday, set()).add(day)
    for item in plan["days"]:
        day = date.fromisoformat(item["date"])
        monday = _monday_of(day)
        minutes[monday] = minutes.get(monday, 0) + item["minutes"]
        if item["kind"] in ("REST", "DONE", "RACE"):
            continue
        rule = resolve_day_constraint(cfg, day)
        if rule["role"] == "UNAVAILABLE" or item["minutes"] > int(rule["max_duration_min"]):
            out.append(f"{item['date']}: outside the day's limits")
        # 30 training days plus a break of up to 27; resets after a 28+ day rebuild break.
        longest = _recent_longest_km(runs, day)
        cap = max(3.0, STEP_MULT * longest) if longest > 0.0 else 5.0
        if item["km"] > cap + 0.1:
            out.append(f"{item['date']}: longer than the single-run limit")
        if (
            item["kind"] == "LONG"
            and item.get("code") not in ("TAPER", "RACE")
            and len(week_run_days.get(monday, set())) >= 3
            and item["km"] > MAX_WEEK_SHARE * week_km.get(monday, 0.0) + 0.5
        ):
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


def replay(args, cfg: EngineConfig, start: date, end: date) -> list:
    """One row per day in [start, end]."""
    acts, well, races = load(args.activities, args.wellness, args.races, cfg)
    rows, previous = [], None
    for i in range((end - start).days + 1):
        today = start + timedelta(days=i)
        known = [a for a in acts if a.activity_date < today]
        days = [w for w in well if w.day <= today]
        zones = estimate_lthr_and_zones(known, days, cfg)
        metrics = compute_daily_metrics(days, known, cfg, zones_info=zones, extend_to_today=True, races=races, today_ref=today)
        season = build_season(races, today, metrics, cfg, zones)
        plan = build_daily_plan(today, metrics, zones, cfg, races, season["weeks"], previous=previous, outlook=False)
        rows.append({
            "day": today.isoformat(), "plan": plan["days"][0],
            "allowance": plan["allowance"], "problems": plan_problems(plan, metrics, cfg, previous),
            "ran_km": sum(a.distance_km for a in acts if a.activity_date == today and "Run" in a.sport_type),
            "next_week_km": sum(d["km"] for d in plan["days"][:7]),
        })
        previous = plan
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("activities")
    ap.add_argument("wellness")
    ap.add_argument("--races")
    ap.add_argument("--start", type=date.fromisoformat, default=date.today() - timedelta(days=180))
    ap.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1))
    ap.add_argument("--tolerance", default="NORMAL")
    ap.add_argument("--jobs", type=int, default=1, help="Splits the period; fixed days restart at each split.")
    ap.add_argument("--json", help="Write the daily rows here (outside the repository).")
    args = ap.parse_args()

    cfg = EngineConfig(risk_tolerance=args.tolerance)
    start = args.start - timedelta(days=args.start.weekday())
    weeks = (args.end - start).days // 7 + 1
    size = -(-weeks // max(1, args.jobs))
    parts = [(start + timedelta(weeks=w), min(args.end, start + timedelta(weeks=w + size, days=-1)))
             for w in range(0, weeks, size)]
    with ProcessPoolExecutor(max(1, args.jobs)) as pool:
        futures = [pool.submit(replay, args, cfg, a, b) for a, b in parts]
        rows = [r for f in futures for r in f.result()]

    print("week        ran  prescribed  next 7 days, seen on Monday  allowance km/wk  fatigue")
    for i in range(0, len(rows), 7):
        wk = rows[i:i + 7]
        a = wk[0]["allowance"]
        print(f"{wk[0]['day']} {sum(r['ran_km'] for r in wk):5.0f} {sum(r['plan']['km'] for r in wk):11.0f} "
              f"{wk[0]['next_week_km']:28.0f} {a['weekly_km']:16.0f} {a['fatigue_pct']:7.0f}%"
              + (f"  after {a['days_off']} days off" if a["days_off"] >= 3 else ""))
    print("\nReasons:", dict(Counter(r["plan"]["code"] for r in rows).most_common()))
    print("Rest days:", sum(r["plan"]["kind"] == "REST" for r in rows), "of", len(rows))
    problems = [p for r in rows for p in r["problems"]]
    print(f"Limit breaches: {len(problems)}", *sorted(set(problems))[:20], sep="\n  ")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(rows, fh)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
