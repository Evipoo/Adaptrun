"""Side-by-side trial: storage, limits check, API, and that the current engine stays in charge."""

from datetime import date, timedelta

import pytest

import backend.database as db
import backend.main as main
from backend.config import EngineConfig
from backend.models import RaceGoal, WellnessDay
from backend.shadow_plan import comparison, missed_days, plan_problems
from tests.daily_plan_helpers import MONDAY, history, plan, race, run


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    path = str(tmp_path / "t.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(main, "DB_PATH", path)
    monkeypatch.setattr(main, "cfg", EngineConfig(weather_enabled=False))
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN", raising=False)
    db.init_db(path)
    today = date.today()
    db.save_activities([a.model_copy() for a in history(today)])
    db.save_wellness([WellnessDay(day=today - timedelta(days=i), hrv_rmssd=60 + i % 4, rhr=50, sleep_hours=7.8) for i in range(181)])
    return TestClient(main.app)


def test_plan_is_stored_and_leaves_the_prescription_alone(client):
    before = client.get("/api/dashboard").json()["adaptation"]
    body = client.get("/api/daily-plan").json()
    assert len(body["plan"]["days"]) == 14
    assert body["comparison"]["days_recorded"] == 1
    day = body["comparison"]["days"][0]
    assert day["current"]["type"] == before["adapted_type"]
    after = client.get("/api/dashboard").json()["adaptation"]
    assert (after["adapted_type"], after["workout"]) == (before["adapted_type"], before["workout"])
    again = client.get("/api/daily-plan").json()["plan"]["days"]
    assert [(d["kind"], d["km"]) for d in again] == [(d["kind"], d["km"]) for d in body["plan"]["days"]]


def test_finishing_a_run_keeps_that_mornings_plan(client):
    morning = client.get("/api/daily-plan").json()["comparison"]["days"][0]
    db.save_activities([run(date.today(), 5.0)])
    evening = client.get("/api/daily-plan").json()
    assert evening["plan"]["days"][0]["kind"] == "DONE"
    after = evening["comparison"]["days"][0]
    assert (after["current"], after["new"], after["ran_km"]) == (morning["current"], morning["new"], 5.0)


def test_race_fields_round_trip_and_older_forms_do_not_clear_them(client):
    base = {"name": "Spring", "race_date": (date.today() + timedelta(weeks=12)).isoformat(), "distance_km": 42.2}
    created = client.post("/api/races", json={**base, "ambition": "time", "goal_time_min": 235}).json()["race"]
    assert (created["ambition"], created["goal_time_min"]) == ("TIME", 235)
    kept = client.put(f"/api/races/{created['race_id']}", json=base).json()["race"]
    assert (kept["ambition"], kept["goal_time_min"]) == ("TIME", 235)
    cleared = client.put(f"/api/races/{created['race_id']}", json={**base, "goal_time_min": None}).json()["race"]
    assert cleared["goal_time_min"] is None
    assert client.post("/api/races", json={**base, "goal_time_min": 3}).status_code == 400


def test_syncing_races_keeps_the_athletes_goals(client):
    icu = RaceGoal(race_id="icu_race_1", name="A", race_date=date.today() + timedelta(days=90), distance_km=50.0)
    db.save_synced_races([icu])
    db.save_races([icu.model_copy(update={"ambition": "FINISH", "target_peak_km": 55.0})])
    db.save_synced_races([icu.model_copy(update={"name": "Renamed"})])
    saved = db.get_race("icu_race_1")
    assert (saved.name, saved.ambition, saved.target_peak_km) == ("Renamed", "FINISH", 55.0)


def test_race_need_preview(client):
    body = client.get("/api/race-need", params={"distance_km": 42.2, "goal_time_min": 235}).json()
    assert body["peak_km"] == 80 and body["goal_time_used"]
    assert client.get("/api/race-need", params={"distance_km": 0}).status_code == 400


def test_settings_are_saved(client):
    client.post("/api/system/settings", json={"plan_keep_two_days_fixed": False, "no_race_goal": "BUILD"})
    assert db.load_settings()["no_race_goal"] == "BUILD"
    assert client.get("/api/daily-plan").json()["settings"] == {
        "plan_keep_two_days_fixed": False, "no_race_goal": "BUILD", "follow_daily_plan": False}


def test_missed_day_reason(client):
    yesterday = date.today() - timedelta(days=1)
    entry = {"day": yesterday.isoformat(), "planned": None, "current": {"type": "EASY_AEROBIC", "km": 6, "minutes": 33}, "problems": [],
             "new": {"date": yesterday.isoformat(), "days": [
                 {"date": yesterday.isoformat(), "kind": "EASY", "km": 6, "minutes": 33, "code": "NORMAL", "reason": "", "risk_pct": 9}]}}
    metrics = [{"date": yesterday.isoformat(), "run_km": 0.0, "state_tag": "NORMAL"}]
    assert missed_days([entry], metrics, date.today()) == [yesterday.isoformat()]
    assert missed_days([entry], [{**metrics[0], "run_km": 6.0}], date.today()) == []
    db.save_shadow_plan(yesterday, entry)
    reply = client.post("/api/daily-plan/missed-day", json={"day": yesterday.isoformat(), "reason": "illness"})
    assert reply.status_code == 200
    assert missed_days(db.load_shadow_plans(yesterday), metrics, date.today()) == []
    assert next(w for w in db.load_wellness() if w.day == yesterday).state_tag == "ILLNESS"
    assert client.post("/api/daily-plan/missed-day", json={"day": yesterday.isoformat(), "reason": "x"}).status_code == 400


def test_limit_check_reports_breaches():
    cfg, acts = EngineConfig(), history(MONDAY)
    good = plan(MONDAY, acts, [race(42.2, 16)], cfg, outlook=False)
    metrics = [{"date": a.activity_date.isoformat(), "run_km": a.distance_km} for a in acts]
    assert plan_problems(good, metrics, cfg, None) == []
    bad = {**good, "days": [dict(d) for d in good["days"]]}
    bad["days"][4].update(kind="EASY", km=5.0, minutes=30)      # Friday is a rest day
    bad["days"][5].update(km=30.0)
    assert len(plan_problems(bad, metrics, cfg, None)) == 3
    earlier = {"date": (MONDAY - timedelta(days=1)).isoformat(),
               "days": [good["days"][0], {**good["days"][0], "km": 4.0, "minutes": 22}]}
    assert plan_problems(good, metrics, cfg, earlier) == [f"{MONDAY}: fixed day changed without a safety reason"]


def test_comparison_lines_up_with_what_was_run():
    new = plan(MONDAY, history(MONDAY) + [run(MONDAY, 9.0)], [], EngineConfig(), ran_today=True, outlook=False)
    stored = [{"day": MONDAY.isoformat(), "current": None, "planned": None, "new": new, "problems": []}]
    out = comparison(stored, [{"date": MONDAY.isoformat(), "run_km": 9.0}])
    assert out["days"][0]["ran_km"] == 9.0 and out["problem_count"] == 0
