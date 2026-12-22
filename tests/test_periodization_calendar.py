import os
import re
import tempfile
from datetime import date, timedelta
from backend.config import EngineConfig
from backend.models import ActivityIn, WellnessDay, BacktestRequest, PrescriptionRecord, RaceGoal
from backend.sanitizer import sanitize_activity, detect_data_gaps
from backend.physiology import (
    compute_daily_metrics, estimate_lthr_and_zones, compute_adaptive_deload_status,
    estimate_threshold_pace_prefit, evaluate_workout_compliance
)
from backend.planner import evaluate_daily_adaptation, build_structured_workout
from backend.periodization import (
    resolve_planned_workout_for_day, predict_race_times, build_14day_schedule, build_periodization_plan
)
from backend.backtester import run_backtest
from backend.intervals_client import parse_activities_csv, parse_intervals_activity, _convert_gap_to_sec_km, IntervalsClient, _parse_zone_times
from backend.database import (
    init_db, seed_realistic_dataset, save_activities, load_activities, save_wellness, load_wellness,
    save_settings, load_settings, log_post_run_feedback, save_prescriptions,
    load_prescriptions, save_races, load_races, delete_race, get_conn
)


def test_v40_rolling_14day_forward_simulation_reoptimizes_after_unplanned_hard_run():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    today = date(2026, 11, 24)  # Tuesday (PIN_SPEEDWORK)
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 55.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }
    # Athlete did an unplanned hard run on Monday (yesterday)
    unplanned_mon = [sanitize_activity(ActivityIn(
        activity_id="unp_mon", activity_date=today - timedelta(days=1), sport_type="Run",
        name="Unplanned Hard 10K", duration_min=48.0, distance_km=10.0, avg_hr=172, is_interval_or_race=True,
        time_in_zones_min={"Z1": 5.0, "Z2": 23.0, "Z3": 5.0, "Z4": 15.0, "Z5": 0.0}
    ), cfg)]

    sv = compute_athlete_state_vector(today, [green_m], unplanned_mon, zones, cfg)
    ad_today = select_optimal_workout(today, sv, green_m, [green_m], zones, cfg, macrocycle_phase="Build")
    sched = build_14day_schedule(
        today_adaptation=ad_today, zones_info=zones, modality="HYBRID", current_ctl=55.0,
        target_race_distance_km=21.1, macrocycle_phase="Build", cfg=cfg,
        daily_metrics=[green_m], sanitized_activities=unplanned_mon, state_vector=sv, start_day=today
    )
    assert len(sched) == 14
    # Day 0 (Tue) must NOT be quality due to Monday's unplanned hard run
    assert sched[0]["workout_type"] in ("EASY_AEROBIC", "EASY_STRIDES", "REST")
    # Never schedules back-to-back hard/long sessions across the entire 14-day horizon
    hard_or_long = {"THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3", "LONG_RUN", "RACE_PACE_LONG"}
    for i in range(13):
        assert not (sched[i]["workout_type"] in hard_or_long and sched[i + 1]["workout_type"] in hard_or_long), \
            f"Back-to-back hard/long detected on offsets {i} & {i+1}: {sched[i]['workout_type']} -> {sched[i+1]['workout_type']}"
    # Fridays (UNAVAILABLE) are always REST
    for d_item in sched:
        if d_item["weekday"] == "Fri":
            assert d_item["workout_type"] == "REST"
    # At least one Long Run and one Speedwork session appear in the 14-day rolling schedule
    types_14d = {d_item["workout_type"] for d_item in sched}
    assert types_14d & {"LONG_RUN", "RACE_PACE_LONG"}
    assert types_14d & {"THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3"}


def test_v401_progressive_macrocycle_mileage_wave_loading():
    from backend.periodization import estimate_current_weekly_km
    today = date.today()
    a_marathon = RaceGoal(
        race_id="m_a", name="Target Marathon", race_date=today + timedelta(weeks=18),
        distance_km=42.2, priority="A"
    )
    plan = build_periodization_plan([a_marathon], horizon_weeks=24, current_weekly_km=40.0)
    wks = plan["weeks"]
    assert plan["starting_weekly_km"] == 40.0
    assert plan["peak_projected_km"] > 55.0

    # Volume builds until recovery debt calls for a cutback; the timing comes from load, not a week count
    first_rec = next(i for i, w in enumerate(wks) if w["recovery_days"])
    build = [w["target_km"] for w in wks[:first_rec]]
    assert len(build) >= 3 and build == sorted(set(build))
    assert wks[first_rec]["recovery_trigger"] == "LOAD_DEBT"
    first_deload = next(w for w in wks if w["is_deload"])
    assert first_deload["target_km"] < build[-1]

    # Peak phase reaches higher mileage than W1, and Taper + Post-Race Recovery drop sharply
    taper_wks = [w for w in wks if w["phase"] == "Taper"]
    rec_wks = [w for w in wks if w["phase"] == "Post-Race Recovery"]
    assert len(taper_wks) == 2
    assert taper_wks[1]["target_km"] < taper_wks[0]["target_km"] < plan["peak_projected_km"]
    assert len(rec_wks) == 2
    assert rec_wks[0]["target_km"] < rec_wks[1]["target_km"] < plan["peak_projected_km"]

    # Verify estimate_current_weekly_km reflects actual recent 28-day volume (28 days * 5 km/day = 35 km/wk)
    sample_metrics = [{"run_km": 5.0} for _ in range(28)]
    assert estimate_current_weekly_km(sample_metrics) == 35.0


def test_v42_macrocycle_builds_from_actual_mileage():
    from backend.periodization import estimate_current_weekly_km, estimate_tss_per_km
    today = date.today()

    # 1. Athlete running 30 km/wk (28 days * 4.2857 km/day) with personal 8.5 rTSS/km ratio
    metrics_30 = [{"run_km": 30.0 / 7.0, "run_tss": (30.0 / 7.0) * 8.5} for _ in range(60)]
    assert abs(estimate_current_weekly_km(metrics_30) - 30.0) < 0.2
    assert abs(estimate_tss_per_km(metrics_30) - 8.5) < 0.1

    # Low-volume athlete (<20 km/wk) is safely floored at 20.0 km/wk
    metrics_low = [{"run_km": 1.5, "run_tss": 10.0} for _ in range(28)]
    assert estimate_current_weekly_km(metrics_low) == 20.0

    # 2. Race-distance peak targets scale from actual 30 km/wk (10K: 1.15x=34.5, 42.2K: 1.40x=42.0, 50K: 1.50x=45.0)
    plan_10k = build_periodization_plan(
        [RaceGoal(race_id="r10", name="10K", race_date=today + timedelta(weeks=18), distance_km=10.0, priority="A")],
        horizon_weeks=22, daily_metrics=metrics_30
    )
    plan_mar = build_periodization_plan(
        [RaceGoal(race_id="rm", name="Marathon", race_date=today + timedelta(weeks=18), distance_km=42.2, priority="A")],
        horizon_weeks=22, daily_metrics=metrics_30
    )
    plan_ult = build_periodization_plan(
        [RaceGoal(race_id="ru", name="50K Ultra", race_date=today + timedelta(weeks=18), distance_km=50.0, priority="A")],
        horizon_weeks=22, daily_metrics=metrics_30
    )
    assert plan_10k["starting_weekly_km"] == 30.0
    assert plan_mar["tss_per_km"] == 8.5
    # Marathon and 50K are both ramp-limited here, so recovery timing decides which peaks ~1 km higher
    assert plan_10k["peak_projected_km"] < min(plan_mar["peak_projected_km"], plan_ult["peak_projected_km"])
    # Verify personal tss_per_km drives target_tss (30 km * 8.5 = 255 rTSS, not hardcoded 6.8 * 30 = 204)
    assert abs(plan_mar["weeks"][0]["target_tss"] - round(30.0 * 8.5)) <= 2


def test_v42_14day_simulator_respects_taper_transition_and_race_day():
    from backend.selector import compute_athlete_state_vector, select_optimal_workout
    today = date.today()
    # Schedule an A-Race 10 days from today so the 14-day window crosses Taper -> Race Week -> Race Day
    race_day = today + timedelta(days=10)
    a_race = RaceGoal(race_id="a_taper", name="City Marathon", race_date=race_day, distance_km=42.2, priority="A")
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)

    plan = build_periodization_plan([a_race], horizon_weeks=16, current_weekly_km=60.0)
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 65.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }
    sv = compute_athlete_state_vector(today, [green_m], [], zones, cfg)
    ad_today = select_optimal_workout(
        today, sv, green_m, [green_m], zones, cfg,
        target_race_distance_km=42.2, macrocycle_phase=plan["active_phase"],
        week_target_km=plan["active_week_target_km"], races=[a_race]
    )
    sched = build_14day_schedule(
        today_adaptation=ad_today, zones_info=zones, modality="HYBRID", current_ctl=65.0,
        target_race_distance_km=42.2, macrocycle_phase=plan["active_phase"], cfg=cfg,
        daily_metrics=[green_m], sanitized_activities=[], state_vector=sv, start_day=today,
        periodization=plan, races=[a_race]
    )
    assert len(sched) == 14
    by_date = {item["date"]: item for item in sched}

    # Scheduled A-Race day is locked as RACE_EXECUTION
    assert by_date[race_day.isoformat()]["workout_type"] == "RACE_EXECUTION"
    assert "City Marathon" in by_date[race_day.isoformat()]["title"]

    # 48h pre-race shakeout (race_day - 2 and race_day - 1) are strictly EASY_STRIDES or REST
    d_m2 = (race_day - timedelta(days=2)).isoformat()
    d_m1 = (race_day - timedelta(days=1)).isoformat()
    assert by_date[d_m2]["workout_type"] in ("EASY_STRIDES", "REST")
    assert by_date[d_m1]["workout_type"] in ("EASY_STRIDES", "REST")

    # Verify per-day macrocycle_phase transitions across the 14-day window (not frozen on Day 0's phase)
    phases_seen = {item["macrocycle_phase"] for item in sched}
    assert len(phases_seen) >= 2
    assert "Race Week (A)" in phases_seen


def test_v43_durability_adjusts_marathon_prediction():
    from backend.periodization import compute_durability_profile

    # Same CS (250 s/km = 4:10/km), D' (180m), CTL (55):
    # Durable marathoner: 2.0% Pa:Hr decoupling + 85 km/wk
    # Fragile / low-volume runner: 7.5% Pa:Hr decoupling + 25 km/wk
    preds_durable = predict_race_times(250.0, d_prime_m=180.0, ctl=55.0, median_pahr_90d=2.0, weekly_km_28d=85.0)
    preds_fragile = predict_race_times(250.0, d_prime_m=180.0, ctl=55.0, median_pahr_90d=7.5, weekly_km_28d=25.0)

    # 5K, 10K (2P hyperbolic) and HM (Riegel 1.06) remain anchored without unvalidated durability terms
    assert preds_durable[0]["pace_sec_km"] == preds_fragile[0]["pace_sec_km"]
    assert preds_durable[1]["pace_sec_km"] == preds_fragile[1]["pace_sec_km"]
    assert preds_durable[2]["pace_sec_km"] == preds_fragile[2]["pace_sec_km"]

    # Marathon uses Vickers & Vertosick (2016) weekly mileage equation: higher volume predicts faster marathon
    assert preds_durable[3]["pace_sec_km"] < preds_fragile[3]["pace_sec_km"]
    mar_gap = preds_fragile[3]["pace_sec_km"] - preds_durable[3]["pace_sec_km"]
    assert mar_gap > 3.0

    # Verify compute_durability_profile extracts 90d median Pa:Hr and 28d weekly km
    sample_metrics = [{"run_km": 10.0, "pa_hr_valid_pct": (2.0 if i % 2 == 0 else 4.0)} for i in range(60)]
    prof = compute_durability_profile(sample_metrics)
    assert prof["median_pahr_90d"] == 3.0
    assert prof["weekly_km_28d"] == 70.0


def test_v50_trail_ultra_vert_periodization_and_gap_prediction():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date.today()

    trail_ultra = RaceGoal(
        race_id="tu_1", name="Drakensberg 60K Trail", race_date=today + timedelta(weeks=16),
        distance_km=60.0, priority="A", elevation_gain_m=2400.0, terrain="TRAIL"
    )
    plan = build_periodization_plan([trail_ultra], horizon_weeks=20, current_weekly_km=50.0)
    assert plan["target_race_terrain"] == "TRAIL"
    assert plan["peak_projected_vert_m"] >= 1500
    taper_wks = [w for w in plan["weeks"] if w["phase"] == "Taper"]
    assert len(taper_wks) == 2 and taper_wks[1]["target_vert_m"] < plan["peak_projected_vert_m"]

    # Build/Peak Long Run & Hill Repeats include explicit vertical gain cues in summary & ICU syntax
    lr_trail = build_structured_workout(
        "LONG_RUN", zones, "HYBRID", current_ctl=65.0, target_race_distance_km=60.0,
        macrocycle_phase="Peak / Specific", week_target_km=75.0, max_duration_cap_min=210,
        target_vert_m=2000.0, target_race_terrain="TRAIL"
    )
    hill_trail = build_structured_workout(
        "HILL_REPS", zones, "HYBRID", current_ctl=65.0, target_race_distance_km=60.0,
        macrocycle_phase="Build", week_target_km=70.0, max_duration_cap_min=90,
        target_vert_m=1600.0, target_race_terrain="TRAIL"
    )
    assert "vert gain" in lr_trail["summary"] and "vert gain" in lr_trail["intervals_icu_syntax"]
    assert "vert gain" in hill_trail["summary"] and "vert gain" in hill_trail["intervals_icu_syntax"]

    # GAP-adjusted race predictor appends the upcoming Trail Ultra with d_eff = 60 + (2400/100)*0.8 = 79.2 km
    preds_trail = predict_race_times(250.0, d_prime_m=180.0, ctl=60.0, upcoming_a_race=trail_ultra)
    assert len(preds_trail) == 5
    target_pred = preds_trail[-1]
    assert target_pred["is_target_race"] is True
    assert abs(target_pred["effective_gap_km"] - 79.2) < 0.1
    # Flat 60 km road race predicts faster than 60 km +2400m trail race
    flat_ultra = RaceGoal(
        race_id="fu_1", name="Flat 60K Road", race_date=today + timedelta(weeks=16),
        distance_km=60.0, priority="A", elevation_gain_m=0.0, terrain="ROAD"
    )
    preds_flat = predict_race_times(250.0, d_prime_m=180.0, ctl=60.0, upcoming_a_race=flat_ultra)
    assert preds_flat[-1]["pace_sec_km"] < target_pred["pace_sec_km"]


def test_v50_low_compliance_holds_macrocycle_volume_ramp():
    from backend.physiology import compute_adherence_profile
    from backend.selector import compute_athlete_state_vector, select_optimal_workout

    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 11, 23)

    # 4 scored days in last 14d with low compliance (60%) + easy runs with high Z3-Z5 creep (24%)
    low_metrics = [
        {"date": (today - timedelta(days=i)).isoformat(), "compliance_score": 60 if i in (2, 5, 8, 11) else None}
        for i in range(14, 0, -1)
    ]
    prescriptions = [
        PrescriptionRecord(day=today - timedelta(days=i), workout_type="EASY_AEROBIC", title="Easy", target_duration_min=45.0)
        for i in (2, 5, 8)
    ]
    creepy_easy_acts = [
        sanitize_activity(ActivityIn(
            activity_id=f"ce_{i}", activity_date=today - timedelta(days=i), sport_type="Run",
            name="Easy Aerobic Run", duration_min=45.0, distance_km=8.0,
            time_in_zones_min={"Z1": 5.0, "Z2": 29.0, "Z3": 7.0, "Z4": 4.0, "Z5": 0.0}
        ), cfg)
        for i in (2, 5, 8)
    ]
    adh = compute_adherence_profile(low_metrics, creepy_easy_acts, prescriptions, zones, ref_date=today)
    assert adh["compliance_throttle"] is True
    assert adh["avg_compliance_14d"] == 60.0
    assert adh["easy_creep_pct_14d"] > 20.0
    assert adh["coaching_cue"] is not None

    # Macrocycle with compliance_throttle=True holds weekly build mileage flat at 0% growth
    a_race = RaceGoal(race_id="m_th", name="Marathon", race_date=today + timedelta(weeks=16), distance_km=42.2, priority="A")
    plan_normal = build_periodization_plan([a_race], horizon_weeks=18, current_weekly_km=45.0, compliance_throttle=False)
    plan_throttled = build_periodization_plan([a_race], horizon_weeks=18, current_weekly_km=45.0, compliance_throttle=True)
    assert plan_normal["weeks"][2]["target_km"] > plan_normal["weeks"][0]["target_km"]
    assert plan_throttled["weeks"][0]["target_km"] == plan_throttled["weeks"][1]["target_km"] == plan_throttled["weeks"][2]["target_km"] == 45.0

    # Coaching cue surfaces in Hero triggers
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.1, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 55.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0,
    }
    sv = compute_athlete_state_vector(today, [green_m], creepy_easy_acts, zones, cfg, week_target_km=45.0)
    ad = select_optimal_workout(today, sv, green_m, [green_m], zones, cfg, adherence_profile=adh)
    assert any("Compliance auto-throttle active" in t for t in ad["triggers"])


def test_v501_periodization_horizon_invariance():
    today = date.today()
    # Test A-races placed beyond 16W (at 17W, 20W, and 30W) so shorter viewports must still respect them
    for weeks_out, terrain, elev in ((17, "ROAD", 0.0), (20, "TRAIL", 1800.0), (30, "ROAD", 0.0)):
        a_race = RaceGoal(
            race_id=f"hi_{weeks_out}",
            name=f"Target Race {weeks_out}W",
            race_date=today + timedelta(weeks=weeks_out),
            distance_km=42.2,
            priority="A",
            elevation_gain_m=elev,
            terrain=terrain,
        )
        p16 = build_periodization_plan([a_race], horizon_weeks=16, current_weekly_km=40.0)
        p26 = build_periodization_plan([a_race], horizon_weeks=26, current_weekly_km=40.0)
        p52 = build_periodization_plan([a_race], horizon_weeks=52, current_weekly_km=40.0)
        p_auto = build_periodization_plan([a_race], horizon_weeks=0, current_weekly_km=40.0)

        # Weeks 1..16 (including Week 14) must be identical across 16W, 26W, 52W, and Auto
        for w in range(16):
            for field in ("target_km", "target_tss", "target_vert_m", "phase", "is_deload"):
                assert p16["weeks"][w][field] == p26["weeks"][w][field] == p52["weeks"][w][field] == p_auto["weeks"][w][field], \
                    f"Mismatch at W{w+1} ({field}) for {weeks_out}W race"

        # Weeks 1..26 must be identical across 26W and 52W
        for w in range(26):
            for field in ("target_km", "target_tss", "target_vert_m", "phase", "is_deload"):
                assert p26["weeks"][w][field] == p52["weeks"][w][field], \
                    f"Mismatch at W{w+1} ({field}) between 26W and 52W for {weeks_out}W race"

        # Active week context must never shift when changing horizon viewport
        assert p16["active_phase"] == p26["active_phase"] == p52["active_phase"]
        assert p16["active_week_target_km"] == p26["active_week_target_km"] == p52["active_week_target_km"]


def test_v51_training_calendar_weekly_totals_and_ui():
    from backend.periodization import build_training_calendar
    from backend.selector import compute_athlete_state_vector, select_optimal_workout

    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 11, 25)  # Wednesday
    # Scheduled A-Race 2 weeks out on Saturday
    race_day = date(2026, 12, 12)
    a_race = RaceGoal(race_id="cal_a", name="Coastal Half", race_date=race_day, distance_km=21.1, priority="A")

    # Log actual runs earlier in the current week (Mon 23rd) and last week (Thu 19th)
    past_acts = [
        sanitize_activity(ActivityIn(
            activity_id="p_lastwk", activity_date=date(2026, 11, 19), sport_type="Run",
            name="Tempo 10K", duration_min=50.0, distance_km=10.0, avg_hr=158.0, raw_tss=62.0
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="p_mon", activity_date=date(2026, 11, 23), sport_type="Run",
            name="Monday Easy", duration_min=45.0, distance_km=8.5, avg_hr=144.0, raw_tss=44.0
        ), cfg),
    ]
    green_m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 58.0, "ctl_ramp_7d": 1.2,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }
    plan = build_periodization_plan([a_race], horizon_weeks=16, current_weekly_km=50.0)
    sv = compute_athlete_state_vector(today, [green_m], past_acts, zones, cfg, week_target_km=plan["active_week_target_km"])
    ad_today = select_optimal_workout(
        today, sv, green_m, [green_m], zones, cfg,
        target_race_distance_km=21.1, macrocycle_phase=plan["active_phase"],
        week_target_km=plan["active_week_target_km"], races=[a_race]
    )

    cal = build_training_calendar(
        today_adaptation=ad_today, zones_info=zones, modality="HYBRID", current_ctl=58.0,
        target_race_distance_km=21.1, macrocycle_phase=plan["active_phase"], cfg=cfg,
        daily_metrics=[green_m], sanitized_activities=past_acts, state_vector=sv,
        start_day=today, periodization=plan, races=[a_race], weeks=4, past_weeks=1
    )

    # 1 past week + 4 projected weeks = 5 Monday-Sunday weeks
    assert len(cal["weeks"]) == 5
    for wk in cal["weeks"]:
        assert len(wk["days"]) == 7
        assert wk["days"][0]["weekday"] == "Mon" and wk["days"][6]["weekday"] == "Sun"
        # Weekly totals must equal exact sum of daily cards
        sum_km = round(sum(d["estimated_km"] for d in wk["days"]), 1)
        sum_min = sum(d["duration_min"] for d in wk["days"])
        assert abs(wk["estimated_total_km"] - sum_km) <= 0.1
        assert wk["estimated_total_min"] == sum_min
        assert wk["estimated_time_fmt"]

    # Past week reflects logged 10.0 km / 50 min
    wk_past = cal["weeks"][0]
    assert wk_past["is_past_week"] is True
    assert wk_past["estimated_total_km"] == 10.0
    assert wk_past["estimated_total_min"] == 50

    # Current week includes Monday's logged 8.5 km + Wednesday's today card + projected Thu-Sun
    wk_curr = cal["weeks"][1]
    assert wk_curr["is_current_week"] is True
    assert wk_curr["days"][0]["is_completed"] is True and wk_curr["days"][0]["estimated_km"] == 8.5
    assert wk_curr["days"][2]["is_today"] is True
    assert wk_curr["estimated_total_km"] > 8.5 and wk_curr["estimated_total_min"] > 45

    # Scheduled A-Race day appears with exact 21.1 km distance and RACE_EXECUTION
    all_days = {d["date"]: d for wk in cal["weeks"] for d in wk["days"]}
    assert race_day.isoformat() in all_days
    assert all_days[race_day.isoformat()]["workout_type"] == "RACE_EXECUTION"
    assert all_days[race_day.isoformat()]["estimated_km"] == 21.1

    # Verify Calendar UI elements & JS handlers are wired
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        fe_html = f.read()
    js_parts = [open(os.path.join(base_dir, "frontend", "app.js"), "r", encoding="utf-8").read()]
    js_dir = os.path.join(base_dir, "frontend", "js")
    if os.path.isdir(js_dir):
        for fn in sorted(os.listdir(js_dir)):
            if fn.endswith(".js"):
                js_parts.append(open(os.path.join(js_dir, fn), "r", encoding="utf-8").read())
    fe_js = "\n".join(js_parts)
    assert 'data-tab="calendar"' in fe_html and 'id="calendarBoard"' in fe_html and 'id="calSummaryGrid"' in fe_html
    assert "function renderCalendar(" in fe_js and "function inspectCalendarDay(" in fe_js


def test_v53_grade_weighted_eccentric_load_tiered_road_ultras_and_b_race_recovery():
    from backend.periodization import classify_course_profile
    cfg = EngineConfig()
    today = date.today()

    # 1. Grade-weighted downhill mechanical load: steeper -5% descent (50 m/km) > flat-equivalent descent (10 m/km)
    gentle_down = sanitize_activity(ActivityIn(
        activity_id="gd1", activity_date=today, sport_type="Run", name="Rolling Road",
        duration_min=90.0, distance_km=18.0, elevation_gain_m=180.0, elevation_loss_m=180.0, gap_sec_km=300.0
    ), cfg)
    steep_down = sanitize_activity(ActivityIn(
        activity_id="sd1", activity_date=today, sport_type="Run", name="Steep Road Descent",
        duration_min=90.0, distance_km=18.0, elevation_gain_m=180.0, elevation_loss_m=720.0, gap_sec_km=300.0
    ), cfg)
    assert steep_down.mechanical_load > gentle_down.mechanical_load + 40.0

    # 2. Course profile classification (Road Marathon -> Two Oceans -> Comrades Up/Down)
    assert classify_course_profile(42.2, 180.0, 180.0, "ROAD") == "FLAT"
    assert classify_course_profile(56.0, 1100.0, 1100.0, "ROAD") == "UNDULATING"
    assert classify_course_profile(89.0, 1850.0, 1150.0, "ROAD") == "UPHILL"
    assert classify_course_profile(89.0, 1150.0, 1850.0, "ROAD") == "DOWNHILL"

    # 3. Tiered Road Ultra Macrocycles: Comrades 89K gets 3-week taper & 3-week recovery + higher peak km than Two Oceans 56K
    comrades_down = RaceGoal(
        race_id="com_d", name="Comrades Down Run", race_date=today + timedelta(weeks=20),
        distance_km=89.0, priority="A", elevation_gain_m=1150.0, elevation_loss_m=1850.0, terrain="ROAD"
    )
    two_oceans_b = RaceGoal(
        race_id="to_b", name="Two Oceans 56K", race_date=today + timedelta(weeks=11),
        distance_km=56.0, priority="B", elevation_gain_m=1100.0, elevation_loss_m=1100.0, terrain="ROAD"
    )
    plan_com = build_periodization_plan([two_oceans_b, comrades_down], horizon_weeks=26, current_weekly_km=60.0)
    taper_wks = [w for w in plan_com["weeks"] if w["phase"] == "Taper"]
    rec_wks = [w for w in plan_com["weeks"] if w["phase"] == "Post-Race Recovery"]
    post_b_wks = [w for w in plan_com["weeks"] if w["phase"] == "Post-B-Race Recovery"]
    assert len(taper_wks) == 3
    assert taper_wks[0]["target_km"] > taper_wks[1]["target_km"] > taper_wks[2]["target_km"]
    assert len(rec_wks) == 3
    assert len(post_b_wks) == 2 and all(w["is_deload"] is True for w in post_b_wks)
    assert plan_com["target_race_course_profile"] == "DOWNHILL"
    assert plan_com["peak_projected_loss_m"] > plan_com["peak_projected_vert_m"] > 0

    # 4. Asymmetric Up vs Down Comrades race prediction
    comrades_up = RaceGoal(
        race_id="com_u", name="Comrades Up Run", race_date=today + timedelta(weeks=20),
        distance_km=87.0, priority="A", elevation_gain_m=1850.0, elevation_loss_m=1150.0, terrain="ROAD"
    )
    pred_up = predict_race_times(255.0, ctl=65.0, upcoming_a_race=comrades_up)[-1]
    pred_down = predict_race_times(255.0, ctl=65.0, upcoming_a_race=comrades_down)[-1]
    assert pred_up["course_profile"] == "UPHILL" and pred_down["course_profile"] == "DOWNHILL"
    assert pred_up["pace_sec_km"] > pred_down["pace_sec_km"]


def test_v544_physiological_peak_envelope_ctl_ramp_coupling_and_illness_anchor():
    from backend.periodization import estimate_current_weekly_km, estimate_historical_peak_weekly_km
    today = date.today()

    # 1. Comeback runner at 30 km/wk with 26 weeks to Comrades is NO LONGER trapped at 30 * 1.6 = 48 km/wk
    comrades = RaceGoal(
        race_id="com_env", name="Comrades 89K", race_date=today + timedelta(weeks=26),
        distance_km=89.0, priority="A", elevation_gain_m=1800.0, elevation_loss_m=1150.0, terrain="ROAD"
    )
    plan_default_ramp = build_periodization_plan([comrades], horizon_weeks=28, current_weekly_km=30.0, max_ctl_ramp_per_week=6.0)
    plan_higher_ramp = build_periodization_plan([comrades], horizon_weeks=28, current_weekly_km=30.0, max_ctl_ramp_per_week=8.5)
    plan_lower_ramp = build_periodization_plan([comrades], horizon_weeks=28, current_weekly_km=30.0, max_ctl_ramp_per_week=3.5)

    # Breaks cleanly past the old 48 km/wk static cap
    assert plan_default_ramp["peak_projected_km"] > 65.0
    # Raising max_ctl_ramp_per_week directly increases projected peak weekly mileage
    assert plan_lower_ramp["peak_projected_km"] < plan_default_ramp["peak_projected_km"] < plan_higher_ramp["peak_projected_km"]

    # 2. Explicit target_peak_km override on RaceGoal is respected
    comrades_custom = RaceGoal(
        race_id="com_ov", name="Comrades Custom", race_date=today + timedelta(weeks=26),
        distance_km=89.0, priority="A", target_peak_km=110.0
    )
    plan_ov = build_periodization_plan([comrades_custom], horizon_weeks=28, current_weekly_km=65.0, max_ctl_ramp_per_week=7.5)
    assert plan_ov["peak_projected_km"] >= 100.0 and plan_ov["peak_projected_km"] <= 110.0

    # 3. Illness-resistant Week 1 anchor & 365-day historical peak capacity
    # 62 days healthy at 70 km/wk (10 km/day), followed by 28 days with 10 days of ILLNESS (avg 40 km/wk)
    hist_metrics = (
        [{"run_km": 10.0, "state_tag": "NORMAL", "rtr_gate_active": False} for _ in range(62)]
        + [{"run_km": 0.0, "state_tag": "ILLNESS", "rtr_gate_active": False} for _ in range(10)]
        + [{"run_km": 8.9, "state_tag": "NORMAL", "rtr_gate_active": True} for _ in range(18)]
    )
    assert estimate_historical_peak_weekly_km(hist_metrics) == 70.0
    # Raw 28d avg is (18 * 8.9) / 4 = 40.05 km/wk; illness-resistant anchor blends up to 1.25x (~50.1 km/wk)
    anchored = estimate_current_weekly_km(hist_metrics)
    assert anchored > 48.0


def test_v545_midday_logged_run_not_double_counted():
    from backend.periodization import build_training_calendar
    from backend.selector import compute_week_progress, compute_athlete_state_vector, select_optimal_workout

    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    wed = date(2026, 11, 25)  # Wednesday
    mon = date(2026, 11, 23)  # Monday

    mon_run = sanitize_activity(ActivityIn(
        activity_id="m_run", activity_date=mon, sport_type="Run", name="Monday Easy",
        duration_min=50.0, distance_km=10.0, avg_hr=144.0, raw_tss=48.0
    ), cfg)
    wed_run = sanitize_activity(ActivityIn(
        activity_id="w_run", activity_date=wed, sport_type="Run", name="Wednesday Morning Run",
        duration_min=60.0, distance_km=12.0, avg_hr=146.0, raw_tss=56.0
    ), cfg)

    # 1. compute_week_progress() strictly sums prior days (< target_day) so today's logged run isn't subtracted before budgeting
    wp_before = compute_week_progress(wed, [mon_run], cfg, week_target_km=50.0)
    wp_with_today = compute_week_progress(wed, [mon_run, wed_run], cfg, week_target_km=50.0)
    assert wp_before["completed_km"] == 10.0
    assert wp_with_today["completed_km"] == 10.0
    assert wp_with_today["remaining_km"] == 40.0

    green_m = {
        "date": wed.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 58.0, "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.8,
    }
    a_race = RaceGoal(race_id="r_mid", name="Half", race_date=wed + timedelta(weeks=12), distance_km=21.1, priority="A")
    plan = build_periodization_plan([a_race], horizon_weeks=16, current_weekly_km=50.0)
    sv = compute_athlete_state_vector(wed, [green_m], [mon_run, wed_run], zones, cfg, week_target_km=50.0)
    ad = select_optimal_workout(wed, sv, green_m, [green_m], zones, cfg, target_race_distance_km=21.1, macrocycle_phase=plan["active_phase"], week_target_km=50.0, races=[a_race])

    # 2. build_14day_schedule() uses actual logged 12.0 km for i==0 -> week_completed_km = 10.0 (Mon) + 12.0 (Wed) = 22.0
    sched = build_14day_schedule(
        today_adaptation=ad, zones_info=zones, modality="HYBRID", current_ctl=58.0,
        target_race_distance_km=21.1, macrocycle_phase=plan["active_phase"], cfg=cfg,
        daily_metrics=[green_m], sanitized_activities=[mon_run, wed_run], state_vector=sv,
        start_day=wed, periodization=plan, races=[a_race],
    )
    assert sched[0]["week_completed_km"] == 22.0

    # 3. build_training_calendar() uses actual logged 12.0 km on today's card and weekly sum matches exact daily cards
    cal = build_training_calendar(
        today_adaptation=ad, zones_info=zones, modality="HYBRID", current_ctl=58.0,
        target_race_distance_km=21.1, macrocycle_phase=plan["active_phase"], cfg=cfg,
        daily_metrics=[green_m], sanitized_activities=[mon_run, wed_run], state_vector=sv,
        start_day=wed, periodization=plan, races=[a_race], weeks=2, past_weeks=0,
    )
    wk0 = cal["weeks"][0]
    wed_card = wk0["days"][2]
    assert wed_card["is_today"] is True
    assert wed_card["logged_today_km"] == 12.0
    assert wed_card["estimated_km"] == 12.0
    assert wed_card["duration_min"] == 60
    assert wk0["completed_km"] == 22.0
    assert abs(wk0["estimated_total_km"] - round(sum(d["estimated_km"] for d in wk0["days"]), 1)) <= 0.1


def test_v550_calibrated_hyperbolic_predictor_and_comrades_asymmetry():
    cs_pace = 250.0
    preds = predict_race_times(cs_pace_sec_km=cs_pace, d_prime_m=180.0, ctl=55.0)
    # 5 km predicted pace strictly faster than Critical Speed
    assert preds[0]["pace_sec_km"] < cs_pace
    # Monotonic 5K < 10K < HM < Marathon
    assert preds[0]["pace_sec_km"] < preds[1]["pace_sec_km"] < preds[2]["pace_sec_km"] < preds[3]["pace_sec_km"]

    # Comrades Up slower than Comrades Down
    today = date.today()
    com_up = RaceGoal(
        race_id="cu_550", name="Comrades Up", race_date=today + timedelta(weeks=20),
        distance_km=87.0, priority="A", elevation_gain_m=1850.0, elevation_loss_m=1150.0, terrain="ROAD"
    )
    com_down = RaceGoal(
        race_id="cd_550", name="Comrades Down", race_date=today + timedelta(weeks=20),
        distance_km=89.0, priority="A", elevation_gain_m=1150.0, elevation_loss_m=1850.0, terrain="ROAD"
    )
    p_up = predict_race_times(cs_pace, d_prime_m=180.0, ctl=65.0, upcoming_a_race=com_up)[-1]
    p_dn = predict_race_times(cs_pace, d_prime_m=180.0, ctl=65.0, upcoming_a_race=com_down)[-1]
    assert p_up["pace_sec_km"] > p_dn["pace_sec_km"]


def test_v550_compliance_throttle_no_downward_ratchet_and_comrades_peak_weeks():
    today = date.today()
    a_mar = RaceGoal(race_id="th_mar", name="Marathon", race_date=today + timedelta(weeks=18), distance_km=42.2, priority="A")
    plan_th = build_periodization_plan([a_mar], horizon_weeks=16, current_weekly_km=50.0, compliance_throttle=True)
    # Volume held flat accrues no recovery debt, so no cutback and no downward ratchet
    non_deload_early = [w["target_km"] for w in plan_th["weeks"][:10] if not w["is_deload"] and w["phase"] not in ("Taper", "Race Week (A)")]
    assert len(non_deload_early) >= 6
    assert all(km == 50.0 for km in non_deload_early), f"Downward ratchet detected under throttle: {non_deload_early}"

    # Comrades 89 km (taper_len=3) receives >= 4 Peak / Specific weeks
    comrades = RaceGoal(
        race_id="com_pk", name="Comrades 89K", race_date=today + timedelta(weeks=20),
        distance_km=89.0, priority="A", elevation_gain_m=1800.0, elevation_loss_m=1150.0, terrain="ROAD"
    )
    plan_com = build_periodization_plan([comrades], horizon_weeks=24, current_weekly_km=60.0)
    peak_wks = [w for w in plan_com["weeks"] if w["phase"].startswith("Peak / Specific")]
    taper_wks = [w for w in plan_com["weeks"] if w["phase"] == "Taper"]
    assert len(taper_wks) == 3
    assert len(peak_wks) >= 4


def test_v560_asymmetric_race_pacing_plan_and_medal_seeding_bands():
    from backend.periodization import build_race_pacing_plan

    cfg = EngineConfig(lthr_override_bpm=170, max_hr_default=190)
    zones = estimate_lthr_and_zones([], [], cfg)
    dur_prof = {"median_pahr_90d": 3.2, "weekly_km_28d": 75.0}
    today = date.today()

    # 1. Comrades Up (UPHILL): conservative first half (slower pace_sec_km than 2nd half) + Comrades medal band
    com_up = RaceGoal(
        race_id="cu_560", name="Comrades Up Run", race_date=today + timedelta(weeks=20),
        distance_km=87.0, priority="A", elevation_gain_m=1850.0, elevation_loss_m=1150.0, terrain="ROAD"
    )
    pred_up = predict_race_times(255.0, ctl=65.0, upcoming_a_race=com_up)[-1]
    plan_up = build_race_pacing_plan(com_up, pred_up, zones, dur_prof)
    assert plan_up is not None and plan_up["course_profile"] == "UPHILL"
    assert plan_up["first_half"]["target_pace_sec_km"] > plan_up["second_half"]["target_pace_sec_km"]
    assert plan_up["first_half"]["hr_ceiling_bpm"] < plan_up["second_half"]["hr_ceiling_bpm"]
    assert plan_up["medal_context"]["category"] == "Comrades Medal Band"
    assert plan_up["medal_context"]["projected_band"] in ("Silver", "Bill Rowan", "Robert Mtshali", "Bronze", "Vic Clapham", "Over 12:00 Cut-off")
    assert len(plan_up["execution_cues"]) >= 3

    # 2. Comrades Down (DOWNHILL): quad-protective early pacing + planned late eccentric fade (2nd half slower than 1st half)
    com_down = RaceGoal(
        race_id="cd_560", name="Comrades Down Run", race_date=today + timedelta(weeks=20),
        distance_km=89.0, priority="A", elevation_gain_m=1150.0, elevation_loss_m=1850.0, terrain="ROAD"
    )
    pred_dn = predict_race_times(255.0, ctl=65.0, upcoming_a_race=com_down)[-1]
    plan_dn = build_race_pacing_plan(com_down, pred_dn, zones, dur_prof)
    assert plan_dn is not None and plan_dn["course_profile"] == "DOWNHILL"
    assert plan_dn["second_half"]["target_pace_sec_km"] > plan_dn["first_half"]["target_pace_sec_km"]
    assert plan_dn["first_half"]["hr_ceiling_bpm"] <= zones["zones"][1]["hr_max"]
    assert plan_dn["medal_context"]["category"] == "Comrades Medal Band"

    # 3. Two Oceans 56 km (UNDULATING): near-even GAP split + Two Oceans medal band
    two_oceans = RaceGoal(
        race_id="to_560", name="Two Oceans 56K", race_date=today + timedelta(weeks=16),
        distance_km=56.0, priority="A", elevation_gain_m=1100.0, elevation_loss_m=1100.0, terrain="ROAD"
    )
    pred_to = predict_race_times(255.0, ctl=65.0, upcoming_a_race=two_oceans)[-1]
    plan_to = build_race_pacing_plan(two_oceans, pred_to, zones, dur_prof)
    assert plan_to is not None and plan_to["course_profile"] == "UNDULATING"
    assert abs(plan_to["first_half"]["target_pace_sec_km"] - plan_to["second_half"]["target_pace_sec_km"]) < 6.0
    assert plan_to["medal_context"]["category"] == "Two Oceans Medal Band"
    assert plan_to["medal_context"]["projected_band"] in ("Silver", "Sainsbury", "Bronze", "Blue")

    # 4. Flat Road Marathon (42.2 km): slight negative split + Comrades seeding batch indicator
    marathon = RaceGoal(
        race_id="mar_560", name="Flat City Marathon", race_date=today + timedelta(weeks=14),
        distance_km=42.2, priority="A", elevation_gain_m=140.0, elevation_loss_m=140.0, terrain="ROAD"
    )
    # 3:10:00 marathon -> 11400s / 42.2 = 270.1 s/km -> Batch C (< 3:20)
    plan_mar = build_race_pacing_plan(marathon, {"pace_sec_km": 270.1}, zones, dur_prof)
    assert plan_mar is not None and plan_mar["course_profile"] == "FLAT"
    assert plan_mar["first_half"]["target_pace_sec_km"] > plan_mar["second_half"]["target_pace_sec_km"]
    assert plan_mar["medal_context"]["seeding_batch"] == "Batch C"

    # Sub-21.1 km race returns None
    race_10k = RaceGoal(race_id="r10_560", name="10K", race_date=today + timedelta(weeks=6), distance_km=10.0, priority="A")
    assert build_race_pacing_plan(race_10k, {"pace_sec_km": 240.0}, zones, dur_prof) is None


def test_v560_qualifier_b_race_orchestration_marathon_and_ultra():
    today = date.today()
    comrades_a = RaceGoal(
        race_id="com_q_a", name="Comrades 89K", race_date=today + timedelta(weeks=20),
        distance_km=89.0, priority="A", elevation_gain_m=1800.0, elevation_loss_m=1150.0, terrain="ROAD"
    )

    # Case 1: 42.2 km marathon qualifier B-race at week 9 -> 1-wk Qualifier Mini-Taper (72%) -> 1-wk Post-B-Race Recovery (55%)
    # -> stepped return over three weeks (ADR-0009 section 4) -> >=90% resume
    mar_qual = RaceGoal(
        race_id="mar_q_b", name="Seeding Marathon", race_date=today + timedelta(weeks=9),
        distance_km=42.2, priority="B", is_qualifier=True
    )
    plan_m = build_periodization_plan([mar_qual, comrades_a], horizon_weeks=24, current_weekly_km=60.0)
    wks_m = plan_m["weeks"]
    q_idx = next(i for i, w in enumerate(wks_m) if w["phase"] == "Qualifier Mini-Taper")
    # The mini-taper scales normal volume, so undo any recovery reduction in the week before
    pre_q_km = wks_m[q_idx - 1]["target_km"] / (wks_m[q_idx - 1]["volume_multiplier"] or 1.0)
    assert abs(wks_m[q_idx]["target_km"] - round(pre_q_km * 0.72, 1)) <= 1.0
    assert wks_m[q_idx + 1]["phase"] == "Post-B-Race Recovery" and wks_m[q_idx + 1]["is_deload"] is True
    assert abs(wks_m[q_idx + 1]["target_km"] - round(pre_q_km * 0.55, 1)) <= 1.0
    assert wks_m[q_idx + 2]["phase"] != "Post-B-Race Recovery"
    back_m = [w["target_km"] for w in wks_m[q_idx + 1:q_idx + 6]]
    assert back_m == sorted(back_m) and abs(back_m[1] - pre_q_km * 0.68) <= 1.0
    assert back_m[4] >= round(pre_q_km * 0.90, 1)

    # Case 2: 56 km Two Oceans stepping-stone B-race at week 9 -> 1-wk Qualifier Mini-Taper -> 2-wk Post-B-Race Recovery (45% -> 68%) -> 80% -> 92% -> resume
    to_qual = RaceGoal(
        race_id="to_q_b", name="Two Oceans 56K", race_date=today + timedelta(weeks=9),
        distance_km=56.0, priority="B", is_qualifier=True
    )
    plan_u = build_periodization_plan([to_qual, comrades_a], horizon_weeks=24, current_weekly_km=60.0)
    wks_u = plan_u["weeks"]
    qu_idx = next(i for i, w in enumerate(wks_u) if w["phase"] == "Qualifier Mini-Taper")
    pre_qu_km = wks_u[qu_idx - 1]["target_km"] / (wks_u[qu_idx - 1]["volume_multiplier"] or 1.0)
    assert wks_u[qu_idx + 1]["phase"] == "Post-B-Race Recovery" and wks_u[qu_idx + 2]["phase"] == "Post-B-Race Recovery"
    assert abs(wks_u[qu_idx + 1]["target_km"] - round(pre_qu_km * 0.45, 1)) <= 1.0
    assert abs(wks_u[qu_idx + 2]["target_km"] - round(pre_qu_km * 0.68, 1)) <= 1.0
    assert wks_u[qu_idx + 3]["phase"] != "Post-B-Race Recovery"
    assert abs(wks_u[qu_idx + 3]["target_km"] - round(pre_qu_km * 0.80, 1)) <= 1.0
    assert wks_u[qu_idx + 5]["target_km"] >= round(pre_qu_km * 0.90, 1)


def test_v561_zero_decay_deload_recency_anchor_manual_override_and_feasibility():
    from backend.periodization import estimate_current_weekly_km

    today = date.today()

    # 1. Building resumes at or above pre-recovery volume instead of decaying
    mar = RaceGoal(race_id="nd_mar", name="City Marathon", race_date=today + timedelta(weeks=18), distance_km=42.2, priority="A")
    plan = build_periodization_plan([mar], horizon_weeks=18, current_weekly_km=40.0, max_ctl_ramp_per_week=6.0)
    wks = plan["weeks"]
    first_rec = next(i for i, w in enumerate(wks) if w["recovery_days"])
    after = next(w for w in wks[first_rec:] if not w["recovery_days"])
    assert after["target_km"] >= wks[first_rec - 1]["target_km"]

    # 2. Recency-weighted anchor: ramping up (20, 20, 45, 50 km -> 28d avg 33.75, 14d avg 47.5) lifts anchor above 28d mean
    ramp_metrics = (
        [{"run_km": 20.0 / 7.0, "state_tag": "NORMAL"} for _ in range(14)]
        + [{"run_km": 45.0 / 7.0, "state_tag": "NORMAL"} for _ in range(7)]
        + [{"run_km": 50.0 / 7.0, "state_tag": "NORMAL"} for _ in range(7)]
    )
    rec_anchor = estimate_current_weekly_km(ramp_metrics)
    assert rec_anchor >= 40.0  # 1.20 * 33.75 = 40.5 km/wk (up from flat 33.8)

    # Travel down week also triggers disruption-resilient healthy 90d blend
    travel_metrics = (
        [{"run_km": 60.0 / 7.0, "state_tag": "NORMAL"} for _ in range(62)]
        + [{"run_km": 1.0, "state_tag": "TRAVEL"} for _ in range(10)]
        + [{"run_km": 56.0 / 7.0, "state_tag": "NORMAL"} for _ in range(18)]
    )
    assert estimate_current_weekly_km(travel_metrics) > 45.0

    # 3. Manual starting_weekly_km_override persists in EngineConfig and anchors Week 1 + guardrail note when jumping far above logged volume
    cfg_ov = EngineConfig(starting_weekly_km_override=55.0)
    dumped = cfg_ov.export_persisted()
    assert dumped["starting_weekly_km_override"] == 55.0
    cfg_re = EngineConfig()
    cfg_re.apply_persisted(dumped)
    assert cfg_re.starting_weekly_km_override == 55.0

    low_hist = [{"run_km": 30.0 / 7.0, "state_tag": "NORMAL"} for _ in range(28)]
    comrades = RaceGoal(
        race_id="com_feas", name="Comrades 89K", race_date=today + timedelta(weeks=12),
        distance_km=89.0, priority="A", target_peak_km=110.0
    )
    plan_short = build_periodization_plan([comrades], horizon_weeks=16, daily_metrics=low_hist, max_ctl_ramp_per_week=6.0)
    assert plan_short["peak_feasibility"]["feasible"] is False
    assert plan_short["peak_feasibility"]["shortfall_km"] > 0.0
    assert plan_short["peak_feasibility"]["warning"] is not None

    plan_manual = build_periodization_plan(
        [comrades], horizon_weeks=16, daily_metrics=low_hist,
        max_ctl_ramp_per_week=6.0, starting_weekly_km_override=60.0
    )
    assert plan_manual["starting_weekly_km"] == 60.0
    assert plan_manual["starting_anchor_source"] == "MANUAL_OVERRIDE"
    assert plan_manual["peak_projected_km"] > plan_short["peak_projected_km"]
    assert plan_manual["peak_feasibility"]["override_guardrail_note"] is not None


def test_v562_race_day_fitness_and_times_projection_85_vs_100_with_capped_cs():
    from backend.periodization import project_race_day_fitness_and_times, compute_durability_profile

    cfg = EngineConfig(tau1_fitness=42.0, tau2_fatigue=7.0, max_ctl_ramp_per_week=6.0)
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date.today()
    comrades = RaceGoal(
        race_id="com_proj", name="Comrades Down Run", race_date=today + timedelta(weeks=20),
        distance_km=89.0, priority="A", elevation_gain_m=1150.0, elevation_loss_m=1850.0, terrain="ROAD"
    )
    # 60 days of steady 45 km/wk running + 12 TSS/d cross-training, current CTL = 48.0, ATL = 49.0
    metrics = [
        {
            "date": (today - timedelta(days=59 - i)).isoformat(),
            "run_km": 45.0 / 7.0,
            "run_tss": 45.0,
            "cross_train_tss": 12.0,
            "ctl": 48.0,
            "atl": 49.0,
            "pa_hr_valid_pct": 4.2,
            "state_tag": "NORMAL",
        }
        for i in range(60)
    ]
    plan = build_periodization_plan([comrades], horizon_weeks=24, daily_metrics=metrics, max_ctl_ramp_per_week=6.0)
    dur_prof = compute_durability_profile(metrics)
    cur_preds = predict_race_times(
        zones["cs_pace_sec_km"], d_prime_m=zones["d_prime_m"], ctl=48.0,
        median_pahr_90d=dur_prof["median_pahr_90d"], weekly_km_28d=dur_prof["weekly_km_28d"],
        upcoming_a_race=comrades,
    )

    proj = project_race_day_fitness_and_times(
        upcoming_a_race=comrades,
        periodization=plan,
        daily_metrics=metrics,
        zones_info=zones,
        cfg=cfg,
        durability_profile=dur_prof,
        current_predictions=cur_preds,
        today=today,
    )
    assert proj is not None
    assert proj["carried_daily_cross_train_tss"] == 12.0
    s85 = proj["realistic_85"]
    s100 = proj["ceiling_100"]

    # 1. 100% compliance builds higher Peak CTL, Race-Day CTL, and Peak 4wk km than 85% realistic
    assert s100["peak_ctl"] > s85["peak_ctl"] > proj["current_ctl"]
    assert s100["race_day_ctl"] > s85["race_day_ctl"]
    assert s100["peak_4wk_km"] > s85["peak_4wk_km"]

    # 2. Taper sheds acute fatigue so Race-Day TSB is positive (fresh on race morning)
    assert s100["race_day_tsb"] > 5.0 and s85["race_day_tsb"] > 5.0

    # 3. Speculative CTL->CS gain projections removed (cs_gain_pct == 0.0; volume drives Vickers & Vertosick times)
    assert s85["cs_gain_pct"] == 0.0 and s100["cs_gain_pct"] == 0.0
    assert proj["cs_gain_cap_pct"] == 0.0

    # 4. Comparison rows show faster times at 100% Ceiling <= 85% Realistic < Current Fitness for Marathon & Comrades
    assert len(proj["comparison_rows"]) == len(cur_preds)
    com_row = proj["comparison_rows"][-1]
    assert com_row["is_target_race"] is True
    assert com_row["ceiling_100_delta_sec"] < com_row["realistic_85_delta_sec"] < 0
    assert com_row["ceiling_100_pace_sec_km"] < com_row["realistic_85_pace_sec_km"]


def test_v564_completed_today_state_and_actual_run_forward_simulation():
    from backend.periodization import assemble_adaptation_bundle, build_training_calendar
    from backend.physiology import compute_adherence_profile

    # Tue (today) has a hard Threshold run already logged; Wed (tomorrow) is AUTO
    today = date(2026, 11, 24)  # Tuesday
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 60},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
            "2": {"role": "AUTO", "max_duration_min": 90},
            "3": {"role": "AUTO", "max_duration_min": 75},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150},
            "6": {"role": "AUTO", "max_duration_min": 75},
        }
    )
    well = [WellnessDay(day=today - timedelta(days=29 - i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.8) for i in range(30)]
    acts = []
    # Consistent history + a hard Threshold run logged ALREADY TODAY
    for i in range(28):
        d_i = today - timedelta(days=28 - i)
        if d_i.weekday() in (0, 2, 5):
            acts.append(sanitize_activity(ActivityIn(
                activity_id=f"h_{i}", activity_date=d_i, sport_type="Run", name="Easy Run",
                duration_min=45.0, distance_km=8.0, avg_hr=144.0, raw_tss=44.0
            ), cfg))
    today_thr = sanitize_activity(ActivityIn(
        activity_id="today_thr_done", activity_date=today, sport_type="Run", name="Threshold 4x8m",
        duration_min=55.0, distance_km=11.5, elevation_gain_m=90.0, elevation_loss_m=90.0,
        avg_hr=170.0, is_interval_or_race=True, raw_tss=82.0,
        time_in_zones_min={"Z1": 10.0, "Z2": 15.0, "Z3": 4.0, "Z4": 24.0, "Z5": 2.0},
    ), cfg)
    acts.append(today_thr)

    today_rx = PrescriptionRecord(
        day=today, workout_type="THRESHOLD", title="Lactate Threshold 4x8m",
        target_duration_min=55.0, target_zone="Z4", target_quality_min=24.0
    )
    zones = estimate_lthr_and_zones(acts, well, cfg)
    metrics = compute_daily_metrics(well, acts, cfg, prescriptions=[today_rx], zones_info=zones)
    deload = compute_adaptive_deload_status(metrics, cfg)
    adherence = compute_adherence_profile(metrics, acts, [today_rx], zones, ref_date=today)
    races = [RaceGoal(race_id="r_564", name="Half", race_date=today + timedelta(weeks=12), distance_km=21.1, priority="A")]

    # 1. AUTO mode detects already-logged run today -> COMPLETED_TODAY instead of prescribing a different run
    b_auto = assemble_adaptation_bundle(
        today=today, sanitized=acts, metrics=metrics, zones=zones, deload=deload,
        races=races, adherence=adherence, cfg_snap=cfg, planned_type="AUTO", prescriptions=[today_rx]
    )
    ad = b_auto["adaptation"]
    assert ad["status"] == "COMPLETED_TODAY"
    assert ad["adapted_type"] == "COMPLETED_RUN"
    assert ad["completed_today"] is True
    assert "Threshold 4x8m" in ad["workout"]["title"]
    assert ad["locked_prescription"] is not None and ad["locked_prescription"]["workout_type"] == "THRESHOLD"
    assert ad["compliance"] is not None and ad["compliance"]["score"] == 100
    # Today's inclusive week_progress reflects Mon (8.0 km) + Tue completed (11.5 km) = 19.5 km
    assert ad["week_progress"]["completed_km"] == 19.5

    # 2. Manual Session Override still works for an intentional planned double
    b_double = assemble_adaptation_bundle(
        today=today, sanitized=acts, metrics=metrics, zones=zones, deload=deload,
        races=races, adherence=adherence, cfg_snap=cfg, planned_type="EASY_AEROBIC", prescriptions=[today_rx]
    )
    assert b_double["adaptation"]["status"] != "COMPLETED_TODAY"
    assert b_double["adaptation"]["adapted_type"] in ("EASY_AEROBIC", "REST")

    # 3. 14-day schedule & Calendar render today as COMPLETED_RUN and enforce 48h spacing tomorrow (Wed cannot be hard/long!)
    sched = build_14day_schedule(
        today_adaptation=ad, zones_info=zones, modality="HYBRID", current_ctl=float(metrics[-1]["ctl"]),
        target_race_distance_km=21.1, macrocycle_phase=b_auto["active_phase"], cfg=cfg,
        daily_metrics=metrics, sanitized_activities=acts, state_vector=b_auto["state_vec"],
        start_day=today, periodization=b_auto["periodization"], races=races,
    )
    assert sched[0]["workout_type"] == "COMPLETED_RUN"
    assert sched[0]["week_completed_km"] == 19.5
    # (a Medium-Long Run is allowed the day after quality; only hard and long sessions need 48h)
    assert sched[1]["workout_type"] in ("EASY_AEROBIC", "EASY_STRIDES", "MEDIUM_LONG_RUN", "REST"), f"48h spacing broken after today's logged Threshold: {sched[1]['workout_type']}"

    cal = build_training_calendar(
        today_adaptation=ad, zones_info=zones, modality="HYBRID", current_ctl=float(metrics[-1]["ctl"]),
        target_race_distance_km=21.1, macrocycle_phase=b_auto["active_phase"], cfg=cfg,
        daily_metrics=metrics, sanitized_activities=acts, state_vector=b_auto["state_vec"],
        start_day=today, periodization=b_auto["periodization"], races=races, weeks=2, past_weeks=0,
    )
    tue_card = cal["weeks"][0]["days"][1]
    wed_card = cal["weeks"][0]["days"][2]
    assert tue_card["is_today"] is True and tue_card["is_completed"] is True and tue_card["workout_type"] == "COMPLETED_RUN"
    assert tue_card["estimated_km"] == 11.5 and tue_card["duration_min"] == 55
    assert wed_card["workout_type"] in ("EASY_AEROBIC", "EASY_STRIDES", "MEDIUM_LONG_RUN", "REST")


def test_race_day_projection_forwards_gpx_course_and_never_slower_than_current():
    from backend.periodization import project_race_day_fitness_and_times, compute_durability_profile

    cfg = EngineConfig(tau1_fitness=42.0, tau2_fatigue=7.0, max_ctl_ramp_per_week=6.0)
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 3, 2)
    # Rolling 50 km road race (+1000m / -1000m): Minetti GPX equiv km (~51.7 km) is significantly
    # shorter than Scarf fallback (50 + 10*0.8 = 58.0 km).
    race = RaceGoal(
        race_id="rolling_50k",
        name="Rolling 50K",
        race_date=today + timedelta(weeks=12),
        distance_km=50.0,
        priority="A",
        elevation_gain_m=1000.0,
        elevation_loss_m=1000.0,
        terrain="ROAD",
    )
    gpx_course = {
        "distance_km": 50.0,
        "km_segments": [
            {
                "km": i + 1,
                "dist_km": 1.0,
                "gain_m": 40.0 if i % 2 == 0 else 0.0,
                "loss_m": 0.0 if i % 2 == 0 else 40.0,
                "avg_grade_pct": 4.0 if i % 2 == 0 else -4.0,
            }
            for i in range(50)
        ],
    }
    metrics = [
        {
            "date": (today - timedelta(days=59 - i)).isoformat(),
            "run_km": 45.0 / 7.0,
            "run_tss": 45.0,
            "cross_train_tss": 0.0,
            "ctl": 48.0,
            "atl": 46.0,
            "pa_hr_valid_pct": 3.5,
            "state_tag": "NORMAL",
        }
        for i in range(60)
    ]
    plan = build_periodization_plan([race], horizon_weeks=16, daily_metrics=metrics, today=today)
    dur_prof = compute_durability_profile(metrics)
    cur_preds = predict_race_times(
        zones["cs_pace_sec_km"],
        d_prime_m=zones["d_prime_m"],
        ctl=48.0,
        median_pahr_90d=dur_prof["median_pahr_90d"],
        weekly_km_28d=dur_prof["weekly_km_28d"],
        upcoming_a_race=race,
        gpx_course=gpx_course,
    )

    proj = project_race_day_fitness_and_times(
        upcoming_a_race=race,
        periodization=plan,
        daily_metrics=metrics,
        zones_info=zones,
        cfg=cfg,
        durability_profile=dur_prof,
        current_predictions=cur_preds,
        gpx_course=gpx_course,
        today=today,
    )
    assert proj is not None
    for row in proj["comparison_rows"]:
        assert row["realistic_85_delta_sec"] <= 0, f"85% projected slower than current for {row['event']}: {row}"
        assert row["ceiling_100_delta_sec"] <= row["realistic_85_delta_sec"], (
            f"100% projected slower than 85% for {row['event']}: {row}"
        )


def test_dashboard_race_day_projection_not_slower_with_gpx_and_zero_28d_volume(tmp_path, monkeypatch):
    import backend.database as db_mod
    import backend.main as main_mod
    from backend.database import init_db, save_races, save_race_course, save_wellness
    from backend.models import WellnessDay

    db_file = str(tmp_path / "test_proj.db")
    orig_get_conn = db_mod.get_conn
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "get_conn", lambda db_path=db_file: orig_get_conn(db_file))
    monkeypatch.setattr(main_mod, "DB_PATH", db_file, raising=False)
    monkeypatch.setattr(main_mod, "_get_cached_weather", lambda *a, **kw: None, raising=False)
    init_db(db_file)

    today = date.today()
    # 30 days of wellness with zero running (weekly_km_28d is None)
    save_wellness(
        [
            WellnessDay(day=today - timedelta(days=29 - i), hrv=62.0, resting_hr=50.0, sleep_score=80.0)
            for i in range(30)
        ],
        db_path=db_file,
    )

    race = RaceGoal(
        race_id="gpx_50k",
        name="Rolling GPX 50K",
        race_date=today + timedelta(weeks=8),
        distance_km=50.0,
        priority="A",
        elevation_gain_m=1000.0,
        elevation_loss_m=1000.0,
        terrain="ROAD",
    )
    save_races([race], db_path=db_file)
    save_race_course(
        race.race_id,
        {
            "filename": "rolling_50k.gpx",
            "distance_km": 50.0,
            "km_segments": [
                {
                    "km": i + 1,
                    "dist_km": 1.0,
                    "gain_m": 40.0 if i % 2 == 0 else 0.0,
                    "loss_m": 0.0 if i % 2 == 0 else 40.0,
                    "avg_grade_pct": 4.0 if i % 2 == 0 else -4.0,
                }
                for i in range(50)
            ],
        },
        db_path=db_file,
    )

    data = main_mod.get_dashboard(days=30)
    proj = data.get("race_day_projection")
    assert proj is not None
    for row in proj["comparison_rows"]:
        assert row["realistic_85_delta_sec"] <= 0, f"85% projected slower than current for {row['event']}: {row}"
        assert row["ceiling_100_delta_sec"] <= row["realistic_85_delta_sec"], (
            f"100% projected slower than 85% for {row['event']}: {row}"
        )


def test_single_week_break_volume_recovery_and_guards():
    from backend.periodization import find_short_break

    def _pre_break_km(rows):
        brk = find_short_break(rows, mon)
        return brk.pre_break_km if brk else None

    mon = date(2026, 6, 1)  # Monday
    race = RaceGoal(
        race_id="mar_swr",
        name="Autumn Marathon",
        race_date=mon + timedelta(weeks=18),
        distance_km=42.2,
        priority="A",
    )

    def _make_weeks(week_kms, last_week_overrides=None):
        rows = []
        n = len(week_kms)
        for w_idx, km in enumerate(week_kms):
            w_start = mon - timedelta(weeks=n - w_idx)
            for d_off in range(7):
                row = {
                    "date": (w_start + timedelta(days=d_off)).isoformat(),
                    "run_km": km / 7.0,
                    "state_tag": "NORMAL",
                    "rtr_gate_active": False,
                    "post_race_recovery_active": False,
                }
                if w_idx == n - 1 and last_week_overrides and d_off in last_week_overrides:
                    row.update(last_week_overrides[d_off])
                rows.append(row)
        return rows

    # 1. Single 0 km missed week after [60, 60, 60] -> Week 0 == 51.0, Week 1 == 60.0, Week 2 > 60.0, peak preserved
    dm_single = _make_weeks([60.0, 60.0, 60.0, 0.0])
    assert _pre_break_km(dm_single) == 60.0
    plan_single = build_periodization_plan([race], horizon_weeks=20, daily_metrics=dm_single, today=mon)
    assert plan_single["starting_anchor_source"] == "SINGLE_WEEK_RETURN"
    assert plan_single["starting_weekly_km"] == 51.0
    assert plan_single["weeks"][0]["target_km"] == 51.0
    assert plan_single["weeks"][1]["target_km"] == 60.0
    assert plan_single["weeks"][2]["target_km"] > 60.0

    # Peak envelope matches continuous 60 km/wk athlete (not depressed by 51.0 km Week 1 step-in)
    dm_cont = _make_weeks([60.0, 60.0, 60.0, 60.0])
    plan_cont = build_periodization_plan([race], horizon_weeks=20, daily_metrics=dm_cont, today=mon)
    assert plan_single["peak_feasibility"]["goal_peak_km"] == plan_cont["peak_feasibility"]["goal_peak_km"]

    # 2. Two consecutive 0 km weeks -> multi-week layoff, no rebound
    dm_multi = _make_weeks([60.0, 60.0, 0.0, 0.0])
    assert _pre_break_km(dm_multi) is None
    plan_multi = build_periodization_plan([race], horizon_weeks=20, daily_metrics=dm_multi, today=mon)
    assert plan_multi["starting_anchor_source"] == "AUTO_28D"
    assert plan_multi["weeks"][0]["target_km"] == 30.0
    assert plan_multi["weeks"][1]["target_km"] < 40.0

    # 3. Single missed week tagged INJURY or ILLNESS (even 1 day) or RTR/post-race -> no rebound
    for override in (
        {3: {"state_tag": "INJURY"}},
        {3: {"state_tag": "ILLNESS"}},
        {6: {"rtr_gate_active": True}},
        {6: {"post_race_recovery_active": True}},
    ):
        dm_blocked = _make_weeks([60.0, 60.0, 60.0, 0.0], last_week_overrides=override)
        assert _pre_break_km(dm_blocked) is None
        plan_blocked = build_periodization_plan([race], horizon_weeks=20, daily_metrics=dm_blocked, today=mon)
        assert plan_blocked["starting_anchor_source"] == "AUTO_28D"

    # 4. compliance_throttle=True holds Week 1 flat at 51.0 km
    plan_throttled = build_periodization_plan(
        [race], horizon_weeks=20, daily_metrics=dm_single, today=mon, compliance_throttle=True
    )
    assert plan_throttled["starting_anchor_source"] == "SINGLE_WEEK_RETURN"
    assert plan_throttled["weeks"][0]["target_km"] == 51.0
    assert plan_throttled["weeks"][1]["target_km"] == 51.0

    # 5. time_ceiling_km caps both Week 0 and Week 1 when active
    plan_cap_low = build_periodization_plan(
        [race],
        horizon_weeks=20,
        daily_metrics=dm_single,
        today=mon,
        max_weekly_run_hours=5.0,
        weekly_time_budget_km=48.0,
    )
    assert plan_cap_low["weeks"][0]["target_km"] <= 48.0
    assert plan_cap_low["weeks"][1]["target_km"] <= 48.0
    assert plan_cap_low["time_ceiling_capped"] is True

    plan_cap_mid = build_periodization_plan(
        [race],
        horizon_weeks=20,
        daily_metrics=dm_single,
        today=mon,
        max_weekly_run_hours=5.5,
        weekly_time_budget_km=55.0,
    )
    assert plan_cap_mid["weeks"][0]["target_km"] == 51.0
    assert plan_cap_mid["weeks"][1]["target_km"] <= 55.0
    assert plan_cap_mid["time_ceiling_capped"] is True

    # 6. Manual starting_weekly_km_override always takes precedence
    plan_manual = build_periodization_plan(
        [race],
        horizon_weeks=20,
        daily_metrics=dm_single,
        today=mon,
        starting_weekly_km_override=42.0,
    )
    assert plan_manual["starting_anchor_source"] == "MANUAL_OVERRIDE"
    assert plan_manual["starting_weekly_km"] == 42.0
    assert plan_manual["weeks"][0]["target_km"] == 42.0

    # 7. Planned deload in W-3 does not dilute pre_break_km baseline
    # W-5=40, W-4=42, W-3=30 (73% deload), W-2=40, W-1=6 (missed week)
    dm_deload_then_break = _make_weeks([40.0, 42.0, 30.0, 40.0, 6.0])
    # The baseline is what the planner used before the break: the best recent non-deload week.
    assert _pre_break_km(dm_deload_then_break) == 42.0
    plan_deload_break = build_periodization_plan([race], horizon_weeks=20, daily_metrics=dm_deload_then_break, today=mon)
    assert plan_deload_break["starting_anchor_source"] == "SINGLE_WEEK_RETURN"
    assert plan_deload_break["weeks"][0]["target_km"] == 35.7
    assert plan_deload_break["weeks"][1]["target_km"] == 42.0

    # 8. Uneven weeks before the break: baseline is the pre-break average (40.0), not the last two weeks
    # W-4=50, W-3=34, W-2=36, W-1=6
    dm_partial_break = _make_weeks([50.0, 34.0, 36.0, 6.0])
    assert _pre_break_km(dm_partial_break) == 40.0
    plan_partial = build_periodization_plan([race], horizon_weeks=20, daily_metrics=dm_partial_break, today=mon)
    assert plan_partial["starting_anchor_source"] == "SINGLE_WEEK_RETURN"
    assert plan_partial["weeks"][0]["target_km"] == 34.0
    assert plan_partial["weeks"][1]["target_km"] == 40.0
