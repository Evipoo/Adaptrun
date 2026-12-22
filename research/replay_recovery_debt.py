"""Replays recovery debt (ADR-0008) over exported Intervals.icu JSON to sanity-check the debt limits.

Usage:
    python -m research.replay_recovery_debt activities.json wellness.json

The inputs are the raw `/activities` and `/wellness` API responses. They are personal data: keep
them outside the repository. Output reports recovery timing only and deliberately omits injury outcomes.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.intervals_client import parse_intervals_activity, parse_intervals_wellness_row
from backend.periodization import estimate_tss_per_km
from backend.physiology import compute_daily_metrics, compute_strain_days, estimate_lthr_and_zones
from backend.recovery import RECOVERY_DEBT_LIMITS, absorb_load, daily_run_loads, decide_day, replay_history, steady_state
from backend.sanitizer import sanitize_activity


def simulate_ramp(ramp: float, limit: float, weeks: int = 26, start_km: float = 45.0, cap_km: float = 70.0):
    """Recovery-day count per week for a constant weekly ramp with a held cap."""
    state, base, out = steady_state(start_km / 7.0, 20.0 / 7.0), start_km, []
    monday = date(2026, 1, 5)
    for w in range(weeks):
        n = 0
        for i in range(7):
            state = decide_day(state, monday + timedelta(days=7 * w + i), limit)
            if i == 0 and w and not state.active:
                base = min(cap_km, base * (1.0 + ramp))
            n += state.active
            state = absorb_load(state, base / 7.0 * state.multiplier)
        out.append(n)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("activities")
    ap.add_argument("wellness")
    ap.add_argument("--limits", type=float, nargs="*", default=sorted(RECOVERY_DEBT_LIMITS.values()))
    args = ap.parse_args()

    cfg = EngineConfig()
    with open(args.activities, encoding="utf-8") as fh:
        acts = [a for a in map(parse_intervals_activity, json.load(fh)) if a]
    with open(args.wellness, encoding="utf-8") as fh:
        well = [w for w in map(parse_intervals_wellness_row, json.load(fh)) if w]
    clean = [sanitize_activity(a, cfg) for a in acts]
    first = min(a.activity_date for a in clean)
    well = [w for w in well if w.day >= first]
    zones = estimate_lthr_and_zones(clean, well, cfg)
    metrics = compute_daily_metrics(well, clean, cfg, zones_info=zones)
    ratio = estimate_tss_per_km(metrics)
    loads = daily_run_loads(metrics, ratio)
    floor = 20.0 * ratio / 7.0
    until = max(loads) + timedelta(days=1)
    strain = compute_strain_days(metrics, cfg, lookback_days=len(metrics))
    years = len(loads) / 365.25
    print(f"{len(loads)} days, {years:.1f} y, {ratio} TSS/km, {len(strain)} strain days")

    for limit in args.limits:
        for label, days in (("debt only", ()), ("debt+strain", strain)):
            _, log = replay_history(loads, until, limit, floor, floor, strain_days=days)
            starts = [r for p, r in zip([{"recovery": False}] + log, log) if r["recovery"] and not p["recovery"]]
            n_days = sum(r["recovery"] for r in log)
            print(
                f"limit {limit:<4} {label:<12} {len(starts):>3} periods ({len(starts) / years:.1f}/y), "
                f"mean {n_days / max(1, len(starts)):.1f} d, {100 * n_days / len(log):.0f}% of days, "
                f"{dict(Counter(r['trigger'] for r in starts))}"
            )
    print("\nSimulated ramps from 45 km/wk (weeks with >= 4 recovery days):")
    for ramp in (0.0, 0.03, 0.05, 0.08):
        for limit in args.limits:
            weeks = simulate_ramp(ramp, limit)
            print(f"  {ramp:.0%} limit {limit}: {[i + 1 for i, n in enumerate(weeks) if n >= 4]} total days {sum(weeks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
