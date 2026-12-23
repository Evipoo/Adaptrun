"""The two-week volume ramp ignores one missed week, but not a layoff."""

from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.models import WellnessDay
from backend.physiology import compute_daily_metrics, sim_vol_ramp_2w_ratio
from backend.sanitizer import sanitize_activity
from tests.test_audit_regressions import _run

RUN_DAYS = (0, 1, 2, 3, 5, 6)  # the simulators skip the check below 6 active days a fortnight


def _daily(weekly):
    return [km / 6.0 if d in RUN_DAYS else 0.0 for km in weekly for d in range(7)]


def test_simulated_ramp_ignores_one_missed_week_but_not_a_layoff_or_medical_break():
    one_week_off = _daily([40, 40, 0, 34, 40])
    assert sim_vol_ramp_2w_ratio(one_week_off, recent_disruption=False) < 1.0
    assert sim_vol_ramp_2w_ratio(one_week_off, recent_disruption=True) > 1.5
    assert sim_vol_ramp_2w_ratio(_daily([0, 0, 25, 40, 40]), False) > 1.5
    # A genuine jump from steady running still registers.
    assert sim_vol_ramp_2w_ratio(_daily([30, 30, 30, 50, 50]), False) > 1.5


def test_simulated_ramp_matches_the_logged_metric():
    cfg, start, weekly = EngineConfig(), date(2026, 1, 5), [40, 40, 40, 0, 34, 40]
    daily = _daily(weekly)
    days = [start + timedelta(days=i) for i in range(len(daily))]
    acts = [sanitize_activity(_run(d, km, km * 5.5), cfg) for d, km in zip(days, daily) if km]
    rows = compute_daily_metrics([WellnessDay(day=d, hrv_rmssd=60, rhr=48, sleep_hours=7.5) for d in days], acts, cfg)
    assert rows[-1]["vol_ramp_2w_ratio"] == pytest.approx(sim_vol_ramp_2w_ratio(daily[-35:], False), abs=0.02)


