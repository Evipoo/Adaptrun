"""Closed-loop tests: the athlete follows the daily plan and it is rebuilt every morning.

The five rejection tests of docs/daily-load-allowance-design.md, section 7, are marked R1 to R5.
"""

from datetime import date, timedelta

import pytest

from backend.daily_plan import _signal_days
from backend.config import EngineConfig
from backend.long_run import STEP_MULT
from tests.daily_plan_helpers import MONDAY, ZONES, follow, history, longest, plan, race, run, weekly

AUTO = {"role": "AUTO", "max_duration_min": 75}
OFF = {"role": "UNAVAILABLE", "max_duration_min": 0}


def _check_long_runs(days, start_km=13.5):
    """R3: no run beyond its single-run limit, and no long run above 45% of the actual week (when 3+ run days)."""
    runs = {MONDAY - timedelta(days=i): start_km for i in range(1, 31)}
    for i in range(0, len(days), 7):
        wk = days[i:i + 7]
        wk_km = sum(x["ran_km"] for x in wk if x["kind"] != "RACE")
        run_days = sum(1 for x in wk if x["ran_km"] > 0 and x["kind"] != "RACE")
        for d in wk:
            day = date.fromisoformat(d["date"])
            if d["kind"] != "RACE" and d["ran_km"]:
                assert d["ran_km"] <= STEP_MULT * max(runs.values()) + 0.1, d["date"]
                runs[day] = d["ran_km"]
            if d["kind"] == "LONG" and run_days >= 3:
                assert d["ran_km"] <= 0.45 * wk_km + 0.5, (d["date"], d["ran_km"], wk_km)
            runs = {k: v for k, v in runs.items() if (day - k).days < 45}


@pytest.mark.parametrize("tolerance", ["VERY_LOW", "VERY_HIGH"])
def test_r1_r3_a_followed_build_grows_without_doubling(tolerance):
    days = follow(EngineConfig(risk_tolerance=tolerance), [race(80.0, 16, ambition="TIME")], 8)
    weeks = weekly(days)
    assert 1.1 * 50.0 < weeks[-1] < 1.95 * 50.0
    assert all(b <= 1.12 * a for a, b in zip([50.0] + weeks, weeks))
    _check_long_runs(days)
    longs = longest(days)
    assert all(b >= a for a, b in zip(longs, longs[1:])) and longs[-1] > longs[0]


def test_marathon_build_reaches_its_need_then_tapers():
    days = follow(EngineConfig(), [race(42.2, 13)], 15, weekly_km=55.0)
    weeks, longs = weekly(days), longest(days)
    assert max(weeks[:11]) == pytest.approx(70.0, abs=3.0)
    assert max(weeks[:11]) <= 71.0  # never above the race's peak week
    assert max(longs[:11]) >= 25.0
    assert weeks[13] < weeks[12] < weeks[11] < 0.9 * max(weeks[:11])
    assert days[13 * 7 + 5]["km"] <= 5.0 and days[13 * 7 + 6]["kind"] == "RACE"
    assert all(d["kind"] in ("EASY", "REST") for d in days[14 * 7:])


def test_no_race_holds_steady_by_default_and_builds_on_request():
    held = weekly(follow(EngineConfig(), [], 8))
    assert max(held) < 54.0 and min(held) > 46.0
    built = weekly(follow(EngineConfig(no_race_goal="BUILD"), [], 8))
    assert built[-1] > max(held)


def test_r2_day_and_week_limits_are_never_broken():
    week = {"0": OFF, "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 40}, "2": OFF,
            "3": {"role": "AUTO", "max_duration_min": 45}, "4": OFF, "5": OFF,
            "6": {"role": "PIN_LONG_RUN", "max_duration_min": 100}}
    cfg = EngineConfig(day_constraints=week, max_weekly_run_hours=2.8)
    days = follow(cfg, [race(42.2, 16, ambition="TIME")], 6, weekly_km=30.0)
    limits = [0, 40, 0, 45, 0, 0, 100]
    for i, d in enumerate(days):
        assert d["minutes"] <= limits[i % 7], d
    for i in range(0, len(days), 7):
        assert sum(d["minutes"] for d in days[i:i + 7]) <= 2.8 * 60


def test_hard_sessions_are_limited_and_apart():
    kinds = [d["kind"] for d in follow(EngineConfig(), [race(21.1, 12)], 4)]
    for i in range(0, 28, 7):
        assert kinds[i:i + 7].count("HARD") <= 2
    assert not any(a in ("HARD", "LONG") and b in ("HARD", "LONG") for a, b in zip(kinds, kinds[1:]))


@pytest.mark.parametrize("days_off, back_within", [(10, 6), (18, 10)])
def test_r4_training_recovers_after_a_break(days_off, back_within):
    first, last = 22, 22 + days_off
    weeks_needed = -(-last // 7) + back_within
    days = follow(EngineConfig(), [race(42.2, 24)], weeks_needed,
                  actual=lambda i, d: 0.0 if first <= i < last else None)
    weeks, before = weekly(days), max(weekly(days)[:3])
    assert max(weeks[4:]) >= 0.95 * before
    back = [d for d in days[last:last + 7] if d["ran_km"]]
    assert back and all(d["kind"] == "EASY" for d in back)
    assert sum(d["ran_km"] for d in back) < 0.75 * before
    assert max(d["risk_pct"] for d in days[last:]) <= days[last]["allowance"]["risk_ceiling_pct"] + 0.5


def test_r5_fixed_days_only_change_for_safety():
    days = follow(EngineConfig(), [race(42.2, 16)], 3, actual=lambda i, d: 25.0 if i == 9 else None)
    for a, b in zip(days, days[1:]):
        planned = a["horizon"][1]
        if (planned["kind"], planned["km"]) != (b["kind"], b["km"]):
            assert b["km"] <= planned["km"]
            assert b["code"] in ("RISK", "REST_SAFETY", "SINGLE_RUN", "STRAIN", "COMEBACK", "MEDICAL", "WEEK_LIMIT")


def test_extra_running_shortens_the_following_days_but_not_the_long_run():
    acts = history(MONDAY + timedelta(days=1))
    normal = plan(MONDAY + timedelta(days=1), acts, [race(42.2, 16)], EngineConfig(), outlook=False)
    acts[-1] = run(MONDAY, 22.0)
    extra = plan(MONDAY + timedelta(days=1), acts, [race(42.2, 16)], EngineConfig(), outlook=False)

    def total(result, kinds):
        return sum(d["km"] for d in result["days"][:6] if d["kind"] in kinds)

    assert total(extra, ("EASY", "HARD")) < 0.75 * total(normal, ("EASY", "HARD"))
    assert total(extra, ("LONG",)) >= 0.95 * total(normal, ("LONG",))


def test_poor_recovery_makes_a_fixed_hard_day_easy():
    tuesday = MONDAY + timedelta(days=1)
    acts, races, cfg = history(tuesday), [race(42.2, 16)], EngineConfig()
    before = plan(tuesday, acts, races, cfg, outlook=False)
    planned = before["days"][0]
    assert planned["kind"] == "HARD"
    tired = plan(tuesday, acts, races, cfg, wellness={tuesday: {"sleep_hours": 5.2, "hrv_rmssd": 50}},
                 previous=before, outlook=False)["days"][0]
    assert tired["kind"] in ("EASY", "REST") and tired["km"] <= 0.61 * planned["km"]


def test_illness_stops_running_and_returns_gently():
    ill = {MONDAY + timedelta(days=i): "ILLNESS" for i in range(7, 12)}
    days = follow(EngineConfig(), [race(42.2, 16)], 4, tags=ill)
    assert all(d["ran_km"] == 0.0 for d in days[7:12])
    back = days[12:19]
    assert 0.0 < sum(d["ran_km"] for d in back) < 0.7 * 50.0
    assert all(d["kind"] in ("EASY", "REST") for d in back)


def test_a_finished_run_replaces_todays_plan():
    acts = history(MONDAY) + [run(MONDAY, 9.0)]
    result = plan(MONDAY, acts, [], EngineConfig(), ran_today=True, outlook=False)
    assert result["days"][0]["kind"] == "DONE" and result["days"][0]["km"] == 9.0
    assert result["days"][1]["kind"] == "HARD"


def test_outlook_widens_and_warns_when_the_need_is_out_of_reach():
    result = plan(MONDAY, history(MONDAY, 25.0), [race(42.2, 8, ambition="TIME")], EngineConfig())
    assert len(result["need"]["outlook"]["warnings"]) == 2
    tune_up = race(43.0, 4).model_copy(update={"race_id": "b", "priority": "B"})
    raced = plan(MONDAY, history(MONDAY, 25.0), [tune_up, race(42.2, 12, ambition="TIME")], EngineConfig())
    assert len(raced["need"]["outlook"]["warnings"]) == 1  # a 43 km race on the way covers the longest run
    fine = plan(MONDAY, history(MONDAY, 55.0), [race(42.2, 16)], EngineConfig())
    assert fine["need"]["outlook"]["warnings"] == []
    spread = [f["high_km"] - f["low_km"] for f in fine["forecast"][:fine["forecast_weeks"]]]
    assert all(s >= 0 for s in spread) and max(spread[4:12]) > spread[0]


def test_new_athletes_get_a_small_plan():
    result = plan(MONDAY, [run(MONDAY - timedelta(days=2), 4.0)], [], EngineConfig())
    assert 0.0 < sum(d["km"] for d in result["days"][:7]) <= 24.0
    assert max(d["km"] for d in result["days"][:7]) <= 5.6


def test_one_night_without_the_watch_pauses_and_second_resets_recovered_days():
    from backend.allowance import DayFacts, finish_day, start

    nights = [MONDAY - timedelta(days=n) for n in (6, 5, 3)]
    days = _signal_days([{"date": d.isoformat(), "hrv_rmssd": 55.0, "sleep_hours": 7.0} for d in nights]
                        + [{"date": (MONDAY - timedelta(days=4)).isoformat(), "hrv_rmssd": None, "sleep_hours": None}])
    assert MONDAY - timedelta(days=4) not in days
    assert MONDAY - timedelta(days=5) in days

    state = start(10.0, "NORMAL", 5.0)
    state = finish_day(state, 10.0, DayFacts(signals=True))
    state = finish_day(state, 10.0, DayFacts(signals=True))
    assert state.recovered_days == 2 and state.missed_signal_days == 0
    # One unrecorded night pauses (never increments) recovered_days.
    paused = finish_day(state, 10.0, DayFacts(signals=False))
    assert paused.recovered_days == 2 and paused.missed_signal_days == 1
    # Recording again resumes incrementing.
    resumed = finish_day(paused, 10.0, DayFacts(signals=True))
    assert resumed.recovered_days == 3 and resumed.missed_signal_days == 0
    # A second consecutive missed night resets recovered_days to 0.
    reset = finish_day(paused, 10.0, DayFacts(signals=False))
    assert reset.recovered_days == 0 and reset.missed_signal_days == 2


def test_s3_two_day_and_very_low_runners_grow_instead_of_detraining():
    # 2-day/wk runner over 10 weeks must grow/hold instead of detraining.
    cfg_2d = EngineConfig(day_constraints={
        "0": OFF, "1": OFF, "2": OFF, "3": OFF, "4": OFF,
        "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150},
        "6": {"role": "AUTO", "max_duration_min": 120},
    })
    acts_2d = [
        run(MONDAY - timedelta(days=i), 15.0)
        for i in range(1, 84) if (MONDAY - timedelta(days=i)).weekday() in (5, 6)
    ]
    w_2d = weekly(follow(cfg_2d, [race(42.2, 20)], 10, initial_acts=acts_2d))
    assert w_2d[-1] >= w_2d[0], w_2d

    # VERY_LOW runner over 10 weeks must grow steadily instead of detraining.
    w_vl = weekly(follow(EngineConfig(risk_tolerance="VERY_LOW"), [race(42.2, 20)], 10, weekly_km=45.0))
    assert w_vl[-1] > w_vl[0], w_vl


def test_s3_ultra_retains_pre_taper_long_run_after_managed_block():
    from backend.models import RaceGoal

    ultra = RaceGoal(
        race_id="u89", name="Ultra", race_date=MONDAY - timedelta(weeks=3, days=1), distance_km=89.0, priority="A"
    )
    taper_start = MONDAY - timedelta(weeks=7, days=1)
    acts_u = history(taper_start, weekly_km=70.0, days=84)
    for k in range(7 * 7):
        d = taper_start + timedelta(days=k)
        if d.weekday() in (0, 2, 4):
            acts_u.append(run(d, 7.0))
        elif d == ultra.race_date:
            acts_u.append(run(d, 89.0, hard=True))
    p_wk1 = plan(MONDAY, acts_u, [ultra], EngineConfig(), outlook=False)
    pre_taper_long = 0.27 * 70.0  # history() long run = 18.9 km
    assert p_wk1["longest_recent_km"] == pytest.approx(0.80 * pre_taper_long, abs=0.2)
    p_wk2 = plan(
        MONDAY + timedelta(days=7),
        acts_u + [run(MONDAY + timedelta(days=i), 8.0) for i in (0, 2, 4)],
        [ultra], EngineConfig(), outlook=False,
    )
    assert p_wk2["longest_recent_km"] == pytest.approx(pre_taper_long, abs=0.2)


def test_s3_hard_ramp_is_continuous_with_no_flat_spots():
    from backend.daily_plan import _week_cost

    # Zero discontinuity at 19.9 -> 20.0 km and 39.9 -> 40.0 km.
    assert _week_cost(20.0) - _week_cost(19.9) <= 0.005
    assert _week_cost(40.0) - _week_cost(39.9) <= 0.005
    assert _week_cost(30.0) > _week_cost(25.0) > _week_cost(20.0) == 1.0


def test_b_race_floors_a_race_build_plateau_and_reverts_after_b_race():
    from backend.allowance import start
    from backend.daily_plan import (
        PEAK_PLATEAU_DIV,
        LongRunSettings,
        _Athlete,
        _daily_managed_schedule,
        _Inputs,
        _Planner,
        _week_cost,
        growth_limit,
    )
    from backend.models import RaceGoal

    a_race = RaceGoal(
        race_id="a60", name="60K Ultra", race_date=MONDAY + timedelta(weeks=22, days=6),
        distance_km=60.0, priority="A", ambition="FINISH",
    )
    b_race = RaceGoal(
        race_id="b42", name="Feb Marathon", race_date=MONDAY + timedelta(weeks=7, days=6),
        distance_km=42.2, priority="B", goal_time_min=285.0,
    )
    b_small = RaceGoal(
        race_id="b5", name="Tune-up 5K", race_date=MONDAY + timedelta(weeks=5, days=6),
        distance_km=5.0, priority="B", ambition="STRONG",
    )
    cfg = EngineConfig(risk_tolerance="VERY_HIGH")
    load_per_km = 6.0

    def make_planner(races, weekly_cap_km=120.0):
        managed = _daily_managed_schedule(races, ())
        inp = _Inputs(
            today=MONDAY, cfg=cfg, races=races, managed=managed, managed_days=set(managed),
            load_per_km=load_per_km, easy_pace=330.0, typical_runs=5, typical_other_km=7.0,
            build_other_km=7.0, weekly_cap_km=weekly_cap_km, maintain=True,
            long_day=LongRunSettings(cfg=cfg), signals=True,
        )
        return _Planner(inp, _Athlete(start(40.0 * load_per_km / 7.0, "VERY_HIGH", 20.0 * load_per_km / 7.0)), None, {})

    a_plateau = 60.0 / PEAK_PLATEAU_DIV

    # Before the B-race marathon: floored at B-race full peak_km (64.0 km), not A-race plateau (~47.6 km).
    planner = make_planner([b_race, a_race])
    _, _, target_before = planner.need_at(MONDAY)
    assert target_before == pytest.approx(64.0)
    lim_before, _ = growth_limit([b_race, a_race], MONDAY, cfg, load_per_km, 120.0)
    assert lim_before == pytest.approx(64.0 * load_per_km * _week_cost(64.0) / 7.0)

    # Tighter weekly_cap_km caps both need_at and growth_limit.
    planner_cap = make_planner([b_race, a_race], weekly_cap_km=55.0)
    assert planner_cap.need_at(MONDAY)[2] == pytest.approx(55.0)
    lim_capped, _ = growth_limit([b_race, a_race], MONDAY, cfg, load_per_km, 55.0)
    assert lim_capped == pytest.approx(55.0 * load_per_km * _week_cost(55.0) / 7.0)

    # After the B-race marathon: reverts to A-race plateau (~47.6 km).
    after_b = b_race.race_date + timedelta(days=1)
    assert planner.need_at(after_b)[2] == pytest.approx(a_plateau)

    # Smaller 5K B-race (35 km < ~47.6 km plateau) leaves the A-race plateau unchanged.
    planner_small = make_planner([b_small, a_race])
    assert planner_small.need_at(MONDAY)[2] == pytest.approx(a_plateau)


def test_b_race_marathon_build_grows_past_a_race_plateau():
    from backend.models import RaceGoal, WellnessDay
    from backend.physiology import compute_daily_metrics
    from backend.plan_checks import plan_problems

    a_race = RaceGoal(
        race_id="a60", name="60K Ultra", race_date=MONDAY + timedelta(weeks=22, days=6),
        distance_km=60.0, priority="A", ambition="FINISH",
    )
    b_race = RaceGoal(
        race_id="b42", name="Feb Marathon", race_date=MONDAY + timedelta(weeks=7, days=6),
        distance_km=42.2, priority="B", goal_time_min=285.0,
    )
    races = [b_race, a_race]
    cfg = EngineConfig(risk_tolerance="VERY_HIGH")
    acts = history(MONDAY, weekly_km=48.0, days=84)
    result = plan(MONDAY, acts, races, cfg)

    # Projected high weekly km in the build weeks before B-race (weeks 0..6) climbs above 53 km
    # instead of flattening at the ~47.6 km A-race plateau.
    pre_b_highs = [w["high_km"] for w in result["forecast"][:7]]
    assert max(pre_b_highs) > 53.0, pre_b_highs

    first = min(a.activity_date for a in acts)
    well = [
        WellnessDay(
            day=first + timedelta(days=i), state_tag="NORMAL",
            hrv_rmssd=60 + (i % 5) - 2, rhr=50 + (i % 3), sleep_hours=7.8,
        )
        for i in range((MONDAY - first).days + 1)
    ]
    metrics = compute_daily_metrics(well, acts, cfg, zones_info=ZONES, extend_to_today=True, races=races, today_ref=MONDAY)
    assert plan_problems(result, metrics, cfg, None, races=races) == []
