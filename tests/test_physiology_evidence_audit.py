"""Comprehensive regression suite for the AdaptRun Physiology & Model Evidence Audit (Models 1-8)."""
from datetime import date, timedelta
import math
import statistics

import pytest

from backend.config import EngineConfig
from backend.gpx_pacing import _grade_pace_multiplier, compute_gpx_course_difficulty, parse_gpx_course
from backend.intervals_client import _is_wellness_flag_active, parse_intervals_activity, parse_intervals_wellness_row
from backend.models import ActivityIn, RaceGoal, WellnessDay
from backend.periodization import build_periodization_plan, predict_race_times, project_race_day_fitness_and_times
from backend.physiology import (
    _heat_adjust_ef,
    compute_adaptive_deload_status,
    compute_daily_metrics,
    compute_heat_acclimation,
    estimate_lthr_and_zones,
    fit_critical_speed_model,
)
from backend.planner import evaluate_daily_adaptation
from backend.sanitizer import sanitize_activity
from backend.selector import _evaluate_readiness_level
from backend.weather import classify_acsm_wbgt_band, compute_heat_adjustment, compute_wbgt_shade_c


def _run(day: date, km: float, dur: float, tss: float = 50.0, name: str = "Easy Run") -> ActivityIn:
    return ActivityIn(
        activity_id=f"{day.isoformat()}-{name}-{km}",
        activity_date=day,
        sport_type="Run",
        name=name,
        duration_min=dur,
        distance_km=km,
        avg_hr=145.0,
        avg_pace_sec_km=(dur * 60.0 / km) if km > 0 else None,
        gap_sec_km=(dur * 60.0 / km) if km > 0 else None,
        raw_tss=tss,
    )


def test_12_pre_workout_tsb_equals_prev_ctl_minus_prev_atl():
    cfg = EngineConfig()
    start = date(2026, 1, 1)
    well = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60.0, rhr=50.0) for i in range(20)]
    acts = []
    for i in range(19):
        acts.append(sanitize_activity(_run(start + timedelta(days=i), 10.0, 55.0, tss=55.0), cfg))
    # Huge spike on day 19 must affect day 19 CTL/ATL end-of-day, NOT day 19 pre-workout TSB
    acts.append(sanitize_activity(_run(start + timedelta(days=19), 30.0, 170.0, tss=220.0), cfg))
    rows = compute_daily_metrics(well, acts, cfg)
    prev_ctl = rows[18]["ctl"]
    prev_atl = rows[18]["atl"]
    assert rows[19]["tsb"] == pytest.approx(prev_ctl - prev_atl, abs=0.2)


def test_14_run_ctl_decouples_workout_scaling_from_multisport_tss():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    start = date(2026, 2, 1)
    well = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60.0, rhr=50.0, sleep_hours=8.0) for i in range(30)]
    acts = []
    for i in range(30):
        d = start + timedelta(days=i)
        acts.append(sanitize_activity(_run(d, 5.0, 30.0, tss=25.0), cfg))
        # Heavy cycling TSS inflates systemic CTL to ~85+, while run_ctl stays ~25
        acts.append(sanitize_activity(ActivityIn(
            activity_id=f"ride-{i}", activity_date=d, sport_type="Ride",
            name="Long Bike", duration_min=120.0, distance_km=60.0, raw_tss=100.0,
        ), cfg))
    rows = compute_daily_metrics(well, acts, cfg)
    last = rows[-1]
    assert last["ctl"] > 80.0
    assert last["run_ctl"] < 35.0
    ad = evaluate_daily_adaptation(last, rows[-3:], "THRESHOLD", zones, cfg, macrocycle_phase="Build")
    assert ad["workout"]["scaling"]["current_ctl"] == pytest.approx(last["run_ctl"], abs=0.2)


def test_15_race_day_simulator_has_zero_speculative_cs_gain():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 3, 2)
    race = RaceGoal(race_id="m", name="City Marathon", race_date=today + timedelta(weeks=12), distance_km=42.2, priority="A")
    hist = [{"date": (today - timedelta(days=60 - i)).isoformat(), "run_km": 7.0, "run_tss": 48.0, "ctl": 48.0, "atl": 46.0, "tsb": 2.0, "cross_train_tss": 0.0, "pa_hr_valid_pct": 3.5, "state_tag": "NORMAL"} for i in range(60)]
    plan = build_periodization_plan([race], horizon_weeks=16, daily_metrics=hist, today=today)
    proj = project_race_day_fitness_and_times(race, plan, hist, zones, cfg, today=today)
    assert proj is not None
    assert proj["cs_gain_cap_pct"] == 0.0
    assert proj["realistic_85"]["cs_gain_pct"] == 0.0
    assert proj["ceiling_100"]["cs_gain_pct"] == 0.0
    assert proj["realistic_85"]["projected_cs_pace_sec_km"] == pytest.approx(zones["cs_pace_sec_km"], abs=0.2)
    assert proj["ceiling_100"]["projected_cs_pace_sec_km"] == pytest.approx(zones["cs_pace_sec_km"], abs=0.2)


def test_21_intervals_wellness_scale_and_no_false_rtr_gate():
    assert _is_wellness_flag_active(None) is False
    assert _is_wellness_flag_active(False) is False
    assert _is_wellness_flag_active(True) is True
    assert _is_wellness_flag_active(1) is False
    assert _is_wellness_flag_active(2) is False
    assert _is_wellness_flag_active("1") is False
    assert _is_wellness_flag_active("niggle") is False
    assert _is_wellness_flag_active(3) is True
    assert _is_wellness_flag_active(4) is True

    w1 = parse_intervals_wellness_row({"id": "2026-07-01", "hrv": 60, "injury": 1, "sickness": 1})
    w2 = parse_intervals_wellness_row({"id": "2026-07-02", "hrv": 60, "injury": 2, "sickness": 2})
    w3 = parse_intervals_wellness_row({"id": "2026-07-03", "hrv": 60, "injury": 3})
    w4 = parse_intervals_wellness_row({"id": "2026-07-04", "hrv": 60, "sickness": 4})
    assert w1.state_tag == "NORMAL"
    assert w2.state_tag == "NORMAL" and "Niggle" in w2.notes and "Mild" in w2.notes
    assert w3.state_tag == "INJURY"
    assert w4.state_tag == "ILLNESS"

    # 10 days of injury=1 ("None") followed by NORMAL must never activate Return-to-Run Gate
    well = [parse_intervals_wellness_row({"id": (date(2026, 7, 1) + timedelta(days=i)).isoformat(), "hrv": 62.0, "rhr": 50.0, "injury": 1}) for i in range(15)]
    rows = compute_daily_metrics(well, [], EngineConfig())
    assert not any(r["rtr_gate_active"] for r in rows)


def test_22_23_hrv_ln_rmssd_cv_and_daily_sd_zscore():
    cfg = EngineConfig()
    start = date(2026, 1, 1)
    # Realistic athlete RMSSD alternating 55..70 ms (~10% raw CV, ~2.8% ln(RMSSD) CV)
    vals = [55.0, 68.0, 58.0, 66.0, 57.0, 69.0, 61.0] * 9
    well = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=vals[i], rhr=50.0, sleep_hours=7.5) for i in range(60)]
    rows = compute_daily_metrics(well, [], cfg)
    last = rows[-1]
    expected_ln = [math.log(x) for x in vals[53:60]]
    expected_cv = round((statistics.stdev(expected_ln) / statistics.mean(expected_ln)) * 100.0, 2)
    assert last["hrv_cv"] == pytest.approx(expected_cv, abs=0.05)
    assert last["hrv_cv"] < 6.0  # Raw CV was >9.5%, ln(RMSSD) CV is well below 6%


def test_24_systemic_acwr_never_triggers_red_override():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    m = {
        "date": "2026-09-24", "state_tag": "NORMAL",
        "hrv_z": 1.07, "hrv_cv": 2.5, "rhr_z": -1.53,
        "sleep_hours": 8.6, "sys_acwr": 1.85, "mech_acwr": 1.10,
        "ctl": 40.0, "ctl_ramp_7d": 3.0, "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False, "pa_hr_valid_pct": None,
    }
    sev, pts, _ = _evaluate_readiness_level(m, [m], cfg)
    assert sev == 1 and pts == 1
    ad = evaluate_daily_adaptation(m, [m], "THRESHOLD", zones, cfg)
    assert ad["status"] != "REST_OVERRIDE"
    assert ad["adapted_type"] == "EASY_AEROBIC"


def test_31_comeback_low_volume_exempt_and_frandsen_single_session_spike():
    cfg = EngineConfig()
    start = date(2026, 8, 1)
    well = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60.0, rhr=50.0) for i in range(45)]
    acts = []
    # 30 days of ~10 km/wk with max single run 8 km; then day 30 = 5.05 km comeback jog after 7d 0 km
    for i in range(14):
        if i % 3 == 0:
            acts.append(sanitize_activity(_run(start + timedelta(days=i), 5.0, 30.0), cfg))
    # Days 14..29 = 0 km; Day 30 = 5.05 km comeback jog (previously tripped vol_ramp_exceeded for 4 days!)
    acts.append(sanitize_activity(_run(start + timedelta(days=30), 5.05, 31.0), cfg))
    rows = compute_daily_metrics(well, acts, cfg)
    assert not any(r["vol_ramp_exceeded"] for r in rows[30:35])

    # Frandsen (2025) single-session spike: prior 30d max run = 12 km, today = 15 km (+25% > +15%, >= 10 km)
    well2 = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60.0, rhr=50.0) for i in range(35)]
    acts2 = [sanitize_activity(_run(start + timedelta(days=i), 12.0 if i % 4 == 0 else 6.0, 50.0), cfg) for i in range(30)]
    acts2.append(sanitize_activity(_run(start + timedelta(days=30), 15.0, 82.0), cfg))
    rows2 = compute_daily_metrics(well2, acts2, cfg)
    assert rows2[30]["long_run_spike_exceeded"] is True
    assert rows2[31]["long_run_spike_recent"] is True
    sev, pts, notes = _evaluate_readiness_level(rows2[31], rows2[29:32], cfg)
    assert pts >= 1 and any("long-run spike" in n for n in notes)


def test_32_adaptive_deload_ignores_acwr_and_sub_swc_noise():
    cfg = EngineConfig()
    # High ACWR + -0.45 HRV Z (inside SWC) must NOT trigger adaptive deload
    no_strain = [
        {"date": f"2026-06-{i + 1:02d}", "hrv_z": -0.45, "rhr_z": 0.6, "hrv_cv": 3.5, "sys_acwr": 1.48, "mech_acwr": 1.48, "sleep_hours": 7.5}
        for i in range(6)
    ]
    assert compute_adaptive_deload_status(no_strain, cfg)["recommended"] is False

    # 4 consecutive days breaching cfg.hrv_z_downgrade (-0.75) triggers deload
    real_strain = [
        {"date": f"2026-06-{i + 1:02d}", "hrv_z": -0.9, "rhr_z": 0.2, "hrv_cv": 3.5, "sys_acwr": 1.0, "mech_acwr": 1.0, "sleep_hours": 7.5}
        for i in range(4)
    ]
    assert compute_adaptive_deload_status(real_strain, cfg)["recommended"] is True


def test_33_macrocycle_honors_configured_ramp_pct():
    today = date(2026, 3, 2)
    race = RaceGoal(race_id="r", name="Marathon", race_date=today + timedelta(weeks=20), distance_km=42.2, priority="A")
    hist = [{"date": (today - timedelta(days=35 - i)).isoformat(), "run_km": 6.0, "run_tss": 40.0, "state_tag": "NORMAL"} for i in range(35)]
    plan_8 = build_periodization_plan([race], horizon_weeks=12, daily_metrics=hist, max_volume_ramp_pct=0.08, today=today)
    plan_14 = build_periodization_plan([race], horizon_weeks=12, daily_metrics=hist, max_volume_ramp_pct=0.14, today=today)
    assert plan_14["weeks"][2]["target_km"] > plan_8["weeks"][2]["target_km"]


def test_41_to_45_heat_wbgt_unshifted_hadley_and_interval_half_penalty():
    cfg = EngineConfig()
    # 4.1: Wrist average_temp ignored; missing weather stays None and _heat_adjust_ef leaves EF untouched
    act = parse_intervals_activity({
        "id": "w1", "start_date_local": "2026-07-04T07:00:00", "type": "Run",
        "name": "Winter Run", "moving_time": 2400, "distance": 8000, "average_temp": 25.0,
    })
    assert act is not None and act.temp_c is None and act.dew_point_c is None
    assert _heat_adjust_ef(1.50, None, None) == 1.50
    ha_none = compute_heat_acclimation([sanitize_activity(act, cfg)], ref_day=date(2026, 7, 5))
    assert ha_none["acclimation_pct"] == 0.0

    # 4.2 & 4.3: Unshifted Hadley at T+DP = 42.2 C (140 F) -> 3.0% unacclimated; 100% HA dampens by 45% -> 1.65%
    adj_0 = compute_heat_adjustment(26.2, 16.0, heat_acclimation_pct=0.0)
    adj_100 = compute_heat_adjustment(26.2, 16.0, heat_acclimation_pct=100.0)
    assert adj_0["raw_pace_penalty_pct"] == pytest.approx(3.0, abs=0.05)
    assert adj_100["pace_penalty_pct"] == pytest.approx(1.65, abs=0.05)
    assert compute_wbgt_shade_c(26.2, 16.0) == adj_0["wbgt_c"]
    assert classify_acsm_wbgt_band(17.5) == "GREEN"
    assert classify_acsm_wbgt_band(20.0) == "MODERATE"
    assert classify_acsm_wbgt_band(24.0) == "YELLOW"
    assert classify_acsm_wbgt_band(26.5) == "RED"
    assert classify_acsm_wbgt_band(29.0) == "BLACK"

    # 4.5: Interval workout (VO2MAX) gets 50% continuous Hadley heat penalty while TEMPO_Z3 gets 100%
    zones = estimate_lthr_and_zones([], [], cfg)
    green_m = {"date": "2026-02-01", "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 3.0, "rhr_z": 0.0, "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 50.0, "run_ctl": 50.0, "ctl_ramp_7d": 1.0, "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False, "sleep_hours": 8.0}
    w_info = {"temp_c": 26.2, "dew_point_c": 16.0, "source": "open-meteo"}
    ad_int = evaluate_daily_adaptation(green_m, [green_m], "VO2MAX", zones, cfg, weather_info=w_info)
    ad_tmp = evaluate_daily_adaptation(green_m, [green_m], "TEMPO_Z3", zones, cfg, weather_info=w_info)
    assert ad_int["workout"]["scaling"]["heat_pace_penalty_pct"] == pytest.approx(1.5, abs=0.05)
    assert ad_tmp["workout"]["scaling"]["heat_pace_penalty_pct"] == pytest.approx(3.0, abs=0.05)


def test_51_52_strength_config_toggles():
    cfg_off = EngineConfig(assume_generic_strength_is_lower_body=False, enable_heavy_strength_guard=False)
    sa = sanitize_activity(ActivityIn(
        activity_id="str1", activity_date=date(2026, 5, 1), sport_type="WeightTraining",
        name="Weight Training", duration_min=45.0,
    ), cfg_off)
    assert sa.is_lower_body_strength is False

    zones = estimate_lthr_and_zones([], [], cfg_off)
    m = {"date": "2026-05-02", "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 3.0, "rhr_z": 0.0, "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 50.0, "run_ctl": 50.0, "ctl_ramp_7d": 1.0, "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False, "heavy_strength_yesterday": True, "prev_strength_nm_load": 55.0, "sleep_hours": 8.0}
    ad = evaluate_daily_adaptation(m, [m], "THRESHOLD", zones, cfg_off)
    assert ad["heavy_strength_yesterday"] is False
    assert ad["adapted_type"] == "THRESHOLD"


def test_61_63_cs_consistent_90d_window_and_z4_boundary():
    ref = date(2026, 10, 1)
    # Construct exact hyperbolic athlete: CS = 3.5 m/s, D' = 200 m
    # 90d points span 3, 5, 8, 12, 20, 28 min (no left-edge compression and no mixing with slower 365d)
    pts_90 = [
        {"window_days": 90, "duration_sec": dur * 60.0, "distance_m": 3.5 * (dur * 60.0) + 200.0, "fetched_date": ref.isoformat()}
        for dur in (3.0, 5.0, 8.0, 12.0, 20.0, 28.0)
    ]
    pts_365_faster_left = [
        {"window_days": 365, "duration_sec": 160.0, "distance_m": 4.9 * 160.0, "fetched_date": ref.isoformat()},
    ]
    fit = fit_critical_speed_model([], reference_date=ref, pace_curve_points=pts_90 + pts_365_faster_left)
    assert fit["cs_model"] == "HYPERBOLIC_2P"
    assert fit["cs_speed_ms"] == pytest.approx(3.5, abs=0.02)
    assert fit["d_prime_m"] == pytest.approx(200.0, abs=10.0)

    # 6.3: Z4 fastest bound sits at 1.00 * CS pace (not 0.98 * CS)
    zones = estimate_lthr_and_zones([], [], EngineConfig(), pace_curve_points=pts_90)
    z4 = next(z for z in zones["zones"] if z["zone"] == "Z4")
    assert z4["pace_fast_sec"] == pytest.approx(zones["cs_pace_sec_km"], abs=0.2)


def test_71_to_73_minetti_uphill_smooth_downhill_and_no_stacked_extra():
    assert _grade_pace_multiplier(0.05) == pytest.approx(1.30, abs=0.02)
    assert _grade_pace_multiplier(0.10) == pytest.approx(1.66, abs=0.02)
    assert _grade_pace_multiplier(0.15) == pytest.approx(2.06, abs=0.03)
    assert _grade_pace_multiplier(0.20) == pytest.approx(2.50, abs=0.04)
    assert _grade_pace_multiplier(-0.04) == pytest.approx(0.96, abs=0.005)
    assert _grade_pace_multiplier(-0.08) == pytest.approx(0.92, abs=0.005)

    # Simple 2 km GPX climbing 200 m at 10%
    gpx = """<?xml version="1.0" encoding="UTF-8"?>
    <gpx version="1.1"><trk><trkseg>
      <trkpt lat="0.0000" lon="0.0"><ele>0</ele></trkpt>
      <trkpt lat="0.0090" lon="0.0"><ele>100</ele></trkpt>
      <trkpt lat="0.0180" lon="0.0"><ele>200</ele></trkpt>
    </trkseg></trk></gpx>"""
    parsed = parse_gpx_course(gpx)
    assert parsed["minetti_equiv_km"] > parsed["distance_km"]
    diff = compute_gpx_course_difficulty(parsed)
    assert diff["steep_climb_extra_km"] == 0.0
    assert diff["minetti_extra_km"] > 0.5


def test_81_vickers_vertosick_marathon_depends_on_weekly_km_not_ctl_or_pahr():
    p30 = predict_race_times(250.0, d_prime_m=180.0, ctl=30.0, median_pahr_90d=8.0, weekly_km_28d=30.0)
    p50 = predict_race_times(250.0, d_prime_m=180.0, ctl=30.0, median_pahr_90d=8.0, weekly_km_28d=50.0)
    p80 = predict_race_times(250.0, d_prime_m=180.0, ctl=30.0, median_pahr_90d=8.0, weekly_km_28d=80.0)
    p80_hi_ctl = predict_race_times(250.0, d_prime_m=180.0, ctl=95.0, median_pahr_90d=1.5, weekly_km_28d=80.0)

    # Higher weekly mileage -> strictly faster marathon
    assert p80[3]["pace_sec_km"] < p50[3]["pace_sec_km"] < p30[3]["pace_sec_km"]
    # Invariant to CTL and Pa:Hr once failed stacked terms are removed
    assert p80_hi_ctl[3]["pace_sec_km"] == p80[3]["pace_sec_km"]
    assert p80_hi_ctl[2]["pace_sec_km"] == p80[2]["pace_sec_km"]
