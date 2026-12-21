import os
import re
import tempfile
from datetime import date, timedelta
from backend.config import EngineConfig
from backend.models import ActivityIn, WellnessDay, BacktestRequest, PrescriptionRecord, RaceGoal
from backend.sanitizer import sanitize_activity, detect_data_gaps
from backend.physiology import (
    compute_daily_metrics, estimate_lthr_and_zones, compute_adaptive_deload_status,
    estimate_threshold_pace_prefit, evaluate_workout_compliance
)
from backend.planner import evaluate_daily_adaptation, build_structured_workout
from backend.periodization import (
    resolve_planned_workout_for_day, predict_race_times, build_14day_schedule, build_periodization_plan
)
from backend.backtester import run_backtest
from backend.intervals_client import parse_activities_csv, parse_intervals_activity, _convert_gap_to_sec_km, IntervalsClient, _parse_zone_times
from backend.database import (
    init_db, seed_realistic_dataset, save_activities, load_activities, save_wellness, load_wellness,
    save_settings, load_settings, log_post_run_feedback, save_prescriptions,
    load_prescriptions, save_races, load_races, delete_race, get_conn
)


def test_sleep_rules_and_adaptive_deload():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    base_m = {
        "date": "2026-05-10", "state_tag": "NORMAL", "hrv_z": 0.0, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_7d": 2.0, "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False, "pa_hr_valid_pct": 2.5, "sleep_hours": 4.2
    }
    ad_rest = evaluate_daily_adaptation(base_m, [base_m], "THRESHOLD", zones, cfg)
    assert ad_rest["status"] == "REST_OVERRIDE"

    base_m["sleep_hours"] = 5.1
    ad_down = evaluate_daily_adaptation(base_m, [base_m], "THRESHOLD", zones, cfg)
    assert ad_down["status"] == "DOWNGRADED"

    strained = [dict(base_m, hrv_z=-1.2, sleep_hours=7.0) for _ in range(5)]
    deload = compute_adaptive_deload_status(strained, cfg)
    assert deload["recommended"] is True
    assert deload["consecutive_strain_days"] == 5


def test_v14_additive_fatigue_scoring():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    base_m = {
        "date": "2026-06-01", "state_tag": "NORMAL", "hrv_z": 0.0, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_7d": 2.0, "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False, "pa_hr_valid_pct": 2.5, "sleep_hours": 7.5
    }

    m1 = dict(base_m, hrv_z=-1.3)
    ad1 = evaluate_daily_adaptation(m1, [m1], "THRESHOLD", zones, cfg)
    assert ad1["injury_risk"]["band"] == "ELEVATED"
    assert ad1["injury_risk"]["risk_pct"] >= ad1["injury_risk"]["caution_threshold_pct"]
    assert ad1["severity"] == 1
    assert ad1["status"] == "DOWNGRADED"

    m2 = dict(base_m, hrv_z=-1.3, rhr_z=1.6)
    ad2 = evaluate_daily_adaptation(m2, [m2], "THRESHOLD", zones, cfg)
    assert ad2["injury_risk"]["risk_pct"] > ad1["injury_risk"]["risk_pct"]
    assert ad2["severity"] == 2
    assert ad2["status"] == "REST_OVERRIDE"

    m3 = dict(base_m, hrv_z=-1.3, rhr_z=1.6, sleep_hours=5.0)
    ad3 = evaluate_daily_adaptation(m3, [m3], "THRESHOLD", zones, cfg)
    assert ad3["injury_risk"]["risk_pct"] > ad2["injury_risk"]["risk_pct"]
    assert ad3["severity"] == 2
    assert ad3["status"] == "REST_OVERRIDE"
    assert ad3["adapted_type"] == "REST"


def test_v14_progressive_return_to_run_gate():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    base = date(2026, 1, 1)

    well_short = []
    for i in range(15):
        tag = "ILLNESS" if 2 <= i <= 5 else "NORMAL"
        well_short.append(WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5, state_tag=tag))
    m_short = compute_daily_metrics(well_short, [], cfg)
    assert m_short[6]["rtr_gate_active"] is True
    assert m_short[6]["rtr_day"] == 1
    assert m_short[6]["rtr_total_days"] == 7
    assert m_short[6]["rtr_volume_cap_pct"] == 0.50

    ad_rtr1 = evaluate_daily_adaptation(m_short[6], m_short[0:7], "THRESHOLD", zones, cfg)
    assert ad_rtr1["status"] == "RETURN_TO_RUN_GATE"
    assert ad_rtr1["adapted_type"] == "EASY_AEROBIC"
    assert "20 min" in ad_rtr1["workout"]["summary"]

    ad_rtr5 = evaluate_daily_adaptation(m_short[10], m_short[4:11], "THRESHOLD", zones, cfg)
    assert "35 min" in ad_rtr5["workout"]["summary"]
    assert m_short[10]["rtr_day"] == 5
    assert m_short[10]["rtr_volume_cap_pct"] == 0.75
    assert m_short[13]["rtr_gate_active"] is False

    well_long = []
    for i in range(30):
        tag = "INJURY" if 2 <= i <= 11 else "NORMAL"
        well_long.append(WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5, state_tag=tag))
    m_long = compute_daily_metrics(well_long, [], cfg)
    assert m_long[12]["rtr_gate_active"] is True
    assert m_long[12]["rtr_total_days"] == 14
    assert m_long[12]["rtr_volume_cap_pct"] == 0.50
    assert m_long[20]["rtr_day"] == 9
    assert m_long[20]["rtr_volume_cap_pct"] == 0.75
    assert m_long[26]["rtr_gate_active"] is False


def test_v16_dynamic_ctl_race_phase_workout_scaling():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)

    lr_10k_base = build_structured_workout("LONG_RUN", zones, "HYBRID", current_ctl=30.0, target_race_distance_km=10.0, macrocycle_phase="General Base")
    lr_mar_peak = build_structured_workout("LONG_RUN", zones, "HYBRID", current_ctl=75.0, target_race_distance_km=42.2, macrocycle_phase="Peak / Specific")
    lr_mar_taper = build_structured_workout("LONG_RUN", zones, "HYBRID", current_ctl=75.0, target_race_distance_km=42.2, macrocycle_phase="Taper")
    assert 60 <= lr_10k_base["duration_min"] < lr_mar_peak["duration_min"] <= 180
    assert lr_mar_taper["duration_min"] < lr_mar_peak["duration_min"]
    assert "Z3 HR" in lr_mar_peak["intervals_icu_syntax"]

    thr_base = build_structured_workout("THRESHOLD", zones, "HYBRID", current_ctl=45.0, target_race_distance_km=42.2, macrocycle_phase="General Base")
    thr_peak = build_structured_workout("THRESHOLD", zones, "HYBRID", current_ctl=70.0, target_race_distance_km=42.2, macrocycle_phase="Peak / Specific")
    thr_taper = build_structured_workout("THRESHOLD", zones, "HR_ONLY", current_ctl=70.0, target_race_distance_km=42.2, macrocycle_phase="Taper")
    assert thr_base["duration_min"] < thr_peak["duration_min"]
    assert thr_taper["duration_min"] < thr_peak["duration_min"]
    assert "Z4 Pace" in thr_peak["intervals_icu_syntax"]
    assert "Z4 HR" in thr_taper["intervals_icu_syntax"]


def test_v17_weather_heat_adjustment_and_hr_fallback():
    cfg = EngineConfig(training_modality="HYBRID", heat_hr_fallback_threshold_c=45.0)
    zones = estimate_lthr_and_zones([], [], cfg)
    base_m = {
        "date": "2026-08-01", "state_tag": "NORMAL", "hrv_z": 0.0, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_7d": 2.0, "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False, "pa_hr_valid_pct": 2.5, "sleep_hours": 7.5, "ctl": 55.0
    }

    ad_warm = evaluate_daily_adaptation(
        base_m, [base_m], "THRESHOLD", zones, cfg,
        weather_info={"temp_c": 27.0, "dew_point_c": 15.0, "source": "test"}
    )
    assert ad_warm["weather_adjustment"]["pace_penalty_pct"] > 2.0
    assert "Heat +" in ad_warm["workout"]["summary"]

    ad_hot = evaluate_daily_adaptation(
        base_m, [base_m], "THRESHOLD", zones, cfg,
        weather_info={"temp_c": 30.0, "dew_point_c": 18.0, "source": "test"}
    )
    assert ad_hot["weather_adjustment"]["force_hr_fallback"] is True
    assert ad_hot["modality"] == "HR_ONLY"
    assert "Z4 HR" in ad_hot["workout"]["intervals_icu_syntax"]


def test_v40_auto_day_selects_overdue_long_or_threshold():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    cfg = EngineConfig(
        day_constraints={str(i): {"role": "AUTO", "max_duration_min": 150} for i in range(7)}
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 11, 22)
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.3, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 58.0, "ctl_ramp_7d": 1.5,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0,
    }

    # Case A: Long Run overdue (10d ago), Threshold done 3d ago -> AUTO picks LONG_RUN
    acts_long_due = [
        sanitize_activity(ActivityIn(
            activity_id="q1", activity_date=today - timedelta(days=3), sport_type="Run",
            name="Threshold 4x8m", duration_min=50.0, distance_km=10.5, avg_hr=168, is_interval_or_race=True,
            time_in_zones_min={"Z1": 10.0, "Z2": 24.0, "Z3": 4.0, "Z4": 12.0, "Z5": 0.0}
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="e1", activity_date=today - timedelta(days=2), sport_type="Run",
            name="Easy Run", duration_min=50.0, distance_km=9.0, avg_hr=142,
            time_in_zones_min={"Z1": 10.0, "Z2": 40.0, "Z3": 0.0, "Z4": 0.0, "Z5": 0.0}
        ), cfg),
    ]
    sv_a = compute_athlete_state_vector(today, [green_m], acts_long_due, zones, cfg)
    ad_a = select_optimal_workout(today, sv_a, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    assert ad_a["adapted_type"] in ("LONG_RUN", "RACE_PACE_LONG")
    assert "selection_rationale" in ad_a and "summary" in ad_a["selection_rationale"]

    # Case B: Long Run done 3d ago, no speedwork in 7d -> AUTO picks speedwork (THRESHOLD)
    acts_thr_due = [
        sanitize_activity(ActivityIn(
            activity_id="lr1", activity_date=today - timedelta(days=3), sport_type="Run",
            name="Long Aerobic Run", duration_min=100.0, distance_km=18.0, avg_hr=146,
            time_in_zones_min={"Z1": 10.0, "Z2": 85.0, "Z3": 5.0, "Z4": 0.0, "Z5": 0.0}
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="e2", activity_date=today - timedelta(days=2), sport_type="Run",
            name="Easy Run", duration_min=45.0, distance_km=8.0, avg_hr=140,
            time_in_zones_min={"Z1": 10.0, "Z2": 35.0, "Z3": 0.0, "Z4": 0.0, "Z5": 0.0}
        ), cfg),
    ]
    sv_b = compute_athlete_state_vector(today, [green_m], acts_thr_due, zones, cfg)
    ad_b = select_optimal_workout(today, sv_b, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    assert ad_b["adapted_type"] in ("THRESHOLD", "VO2MAX", "HILL_REPS")


def test_v40_pin_honored_when_ready_and_overridden_when_unsafe_or_within_48h():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    today = date(2026, 11, 24)  # Tuesday (weekday 1)
    cfg = EngineConfig(
        day_constraints={
            **{str(i): {"role": "AUTO", "max_duration_min": 75} for i in range(7)},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150},
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 55.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }

    # 1. Green + clear spacing -> PIN_SPEEDWORK honored
    sv_ok = compute_athlete_state_vector(today, [green_m], [], zones, cfg)
    ad_ok = select_optimal_workout(today, sv_ok, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    assert ad_ok["adapted_type"] in ("THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3")
    assert ad_ok["selection_rationale"]["pin_honored"] is True

    # 2. Hard run yesterday (within 48h) -> PIN_SPEEDWORK overridden cleanly to Easy/Strides
    yest_hard = [sanitize_activity(ActivityIn(
        activity_id="y_hard", activity_date=today - timedelta(days=1), sport_type="Run",
        name="Unplanned Threshold", duration_min=45.0, distance_km=9.5, avg_hr=170, is_interval_or_race=True
    ), cfg)]
    sv_48h = compute_athlete_state_vector(today, [green_m], yest_hard, zones, cfg)
    ad_48h = select_optimal_workout(today, sv_48h, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    assert ad_48h["adapted_type"] in ("EASY_AEROBIC", "EASY_STRIDES", "REST")
    assert ad_48h["selection_rationale"]["pin_honored"] is False
    assert "48h spacing" in (ad_48h["selection_rationale"]["pin_override_reason"] or "")

    # 3. Fatigued / Injured on PIN_LONG_RUN Saturday -> overridden to REST
    sat = date(2026, 11, 28)
    injured_m = dict(green_m, date=sat.isoformat(), state_tag="INJURY")
    sv_inj = compute_athlete_state_vector(sat, [injured_m], [], zones, cfg)
    ad_inj = select_optimal_workout(sat, sv_inj, injured_m, [injured_m], zones, cfg, macrocycle_phase="Build")
    assert ad_inj["adapted_type"] == "REST"
    assert ad_inj["selection_rationale"]["pin_honored"] is False


def test_v40_80_20_tid_polarization_guard():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    today = date(2026, 11, 22)
    cfg = EngineConfig(
        day_constraints={str(i): {"role": "AUTO", "max_duration_min": 75} for i in range(7)}
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 55.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }
    # 7-day history with 30% high-intensity (30m Z4/Z5 out of 100m total) and clear 48h spacing
    heavy_tid_acts = [
        sanitize_activity(ActivityIn(
            activity_id="t_hi1", activity_date=today - timedelta(days=5), sport_type="Run",
            name="VO2max", duration_min=50.0, distance_km=10.0, avg_hr=168, is_interval_or_race=True,
            time_in_zones_min={"Z1": 10.0, "Z2": 20.0, "Z3": 5.0, "Z4": 5.0, "Z5": 10.0}
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="t_hi2", activity_date=today - timedelta(days=3), sport_type="Run",
            name="Threshold", duration_min=50.0, distance_km=10.0, avg_hr=166, is_interval_or_race=True,
            time_in_zones_min={"Z1": 10.0, "Z2": 20.0, "Z3": 5.0, "Z4": 15.0, "Z5": 0.0}
        ), cfg),
    ]
    sv = compute_athlete_state_vector(today, [green_m], heavy_tid_acts, zones, cfg)
    assert sv["tid_7d"]["high_pct"] >= 25.0
    ad = select_optimal_workout(today, sv, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    assert ad["selection_rationale"]["tid_guard_active"] is True
    assert ad["adapted_type"] not in ("THRESHOLD", "VO2MAX", "HILL_REPS")


def test_v41_friday_auto_protects_saturday_pin_long_run():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    friday = date(2026, 11, 27)  # Friday (weekday 4) -> tomorrow is Saturday (weekday 5)
    cfg = EngineConfig(
        day_constraints={
            **{str(i): {"role": "AUTO", "max_duration_min": 75} for i in range(7)},
            "4": {"role": "AUTO", "max_duration_min": 90},          # Friday AUTO
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150}, # Saturday PIN_LONG_RUN
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    green_m = {
        "date": friday.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.3, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 58.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0,
    }
    # Even with overdue speedwork & long run, Friday AUTO must protect Saturday's PIN_LONG_RUN
    sv = compute_athlete_state_vector(friday, [green_m], [], zones, cfg)
    ad_fri = select_optimal_workout(friday, sv, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    assert ad_fri["adapted_type"] in ("EASY_AEROBIC", "EASY_STRIDES", "REST")

    # Confirm rolling 14-day schedule then honors Saturday's PIN_LONG_RUN cleanly
    sched = build_14day_schedule(
        today_adaptation=ad_fri, zones_info=zones, modality="HYBRID", current_ctl=58.0,
        target_race_distance_km=42.2, macrocycle_phase="Build", cfg=cfg,
        daily_metrics=[green_m], sanitized_activities=[], state_vector=sv, start_day=friday
    )
    assert sched[0]["weekday"] == "Fri" and sched[0]["workout_type"] in ("EASY_AEROBIC", "EASY_STRIDES", "REST")
    assert sched[1]["weekday"] == "Sat" and sched[1]["workout_type"] in ("LONG_RUN", "RACE_PACE_LONG")


def test_v41_strides_do_not_loop_consecutively():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    today = date(2026, 11, 22)
    cfg = EngineConfig(
        day_constraints={str(i): {"role": "PIN_EASY", "max_duration_min": 60} for i in range(7)}
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 55.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }
    # Strides completed yesterday (days_since_strides == 1) in both General Base and Taper
    yest_strides = [sanitize_activity(ActivityIn(
        activity_id="str_yest", activity_date=today - timedelta(days=1), sport_type="Run",
        name="Easy + 6x20s Strides", duration_min=45.0, distance_km=8.0, avg_hr=144
    ), cfg)]
    sv = compute_athlete_state_vector(today, [green_m], yest_strides, zones, cfg)
    assert sv["stimulus_recency"]["days_since_strides"] == 1

    for phase in ("General Base", "Taper"):
        ad = select_optimal_workout(today, sv, green_m, [green_m], zones, cfg, macrocycle_phase=phase)
        assert ad["adapted_type"] != "EASY_STRIDES"
        if phase == "Taper":
            assert ad["adapted_type"] == "EASY_AEROBIC"
        else:
            assert ad["adapted_type"] in ("EASY_AEROBIC", "MEDIUM_LONG_RUN")


def test_v42_daily_workouts_scale_with_week_target_km_and_ultra_caps():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    cfg = EngineConfig(
        day_constraints={str(i): {"role": "AUTO", "max_duration_min": 210} for i in range(7)}
    )
    zones = estimate_lthr_and_zones([], [], cfg)

    # 1. Easy & Threshold workouts scale proportionally with week_target_km
    easy_low = build_structured_workout("EASY_AEROBIC", zones, "HYBRID", current_ctl=55.0, target_race_distance_km=42.2, macrocycle_phase="Build", week_target_km=35.0, max_duration_cap_min=90)
    easy_high = build_structured_workout("EASY_AEROBIC", zones, "HYBRID", current_ctl=55.0, target_race_distance_km=42.2, macrocycle_phase="Build", week_target_km=80.0, max_duration_cap_min=90)
    assert easy_low["duration_min"] < easy_high["duration_min"]

    thr_low = build_structured_workout("THRESHOLD", zones, "HYBRID", current_ctl=55.0, target_race_distance_km=42.2, macrocycle_phase="Build", week_target_km=38.0, max_duration_cap_min=100)
    thr_high = build_structured_workout("THRESHOLD", zones, "HYBRID", current_ctl=55.0, target_race_distance_km=42.2, macrocycle_phase="Build", week_target_km=80.0, max_duration_cap_min=100)
    assert thr_low["duration_min"] < thr_high["duration_min"]

    # 2. Raised Long Run ceilings: Marathon up to 180 min, Ultra up to 210 min (respecting per-day cap)
    lr_mar = build_structured_workout("LONG_RUN", zones, "HYBRID", current_ctl=75.0, target_race_distance_km=42.2, macrocycle_phase="Peak / Specific", week_target_km=90.0, max_duration_cap_min=210)
    lr_ult = build_structured_workout("LONG_RUN", zones, "HYBRID", current_ctl=80.0, target_race_distance_km=50.0, macrocycle_phase="Peak / Specific", week_target_km=105.0, max_duration_cap_min=210)
    assert 155 <= lr_mar["duration_min"] <= 180
    assert 185 <= lr_ult["duration_min"] <= 210

    # Per-day max_duration_min cap still strictly constrains duration
    lr_capped = build_structured_workout("LONG_RUN", zones, "HYBRID", current_ctl=80.0, target_race_distance_km=50.0, macrocycle_phase="Peak / Specific", week_target_km=105.0, max_duration_cap_min=120)
    assert lr_capped["duration_min"] <= 120

    # 3. Ultra Peak back-to-back moderate aerobic follow-up (60-90 min) on day after Long Run
    sun = date(2026, 11, 29)
    green_m = {
        "date": sun.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 75.0, "ctl_ramp_7d": 1.5,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0,
    }
    sat_long = [sanitize_activity(ActivityIn(
        activity_id="u_lr", activity_date=sun - timedelta(days=1), sport_type="Run",
        name="Ultra Long Run", duration_min=180.0, distance_km=30.0, avg_hr=144
    ), cfg)]
    sv_b2b = compute_athlete_state_vector(sun, [green_m], sat_long, zones, cfg)
    ad_b2b = select_optimal_workout(
        sun, sv_b2b, green_m, [green_m], zones, cfg,
        target_race_distance_km=50.0, macrocycle_phase="Peak / Specific", week_target_km=90.0
    )
    assert ad_b2b["adapted_type"] == "EASY_AEROBIC"
    assert 60 <= ad_b2b["workout"]["duration_min"] <= 90
    assert "Back-to-Back" in ad_b2b["workout"]["title"]


def test_v44_weather_hourly_target_and_failure_cache():
    import json
    import urllib.request
    import backend.weather as wmod

    wmod.clear_weather_cache()
    calls = {"n": 0}

    class FakeResp:
        def __init__(self, data):
            self._b = json.dumps(data).encode("utf-8")
        def read(self):
            return self._b
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    orig_urlopen = urllib.request.urlopen
    try:
        # 1. Hourly forecast returns run-hour (17:00) temperature instead of pre-dawn 05:00
        def fake_ok(req, timeout=8):
            calls["n"] += 1
            return FakeResp({
                "hourly": {
                    "time": [f"2026-11-23T{h:02d}:00" for h in range(24)],
                    "temperature_2m": [12.0 if h != 17 else 27.5 for h in range(24)],
                    "dew_point_2m": [10.0 if h != 17 else 16.5 for h in range(24)],
                    "relative_humidity_2m": [60.0 for _ in range(24)],
                },
                "current": {"temperature_2m": 12.0, "dew_point_2m": 10.0, "relative_humidity_2m": 80.0},
            })

        urllib.request.urlopen = fake_ok
        w = wmod.fetch_open_meteo_weather(-33.96, 25.60, preferred_run_hour=17)
        assert w is not None and w["temp_c"] == 27.5 and w["dew_point_c"] == 16.5 and w["forecast_hour"] == 17

        # 2. Failure caching: network error cached for 300s (second call does NOT hit urlopen)
        calls["n"] = 0
        def fake_err(req, timeout=8):
            calls["n"] += 1
            raise OSError("Upstream down")

        urllib.request.urlopen = fake_err
        assert wmod.fetch_open_meteo_weather(10.0, 20.0, preferred_run_hour=6) is None
        assert calls["n"] == 1
        assert wmod.fetch_open_meteo_weather(10.0, 20.0, preferred_run_hour=6) is None
        assert calls["n"] == 1
    finally:
        urllib.request.urlopen = orig_urlopen
        wmod.clear_weather_cache()


def test_v45_intra_week_volume_reconciles_unplanned_run_and_no_double_taper():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 90},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 90},
            "2": {"role": "AUTO", "max_duration_min": 90},
            "3": {"role": "AUTO", "max_duration_min": 90},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "AUTO", "max_duration_min": 90},
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)

    # 1. Eliminate double-taper: with week_target_km=45.0, Taper does NOT multiply duration by 0.70 again vs Build
    easy_build = build_structured_workout("EASY_AEROBIC", zones, "HYBRID", current_ctl=55.0, macrocycle_phase="Build", week_target_km=45.0)
    easy_taper = build_structured_workout("EASY_AEROBIC", zones, "HYBRID", current_ctl=55.0, macrocycle_phase="Taper", week_target_km=45.0)
    assert easy_build["duration_min"] == easy_taper["duration_min"]

    # 2. Intra-week volume reconciliation: unplanned 48 km mid-week run on a 55 km target week trims Saturday Long Run
    sat = date(2026, 11, 28)  # Saturday (weekday 5, PIN_LONG_RUN)
    green_m = {
        "date": sat.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 60.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0,
    }
    # Normal week (only 25 km done Mon-Thu out of 55 km -> 30 km left for Sat+Sun)
    normal_acts = [
        sanitize_activity(ActivityIn(activity_id="n1", activity_date=sat - timedelta(days=5), sport_type="Run", duration_min=60.0, distance_km=12.0), cfg),
        sanitize_activity(ActivityIn(activity_id="n2", activity_date=sat - timedelta(days=3), sport_type="Run", duration_min=65.0, distance_km=13.0), cfg),
    ]
    # Unplanned huge week (49 km already done Mon-Thu out of 55 km -> only 6 km left!)
    unplanned_acts = [
        sanitize_activity(ActivityIn(activity_id="u1", activity_date=sat - timedelta(days=5), sport_type="Run", duration_min=110.0, distance_km=24.0), cfg),
        sanitize_activity(ActivityIn(activity_id="u2", activity_date=sat - timedelta(days=3), sport_type="Run", duration_min=120.0, distance_km=25.0), cfg),
    ]
    sv_norm = compute_athlete_state_vector(sat, [green_m], normal_acts, zones, cfg, week_target_km=55.0)
    sv_unpl = compute_athlete_state_vector(sat, [green_m], unplanned_acts, zones, cfg, week_target_km=55.0)
    ad_norm = select_optimal_workout(sat, sv_norm, green_m, [green_m], zones, cfg, macrocycle_phase="Build", week_target_km=55.0)
    ad_unpl = select_optimal_workout(sat, sv_unpl, green_m, [green_m], zones, cfg, macrocycle_phase="Build", week_target_km=55.0)

    assert sv_unpl["week_progress"]["completed_km"] == 49.0
    assert sv_unpl["week_progress"]["remaining_km"] == 6.0
    assert ad_unpl["workout"]["duration_min"] < ad_norm["workout"]["duration_min"]


def test_v45_subjective_soreness_and_feel_integrate_into_readiness():
    from backend.intervals_client import parse_intervals_wellness_row
    from backend.selector import _evaluate_readiness_level

    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)

    w = parse_intervals_wellness_row({
        "id": "2026-11-22", "hrv": 66.0, "restingHR": 48.0, "sleepSecs": 28800,
        "feel": 4, "soreness": 4, "fatigue": 3, "mood": 2, "sleepQuality": 2
    })
    assert w is not None and w.feel == 4 and w.soreness == 4 and w.fatigue == 3 and w.mood == 2 and w.sleep_quality == 2

    m_ok = {
        "date": "2026-11-22", "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_7d": 1.0, "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0,
        "soreness": 2, "fatigue": 2, "feel": 1,
    }
    m_sore = dict(m_ok, soreness=4)

    sev_ok, risk_ok, _ = _evaluate_readiness_level(m_ok, [m_ok], cfg)
    sev_sore, risk_sore, notes_sore = _evaluate_readiness_level(m_sore, [m_sore], cfg)
    assert sev_ok == 0 and risk_ok < 30.0
    assert sev_sore == 1 and risk_sore >= 30.0 and any("Subjective Wellness Distress" in n for n in notes_sore)

    ad_sore = evaluate_daily_adaptation(m_sore, [m_sore], "THRESHOLD", zones, cfg)
    assert ad_sore["status"] == "DOWNGRADED"
    assert ad_sore["injury_risk"]["band"] == "ELEVATED"


def test_v54_road_ultra_archetypes_smart_b2b_and_optin_fueling():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    cfg = EngineConfig(
        day_constraints={str(i): {"role": "AUTO", "max_duration_min": 210} for i in range(7)},
        enable_fueling_cues=False,
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    sun = date(2026, 11, 29)

    # 1. SUSTAINED_CLIMB & DOWNHILL_CONDITIONING & multi-block RACE_PACE_LONG build valid ICU syntax
    wo_climb = build_structured_workout(
        "SUSTAINED_CLIMB", zones, "HYBRID", current_ctl=65.0, target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific", week_target_km=95.0, max_duration_cap_min=120,
        target_vert_m=1500.0, course_profile="UPHILL"
    )
    wo_down = build_structured_workout(
        "DOWNHILL_CONDITIONING", zones, "HYBRID", current_ctl=65.0, target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific", week_target_km=95.0, max_duration_cap_min=90,
        course_profile="DOWNHILL"
    )
    wo_rpl = build_structured_workout(
        "RACE_PACE_LONG", zones, "HYBRID", current_ctl=70.0, target_race_distance_km=56.0,
        macrocycle_phase="Peak / Specific", week_target_km=90.0, max_duration_cap_min=210,
        enable_fueling_cues=False
    )
    assert "Sustained Climbs" in wo_climb["intervals_icu_syntax"]
    assert "Downhill Conditioning" in wo_down["intervals_icu_syntax"]
    assert "Race-Effort Blocks" in wo_rpl["intervals_icu_syntax"]
    # Opt-in fueling cues OFF by default -> never emitted unless explicitly enabled
    assert "Fueling Cue" not in wo_rpl["intervals_icu_syntax"]

    wo_rpl_fuel = build_structured_workout(
        "RACE_PACE_LONG", zones, "HYBRID", current_ctl=70.0, target_race_distance_km=56.0,
        macrocycle_phase="Peak / Specific", week_target_km=90.0, max_duration_cap_min=210,
        enable_fueling_cues=True
    )
    assert "Fueling Cue" in wo_rpl_fuel["intervals_icu_syntax"]

    # 2. Smart B2B_FATIGUE_RUN fires on Day 2 of Comrades 89K even with expected load-only caution (sys_acwr=1.38)
    #    as long as autonomic biometrics (HRV, RHR, sleep, soreness) are green
    sat_long = [sanitize_activity(ActivityIn(
        activity_id="com_lr", activity_date=sun - timedelta(days=1), sport_type="Run",
        name="Long Road Run", duration_min=190.0, distance_km=34.0, avg_hr=145
    ), cfg)]
    load_only_caution = {
        "date": sun.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.1, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.38, "mech_acwr": 1.20, "ctl": 75.0, "ctl_ramp_7d": 2.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.5, "sleep_hours": 8.0,
    }
    sv_b2b = compute_athlete_state_vector(sun, [load_only_caution], sat_long, zones, cfg)
    ad_b2b = select_optimal_workout(
        sun, sv_b2b, load_only_caution, [load_only_caution], zones, cfg,
        target_race_distance_km=89.0, macrocycle_phase="Peak / Specific", week_target_km=105.0,
        course_profile="DOWNHILL"
    )
    assert ad_b2b["adapted_type"] == "B2B_FATIGUE_RUN"
    assert 90 <= ad_b2b["workout"]["duration_min"] <= 150

    # 3. If HRV is suppressed (autonomic strain), B2B_FATIGUE_RUN is canceled cleanly to EASY_AEROBIC
    auton_strained = dict(load_only_caution, hrv_z=-1.5)
    sv_bad = compute_athlete_state_vector(sun, [auton_strained], sat_long, zones, cfg)
    ad_bad = select_optimal_workout(
        sun, sv_bad, auton_strained, [auton_strained], zones, cfg,
        target_race_distance_km=89.0, macrocycle_phase="Peak / Specific", week_target_km=105.0,
        course_profile="DOWNHILL"
    )
    assert ad_bad["adapted_type"] != "B2B_FATIGUE_RUN"

    # 4. Compliance scores new road-ultra archetypes without requiring carb tracking
    rx_b2b = PrescriptionRecord(day=sun, workout_type="B2B_FATIGUE_RUN", title="B2B 115m", target_duration_min=115.0, target_zone="Z2")
    act_b2b = sanitize_activity(ActivityIn(
        activity_id="b2b_done", activity_date=sun, sport_type="Run", duration_min=110.0, distance_km=19.0,
        time_in_zones_min={"Z1": 15.0, "Z2": 90.0, "Z3": 5.0, "Z4": 0.0, "Z5": 0.0}
    ), cfg)
    assert evaluate_workout_compliance(rx_b2b, [act_b2b], zones)["compliance_score"] == 100


def test_v541_clear_rtr_gate_early_persists_and_allows_future_gates():
    base = date(2026, 1, 1)
    # Illness days 2..5 -> automatic 7-day RTR gate on days 6..12
    # Second illness days 20..22 -> automatic 7-day RTR gate on days 23..29
    well = []
    for i in range(32):
        tag = "ILLNESS" if (2 <= i <= 5 or 20 <= i <= 22) else "NORMAL"
        well.append(WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5, state_tag=tag))

    # 1. Without early clear, day 8 is inside the first RTR gate
    cfg_default = EngineConfig()
    m_default = compute_daily_metrics(well, [], cfg_default)
    assert m_default[8]["rtr_gate_active"] is True

    # 2. Clear first RTR gate early on day 8 (base + 8 days)
    clear_day = (base + timedelta(days=8)).isoformat()
    cfg_cleared = EngineConfig(rtr_cleared_date=clear_day)
    # Verify persistence round-trip
    persisted = cfg_cleared.export_persisted()
    assert persisted["rtr_cleared_date"] == clear_day
    cfg_reloaded = EngineConfig()
    cfg_reloaded.apply_persisted(persisted)
    assert cfg_reloaded.rtr_cleared_date == clear_day

    m_cleared = compute_daily_metrics(well, [], cfg_reloaded)
    # Historical days before clear_date (days 6..7) preserve RTR history
    assert m_cleared[6]["rtr_gate_active"] is True
    assert m_cleared[7]["rtr_gate_active"] is True
    # Day 8 onward for the first gate is cleared cleanly
    assert m_cleared[8]["rtr_gate_active"] is False
    assert m_cleared[9]["rtr_gate_active"] is False
    assert m_cleared[10]["rtr_gate_active"] is False

    zones = estimate_lthr_and_zones([], well, cfg_reloaded)
    ad_day8 = evaluate_daily_adaptation(m_cleared[8], m_cleared[5:9], "THRESHOLD", zones, cfg_reloaded)
    assert ad_day8["status"] == "AS_PLANNED"
    assert ad_day8["adapted_type"] == "THRESHOLD"

    # 3. A subsequent new illness (days 20..22) still triggers a fresh RTR gate on days 23..29
    assert m_cleared[23]["rtr_gate_active"] is True
    assert m_cleared[23]["rtr_day"] == 1
    assert m_cleared[23]["rtr_total_days"] == 7


def test_v550_loss_acwr_vert_acwr_gates_b2b_spacing_and_downhill_recency():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    from backend.periodization import _advance_recency

    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "PIN_SPEEDWORK", "max_duration_min": 90},  # Mon pinned speedwork
            "1": {"role": "AUTO", "max_duration_min": 90},
            "2": {"role": "AUTO", "max_duration_min": 90},
            "3": {"role": "AUTO", "max_duration_min": 90},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 210},
            "6": {"role": "AUTO", "max_duration_min": 150},          # Sun before Mon PIN_SPEEDWORK
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)

    # 1. loss_acwr >= 1.35 blocks DOWNHILL_CONDITIONING; vert_acwr >= 1.45 blocks SUSTAINED_CLIMB & HILL_REPS
    wed = date(2026, 11, 25)
    m_loss = {
        "date": wed.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "loss_acwr": 1.40, "vert_acwr": 1.50, "ctl": 65.0,
        "ctl_ramp_7d": 1.0, "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0,
    }
    sv = compute_athlete_state_vector(wed, [m_loss], [], zones, cfg)
    ad = select_optimal_workout(
        wed, sv, m_loss, [m_loss], zones, cfg, target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific", course_profile="UNDULATING", target_vert_m=1500.0
    )
    eligible_types = {c["workout_type"] for c in ad["selection_rationale"]["score_breakdown"]}
    assert "DOWNHILL_CONDITIONING" not in eligible_types
    assert "SUSTAINED_CLIMB" not in eligible_types
    assert "HILL_REPS" not in eligible_types

    # 2. B2B_FATIGUE_RUN blocked on Sunday when Monday is PIN_SPEEDWORK
    sun = date(2026, 11, 29)
    sat_lr = [sanitize_activity(ActivityIn(
        activity_id="lr_sat", activity_date=sun - timedelta(days=1), sport_type="Run",
        name="Long Run", duration_min=180.0, distance_km=32.0, avg_hr=145.0
    ), cfg)]
    m_sun = dict(m_loss, date=sun.isoformat(), loss_acwr=1.0, vert_acwr=1.0)
    sv_sun = compute_athlete_state_vector(sun, [m_sun], sat_lr, zones, cfg)
    ad_sun = select_optimal_workout(
        sun, sv_sun, m_sun, [m_sun], zones, cfg, target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific", course_profile="DOWNHILL"
    )
    assert ad_sun["adapted_type"] != "B2B_FATIGUE_RUN"

    # 3. _advance_recency enforces 48h spacing after B2B_FATIGUE_RUN and DOWNHILL_CONDITIONING, and resets hills on SUSTAINED_CLIMB
    base_rec = {
        "days_since_long_run": 7, "days_since_high_intensity": 7, "days_since_threshold": 7,
        "days_since_vo2max": 7, "days_since_hills": 7, "days_since_tempo": 7,
        "days_since_strides": 7, "days_since_hard_or_long": 7, "days_since_rest": 3,
    }
    after_b2b = _advance_recency(base_rec, "B2B_FATIGUE_RUN")
    assert after_b2b["days_since_long_run"] == 1 and after_b2b["days_since_hard_or_long"] == 1
    after_dh = _advance_recency(base_rec, "DOWNHILL_CONDITIONING")
    assert after_dh["days_since_high_intensity"] == 1 and after_dh["days_since_hills"] == 1 and after_dh["days_since_hard_or_long"] == 1
    after_sc = _advance_recency(base_rec, "SUSTAINED_CLIMB")
    assert after_sc["days_since_hills"] == 1 and after_sc["days_since_high_intensity"] == 1


def test_v550_heat_syntax_pace_range_header_notes_and_multiblock_math():
    import re
    cfg = EngineConfig(training_modality="HYBRID", heat_hr_fallback_threshold_c=45.0)
    zones = estimate_lthr_and_zones([], [], cfg)
    base_m = {
        "date": "2026-11-24", "state_tag": "NORMAL", "hrv_z": 0.0, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_7d": 1.0, "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0, "ctl": 65.0
    }

    # 1. Warm weather below HR fallback (27C + 15C = 42C <= 45C) emits explicit heat-adjusted pace range in intervals_icu_syntax
    ad_warm = evaluate_daily_adaptation(
        base_m, [base_m], "THRESHOLD", zones, cfg,
        weather_info={"temp_c": 27.0, "dew_point_c": 15.0, "source": "test"}
    )
    syn_warm = ad_warm["workout"]["intervals_icu_syntax"]
    assert ad_warm["modality"] == "HYBRID"
    assert re.search(r"\d+:\d{2}-\d+:\d{2}/km Pace", syn_warm), f"Expected heat-adjusted pace range in syntax: {syn_warm}"
    assert "Z4 Pace" not in syn_warm

    # 2. Multi-block RACE_PACE_LONG duration equals exact step sum in intervals_icu_syntax, and zero `# ` lines remain
    wo_rpl = build_structured_workout(
        "RACE_PACE_LONG", zones, "HYBRID", current_ctl=75.0, target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific", week_target_km=100.0, max_duration_cap_min=210,
        target_vert_m=1500.0, target_race_terrain="ROAD", course_profile="UPHILL", enable_fueling_cues=True
    )
    syn = wo_rpl["intervals_icu_syntax"]
    assert not any(line.strip().startswith("#") for line in syn.splitlines()), f"Found # comment line in:\n{syn}"
    first_step_idx = syn.index("- ")
    assert "vert gain" in syn[:first_step_idx] and "Fueling Cue" in syn[:first_step_idx]

    # Parse steps & repeat multipliers from syntax and verify exact sum == duration_min
    parsed_total = 0
    mult = 1
    for line in syn.splitlines():
        s = line.strip()
        if not s:
            mult = 1
            continue
        m_rep = re.search(r"(\d+)x$", s)
        if m_rep and not s.startswith("-"):
            mult = int(m_rep.group(1))
            continue
        m_step = re.match(r"^-\s*(\d+)m\b", s)
        if m_step:
            parsed_total += mult * int(m_step.group(1))
    assert parsed_total == wo_rpl["duration_min"], f"Step sum {parsed_total} != duration_min {wo_rpl['duration_min']}\n{syn}"

    # 3. DOWNHILL_CONDITIONING also has zero `# ` lines and puts Eccentric Focus before first `- ` step
    wo_dh = build_structured_workout(
        "DOWNHILL_CONDITIONING", zones, "HYBRID", current_ctl=65.0, target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific", week_target_km=95.0, max_duration_cap_min=90, course_profile="DOWNHILL"
    )
    syn_dh = wo_dh["intervals_icu_syntax"]
    assert not any(line.strip().startswith("#") for line in syn_dh.splitlines())
    assert "Eccentric Focus" in syn_dh[:syn_dh.index("- ")]


def test_v565_pinned_long_run_not_hijacked_by_auto_weekdays():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    from backend.periodization import build_training_calendar

    # Saturday pinned PIN_LONG_RUN; Mon/Wed/Thu/Sun are AUTO with >= 60m caps
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 90},
            "1": {"role": "AUTO", "max_duration_min": 75},
            "2": {"role": "AUTO", "max_duration_min": 75},
            "3": {"role": "AUTO", "max_duration_min": 75},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "AUTO", "max_duration_min": 75},
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    mon = date(2026, 11, 23)  # Monday with overdue Long Run (30d since LR)
    green_m = {
        "date": mon.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 58.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }
    sv = compute_athlete_state_vector(mon, [green_m], [], zones, cfg)
    ad_mon = select_optimal_workout(mon, sv, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    assert ad_mon["adapted_type"] not in ("LONG_RUN", "RACE_PACE_LONG")

    # Across a 4-week calendar, every LONG_RUN / RACE_PACE_LONG must land strictly on Saturday (PIN_LONG_RUN)
    races = [RaceGoal(race_id="r_lr", name="Comrades", race_date=mon + timedelta(weeks=20), distance_km=89.0, priority="A")]
    plan = build_periodization_plan(races, horizon_weeks=24, current_weekly_km=55.0, today=mon)
    hist_metrics = [
        dict(green_m, date=(mon - timedelta(days=27 - k)).isoformat(), mechanical_load=45.0, ctl=58.0, atl=58.0)
        for k in range(28)
    ]
    cal = build_training_calendar(
        today_adaptation=ad_mon, zones_info=zones, modality="HYBRID", current_ctl=58.0,
        target_race_distance_km=89.0, macrocycle_phase=plan["active_phase"], cfg=cfg,
        daily_metrics=hist_metrics, sanitized_activities=[], state_vector=sv,
        start_day=mon, periodization=plan, races=races, weeks=4, past_weeks=0,
    )
    long_days = [
        d for wk in cal["weeks"] for d in wk["days"]
        if d["workout_type"] in ("LONG_RUN", "RACE_PACE_LONG")
    ]
    assert len(long_days) >= 3
    assert all(d["weekday"] == "Sat" for d in long_days), f"Long runs landed off Saturday: {[(d['weekday'], d['date'], d['workout_type']) for d in long_days]}"

    # When NO day is pinned PIN_LONG_RUN, AUTO days still select LONG_RUN normally when overdue
    cfg_unpinned = EngineConfig(day_constraints={str(i): {"role": "AUTO", "max_duration_min": 120} for i in range(7)})
    acts_recent_q = [sanitize_activity(ActivityIn(
        activity_id="rq1", activity_date=mon - timedelta(days=3), sport_type="Run",
        name="Threshold 4x8m", duration_min=50.0, distance_km=10.0, avg_hr=168, is_interval_or_race=True,
        time_in_zones_min={"Z1": 10.0, "Z2": 20.0, "Z3": 4.0, "Z4": 16.0, "Z5": 0.0}
    ), cfg_unpinned)]
    sv_u = compute_athlete_state_vector(mon, [green_m], acts_recent_q, zones, cfg_unpinned)
    ad_u = select_optimal_workout(mon, sv_u, green_m, [green_m], zones, cfg_unpinned, macrocycle_phase="Build")
    assert ad_u["adapted_type"] in ("LONG_RUN", "RACE_PACE_LONG")
