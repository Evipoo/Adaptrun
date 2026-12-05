"""Regression tests for AdaptRun Engine v5.10.0:
1. Non-Destructive Wind & Rain Condition Advisories
2. Research-Backed Heat Acclimation Kinetics & Dynamic Pace Dampening
3. Interval Rep-Split Coaching Debrief & One-Shot Quality Load Modifier
"""

import io
import json
import os
from datetime import date, timedelta
from unittest.mock import patch

from backend.config import EngineConfig, normalize_next_quality_tss_modifier
from backend.database import _merge_feedback
from backend.intervals_client import parse_work_reps
from backend.models import ActivityIn, PrescriptionRecord, RaceGoal, WellnessDay
from backend.periodization import assemble_adaptation_bundle, build_14day_schedule, build_race_pacing_plan
from backend.physiology import (
    compute_daily_metrics,
    compute_heat_acclimation,
    compute_rep_split_debrief,
    estimate_lthr_and_zones,
    get_active_quality_tss_modifier,
)
from backend.planner import evaluate_daily_adaptation
from backend.sanitizer import sanitize_activity
from backend.scheduler import send_morning_digest_webhook
from backend.weather import (
    _WEATHER_CACHE,
    _WEATHER_LOCK,
    compute_heat_adjustment,
    evaluate_condition_advisory,
    fetch_open_meteo_weather,
)


def _green_today_and_recent(today: date):
    today_m = {
        "date": today.isoformat(),
        "state_tag": "NORMAL",
        "hrv_z": 0.4,
        "hrv_cv": 5.0,
        "rhr_z": -0.2,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "ctl": 52.0,
        "ctl_ramp_7d": 1.5,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False,
        "pa_hr_valid_pct": 1.5,
        "sleep_hours": 8.0,
    }
    recent = [dict(today_m, date=(today - timedelta(days=i)).isoformat()) for i in range(6, 0, -1)]
    return today_m, recent


def test_condition_advisory_thresholds():
    calm = evaluate_condition_advisory(precip_mm=0.0, precip_prob=10, wind_kph=12.0, wind_gust_kph=18.0, weather_code=1)
    assert calm["is_rainy"] is False
    assert calm["is_heavy_rain_or_storm"] is False
    assert calm["is_strong_wind"] is False
    assert calm["suggest_treadmill"] is False
    assert calm["suggest_wind_hr_cue"] is False

    light_rain = evaluate_condition_advisory(precip_mm=0.6, precip_prob=50, wind_kph=10.0)
    assert light_rain["is_rainy"] is True
    assert light_rain["is_heavy_rain_or_storm"] is False
    assert light_rain["suggest_treadmill"] is False

    prob_rain = evaluate_condition_advisory(precip_mm=0.2, precip_prob=65, wind_kph=10.0)
    assert prob_rain["is_rainy"] is True
    assert prob_rain["suggest_treadmill"] is False

    heavy_rain = evaluate_condition_advisory(precip_mm=2.8, precip_prob=70, wind_kph=15.0)
    assert heavy_rain["is_heavy_rain_or_storm"] is True
    assert heavy_rain["suggest_treadmill"] is True

    storm_code = evaluate_condition_advisory(precip_mm=0.4, precip_prob=40, wind_kph=20.0, weather_code=95)
    assert storm_code["is_heavy_rain_or_storm"] is True
    assert storm_code["suggest_treadmill"] is True

    windy = evaluate_condition_advisory(precip_mm=0.0, precip_prob=0, wind_kph=29.0, wind_gust_kph=35.0)
    assert windy["is_strong_wind"] is True
    assert windy["suggest_wind_hr_cue"] is True
    assert windy["suggest_treadmill"] is False

    gusty = evaluate_condition_advisory(precip_mm=0.0, precip_prob=0, wind_kph=22.0, wind_gust_kph=42.0)
    assert gusty["is_strong_wind"] is True
    assert gusty["suggest_wind_hr_cue"] is True


def test_weather_fetch_prefers_dry_slots_and_preserves_4tuple_cache():
    day0 = "2026-06-15"
    hours = []
    temps, dews, hums, precip, pprob, wind, gust, wmo = [], [], [], [], [], [], [], []
    # Build 24 hours: 05:00 is coolest AM (15C) but rainy; 06:00 is dry (16C); 07-10 warmer (17-20C)
    # 17:00 is coolest PM (19C) + rainy; 18:00 is dry (20C); other PM hours warmer (21-24C)
    for h in range(24):
        hours.append(f"{day0}T{h:02d}:00")
        if h == 5:
            t = 15.0
        elif h == 6:
            t = 16.0
        elif 7 <= h <= 10:
            t = 17.0 + (h - 7) * 0.5
        elif h == 17:
            t = 19.0
        elif h == 18:
            t = 20.0
        elif 15 <= h <= 21:
            t = 21.5 + abs(h - 18) * 0.5
        else:
            t = 18.0
        temps.append(t)
        dews.append(10.0)
        hums.append(65)
        is_wet = h in (5, 17)
        precip.append(1.4 if is_wet else 0.0)
        pprob.append(80 if is_wet else 10)
        wind.append(30.0 if h == 6 else 12.0)
        gust.append(44.0 if h == 6 else 18.0)
        wmo.append(61 if is_wet else 1)

    fake_payload = {
        "current": {
            "time": f"{day0}T06:00",
            "temperature_2m": 16.0,
            "dew_point_2m": 10.0,
            "relative_humidity_2m": 65,
            "precipitation": 0.0,
            "wind_speed_10m": 30.0,
            "wind_gusts_10m": 44.0,
            "weather_code": 1,
        },
        "hourly": {
            "time": hours,
            "temperature_2m": temps,
            "dew_point_2m": dews,
            "relative_humidity_2m": hums,
            "precipitation": precip,
            "precipitation_probability": pprob,
            "wind_speed_10m": wind,
            "wind_gusts_10m": gust,
            "weather_code": wmo,
        },
    }

    with _WEATHER_LOCK:
        _WEATHER_CACHE.clear()

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    with patch("backend.weather.urllib.request.urlopen", return_value=_FakeResp(json.dumps(fake_payload).encode("utf-8"))):
        res = fetch_open_meteo_weather(-33.91, 18.42, preferred_run_hour=6, hr_fallback_threshold_c=45.0)

    assert res is not None
    hw = res["heat_window"]
    # Dry slots ranked ahead of cooler wet slots
    assert hw["best_morning"]["hour"] == 6
    assert hw["best_evening"]["hour"] == 18
    assert res["condition_advisory"]["is_strong_wind"] is True
    # Cache key remains exact 4-tuple (lat_r, lon_r, run_hr, day_key)
    with _WEATHER_LOCK:
        assert len(_WEATHER_CACHE) == 1
        key = next(iter(_WEATHER_CACHE.keys()))
        assert isinstance(key, tuple) and len(key) == 4


def test_non_destructive_wind_and_rain_workout_and_webhook():
    cfg = EngineConfig(weather_enabled=True)
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 6, 15)
    today_m, recent = _green_today_and_recent(today)

    storm_weather = {
        "temp_c": 16.0,
        "dew_point_c": 12.0,
        "condition_advisory": evaluate_condition_advisory(precip_mm=3.5, precip_prob=90, wind_kph=32.0, wind_gust_kph=48.0, weather_code=95),
    }

    # Outdoor heavy rain / wind never downgrades planned THRESHOLD archetype
    ad_out = evaluate_daily_adaptation(
        today_m, recent, "THRESHOLD", zones, cfg,
        weather_info=storm_weather, indoor_treadmill=False,
    )
    assert ad_out["adapted_type"] == "THRESHOLD"
    assert ad_out["condition_advisory"]["suggest_treadmill"] is True
    assert ad_out["condition_advisory"]["suggest_wind_hr_cue"] is True
    trig_joined = " ".join(ad_out["triggers"])
    assert "Treadmill" in trig_joined or "Wind" in trig_joined

    # When athlete clicks Switch to Treadmill (indoor_treadmill=True), wet/wind advisory skips
    ad_tm = evaluate_daily_adaptation(
        today_m, recent, "THRESHOLD", zones, cfg,
        weather_info=storm_weather, indoor_treadmill=True,
    )
    assert ad_tm["adapted_type"] == "THRESHOLD"
    assert ad_tm["indoor_treadmill"] is True
    assert ad_tm["condition_advisory"] is None

    # Morning digest webhook includes wind/rain advisory note when present
    captured = {}

    class _FakeResp(io.BytesIO):
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=8):
        captured["text"] = req.data.decode("utf-8")
        return _FakeResp(b"{}")

    with patch("backend.scheduler.urllib.request.urlopen", side_effect=_fake_urlopen):
        wh_res = send_morning_digest_webhook(
            "https://example.invalid/webhook",
            ad_out,
            weather_info=storm_weather,
        )
    assert wh_res["status"] == "SENT"
    assert "Storm" in captured["text"] or "Wind" in captured["text"]


def test_heat_acclimation_kinetics_dampening_and_race_warning():
    cfg = EngineConfig(weather_enabled=True, heat_hr_fallback_threshold_c=45.0)
    today = date(2026, 6, 20)

    # Mix of qualifying outdoor warm/hot runs + excluded runs (cool, <30m, VirtualRun, treadmill name, rpe_)
    acts = []
    # 5 consecutive HOT 60m outdoor runs: days -8..-4 => +10.0/day = 50.0%
    # Days -3, -2, -1: 3-day grace => 0 decay (stays 50.0%); Day 0 (no run = 4th non-exposure day): -2.5 => 47.5%
    for off in range(8, 3, -1):
        d = today - timedelta(days=off)
        acts.append(
            sanitize_activity(
                ActivityIn(
                    activity_id=f"hot_{off}",
                    activity_date=d,
                    sport_type="Run",
                    name="Morning Heat Run",
                    duration_min=60.0,
                    distance_km=10.0,
                    temp_c=26.0,
                    dew_point_c=16.0,  # sum = 42.0 => HOT (heat_factor=1.0)
                ),
                cfg,
            )
        )
    # Non-qualifying runs on gap days: must NOT count as heat exposures
    acts.extend([
        sanitize_activity(ActivityIn(activity_id="short_hot", activity_date=today - timedelta(days=3), sport_type="Run", name="Short Hot", duration_min=25.0, distance_km=4.0, temp_c=30.0, dew_point_c=18.0), cfg),
        sanitize_activity(ActivityIn(activity_id="virt_hot", activity_date=today - timedelta(days=2), sport_type="VirtualRun", name="Zwift Hot", duration_min=60.0, distance_km=10.0, temp_c=30.0, dew_point_c=18.0), cfg),
        sanitize_activity(ActivityIn(activity_id="tm_hot", activity_date=today - timedelta(days=1), sport_type="Run", name="Treadmill Intervals", duration_min=50.0, distance_km=9.0, temp_c=30.0, dew_point_c=18.0), cfg),
        sanitize_activity(ActivityIn(activity_id="cool_run", activity_date=today, sport_type="Run", name="Cool Easy", duration_min=60.0, distance_km=10.0, temp_c=15.0, dew_point_c=9.0), cfg),
        sanitize_activity(ActivityIn(activity_id="rpe_manual", activity_date=today, sport_type="Run", name="Manual RPE", duration_min=60.0, distance_km=10.0, temp_c=30.0, dew_point_c=18.0), cfg),
    ])

    ha_grace = compute_heat_acclimation(acts, ref_day=today - timedelta(days=1))
    assert ha_grace["acclimation_pct"] == 50.0
    assert ha_grace["status"] == "PARTIAL"
    assert ha_grace["days_since_last_exposure"] == 3

    ha_decay = compute_heat_acclimation(acts, ref_day=today)
    assert ha_decay["acclimation_pct"] == 47.5
    assert ha_decay["status"] == "BUILDING"
    assert ha_decay["days_since_last_exposure"] == 4

    # 10 consecutive hot 60m runs -> reaches 100% ACCLIMATED
    full_acts = [
        sanitize_activity(
            ActivityIn(activity_id=f"f_{i}", activity_date=today - timedelta(days=i), sport_type="Run", name="Heat Camp", duration_min=60.0, distance_km=10.0, temp_c=27.0, dew_point_c=17.0),
            cfg,
        )
        for i in range(10)
    ]
    ha_full = compute_heat_acclimation(full_acts, ref_day=today)
    assert ha_full["acclimation_pct"] == 100.0
    assert ha_full["status"] == "ACCLIMATED"
    assert ha_full["pace_dampening_pct"] == 45.0

    # Pace penalty dampening up to 45% at 100% HA, while force_hr_fallback threshold remains unchanged
    unacc_adj = compute_heat_adjustment(27.0, 17.0, hr_fallback_threshold_c=45.0, heat_acclimation_pct=0.0)
    full_adj = compute_heat_adjustment(27.0, 17.0, hr_fallback_threshold_c=45.0, heat_acclimation_pct=100.0)
    assert full_adj["raw_pace_penalty_pct"] == unacc_adj["pace_penalty_pct"]
    assert full_adj["pace_penalty_pct"] == round(unacc_adj["raw_pace_penalty_pct"] * 0.55, 2)
    assert full_adj["acclimation_dampening_pct"] == 45.0

    extreme_full = compute_heat_adjustment(30.0, 18.0, hr_fallback_threshold_c=45.0, heat_acclimation_pct=100.0)
    assert extreme_full["force_hr_fallback"] is True

    # build_race_pacing_plan surfaces warning <=21d before warm race when HA < 50%, leaves fueling unchanged
    zones = estimate_lthr_and_zones([], [], cfg)
    race_soon = RaceGoal(race_id="r_hot", name="Coastal Half", race_date=today + timedelta(days=14), distance_km=21.1, priority="A")
    warm_wx = {"temp_c": 26.0, "dew_point_c": 16.0}
    plan_low_ha = build_race_pacing_plan(race_soon, None, zones, weather_info=warm_wx, heat_acclimation={"acclimation_pct": 35.0}, today=today)
    plan_high_ha = build_race_pacing_plan(race_soon, None, zones, weather_info=warm_wx, heat_acclimation={"acclimation_pct": 65.0}, today=today)
    assert plan_low_ha["heat_acclimation_warning"] is not None
    assert "35%" in plan_low_ha["heat_acclimation_warning"]
    assert plan_high_ha["heat_acclimation_warning"] is None
    assert plan_low_ha["fueling_plan"]["fluid_ml_per_hr"] == plan_high_ha["fueling_plan"]["fluid_ml_per_hr"]

    race_far = RaceGoal(race_id="r_far", name="Future Half", race_date=today + timedelta(days=30), distance_km=21.1, priority="A")
    plan_far = build_race_pacing_plan(race_far, None, zones, weather_info=warm_wx, heat_acclimation={"acclimation_pct": 10.0}, today=today)
    assert plan_far["heat_acclimation_warning"] is None


def test_parse_work_reps_and_debrief_verdicts_and_one_shot_modifier():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)

    raw_icu = {
        "icu_intervals": [
            {"type": "WARMUP", "moving_time": 600, "distance": 1800, "average_speed": 3.0, "average_heartrate": 135},
            {"type": "WORK", "moving_time": 240, "distance": 1000, "average_speed": 4.167, "gap": 4.167, "average_heartrate": 168},
            {"type": "RECOVERY", "moving_time": 120, "distance": 300, "average_speed": 2.5},
            {"type": "WORK", "moving_time": 240, "distance": 950, "average_speed": 3.958, "gap": 3.958, "average_heartrate": 173},
            {"type": "RECOVERY", "moving_time": 120, "distance": 300, "average_speed": 2.5},
            {"type": "WORK", "moving_time": 240, "distance": 900, "average_speed": 3.750, "gap": 3.750, "average_heartrate": 176},
        ]
    }
    reps = parse_work_reps(raw_icu, is_quality=True)
    assert reps is not None and len(reps) == 3
    assert reps[0]["rep"] == 1 and reps[0]["gap_sec_km"] == 240.0
    assert parse_work_reps(raw_icu, is_quality=False) is None

    def _act(work_reps):
        return sanitize_activity(
            ActivityIn(
                activity_id="q1",
                activity_date=date(2026, 6, 10),
                sport_type="Run",
                name="VO2max 3x4m",
                duration_min=45.0,
                distance_km=9.0,
                is_interval_or_race=True,
                work_reps=work_reps,
            ),
            cfg,
        )

    # 1. Severe overreach (>9% fade)
    severe = compute_rep_split_debrief(_act(reps))
    assert severe["verdict"] == "SEVERE_OVERREACH"
    assert severe["suggested_action"] == "ADJUST_QUALITY_TSS"
    assert severe["suggested_tss_scale"] == 0.75
    assert severe["suggested_pct_reduction"] == 25

    # 2. Moderate overreach (6%..9% fade)
    mod_reps = [
        {"rep": 1, "duration_sec": 240, "gap_sec_km": 240.0, "avg_hr": 168},
        {"rep": 2, "duration_sec": 240, "gap_sec_km": 250.0, "avg_hr": 172},
        {"rep": 3, "duration_sec": 240, "gap_sec_km": 257.0, "avg_hr": 175},  # +7.1%
    ]
    moderate = compute_rep_split_debrief(_act(mod_reps))
    assert moderate["verdict"] == "MODERATE_OVERREACH"
    assert moderate["suggested_tss_scale"] == 0.82
    assert moderate["suggested_pct_reduction"] == 18

    # 3. Mild fade (3.5%..6%)
    mild_reps = [
        {"rep": 1, "duration_sec": 240, "gap_sec_km": 240.0, "avg_hr": 168},
        {"rep": 2, "duration_sec": 240, "gap_sec_km": 250.0, "avg_hr": 172},  # +4.2%
    ]
    mild = compute_rep_split_debrief(_act(mild_reps))
    assert mild["verdict"] == "MILD_OVERREACH"
    assert mild["suggested_tss_scale"] == 0.90
    assert mild["suggested_pct_reduction"] == 10

    # 4. Negative split
    neg_reps = [
        {"rep": 1, "duration_sec": 240, "gap_sec_km": 250.0, "avg_hr": 165},
        {"rep": 2, "duration_sec": 240, "gap_sec_km": 242.0, "avg_hr": 171},
    ]
    neg = compute_rep_split_debrief(_act(neg_reps))
    assert neg["verdict"] == "NEGATIVE_SPLIT"
    assert neg["suggested_action"] is None

    # 5. Under-paced (>=4% slow + below zone HR)
    rx = PrescriptionRecord(
        day=date(2026, 6, 10),
        workout_type="VO2MAX",
        title="VO2",
        target_duration_min=45.0,
        target_pace_sec_km=240.0,
        target_zone="Z5",
    )
    z5_min = [z for z in zones["zones"] if z["zone"] == "Z5"][0]["hr_min"]
    slow_reps = [
        {"rep": 1, "duration_sec": 240, "gap_sec_km": 255.0, "avg_hr": int(z5_min - 12)},
        {"rep": 2, "duration_sec": 240, "gap_sec_km": 255.0, "avg_hr": int(z5_min - 10)},
    ]
    under = compute_rep_split_debrief(_act(slow_reps), prescription=rx, zones_info=zones)
    assert under["verdict"] == "UNDER_PACED"
    assert under["suggested_action"] == "REVIEW_CALIBRATION"

    # 6. Database _merge_feedback preserves work_reps across partial re-saves
    inc = ActivityIn(activity_id="q1", activity_date=date(2026, 6, 10), sport_type="Run", duration_min=45.0, distance_km=9.0, rpe=8)
    ext = ActivityIn(activity_id="q1", activity_date=date(2026, 6, 10), sport_type="Run", duration_min=45.0, distance_km=9.0, work_reps=reps)
    merged = _merge_feedback(inc, ext)
    assert merged.work_reps == reps
    assert merged.rpe == 8

    # 7. Active quality modifier expiry + one-shot scaling in planner & 14d schedule
    src_d = date(2026, 6, 10)
    today = date(2026, 6, 12)
    cfg_mod = EngineConfig(next_quality_tss_modifier={"scale": 0.75, "source_date": src_d.isoformat(), "reason": "Severe fade"})
    assert get_active_quality_tss_modifier(cfg_mod, today, activities=[_act(reps)], zones_info=zones)["scale"] == 0.75
    # Expired >10 days
    assert get_active_quality_tss_modifier(cfg_mod, src_d + timedelta(days=11), activities=[], zones_info=zones) is None
    # Consumed after a subsequent quality workout
    next_q = sanitize_activity(
        ActivityIn(activity_id="q2", activity_date=date(2026, 6, 11), sport_type="Run", name="Threshold 2x8m", duration_min=40.0, distance_km=8.0, is_interval_or_race=True),
        cfg_mod,
    )
    assert get_active_quality_tss_modifier(cfg_mod, today, activities=[_act(reps), next_q], zones_info=zones) is None

    # Planner keeps workout archetype intact and reduces main-set reps/duration when quality_tss_scale < 1.0
    today_m, recent = _green_today_and_recent(today)
    ad_full = evaluate_daily_adaptation(today_m, recent, "VO2MAX", zones, cfg, quality_tss_scale=1.0)
    ad_trim = evaluate_daily_adaptation(today_m, recent, "VO2MAX", zones, cfg, quality_tss_scale=0.75)
    assert ad_full["adapted_type"] == "VO2MAX"
    assert ad_trim["adapted_type"] == "VO2MAX"
    assert ad_trim["workout"]["duration_min"] < ad_full["workout"]["duration_min"]
    assert ad_trim["workout"]["quality_min"] < ad_full["workout"]["quality_min"]

    # 14-day schedule applies modifier to ONLY the first upcoming quality day, leaving later quality days unscaled
    well = [WellnessDay(day=today - timedelta(days=i), hrv_rmssd=68.0, rhr=47.0, sleep_hours=8.0) for i in range(14, -1, -1)]
    metrics = compute_daily_metrics(well, [], cfg_mod, zones_info=zones, extend_to_today=True, today_ref=today)
    bundle = assemble_adaptation_bundle(
        today=today, sanitized=[], metrics=metrics, zones=zones, deload={"recommended": False},
        races=[], adherence={"compliance_throttle": False, "volume_scale": 1.0}, cfg_snap=cfg_mod,
    )
    sched_trimmed = build_14day_schedule(
        today_adaptation=bundle["adaptation"], zones_info=zones, modality="HYBRID",
        current_ctl=50.0, cfg=cfg_mod, daily_metrics=metrics, sanitized_activities=[],
        state_vector=bundle["state_vec"], start_day=today, periodization=bundle["periodization"],
        quality_tss_scale=0.75,
    )
    sched_base = build_14day_schedule(
        today_adaptation=bundle["adaptation"], zones_info=zones, modality="HYBRID",
        current_ctl=50.0, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=bundle["state_vec"], start_day=today, periodization=bundle["periodization"],
        quality_tss_scale=1.0,
    )
    q_types = {"TEMPO_Z3", "THRESHOLD", "VO2MAX", "HILL_REPS", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING"}
    q_indices = [i for i, d in enumerate(sched_trimmed) if d["workout_type"] in q_types]
    assert len(q_indices) >= 2
    first_q, second_q = q_indices[0], q_indices[1]
    assert sched_trimmed[first_q]["duration_min"] < sched_base[first_q]["duration_min"]
    assert sched_trimmed[second_q]["duration_min"] == sched_base[second_q]["duration_min"]


def test_v5100_frontend_version_and_docs_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")
    html = open(os.path.join(fe, "index.html"), encoding="utf-8").read()
    sw = open(os.path.join(fe, "sw.js"), encoding="utf-8").read()
    css = open(os.path.join(fe, "styles.css"), encoding="utf-8").read()
    app_js = open(os.path.join(fe, "app.js"), encoding="utf-8").read()
    today_js = open(os.path.join(fe, "js", "today.js"), encoding="utf-8").read()
    readme = open(os.path.join(base_dir, "README.md"), encoding="utf-8").read()
    features = open(os.path.join(base_dir, "FEATURES.md"), encoding="utf-8").read()

    # The release version must be consistent everywhere; v5.10.0 stays documented in FEATURES.md.
    import re
    main_py = open(os.path.join(base_dir, "backend", "main.py"), encoding="utf-8").read()
    ver = re.search(r'version="([0-9.]+)"', main_py).group(1)
    assert f"v{ver}" in html
    assert f"adaptrun-v{ver}" in sw
    assert f"v{ver}" in css
    assert f"v{ver}" in readme
    assert f"v{ver}" in features
    assert "v5.10.0" in features
    for fn_name in ("enableTreadmillQuick", "applyQualityTssModifier", "clearQualityTssModifier", "switchTab"):
        assert f"export " in today_js if fn_name != "switchTab" else True
        assert fn_name in app_js

    glossary = open(os.path.join(base_dir, "GLOSSARY.md"), encoding="utf-8").read()
    for term in ("Heat Acclimation", "Condition Advisory", "Rep-Split Debrief", "Quality Load Adjustment"):
        assert term in glossary
    assert os.path.isfile(os.path.join(base_dir, "docs", "adr", "0001-heat-acclimation-kinetics-and-dampening.md"))
    assert os.path.isfile(os.path.join(base_dir, "docs", "adr", "0002-rep-split-debrief-opt-in-tss-modifier.md"))
