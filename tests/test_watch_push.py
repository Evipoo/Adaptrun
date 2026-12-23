"""What reaches the watch: the same workouts the app shows."""

from datetime import date

import pytest

import backend.database as db
import backend.main as main
import backend.scheduler as scheduler
from tests.daily_plan_helpers import run
from tests.test_plan_api import client, dashboard  # noqa: F401  (client is a fixture)


class FakeIntervals:
    sent = []

    def __init__(self, *args, **kwargs):
        pass

    def push_schedule_horizon(self, items, run_hour=6):
        FakeIntervals.sent.append(("horizon", items))
        return {"events": []}

    def push_daily_workout(self, day, title, syntax, workout_type=None, run_hour=6):
        FakeIntervals.sent.append(("day", [{"date": day.isoformat(), "workout_type": workout_type, "title": title}]))
        return {"action": "CREATED"}

    def fetch_multi_year(self, *args):
        return [], []

    def fetch_run_pace_curves(self):
        return []

    def fetch_race_events(self, *args):
        return []


@pytest.fixture
def watch(client, monkeypatch):  # noqa: F811
    FakeIntervals.sent = []
    monkeypatch.setattr(main, "IntervalsClient", FakeIntervals)
    monkeypatch.setattr(scheduler, "IntervalsClient", FakeIntervals)
    monkeypatch.setattr(scheduler, "fetch_hr_curves_logged", lambda *a: [])
    main.cfg.intervals_api_key = "k"
    main.cfg.sync_intervals_races = False
    return client


def test_button_and_morning_sync_send_the_week_the_app_shows(watch):
    watch.post("/api/system/settings", json={"push_horizon_days": 7})
    shown = dashboard(watch)["schedule_14d"][:7]
    assert watch.post("/api/intervals/push-today").json()["status"] == "PUSHED"
    assert scheduler.run_morning_sync_and_push(main.cfg)["status"] == "PUSHED"
    assert [kind for kind, _ in FakeIntervals.sent] == ["horizon", "horizon"]
    for _, items in FakeIntervals.sent:
        assert [(i["date"], i["workout_type"], i["intervals_icu_syntax"]) for i in items] == [
            (d["date"], d["workout_type"], d["intervals_icu_syntax"]) for d in shown]
    saved = next(p for p in db.load_prescriptions() if p.day == date.today())
    assert saved.workout_type == shown[0]["workout_type"]


def test_a_session_picked_by_hand_is_sent_for_today(watch):
    watch.post("/api/intervals/push-today", params={"planned_type": "EASY_STRIDES"})
    kind, items = FakeIntervals.sent[0]
    assert kind == "day" and items[0]["date"] == date.today().isoformat()


def test_nothing_is_sent_for_a_day_already_run(watch):
    watch.post("/api/system/settings", json={"push_horizon_days": 1})
    db.save_activities([run(date.today(), 5.0)])
    assert watch.post("/api/intervals/push-today").json()["action"] == "COMPLETED_TODAY"
    assert FakeIntervals.sent == []
