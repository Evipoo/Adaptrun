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
from typing import List, Set

from backend.config import EngineConfig
from backend.daily_plan import build_daily_plan
from backend.intervals_client import _safe_float, guess_race_distance_km, parse_intervals_activity, parse_intervals_wellness_row
from backend.models import VALID_RUN_SPORTS, RaceGoal
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.plan_checks import plan_problems
from backend.sanitizer import sanitize_activity
from backend.season import build_season


def parse_race_events(raw: object) -> List[RaceGoal]:
    """Parse a saved Intervals.icu `/events` JSON payload into RaceGoal objects."""
    if not isinstance(raw, list):
        raise ValueError(f"Expected a JSON list of race events, got {type(raw).__name__}.")
    cat_map = {"RACE_A": "A", "RACE_B": "B", "RACE_C": "C"}
    races: List[RaceGoal] = []
    for ev in raw:
        if not isinstance(ev, dict):
            continue
        cat = str(ev.get("category") or "").strip().upper()
        if cat not in cat_map:
            continue
        ev_type_raw = str(ev.get("type") or "").strip().lower()
        if ev_type_raw and ("run" not in ev_type_raw) and ev_type_raw not in ("trail", "treadmill", "race"):
            continue
        ev_id = str(ev.get("id") or "").strip()
        start_local = str(ev.get("start_date_local") or "")[:10]
        if not ev_id or len(start_local) < 10:
            continue
        try:
            r_date = date.fromisoformat(start_local)
        except ValueError:
            continue
        name = str(ev.get("name") or f"{cat_map[cat]}-Race").strip()
        dist_raw = _safe_float(ev.get("distance"))
        if dist_raw is not None and dist_raw > 0:
            dist_km = round(dist_raw / 1000.0, 2) if dist_raw > 250.0 else round(dist_raw, 2)
        else:
            dist_km = guess_race_distance_km(name)
            if dist_km is None:
                continue
        elev_m = _safe_float(ev.get("total_elevation_gain") or ev.get("elevation_gain") or ev.get("elevation")) or 0.0
        elev_loss_raw = _safe_float(ev.get("total_elevation_loss") or ev.get("elevation_loss"))
        elev_loss_m = max(0.0, round(elev_loss_raw, 1)) if elev_loss_raw is not None else max(0.0, round(elev_m, 1))
        name_l_terr = name.lower()
        is_trail = ("trail" in ev_type_raw) or any(tok in name_l_terr for tok in ("trail", "skyrun", "mountain"))
        races.append(RaceGoal(
            race_id=f"icu_race_{ev_id}",
            name=name,
            race_date=r_date,
            distance_km=max(1.0, min(500.0, dist_km)),
            priority=cat_map[cat],
            elevation_gain_m=max(0.0, round(elev_m, 1)),
            elevation_loss_m=elev_loss_m,
            terrain="TRAIL" if is_trail else "ROAD",
        ))
    return races


def load(activities: str, wellness: str, events: str | None, cfg: EngineConfig):
    with open(activities, encoding="utf-8") as fh:
        raw_acts = json.load(fh)
    if not isinstance(raw_acts, list) or not raw_acts:
        raise ValueError(f"{activities}: expected a non-empty JSON list of activities.")
    acts = [sanitize_activity(a, cfg) for a in map(parse_intervals_activity, raw_acts) if a]
    if not acts:
        raise ValueError(f"{activities}: no valid activities could be parsed.")
    with open(wellness, encoding="utf-8") as fh:
        well = [w for w in map(parse_intervals_wellness_row, json.load(fh)) if w]
    first = min(a.activity_date for a in acts)
    races = []
    if events:
        with open(events, encoding="utf-8") as fh:
            races = parse_race_events(json.load(fh))
    return acts, [w for w in well if w.day >= first], races


def replay(args, cfg: EngineConfig, start: date, end: date) -> list:
    """One row per day in [start, end]."""
    acts, well, races = load(args.activities, args.wellness, args.races, cfg)
    rows, previous = [], None
    planned_rest: Set[date] = set()
    for i in range((end - start).days + 1):
        today = start + timedelta(days=i)
        known = [a for a in acts if a.activity_date < today]
        days = [w for w in well if w.day <= today]
        zones = estimate_lthr_and_zones(known, days, cfg, reference_date=today)
        metrics = compute_daily_metrics(days, known, cfg, zones_info=zones, extend_to_today=True, races=races, today_ref=today)
        season = build_season(races, today, metrics, cfg, zones)
        plan = build_daily_plan(
            today, metrics, zones, cfg, races, season["weeks"],
            previous=previous, outlook=False, planned_rest_days=planned_rest,
        )
        rows.append({
            "day": today.isoformat(), "plan": plan["days"][0],
            "allowance": plan["allowance"], "problems": plan_problems(plan, metrics, cfg, previous, races=races),
            "ran_km": sum(a.distance_km for a in acts if a.activity_date == today and a.sport_type in VALID_RUN_SPORTS),
            "next_week_km": sum(d["km"] for d in plan["days"][:7]),
        })
        if not float(plan["days"][0].get("km") or 0.0):
            planned_rest.add(today)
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

    if args.end < args.start:
        ap.error(f"--end ({args.end.isoformat()}) must be on or after --start ({args.start.isoformat()}).")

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
