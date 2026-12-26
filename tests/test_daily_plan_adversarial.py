"""Closed-loop regression tests for the adversarial review faults (#1–#14) on v5.13.0."""

from datetime import date, timedelta
import re

import pytest

import backend.database as db
import backend.main as main
from backend.config import EngineConfig
from backend.models import RaceGoal, WellnessDay
from backend.physiology import compute_daily_metrics
from backend.plan_checks import plan_problems
from backend.plan_history import previous_plan, remember_plan
from backend.schedule import assemble_adaptation_bundle
from backend.sessions import SessionContext, build_workout
from tests.daily_plan_helpers import MONDAY, ZONES, bundle, follow, history, plan, race, run, weekly
from tests.test_plan_api import client  # noqa: F401

AUTO = {"role": "AUTO", "max_duration_min": 75}
OFF = {"role": "UNAVAILABLE", "max_duration_min": 0}


def _pattern_history(today: date, pattern: dict, days: int = 84) -> list:
    out = []
    for back in range(days, 0, -1):
        d = today - timedelta(days=back)
        km = pattern.get(d.weekday(), 0.0)
        if km > 0:
            out.append(run(d, km, hard=False))
    return out


# --- Fault #1: Novice floor and single-run cap ------------------------------------------------------------

@pytest.mark.parametrize("start_wk_km", [10.0, 12.0])
def test_fault1_novice_never_doubles_or_spikes_at_very_low(start_wk_km):
    per_run = start_wk_km / 3.0
    acts = _pattern_history(MONDAY, {0: per_run, 2: per_run, 5: per_run}, days=70)
    cfg = EngineConfig(
        risk_tolerance="VERY_LOW",
        day_constraints={
            "0": AUTO, "1": OFF, "2": AUTO, "3": OFF, "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 120}, "6": OFF,
        },
    )
    days = follow(cfg, [race(10.0, 12, ambition="STRONG")], 8, initial_acts=acts)
    weeks = weekly(days)
    assert max(weeks) < 2.0 * start_wk_km, weeks
    assert weeks[0] <= 1.35 * start_wk_km, weeks
    assert weeks[-1] >= start_wk_km, weeks
    assert days[0]["ran_km"] <= 1.10 * per_run + 0.15, days[0]


# --- Fault #2: 28+ day break decays longest_recent_km smoothly (Split 2 Option B) ---------------------------

@pytest.mark.parametrize("gap_days", [28, 35, 45])
def test_fault2_long_break_decays_longest_recent_km_smoothly(gap_days):
    acts = history(MONDAY - timedelta(days=gap_days), weekly_km=65.0, days=84)
    result = plan(MONDAY, acts, [race(42.2, 20)], EngineConfig(), outlook=False)
    assert result["days"][0]["km"] <= 7.0, result["days"][0]
    assert result["allowance"]["weekly_km"] >= max(20.0, 0.50 * 65.0)
    pre_longest = max(a.distance_km for a in acts)
    assert 0.70 * pre_longest - 0.1 <= result["longest_recent_km"] < pre_longest
    # Oracle (plan_checks.plan_problems) must agree with smooth break decay (no stale 28d hard reset)
    from backend.physiology import compute_daily_metrics
    metrics = compute_daily_metrics([], acts, EngineConfig(), zones_info=ZONES, extend_to_today=True, today_ref=MONDAY)
    assert plan_problems(result, metrics, EngineConfig(), None, [race(42.2, 20)]) == []
    days = follow(EngineConfig(), [race(42.2, 20)], 4, initial_acts=acts)
    runs = {MONDAY + timedelta(days=i): d["ran_km"] for i, d in enumerate(days)}
    for i, d in enumerate(days):
        if d["ran_km"] <= 0:
            continue
        day = MONDAY + timedelta(days=i)
        prior_max = max(
            [result["longest_recent_km"]]
            + [km for p, km in runs.items() if day - timedelta(days=30) <= p < day and km > 0]
        )
        cap = max(3.0, 1.10 * prior_max)
        assert d["ran_km"] <= cap + 0.15, (day, d["ran_km"], prior_max)


# --- Fault #3: Planned / UNAVAILABLE rest streaks never trigger phantom comeback loops ---------------------

def test_fault3_schedule_change_to_three_unavailable_days_no_phantom_comeback():
    acts = history(MONDAY, weekly_km=50.0, days=84)
    cfg = EngineConfig(
        day_constraints={
            "0": AUTO, "1": AUTO, "2": OFF, "3": OFF, "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150}, "6": AUTO,
        },
    )
    days = follow(cfg, [race(42.2, 16)], 6, initial_acts=acts)
    comeback_saturdays = [
        d for d in days if date.fromisoformat(d["date"]).weekday() == 5 and d["code"] == "COMEBACK"
    ]
    assert comeback_saturdays == [], comeback_saturdays


def test_fault3_poor_sleep_streak_no_multiweek_phantom_comeback():
    # 5 bad nights in v5.13.0 triggers 8 consecutive REST_SAFETY days (severity >= 2), which is a real >7d break.
    # Verify smooth recovery afterwards with no repeated phantom comebacks.
    wellness = {MONDAY + timedelta(days=7 + i): {"sleep_hours": 5.3, "hrv_rmssd": 46} for i in range(5)}
    days = follow(EngineConfig(), [race(42.2, 16)], 4, wellness=wellness)
    assert weekly(days)[3] >= 35.0, weekly(days)
    # 2 bad nights (<7d rest) must not trigger a phantom comeback
    short_well = {MONDAY + timedelta(days=7 + i): {"sleep_hours": 5.3, "hrv_rmssd": 46} for i in range(2)}
    short_days = follow(EngineConfig(), [race(42.2, 16)], 4, wellness=short_well)
    assert all(d["code"] != "COMEBACK" for d in short_days[14:]), [(d["date"], d["code"]) for d in short_days[14:]]


# --- Fault #4: 45% actual-week cap & weekend-only runner balance ------------------------------------------

def test_fault4_tight_weekdays_respect_45pct_of_actual_week():
    acts = _pattern_history(MONDAY, {0: 8.0, 1: 8.0, 2: 8.0, 5: 13.5}, days=84)
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 30},
            "1": {"role": "AUTO", "max_duration_min": 30},
            "2": {"role": "AUTO", "max_duration_min": 30},
            "3": OFF, "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": OFF,
        },
    )
    days = follow(cfg, [race(42.2, 16)], 6, initial_acts=acts)
    for i in range(0, len(days), 7):
        wk = days[i:i + 7]
        wk_km = sum(d["ran_km"] for d in wk)
        for d in wk:
            if d["kind"] == "LONG" and wk_km > 0:
                assert d["ran_km"] <= 0.45 * wk_km + 0.5, (i // 7, d["ran_km"], wk_km)


def test_fault4_weekend_only_runner_keeps_volume():
    acts = _pattern_history(MONDAY, {5: 12.0, 6: 10.0}, days=84)
    cfg = EngineConfig(
        day_constraints={
            "0": OFF, "1": OFF, "2": OFF, "3": OFF, "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150},
            "6": {"role": "AUTO", "max_duration_min": 150},
        },
    )
    days = follow(cfg, [race(21.1, 14)], 5, initial_acts=acts)
    weeks = weekly(days)
    assert min(weeks) >= 18.0, weeks
    for i in range(0, len(days), 7):
        wk = days[i:i + 7]
        wk_km = sum(d["ran_km"] for d in wk)
        for d in wk:
            if d["kind"] == "LONG" and wk_km > 0:
                assert d["ran_km"] <= 0.60 * wk_km + 0.5, (i // 7, d["ran_km"], wk_km)


# --- Fault #5: Medical RTR has no Day-13 long-run cliff ---------------------------------------------------

@pytest.mark.parametrize("ill_days", [7, 14])
def test_fault5_medical_rtr_no_day13_spike(ill_days):
    tags = {MONDAY + timedelta(days=i): "ILLNESS" for i in range(ill_days)}
    days = follow(EngineConfig(), [race(42.2, 20)], 5, tags=tags)
    back = [d for d in days[ill_days:ill_days + 15] if d["ran_km"] > 0]
    assert back
    for prev, curr in zip(back, back[1:]):
        assert curr["ran_km"] <= max(5.0, 1.8 * prev["ran_km"]), (prev, curr)


# --- Fault #6: High-mileage runner above race need holds volume & quality ---------------------------------

def test_fault6_high_mileage_above_need_keeps_volume_and_quality():
    acts = history(MONDAY, weekly_km=110.0, days=84)
    generous = {str(i): {"role": "AUTO", "max_duration_min": 150} for i in range(7)}
    generous["1"] = {"role": "PIN_SPEEDWORK", "max_duration_min": 150}
    generous["4"] = OFF
    generous["5"] = {"role": "PIN_LONG_RUN", "max_duration_min": 180}
    cfg = EngineConfig(day_constraints=generous)
    days = follow(cfg, [race(5.0, 10, ambition="FINISH")], 6, initial_acts=acts)
    weeks = weekly(days)
    assert min(weeks) >= 95.0, weeks
    for i in range(0, len(days), 7):
        wk = days[i:i + 7]
        hard_days = [d for d in wk if d["kind"] == "HARD"]
        long_days = [d for d in wk if d["kind"] == "LONG"]
        easy_days = [d for d in wk if d["kind"] == "EASY"]
        assert len(hard_days) >= 1, (i // 7, wk)
        if long_days and easy_days:
            assert long_days[0]["km"] >= max(d["km"] for d in easy_days) - 0.5, wk


# --- Fault #7: B-race managed consistency & race-week sharpening ------------------------------------------

def test_fault7_long_b_race_has_no_late_hard_sessions_and_recovers_immediately():
    b_race = RaceGoal(race_id="b50", name="50K Qualifier", race_date=MONDAY + timedelta(weeks=4, days=6),
                      distance_km=50.0, priority="B")
    a_race = race(42.2, 16)
    days = follow(EngineConfig(), [b_race, a_race], 9, weekly_km=60.0)
    w4 = days[28:35]
    assert sum(1 for d in w4 if d["kind"] == "HARD") <= 1, w4
    assert all(d["kind"] != "HARD" for d in w4[3:6]), w4
    w5_w6 = days[35:49]
    assert all(d["kind"] in ("EASY", "REST") for d in w5_w6), w5_w6
    assert weekly(days)[6] < 60.0


def test_fault7_a_marathon_race_week_has_at_most_one_early_hard_run():
    days = follow(EngineConfig(), [race(42.2, 4, ambition="TIME")], 5, weekly_km=60.0)
    race_wk = days[28:35]
    assert sum(1 for d in race_wk if d["kind"] == "HARD") <= 1, race_wk
    assert all(d["kind"] != "HARD" for d in race_wk[3:6]), race_wk


# --- Fault #8: One-off date_overrides do not poison weekly_cap_km -----------------------------------------

def test_fault8_date_overrides_do_not_collapse_forecast():
    acts = history(MONDAY, weekly_km=55.0, days=84)
    races = [race(42.2, 16, ambition="STRONG")]
    baseline = plan(MONDAY, acts, races, EngineConfig())
    overrides = {(MONDAY + timedelta(days=i)).isoformat(): OFF for i in range(5)}
    with_trip = plan(MONDAY, acts, races, EngineConfig(date_overrides=overrides))
    assert with_trip["need"]["outlook"]["warnings"] == baseline["need"]["outlook"]["warnings"]
    assert with_trip["forecast"][14]["high_km"] >= 0.90 * baseline["forecast"][14]["high_km"]


# --- Fault #9: Same-day plan_history does not lock stale pre-sync state -----------------------------------

def test_fault9_same_day_previous_plan_updates_after_biometric_sync(client):  # noqa: F811
    today = MONDAY  # pinned runnable weekday (avoid Friday rest day)
    acts = history(today, weekly_km=50.0, days=84)
    cfg = EngineConfig(weather_enabled=False)
    first_b = bundle(today, acts, [], cfg, wellness={today: {"sleep_hours": 5.2, "hrv_rmssd": 40.0}})
    remember_plan(first_b["daily_plan"])
    assert previous_plan(today) is None  # never feeds today's own row back
    second_b = bundle(today, acts, [], cfg, previous_plan=previous_plan(today))
    first_day = first_b["daily_plan"]["days"][0]
    second_day = second_b["daily_plan"]["days"][0]
    assert first_day["code"] in ("STRAIN", "REST_SAFETY")
    assert first_day["risk_pct"] > 40.0
    assert second_day["code"] not in ("STRAIN", "REST_SAFETY")
    assert second_day["risk_pct"] < 20.0
    assert second_day["limit_km"] > 5.0


# --- Fault #10: Auto hard-day placement & Sunday long-run wrap --------------------------------------------

def test_fault10_auto_hard_sessions_and_sunday_long_run():
    acts35 = history(MONDAY, weekly_km=35.0, days=84)
    all_auto = {str(i): AUTO for i in range(7)}
    all_auto["4"] = OFF
    all_auto["5"] = {"role": "PIN_LONG_RUN", "max_duration_min": 150}
    res35 = plan(MONDAY, acts35, [race(21.1, 12)], EngineConfig(day_constraints=all_auto), outlook=False)
    assert sum(1 for d in res35["days"][:7] if d["kind"] == "HARD") >= 1

    acts55 = history(MONDAY, weekly_km=55.0, days=84)
    sun_long = {
        "0": AUTO, "1": AUTO, "2": AUTO, "3": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
        "4": OFF, "5": AUTO, "6": {"role": "PIN_LONG_RUN", "max_duration_min": 150},
    }
    res55 = plan(MONDAY, acts55, [race(42.2, 16)], EngineConfig(day_constraints=sun_long), outlook=False)
    hard_weekdays = {date.fromisoformat(d["date"]).weekday() for d in res55["days"][:7] if d["kind"] == "HARD"}
    assert 0 not in hard_weekdays, hard_weekdays
    assert len(hard_weekdays) == 2, hard_weekdays


# --- Fault #11: sessions.build_workout exact short duration & balanced WU/CD ------------------------------

def test_fault11_sessions_short_run_and_balanced_quality():
    acts = history(MONDAY, weekly_km=60.0, days=84)
    cfg = EngineConfig(weather_enabled=False)
    b = bundle(MONDAY, acts, [race(42.2, 16)], cfg)
    ctx = SessionContext(
        today=MONDAY, cfg=cfg, zones=ZONES, metrics=b["daily_plan"] and compute_daily_metrics(
            [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(90)],
            acts, cfg, zones_info=ZONES, extend_to_today=True, today_ref=MONDAY,
        ),
        races=[race(42.2, 16)], season={**b["periodization"], "active_phase": "Build", "active_week_target_km": 80.0},
        modality="HYBRID", treadmill=False, weather={}, easy_pace=330.0, race_km=42.2,
        acclimation_pct=0.0, hard_scale=1.0, progression={}, recency={}, nudges={},
        last_hard_failed=False, intensity_high=False, test_due=None, longest_30d_km=16.0,
    )
    short_easy = build_workout(ctx, {"date": MONDAY.isoformat(), "kind": "EASY", "km": 3.1, "minutes": 16}, "EASY_AEROBIC")
    assert short_easy["duration_min"] <= 16
    long_hard = build_workout(ctx, {"date": MONDAY.isoformat(), "kind": "HARD", "km": 15.0, "minutes": 78}, "THRESHOLD")
    wu_m = re.search(r"Warmup\n- (\d+)m", long_hard["intervals_icu_syntax"])
    assert wu_m and int(wu_m.group(1)) <= 20, long_hard["intervals_icu_syntax"]
    assert "(~78 min)" in long_hard["summary"], long_hard["summary"]
    assert long_hard["duration_min"] == 78


# --- Fault #12: Weekly hour cap uses actual logged duration -----------------------------------------------

def test_fault12_weekly_hour_cap_uses_actual_duration():
    cfg = EngineConfig(max_weekly_run_hours=3.5)
    acts = history(MONDAY, weekly_km=30.0, days=84)
    for i, km in ((0, 5.6), (1, 5.6), (2, 5.6), (3, 5.6)):
        acts.append(run(MONDAY + timedelta(days=i), km).model_copy(update={"duration_min": km * 7.0}))
    saturday = MONDAY + timedelta(days=5)
    res = plan(saturday, acts, [race(21.1, 12)], cfg, outlook=False)
    planned_min = sum(d["minutes"] for d in res["days"][:2])
    assert 156.8 + planned_min <= 210.5, (planned_min, res["days"][:2])


# --- Fault #13: Post-27-day break smooth held-baseline taper ----------------------------------------------

def test_fault13_post_27d_break_no_cliff_whiplash():
    cfg = EngineConfig(risk_tolerance="VERY_LOW")
    days = follow(cfg, [race(42.2, 24)], 18, weekly_km=55.0,
                  actual=lambda i, d: 0.0 if 22 <= i < 49 else None)
    weeks = weekly(days)
    for a, b in zip(weeks[11:16], weeks[12:17]):
        if a > 0:
            assert b >= 0.78 * a, weeks[10:17]


# --- Fault #14: Minor contract & boundary bugs ------------------------------------------------------------

def test_fault14_prerace_fixed_hard_downgrades_with_taper_code():
    tuesday = MONDAY + timedelta(days=1)
    acts = history(tuesday, weekly_km=50.0, days=84)
    cfg = EngineConfig()
    prev = plan(tuesday, acts, [], cfg, outlook=False)
    assert prev["days"][0]["kind"] == "HARD"
    b_race = RaceGoal(race_id="b", name="Wed 5K", race_date=tuesday + timedelta(days=1), distance_km=5.0, priority="B")
    after = plan(tuesday, acts, [b_race], cfg, previous=prev, outlook=False)
    assert after["days"][0]["kind"] == "EASY"
    assert after["days"][0]["km"] <= 5.0
    assert after["days"][0]["code"] == "TAPER"
    metrics = [{"date": a.activity_date.isoformat(), "run_km": a.distance_km} for a in acts]
    assert plan_problems(after, metrics, cfg, prev) == []


def test_fault14_forecast_respects_medical_rtr():
    ill_end = MONDAY + timedelta(days=9)
    tags = {MONDAY + timedelta(days=i): "ILLNESS" for i in range(10)}
    acts = history(MONDAY, weekly_km=50.0, days=84)
    result = plan(ill_end + timedelta(days=1), acts, [race(42.2, 16)], EngineConfig(), tags=tags, outlook=True)
    assert result["forecast"][0]["high_km"] < 35.0, result["forecast"][0]


def test_fault14_api_validation_and_settings_response(client):  # noqa: F811
    assert client.get("/api/race-need", params={"distance_km": 42.2, "target_peak_km": -10}).status_code == 400
    resp = client.post("/api/system/settings", json={"plan_keep_two_days_fixed": False, "no_race_goal": "BUILD"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["plan_keep_two_days_fixed"] is False
    assert body["no_race_goal"] == "BUILD"


# ==========================================================================================================
# Post-fix v5.13.0 adversarial tickets (T1–T12)
# ==========================================================================================================

from backend.config import normalize_scheduled_calibration_test
from backend.daily_plan import _run_habits, build_daily_plan, read_history
from backend.plan_risk import PlanRisk
from backend.season import build_season


# --- T1: Cold-start & low-history athletes with synced wellness ------------------------------------------

def test_t1_cold_start_and_low_history_never_spiral_or_spike():
    cfg = EngineConfig()
    # 30 days of watch wellness, 0 runs -> healthy cold start, not 14 days of REST
    well_30 = [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(30, -1, -1)]
    m30 = compute_daily_metrics(well_30, [], cfg, zones_info=ZONES, extend_to_today=True, today_ref=MONDAY)
    p30 = build_daily_plan(MONDAY, m30, ZONES, cfg, [], build_season([], MONDAY, m30, cfg, ZONES)["weeks"], outlook=False)
    assert sum(d["km"] for d in p30["days"][:7]) >= 10.0, p30["days"][:7]

    # 60 days of wellness + 3x5km last week -> preserved, not crushed to 3.5 km/wk
    recent_acts = [run(MONDAY - timedelta(days=k), 5.0) for k in (1, 3, 5)]
    well_60 = [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(60, -1, -1)]
    m60 = compute_daily_metrics(well_60, recent_acts, cfg, zones_info=ZONES, extend_to_today=True, today_ref=MONDAY)
    p60 = build_daily_plan(MONDAY, m60, ZONES, cfg, [], build_season([], MONDAY, m60, cfg, ZONES)["weeks"], outlook=False)
    assert sum(d["km"] for d in p60["days"][:7]) >= 8.0, p60["days"][:7]

    # 1 run of 4 km 1 day ago vs 2 days ago -> consistent small starter (no 5.6x spike or 3.5 km crawl)
    p_1d = plan(MONDAY, [run(MONDAY - timedelta(days=1), 4.0)], [race(10.0, 12)], cfg, outlook=False)
    p_2d = plan(MONDAY, [run(MONDAY - timedelta(days=2), 4.0)], [race(10.0, 12)], cfg, outlook=False)
    wk_1d = sum(d["km"] for d in p_1d["days"][:7])
    wk_2d = sum(d["km"] for d in p_2d["days"][:7])
    assert 6.0 <= wk_1d <= 16.0, wk_1d
    assert 6.0 <= wk_2d <= 16.0, wk_2d

    # Following a 1-day-wellness empty-run athlete for 4 weeks keeps prescribing runs
    days = follow(cfg, [race(10.0, 12)], 4, initial_acts=[run(MONDAY - timedelta(days=2), 4.0)])
    assert min(weekly(days)) >= 6.0, weekly(days)


# --- T2: _keep_previous respects back-to-back hard/long, race sharpening, overspending, risk tolerance ---

def test_t2_keep_previous_cannot_override_safety_or_tolerance():
    monday = MONDAY
    tuesday = MONDAY + timedelta(days=1)
    cfg = EngineConfig()
    acts = history(tuesday, weekly_km=50.0, days=84)
    prev = plan(monday, acts, [], cfg, outlook=False)
    assert prev["days"][1]["kind"] == "HARD"

    # Unplanned 18 km HARD run on Monday -> Tuesday must downgrade from HARD to EASY
    after_hard = plan(tuesday, acts + [run(monday, 18.0, hard=True)], [], cfg, previous=prev, outlook=False)
    assert after_hard["days"][0]["kind"] in ("EASY", "REST"), after_hard["days"][0]

    # Unplanned 16 km EASY run on Monday -> Tuesday must downgrade from HARD to EASY
    after_long = plan(tuesday, acts + [run(monday, 16.0, hard=False)], [], cfg, previous=prev, outlook=False)
    assert after_long["days"][0]["kind"] in ("EASY", "REST"), after_long["days"][0]

    # B-race added 2 days away (Thursday) -> Tuesday must downgrade from HARD to EASY (TAPER)
    thu_race = RaceGoal(race_id="b_thu", name="Thu 10K", race_date=tuesday + timedelta(days=2), distance_km=10.0, priority="B")
    after_race = plan(tuesday, acts, [thu_race], cfg, previous=prev, outlook=False)
    assert after_race["days"][0]["kind"] == "EASY" and after_race["days"][0]["code"] == "TAPER"

    # Risk tolerance lowered VERY_HIGH -> VERY_LOW invalidates fixed day lock
    vh = EngineConfig(risk_tolerance="VERY_HIGH")
    vl = EngineConfig(risk_tolerance="VERY_LOW")
    prev_vh = plan(monday, acts, [race(42.2, 16)], vh, outlook=False)
    after_vl = plan(tuesday, acts, [race(42.2, 16)], vl, previous=prev_vh, outlook=False)
    assert after_vl["days"][0]["risk_tolerance"] == "VERY_LOW"
    assert after_vl["days"][0]["km"] <= prev_vh["days"][1]["km"]


# --- T3: _note_day never marks scheduled UNAVAILABLE rest streaks in athlete.held -------------------------

def test_t3_unavailable_rest_streak_does_not_corrupt_held_or_habits():
    cfg = EngineConfig(
        day_constraints={
            "0": AUTO, "1": AUTO, "2": OFF, "3": OFF, "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150}, "6": AUTO,
        },
    )
    acts = _pattern_history(MONDAY, {0: 10.0, 1: 10.0, 5: 18.0, 6: 12.0}, days=42)
    well = [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(42, -1, -1)]
    metrics = compute_daily_metrics(well, acts, cfg, zones_info=ZONES, extend_to_today=True, today_ref=MONDAY)
    ath = read_history(MONDAY, metrics, cfg, [], 6.0, 80.0)
    fridays = [d for d in ath.held if d.weekday() == 4]
    assert fridays == [], fridays
    runs_per_wk, _ = _run_habits(ath, MONDAY, 6)
    assert runs_per_wk == 4, runs_per_wk
    pr_with = PlanRisk(MONDAY, metrics, cfg, ath.held)
    pr_clean = PlanRisk(MONDAY, metrics, cfg, {})
    assert pr_with.ctl == pytest.approx(pr_clean.ctl, abs=0.1)


# --- T4: Single-plan consistency (Pa:Hr drift, illness on race day, /api/simulate) -----------------------

def test_t4_illness_on_race_day_and_pahr_consistency(client):  # noqa: F811
    acts = history(MONDAY, weekly_km=50.0, days=84)
    # Illness on a 10K A-race day -> daily_plan[0] and adaptation both REST
    a10 = RaceGoal(race_id="r10", name="10K", race_date=MONDAY, distance_km=10.0, priority="A")
    well = [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8,
                        state_tag="ILLNESS" if i == 0 else "NORMAL") for i in range(84, -1, -1)]
    m = compute_daily_metrics(well, acts, EngineConfig(), zones_info=ZONES, extend_to_today=True, races=[a10], today_ref=MONDAY)
    b = assemble_adaptation_bundle(MONDAY, acts, m, ZONES, [a10], {}, EngineConfig())
    assert b["daily_plan"]["days"][0]["kind"] == "REST"
    assert b["adaptation"]["adapted_type"] == "REST"

    # Yesterday Pa:Hr drift + LOW tolerance -> Day 0 agrees across daily_plan, adaptation, schedule
    cfg_low = EngineConfig(risk_tolerance="LOW")
    b_pahr = bundle(MONDAY, acts, [race(42.2, 16)], cfg_low,
                    wellness={MONDAY: {"sleep_hours": 5.6, "hrv_rmssd": 48.0}})
    assert b_pahr["schedule"][0]["risk_pct"] == pytest.approx(
        b_pahr["daily_plan"]["days"][0]["risk_pct"], abs=0.2
    )
    if b_pahr["adaptation"]["adapted_type"] == "REST":
        assert b_pahr["daily_plan"]["days"][0]["kind"] == "REST"

    # /api/simulate overload must be reflected in schedule_14d[0].risk_pct
    resp = client.post("/api/simulate", json={
        "hrv_z": -0.5, "hrv_cv": 5.5, "rhr_z": 0.5,
        "mech_acwr": 1.75, "sys_acwr": 1.65, "single_session_spike_ratio": 1.50,
        "foster_monotony_7d": 3.0, "high_intensity_share_7d": 0.40,
    })
    assert resp.status_code == 200
    sim = resp.json()
    assert sim["adaptation"]["adapted_type"] == "REST"
    assert sim["schedule_14d"][0]["risk_pct"] >= 50.0


# --- T5: Post-race recovery does not erase 28+ days of zero running --------------------------------------

def test_t5_post_marathon_29d_layoff_triggers_rebuild():
    marathon_day = MONDAY - timedelta(days=29)
    acts = history(marathon_day, weekly_km=60.0, days=84) + [run(marathon_day, 42.2, hard=True)]
    m_race = RaceGoal(race_id="m1", name="Marathon", race_date=marathon_day, distance_km=42.2, priority="A")
    res = plan(MONDAY, acts, [m_race, race(42.2, 20)], EngineConfig(), outlook=False)
    assert res["allowance"]["days_off"] >= 28, res["allowance"]
    assert res["days"][0]["km"] <= 7.0, res["days"][0]
    assert res["allowance"]["weekly_km"] >= max(20.0, 0.50 * 60.0)


# --- T6: Race afternoon (ran_today=True) does not leak race distance into longest_recent_km --------------

def test_t6_race_afternoon_does_not_inflate_saturday_long_run():
    b25 = RaceGoal(race_id="b25", name="25K B", race_date=MONDAY, distance_km=25.0, priority="B")
    acts = history(MONDAY, weekly_km=50.0, days=84) + [run(MONDAY, 25.0, hard=True)]
    res = plan(MONDAY, acts, [b25, race(42.2, 16)], EngineConfig(), ran_today=True, outlook=False)
    sat = next(d for d in res["days"] if date.fromisoformat(d["date"]).weekday() == 5)
    assert sat["km"] <= 16.0, sat


# --- T7: Booked calibration tests honor max_duration_min and rest days -----------------------------------

def test_t7_calibration_test_honors_daily_time_limit():
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 45},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
            "2": AUTO, "3": AUTO, "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150}, "6": AUTO,
        },
        scheduled_calibration_test=normalize_scheduled_calibration_test(
            {"test_type": "AET_DRIFT_60M", "scheduled_date": MONDAY.isoformat()}
        ),
    )
    b = bundle(MONDAY, history(MONDAY), [race(42.2, 16)], cfg)
    assert b["adaptation"]["adapted_type"] != "CALIBRATION_AET_60M"
    assert b["adaptation"]["workout"]["duration_min"] <= 45


# --- T8: Switching to weekend-only schedule has no 3-week collapse or +57% jump -------------------------

def test_t8_switching_to_weekend_only_has_no_collapse_or_spike():
    acts = history(MONDAY, weekly_km=50.0, days=84)
    cfg = EngineConfig(
        day_constraints={
            "0": OFF, "1": OFF, "2": OFF, "3": OFF, "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "AUTO", "max_duration_min": 180},
        },
    )
    days = follow(cfg, [race(21.1, 16)], 8, initial_acts=acts)
    weeks = weekly(days)
    # No dramatic week-to-week jump (>35%) when week 6 arrives
    for a, b in zip(weeks[:-1], weeks[1:]):
        if a > 0:
            assert b <= 1.35 * a, weeks
    # Smooth monotonic build with no collapse below 25 km/wk or >35% single-week jump
    assert min(weeks) >= 25.0, weeks
    for i in range(0, len(days), 7):
        sat, sun = days[i + 5], days[i + 6]
        if sat["kind"] == "LONG" and sun["kind"] == "EASY":
            assert sun["km"] <= 1.12 * sat["km"] + 0.2, (i // 7, sat, sun)


# --- T9: Marathon overspending protects LONG ahead of HARD -----------------------------------------------

def test_t9_marathon_overspending_protects_long_run_ahead_of_hard():
    days = follow(EngineConfig(), [race(42.2, 16)], 6, weekly_km=50.0,
                  actual=lambda i, d: round(1.35 * d["km"], 2) if d["km"] > 0 else 0.0)
    long_count = sum(1 for d in days if d["kind"] == "LONG")
    hard_count = sum(1 for d in days if d["kind"] == "HARD")
    assert long_count >= 4, (long_count, hard_count)


# --- T10: Balanced WU/CD (no cooldown bloat), no test padding, honest EASY load --------------------------

def test_t10_cooldown_capped_and_downgraded_hard_uses_easy_load():
    acts = history(MONDAY, weekly_km=60.0, days=84)
    cfg = EngineConfig(weather_enabled=False)
    b = bundle(MONDAY, acts, [race(42.2, 16)], cfg)
    ctx = SessionContext(
        today=MONDAY, cfg=cfg, zones=ZONES,
        metrics=compute_daily_metrics(
            [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(90)],
            acts, cfg, zones_info=ZONES, extend_to_today=True, today_ref=MONDAY,
        ),
        races=[race(42.2, 16)], season={**b["periodization"], "active_phase": "Build", "active_week_target_km": 80.0},
        modality="HYBRID", treadmill=False, weather={}, easy_pace=330.0, race_km=42.2,
        acclimation_pct=0.0, hard_scale=1.0, progression={}, recency={}, nudges={},
        last_hard_failed=False, intensity_high=False, test_due=None, longest_30d_km=16.0,
    )
    for wtype in ("THRESHOLD", "HILL_REPS"):
        wo = build_workout(ctx, {"date": MONDAY.isoformat(), "kind": "HARD", "km": 15.0, "minutes": 78}, wtype)
        wu_m = re.search(r"Warmup\n- (\d+)m", wo["intervals_icu_syntax"])
        cd_m = re.search(r"Cooldown\n- (\d+)m", wo["intervals_icu_syntax"])
        assert wu_m and int(wu_m.group(1)) <= 20, wo["intervals_icu_syntax"]
        assert cd_m and int(cd_m.group(1)) <= 20, wo["intervals_icu_syntax"]
        assert wo["duration_min"] == 78 and "(~78 min)" in wo["summary"]

    # Assessment tests are not padded with huge cooldowns
    mas = build_workout(ctx, {"date": MONDAY.isoformat(), "kind": "HARD", "km": 15.0, "minutes": 78}, "ASSESSMENT_6M_MAS")
    cd_mas = re.search(r"Cooldown\n- (\d+)m", mas["intervals_icu_syntax"])
    assert not cd_mas or int(cd_mas.group(1)) <= 15, mas["intervals_icu_syntax"]

    # Short HARD run on Monday -> Tuesday downgrades to EASY with easy load
    tuesday = MONDAY + timedelta(days=1)
    b_tue = bundle(tuesday, history(tuesday, 50.0, 84) + [run(MONDAY, 6.0, hard=True)], [race(42.2, 16)], cfg)
    assert b_tue["daily_plan"]["days"][0]["kind"] in ("EASY", "REST")
    if b_tue["schedule"][0]["workout_type"] == "EASY_AEROBIC":
        expected_easy_load = b_tue["schedule"][0]["distance_km"] * b_tue["daily_plan"]["allowance"]["load_per_km"]
        assert abs(b_tue["schedule"][0]["load"] - expected_easy_load) <= 3.0


# --- T11: _project rests on ILLNESS/INJURY days ----------------------------------------------------------

def test_t11_forecast_rests_on_illness_day():
    tags = {MONDAY: "ILLNESS"}
    res = plan(MONDAY, history(MONDAY, 50.0, 84), [race(42.2, 16)], EngineConfig(), tags=tags, outlook=True)
    assert res["days"][0]["kind"] == "REST"
    assert res["forecast"][0]["low_km"] < res["forecast"][0]["high_km"], res["forecast"][0]


# --- T12: API contract consistency (/api/plan-preview, /api/races, _STATE_CACHE) -------------------------

def test_t12_api_contracts_preview_races_and_cache(client):  # noqa: F811
    # POST and PUT /api/races reject negative target_peak_km with 400
    base = {"name": "Spring", "race_date": (date.today() + timedelta(weeks=12)).isoformat(), "distance_km": 42.2}
    assert client.post("/api/races", json={**base, "target_peak_km": -10}).status_code == 400
    created = client.post("/api/races", json=base).json()["race"]
    assert client.put(f"/api/races/{created['race_id']}", json={**base, "target_peak_km": -5}).status_code == 400

    # /api/plan-preview saved matches /api/dashboard
    dash = client.get("/api/dashboard").json()["daily_plan"]
    dash_wk = round(sum(d["km"] for d in dash["days"][:7] if d["kind"] != "RACE"))
    prev = client.post("/api/plan-preview", json={"risk_tolerance": "NORMAL"}).json()
    assert prev["saved"]["next_7_days_km"] == dash_wk, (prev["saved"], dash_wk)

    # /api/simulate with VERY_HIGH does not poison cache for NORMAL
    main._invalidate_state_cache()
    assert client.post("/api/simulate", json={
        "hrv_z": 0.0, "hrv_cv": 5.5, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "risk_tolerance": "VERY_HIGH",
    }).status_code == 200
    from backend.engine_service import make_cache_key

    normal_key = make_cache_key(main.cfg, date.today())
    with main._STATE_CACHE_LOCK:
        assert normal_key not in main._STATE_CACHE


# --- Build rate & recovery smoothness regressions ---------------------------------------------------------

def test_second_hard_session_transition_is_monotonic():
    from backend.daily_plan import _Inputs, _Planner, _week_cost, read_history
    from backend.long_run import LongRunSettings

    cfg = EngineConfig()
    acts = history(MONDAY, weekly_km=40.0, days=60)
    metrics = compute_daily_metrics(
        [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(60)],
        acts, cfg, zones_info=ZONES, extend_to_today=True, today_ref=MONDAY,
    )
    athlete = read_history(MONDAY, metrics, cfg, [], load_per_km=6.0, weekly_cap_km=120.0)
    inp = _Inputs(
        today=MONDAY, cfg=cfg, races=[], managed={}, managed_days=set(), load_per_km=6.0,
        easy_pace=330.0, typical_runs=5, typical_other_km=6.0, build_other_km=6.0,
        weekly_cap_km=120.0, maintain=False, long_day=LongRunSettings(cfg=cfg), signals=True,
    )
    planner = _Planner(inp, athlete, None, {})
    prev_km = 0.0
    for refill in [r * 0.5 for r in range(20, 140)]:
        wk = planner.weekly_km(refill)
        assert wk >= prev_km - 1e-6, (refill, prev_km, wk)
        prev_km = wk
    # Smooth load transition: 40 km with 2 hard runs must not jump by more than 4% over 39.9 km with 1 hard run.
    assert _week_cost(40.0) - _week_cost(39.9) <= 0.04


def test_long_b_race_does_not_stack_21d_comeback_after_recovery_week():
    b_race = RaceGoal(race_id="b43", name="43K B-Race", race_date=MONDAY + timedelta(weeks=4, days=4),
                      distance_km=43.2, priority="B")
    a_race = race(56.0, 12)
    days = follow(EngineConfig(), [b_race, a_race], 11, weekly_km=35.0)
    wks = weekly(days)
    pre_b = wks[3]
    # Week 5 is B-race week; week 6 is post-B recovery week (ADR-0010 holds hard sessions for 14 days).
    recovery_wk = days[5 * 7:6 * 7]
    assert all(d["kind"] in ("EASY", "REST") for d in recovery_wk)
    assert wks[5] < pre_b
    # Days 1-14 after Fri race (through wk 7 Fri) hold hard sessions (unified 2-week A/B recovery, Split 3A);
    # week 7 resumes cleanly with week 8 returning near pre-B-race volume and week 9 exceeding it.
    week7 = days[6 * 7:7 * 7]
    assert all(d["kind"] != "HARD" for d in week7[:5]), week7[:5]
    assert wks[6] >= pre_b * 0.70, wks
    assert wks[7] >= pre_b * 0.90, wks
    assert wks[8] > pre_b, wks
    assert max(d["risk_pct"] for d in days[6 * 7:]) <= days[6 * 7]["allowance"]["risk_ceiling_pct"] + 0.5


def test_weekday_easy_run_after_schedule_change_does_not_cancel_hard_sessions():
    # Seed 6-day/wk history at 40 km/wk (typical other ~5.6 km, long ~12 km)
    acts = history(MONDAY, weekly_km=40.0, days=84)
    # Switch to a 5-day/wk schedule (Mon/Tue/Wed/Thu/Sat) so weekday easy runs get slightly longer
    cfg = EngineConfig(
        risk_tolerance="NORMAL",
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 65},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
            "2": {"role": "AUTO", "max_duration_min": 65},
            "3": {"role": "AUTO", "max_duration_min": 75},
            "4": OFF,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": OFF,
        },
        auto_schedule_assessments=False,
    )
    days = follow(cfg, [race(42.2, 14)], 3, initial_acts=acts)
    for wk_idx in range(3):
        wk = days[wk_idx * 7:(wk_idx + 1) * 7]
        assert any(d["kind"] == "HARD" for d in wk), (wk_idx, wk)
    # Unplanned long run on Monday (16 km) must still downgrade Tuesday's hard session to EASY
    monday_long = acts + [run(MONDAY, 16.0, hard=False)]
    tuesday = MONDAY + timedelta(days=1)
    tue_plan = plan(tuesday, monday_long, [race(42.2, 14)], cfg, outlook=False)["days"][0]
    assert tue_plan["kind"] == "EASY" and tue_plan["code"] in ("RISK", "ALLOWANCE"), tue_plan


# --- S2 regression tests (W-04, W-05, W-06, W-22, M-08, R-06, plan_history fallback) ----------------------

@pytest.mark.parametrize("hist_days", [14, 27])
def test_s2_cold_start_80km_has_low_debt_and_full_brake(hist_days):
    acts = history(MONDAY, weekly_km=80.0, days=hist_days)
    well = [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(hist_days + 1)]
    metrics = compute_daily_metrics(well, acts, EngineConfig(), zones_info=ZONES, extend_to_today=True, today_ref=MONDAY)
    ath = read_history(MONDAY, metrics, EngineConfig(), [], 6.0, 120.0)
    assert ath.allowance.debt_ratio < 0.50, ath.allowance.debt_ratio
    assert ath.allowance.brake == 1.0, ath.allowance.brake


def test_s2_fixed_saturday_long_run_after_missed_friday_stays_under_45pct_and_comeback_rest_stays_rest():
    sat = MONDAY + timedelta(days=5)
    # Athlete runs Mon/Tue/Wed (6 km each = 18 km), misses Thu & Fri; Sat had fixed 20 km long run.
    acts = history(MONDAY, weekly_km=50.0, days=84) + [run(MONDAY + timedelta(days=i), 6.0) for i in range(3)]
    cfg = EngineConfig(
        day_constraints={
            "0": AUTO, "1": AUTO, "2": AUTO, "3": AUTO, "4": AUTO,
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180}, "6": OFF,
        },
        auto_schedule_assessments=False,
    )
    prev = {
        "date": (sat - timedelta(days=1)).isoformat(),
        "days": [
            {"date": (sat - timedelta(days=1)).isoformat(), "kind": "EASY", "km": 7.0, "minutes": 36, "code": "NORMAL",
             "day_rule": "AUTO 75", "risk_tolerance": "NORMAL"},
            {"date": sat.isoformat(), "kind": "LONG", "km": 20.0, "minutes": 104, "code": "NORMAL",
             "day_rule": "PIN_LONG_RUN 180", "risk_tolerance": "NORMAL"},
        ],
    }
    res = plan(sat, acts, [race(42.2, 16)], cfg, previous=prev, outlook=False)
    sat_day = res["days"][0]
    assert sat_day["km"] <= (0.45 / 0.55) * 18.0 + 0.1, sat_day
    assert sat_day["code"] in ("WEEK_SHARE", "SINGLE_RUN", "ALLOWANCE", "RISK"), sat_day

    # Comeback REST stays REST (never falls back to old_km via `km or old_km`)
    from backend.daily_plan import _Inputs, _Planner, DayFacts
    from backend.long_run import LongRunSettings
    from backend.allowance import Comeback, start
    from backend.daily_plan import _Athlete

    inp = _Inputs(
        today=MONDAY, cfg=cfg, races=[], managed={}, managed_days=set(), load_per_km=6.0,
        easy_pace=330.0, typical_runs=4, typical_other_km=7.0, build_other_km=7.0,
        weekly_cap_km=80.0, maintain=True, long_day=LongRunSettings(cfg=cfg), signals=True,
    )
    from dataclasses import replace as dc_replace
    comeback_state = dc_replace(start(50.0 / 7.0 * 6.0, "NORMAL", 20.0 / 7.0 * 6.0), comeback=Comeback(0.6, 21))
    planner = _Planner(inp, _Athlete(comeback_state), None, {}, previous={
        "date": (MONDAY - timedelta(days=1)).isoformat(),
        "days": [{"date": MONDAY.isoformat(), "kind": "HARD", "km": 8.0, "code": "NORMAL",
                  "day_rule": "AUTO 75", "risk_tolerance": "NORMAL"}],
    })
    kept_kind, kept_km, kept_code = planner._keep_previous(MONDAY, "REST", 0.0, "REST_DAY", DayFacts(), 20.0)
    assert (kept_kind, kept_km, kept_code) == ("REST", 0.0, "COMEBACK")
    # Overspent balance downgrading HARD to REST also stays REST.
    overspent = dc_replace(start(50.0 / 7.0 * 6.0, "NORMAL", 20.0 / 7.0 * 6.0), balance=-50.0)
    planner_over = _Planner(inp, _Athlete(overspent), None, {}, previous={
        "date": (MONDAY - timedelta(days=1)).isoformat(),
        "days": [{"date": MONDAY.isoformat(), "kind": "HARD", "km": 8.0, "code": "NORMAL",
                  "day_rule": "AUTO 75", "risk_tolerance": "NORMAL"}],
    })
    assert planner_over._keep_previous(MONDAY, "REST", 0.0, "REST_DAY", DayFacts(), 0.0)[:2] == ("REST", 0.0)


def test_s2_plan_risk_easy_streak_zero_and_freezes_usual_during_comeback():
    acts = history(MONDAY, weekly_km=85.0, days=84)
    cfg = EngineConfig()
    well = [WellnessDay(day=MONDAY - timedelta(days=i), hrv_rmssd=60, rhr=50, sleep_hours=7.8) for i in range(85)]
    metrics = compute_daily_metrics(well, acts, cfg, zones_info=ZONES, extend_to_today=True, today_ref=MONDAY)
    pr = PlanRisk(MONDAY, metrics, cfg, {})
    for _ in range(6):
        pr.finish_day(12.5, 12.5 * 6.0, "EASY", 20.0, None)
    assert pr.streak == 0

    # W-22: _usual stays frozen across consecutive held days instead of compounding.
    pr2 = PlanRisk(MONDAY, metrics, cfg, {})
    expected_usual = sum(pr2.km_base[-21:]) / 21.0
    for _ in range(10):
        pr2.finish_day(0.0, 0.0, "EASY", 20.0, 0.90)
    assert pr2.km_base[-1] == pytest.approx(expected_usual * 0.90, abs=0.05)


def test_s2_sustained_strain_code_and_lighter_days_and_plan_history_fallback(client):  # noqa: F811
    from backend.plan_history import planned_rest_days, save_missed_reason

    # Day-0 REST/STRAIN must not zero out lighter_days when Days 1-6 are STRAIN_SUSTAINED/FATIGUE.
    acts = history(MONDAY, weekly_km=50.0, days=84)
    strained_well = {MONDAY - timedelta(days=i): {"hrv_rmssd": 32, "rhr": 62, "sleep_hours": 4.8} for i in range(7)}
    res = plan(MONDAY, acts, [race(42.2, 16)], EngineConfig(), wellness=strained_well, outlook=False)
    if res["strain_reasons"]:
        assert any(d["code"] == "STRAIN_SUSTAINED" for d in res["days"][1:]), res["days"][:7]
        assert res["lighter_days"] >= 1, res["days"][:7]

    # plan_history fallback: day wasn't opened, falls back to prior stored plan's 14-day schedule.
    start_day = MONDAY
    missed_day = start_day + timedelta(days=3)
    rest_day = start_day + timedelta(days=4)
    stored = {
        "date": start_day.isoformat(),
        "days": [
            {"date": (start_day + timedelta(days=i)).isoformat(), "kind": "REST" if i == 4 else "EASY",
             "km": 0.0 if i == 4 else 8.0}
            for i in range(14)
        ],
    }
    remember_plan(stored)
    assert rest_day in planned_rest_days(start_day + timedelta(days=7))
    assert save_missed_reason(missed_day, "BUSY") is True


def test_f2_w03_day0_calibration_respects_full_min_and_limit_km():
    from backend.sessions import today_adaptation

    sat = MONDAY + timedelta(days=5)  # Saturday, large default duration cap
    acts = history(sat - timedelta(days=1), weekly_km=40.0, days=56)
    metrics = compute_daily_metrics([], acts, EngineConfig(), zones_info=ZONES, extend_to_today=True, today_ref=sat)
    cfg = EngineConfig(
        scheduled_calibration_test={"test_type": "AET_DRIFT_60M", "scheduled_date": sat.isoformat()},
        day_constraints={
            **{str(i): AUTO for i in range(7)},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
        },
    )
    p = plan(sat, acts, [race(42.2, 20)], cfg, outlook=False)
    item0 = p["days"][0]
    ctx = SessionContext(
        today=sat, cfg=cfg, zones=ZONES, metrics=metrics, races=[race(42.2, 20)],
        season={"target_race_terrain": "ROAD", "target_race_course_profile": None,
                "weeks": [{"start_date": MONDAY.isoformat(), "phase": "BUILD"}]},
        race_km=42.2,
        recency={"days_since_high_intensity": 3, "days_since_strides": 4, "days_since_long_run": 7},
        nudges={}, last_hard_failed=False, intensity_high=False, test_due=None,
        modality="HYBRID", treadmill=False, weather={}, acclimation_pct=0.0,
        hard_scale=1.0, progression=None, easy_pace=330.0,
        longest_30d_km=p["longest_recent_km"],
    )
    ad = today_adaptation(ctx, item0, [], None)
    # Must either defer/downgrade (when full 80m doesn't fit limit_km) or never exceed limit_km + small rounding
    assert ad["distance_km"] <= float(item0["limit_km"]) + 0.5, (ad["adapted_type"], ad["distance_km"], item0["limit_km"])

    # LTHR_30M defers to EASY_AEROBIC when dur_cap < 45 (never shrinks to a 14m "30m test")
    from backend.planner import evaluate_daily_gates
    gate = evaluate_daily_gates(
        metrics[-1], [], "CALIBRATION_LTHR_30M", cfg,
        target_race_distance_km=42.2, max_duration_cap_min=30,
    )
    assert gate["adapted_type"] == "EASY_AEROBIC" and gate["status"] == "DOWNGRADED"


def test_f2_w05_no_race_missed_fri_clamps_to_32_pct():
    sat = MONDAY + timedelta(days=5)
    acts = history(sat - timedelta(days=2), weekly_km=45.0, days=84)  # Thu last run, Fri missed
    cfg = EngineConfig(
        day_constraints={
            **{str(i): AUTO for i in range(7)},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
        },
    )
    p = plan(sat, acts, [], cfg, outlook=False)
    metrics = compute_daily_metrics([], acts, cfg, zones_info=ZONES, extend_to_today=True, today_ref=sat)
    problems = plan_problems(p, metrics, cfg, None, [])
    assert not any("above 32%" in prob for prob in problems), (p["days"][:3], problems)


def test_f2_m01_hard_only_risk_downgrades_do_not_detrain(monkeypatch):
    import backend.plan_risk as pr_mod
    from unittest.mock import patch

    orig_score = pr_mod.PlanRisk.score

    def _hard_gated_score(self, km, load, kind, longest):
        res = orig_score(self, km, load, kind, longest)
        if kind == "HARD" and km > 0.0:
            return {**res, "risk_pct": 60.0, "severity": 2}
        return {**res, "risk_pct": min(res["risk_pct"], 8.0), "severity": 0}

    acts = history(MONDAY - timedelta(days=1), weekly_km=50.0, days=84)
    with patch.object(pr_mod.PlanRisk, "score", _hard_gated_score):
        days = follow(EngineConfig(), [], 10, initial_acts=acts)
    wks = weekly(days)
    # 10-week all-easy athlete should maintain/grow, not collapse to ~41 km/wk (-16%)
    assert wks[-1] >= 46.5, wks
