"""C (train-through) races: no taper, no lift to later training, and recovery weeks only from 40 km."""

from datetime import date, timedelta

import pytest

from backend.allowance import RECENT_DAYS, DayFacts, finish_day, start
from backend.config import EngineConfig
from backend.long_run import post_race_recovery_weeks
from backend.models import RaceGoal
from backend.season import build_season
from tests.daily_plan_helpers import MONDAY, follow, history, plan, race, run, weekly

TODAY = date(2026, 12, 26)
FRIDAY, SUNDAY = date(2027, 2, 12), date(2027, 2, 14)
A_RACE = RaceGoal(race_id="a", name="A", race_date=date(2027, 4, 4), distance_km=56.0, priority="A")


def _other(day, km=43.0, priority="C", race_id="other"):
    return RaceGoal(race_id=race_id, name=race_id, race_date=day, distance_km=km, priority=priority)


def _season(races, tolerance="NORMAL", today=TODAY, acts=None):
    return plan(today, acts or history(today, 38.0), [*races, A_RACE], EngineConfig(risk_tolerance=tolerance))


def _peak(result):
    return result["need"]["outlook"]["peak_week_km"]


@pytest.mark.parametrize("tolerance", ["VERY_LOW", "NORMAL", "VERY_HIGH"])
@pytest.mark.parametrize("day, km", [(FRIDAY, 43.0), (SUNDAY, 43.0), (FRIDAY, 70.0)])
def test_a_long_c_race_does_not_lift_the_forecast_peak(tolerance, day, km):
    without, with_c = _season([], tolerance), _season([_other(day, km)], tolerance)
    assert _peak(with_c) <= _peak(without)
    assert max(w["high_km"] for w in with_c["forecast"]) <= max(w["high_km"] for w in without["forecast"])


@pytest.mark.parametrize("tolerance", ["VERY_LOW", "VERY_HIGH"])
def test_a_followed_season_peaks_no_higher_with_a_long_c_race(tolerance):
    """Rebuilt every morning, so the race also passes through the logged history."""
    cfg, target = EngineConfig(risk_tolerance=tolerance), race(56.0, 14)
    c_race = _other(MONDAY + timedelta(weeks=6, days=4))
    without = weekly(follow(cfg, [target], 12, weekly_km=38.0))
    with_c = weekly(follow(cfg, [c_race, target], 12, weekly_km=38.0))
    assert max(with_c) <= max(without)


def test_a_logged_c_race_does_not_raise_the_refill():
    day_after = FRIDAY + timedelta(days=1)
    trained = [a for a in history(day_after, 38.0) if a.activity_date != FRIDAY]
    without = _season([], today=day_after, acts=trained)["allowance"]["refill_per_day"]
    with_c = _season([_other(FRIDAY)], today=day_after, acts=trained + [run(FRIDAY, 43.0, hard=True)])
    assert with_c["allowance"]["refill_per_day"] <= 1.02 * without


def test_a_c_race_has_no_taper():
    without, with_c, with_b = _season([]), _season([_other(FRIDAY)]), _season([_other(FRIDAY, priority="B")])
    race_week = (FRIDAY - timedelta(days=FRIDAY.weekday())).isoformat()

    def before(result):
        return [w["high_km"] for w in result["forecast"] if w["week_start"] < race_week]

    def race_week_km(result):
        return next(w["high_km"] for w in result["forecast"] if w["week_start"] == race_week)

    assert before(with_c) == before(without)
    assert race_week_km(with_c) > 1.5 * race_week_km(with_b)


@pytest.mark.parametrize("km, weeks", [(10.0, 0), (30.0, 0), (39.9, 0), (40.0, 2), (56.0, 2), (89.0, 3)])
def test_c_races_get_recovery_weeks_only_from_40_km(km, weeks):
    assert post_race_recovery_weeks(_other(FRIDAY, km)) == weeks
    phases = [w["phase"] for w in build_season([_other(FRIDAY, km), A_RACE], TODAY, [], EngineConfig())["weeks"]]
    assert phases.count("Post-C-Race Recovery") == weeks


@pytest.mark.parametrize("day", [FRIDAY, SUNDAY])
def test_volume_steps_back_up_after_a_long_c_race(day):
    monday = day - timedelta(days=day.weekday())
    by_week = {w["week_start"]: w["high_km"] for w in _season([_other(day)], "VERY_HIGH")["forecast"]}
    before, *after = [by_week[(monday + timedelta(weeks=i)).isoformat()] for i in (-1, 1, 2, 3)]
    assert after[0] < 0.6 * before and after[0] < after[1] < 0.9 * before
    assert after[1] < after[2] <= 1.05 * before


def test_recovery_after_a_c_race_does_not_shorten_the_days_before_it():
    def days(km):
        # A 39 km race has no recovery weeks, so any difference beforehand comes from them.
        today = SUNDAY - timedelta(days=6)
        return [(d["kind"], d["km"]) for d in _season([_other(SUNDAY, km)], today=today)["days"][:6]]

    assert days(43.0) == days(39.0)


def test_racing_short_every_week_is_not_mistaken_for_less_training():
    def weekly_races(priority):
        return [_other(TODAY + timedelta(days=1 + 7 * i), 10.0, priority, f"r{i}") for i in range(12)]

    # Short B races have no race rules either, so both seasons should come out the same.
    assert _peak(_season(weekly_races("C"))) == pytest.approx(_peak(_season(weekly_races("B"))), abs=0.5)


def test_a_c_race_costs_its_full_load_but_adds_one_normal_day_to_the_averages():
    state = start(50.0, "NORMAL", 17.0)
    ordinary, raced = finish_day(state, 390.0), finish_day(state, 390.0, DayFacts(train_through=True))
    assert ordinary.refill > 1.2 * state.refill
    assert raced.refill <= 1.01 * state.refill
    assert raced.fatigue == ordinary.fatigue and raced.balance < 0.0
    for _ in range(RECENT_DAYS):
        raced = finish_day(raced, 50.0, need=50.0)
    assert raced.refill == pytest.approx(50.0, rel=0.02)
