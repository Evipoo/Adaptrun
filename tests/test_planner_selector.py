import os
import re
import tempfile
from datetime import date, timedelta
from backend.config import EngineConfig
from backend.models import WellnessDay, BacktestRequest
from backend.sanitizer import detect_data_gaps
from backend.physiology import (
    compute_daily_metrics,
    estimate_lthr_and_zones,
    compute_adaptive_deload_status,
    estimate_threshold_pace_prefit,
)
from backend.planner import evaluate_daily_adaptation, build_structured_workout
from backend.periodization import predict_race_times
from backend.backtester import run_backtest
from backend.intervals_client import parse_activities_csv, parse_intervals_activity, _convert_gap_to_sec_km, IntervalsClient, _parse_zone_times
from backend.database import (
    init_db, seed_realistic_dataset, save_activities, load_activities, save_wellness, load_wellness,
    save_settings, load_settings, log_post_run_feedback, save_prescriptions,
    load_prescriptions, save_races, load_races, delete_race, get_conn
)
from backend.injury_risk import evaluate_injury_risk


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


def _readiness(metrics, recent, cfg):
    found = evaluate_injury_risk(metrics, recent, cfg)
    return found["severity"], found["risk_pct"], found["notes"]


def test_v45_subjective_soreness_and_feel_integrate_into_readiness():
    from backend.intervals_client import parse_intervals_wellness_row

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

    sev_ok, risk_ok, _ = _readiness(m_ok, [m_ok], cfg)
    sev_sore, risk_sore, notes_sore = _readiness(m_sore, [m_sore], cfg)
    assert sev_ok == 0 and risk_ok < 30.0
    assert sev_sore == 1 and risk_sore >= 30.0 and any("Subjective Wellness Distress" in n for n in notes_sore)

    ad_sore = evaluate_daily_adaptation(m_sore, [m_sore], "THRESHOLD", zones, cfg)
    assert ad_sore["status"] == "DOWNGRADED"
    assert ad_sore["injury_risk"]["band"] == "ELEVATED"
