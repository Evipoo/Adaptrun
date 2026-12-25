"""Post-race recovery rules shared by the logged metrics and the forecasts (ADR-0010)."""

from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.models import ActivityIn, RaceGoal, WellnessDay
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.planner import evaluate_daily_adaptation
from backend.post_race import LongRace, gate_days, metric_fields
from backend.sanitizer import sanitize_activity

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


def test_midweek_marathon_day3_is_easy_post_race_recovery_in_plan_and_adaptation():
    from backend.daily_plan import _step, _Athlete, _daily_managed_schedule
    from backend.allowance import Comeback, DayFacts, start
    from tests.daily_plan_helpers import MONDAY, ZONES, bundle, history, run

    wed = MONDAY + timedelta(days=2)
    sat = wed + timedelta(days=3)
    m_race = RaceGoal(race_id="m_mid", name="Midweek Marathon", race_date=wed, distance_km=42.2, priority="A")
    acts = history(wed, weekly_km=60.0, days=84) + [run(wed, 42.2, hard=True)]
    b = bundle(sat, acts, [m_race], EngineConfig(auto_schedule_assessments=False))
    assert b["daily_plan"]["days"][0]["kind"] == "EASY"
    assert b["daily_plan"]["days"][0]["code"] == "RACE_RECOVERY"
    assert b["adaptation"]["adapted_type"] == "EASY_AEROBIC"
    assert b["adaptation"]["status"] == "POST_RACE_RECOVERY"
    # Day +1/+2 mandatory rest keeps RACE_RECOVERY (not REST_SAFETY).
    b_d1 = bundle(wed + timedelta(days=1), acts, [m_race], EngineConfig(auto_schedule_assessments=False))
    assert b_d1["daily_plan"]["days"][0]["kind"] == "REST"
    assert b_d1["daily_plan"]["days"][0]["code"] == "RACE_RECOVERY"

    # W-01: 10-day ILLNESS ending on the final post-race day retains Comeback(0.60, 21, easy_only=7).
    post_race_end = wed + timedelta(days=18)
    managed = set(_daily_managed_schedule([m_race], ()))
    assert post_race_end in managed and post_race_end + timedelta(days=1) not in managed
    ath = _Athlete(start(50.0, "NORMAL", 20.0))
    for i in range(9, -1, -1):
        d = post_race_end - timedelta(days=i)
        _step(ath, [m_race], managed, d, 0.0, 0.0, 0.0, DayFacts(medical=True, race_managed=True), 60.0, 0.0)
    assert ath.allowance.days_off == 10
    assert ath.allowance.comeback is None
    from backend.allowance import resume
    resumed = resume(ath.allowance)
    assert resumed.comeback == Comeback(0.60, 21, easy_only_days=7)
