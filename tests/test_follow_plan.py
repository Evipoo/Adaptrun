"""Running by the daily plan: what reaches the watch when `follow_daily_plan` is on."""

from datetime import date, timedelta

import pytest

import backend.database as db
import backend.main as main
import backend.scheduler as scheduler
from backend.follow_plan import followed_adaptation, followed_schedule
from tests.daily_plan_helpers import run
from tests.test_shadow_plan import client  # noqa: F401  (fixture)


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


def _bundle(client):  # noqa: F811
    return main._build_today_adaptation_bundle()


def _plan(kind, km, minutes, extra=()):
    today = date.today()
    first = {"date": today.isoformat(), "kind": kind, "km": km, "minutes": minutes, "reason": "r"}
    return {"date": today.isoformat(), "need": None, "days": [first, *extra]}


def test_off_by_default(watch):
    watch.post("/api/intervals/push-today")
    kind, items = FakeIntervals.sent[0]
    assert kind == "day" and items[0]["workout_type"] == _bundle(watch)["adaptation"]["adapted_type"]


def test_button_and_morning_sync_send_the_daily_plan(watch):
    watch.post("/api/system/settings", json={"follow_daily_plan": True, "push_horizon_days": 7})
    days = watch.get("/api/daily-plan").json()["plan"]["days"][:7]
    assert watch.post("/api/intervals/push-today").json()["status"] == "PUSHED"
    assert scheduler.run_morning_sync_and_push(main.cfg)["status"] == "PUSHED"
    names = {"EASY": "EASY_AEROBIC", "LONG": "LONG_RUN", "HARD": "THRESHOLD", "REST": "REST"}
    assert [kind for kind, _ in FakeIntervals.sent] == ["horizon", "horizon"]
    for _, items in FakeIntervals.sent:
        assert [(i["date"], i["workout_type"]) for i in items] == [(d["date"], names[d["kind"]]) for d in days]
    saved = next(p for p in db.load_prescriptions() if p.day == date.today())
    assert saved.workout_type == names[days[0]["kind"]]


def test_a_session_picked_by_hand_wins(watch):
    watch.post("/api/system/settings", json={"follow_daily_plan": True})
    watch.post("/api/intervals/push-today", params={"planned_type": "EASY_STRIDES"})
    assert FakeIntervals.sent[0][0] == "day"


def test_nothing_is_sent_for_a_day_already_run(watch):
    watch.post("/api/system/settings", json={"follow_daily_plan": True, "push_horizon_days": 1})
    db.save_activities([run(date.today(), 5.0)])
    assert watch.post("/api/intervals/push-today").json()["action"] == "COMPLETED_TODAY"
    assert FakeIntervals.sent == []


@pytest.mark.parametrize("kind,sizes", [("EASY", (3.0, 6.0, 12.0)), ("LONG", (9.0, 18.0, 30.0)), ("HARD", (4.3, 6.0, 9.0, 13.0))])
def test_workouts_last_as_long_as_planned(client, kind, sizes):  # noqa: F811
    bundle = _bundle(client)
    for km in sizes:
        minutes = round(km * 5.9)
        workout = followed_adaptation(_plan(kind, km, minutes), bundle)["workout"]
        assert abs(workout["duration_min"] - max(20, minutes)) <= 3, (km, minutes, workout["title"])
        assert abs(sum(s["duration_min"] for s in workout["steps"]) - workout["duration_min"]) <= 1


def test_long_runs_are_steady_in_every_phase(client):  # noqa: F811
    bundle = _bundle(client)
    for phase in ("Base", "Build", "Peak", "Taper"):
        bundle["periodization"] = {**bundle["periodization"], "active_phase": phase}
        workout = followed_adaptation(_plan("LONG", 14.0, 83), bundle)["workout"]
        assert {s["zone"] for s in workout["steps"]} <= {"Z1", "Z2"}, phase


def test_heat_adjusts_todays_pace_targets(client):  # noqa: F811
    bundle = _bundle(client)
    cool = followed_adaptation(_plan("HARD", 8.0, 47), bundle)["workout"]
    bundle["adaptation"] = {**bundle["adaptation"], "weather_adjustment": {"pace_penalty_pct": 6.0}}
    hot = followed_adaptation(_plan("HARD", 8.0, 47), bundle)["workout"]
    assert "Heat +3.0%" in hot["summary"] and "Heat" not in cool["summary"]


def test_race_days_stay_with_the_current_engine(client):  # noqa: F811
    bundle = _bundle(client)
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    race = {"date": tomorrow, "kind": "RACE", "km": 21.1, "minutes": 120, "reason": "r"}
    plan = _plan("REST", 0.0, 0, [race])
    items = followed_schedule(plan, bundle, followed_adaptation(plan, bundle), 7)
    assert [i["workout_type"] for i in items] == ["REST"]
    assert followed_adaptation(_plan("RACE", 21.1, 120), bundle) is bundle["adaptation"]
