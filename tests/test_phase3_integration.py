from datetime import date, timedelta

from backend.config import EngineConfig
from backend.models import ActivityIn, RaceGoal, WellnessDay
from backend.periodization import assemble_adaptation_bundle, build_14day_schedule, build_training_calendar
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.progression import ASSESSMENT_TYPES
from backend.sanitizer import sanitize_activity


def _seed_established_runner(today: date, cfg: EngineConfig):
    acts = []
    for i in range(1, 14):
        d = today - timedelta(days=i * 3)
        acts.append(sanitize_activity(ActivityIn(
            activity_id=f"est_{i}",
            activity_date=d,
            sport_type="Run",
            name="Easy Aerobic Run",
            duration_min=50.0,
            distance_km=9.0,
            avg_hr=142,
            time_in_zones_min={"Z1": 10.0, "Z2": 40.0, "Z3": 0.0, "Z4": 0.0, "Z5": 0.0},
        ), cfg))
    well = [WellnessDay(day=today - timedelta(days=i), hrv_rmssd=66.0, rhr=48.0, sleep_hours=7.8) for i in range(42, -1, -1)]
    zones = estimate_lthr_and_zones([], [], cfg)
    metrics = compute_daily_metrics(well, acts, cfg, zones_info=zones, extend_to_today=True, today_ref=today)
    # Mark cs_points_used stale (>45d)
    zones = {
        **zones,
        "cs_model": "HYPERBOLIC_2P",
        "cs_speed_ms": 3.85,
        "d_prime_m": 190.0,
        "cs_points_used": [
            {"duration_min": 5.0, "age_days": 62},
            {"duration_min": 20.0, "age_days": 58},
        ],
    }
    races = [RaceGoal(race_id="hm", name="Goal Half", race_date=today + timedelta(weeks=10), distance_km=21.1, priority="A")]
    return acts, metrics, zones, races


def test_auto_assessment_scheduled_once_avoids_heat_and_respects_opt_out():
    today = date(2026, 7, 7)  # Tue
    cfg = EngineConfig(auto_schedule_assessments=True, weather_enabled=True)
    acts, metrics, zones, races = _seed_established_runner(today, cfg)
    # Ensure CTL >= 25 for base guard
    metrics[-1] = {**metrics[-1], "ctl": 42.0}

    # Day 0 (Tue) & Day 1 (Wed) BLACK WBGT heatwave, Day 2 (Thu) cool GREEN
    weather_7d = {
        "forecast_7d": [
            {"date": (today + timedelta(days=i)).isoformat(), "temp_c": 33.0 if i <= 1 else 18.0, "dew_point_c": 23.0 if i <= 1 else 10.0, "wbgt_c": 29.0 if i <= 1 else 15.5, "wbgt_band": "BLACK" if i <= 1 else "GREEN", "level": "BLACK" if i <= 1 else "GREEN"}
            for i in range(7)
        ]
    }
    b = assemble_adaptation_bundle(
        today=today, sanitized=acts, metrics=metrics, zones=zones, deload={"recommended": False},
        races=races, adherence={"compliance_throttle": False, "volume_scale": 1.0}, cfg_snap=cfg,
        weather_info=weather_7d,
    )
    assert b["assessment_readiness"]["due"] is True
    sched = build_14day_schedule(
        today_adaptation=b["adaptation"], zones_info=zones, modality="HYBRID",
        current_ctl=42.0, target_race_distance_km=21.1, macrocycle_phase=b["active_phase"],
        cfg=cfg, daily_metrics=metrics, sanitized_activities=acts, state_vector=b["state_vec"],
        start_day=today, periodization=b["periodization"], races=races, weather_info=weather_7d,
        precomputed_horizon=b["precomputed_horizon"],
    )
    cal = build_training_calendar(
        today_adaptation=b["adaptation"], zones_info=zones, modality="HYBRID",
        current_ctl=42.0, target_race_distance_km=21.1, macrocycle_phase=b["active_phase"],
        cfg=cfg, daily_metrics=metrics, sanitized_activities=acts, state_vector=b["state_vec"],
        start_day=today, periodization=b["periodization"], races=races, weeks=3, past_weeks=0,
        weather_info=weather_7d, precomputed_horizon=b["precomputed_horizon"],
    )
    cal_days = {d["date"]: d for w in cal["weeks"] for d in w["days"] if not d["is_past"]}

    assess_days = [d for d in sched if d["workout_type"] in ASSESSMENT_TYPES]
    assert len(assess_days) == 1
    assert assess_days[0]["day_offset"] >= 2  # Avoided BLACK WBGT days 0 and 1!
    for d in sched:
        assert d["workout_type"] == cal_days[d["date"]]["workout_type"]

    # Opt-out disables automatic assessment scheduling completely
    cfg_off = EngineConfig(auto_schedule_assessments=False, weather_enabled=True)
    b_off = assemble_adaptation_bundle(
        today=today, sanitized=acts, metrics=metrics, zones=zones, deload={"recommended": False},
        races=races, adherence={"compliance_throttle": False, "volume_scale": 1.0}, cfg_snap=cfg_off,
        weather_info=weather_7d,
    )
    assert b_off["assessment_readiness"]["due"] is False
    assert all(d["workout_type"] not in ASSESSMENT_TYPES for d in b_off["precomputed_horizon"]["days"])
