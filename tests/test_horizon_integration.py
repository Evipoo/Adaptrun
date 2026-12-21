from datetime import date, timedelta

from fastapi.testclient import TestClient

from backend import main as main_mod
from backend.config import EngineConfig
from backend.database import init_db, save_activities, save_races, save_wellness
from backend.models import RaceGoal, WellnessDay
from backend.periodization import (
    assemble_adaptation_bundle,
    build_14day_schedule,
    build_training_calendar,
)
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones


def test_single_source_14d_parity_bundle_schedule_calendar_and_heat_shift():
    today = date(2026, 7, 7)  # Tue
    dc = {
        str(wd): (
            {"role": "UNAVAILABLE", "max_duration_min": 0} if wd == 0 else
            {"role": "PIN_SPEEDWORK", "max_duration_min": 75} if wd == 1 else
            {"role": "PIN_LONG_RUN", "max_duration_min": 120} if wd == 5 else
            {"role": "AUTO", "max_duration_min": 90}
        )
        for wd in range(7)
    }
    cfg = EngineConfig(day_constraints=dc, weather_enabled=True)
    zones = estimate_lthr_and_zones([], [], cfg)
    well = [WellnessDay(day=today - timedelta(days=i), hrv_rmssd=66.0, rhr=48.0, sleep_hours=7.8) for i in range(14, -1, -1)]
    metrics = compute_daily_metrics(well, [], cfg, zones_info=zones, extend_to_today=True, today_ref=today)
    races = [RaceGoal(race_id="hm", name="Goal Half", race_date=today + timedelta(weeks=10), distance_km=21.1, priority="A")]

    weather_7d = {
        "temp_c": 32.0,
        "dew_point_c": 23.0,
        "forecast_7d": [
            {"date": (today + timedelta(days=0)).isoformat(), "temp_c": 32.0, "dew_point_c": 23.0, "wbgt_c": 28.8, "wbgt_band": "BLACK", "level": "BLACK"},
            {"date": (today + timedelta(days=1)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "wbgt_c": 16.0, "wbgt_band": "GREEN", "level": "GREEN"},
            {"date": (today + timedelta(days=2)).isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "wbgt_c": 15.5, "wbgt_band": "GREEN", "level": "GREEN"},
            {"date": (today + timedelta(days=3)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "wbgt_c": 16.0, "wbgt_band": "GREEN", "level": "GREEN"},
            {"date": (today + timedelta(days=4)).isoformat(), "temp_c": 32.0, "dew_point_c": 23.0, "wbgt_c": 28.6, "wbgt_band": "BLACK", "level": "BLACK"},
            {"date": (today + timedelta(days=5)).isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "wbgt_c": 15.2, "wbgt_band": "GREEN", "level": "GREEN"},
            {"date": (today + timedelta(days=6)).isoformat(), "temp_c": 18.0, "dew_point_c": 10.0, "wbgt_c": 15.2, "wbgt_band": "GREEN", "level": "GREEN"},
        ],
    }

    bundle = assemble_adaptation_bundle(
        today=today,
        sanitized=[],
        metrics=metrics,
        zones=zones,
        deload={"recommended": False},
        races=races,
        adherence={"compliance_throttle": False, "volume_scale": 1.0},
        cfg_snap=cfg,
        weather_info=weather_7d,
    )
    assert "precomputed_horizon" in bundle
    hp = bundle["adaptation"]["selection_rationale"]["horizon_plan"]
    assert hp["optimizer"] == "beam_search_mpc_7d_chained"
    assert hp["horizon_shifted"] is True
    assert len(hp["sequence_7d"]) == 7

    sched = build_14day_schedule(
        today_adaptation=bundle["adaptation"],
        zones_info=zones,
        modality=bundle["adaptation"]["modality"],
        current_ctl=float(metrics[-1]["ctl"]),
        target_race_distance_km=bundle["target_dist"],
        macrocycle_phase=bundle["active_phase"],
        cfg=cfg,
        daily_metrics=metrics,
        sanitized_activities=[],
        state_vector=bundle["state_vec"],
        start_day=today,
        periodization=bundle["periodization"],
        races=races,
        weather_info=weather_7d,
        precomputed_horizon=bundle["precomputed_horizon"],
    )
    cal = build_training_calendar(
        today_adaptation=bundle["adaptation"],
        zones_info=zones,
        modality=bundle["adaptation"]["modality"],
        current_ctl=float(metrics[-1]["ctl"]),
        target_race_distance_km=bundle["target_dist"],
        macrocycle_phase=bundle["active_phase"],
        cfg=cfg,
        daily_metrics=metrics,
        sanitized_activities=[],
        state_vector=bundle["state_vec"],
        start_day=today,
        periodization=bundle["periodization"],
        races=races,
        weeks=4,
        past_weeks=0,
        weather_info=weather_7d,
        precomputed_horizon=bundle["precomputed_horizon"],
    )

    cal_days = {d["date"]: d for w in cal["weeks"] for d in w["days"] if not d["is_past"]}
    assert sched[0]["workout_type"] == bundle["adaptation"]["adapted_type"]
    for i in range(14):
        s_d = sched[i]
        c_d = cal_days[s_d["date"]]
        assert s_d["workout_type"] == c_d["workout_type"], f"Mismatch on day {i} ({s_d['date']})"
        assert int(round(s_d["duration_min"])) == int(round(c_d["duration_min"])), f"Duration mismatch on day {i}"
        assert s_d["horizon_shifted"] == c_d["horizon_shifted"]


def test_api_dashboard_calendar_and_simulate_share_horizon_plan(tmp_path, monkeypatch):
    db_file = tmp_path / "adaptrun_test.db"
    monkeypatch.setattr(main_mod, "DB_PATH", str(db_file))
    init_db()
    today = date.today()
    save_wellness([
        WellnessDay(day=today - timedelta(days=i), hrv_rmssd=64.0, rhr=49.0, sleep_hours=7.6)
        for i in range(14, -1, -1)
    ])
    save_activities([])
    save_races([RaceGoal(race_id="r1", name="Test HM", race_date=today + timedelta(weeks=8), distance_km=21.1, priority="A")])
    monkeypatch.setattr(main_mod, "_get_live_weather", lambda _cfg: {
        "temp_c": 19.0,
        "dew_point_c": 10.0,
        "forecast_5d": [
            {"date": (today + timedelta(days=i)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "wbgt_c": 16.0, "wbgt_band": "GREEN", "level": "GREEN"}
            for i in range(5)
        ],
        "forecast_7d": [
            {"date": (today + timedelta(days=i)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "wbgt_c": 16.0, "wbgt_band": "GREEN", "level": "GREEN"}
            for i in range(7)
        ],
    })

    client = TestClient(main_mod.app)
    dash = client.get("/api/dashboard").json()
    cal = client.get("/api/calendar?weeks=3&past_weeks=0").json()
    assert len(cal["weather_forecast_7d"]) == 7
    assert len(cal["weather_forecast_5d"]) == 5
    assert dash["adaptation"]["selection_rationale"]["horizon_plan"]["optimizer"] == "beam_search_mpc_7d_chained"

    cal_days = {d["date"]: d for w in cal["weeks"] for d in w["days"] if not d["is_past"]}
    for s_d in dash["schedule_14d"]:
        assert s_d["workout_type"] == cal_days[s_d["date"]]["workout_type"]

    sim = client.post("/api/simulate", json={
        "hrv_z": 0.0,
        "hrv_cv": 5.5,
        "rhr_z": 0.0,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "sleep_hours": 7.8,
        "planned_type": "AUTO",
    }).json()
    assert sim["adaptation"]["adapted_type"] == sim["schedule_14d"][0]["workout_type"]
    assert sim["adaptation"]["selection_rationale"]["horizon_plan"]["optimizer"] == "beam_search_mpc_7d_chained"
