"""The daily plan through the app: storage, missed runs, race fields, settings and the replay's limit check."""

from datetime import date, timedelta

import pytest

import backend.database as db
import backend.main as main
from backend.config import EngineConfig
from backend.models import RaceGoal, WellnessDay
from backend.plan_checks import plan_problems
from backend.plan_history import missed_days
from tests.daily_plan_helpers import MONDAY, history, plan, race, run


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    path = str(tmp_path / "t.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(main, "cfg", EngineConfig(weather_enabled=False))
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN", raising=False)
    db.init_db(path)
    today = date.today()
    db.save_activities([a.model_copy() for a in history(today)])
    db.save_wellness([WellnessDay(day=today - timedelta(days=i), hrv_rmssd=60 + i % 4, rhr=50, sleep_hours=7.8) for i in range(181)])
    return TestClient(main.app)


def dashboard(client):
    reply = client.get("/api/dashboard")
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_reloading_gives_the_same_plan(client):
    first, again = dashboard(client)["daily_plan"], dashboard(client)["daily_plan"]
    assert len(first["days"]) == 14
    assert [(d["kind"], d["km"]) for d in again["days"]] == [(d["kind"], d["km"]) for d in first["days"]]


def test_finishing_a_run_keeps_what_was_planned_that_morning(client):
    dashboard(client)
    morning = db.load_daily_plans(date.today())[0]["planned_km"]
    db.save_activities([run(date.today(), 5.0)])
    assert dashboard(client)["daily_plan"]["days"][0]["kind"] == "DONE"
    assert db.load_daily_plans(date.today())[0]["planned_km"] == morning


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
    assert body["peak_km"] == 76.0 and body["goal_time_used"]
    assert client.get("/api/race-need", params={"distance_km": 0}).status_code == 400


def test_settings_are_saved(client):
    client.post("/api/system/settings", json={"plan_keep_two_days_fixed": False, "no_race_goal": "BUILD"})
    assert db.load_settings()["no_race_goal"] == "BUILD"
    assert dashboard(client)["daily_plan"]["settings"] == {"plan_keep_two_days_fixed": False, "no_race_goal": "BUILD"}


def test_a_missed_run_is_asked_about_until_it_has_a_reason(client):
    yesterday = date.today() - timedelta(days=1)
    entry = {"day": yesterday.isoformat(), "planned_km": 6.0, "missed_reason": None, "plan": {
        "date": yesterday.isoformat(),
        "days": [{"date": yesterday.isoformat(), "kind": "EASY", "km": 6.0, "minutes": 33, "code": "NORMAL", "reason": "", "risk_pct": 9}]}}
    metrics = [{"date": yesterday.isoformat(), "run_km": 0.0, "state_tag": "NORMAL"}]
    db.save_daily_plan(yesterday, entry)
    assert missed_days(date.today(), metrics) == [yesterday.isoformat()]
    assert missed_days(date.today(), [{**metrics[0], "run_km": 6.0}]) == []
    reply = client.post("/api/daily-plan/missed-day", json={"day": yesterday.isoformat(), "reason": "illness"})
    assert reply.status_code == 200
    assert missed_days(date.today(), metrics) == []
    assert next(w for w in db.load_wellness() if w.day == yesterday).state_tag == "ILLNESS"
    assert client.post("/api/daily-plan/missed-day", json={"day": yesterday.isoformat(), "reason": "x"}).status_code == 400


def test_limit_check_reports_breaches():
    cfg, acts = EngineConfig(), history(MONDAY)
    good = plan(MONDAY, acts, [race(42.2, 16)], cfg, outlook=False)
    metrics = [{"date": a.activity_date.isoformat(), "run_km": a.distance_km} for a in acts]
    assert plan_problems(good, metrics, cfg, None) == []
    bad = {**good, "days": [dict(d) for d in good["days"]]}
    bad["days"][4].update(kind="EASY", km=5.0, minutes=30)      # Friday is a rest day
    bad["days"][5].update(km=40.0)
    assert len(plan_problems(bad, metrics, cfg, None)) == 3
    earlier = {"date": (MONDAY - timedelta(days=1)).isoformat(),
               "days": [good["days"][0], {**good["days"][0], "km": 4.0, "minutes": 22}]}
    assert plan_problems(good, metrics, cfg, earlier) == [f"{MONDAY}: fixed day changed without a safety reason"]

    # Truncated horizon-tail week is skipped for weekly share and weekly-hours checks.
    wed = MONDAY + timedelta(days=2)
    wed_acts = history(wed)
    wed_plan = plan(wed, wed_acts, [race(42.2, 16)], cfg, outlook=False)
    wed_metrics = [{"date": a.activity_date.isoformat(), "run_km": a.distance_km} for a in wed_acts]
    assert plan_problems(wed_plan, wed_metrics, cfg, None) == []

    # today_max_run_km excluding races, plus 35 km cap.
    r_day = MONDAY - timedelta(days=2)
    race_metrics = metrics + [{"date": r_day.isoformat(), "run_km": 42.2, "today_max_run_km": 42.2}]
    capped_plan = {**good, "days": [dict(d) for d in good["days"]]}
    capped_plan["days"][5].update(km=36.0)
    probs = plan_problems(capped_plan, race_metrics, cfg, None, races=[RaceGoal(race_id="r", name="M", race_date=r_day, distance_km=42.2)])
    assert any("single-run limit" in p for p in probs)

    # 60% weekend-only share rule and 32% no-race share rule.
    two_day = {**good, "days": [dict(d) for d in good["days"]]}
    for i in range(7):
        if i == 5:
            two_day["days"][i].update(kind="LONG", km=13.0, minutes=70, code="NORMAL")
        elif i == 6:
            two_day["days"][i].update(kind="EASY", km=6.0, minutes=33, code="NORMAL")
        else:
            two_day["days"][i].update(kind="REST", km=0.0, minutes=0, code="REST_DAY")
    assert any("60%" in p for p in plan_problems(two_day, metrics, cfg, None))

    no_race_plan = plan(MONDAY, acts, [], cfg, outlook=False)
    nr_bad = {**no_race_plan, "days": [dict(d) for d in no_race_plan["days"]]}
    nr_bad["days"][5].update(kind="LONG", km=nr_bad["days"][5]["km"] + 4.0)
    assert any("32%" in p for p in plan_problems(nr_bad, metrics, cfg, None))
