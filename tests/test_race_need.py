import pytest

from backend.models import RaceGoal
from backend.race_need import normalize_ambition, race_need


def _need(km, **extra):
    return race_need(RaceGoal(race_id="r", name="R", race_date="2027-04-18", distance_km=km, **extra))


@pytest.mark.parametrize("km, ambition, peak, longest, protected", [
    (10.0, "STRONG", 40, 13, 0), (12.0, "FINISH", 25, 10, 0), (21.1, "STRONG", 50, 19, 0), (21.1, "TIME", 70, 22, 22),
    (42.2, "FINISH", 55, 27, 25), (42.2, "TIME", 85, 32, 25), (50.0, "STRONG", 80, 32, 25), (100.0, "TIME", 110, 35, 25),
])
def test_ambition_table(km, ambition, peak, longest, protected):
    need = _need(km, ambition=ambition)
    assert (need.peak_km, need.long_km, need.protected_long_km) == (peak, longest, protected)


@pytest.mark.parametrize("km, minutes, peak, longest", [
    (42.2, 179, 100, 32), (42.2, 180, 89, 32), (42.2, 235, 80, 32), (42.2, 255, 68, 30), (42.2, 300, 64, 30),
    (21.1, 89, 80, 22), (21.1, 100, 56, 19), (21.1, 150, 35, 16),
])
def test_goal_time_replaces_the_peak_and_picks_the_nearest_long_run(km, minutes, peak, longest):
    need = _need(km, ambition="FINISH", goal_time_min=minutes)
    assert (need.peak_km, need.long_km, need.source) == (peak, longest, "GOAL_TIME")


def test_goal_time_is_ignored_where_there_is_no_table():
    assert _need(50.0, goal_time_min=300).source == "AMBITION"


def test_the_athletes_own_peak_wins():
    need = _need(42.2, goal_time_min=235, target_peak_km=58.0)
    assert (need.peak_km, need.source) == (58.0, "ATHLETE")


def test_old_races_default_to_run_strongly():
    assert normalize_ambition(None) == normalize_ambition("nonsense") == "STRONG"
    assert _need(42.2).peak_km == 70
