"""Long-run-first progression for A/B races of 42 km or more (ADR-0009)."""

from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.horizon_optimizer import _estimate_fast_day_load
from backend.long_run import (
    LongRunSettings,
    apply_long_run,
    long_run_context,
    long_run_settings,
    reference_from_history,
    reference_km,
    training_runs,
)
from backend.models import RaceGoal
from backend.periodization import build_periodization_plan
from backend.physiology import estimate_lthr_and_zones
from backend.selector import allocate_day_target_km, evaluate_day_candidates, select_optimal_workout
from tests.test_long_run_continuity import SATURDAY, _inputs

TODAY = date(2026, 12, 21)  # a Monday
B_RACE = RaceGoal(race_id="b", name="Coast", race_date=date(2027, 2, 12), distance_km=43.2, priority="B")
A_RACE = RaceGoal(race_id="a", name="Ultra", race_date=date(2027, 4, 4), distance_km=56.0, priority="A")
ZONES = estimate_lthr_and_zones([], [], EngineConfig())


def _metrics(long_km=14.0, today=TODAY, days=120, races=()):
    rows = []
    for back in range(days, 0, -1):
        d = today - timedelta(days=back)
        km = {5: long_km, 4: 0.0}.get(d.weekday(), 5.5)
        km = next((r.distance_km for r in races if r.race_date == d), km)
        rows.append({"date": d.isoformat(), "run_km": km, "today_max_run_km": km, "run_tss": km * 6.5,
                     "tss": km * 6.5, "state_tag": "NORMAL"})
    return rows


def _plan(races=(A_RACE, B_RACE), metrics=None, today=TODAY, **kw):
    return build_periodization_plan(
        list(races), daily_metrics=metrics if metrics is not None else _metrics(today=today), today=today,
        long_run_limits=kw.pop("limits", LongRunSettings(z2_sec_km=390.0)), **kw,
    )


def _week(plan, monday):
    return next(w for w in plan["weeks"] if w["start_date"] == monday.isoformat())


def test_long_run_grows_by_at_most_ten_percent_and_races_never_raise_it():
    metrics = _metrics()
    plan = _plan(metrics=metrics)
    runs = training_runs(metrics, {A_RACE.race_date, B_RACE.race_date})
    grew = 0
    for w in plan["weeks"]:
        if not w["long_run_km"]:
            continue
        day = date.fromisoformat(w["long_run_date"])
        ref = max(reference_km(runs, day), w["long_run_floor_km"] or 0.0)
        assert w["long_run_km"] <= 1.10 * ref + 1e-6, w["start_date"]
        assert w["long_run_km"] <= min(35.0, 0.45 * w["target_km"]) + 1e-6
        grew += w["long_run_km"] > ref
        runs[day] = w["long_run_km"]
    assert grew >= 4


def test_weeks_around_races_follow_the_table():
    plan = _plan()
    before = _week(plan, date(2027, 2, 1))
    assert before["long_run_limit"] == "pre_race"
    assert _week(plan, date(2027, 2, 8))["long_run_km"] == 0.0   # B-race week
    assert _week(plan, date(2027, 2, 15))["long_run_km"] == 0.0  # post-race recovery
    first, second = _week(plan, date(2027, 2, 22)), _week(plan, date(2027, 3, 1))
    held = first["long_run_floor_km"]
    assert held < 30.0 and second["long_run_floor_km"] == held   # not the 43.2 km race
    assert first["long_run_km"] == pytest.approx(0.80 * held, abs=0.1)
    assert second["long_run_km"] == pytest.approx(held, abs=0.1)
    taper = [_week(plan, date(2027, 3, d)) for d in (15, 22)]
    assert [w["base_phase"] for w in taper] == ["Taper", "Taper"]
    assert taper[0]["long_run_km"] > taper[1]["long_run_km"] > 0.0
    assert _week(plan, date(2027, 3, 29))["long_run_km"] == 0.0


def test_planned_recovery_shortens_the_long_run():
    plan = _plan(races=[A_RACE], athlete_recovery={"start": TODAY.isoformat(), "trigger": "ATHLETE"})
    recovering = [w for w in plan["weeks"] if w["long_run_date"] in w["recovery_days"] and w["long_run_km"]]
    assert recovering and all(w["long_run_limit"] in ("recovery", "taper", "week_share") for w in recovering)


def test_missed_long_run_is_never_made_up():
    done, missed = _metrics(), _metrics()
    for row in missed:
        if row["date"] == (TODAY - timedelta(days=2)).isoformat() or row["today_max_run_km"] == 14.0:
            row["today_max_run_km"] = min(row["today_max_run_km"], 10.0)
    assert _plan(metrics=missed)["weeks"][0]["long_run_km"] < _plan(metrics=done)["weeks"][0]["long_run_km"]


@pytest.mark.parametrize("race", [
    RaceGoal(race_id="h", name="Half", race_date=date(2027, 4, 4), distance_km=21.1, priority="A"),
    RaceGoal(race_id="c", name="Fun", race_date=date(2027, 4, 4), distance_km=56.0, priority="C"),
])
def test_other_plans_are_unchanged(race):
    plan = _plan(races=[race])
    assert all(w["long_run_km"] is None for w in plan["weeks"])
    assert plan["long_run_outlook"]["warnings"] == [] and not plan["long_run_outlook"]["applies"]
    state, _ = _inputs()
    before = {**state["week_progress"]}
    apply_long_run(state, SATURDAY, long_run_context(TODAY, plan), 20.0)
    assert state["week_progress"] == before and state["max_run_30d_km"] == 14.0


def test_progression_starts_24_weeks_out():
    far = RaceGoal(race_id="f", name="Far", race_date=TODAY + timedelta(weeks=40), distance_km=42.2, priority="A")
    plan = _plan(races=[far])
    applies = [w["long_run_km"] is not None for w in plan["weeks"]]
    assert applies[:15] == [False] * 15 and all(applies[17:40])


def test_day_limit_caps_the_long_run_and_is_reported():
    cfg = EngineConfig()
    cfg.day_constraints = {**cfg.day_constraints, "5": {"role": "PIN_LONG_RUN", "max_duration_min": 90}}
    plan = _plan(limits=LongRunSettings(cfg=cfg, z2_sec_km=390.0))
    assert max(w["long_run_km"] or 0.0 for w in plan["weeks"]) <= 90 * 60 / 390.0
    assert any("Saturday limit of 90 minutes" in w for w in plan["long_run_outlook"]["warnings"])


def test_long_run_day_follows_the_athletes_pin():
    cfg = EngineConfig()
    cfg.day_constraints = {**cfg.day_constraints, "5": {"role": "AUTO", "max_duration_min": 60},
                           "6": {"role": "PIN_LONG_RUN", "max_duration_min": 180}}
    day, minutes = long_run_settings(cfg, ZONES).day_for_week(TODAY)
    assert day.weekday() == 6 and minutes == 180


def test_out_of_reach_race_is_reported_with_both_distances():
    outlook = _plan()["long_run_outlook"]
    coast = next(r for r in outlook["races"] if r["name"] == "Coast")
    assert coast["out_of_reach"] == (43.2 > 2 * coast["longest_run_km"])
    short = _plan(metrics=_metrics(long_km=8.0))["long_run_outlook"]
    text = next(w for w in short["warnings"] if w.startswith("Coast is 43.2 km"))
    assert f"{next(r for r in short['races'] if r['name'] == 'Coast')['longest_run_km']:.1f} km" in text


def test_volume_returns_in_steps_whether_the_race_is_planned_or_already_run():
    planned = [_week(_plan(), date(2027, m, d))["target_km"] for m, d in ((2, 15), (2, 22), (3, 1), (3, 8))]
    assert planned == sorted(planned)
    assert all(b <= 1.35 * a for a, b in zip(planned, planned[1:]))
    monday = date(2027, 2, 22)
    live = _plan(today=monday, metrics=_metrics(today=monday, races=[B_RACE]))
    pre_race_km = 14.0 + 5 * 5.5
    # The fixture trains through its post-race week, so recovery debt may cut the first step further.
    assert live["weeks"][0]["target_km"] <= 0.68 * pre_race_km + 0.1
    assert [w["target_km"] for w in live["weeks"][1:3]] == pytest.approx([0.80 * pre_race_km, 0.92 * pre_race_km], abs=0.1)
    assert live["weeks"][0]["long_run_floor_km"] == 14.0
    assert live["weeks"][0]["long_run_km"] <= 0.80 * 14.0
    assert live["weeks"][1]["long_run_km"] == 14.0


def test_simulator_reference_leaves_out_races():
    day = date(2027, 2, 27)
    hist = [0.0] * 30
    hist[-(day - B_RACE.race_date).days] = 43.2
    hist[-21] = 10.8
    assert reference_from_history(hist, day, [B_RACE.race_date]) == 10.8
    assert reference_from_history(hist, day, []) == 43.2


def _state(km=20.0, longest=19.0, floor=0.0, **metrics):
    state, today = _inputs(longest=longest, **metrics)
    context = {"km": km, "date": SATURDAY, "floor_km": floor, "race_dates": []}
    apply_long_run(state, SATURDAY, context, longest)
    return state, today


def _candidates(state, today, day=SATURDAY, phase="Build"):
    return evaluate_day_candidates(day, state, today, [today], ZONES, EngineConfig(),
                                   target_race_distance_km=56.0, macrocycle_phase=phase, week_target_km=44.0)


@pytest.mark.parametrize("wtype", ["LONG_RUN", "RACE_PACE_LONG"])
def test_both_long_run_types_use_the_planned_distance(wtype):
    state, _ = _state()
    zones = {z["zone"]: z for z in ZONES["zones"]}
    assert allocate_day_target_km(wtype, state["week_progress"]) == 20.0
    assert _estimate_fast_day_load(wtype, 240, state["week_progress"], zones, 21.85)[1] == pytest.approx(20.0, abs=0.6)


def test_planned_distance_is_held_to_what_was_actually_run():
    state, _ = _state(km=20.0, longest=12.0)
    assert state["week_progress"]["long_run_km"] == 13.2
    state, today = _state(km=18.0, longest=12.0, floor=18.0)  # second week back after a race
    assert state["week_progress"]["long_run_km"] == 18.0
    assert _candidates(state, today)["max_single_session_km"] == pytest.approx(18.0 * 1.15)


def test_long_run_is_reserved_before_other_days():
    wed = SATURDAY - timedelta(days=3)
    progress = {"target_km": 44.0, "completed_km": 12.0, "remaining_km": 32.0,
                "remaining_roles": ["AUTO", "AUTO", "PIN_LONG_RUN", "AUTO"]}
    state = {"week_progress": dict(progress), "stimulus_recency": {"days_since_long_run": 4}}
    apply_long_run(state, wed, {"km": 20.0, "date": SATURDAY, "floor_km": 0.0, "race_dates": []}, 19.0)
    assert state["week_progress"]["long_run_pending"] is True
    easy = allocate_day_target_km("EASY_AEROBIC", state["week_progress"])
    assert easy < allocate_day_target_km("EASY_AEROBIC", progress)
    assert 12.0 + 20.0 + 3 * easy <= 1.05 * 44.0
    # Already done earlier this week: nothing is held back twice.
    state["stimulus_recency"]["days_since_long_run"] = 1
    apply_long_run(state, wed, {"km": 20.0, "date": SATURDAY, "floor_km": 0.0, "race_dates": []}, 19.0)
    assert state["week_progress"]["long_run_pending"] is False


def test_medium_long_then_second_quality_give_way_in_a_full_week():
    thu = SATURDAY - timedelta(days=2)

    def blocked(completed, days_since_quality=2):
        state, today = _inputs()
        state["stimulus_recency"]["days_since_high_intensity"] = days_since_quality
        state["week_progress"] = {"target_km": 44.0, "completed_km": completed, "remaining_km": 44.0 - completed,
                                  "remaining_roles": ["AUTO", "PIN_LONG_RUN", "AUTO"]}
        apply_long_run(state, thu, {"km": 17.0, "date": SATURDAY, "floor_km": 0.0, "race_dates": []}, 17.0)
        return _candidates(state, {**today, "date": thu.isoformat()}, day=thu)["blocked"]

    assert not {"MEDIUM_LONG_RUN", "THRESHOLD"} & set(blocked(10.0))
    assert "MEDIUM_LONG_RUN" in blocked(17.0) and "THRESHOLD" not in blocked(17.0)
    assert {"MEDIUM_LONG_RUN", "THRESHOLD"} <= set(blocked(21.0))
    assert "gives way" not in blocked(21.0, days_since_quality=9).get("THRESHOLD", "")  # the first one stays


def test_weeks_without_a_long_run_block_it_and_safety_gates_still_win():
    state, today = _state(km=0.0)
    assert {"LONG_RUN", "RACE_PACE_LONG"} <= set(_candidates(state, today)["blocked"])
    state, today = _state(state_tag="ILLNESS")
    out = select_optimal_workout(SATURDAY, state, today, [today], ZONES, EngineConfig(),
                                 target_race_distance_km=56.0, macrocycle_phase="Build", week_target_km=44.0)
    assert out["adapted_type"] == "REST"


def test_very_low_risk_tolerance_couples_long_run_step_to_frandsen_cap():
    """Item 2: VERY_LOW (1.08x) caps ADR-0009 long-run planning, context, and apply_long_run consistently."""
    metrics = _metrics(long_km=15.0)
    p_vlow = _plan(metrics=metrics, risk_tolerance="VERY_LOW")
    p_norm = _plan(metrics=metrics, risk_tolerance="NORMAL")

    assert p_vlow["long_run_outlook"]["step_mult"] == pytest.approx(1.08)
    assert p_norm["long_run_outlook"]["step_mult"] == pytest.approx(1.10)
    assert p_vlow["weeks"][0]["long_run_km"] == pytest.approx(16.2, abs=0.05)  # floor1(1.08 * 15.0)
    assert p_norm["weeks"][0]["long_run_km"] == pytest.approx(16.5, abs=0.05)  # floor1(1.10 * 15.0)

    ctx_vlow = long_run_context(TODAY, p_vlow)
    assert ctx_vlow["step_mult"] == pytest.approx(1.08)
    state, _ = _inputs(longest=15.0)
    apply_long_run(state, SATURDAY, ctx_vlow, 15.0)
    assert state["week_progress"]["long_run_km"] == pytest.approx(16.2, abs=0.05)
