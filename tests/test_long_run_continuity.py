"""Long runs survive a short break and planned recovery instead of dropping out of the plan."""

from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.horizon_optimizer import _estimate_fast_day_load, _fast_sim_risk_features
from backend.models import WellnessDay
from backend.periodization import _compute_sim_risk_features
from backend.physiology import (
    compute_daily_metrics,
    estimate_lthr_and_zones,
    last_break_disruption,
    sim_vol_ramp_2w_ratio,
)
from backend.sanitizer import sanitize_activity
from backend.selector import evaluate_day_candidates, select_optimal_workout
from tests.test_audit_regressions import _run

RUN_DAYS = (0, 1, 2, 3, 5, 6)  # the simulators skip the check below 6 active days a fortnight
SATURDAY = date(2026, 6, 6)
ZONES = estimate_lthr_and_zones([], [], EngineConfig())


def _daily(weekly):
    return [km / 6.0 if d in RUN_DAYS else 0.0 for km in weekly for d in range(7)]


def test_simulated_ramp_ignores_one_missed_week_but_not_a_layoff_or_medical_break():
    one_week_off = _daily([40, 40, 0, 34, 40])
    assert sim_vol_ramp_2w_ratio(one_week_off, recent_disruption=False) < 1.0
    assert sim_vol_ramp_2w_ratio(one_week_off, recent_disruption=True) > 1.5
    assert sim_vol_ramp_2w_ratio(_daily([0, 0, 25, 40, 40]), False) > 1.5
    # A genuine jump from steady running still registers.
    assert sim_vol_ramp_2w_ratio(_daily([30, 30, 30, 50, 50]), False) > 1.5


def test_both_simulators_report_the_same_ramp():
    hist = _daily([40, 40, 0, 34, 40])
    args = ([50.0] * 7, [0.0] * 7, hist, 0, 12.0, 8.0, 0.0)
    for disrupted in (False, True):
        a = _compute_sim_risk_features(*args, recent_disruption=disrupted)
        assert a == _fast_sim_risk_features(*args, recent_disruption=disrupted)
        assert a["vol_ramp_2w_ratio"] == sim_vol_ramp_2w_ratio(hist, disrupted)


def test_simulated_ramp_matches_the_logged_metric():
    cfg, start, weekly = EngineConfig(), date(2026, 1, 5), [40, 40, 40, 0, 34, 40]
    daily = _daily(weekly)
    days = [start + timedelta(days=i) for i in range(len(daily))]
    acts = [sanitize_activity(_run(d, km, km * 5.5), cfg) for d, km in zip(days, daily) if km]
    rows = compute_daily_metrics([WellnessDay(day=d, hrv_rmssd=60, rhr=48, sleep_hours=7.5) for d in days], acts, cfg)
    assert rows[-1]["vol_ramp_2w_ratio"] == pytest.approx(sim_vol_ramp_2w_ratio(daily[-35:], False), abs=0.02)


def test_last_break_disruption_finds_the_latest_affected_day():
    rows = [{"date": "2026-05-01", "state_tag": "ILLNESS"}, {"date": "2026-05-02", "rtr_gate_active": True},
            {"date": "2026-05-03", "state_tag": "NORMAL"}]
    assert last_break_disruption(rows) == date(2026, 5, 2)
    assert last_break_disruption(rows[2:]) is None


def _inputs(strained=False, longest=14.0, **metrics):
    state = {
        "max_run_30d_km": longest,
        "week_progress": {"target_km": 44.0, "completed_km": 22.0, "remaining_km": 22.0,
                          "remaining_roles": ["PIN_LONG_RUN", "AUTO"]},
        "stimulus_recency": {k: 7 for k in (
            "days_since_hard_or_long", "days_since_long_run", "days_since_high_intensity", "days_since_threshold",
            "days_since_vo2max", "days_since_hills", "days_since_tempo", "days_since_strides", "days_since_mlr",
            "days_since_rest")} | {"days_since_rest": 1},
        "tid_7d": {"low_pct": 100.0, "mod_pct": 0.0, "high_pct": 0.0, "total_run_min": 150.0},
        "fatigue_context": {"adaptive_deload_recommended": strained},
    }
    today = {"date": SATURDAY.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 3.0, "rhr_z": 0.0,
             "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 35.0, "sleep_hours": 7.5, "pa_hr_valid_pct": None,
             "vol_ramp_exceeded": False, "ctl_ramp_exceeded": False, **metrics}
    return state, today


def _evaluate(phase, **kw):
    state, today = _inputs(**kw)
    return evaluate_day_candidates(SATURDAY, state, today, [today], ZONES, EngineConfig(),
                                   target_race_distance_km=56.0, macrocycle_phase=phase, week_target_km=44.0)


def test_planned_recovery_keeps_a_shortened_long_run():
    state, today = _inputs()
    out = select_optimal_workout(SATURDAY, state, today, [today], ZONES, EngineConfig(),
                                 target_race_distance_km=56.0, macrocycle_phase="Build (Deload)", week_target_km=44.0)
    assert out["adapted_type"] == "LONG_RUN"
    cap_km = _evaluate("Build (Deload)")["recovery_long_run_cap_km"]
    assert cap_km == pytest.approx(0.78 * 14.0, abs=0.05)
    zones = {z["zone"]: z for z in ZONES["zones"]}
    z2 = (zones["Z2"]["pace_fast_sec"] + zones["Z2"]["pace_slow_sec"]) / 2.0
    assert out["workout"]["duration_min"] * 60.0 / z2 <= cap_km + 2.5 * 60.0 / z2  # rounded to 5 min
    normal = _estimate_fast_day_load("LONG_RUN", 150, state["week_progress"], zones, 16.1)
    short = _estimate_fast_day_load("LONG_RUN", 150, state["week_progress"], zones, 16.1, recovery_long_run_cap_km=cap_km)
    assert short[1] < normal[1]


def test_quality_and_race_pace_stay_blocked_in_planned_recovery():
    blocked = _evaluate("Build (Deload)")["blocked"]
    assert {"RACE_PACE_LONG", "THRESHOLD", "VO2MAX", "MEDIUM_LONG_RUN"} <= set(blocked)
    assert "LONG_RUN" not in blocked


@pytest.mark.parametrize("phase, kw", [
    ("Build (Deload)", {"strained": True}),          # observed strain
    ("Build (Deload)", {"state_tag": "ILLNESS"}),
    ("Post-B-Race Recovery", {}),
    ("Build (Deload)", {"longest": 6.0}),            # shortest Long Run would exceed the cap
    ("Build (Deload)", {"longest": None}),
])
def test_long_run_is_still_removed_when_shortening_is_not_safe(phase, kw):
    assert "LONG_RUN" in _evaluate(phase, **kw)["blocked"]


def test_normal_weeks_have_no_recovery_cap():
    assert _evaluate("Build")["recovery_long_run_cap_km"] is None
