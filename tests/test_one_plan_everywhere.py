from datetime import date, timedelta

from fastapi.testclient import TestClient

from backend import database as db_mod, main as main_mod
from backend.database import init_db, save_activities, save_races, save_wellness
from backend.models import RaceGoal, WellnessDay


def test_api_dashboard_calendar_and_simulate_share_one_plan(tmp_path, monkeypatch):
    db_file = tmp_path / "adaptrun_test.db"
    monkeypatch.setattr(db_mod, "DB_PATH", str(db_file))
    init_db()
    today = date.today()
    save_wellness([
        WellnessDay(day=today - timedelta(days=i), hrv_rmssd=64.0, rhr=49.0, sleep_hours=7.6)
        for i in range(14, -1, -1)
    ])
    save_activities([])
    save_races([RaceGoal(race_id="r1", name="Test HM", race_date=today + timedelta(weeks=8), distance_km=21.1, priority="A")])
    from backend import engine_service as es_mod
    monkeypatch.setattr(es_mod, "fetch_weather_for_config", lambda _cfg: {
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

    cal_days = {d["date"]: d for w in cal["weeks"] for d in w["days"] if not d["is_past"]}
    for s_d, planned in zip(dash["schedule_14d"], dash["daily_plan"]["days"]):
        assert s_d["distance_km"] == cal_days[s_d["date"]]["estimated_km"] == round(planned["km"], 1)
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
