"""Workouts, the 14-day schedule and the calendar are built from the daily plan and never disagree with it."""

from dataclasses import replace
from datetime import timedelta

import pytest

from backend.config import EngineConfig, normalize_scheduled_calibration_test
from backend.models import PrescriptionRecord
from backend.physiology import evaluate_workout_compliance
from backend.planner import build_prescription_record
from backend.schedule import build_training_calendar, workouts_to_push
from backend.sessions import CALIBRATION_WORKOUTS, HARD_TYPES, TEST_TYPES
from tests.daily_plan_helpers import MONDAY, ZONES, bundle, history, race, run

TUESDAY = MONDAY + timedelta(days=1)
WARM = {"temp_c": 29.0, "dew_point_c": 21.0}


@pytest.fixture(scope="module")
def normal():
    return bundle(MONDAY, history(MONDAY), [race(42.2, 16)], EngineConfig(auto_schedule_assessments=False))


def test_every_surface_shows_the_planned_distance(normal):
    plan, schedule = normal["daily_plan"]["days"], normal["schedule"]
    cards = {d["date"]: d for w in build_training_calendar(normal, weeks=4)["weeks"] for d in w["days"]}
    assert normal["adaptation"]["distance_km"] == round(plan[0]["km"], 1)
    for day, item in zip(plan, schedule):
        assert round(day["km"], 1) == item["distance_km"] == cards[day["date"]]["estimated_km"]
        assert item["workout_type"] == cards[day["date"]]["workout_type"]
        assert (item["workout_type"] == "REST") == (day["kind"] == "REST")
    assert workouts_to_push(normal, 3) == schedule[:3]


def test_workouts_last_as_long_as_planned(normal):
    for day, item in zip(normal["daily_plan"]["days"], normal["schedule"]):
        if day["kind"] in ("EASY", "LONG", "HARD"):
            assert abs(item["duration_min"] - day["minutes"]) <= 4, item["title"]
            assert abs(sum(s["duration_min"] for s in item["steps"]) - item["duration_min"]) <= 1


def test_long_runs_are_steady_in_every_phase():
    for weeks_out in (20, 8, 3):
        found = bundle(MONDAY, history(MONDAY), [race(42.2, weeks_out)], EngineConfig())
        for item in found["schedule"]:
            if item["workout_type"] == "LONG_RUN":
                assert {s["zone"] for s in item["steps"]} <= {"Z1", "Z2"}, weeks_out


def test_later_weeks_are_a_range_not_a_distance(normal):
    weeks = build_training_calendar(normal, weeks=6, past_weeks=1)["weeks"]
    assert [w["is_exact"] for w in weeks] == [True, True, True, False, False, False, False]
    for week in weeks[3:]:
        assert week["low_km"] <= week["target_km"]
        assert all(d["estimated_km"] is None for d in week["days"])
    shown = weeks[1]
    assert shown["estimated_total_km"] == pytest.approx(sum(d["estimated_km"] for d in shown["days"]), abs=0.15)


def test_a_run_logged_today_is_counted_once_and_keeps_tomorrow_easy():
    acts = history(TUESDAY) + [run(TUESDAY, 11.5, hard=True)]
    record = PrescriptionRecord(day=TUESDAY, workout_type="THRESHOLD", title="Threshold", target_duration_min=60.0,
                                target_zone="Z4", target_quality_min=24.0)
    found = bundle(TUESDAY, acts, [race(21.1, 12)], EngineConfig(), prescriptions=[record])
    today = found["adaptation"]
    assert (today["status"], today["adapted_type"], today["distance_km"]) == ("COMPLETED_TODAY", "COMPLETED_RUN", 11.5)
    assert today["locked_prescription"]["workout_type"] == "THRESHOLD"
    assert found["schedule"][0]["workout_type"] == "COMPLETED_RUN"
    assert found["schedule"][1]["workout_type"] in ("EASY_AEROBIC", "REST")
    week = build_training_calendar(found, weeks=2, past_weeks=0)["weeks"][0]
    assert week["days"][1]["estimated_km"] == 11.5
    assert week["completed_km"] == pytest.approx(0.14 * 50 + 11.5, abs=0.1)
    # A second run can still be chosen by hand.
    double = bundle(TUESDAY, acts, [race(21.1, 12)], EngineConfig(), planned_type="EASY_AEROBIC")
    assert double["adaptation"]["adapted_type"] in ("EASY_AEROBIC", "REST")


def test_hard_sessions_vary_and_stay_apart():
    found = bundle(MONDAY, history(MONDAY), [race(21.1, 12)], EngineConfig(risk_tolerance="HIGH", auto_schedule_assessments=False))
    hard = [(i, s["workout_type"]) for i, s in enumerate(found["schedule"]) if s["workout_type"] in HARD_TYPES + TEST_TYPES]
    assert len(hard) >= 2 and len({kind for _, kind in hard}) >= 2
    assert all(b - a >= 2 for (a, _), (b, _) in zip(hard, hard[1:]))


@pytest.mark.parametrize("row,allowed", [
    ({"hrv_rmssd": 38, "rhr": 58}, {"REST", "EASY_AEROBIC"}),
    ({"state_tag": "ILLNESS"}, {"REST"}),
])
def test_a_bad_morning_overrides_the_plan_and_a_chosen_session(row, allowed):
    bad = {TUESDAY - timedelta(days=i): row for i in range(3)}
    for chosen in ("AUTO", "VO2MAX"):
        found = bundle(TUESDAY, history(TUESDAY), [race(42.2, 16)], EngineConfig(), wellness=bad, planned_type=chosen)
        assert found["adaptation"]["adapted_type"] in allowed


def test_a_future_day_tag_does_not_change_today():
    acts = history(MONDAY)
    found = bundle(MONDAY, acts, [], EngineConfig())
    later = {**found["metrics"][-1], "date": (MONDAY + timedelta(days=5)).isoformat(), "state_tag": "TRAVEL"}
    from backend.schedule import assemble_adaptation_bundle
    again = assemble_adaptation_bundle(MONDAY, acts, [*found["metrics"], later], ZONES, [], {}, EngineConfig())
    assert again["adaptation"]["date"] == MONDAY.isoformat()
    assert again["adaptation"]["workout"]["title"] == found["adaptation"]["workout"]["title"]


def test_heat_changes_paces_not_the_plan(normal):
    days = [{"date": (MONDAY + timedelta(days=i)).isoformat(), **WARM} for i in range(5)]
    weather = {**WARM, "forecast_5d": days, "forecast_7d": days}
    cfg = EngineConfig(auto_schedule_assessments=False)
    hot = bundle(MONDAY, history(MONDAY), [race(42.2, 16)], cfg, weather_info=weather, modality="PACE_ONLY")
    cool = bundle(MONDAY, history(MONDAY), [race(42.2, 16)], cfg, modality="PACE_ONLY")
    inside = bundle(MONDAY, history(MONDAY), [race(42.2, 16)], cfg, weather_info=weather, modality="PACE_ONLY", indoor_treadmill=True)
    assert [s["distance_km"] for s in hot["schedule"]] == [s["distance_km"] for s in cool["schedule"]]
    run_day = next(i for i, s in enumerate(cool["schedule"][:5]) if s["workout_type"] != "REST")
    assert hot["schedule"][run_day]["intervals_icu_syntax"] != cool["schedule"][run_day]["intervals_icu_syntax"]
    assert "Heat" not in inside["schedule"][run_day]["summary"]


@pytest.mark.parametrize("test_type,zone,quality", [("LTHR_30M", "Z4", 30.0), ("AET_DRIFT_60M", "Z2", 0.0)])
def test_a_booked_calibration_test_replaces_the_day_and_can_be_scored(test_type, zone, quality):
    booked = TUESDAY  # a day that takes a hard run
    cfg = EngineConfig(scheduled_calibration_test=normalize_scheduled_calibration_test(
        {"test_type": test_type, "scheduled_date": booked.isoformat()}))
    found = bundle(booked, history(booked), [race(42.2, 16)], cfg)
    kind = CALIBRATION_WORKOUTS[test_type][0]
    assert found["adaptation"]["adapted_type"] == kind
    record = build_prescription_record(found["adaptation"], ZONES)
    assert (record.workout_type, record.target_zone, record.target_quality_min) == (kind, zone, quality)
    done = run(booked, 11.0, hard=test_type == "LTHR_30M").model_copy(
        update={"duration_min": record.target_duration_min - 3, "name": record.title, "is_interval_or_race": test_type == "LTHR_30M"})
    assert evaluate_workout_compliance(record, [done], zones_info=ZONES)["workout_type"] == kind
    # Poor recovery cancels a hard test.
    if test_type == "LTHR_30M":
        tired = bundle(booked, history(booked), [race(42.2, 16)], cfg, wellness={booked - timedelta(days=i): {"hrv_rmssd": 38, "rhr": 58} for i in range(3)})
        assert tired["adaptation"]["adapted_type"] != kind


def test_due_fitness_tests_can_be_turned_off():
    def tests(on):
        found = bundle(MONDAY, history(MONDAY), [race(21.1, 12)], EngineConfig(auto_schedule_assessments=on))
        return [s for s in found["schedule"] if s["workout_type"] in TEST_TYPES]
    assert len(tests(True)) == 1 and tests(False) == []


def test_race_day_is_the_race_and_hard_running_waits_afterwards():
    tune_up = race(43.2, 0).model_copy(update={"race_id": "b", "name": "Marathon B", "priority": "B"})
    found = bundle(TUESDAY, history(TUESDAY), [tune_up, race(56.0, 14)], EngineConfig())
    kinds = {s["date"]: s["workout_type"] for s in found["schedule"]}
    day = tune_up.race_date
    assert kinds[day.isoformat()] == "RACE_EXECUTION"
    after = [kinds[(day + timedelta(days=i)).isoformat()] for i in range(1, 9)]
    assert after[:2] == ["REST", "REST"]
    assert not set(after) & set(HARD_TYPES + TEST_TYPES)


def test_an_adjustment_after_a_failed_session_shrinks_only_the_next_hard_session():
    cfg = EngineConfig(auto_schedule_assessments=False, risk_tolerance="HIGH")
    trimmed = replace(cfg, next_quality_tss_modifier={
        "scale": 0.75, "source_date": (TUESDAY - timedelta(days=4)).isoformat(), "reason": "Faded"})
    acts, races = history(TUESDAY, 100.0), [race(21.1, 12)]
    before, after = bundle(TUESDAY, acts, races, cfg), bundle(TUESDAY, acts, races, trimmed)
    assert before["adaptation"]["adapted_type"] in HARD_TYPES
    assert after["active_quality_tss_modifier"]["scale"] == 0.75
    assert after["adaptation"]["workout"]["quality_min"] < before["adaptation"]["workout"]["quality_min"]
    assert after["adaptation"]["distance_km"] < before["adaptation"]["distance_km"]
    assert after["schedule"][1:] == before["schedule"][1:]


def test_hard_sessions_do_not_repeat_same_stimulus_within_week():
    from backend.selector import compute_athlete_state_vector

    cfg = EngineConfig(auto_schedule_assessments=False, risk_tolerance="HIGH")
    # Hilly 56K ultra in Peak and flat Marathon in Peak must not schedule the same hard workout twice inside 5 days.
    for goal in (
        race(56.0, 5, elevation_gain_m=950.0, terrain="ROAD"),
        race(42.2, 5),
    ):
        found = bundle(MONDAY, history(MONDAY, 60.0), [goal], cfg)
        hard = [(i, s["workout_type"]) for i, s in enumerate(found["schedule"]) if s["workout_type"] in HARD_TYPES]
        assert len(hard) >= 2, (goal.distance_km, hard)
        for (i1, t1), (i2, t2) in zip(hard, hard[1:]):
            if i2 - i1 <= 5:
                assert t1 != t2, (goal.distance_km, hard)

    # Logged TEMPO_Z3 / SUSTAINED_CLIMB sessions must not reset days_since_threshold to 1.
    acts = history(MONDAY, 50.0) + [
        run(MONDAY - timedelta(days=1), 9.0, hard=True).model_copy(
            update={"name": "Aerobic Tempo 25m Z3", "is_interval_or_race": True}
        ),
    ]
    vec = compute_athlete_state_vector(MONDAY, [], acts, ZONES, cfg)
    assert vec["stimulus_recency"]["days_since_tempo"] == 1
    assert vec["stimulus_recency"]["days_since_threshold"] > 1

    acts_climb = history(MONDAY, 50.0) + [
        run(MONDAY - timedelta(days=1), 9.0, hard=True).model_copy(
            update={"name": "Sustained Climb 25m", "is_interval_or_race": True}
        ),
    ]
    vec_climb = compute_athlete_state_vector(MONDAY, [], acts_climb, ZONES, cfg)
    assert vec_climb["stimulus_recency"]["days_since_hills"] == 1
    assert vec_climb["stimulus_recency"]["days_since_threshold"] > 1
