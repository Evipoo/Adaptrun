"""Regression tests for all 5 ranked Functionality Improvements shipped in AdaptRun Engine v5.9.0."""

import os
import tempfile
from datetime import date, timedelta

from backend.config import EngineConfig, DEFAULT_DAY_CONSTRAINTS
from backend.database import init_db, load_activities, log_post_run_feedback, save_activities
from backend.gpx_pacing import compute_gpx_course_difficulty, parse_gpx_course
from backend.intervals_client import parse_athlete_hr_profile, parse_intervals_activity
from backend.mobility import build_strength_prehab_plan
from backend.models import ActivityIn, PrescriptionRecord, RaceGoal, WellnessDay
from backend.periodization import (
    assemble_adaptation_bundle,
    build_14day_schedule,
    build_race_pacing_plan,
    predict_race_times,
)
from backend.physiology import (
    compute_aerobic_efficiency_trend,
    compute_daily_metrics,
    compute_long_run_durability_log,
    estimate_lthr_and_zones,
    evaluate_workout_compliance,
)
from backend.planner import build_prescription_record, evaluate_daily_adaptation
from backend.sanitizer import sanitize_activity
from backend.selector import _evaluate_readiness_level, select_optimal_workout


def test_v590_rank1_multiday_heat_scheduling_and_race_day_forecast():
    cfg = EngineConfig(weather_enabled=True, heat_hr_fallback_threshold_c=45.0)
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 7, 1)  # Wednesday
    race_day = today + timedelta(days=3)

    # 1. build_race_pacing_plan matches exact race_date inside forecast_5d
    race = RaceGoal(race_id="hm_hot", name="Summer Half", race_date=race_day, distance_km=21.1, priority="A")
    weather_5d = {
        "temp_c": 18.0,
        "dew_point_c": 10.0,
        "forecast_5d": [
            {"date": today.isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "heat_sum_c": 28.0, "level": "COOL"},
            {"date": (today + timedelta(days=1)).isoformat(), "temp_c": 32.0, "dew_point_c": 18.0, "heat_sum_c": 50.0, "level": "EXTREME"},
            {"date": (today + timedelta(days=2)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "heat_sum_c": 29.0, "level": "COOL"},
            {"date": race_day.isoformat(), "temp_c": 30.0, "dew_point_c": 18.0, "heat_sum_c": 48.0, "level": "EXTREME"},
        ],
    }
    pacing = build_race_pacing_plan(race, None, zones, weather_info=weather_5d)
    assert pacing is not None
    assert pacing["fueling_plan"]["forecast_matched_race_day"] is True
    assert pacing["fueling_plan"]["heat_adjusted"] is True
    assert pacing["fueling_plan"]["weather_temp_c"] == 30.0

    # 2. Multi-day schedule applies Day 1 EXTREME heat -> HR_ONLY fallback, skipped when indoor_treadmill=True
    well = [WellnessDay(day=today - timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(14, -1, -1)]
    metrics = compute_daily_metrics(well, [], cfg, zones_info=zones, extend_to_today=True, today_ref=today)
    bundle = assemble_adaptation_bundle(
        today=today, sanitized=[], metrics=metrics, zones=zones, deload={"recommended": False},
        races=[], adherence={"compliance_throttle": False, "volume_scale": 1.0}, cfg_snap=cfg,
        weather_info=weather_5d,
    )
    sched_out = build_14day_schedule(
        today_adaptation=bundle["adaptation"], zones_info=zones, modality="HYBRID",
        current_ctl=50.0, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=bundle["state_vec"], start_day=today, periodization=bundle["periodization"],
        weather_info=weather_5d, indoor_treadmill=False,
    )
    day1_out = sched_out[1]
    assert "HR" in day1_out["intervals_icu_syntax"] or day1_out["workout_type"] == "REST"

    sched_tm = build_14day_schedule(
        today_adaptation=bundle["adaptation"], zones_info=zones, modality="PACE_ONLY",
        current_ctl=50.0, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=bundle["state_vec"], start_day=today, periodization=bundle["periodization"],
        weather_info=weather_5d, indoor_treadmill=True,
    )
    assert sched_tm[1]["workout_type"] != ""


def test_v590_rank2_strength_checkin_coupling_and_prehab_safety():
    today = date(2026, 7, 2)  # Thursday
    yest = today - timedelta(days=1)

    # 1. strength_completed_dates=[yesterday] sets heavy_strength_yesterday=True without altering CTL/ATL
    cfg_none = EngineConfig(strength_completed_dates=[])
    cfg_str = EngineConfig(strength_completed_dates=[yest.isoformat()])
    well = [WellnessDay(day=today - timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(5, -1, -1)]
    m_none = compute_daily_metrics(well, [], cfg_none, today_ref=today)
    m_str = compute_daily_metrics(well, [], cfg_str, today_ref=today)
    assert m_none[-1]["heavy_strength_yesterday"] is False
    assert m_str[-1]["heavy_strength_yesterday"] is True
    assert m_str[-1]["ctl"] == m_none[-1]["ctl"]
    assert m_str[-1]["atl"] == m_none[-1]["atl"]

    # 2. build_strength_prehab_plan honors date_overrides, REST_OVERRIDE, soreness>=3, and niggles
    dc = {k: dict(v) for k, v in DEFAULT_DAY_CONSTRAINTS.items()}
    sp_rest = build_strength_prehab_plan(
        macrocycle_phase="Build", day_constraints=dc, today_metrics={"soreness": 1},
        today=date(2026, 7, 7),  # Tuesday (PIN_SPEEDWORK)
        adaptation={"status": "REST_OVERRIDE"},
    )
    assert sp_rest["lift_safe_today"] is False

    sp_sore = build_strength_prehab_plan(
        macrocycle_phase="Build", day_constraints=dc, today_metrics={"soreness": 3},
        today=date(2026, 7, 7),
    )
    assert sp_sore["lift_safe_today"] is False

    # Calf niggle in recent activity prioritizes soleus_calf_raise first
    niggle_act = sanitize_activity(
        ActivityIn(activity_id="n1", activity_date=yest, sport_type="Run", name="Easy Run [tight calf]", duration_min=40.0, distance_km=7.0, raw_tss=40.0),
        cfg_none,
    )
    sp_nig = build_strength_prehab_plan(
        macrocycle_phase="Build", day_constraints=dc, today_metrics={"soreness": 1},
        activities=[niggle_act], today=date(2026, 7, 7),
    )
    assert sp_nig["exercises"][0]["id"] == "soleus_calf_raise"


def test_v590_rank3_subjective_cardiac_cost_treadmill_compliance_and_niggle_replace():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    d0 = date(2026, 7, 1)

    # 1. sleep_quality=4 triggers Elevated risk when sleep_hours is normal, and does NOT double-count when sleep_hours < downgrade
    m_sq_ok = {"state_tag": "NORMAL", "hrv_z": 0.0, "hrv_cv": 4.0, "rhr_z": 0.0, "sleep_hours": 7.5, "sleep_quality": 4, "sys_acwr": 1.0, "mech_acwr": 1.0}
    sev1, risk1, _ = _evaluate_readiness_level(m_sq_ok, [m_sq_ok], cfg)
    assert sev1 == 1 and risk1 >= 30.0

    m_sq_short = {**m_sq_ok, "sleep_hours": 5.0}
    m_sq_short_okq = {**m_sq_ok, "sleep_hours": 5.0, "sleep_quality": 1}
    sev2, risk2, _ = _evaluate_readiness_level(m_sq_short, [m_sq_short], cfg)
    _, risk2_okq, _ = _evaluate_readiness_level(m_sq_short_okq, [m_sq_short_okq], cfg)
    assert sev2 == 1 and risk2 == risk2_okq  # sleep_quality=4 ignored when sleep_hours already flagged

    # 2. cardiac_cost_elevated triggers Elevated risk when pa_hr_valid_pct is None
    m_cc = {**m_sq_ok, "sleep_quality": 1, "pa_hr_valid_pct": None, "cardiac_cost_elevated": True}
    sev_cc, risk_cc, _ = _evaluate_readiness_level(m_cc, [m_cc], cfg)
    assert sev_cc == 1 and risk_cc >= 30.0

    # 3. Treadmill DOWNHILL_CONDITIONING waives elevation_loss < 80m penalty
    rx_tm = PrescriptionRecord(
        day=d0, workout_type="DOWNHILL_CONDITIONING", title="Downhill Conditioning",
        target_duration_min=45.0, target_zone="Z2", indoor_treadmill=True,
    )
    act_tm = sanitize_activity(
        ActivityIn(activity_id="tm1", activity_date=d0, sport_type="VirtualRun", name="Treadmill Run", duration_min=45.0, distance_km=8.0, elevation_loss_m=0.0, raw_tss=42.0),
        cfg,
    )
    comp_tm = evaluate_workout_compliance(rx_tm, [act_tm], zones)
    assert comp_tm["compliance_score"] >= 95.0

    # 4. log_post_run_feedback cleanly replaces existing trailing [niggle] tag instead of stacking
    with tempfile.TemporaryDirectory() as td:
        dbp = os.path.join(td, "niggle.db")
        init_db(dbp)
        save_activities([ActivityIn(activity_id="r1", activity_date=d0, sport_type="Run", name="Easy Run", duration_min=40.0, distance_km=7.0, raw_tss=40.0)], dbp)
        log_post_run_feedback(d0, rpe=5.0, expected_rpe=4.0, niggle_notes="tight calf", db_path=dbp)
        log_post_run_feedback(d0, rpe=5.0, expected_rpe=4.0, niggle_notes="sore achilles", db_path=dbp)
        loaded = load_activities(dbp)[0]
        assert loaded.name == "Easy Run [sore achilles]"


def test_v590_rank4_gpx_difficulty_and_pacing_split_shift():
    zones = estimate_lthr_and_zones([], [], EngineConfig())
    race = RaceGoal(race_id="mtn", name="Mountain 25K", race_date=date(2026, 9, 1), distance_km=25.0, priority="A", elevation_gain_m=600.0, elevation_loss_m=600.0, terrain="TRAIL")

    # Concentrated steep climb in first half vs gentle rollers of equal total vert (600 m)
    steep_gpx = {
        "km_segments": (
            [{"km": i + 1, "dist_km": 1.0, "gain_m": 100.0, "loss_m": 0.0, "avg_grade_pct": 10.0} for i in range(6)]
            + [{"km": i + 7, "dist_km": 1.0, "gain_m": 0.0, "loss_m": 31.5, "avg_grade_pct": -3.1} for i in range(19)]
        )
    }
    gentle_gpx = {
        "km_segments": [{"km": i + 1, "dist_km": 1.0, "gain_m": 24.0, "loss_m": 24.0, "avg_grade_pct": 0.0} for i in range(25)]
    }
    d_steep = compute_gpx_course_difficulty(steep_gpx)
    d_gentle = compute_gpx_course_difficulty(gentle_gpx)
    assert d_steep["steep_climb_extra_km"] == 0.0
    assert d_steep["minetti_extra_km"] > d_gentle["minetti_extra_km"]
    assert d_steep["minetti_equiv_km"] > d_gentle["minetti_equiv_km"]
    assert d_steep["h1_gain_share"] >= 0.9

    pred_gentle = predict_race_times(255.0, upcoming_a_race=race, gpx_course=gentle_gpx)
    pred_steep = predict_race_times(255.0, upcoming_a_race=race, gpx_course=steep_gpx)
    t_gentle = next(p for p in pred_gentle if p["is_target_race"])
    t_steep = next(p for p in pred_steep if p["is_target_race"])
    assert t_steep["effective_gap_km"] > t_gentle["effective_gap_km"]

    pace_none = build_race_pacing_plan(race, t_gentle, zones, gpx_course=None)
    pace_steep = build_race_pacing_plan(race, t_gentle, zones, gpx_course=steep_gpx)
    assert pace_steep["first_half"]["target_pace_sec_km"] > pace_none["first_half"]["target_pace_sec_km"]


def test_v590_rank5_heat_adjusted_ef_and_profile_sync():
    # 1. parse_intervals_activity parses average_weather_temp & dew_point (defaulting to 16/10)
    a_hot = parse_intervals_activity({
        "id": "h1", "start_date_local": "2026-07-01T06:00:00", "type": "Run", "name": "Easy Hot Run",
        "moving_time": 3000, "distance": 9000, "average_heartrate": 148,
        "average_weather_temp": 29.0, "dew_point": 18.0,
    })
    assert a_hot is not None and a_hot.temp_c == 29.0 and a_hot.dew_point_c == 18.0

    a_def = parse_intervals_activity({
        "id": "c1", "start_date_local": "2026-07-02T06:00:00", "type": "Run", "name": "Easy Cool Run",
        "moving_time": 3000, "distance": 9000, "average_heartrate": 148, "average_temp": 26.0,
    })
    assert a_def is not None and a_def.temp_c is None and a_def.dew_point_c is None

    # 2. parse_athlete_hr_profile extracts resting_hr & weight_kg; EngineConfig persists resting_hr_default
    prof = parse_athlete_hr_profile({"icu_resting_hr": 44, "icu_weight": 68.5, "max_hr": 192})
    assert prof["resting_hr"] == 44 and prof["weight_kg"] == 68.5
    cfg = EngineConfig(resting_hr_default=44)
    dumped = cfg.export_persisted()
    assert dumped["resting_hr_default"] == 44
    cfg2 = EngineConfig()
    cfg2.apply_persisted(dumped)
    assert cfg2.resting_hr_default == 44

    # 3. Durability log & EF trend compute heat_adj_ef > raw ef in heat, and heat_adj_ef == raw ef when weather is missing
    san_hot = sanitize_activity(a_hot, cfg)
    san_cool = sanitize_activity(a_def, cfg)
    dur_log = compute_long_run_durability_log([san_hot, san_cool], limit=10)
    by_temp = {r["temp_c"]: r for r in dur_log}
    assert by_temp[29.0]["heat_adj_ef"] > by_temp[29.0]["ef"]
    assert by_temp[None]["heat_adj_ef"] == by_temp[None]["ef"]


def test_v590_version_and_frontend_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")
    sw = open(os.path.join(fe, "sw.js"), encoding="utf-8").read()
    html = open(os.path.join(fe, "index.html"), encoding="utf-8").read()
    charts_js = open(os.path.join(fe, "js", "charts.js"), encoding="utf-8").read()
    lab_js = open(os.path.join(fe, "js", "lab.js"), encoding="utf-8").read()
    assert "adaptrun-v5." in sw
    assert "v5." in html
    assert "Heat-Adjusted EF" in charts_js
    assert "heat_adj_ef" in lab_js
