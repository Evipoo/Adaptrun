import pytest

from backend.models import RaceGoal
from backend.race_need import normalize_ambition, race_need


def _need(km, **extra):
    return race_need(RaceGoal(race_id="r", name="R", race_date="2027-04-18", distance_km=km, **extra))


@pytest.mark.parametrize("km, ambition, peak, longest, protected", [
    (5.0, "FINISH", 20.0, 8.0, 0.0),
    (5.0, "STRONG", 35.0, 12.0, 0.0),
    (5.0, "TIME", 50.0, 15.0, 0.0),
    (10.0, "STRONG", 40.0, 13.0, 0.0),
    (12.0, "FINISH", 26.8, 11.1, 0.0),
    (21.1, "STRONG", 50.0, 19.0, 0.0),
    (21.1, "TIME", 70.0, 22.0, 22.0),
    (42.2, "FINISH", 55.0, 24.8, 24.8),
    (42.2, "TIME", 85.0, 32.0, 25.0),
    (60.0, "STRONG", 80.0, 32.0, 25.0),
    (100.0, "TIME", 110.0, 35.0, 25.0),
])
def test_ambition_table(km, ambition, peak, longest, protected):
    need = _need(km, ambition=ambition)
    assert (need.peak_km, need.long_km, need.protected_long_km) == (peak, longest, protected)


@pytest.mark.parametrize("km, minutes, peak, longest", [
    (42.2, 175, 100.0, 32.0), (42.2, 195, 89.0, 32.0), (42.2, 225, 80.0, 31.3),
    (42.2, 255, 68.0, 29.6), (42.2, 285, 64.0, 28.8),
    (21.1, 82, 80.0, 22.0), (21.1, 105, 56.0, 19.9), (21.1, 150, 35.0, 15.8),
])
def test_goal_time_replaces_the_peak_and_interpolates_the_long_run(km, minutes, peak, longest):
    need = _need(km, ambition="FINISH", goal_time_min=minutes)
    assert (need.peak_km, need.long_km, need.source) == (peak, longest, "GOAL_TIME")


def test_long_run_caps_and_smooth_goal_time_curve():
    # 5K and 10K long runs are >= race distance (not crushed by 0.90 * distance)
    assert _need(5.0, ambition="STRONG").long_km >= 5.0
    assert _need(10.0, ambition="STRONG").long_km >= 10.0
    # 26 km race caps long_km <= 0.90 * 26 = 23.4 km
    assert _need(26.0, ambition="TIME").long_km <= 23.4
    # target_peak_km = 40 caps both long_km and protected_long_km <= 0.45 * 40 = 18.0 km
    capped = _need(42.2, target_peak_km=40.0)
    assert capped.long_km <= 18.0 and capped.protected_long_km <= 18.0
    # 89:59 vs 90:00 HM has no cliff
    fast = _need(21.1, goal_time_min=89.983)
    slow = _need(21.1, goal_time_min=90.0)
    assert abs(fast.peak_km - slow.peak_km) < 1.0
    # HM goal-time sweep (99.9m -> 100.0m, 130.3m -> 130.35m) has no discrete snap
    hm_a, hm_b = _need(21.1, goal_time_min=99.9), _need(21.1, goal_time_min=100.0)
    assert abs(hm_a.protected_long_km - hm_b.protected_long_km) < 1.0
    hm_c, hm_d = _need(21.1, goal_time_min=130.30), _need(21.1, goal_time_min=130.35)
    assert abs(hm_c.long_km - hm_d.long_km) < 1.0
    # Distance ramp around 25 km has no binary protected_long_km jump
    d_lo, d_hi = _need(24.9, ambition="STRONG"), _need(25.1, ambition="STRONG")
    assert abs(d_hi.protected_long_km - d_lo.protected_long_km) < 2.0


def test_goal_time_is_ignored_where_there_is_no_table():
    assert _need(50.0, goal_time_min=300).source == "AMBITION"


def test_the_athletes_own_peak_wins():
    need = _need(42.2, goal_time_min=235, target_peak_km=58.0)
    assert (need.peak_km, need.source) == (58.0, "ATHLETE")


def test_old_races_default_to_run_strongly():
    assert normalize_ambition(None) == normalize_ambition("nonsense") == "STRONG"
    assert _need(42.2).peak_km == 70
