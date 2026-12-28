"""Comprehensive regression suite for the AdaptRun Physiology & Model Evidence Audit (Models 1-8)."""
from datetime import date, timedelta
import math
import os
import statistics
import tempfile

import pytest

from backend.config import EngineConfig
from backend.gpx_pacing import _grade_pace_multiplier, compute_gpx_course_difficulty, parse_gpx_course
from backend.intervals_client import _is_wellness_flag_active, parse_intervals_activity, parse_intervals_wellness_row
from backend.models import ActivityIn, WellnessDay
from backend.periodization import predict_race_times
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
from backend.weather import classify_acsm_wbgt_band, compute_heat_adjustment, compute_wbgt_shade_c
from backend.injury_risk import evaluate_injury_risk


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


def test_31_comeback_low_volume_exempt_and_frandsen_single_session_spike():
    from backend.injury_risk import evaluate_injury_risk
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
    risk = evaluate_injury_risk(rows2[31], rows2[29:32], cfg)
    assert risk["risk_pct"] > 15.0
    assert any(d["key"] == "single_session_spike" for d in risk["drivers"])


def test_32_adaptive_deload_ignores_acwr_and_sub_swc_noise():
    cfg = EngineConfig()
    # High ACWR + -0.45 HRV Z (inside SWC) must NOT trigger adaptive deload
    no_strain = [
        {"date": f"2026-06-{i + 1:02d}", "hrv_z": -0.45, "rhr_z": 0.6, "hrv_cv": 3.5, "sys_acwr": 1.48, "mech_acwr": 1.48, "sleep_hours": 7.5}
        for i in range(6)
    ]
    assert compute_adaptive_deload_status(no_strain, cfg)["recommended"] is False

    # 4 consecutive days with elevated probabilistic risk (HRV Z -1.2) triggers deload
    real_strain = [
        {"date": f"2026-06-{i + 1:02d}", "hrv_z": -1.2, "rhr_z": 0.2, "hrv_cv": 3.5, "sys_acwr": 1.0, "mech_acwr": 1.0, "sleep_hours": 7.5}
        for i in range(4)
    ]
    assert compute_adaptive_deload_status(real_strain, cfg)["recommended"] is True


def test_41_to_45_heat_wbgt_unshifted_hadley_and_interval_half_penalty():
    from backend.planner import build_prescription_record
    from backend.weather import compute_wbgt_outdoor_c, compute_wbgt_pace_penalty_pct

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

    # 4.2 & 4.3: Unified Ely/Mantzios piecewise-linear WBGT curve + 45% max HA dampening
    assert compute_wbgt_pace_penalty_pct(15.0) == pytest.approx(0.0)
    assert compute_wbgt_pace_penalty_pct(20.0) == pytest.approx(1.25)
    assert compute_wbgt_pace_penalty_pct(25.0) == pytest.approx(3.50)
    assert compute_wbgt_pace_penalty_pct(30.0) == pytest.approx(7.00)
    assert compute_wbgt_pace_penalty_pct(40.0) == pytest.approx(10.0)

    # T=26.2, DP=16.0 -> shade WBGT = 21.6 -> 1.25 + 1.6 * 0.45 = 1.97%; 100% HA -> 1.08%
    adj_0 = compute_heat_adjustment(26.2, 16.0, heat_acclimation_pct=0.0)
    adj_100 = compute_heat_adjustment(26.2, 16.0, heat_acclimation_pct=100.0)
    assert adj_0["wbgt_variant"] == "shade"
    assert adj_0["raw_pace_penalty_pct"] == pytest.approx(1.97, abs=0.05)
    assert adj_100["pace_penalty_pct"] == pytest.approx(1.97 * 0.55, abs=0.05)
    assert compute_wbgt_shade_c(26.2, 16.0) == adj_0["wbgt_c"]

    # Solar outdoor WBGT > shade WBGT and labels 'solar'; night/indoor falls back to 'shade'
    solar_adj = compute_heat_adjustment(26.2, 16.0, shortwave_radiation_wm2=800.0, wind_speed_ms=2.0)
    night_adj = compute_heat_adjustment(26.2, 16.0, shortwave_radiation_wm2=0.0, wind_speed_ms=2.0)
    indoor_adj = compute_heat_adjustment(26.2, 16.0, shortwave_radiation_wm2=800.0, wind_speed_ms=2.0, indoor=True)
    assert solar_adj["wbgt_variant"] == "solar"
    assert solar_adj["wbgt_c"] > adj_0["wbgt_c"]
    assert solar_adj["wbgt_c"] == compute_wbgt_outdoor_c(26.2, 16.0, 800.0, 2.0)
    assert night_adj["wbgt_variant"] == "shade" and night_adj["wbgt_c"] == adj_0["wbgt_c"]
    assert indoor_adj["wbgt_variant"] == "shade" and indoor_adj["wbgt_c"] == adj_0["wbgt_c"]

    # WBGT-only force_hr_fallback at default 22.3°C (no T+DP > threshold OR-rule)
    assert cfg.heat_hr_fallback_wbgt_c == 22.3
    assert compute_heat_adjustment(26.2, 16.0, hr_fallback_threshold_c=40.0)["force_hr_fallback"] is False
    assert compute_heat_adjustment(27.0, 17.0)["force_hr_fallback"] is True

    assert classify_acsm_wbgt_band(17.5) == "GREEN"
    assert classify_acsm_wbgt_band(20.0) == "MODERATE"
    assert classify_acsm_wbgt_band(24.0) == "YELLOW"
    assert classify_acsm_wbgt_band(26.5) == "RED"
    assert classify_acsm_wbgt_band(29.0) == "BLACK"

    # 4.5: Short intermittent bouts (<=5m w/ rec >=50%) get 0.5x; THRESHOLD (long reps) & TEMPO_Z3 get 1.0x
    zones = estimate_lthr_and_zones([], [], cfg)
    green_m = {"date": "2026-02-01", "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 3.0, "rhr_z": 0.0, "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 50.0, "run_ctl": 50.0, "ctl_ramp_7d": 1.0, "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False, "sleep_hours": 8.0}
    w_info = {"temp_c": 26.2, "dew_point_c": 16.0, "source": "open-meteo"}
    ad_vo2 = evaluate_daily_adaptation(green_m, [green_m], "VO2MAX", zones, cfg, weather_info=w_info)
    ad_hill = evaluate_daily_adaptation(green_m, [green_m], "HILL_REPS", zones, cfg, weather_info=w_info)
    ad_thr = evaluate_daily_adaptation(green_m, [green_m], "THRESHOLD", zones, cfg, weather_info=w_info, target_race_distance_km=42.2, macrocycle_phase="Peak")
    ad_tmp = evaluate_daily_adaptation(green_m, [green_m], "TEMPO_Z3", zones, cfg, weather_info=w_info)
    assert ad_vo2["workout"]["scaling"]["heat_pace_penalty_pct"] == pytest.approx(0.99, abs=0.05)
    assert ad_hill["workout"]["scaling"]["heat_pace_penalty_pct"] == pytest.approx(0.99, abs=0.05)
    assert ad_thr["workout"]["scaling"]["heat_pace_penalty_pct"] == pytest.approx(1.97, abs=0.05)
    assert ad_tmp["workout"]["scaling"]["heat_pace_penalty_pct"] == pytest.approx(1.97, abs=0.05)

    # PACE_ONLY applies full WBGT pace slowdown to Z2/Z3 zones (TEMPO_Z3, LONG_RUN, RACE_PACE_LONG)
    for wtype in ("TEMPO_Z3", "LONG_RUN", "RACE_PACE_LONG"):
        ad_po = evaluate_daily_adaptation(green_m, [green_m], wtype, zones, cfg, weather_info=w_info, modality_override="PACE_ONLY")
        assert ad_po["modality"] == "PACE_ONLY"
        assert ad_po["workout"]["scaling"]["heat_pace_penalty_pct"] == pytest.approx(1.97, abs=0.05)
        assert "Heat +2.0%" in ad_po["workout"]["summary"]
        rx = build_prescription_record(ad_po, zones)
        z_base = next(z for z in zones["zones"] if z["zone"] == rx.target_zone)["pace_slow_sec"]
        assert rx.target_pace_sec_km == pytest.approx(round(z_base * (1.0 + 1.97 / 100.0), 1), abs=0.2)

    # Heat HR fallback trigger text is strictly mathematically true (never prints false heat_sum > threshold)
    cfg_hr = EngineConfig(heat_hr_fallback_threshold_c=55.0, heat_hr_fallback_wbgt_c=22.3)
    ad_fb = evaluate_daily_adaptation(green_m, [green_m], "TEMPO_Z3", zones, cfg_hr, weather_info={"temp_c": 31.0, "dew_point_c": 21.8, "source": "open-meteo"})
    assert ad_fb["modality"] == "HR_ONLY"
    fb_trig = next(t for t in ad_fb["triggers"] if "HR_ONLY" in t)
    assert "52.8°C > 55.0°C" not in fb_trig
    assert "WBGT" in fb_trig and ">= 22.3°C" in fb_trig

    # Assessments/calibration tests are deferred to EASY_AEROBIC in heat (>=18.3°C WBGT)
    for assess_type in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS", "CALIBRATION_LTHR_30M"):
        ad_def = evaluate_daily_adaptation(green_m, [green_m], assess_type, zones, cfg, weather_info=w_info)
        assert ad_def["adapted_type"] == "EASY_AEROBIC"
        assert ad_def["status"] == "DOWNGRADED"
        assert any("deferred" in t.lower() for t in ad_def["triggers"])
        # Cool weather or indoor treadmill keeps assessment
        ad_in = evaluate_daily_adaptation(green_m, [green_m], assess_type, zones, cfg, weather_info=w_info, indoor_treadmill=True)
        assert ad_in["adapted_type"] == assess_type
        ad_cool = evaluate_daily_adaptation(green_m, [green_m], assess_type, zones, cfg, weather_info={"temp_c": 14.0, "dew_point_c": 8.0})
        assert ad_cool["adapted_type"] == assess_type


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

    zones = estimate_lthr_and_zones([], [], EngineConfig(), pace_curve_points=pts_90)
    z4 = next(z for z in zones["zones"] if z["zone"] == "Z4")
    expected_lt2_pace = round(1000.0 / (0.96 * zones["cs_speed_ms"]), 1)
    assert z4["pace_fast_sec"] == pytest.approx(expected_lt2_pace, abs=0.2)
    assert zones["pace_zones_source"] == "CS_MLSS_FALLBACK"
    assert [d["domain"] for d in zones["domains"]] == ["D1", "D2", "D3"]
    for i in range(4):
        assert zones["zones"][i + 1]["pace_slow_sec"] == zones["zones"][i]["pace_fast_sec"]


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

    # Exact Vickers & Vertosick (2016) Additional File 1 Model 1 check using Riegel exponent 1.07
    t_10k = (10000.0 - 180.0) / (1000.0 / 250.0)
    t_r107 = t_10k * ((42.195 / 10.0) ** 1.07)
    v_r107 = 42195.0 / t_r107
    v_vv_expected = 0.16018617 + 0.83076202 * v_r107 + 0.06423826 * ((50.0 / 1.609344) / 10.0)
    expected_m_pace = round((42195.0 / v_vv_expected) / 42.195, 1)
    assert p50[3]["pace_sec_km"] == pytest.approx(expected_m_pace, abs=0.1)


def test_365d_cs_fallback_no_mixed_decay_tilt_and_no_left_edge_bias():
    cfg = EngineConfig()
    ref = date(2026, 11, 1)
    # True athlete hyperbolic curve: CS = 3.6 m/s, D' = 200 m -> D(t) = 3.6*t + 200
    # Mix a <=90d short effort (age=20d) with a >90d long effort (age=200d) so 90d pool fails (only 1 point)
    # and 365d fallback must NOT tilt CS/D' with unequal 1.0 vs 0.967 decay weights.
    short_recent = sanitize_activity(ActivityIn(
        activity_id="s_recent", activity_date=ref - timedelta(days=20), sport_type="Run", name="4m Effort",
        duration_min=4.0, distance_km=(3.6 * 240.0 + 200.0) / 1000.0,
        gap_sec_km=240.0 / ((3.6 * 240.0 + 200.0) / 1000.0),
    ), cfg)
    long_old = sanitize_activity(ActivityIn(
        activity_id="l_old", activity_date=ref - timedelta(days=200), sport_type="Run", name="20m Effort",
        duration_min=20.0, distance_km=(3.6 * 1200.0 + 200.0) / 1000.0,
        gap_sec_km=1200.0 / ((3.6 * 1200.0 + 200.0) / 1000.0),
    ), cfg)
    fit_mixed = fit_critical_speed_model([short_recent, long_old], reference_date=ref)
    assert fit_mixed["cs_model"] == "HYPERBOLIC_2P"
    assert fit_mixed["cs_speed_ms"] == pytest.approx(3.6, abs=0.02)
    assert fit_mixed["d_prime_m"] == pytest.approx(200.0, abs=10.0)

    # Dense pace curve with left-edge points (2.6, 4.1, 6.6, 10.1, 15.1, 22.1m) AND midpoint points:
    # midpoint selection picks near band midpoints instead of collapsing to every band's left edge.
    dense_durs = [2.6, 3.25, 4.1, 5.25, 6.6, 8.25, 10.1, 12.5, 15.1, 18.5, 22.1, 28.5]
    pts_dense = [
        {"window_days": 90, "duration_sec": d * 60.0, "distance_m": 3.6 * (d * 60.0) + 200.0, "fetched_date": ref.isoformat()}
        for d in dense_durs
    ]
    fit_dense = fit_critical_speed_model([], reference_date=ref, pace_curve_points=pts_dense)
    assert fit_dense["cs_model"] == "HYPERBOLIC_2P"
    used_durs = [p["duration_min"] for p in fit_dense["cs_points_used"]]
    assert used_durs == [3.2, 5.2, 8.2, 12.5, 15.1, 18.5, 22.1]


def test_gap_stream_cs_concave_hull_and_empirical_two_anchor_contiguous_pace_zones():
    ref = date(2026, 11, 1)
    cfg = EngineConfig(max_hr_default=198, resting_hr_default=48, confirmed_lt1_bpm=150, confirmed_lt2_bpm=178)

    r_long = sanitize_activity(ActivityIn(
        activity_id="cs_30m", activity_date=ref - timedelta(days=5), sport_type="Run", name="30m TT",
        duration_min=30.0, distance_km=7.02, avg_hr=175.0, temp_c=12.0, dew_point_c=6.0,
    ), cfg)
    r_short = sanitize_activity(ActivityIn(
        activity_id="cs_4m", activity_date=ref - timedelta(days=10), sport_type="Run", name="4m TT",
        duration_min=10.0, distance_km=2.0, avg_hr=182.0, temp_c=12.0, dew_point_c=6.0,
    ), cfg)
    t_long = list(range(0, 1805, 5))
    t_short = list(range(0, 605, 5))
    streams = {
        "cs_30m": {"time": t_long, "heartrate": [175.0] * len(t_long), "velocity_smooth": [3.90] * len(t_long), "grade_smooth": [0.0] * len(t_long)},
        "cs_4m": {"time": t_short, "heartrate": [182.0] * len(t_short), "velocity_smooth": [4.55 if t < 240 else 2.5 for t in t_short], "grade_smooth": [0.0] * len(t_short)},
    }
    fit = fit_critical_speed_model([r_long, r_short], reference_date=ref, activity_streams=streams)
    assert fit["cs_model"] == "HYPERBOLIC_2P"
    assert fit["cs_speed_ms"] == pytest.approx(3.8, abs=0.03)
    assert fit["d_prime_m"] == pytest.approx(180.0, abs=12.0)

    noisy_pts = [
        {"window_days": 90, "duration_sec": 240.0, "distance_m": (3.8 + 180.0 / 240.0) * 240.0, "fetched_date": ref.isoformat()},
        {"window_days": 90, "duration_sec": 720.0, "distance_m": (3.8 + 180.0 / 720.0 + 0.08) * 720.0, "fetched_date": ref.isoformat()},
        {"window_days": 90, "duration_sec": 1800.0, "distance_m": (3.8 + 180.0 / 1800.0) * 1800.0, "fetched_date": ref.isoformat()},
    ]
    fit_noisy = fit_critical_speed_model([], reference_date=ref, pace_curve_points=noisy_pts)
    assert fit_noisy["cs_model"] == "HYPERBOLIC_2P"
    assert fit_noisy["se_passed"] is True
    assert fit_noisy["se_d_prime_pct"] > 15.0
    assert fit_noisy["d_prime_reliable"] is False

    r_single = sanitize_activity(ActivityIn(
        activity_id="single_20m", activity_date=ref - timedelta(days=5), sport_type="Run", name="20m Run",
        duration_min=20.0, distance_km=4.8, avg_hr=170.0, gap_sec_km=250.0,
    ), cfg)
    fit_fb = fit_critical_speed_model([r_single], reference_date=ref)
    assert fit_fb["cs_model"] == "FALLBACK_LONG_EFFORT"
    assert fit_fb["cs_speed_ms"] == pytest.approx(4.0 - 180.0 / 1200.0, abs=0.01)

    steady_acts = []
    for idx in range(2):
        aid = f"easy_{idx}"
        steady_acts.append(sanitize_activity(ActivityIn(
            activity_id=aid, activity_date=ref - timedelta(days=2 + idx * 3), sport_type="Run", name="Steady Easy",
            duration_min=50.0, distance_km=9.0, elevation_gain_m=40.0, avg_hr=149.0, temp_c=11.0, dew_point_c=5.0,
        ), cfg))
        t_ez = list(range(0, 3005, 5))
        streams[aid] = {
            "time": t_ez,
            "heartrate": [149.0] * len(t_ez),
            "velocity_smooth": [3.0] * len(t_ez),
            "grade_smooth": [0.0] * len(t_ez),
        }
    zones = estimate_lthr_and_zones([r_long, r_short] + steady_acts, [], cfg, activity_streams=streams, reference_date=ref)
    assert zones["pace_zones_source"] == "EMPIRICAL_TWO_ANCHOR"
    assert zones["lt2_pace_sec_km"] == round(1000.0 / (0.96 * zones["cs_speed_ms"]), 1)
    assert zones["lt1_pace_sec_km"] == pytest.approx(1000.0 / (3.0 + 0.028 * 1.0), abs=1.0)
    assert len(zones["domains"]) == 3
    for i in range(4):
        assert zones["zones"][i + 1]["pace_slow_sec"] == zones["zones"][i]["pace_fast_sec"]


def test_api_calibration_fields_and_csv_weather_backfill(monkeypatch):
    import asyncio
    import io
    from starlette.datastructures import UploadFile
    import backend.main as M
    import backend.engine_service as ES
    import backend.database as DB
    import backend.weather as W

    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "audit_api.db")
        orig_db = DB.DB_PATH
        orig_cfg_dump = M.cfg.export_persisted()
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)
            for fn_name in (
                "load_activities",
                "load_wellness",
                "load_races",
                "load_prescriptions",
                "load_pace_curve_points",
            ):
                orig_fn = getattr(DB, fn_name)
                monkeypatch.setattr(
                    ES,
                    fn_name,
                    lambda *a, _f=orig_fn, **kw: _f(*a, **kw) if (a or "db_path" in kw) else _f(db_path=test_db, **kw),
                )
            for fn_name in (
                "load_activities",
                "save_settings",
                "save_activities",
                "has_only_seed_data",
            ):
                orig_fn = getattr(DB, fn_name)
                monkeypatch.setattr(M, fn_name, lambda *a, _f=orig_fn, **kw: _f(*a, db_path=test_db, **kw))
            monkeypatch.setattr(M, "load_race_course", lambda rid: DB.load_race_course(rid, db_path=test_db))
            monkeypatch.setattr(M, "get_backup_status", lambda *a, **kw: {"status": "ok"})
            monkeypatch.setattr(M, "add_system_log", lambda *a, **kw: None)
            M._invalidate_state_cache()

            today = date.today()
            acts = [
                ActivityIn(
                    activity_id=f"seed-{i}",
                    activity_date=today - timedelta(days=35 - i),
                    sport_type="Run",
                    name="Steady Run",
                    duration_min=36.0,
                    distance_km=6.0,
                    avg_hr=145.0,
                    avg_pace_sec_km=360.0,
                    gap_sec_km=360.0,
                    raw_tss=40.0,
                )
                for i in range(35)
            ]
            well = [
                WellnessDay(day=today - timedelta(days=35 - i), hrv_rmssd=60.0, rhr=50.0, sleep_hours=7.5, state_tag="NORMAL")
                for i in range(36)
            ]
            DB.save_activities(acts, db_path=test_db)
            DB.save_wellness(well, db_path=test_db)

            # 1. /api/calibration persists active UI-exposed controls and hides pruned internal fields
            cal_resp = M.update_calibration(M.CalibrationRequest(
                tau1_fitness=45.0,
                tau2_fatigue=8.0,
                metabolic_chronic_floor=20.0,
                mechanical_chronic_floor=22.0,
                sleep_downgrade_hours=6.0,
                risk_tolerance="LOW",
                auto_schedule_assessments=False,
            ))["calibration"]
            assert cal_resp["tau1_fitness"] == pytest.approx(45.0)
            assert cal_resp["tau2_fatigue"] == pytest.approx(8.0)
            assert cal_resp["metabolic_chronic_floor"] == pytest.approx(20.0)
            assert cal_resp["mechanical_chronic_floor"] == pytest.approx(22.0)
            assert cal_resp["sleep_downgrade_hours"] == pytest.approx(6.0)
            assert cal_resp["risk_tolerance"] == "LOW"
            assert cal_resp["auto_schedule_assessments"] is False
            for pruned_key in (
                "ctl_scale_min",
                "ctl_scale_max",
                "ctl_factor_min",
                "ctl_factor_max",
                "vert_acwr_block",
                "loss_acwr_block",
                "strength_nm_threshold_multiplier",
                "enable_heavy_strength_guard",
                "assume_generic_strength_is_lower_body",
            ):
                assert pruned_key not in cal_resp

            dash = M.get_dashboard()
            assert "enable_heavy_strength_guard" not in dash["system"]
            assert "assume_generic_strength_is_lower_body" not in dash["system"]
            assert dash["calibration"]["tau1_fitness"] == pytest.approx(45.0)
            assert "ctl_scale_min" not in dash["calibration"]

            # 2. /api/import-activities-csv triggers ambient weather backfill when weather is enabled
            M.update_system_settings(M.SystemSettingsRequest(
                weather_enabled=True,
                weather_lat=-33.96,
                weather_lon=25.60,
                preferred_run_hour=6,
            ))

            backfill_calls = []
            def _fake_backfill(act_list, lat, lon, default_hour=6, lookback_days=90):
                backfill_calls.append((len(act_list), lat, lon, default_hour))
                for a in act_list:
                    a.temp_c = 24.5
                    a.dew_point_c = 15.0
                return len(act_list)

            monkeypatch.setattr(W, "backfill_activities_ambient_weather", _fake_backfill)
            csv_body = (
                "activity_id,activity_date,sport_type,name,duration_min,distance_km,avg_hr,avg_pace_sec_km,gap_sec_km,raw_tss\n"
                f"csv_wb_1,{(today - timedelta(days=2)).isoformat()},Run,Morning Run,45,8.0,145,337,335,45\n"
            )
            upload = UploadFile(filename="activities.csv", file=io.BytesIO(csv_body.encode("utf-8")))
            r_csv = asyncio.run(M.upload_activities_csv(upload))
            assert r_csv["status"] == "IMPORTED"
            assert len(backfill_calls) == 1
            saved_csv_act = next(
                a for a in DB.load_activities(db_path=test_db)
                if a.name == "Morning Run" and a.activity_id.startswith("csv_")
            )
            assert saved_csv_act.temp_c == pytest.approx(24.5)
            assert saved_csv_act.dew_point_c == pytest.approx(15.0)
        finally:
            DB.DB_PATH = orig_db
            M.cfg.apply_persisted(orig_cfg_dump)
            M._invalidate_state_cache()


def _readiness(metrics, recent, cfg):
    found = evaluate_injury_risk(metrics, recent, cfg)
    return found["severity"], found["risk_pct"], found["notes"]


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
    sev, risk_pct, _ = _readiness(m, [m], cfg)
    assert sev < 2 and risk_pct < 30.0
    ad = evaluate_daily_adaptation(m, [m], "THRESHOLD", zones, cfg)
    assert ad["status"] != "REST_OVERRIDE"
    assert ad["severity"] < 2
