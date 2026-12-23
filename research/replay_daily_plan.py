"""Replays logged training through the current engine and the daily allowance plan, side by side.

Usage:
    python -m research.replay_daily_plan activities.json wellness.json [--races events.json]
        [--start 2026-05-01] [--end 2026-12-22] [--jobs 4]

Each morning both engines see only what was logged before that day, and the athlete then does what was
actually logged. This checks behaviour; it cannot show what either engine would have done to injuries.
Two things are not reconstructed: settings are the defaults, and the races are today's list.

The inputs are raw Intervals.icu API responses. They are personal data: keep them outside the repository.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.daily_plan import build_daily_plan
from backend.intervals_client import IntervalsClient, parse_intervals_activity, parse_intervals_wellness_row
from backend.periodization import assemble_adaptation_bundle
from backend.physiology import (
    compute_adaptive_deload_status, compute_adherence_profile, compute_daily_metrics, estimate_lthr_and_zones,
)
from backend.sanitizer import sanitize_activity
from backend.shadow_plan import current_engine_day, plan_problems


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
        bundle = assemble_adaptation_bundle(
            today, known, metrics, zones, compute_adaptive_deload_status(metrics, cfg), races,
            compute_adherence_profile(metrics, known, [], zones, ref_date=today), cfg,
        )
        new = build_daily_plan(today, metrics, zones, cfg, races, bundle["periodization"]["weeks"], previous=previous,
                               outlook=False)
        rows.append({
            "day": today.isoformat(), "current": current_engine_day(bundle), "new": new["days"][0],
            "allowance": new["allowance"], "problems": plan_problems(new, metrics, cfg, previous),
            "ran_km": sum(a.distance_km for a in acts if a.activity_date == today and "Run" in a.sport_type),
            "next_week": (
                sum(d["est_km"] for d in bundle["precomputed_horizon"]["days"][:7]), sum(d["km"] for d in new["days"][:7]),
            ),
        })
        previous = new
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

    print("week        ran  | prescribed each morning | planned for the next 7 days on Monday | allowance")
    print("                 | current   new           | current   new                         | km/wk  fatigue")
    for i in range(0, len(rows), 7):
        wk = rows[i:i + 7]
        a = wk[0]["allowance"]
        print(f"{wk[0]['day']} {sum(r['ran_km'] for r in wk):5.0f} | {sum(r['current']['km'] for r in wk):7.0f} "
              f"{sum(r['new']['km'] for r in wk):5.0f}           | {wk[0]['next_week'][0]:7.0f} {wk[0]['next_week'][1]:5.0f}"
              f"                         | {a['weekly_km']:5.0f}  {a['fatigue_pct']:4.0f}%"
              + (f"  after {a['days_off']} days off" if a["days_off"] >= 3 else ""))
    print("\nReasons:", dict(Counter(r["new"]["code"] for r in rows).most_common()))
    print("Rest days: current", sum(r["current"]["type"] == "REST" for r in rows), "new",
          sum(r["new"]["kind"] == "REST" for r in rows), "of", len(rows))
    problems = [p for r in rows for p in r["problems"]]
    print(f"Limit breaches in the new plan: {len(problems)}", *sorted(set(problems))[:20], sep="\n  ")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(rows, fh)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
