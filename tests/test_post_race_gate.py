"""Post-race recovery rules shared by the logged metrics and the forecasts (ADR-0010)."""

from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.models import ActivityIn, RaceGoal, WellnessDay
from backend.periodization import assemble_adaptation_bundle, build_14day_schedule, build_training_calendar
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.planner import evaluate_daily_adaptation
from backend.post_race import LongRace, gate_days, metric_fields
from backend.sanitizer import sanitize_activity
from backend.selector import SPEEDWORK_TYPES
from tests.test_audit_regressions import _run
from tests.test_long_run_continuity import _evaluate

RACE = date(2026, 5, 8)


def _logged(distance_km, days=20):
    cfg = EngineConfig()
    base = RACE - timedelta(days=2)
    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(days)]
    act = sanitize_activity(ActivityIn(
        activity_id="race", activity_date=RACE, sport_type="Run", name="Race",
        duration_min=distance_km * 6.0, distance_km=distance_km, raw_tss=distance_km * 5.0,
    ), cfg)
    goal = RaceGoal(race_id="r", name="Race", race_date=RACE, distance_km=distance_km, priority="B")
    return {date.fromisoformat(m["date"]): m for m in compute_daily_metrics(well, [act], cfg, races=[goal])}


@pytest.mark.parametrize("distance_km", [43.2, 56.0, 89.0])
def test_forecast_and_logged_gate_agree_every_day(distance_km):
    logged = _logged(distance_km)
    forecast_race = LongRace(RACE, gate_days(distance_km))
    for n in range(1, 17):
        d = RACE + timedelta(days=n)
        fields = metric_fields(forecast_race, d)
        assert {k: logged[d][k] for k in fields} == fields, f"day {n}"
        # A forecast started on any later day picks the same race back up.
        assert LongRace.from_metrics(logged[d], d) == forecast_race


def test_forecast_started_on_race_evening_knows_about_the_race():
    race_day_row = _logged(43.2)[RACE]
    race = LongRace.from_metrics(race_day_row, RACE)
    assert metric_fields(race, RACE + timedelta(days=1))["post_race_volume_cap_pct"] == 0.0


def test_marathon_gate_has_two_rest_days_then_eases():
    caps = [metric_fields(LongRace(RACE, gate_days(43.2)), RACE + timedelta(days=n))["post_race_volume_cap_pct"] for n in range(1, 9)]
    assert caps == [0.0, 0.0, 0.45, 0.45, 0.45, 0.70, 0.70, 1.0]


def test_row_without_race_date_falls_back_to_gate_day():
    row = {"post_race_recovery_active": True, "post_race_day": 3, "post_race_total_days": 7}
    assert LongRace.from_metrics(row, RACE + timedelta(days=3)) == LongRace(RACE, 7)
    assert LongRace.from_metrics({}, RACE) is None


def test_shorter_races_have_no_gate_or_hold():
    assert gate_days(21.1) == 0
    assert _logged(21.1)[RACE + timedelta(days=3)]["post_race_hard_hold"] is False


def _blocked(day_n):
    d = RACE + timedelta(days=day_n)
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    metrics = {**_logged(43.2)[d], "sys_acwr": 1.0, "mech_acwr": 1.0, "vert_acwr": 1.0, "loss_acwr": 1.0}
    adapted = evaluate_daily_adaptation(metrics, [metrics], "THRESHOLD", zones, cfg)
    return metrics, adapted


@pytest.mark.parametrize("day_n,held", [(8, True), (11, True), (14, True), (15, False)])
def test_hard_sessions_wait_fourteen_days(day_n, held):
    metrics, adapted = _blocked(day_n)
    assert metrics["post_race_recovery_active"] is False
    assert metrics["post_race_hard_hold"] is held
    reason = [t for t in adapted["triggers"] if "Recent long race" in t]
    assert bool(reason) is held
    if held:
        assert adapted["adapted_type"] == "EASY_AEROBIC"


def test_hold_blocks_race_pace_and_speedwork_but_not_an_easy_long_run():
    blocked = _evaluate("Build", post_race_hard_hold=True, post_race_hard_hold_until="2026-06-08")["blocked"]
    assert SPEEDWORK_TYPES | {"RACE_PACE_LONG"} <= set(blocked)
    assert "LONG_RUN" not in blocked
    assert not any("recent long race" in r for r in _evaluate("Build")["blocked"].values())


def test_forecasts_rest_two_days_and_hold_hard_sessions_after_a_race():
    today = date(2026, 7, 7)  # Tuesday
    race = RaceGoal(race_id="b", name="Marathon B", race_date=today + timedelta(days=5), distance_km=43.2, priority="B")
    goal = RaceGoal(race_id="a", name="Ultra A", race_date=today + timedelta(weeks=12), distance_km=56.0, priority="A")
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    days = [today - timedelta(days=i) for i in range(70, 0, -1)]
    acts = [
        sanitize_activity(_run(d, 16.0 if d.weekday() == 5 else 7.0, 90.0 if d.weekday() == 5 else 40.0), cfg)
        for d in days if d.weekday() not in (0, 4)
    ]
    well = [WellnessDay(day=d, hrv_rmssd=66.0, rhr=48.0, sleep_hours=7.8) for d in [*days, today]]
    metrics = compute_daily_metrics(well, acts, cfg, zones_info=zones, extend_to_today=True, today_ref=today)
    bundle = assemble_adaptation_bundle(
        today=today, sanitized=acts, metrics=metrics, zones=zones, deload={"recommended": False}, races=[race, goal],
        adherence={"compliance_throttle": False, "volume_scale": 1.0}, cfg_snap=cfg,
    )
    shared = dict(
        today_adaptation=bundle["adaptation"], zones_info=zones, modality=bundle["adaptation"]["modality"],
        current_ctl=float(metrics[-1]["ctl"]), target_race_distance_km=bundle["target_dist"],
        macrocycle_phase=bundle["active_phase"], cfg=cfg, daily_metrics=metrics, sanitized_activities=acts,
        state_vector=bundle["state_vec"], start_day=today, periodization=bundle["periodization"],
        races=[race, goal], precomputed_horizon=bundle["precomputed_horizon"],
    )
    schedule = {d["date"]: d["workout_type"] for d in build_14day_schedule(**shared)}
    calendar = {
        d["date"]: d["workout_type"]
        for w in build_training_calendar(weeks=5, past_weeks=0, **shared)["weeks"] for d in w["days"]
    }
    hard = SPEEDWORK_TYPES | {"RACE_PACE_LONG"}
    for plan in (schedule, calendar):
        assert plan[race.race_date.isoformat()] == "RACE_EXECUTION"
        for n in range(1, 15):
            d = (race.race_date + timedelta(days=n)).isoformat()
            if d in plan:
                assert plan[d] not in hard, f"day {n}"
                assert n > 2 or plan[d] == "REST", f"day {n}"
    later = [calendar.get((race.race_date + timedelta(days=n)).isoformat()) for n in range(15, 23)]
    assert hard & set(later), "hard sessions come back once the hold ends"
    week = next(w for w in bundle["periodization"]["weeks"] if w["start_date"] == "2026-07-20")
    assert "no hard sessions until after 2026-07-26" in week["key_sessions"]
