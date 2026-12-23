"""Regression tests for the ADR-0011 audit: multi-week behaviour, and the risk model behind it."""

from datetime import date, timedelta

import pytest

from backend.config import RISK_TOLERANCE_PRESETS, EngineConfig
from backend.horizon_optimizer import _lagrangian_risk_cost
from backend.injury_risk import risk_tolerance_volume_params
from backend.models import RaceGoal, SanitizedActivity, WellnessDay
from backend.periodization import (
    _estimate_workout_distance_km,
    assemble_adaptation_bundle,
    build_14day_schedule,
)
from backend.physiology import (
    advance_sim_peak_week,
    compute_adaptive_deload_status,
    compute_daily_metrics,
    estimate_lthr_and_zones,
    sim_chronic_capacity_ratio,
    sim_load_seed,
)
from backend.planner import build_structured_workout
from backend.selector import LONG_TYPES, SPEEDWORK_TYPES, estimate_workout_load_and_tid

MONDAY = date(2026, 11, 23)
WEEK_SHAPE = (0.14, 0.17, 0.14, 0.17, 0.0, 0.27, 0.11)
ZONES = estimate_lthr_and_zones([], [], EngineConfig())


def _run(day: date, km: float, tss: float, quality: bool = False) -> SanitizedActivity:
    return SanitizedActivity(
        activity_id=f"a_{day}", activity_date=day, sport_type="Run",
        name="Threshold intervals" if quality else "Easy Run",
        duration_min=km * 5.5, distance_km=round(km, 2), avg_hr=165 if quality else 140,
        sanitized_tss=tss, mechanical_load=km * 4.5,
    )


def _history(today: date, weekly_km=lambda weeks_ago: 50.0, days: int = 180) -> list:
    acts = []
    for back in range(days, 0, -1):
        day = today - timedelta(days=back)
        km = WEEK_SHAPE[day.weekday()] * weekly_km(back / 7.0)
        if km > 0:
            acts.append(_run(day, km, km * 6.0, quality=day.weekday() == 1))
    return acts


def _race(distance_km: float, weeks: int) -> list:
    return [RaceGoal(race_id="r", name="R", race_date=MONDAY + timedelta(weeks=weeks, days=6),
                     distance_km=distance_km, priority="A")]


def _bundle(today: date, acts: list, races: list, cfg: EngineConfig) -> tuple:
    first = min(a.activity_date for a in acts)
    wellness = [
        WellnessDay(day=first + timedelta(days=i), hrv_rmssd=60 + (i % 5) - 2, rhr=50 + (i % 3), sleep_hours=7.8)
        for i in range((today - first).days + 1)
    ]
    metrics = compute_daily_metrics(wellness, acts, cfg, zones_info=ZONES, extend_to_today=True, races=races, today_ref=today)
    bundle = assemble_adaptation_bundle(
        today, acts, metrics, ZONES, compute_adaptive_deload_status(metrics, cfg), races,
        {"compliance_throttle": False}, cfg,
    )
    return bundle, metrics


def _follow_plan(tolerance: str, races: list, weeks: int) -> list:
    """Runs exactly what is prescribed each day, re-planning daily. Returns `(week target, {weekday: (type, km)})`."""
    cfg = EngineConfig(risk_tolerance=tolerance)
    acts, out = _history(MONDAY), []
    for w in range(weeks):
        week, target = {}, None
        for dow in range(7):
            day = MONDAY + timedelta(weeks=w, days=dow)
            bundle, _ = _bundle(day, acts, races, cfg)
            target = bundle["active_week_km"]
            wtype = bundle["adaptation"]["adapted_type"]
            minutes = bundle["adaptation"]["workout"].get("duration_min") or 0
            km = 0.0 if wtype == "REST" else _estimate_workout_distance_km(wtype, minutes, ZONES)
            week[dow] = (wtype, km)
            if km > 0:
                acts.append(_run(day, km, estimate_workout_load_and_tid(wtype, minutes)[0], wtype in SPEEDWORK_TYPES))
        out.append((target, week))
    return out


def _long_runs(weeks: list) -> list:
    return [max((km for t, km in week.values() if t in LONG_TYPES), default=0.0) for _, week in weeks]


def test_following_the_plan_keeps_the_long_run_within_its_weekly_share():
    weeks = _follow_plan("NORMAL", _race(21.1, 12), weeks=6)
    longs = _long_runs(weeks)
    for (target, week), long_km in zip(weeks, longs):
        # 0.5 km allows for rounding sessions to 5 minutes.
        assert long_km <= 0.38 * target + 0.5
        assert sum(km for _, km in week.values()) == pytest.approx(target, rel=0.06)
        assert week[0][1] >= 5.0  # Monday is not cut to the minimum to feed the weekend
    assert longs[-1] > longs[0]


def test_very_low_tolerance_long_run_still_progresses():
    longs = _long_runs(_follow_plan("VERY_LOW", _race(42.2, 16), weeks=5))
    assert all(b > a for a, b in zip(longs, longs[1:])), longs


def test_365d_peak_reaches_every_simulated_day():
    today = MONDAY + timedelta(days=2)
    acts = _history(today, lambda w: 30.0 if w > 8 else 30.0 * 1.12 ** (8 - w), days=300)
    bundle, metrics = _bundle(today, acts, _race(21.1, 14), EngineConfig())
    assert metrics[-1]["chronic_capacity_known"] and metrics[-1]["chronic_capacity_ratio"] > 1.2
    tomorrow = bundle["precomputed_horizon"]["days"][1]
    # The overload is chronic, so it cannot disappear overnight.
    assert tomorrow["risk_pct"] >= bundle["precomputed_horizon"]["days"][0]["risk_pct"] - 2.0


def test_chronic_capacity_helpers():
    assert sim_chronic_capacity_ratio([10.0] * 35, 50.0) == 1.4
    assert sim_chronic_capacity_ratio([10.0] * 35, 0.0) == 1.0  # no real peak yet
    assert advance_sim_peak_week(50.0, [10.0] * 7 + [0.0] * 28) == 70.0
    short = [{"date": MONDAY.isoformat(), "prior_365d_peak_wk_km": 25.0, "chronic_capacity_known": False}]
    assert sim_load_seed(short, MONDAY) == (0, 0.0, 0.0)


@pytest.mark.parametrize("tolerance", list(RISK_TOLERANCE_PRESETS))
@pytest.mark.parametrize("wtype", ["EASY_AEROBIC", "MEDIUM_LONG_RUN", "THRESHOLD", "LONG_RUN", "B2B_FATIGUE_RUN"])
def test_risk_cost_never_falls_as_risk_rises(tolerance, wtype):
    preset, params = RISK_TOLERANCE_PRESETS[tolerance], risk_tolerance_volume_params(tolerance)
    caution, rest = preset["caution_pct"], preset["rest_pct"]
    for start in (10.0, caution - 1.0, caution + 1.0, rest + 1.0):
        costs = [
            _lagrangian_risk_cost(p / 10, p / 10 - start, caution * 0.88, caution, rest,
                                  params["lambda_risk"], wtype, start)
            for p in range(int(start * 10), 950)
        ]
        assert all(b >= a for a, b in zip(costs, costs[1:]))


def test_post_run_risk_remembers_yesterdays_spike():
    today = MONDAY + timedelta(days=2)
    acts = [a for a in _history(today) if a.activity_date != today - timedelta(days=1)]
    acts.append(_run(today - timedelta(days=1), 28.0, 168.0))
    bundle, metrics = _bundle(today, acts, _race(21.1, 12), EngineConfig())
    day0 = bundle["precomputed_horizon"]["days"][0]
    assert metrics[-2]["single_session_spike_ratio"] > 1.8
    assert day0["workout_type"] != "REST"
    assert day0["post_risk_pct"] >= day0["risk_pct"] - 1.0


def test_run_logged_today_updates_spike_and_streak_for_tomorrow():
    today = MONDAY + timedelta(days=2)
    cfg, races = EngineConfig(), _race(21.1, 12)
    risks = {}
    for km in (6.0, 28.0):
        acts = _history(today) + [_run(today, km, km * 6.0)]
        bundle, metrics = _bundle(today, acts, races, cfg)
        assert bundle["precomputed_horizon"]["days"][0]["workout_type"] == "COMPLETED_RUN"
        risks[km] = bundle["precomputed_horizon"]["days"][1]["risk_pct"]
        schedule = build_14day_schedule(
            bundle["adaptation"], ZONES, cfg=cfg, daily_metrics=metrics, sanitized_activities=acts,
            state_vector=bundle["state_vec"], start_day=today, periodization=bundle["periodization"], races=races,
            precomputed_horizon=bundle["precomputed_horizon"], macrocycle_phase=bundle["active_phase"],
        )
        assert len(schedule) == 14
    assert risks[28.0] > risks[6.0] + 5.0


@pytest.mark.parametrize("tolerance", list(RISK_TOLERANCE_PRESETS))
def test_session_cap_rounding_never_swallows_the_step(tolerance):
    """Whatever the last long run was, the capped one is longer than it and still inside the cap."""
    ratio = risk_tolerance_volume_params(tolerance)["frandsen_max_ratio"]
    for tenths in range(120, 260, 5):
        last = tenths / 10
        cap = round(last * ratio, 2)
        workout = build_structured_workout(
            "LONG_RUN", ZONES, "HYBRID", current_ctl=55.0, target_race_distance_km=42.2, macrocycle_phase="Build",
            week_target_km=80.0, day_target_km=cap + 5.0, max_duration_cap_min=240,
            max_single_session_km=cap, max_run_30d_km=last,
        )
        km = _estimate_workout_distance_km("LONG_RUN", workout["duration_min"], ZONES)
        assert last < km <= cap + 0.05, (last, cap, workout["duration_min"])
