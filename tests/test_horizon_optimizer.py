import time
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.horizon_optimizer import compute_weather_penalty, solve_14day_horizon
from backend.models import RaceGoal, WellnessDay
from backend.periodization import build_periodization_plan, compute_athlete_state_vector
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.selector import LONG_TYPES, SPEEDWORK_TYPES


def _make_base_context(today: date, cfg: EngineConfig):
    zones = estimate_lthr_and_zones([], [], cfg)
    well = [
        WellnessDay(day=today - timedelta(days=i), hrv_rmssd=66.0, rhr=48.0, sleep_hours=7.8)
        for i in range(14, -1, -1)
    ]
    metrics = compute_daily_metrics(well, [], cfg, zones_info=zones, extend_to_today=True, today_ref=today)
    races = [
        RaceGoal(race_id="hm_1", name="Goal Half", race_date=today + timedelta(weeks=10), distance_km=21.1, priority="A")
    ]
    per = build_periodization_plan(races, horizon_weeks=16, daily_metrics=metrics, today=today)
    sv = compute_athlete_state_vector(
        today, metrics, [], zones, cfg,
        week_target_km=per.get("active_week_target_km"),
        target_race_distance_km=21.1,
        macrocycle_phase=per["active_phase"],
    )
    return zones, metrics, races, per, sv


def _weekly_constraints(sw_wd: int = 1, lr_wd: int = 5):
    """Mon=0..Sun=6: speedwork Tue, LR Sat, Mon unavailable, rest AUTO >=60m."""
    out = {}
    for wd in range(7):
        if wd == 0:
            out[str(wd)] = {"role": "UNAVAILABLE", "max_duration_min": 0}
        elif wd == sw_wd:
            out[str(wd)] = {"role": "PIN_SPEEDWORK", "max_duration_min": 75}
        elif wd == lr_wd:
            out[str(wd)] = {"role": "PIN_LONG_RUN", "max_duration_min": 120}
        else:
            out[str(wd)] = {"role": "AUTO", "max_duration_min": 90}
    return out


def test_heatwave_shifts_pinned_speedwork_and_long_run_to_cooler_auto_days():
    # Start on Tuesday (2026-07-07)
    today = date(2026, 7, 7)
    cfg = EngineConfig(
        day_constraints=_weekly_constraints(sw_wd=1, lr_wd=5),  # Tue SW, Sat LR
        weather_enabled=True,
    )
    zones, metrics, races, per, sv = _make_base_context(today, cfg)
    weather_7d = {
        "temp_c": 32.0,
        "dew_point_c": 23.0,
        "forecast_7d": [
            {"date": (today + timedelta(days=0)).isoformat(), "temp_c": 32.0, "dew_point_c": 23.0, "wbgt_c": 28.8, "wbgt_band": "BLACK", "level": "BLACK"},
            {"date": (today + timedelta(days=1)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "wbgt_c": 16.0, "wbgt_band": "GREEN", "level": "GREEN"},
            {"date": (today + timedelta(days=2)).isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "wbgt_c": 15.5, "wbgt_band": "GREEN", "level": "GREEN"},
            {"date": (today + timedelta(days=3)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "wbgt_c": 16.0, "wbgt_band": "GREEN", "level": "GREEN"},
            {"date": (today + timedelta(days=4)).isoformat(), "temp_c": 32.0, "dew_point_c": 23.0, "wbgt_c": 28.6, "wbgt_band": "BLACK", "level": "BLACK"},  # Sat pinned LR
            {"date": (today + timedelta(days=5)).isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "wbgt_c": 15.2, "wbgt_band": "GREEN", "level": "GREEN"},  # Sun AUTO >=60m
            {"date": (today + timedelta(days=6)).isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "wbgt_c": 15.2, "wbgt_band": "GREEN", "level": "GREEN"},
        ],
    }

    res = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races, weather_info=weather_7d, indoor_treadmill=False,
    )
    days = res["days"]
    # Tue (offset 0, BLACK WBGT) should NOT run speedwork
    assert days[0]["workout_type"] not in SPEEDWORK_TYPES
    # Sat (offset 4, BLACK WBGT) should shift Long Run away to a cooler day in the same week
    wk1 = [d for d in days[:6]]  # Tue..Sun
    lr_days_wk1 = [d for d in wk1 if d["workout_type"] in LONG_TYPES]
    assert len(lr_days_wk1) <= 1
    assert days[4]["workout_type"] not in LONG_TYPES
    if lr_days_wk1:
        assert lr_days_wk1[0]["date"] != days[4]["date"]
    assert res["summary_7d"]["horizon_shifted"] is True
    assert "Rescheduled" in (res["summary_7d"]["shift_reason"] or "")


def test_normal_weather_anchors_pins_and_indoor_treadmill_ignores_heat():
    today = date(2026, 7, 7)  # Tue
    cfg = EngineConfig(day_constraints=_weekly_constraints(sw_wd=1, lr_wd=5), weather_enabled=True)
    zones, metrics, races, per, sv = _make_base_context(today, cfg)
    mild = {
        "forecast_7d": [
            {"date": (today + timedelta(days=i)).isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "wbgt_c": 15.5, "wbgt_band": "GREEN", "level": "GREEN"}
            for i in range(7)
        ]
    }
    res_mild = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races, weather_info=mild, indoor_treadmill=False,
    )
    assert res_mild["days"][0]["workout_type"] in SPEEDWORK_TYPES
    assert res_mild["days"][4]["workout_type"] in LONG_TYPES
    assert res_mild["summary_7d"]["horizon_shifted"] is False

    # Indoor treadmill zeroes weather penalty even under BLACK WBGT + storm
    brutal = {
        "forecast_7d": [
            {"date": (today + timedelta(days=i)).isoformat(), "temp_c": 35.0, "dew_point_c": 24.0, "wbgt_c": 31.0, "wbgt_band": "BLACK", "level": "BLACK", "is_heavy_rain_or_storm": True}
            for i in range(7)
        ]
    }
    assert compute_weather_penalty(brutal["forecast_7d"][0], "THRESHOLD", indoor_treadmill=True) == 0.0
    res_tm = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races, weather_info=brutal, indoor_treadmill=True,
    )
    assert res_tm["days"][0]["workout_type"] in SPEEDWORK_TYPES
    assert res_tm["days"][4]["workout_type"] in LONG_TYPES


def test_cross_window_boundary_and_risk_tolerance_and_latency():
    today = date(2026, 7, 7)  # Tue -> Day 7 is Tue next week
    cfg = EngineConfig(
        day_constraints=_weekly_constraints(sw_wd=1, lr_wd=5),
        risk_tolerance="VERY_LOW",
    )
    zones, metrics, races, per, sv = _make_base_context(today, cfg)
    t0 = time.perf_counter()
    res_low = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races, weather_info=None,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(res_low["days"]) == 14
    assert elapsed_ms < 150.0, f"Chained 14d solve took {elapsed_ms:.1f}ms (budget <150ms)"

    # Day 6 -> Day 7 boundary must not schedule back-to-back hard/long sessions
    d6_wt = res_low["days"][6]["workout_type"]
    d7_wt = res_low["days"][7]["workout_type"]
    assert not (d6_wt in (SPEEDWORK_TYPES | LONG_TYPES) and d7_wt in (SPEEDWORK_TYPES | LONG_TYPES))

    # Locked Day 0 manual override stays fixed while Days 1..6 plan around it
    res_ov = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races, planned_override="THRESHOLD",
    )
    assert res_ov["days"][0]["workout_type"] == "THRESHOLD"
    # 48h spacing after Day 0 THRESHOLD blocks hard/long on Day 1
    assert res_ov["days"][1]["workout_type"] not in (SPEEDWORK_TYPES | LONG_TYPES)


def test_storm_shift_risk_tolerance_and_locked_race_day():
    today = date(2026, 7, 7)  # Tue
    cfg = EngineConfig(day_constraints=_weekly_constraints(sw_wd=1, lr_wd=5), weather_enabled=True)
    zones, metrics, races, per, sv = _make_base_context(today, cfg)
    storm_sat = {
        "forecast_7d": [
            {
                "date": (today + timedelta(days=i)).isoformat(),
                "temp_c": 19.0,
                "dew_point_c": 12.0,
                "wbgt_c": 16.5,
                "wbgt_band": "GREEN",
                "level": "GREEN",
                "is_heavy_rain_or_storm": (i == 4),  # Sat storm
                "precip_mm": 12.0 if i == 4 else 0.0,
                "precip_prob": 95.0 if i == 4 else 5.0,
            }
            for i in range(7)
        ]
    }
    res_storm = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races, weather_info=storm_sat, indoor_treadmill=False,
    )
    assert res_storm["days"][4]["workout_type"] not in LONG_TYPES
    assert sum(1 for d in res_storm["days"][:6] if d["workout_type"] in LONG_TYPES) <= 1
    assert res_storm["summary_7d"]["horizon_shifted"] is True

    # Elevated load strain: VERY_LOW vs HIGH tolerance should yield equal or fewer hard/long days under VERY_LOW
    stressed_m = list(metrics)
    stressed_m[-1] = {
        **stressed_m[-1],
        "single_session_spike_ratio": 1.6,
        "recent_spike_ratio": 1.6,
        "foster_monotony_7d": 2.4,
        "high_intensity_share_7d": 0.30,
        "consecutive_hard_days": 2,
        "vol_ramp_2w_ratio": 1.45,
        "sys_acwr": 1.38,
        "mech_acwr": 1.35,
    }
    cfg_vlow = EngineConfig(day_constraints=_weekly_constraints(sw_wd=1, lr_wd=5), risk_tolerance="VERY_LOW")
    cfg_high = EngineConfig(day_constraints=_weekly_constraints(sw_wd=1, lr_wd=5), risk_tolerance="HIGH")
    r_vlow = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg_vlow, daily_metrics=stressed_m, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races,
    )
    r_high = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg_high, daily_metrics=stressed_m, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=21.1, races=races,
    )
    hard_vlow = sum(1 for d in r_vlow["days"][:7] if d["workout_type"] in (SPEEDWORK_TYPES | LONG_TYPES))
    hard_high = sum(1 for d in r_high["days"][:7] if d["workout_type"] in (SPEEDWORK_TYPES | LONG_TYPES))
    assert hard_vlow <= hard_high

    # Locked A-race on Day 0 stays RACE_EXECUTION
    race_today = [RaceGoal(race_id="r0", name="Today 10k", race_date=today, distance_km=10.0, priority="A")]
    r_race = solve_14day_horizon(
        today=today, zones_info=zones, cfg=cfg, daily_metrics=metrics, sanitized_activities=[],
        state_vector=sv, periodization=per, macrocycle_phase=per["active_phase"],
        target_race_distance_km=10.0, races=race_today,
    )
    assert r_race["days"][0]["workout_type"] == "RACE_EXECUTION"

