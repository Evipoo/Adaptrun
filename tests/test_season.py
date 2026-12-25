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
    assert phases.count("Post-Race Recovery") == 3 and phases.count("Post-B-Race Recovery") == 2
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


def test_taper_week2_stays_below_taper_week1_when_re_evaluated_mid_taper():
    from backend.models import WellnessDay
    from backend.physiology import compute_daily_metrics
    from backend.schedule import assemble_adaptation_bundle
    from tests.daily_plan_helpers import ZONES, run

    cfg = EngineConfig()
    goal = race(42.2, 2)
    acts_wk1 = history(MONDAY, 65.0)
    first = min(a.activity_date for a in acts_wk1)
    days_wk1 = [WellnessDay(day=first + timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range((MONDAY - first).days + 1)]
    m_wk1 = compute_daily_metrics(days_wk1, acts_wk1, cfg, zones_info=ZONES, extend_to_today=True, races=[goal], today_ref=MONDAY)
    b_wk1 = assemble_adaptation_bundle(MONDAY, acts_wk1, m_wk1, ZONES, [goal], {}, cfg)
    tw1 = b_wk1["periodization"]["weeks"][0]
    tw2_proj = b_wk1["periodization"]["weeks"][1]

    # Log taper week 1's reduced runs and re-evaluate on Monday of taper week 2
    next_mon = MONDAY + timedelta(days=7)
    acts_wk2 = list(acts_wk1) + [run(MONDAY + timedelta(days=i), 7.5, i == 1) for i in (0, 1, 2, 3, 5)]
    days_wk2 = [WellnessDay(day=first + timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range((next_mon - first).days + 1)]
    m_wk2 = compute_daily_metrics(days_wk2, acts_wk2, cfg, zones_info=ZONES, extend_to_today=True, races=[goal], today_ref=next_mon)
    b_wk2 = assemble_adaptation_bundle(next_mon, acts_wk2, m_wk2, ZONES, [goal], {}, cfg)
    tw2 = b_wk2["periodization"]["weeks"][0]

    assert tw1["phase"] == tw2["phase"] == "Taper"
    assert tw2["volume_multiplier"] <= tw1["volume_multiplier"] - 0.09
    assert tw2["volume_multiplier"] == pytest.approx(tw2_proj["volume_multiplier"], abs=0.01)
    assert tw2["target_km"] < tw1["target_km"]


def test_s3_5k_a_race_has_no_recovery_weeks_and_midweek_marathon_has_exact_two():
    from backend.models import RaceGoal

    s5 = _season([race(5.0, 4)], 40.0)
    assert all(w["phase"] != "Post-Race Recovery" for w in s5["weeks"])

    wed = MONDAY + timedelta(days=2)
    thu = MONDAY + timedelta(days=3)
    mid_m = RaceGoal(race_id="mm", name="Mid Marathon", race_date=wed, distance_km=42.2, priority="A")
    from backend.season import build_season
    s_mid = build_season([mid_m], thu, [], EngineConfig())
    assert s_mid["weeks"][0]["phase"] == "Race Week (A)"
    post_wks = [w for w in s_mid["weeks"] if w["phase"] == "Post-Race Recovery"]
    assert len(post_wks) == 2
    assert [w["volume_multiplier"] for w in post_wks] == [0.45, 0.68]


def test_s3_add_volumes_excludes_finished_trail_race_vert():
    from backend.daily_plan import build_daily_plan
    from backend.models import RaceGoal
    from backend.season import add_volumes, build_season

    wed = MONDAY + timedelta(days=2)
    thu = MONDAY + timedelta(days=3)
    trail = RaceGoal(
        race_id="t50", name="Trail 50K", race_date=wed, distance_km=50.0, priority="A",
        elevation_gain_m=2500.0, elevation_loss_m=2500.0, terrain="TRAIL",
    )
    cfg = EngineConfig()
    season = build_season([trail], thu, [], cfg)
    dp = build_daily_plan(thu, [], None, cfg, [trail], season["weeks"])
    add_volumes(season, dp, [trail], today=thu)
    assert season["weeks"][0]["target_vert_m"] == 0
