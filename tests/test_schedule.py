"""Workouts, the 14-day schedule and the calendar are built from the daily plan and never disagree with it."""

from dataclasses import replace
from datetime import timedelta

import pytest

from backend.config import EngineConfig, normalize_scheduled_calibration_test
from backend.hr_zones import evaluate_calibration_test_prompt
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


def test_f5_guard2b_day0_and_horizon_solar_wbgt_parity_and_ui_binding():
    """Guard #2B: sunny Day-0 vs Days 1-13 WBGT, intermittent scaling, assessment deferral, and #sysHeatThresh binding."""
    from pathlib import Path
    from backend.planner import HEAT_DEFERRED_ASSESSMENTS, classify_intermittent_heat_scale
    from backend.sessions import _heat
    from backend.weather import compute_heat_adjustment

    assert "CALIBRATION_AET_60M" in HEAT_DEFERRED_ASSESSMENTS
    assert classify_intermittent_heat_scale("THRESHOLD") == 1.0
    assert classify_intermittent_heat_scale("EASY_STRIDES") == 1.0
    assert classify_intermittent_heat_scale("EASY_STRIDES", "Strides 6x\n- 20s Z5\n- 40s Z1") == 1.0
    assert classify_intermittent_heat_scale("VO2MAX") == 0.5

    # Solar sunny day: shade WBGT < 22.3, solar WBGT >= 22.3
    sunny = {
        "date": (MONDAY + timedelta(days=1)).isoformat(),
        "temp_c": 24.5,
        "dew_point_c": 14.5,
        "shortwave_radiation_wm2": 850.0,
        "wind_speed_ms": 1.0,
        "wind_kph": 3.6,
    }
    days = [
        {"date": (MONDAY + timedelta(days=i)).isoformat(), **{k: v for k, v in sunny.items() if k != "date"}}
        for i in range(5)
    ]
    w_info = {**sunny, "forecast_5d": days, "forecast_7d": days}
    cfg = EngineConfig(
        scheduled_calibration_test=normalize_scheduled_calibration_test(
            {"test_type": "AET_DRIFT_60M", "scheduled_date": TUESDAY.isoformat()}
        )
    )
    found = bundle(MONDAY, history(MONDAY), [race(42.2, 16)], cfg, weather_info=w_info, modality="PACE_ONLY")
    tue = next(s for s in found["schedule"] if s["date"] == TUESDAY.isoformat())
    # Hot sunny forecast must defer CALIBRATION_AET_60M to EASY_AEROBIC on Days 1-13
    assert tue["workout_type"] == "EASY_AEROBIC"

    # Direct Day-0 vs horizon _heat check on sunny forecast
    expected = compute_heat_adjustment(
        24.5, 14.5, hr_fallback_wbgt_c=22.3, shortwave_radiation_wm2=850.0, wind_speed_ms=1.0, indoor=False
    )
    assert expected["force_hr_fallback"] is True
    assert expected["wbgt_c"] >= 22.3
    assert "HR" in tue["summary"] or "Z2" in tue["intervals_icu_syntax"]
    # Direct _heat parity check with shortwave_radiation_wm2 + wind_speed_ms
    from types import SimpleNamespace
    fake_ctx = SimpleNamespace(treadmill=False, weather={sunny["date"]: sunny}, cfg=cfg, acclimation_pct=0.0)
    pct_th, hr_th = _heat(fake_ctx, MONDAY + timedelta(days=1), "THRESHOLD")
    pct_vo2, hr_vo2 = _heat(fake_ctx, MONDAY + timedelta(days=1), "VO2MAX")
    pct_str, _ = _heat(fake_ctx, MONDAY + timedelta(days=1), "EASY_STRIDES")
    assert hr_th is True and hr_vo2 is True
    assert pct_th == pytest.approx(expected["pace_penalty_pct"])
    assert pct_str == pytest.approx(expected["pace_penalty_pct"])
    assert pct_vo2 == pytest.approx(expected["pace_penalty_pct"] * 0.5)

    # Verify frontend binds #sysHeatThresh to heat_hr_fallback_wbgt_c
    root = Path(__file__).resolve().parent.parent
    assert "heat_hr_fallback_wbgt_c" in (root / "frontend" / "app.js").read_text(encoding="utf-8")
    assert "heat_hr_fallback_wbgt_c" in (root / "frontend" / "js" / "system.js").read_text(encoding="utf-8")
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "WBGT" in html and 'id="sysHeatThresh"' in html


@pytest.mark.parametrize("test_type,zone,quality", [("LTHR_30M", "Z4", 30.0), ("AET_DRIFT_60M", "Z2", 0.0)])
def test_a_booked_calibration_test_replaces_the_day_and_can_be_scored(test_type, zone, quality):
    # Pick a day with enough cap for full_min (LTHR_30M: 55m, AET_DRIFT_60M: 80m) under F2's strict limit_km rule.
    booked = TUESDAY if test_type == "LTHR_30M" else (MONDAY + timedelta(days=5))
    acts = history(booked, 60.0 if test_type == "AET_DRIFT_60M" else 50.0)
    cfg = EngineConfig(scheduled_calibration_test=normalize_scheduled_calibration_test(
        {"test_type": test_type, "scheduled_date": booked.isoformat()}))
    found = bundle(booked, acts, [race(42.2, 16)], cfg)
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


def test_workouts_to_push_returns_full_window_starting_tomorrow_when_completed():
    acts = history(MONDAY) + [run(MONDAY, 8.0)]
    done_bundle = bundle(MONDAY, acts, [race(42.2, 16)], EngineConfig(auto_schedule_assessments=False))
    assert done_bundle["adaptation"]["status"] == "COMPLETED_TODAY"
    pushed = workouts_to_push(done_bundle, 7)
    assert len(pushed) == 7
    assert pushed == done_bundle["schedule"][1:8]


def test_calibration_respects_limit_km_and_post_race_hold_across_14_days():
    # limit_km is populated on all 14 days
    base = bundle(MONDAY, history(MONDAY, 50.0), [race(42.2, 16)], EngineConfig(auto_schedule_assessments=False))
    assert all(d["limit_km"] is not None for d in base["daily_plan"]["days"])

    # Booking AET_DRIFT_60M on a future day (offset 3) where limit_km is too small rejects it.
    short_acts = history(MONDAY, 25.0)  # longest ~6.75 km -> cap ~7.4 km (~38 min < 60 min valid)
    target_day = MONDAY + timedelta(days=3)
    cfg_short = EngineConfig(
        scheduled_calibration_test=normalize_scheduled_calibration_test(
            {"test_type": "AET_DRIFT_60M", "scheduled_date": target_day.isoformat()}
        ),
        auto_schedule_assessments=False,
    )
    b_short = bundle(MONDAY, short_acts, [race(42.2, 16)], cfg_short)
    target_item = next(s for s in b_short["schedule"] if s["date"] == target_day.isoformat())
    assert target_item["workout_type"] != "CALIBRATION_AET_60M"

    # Booking LTHR_30M during ADR-0010 14-day hard hold (Day +10 after 42.2 km race) is blocked.
    race_day = MONDAY - timedelta(days=10)
    m_race = race(42.2, 0).model_copy(update={"race_id": "m_done", "race_date": race_day, "priority": "B"})
    acts_post = history(race_day, 60.0) + [run(race_day, 42.2, hard=True)]
    cfg_hold = EngineConfig(
        scheduled_calibration_test=normalize_scheduled_calibration_test(
            {"test_type": "LTHR_30M", "scheduled_date": MONDAY.isoformat()}
        ),
        auto_schedule_assessments=False,
    )
    b_hold = bundle(MONDAY, acts_post, [m_race], cfg_hold)
    assert b_hold["adaptation"]["adapted_type"] != "CALIBRATION_LTHR_30M"
    assert b_hold["schedule"][0]["workout_type"] != "CALIBRATION_LTHR_30M"


def test_schedule_syncs_day0_and_season_week0_after_cancel_or_downgrade():
    # Illness on Monday cancels today's run and keeps plan['days'][0] and season['weeks'][0] in sync.
    cfg = EngineConfig(auto_schedule_assessments=False)
    b_ok = bundle(MONDAY, history(MONDAY, 50.0), [race(42.2, 16)], cfg)
    b_bad = bundle(MONDAY, history(MONDAY, 50.0), [race(42.2, 16)], cfg,
                   wellness={MONDAY: {"hrv_rmssd": 35, "rhr": 62, "sleep_hours": 4.5}})
    if b_bad["adaptation"]["adapted_type"] == "REST":
        assert b_bad["daily_plan"]["days"][0]["kind"] == "REST"
        assert b_bad["daily_plan"]["days"][0]["km"] == 0.0
        assert b_bad["periodization"]["weeks"][0]["target_km"] <= b_ok["periodization"]["weeks"][0]["target_km"]
    # Hand-picked session cap uses race-free longest_recent_km (ignores recent 42.2 km race)
    race_day = MONDAY - timedelta(days=12)
    m_race = race(42.2, 0).model_copy(update={"race_id": "m_r", "race_date": race_day, "priority": "B"})
    acts_r = history(race_day, 50.0) + [run(race_day, 42.2, hard=True)]
    b_hand = bundle(MONDAY, acts_r, [m_race], EngineConfig(risk_tolerance="VERY_HIGH"), planned_type="EASY_AEROBIC")
    assert b_hand["adaptation"]["distance_km"] < 20.0


def _five_day_history(today, weekly_km=55.0):
    return [a for a in history(today, weekly_km) if a.activity_date.weekday() != 6]


def test_calibration_prompt_never_suggests_rest_day_and_accepting_schedules_test():
    # A 5-day runner whose AUTO weekday (Sun) is planned as REST by daily_plan.
    cfg = EngineConfig(
        auto_schedule_assessments=False,
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 100},
            "1": {"role": "AUTO", "max_duration_min": 100},
            "2": {"role": "AUTO", "max_duration_min": 100},
            "3": {"role": "AUTO", "max_duration_min": 60},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 240},
            "6": {"role": "AUTO", "max_duration_min": 200},
        },
    )
    races = [race(42.2, 16)]
    base = bundle(MONDAY, _five_day_history(MONDAY), races, cfg)
    rest_idx = next(
        i for i, d in enumerate(base["daily_plan"]["days"][:7])
        if d["kind"] == "REST" and cfg.day_constraints[str((MONDAY + timedelta(days=i)).weekday())]["role"] == "AUTO"
    )
    rest_d = MONDAY + timedelta(days=rest_idx)
    acts_on_rest = _five_day_history(rest_d)
    b_rest = bundle(rest_d, acts_on_rest, races, cfg)
    assert b_rest["daily_plan"]["days"][0]["kind"] == "REST"

    stale_zones = {**ZONES, "lt2_is_stale": True, "lt2_anchor_age_days": 110, "lt1_is_lower_bound": False}
    prompt = evaluate_calibration_test_prompt(
        stale_zones, b_rest["metrics"][-1], b_rest["adaptation"], b_rest["periodization"],
        races, cfg, acts_on_rest, today=rest_d, calibration_slots=b_rest["calibration_slots"],
    )
    assert prompt["available"] is True and prompt["status"] == "PROMPT"
    # Must NOT suggest today's planned REST day (even though its weekday constraint is AUTO with 200m cap).
    assert prompt["suggested_date"] != rest_d.isoformat()

    # Accepting the exact suggested date must actually schedule CALIBRATION_LTHR_30M (never REST).
    cfg_booked = replace(
        cfg,
        scheduled_calibration_test=normalize_scheduled_calibration_test(
            {"test_type": "LTHR_30M", "scheduled_date": prompt["suggested_date"]}
        ),
    )
    b_booked = bundle(rest_d, acts_on_rest, races, cfg_booked)
    booked_day = next(s for s in b_booked["schedule"] if s["date"] == prompt["suggested_date"])
    assert booked_day["workout_type"] == "CALIBRATION_LTHR_30M"
    prompt_booked = evaluate_calibration_test_prompt(
        stale_zones, b_booked["metrics"][-1], b_booked["adaptation"], b_booked["periodization"],
        races, cfg_booked, acts_on_rest, today=rest_d, calibration_slots=b_booked["calibration_slots"],
    )
    assert prompt_booked["status"] == "SCHEDULED" and prompt_booked["deferred"] is False


def test_calibration_prompt_flags_deferred_booking_on_rest_day_with_reschedule():
    cfg = EngineConfig(
        auto_schedule_assessments=False,
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 100},
            "1": {"role": "AUTO", "max_duration_min": 100},
            "2": {"role": "AUTO", "max_duration_min": 100},
            "3": {"role": "AUTO", "max_duration_min": 60},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 240},
            "6": {"role": "AUTO", "max_duration_min": 200},
        },
    )
    races = [race(42.2, 16)]
    base = bundle(MONDAY, _five_day_history(MONDAY), races, cfg)
    rest_idx = next(
        i for i, d in enumerate(base["daily_plan"]["days"][:7])
        if d["kind"] == "REST" and cfg.day_constraints[str((MONDAY + timedelta(days=i)).weekday())]["role"] == "AUTO"
    )
    rest_d = MONDAY + timedelta(days=rest_idx)
    acts = _five_day_history(rest_d)
    cfg_bad = replace(
        cfg,
        scheduled_calibration_test=normalize_scheduled_calibration_test(
            {"test_type": "LTHR_30M", "scheduled_date": rest_d.isoformat()}
        ),
    )
    b_bad = bundle(rest_d, acts, races, cfg_bad)
    assert b_bad["adaptation"]["adapted_type"] == "REST"
    stale_zones = {**ZONES, "lt2_is_stale": True, "lt2_anchor_age_days": 110, "lt1_is_lower_bound": False}
    prompt = evaluate_calibration_test_prompt(
        stale_zones, b_bad["metrics"][-1], b_bad["adaptation"], b_bad["periodization"],
        races, cfg_bad, acts, today=rest_d, calibration_slots=b_bad["calibration_slots"],
    )
    assert prompt["status"] == "SCHEDULED"
    assert prompt["deferred"] is True
    assert "rest" in prompt["deferred_reason"].lower()
    assert prompt["reschedule_date"] is not None and prompt["reschedule_date"] != rest_d.isoformat()

    # Moving to the suggested reschedule_date actually schedules CALIBRATION_LTHR_30M.
    cfg_moved = replace(
        cfg,
        scheduled_calibration_test=normalize_scheduled_calibration_test(
            {"test_type": "LTHR_30M", "scheduled_date": prompt["reschedule_date"]}
        ),
    )
    b_moved = bundle(rest_d, acts, races, cfg_moved)
    moved_day = next(s for s in b_moved["schedule"] if s["date"] == prompt["reschedule_date"])
    assert moved_day["workout_type"] == "CALIBRATION_LTHR_30M"


def test_calibration_prompt_returns_no_slot_when_caps_or_heat_block_all_days():
    races = [race(42.2, 16)]
    acts = history(MONDAY, 55.0)
    stale_zones = {**ZONES, "lt2_is_stale": True, "lt2_anchor_age_days": 110, "lt1_is_lower_bound": False}

    # Duration cap of 45m across the week is below LTHR_30M's 55m full protocol minimum -> NO_SLOT.
    cfg_short = EngineConfig(
        auto_schedule_assessments=False,
        day_constraints={str(i): {"role": "AUTO", "max_duration_min": 45} for i in range(7)},
    )
    b_short = bundle(MONDAY, acts, races, cfg_short)
    p_short = evaluate_calibration_test_prompt(
        stale_zones, b_short["metrics"][-1], b_short["adaptation"], b_short["periodization"],
        races, cfg_short, acts, today=MONDAY, calibration_slots=b_short["calibration_slots"],
    )
    assert p_short == {"available": False, "status": "NO_SLOT"}

    # Hot forecast across all 7 days defers calibration tests -> NO_SLOT.
    hot_days = [{"date": (MONDAY + timedelta(days=i)).isoformat(), **WARM} for i in range(8)]
    w_hot = {**WARM, "forecast_7d": hot_days, "forecast_5d": hot_days[:5]}
    cfg_ok = EngineConfig(auto_schedule_assessments=False)
    b_hot = bundle(MONDAY, acts, races, cfg_ok, weather_info=w_hot)
    p_hot = evaluate_calibration_test_prompt(
        stale_zones, b_hot["metrics"][-1], b_hot["adaptation"], b_hot["periodization"],
        races, cfg_ok, acts, today=MONDAY, calibration_slots=b_hot["calibration_slots"],
    )
    assert p_hot == {"available": False, "status": "NO_SLOT"}
