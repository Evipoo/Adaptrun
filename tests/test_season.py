"""The season decides phases, tapers and race recovery; the daily plan supplies the distances."""

from datetime import timedelta

import pytest

from backend.config import EngineConfig
from tests.daily_plan_helpers import MONDAY, bundle, history, race


def _season(races, weekly_km=50.0, cfg=None, **kwargs):
    return bundle(MONDAY, history(MONDAY, weekly_km), races, cfg or EngineConfig(), **kwargs)["periodization"]


def test_a_long_ultra_gets_a_longer_taper_and_recovery():
    ultra = race(89.0, 20, elevation_gain_m=1150.0, elevation_loss_m=1850.0)
    tune_up = race(56.0, 11, elevation_gain_m=1100.0, elevation_loss_m=1100.0).model_copy(update={"race_id": "b", "priority": "B"})
    season = _season([tune_up, ultra], 60.0)
    phases = [w["phase"] for w in season["weeks"]]
    taper = [w["target_km"] for w in season["weeks"] if w["phase"] == "Taper"]
    assert len(taper) == 3 and taper == sorted(taper, reverse=True)
    assert phases.count("Post-Race Recovery") == 3 and phases.count("Post-B-Race Recovery") == 1
    assert season["target_race_course_profile"] == "DOWNHILL"
    build = max(season["weeks"], key=lambda w: w["target_loss_m"])
    assert build["target_loss_m"] > build["target_vert_m"] > 0


def test_no_recovery_week_is_booked_ahead():
    weeks = _season([race(42.2, 20)])["weeks"][:16]
    assert {w["plan_mode"] for w in weeks} == {"build"}
    km = [w["target_km"] for w in weeks[1:]]
    assert all(b >= 0.93 * a for a, b in zip(km, km[1:])), km


def test_how_far_ahead_you_look_does_not_change_the_near_weeks():
    near = [_season([race(42.2, 14)], horizon_weeks=n)["weeks"][:12] for n in (16, 52)]
    for a, b in zip(*near):
        assert (a["phase"], a["target_km"], a["long_run_km"]) == (b["phase"], b["target_km"], b["long_run_km"])


def test_your_weekly_time_limit_caps_the_season():
    free, capped = _season([race(42.2, 20)]), _season([race(42.2, 20)], cfg=EngineConfig(max_weekly_run_hours=5.0))
    assert capped["peak_projected_km"] <= capped["weekly_time_budget_km"] + 0.5 < free["peak_projected_km"]


@pytest.mark.parametrize("tolerance", ["VERY_LOW", "NORMAL", "VERY_HIGH"])
def test_higher_risk_tolerance_never_lowers_the_peak(tolerance):
    base = _season([race(42.2, 20)], cfg=EngineConfig(risk_tolerance="VERY_LOW"))
    assert _season([race(42.2, 20)], cfg=EngineConfig(risk_tolerance=tolerance))["peak_projected_km"] >= base["peak_projected_km"]


def test_race_week_starts_on_the_monday_before_the_race():
    season = _season([race(21.1, 3)])
    assert season["weeks"][3]["phase"].startswith("Race Week")
    assert season["weeks"][3]["start_date"] == (MONDAY + timedelta(weeks=3)).isoformat()
