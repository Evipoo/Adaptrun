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


def test_sanitizer_cadence_lock_and_pahr_gate():
    cfg = EngineConfig()
    act_lock = ActivityIn(
        activity_id="t1", activity_date=date(2026, 5, 1), sport_type="Run", name="Easy",
        duration_min=50, distance_km=9.0, avg_hr=177, avg_cadence=176,
        avg_pace_sec_km=330, gap_sec_km=325, raw_tss=98.0, pa_hr_decoupling=7.5
    )
    san = sanitize_activity(act_lock, cfg)
    assert san.cadence_lock_flagged is True
    assert san.sanitized_tss < 65.0
    assert san.pa_hr_valid is False

    act_hill = ActivityIn(
        activity_id="t2", activity_date=date(2026, 5, 2), sport_type="TrailRun", name="Mountain Trail",
        duration_min=90, distance_km=14.0, elevation_gain_m=500, elevation_loss_m=500,
        avg_hr=150, gap_sec_km=320, raw_tss=85.0, pa_hr_decoupling=8.8
    )
    san_h = sanitize_activity(act_hill, cfg)
    assert san_h.pa_hr_valid is False
    assert san_h.mechanical_load > 85.0


def test_multisport_load_separation():
    cfg = EngineConfig()
    ride = ActivityIn(
        activity_id="r1", activity_date=date(2026, 5, 3), sport_type="Ride", name="Endurance Bike",
        duration_min=90, distance_km=45.0, avg_hr=140, raw_tss=75.0
    )
    san_r = sanitize_activity(ride, cfg)
    assert san_r.sanitized_tss == 75.0
    assert san_r.mechanical_load == 0.0


def test_acwr_chronic_floor_prevents_return_to_run_explosion():
    cfg = EngineConfig(metabolic_chronic_floor=20.0, mechanical_chronic_floor=18.0)
    base = date(2026, 1, 1)
    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(36)]
    acts = [
        sanitize_activity(ActivityIn(
            activity_id="ret1", activity_date=base + timedelta(days=35), sport_type="Run",
            duration_min=45, distance_km=8.0, avg_hr=142, gap_sec_km=335, raw_tss=42.0
        ), cfg)
    ]
    metrics = compute_daily_metrics(well, acts, cfg)
    last = metrics[-1]
    assert last["sys_floor_active"] is True
    assert last["mech_floor_active"] is True
    assert last["sys_acwr"] < 1.35
    assert last["mech_acwr"] < 1.35


def test_v14_statistically_valid_hrv_zscore():
    cfg = EngineConfig()
    base = date(2026, 1, 1)
    well = []
    for i in range(67):
        if i < 60:
            val = 65.0 + (5.0 if i % 2 == 0 else -5.0)
        else:
            val = 60.0
        well.append(WellnessDay(day=base + timedelta(days=i), hrv_rmssd=val, rhr=48.0, sleep_hours=7.5))
    metrics = compute_daily_metrics(well, [], cfg)
    last = metrics[-1]
    # On day 66, the 7-day window spans days 60..66 -> mean is 60.0; against 60d daily ln(RMSSD) SD, Z < -0.75 SWC downgrade
    assert last["hrv_7d_mean"] == 60.0
    assert last["hrv_z"] <= -0.75


def test_v14_uncoupled_mechanical_acwr_and_dynamic_ewma_seed():
    cfg = EngineConfig(mechanical_chronic_floor=10.0)
    base = date(2026, 1, 1)
    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(28)]
    acts = []
    for i in range(28):
        dist = 11.11 if i < 21 else 22.22
        tss = 60.0 if i < 21 else 90.0
        acts.append(sanitize_activity(ActivityIn(
            activity_id=f"u_{i}", activity_date=base + timedelta(days=i), sport_type="Run",
            duration_min=55, distance_km=dist, avg_hr=145, gap_sec_km=320, raw_tss=tss
        ), cfg))

    metrics = compute_daily_metrics(well, acts, cfg)
    assert metrics[0]["ewma_seed_tss"] == 60.0
    assert metrics[0]["ctl"] == 60.0

    last = metrics[-1]
    assert abs(last["mech_chronic_uncoupled"] - 50.0) < 0.5
    assert abs(last["mech_acwr"] - 2.0) < 0.05


def test_v16_strength_neuromuscular_weighting_and_interference_guard():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    base = date(2026, 7, 1)

    lower_str = sanitize_activity(ActivityIn(
        activity_id="s1", activity_date=base, sport_type="WeightTraining",
        name="Heavy Lower Body Squats & Deadlifts", duration_min=50.0, raw_tss=42.0, rpe=8.0
    ), cfg)
    upper_str = sanitize_activity(ActivityIn(
        activity_id="s2", activity_date=base + timedelta(days=2), sport_type="WeightTraining",
        name="Upper Body & Core", duration_min=45.0, raw_tss=28.0, rpe=6.0
    ), cfg)
    assert lower_str.is_lower_body_strength is True
    assert lower_str.mechanical_load > 20.0
    assert upper_str.is_lower_body_strength is False
    assert upper_str.mechanical_load == 0.0

    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(4)]
    metrics = compute_daily_metrics(well, [lower_str, upper_str], cfg)
    assert metrics[1]["heavy_strength_yesterday"] is True
    assert metrics[3]["heavy_strength_yesterday"] is False

    ad_thr = evaluate_daily_adaptation(metrics[1], metrics[:2], "THRESHOLD", zones, cfg)
    assert ad_thr["status"] == "DOWNGRADED"
    assert ad_thr["adapted_type"] == "EASY_AEROBIC"


def test_v17_hyperbolic_critical_speed_and_recency_decay():
    from backend.physiology import fit_critical_speed_model
    cfg = EngineConfig()
    ref = date(2026, 8, 1)

    short_act = sanitize_activity(ActivityIn(
        activity_id="cs_s", activity_date=ref - timedelta(days=10), sport_type="Run", name="4m TT",
        duration_min=4.0, distance_km=1.16, avg_hr=182, gap_sec_km=206.897, raw_tss=18.0
    ), cfg)
    long_act = sanitize_activity(ActivityIn(
        activity_id="cs_l", activity_date=ref - timedelta(days=20), sport_type="Run", name="5K TT",
        duration_min=20.0, distance_km=5.0, avg_hr=174, gap_sec_km=240.0, raw_tss=36.0
    ), cfg)

    fit = fit_critical_speed_model([short_act, long_act], reference_date=ref)
    assert fit["cs_model"] == "HYPERBOLIC_2P"
    assert abs(fit["cs_speed_ms"] - 4.0) < 0.02

    stale_short = sanitize_activity(ActivityIn(
        activity_id="cs_s_old", activity_date=ref - timedelta(days=240), sport_type="Run", name="Old 4m TT",
        duration_min=4.0, distance_km=1.16, avg_hr=182, gap_sec_km=206.897, raw_tss=18.0
    ), cfg)
    stale_long = sanitize_activity(ActivityIn(
        activity_id="cs_l_old", activity_date=ref - timedelta(days=240), sport_type="Run", name="Old 5K TT",
        duration_min=20.0, distance_km=5.0, avg_hr=174, gap_sec_km=240.0, raw_tss=36.0
    ), cfg)
    fit_stale = fit_critical_speed_model([stale_short, stale_long], reference_date=ref)
    assert fit_stale["cs_speed_ms"] < fit["cs_speed_ms"]


def test_v203_lthr_override_and_sanitizer_prefit_pace():
    cfg = EngineConfig(max_hr_default=190)
    hard_530 = ActivityIn(
        activity_id="slow_hard", activity_date=date(2026, 11, 10), sport_type="Run", name="Threshold 5:30/km",
        duration_min=30.0, distance_km=5.45, avg_hr=176.0, max_hr=186.0, avg_cadence=176.0,
        avg_pace_sec_km=330.0, gap_sec_km=330.0, raw_tss=52.0
    )
    prefit = estimate_threshold_pace_prefit([hard_530], cfg)
    assert prefit > 315.0
    san_h = sanitize_activity(hard_530, cfg, threshold_pace_sec_km=prefit)
    assert san_h.cadence_lock_flagged is False


def test_v21_contiguous_grid_hash_dedup_wal_collinear_cap_and_compliance_fallback():
    # 1. Contiguous daily grid preserves activity even when wellness row is missing on that date
    cfg = EngineConfig(metabolic_chronic_floor=10.0, mechanical_chronic_floor=10.0)
    d_act = date(2026, 10, 5)
    well = [WellnessDay(day=date(2026, 10, 1), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5)]
    act = sanitize_activity(ActivityIn(
        activity_id="no_well_act", activity_date=d_act, sport_type="Run", name="Run Without Wellness Row",
        duration_min=50.0, distance_km=10.0, avg_hr=155.0, gap_sec_km=300.0, raw_tss=55.0
    ), cfg)
    metrics = compute_daily_metrics(well, [act], cfg)
    by_day = {m["date"]: m for m in metrics}
    assert d_act.isoformat() in by_day
    assert by_day[d_act.isoformat()]["run_km"] == 10.0
    assert by_day[d_act.isoformat()]["systemic_tss"] == 55.0
    # Contiguous 5-day span (Oct 1..Oct 5) without dropping Oct 2..4
    assert len(metrics) == 5
    # With extend_to_today=True (used by live dashboard/scheduler), extends through today
    metrics_live = compute_daily_metrics(well, [act], cfg, extend_to_today=True)
    assert metrics_live[-1]["date"] == date.today().isoformat()
    assert len(metrics_live) >= 10

    # 2. Content-hash CSV deduplication when newest-first export shifts row order
    csv_v1 = (
        'Activity Type,Date,Title,Distance,Moving Time,Avg HR,Avg Pace\n'
        'Running,2026-11-20 18:00:00,"Run B",8.0,"00:50:00","152","6:15"\n'
        'Running,2026-11-19 18:00:00,"Run A",6.0,"00:38:00","150","6:20"\n'
    )
    csv_v2_newest_first = (
        'Activity Type,Date,Title,Distance,Moving Time,Avg HR,Avg Pace\n'
        'Running,2026-11-21 18:00:00,"Run C",10.0,"01:00:00","155","6:00"\n'
        'Running,2026-11-20 18:00:00,"Run B",8.0,"00:50:00","152","6:15"\n'
        'Running,2026-11-19 18:00:00,"Run A",6.0,"00:38:00","150","6:20"\n'
    )
    p1 = {a.activity_id: a for a in parse_activities_csv(csv_v1)}
    p2 = {a.activity_id: a for a in parse_activities_csv(csv_v2_newest_first)}
    assert len(p1) == 2 and len(p2) == 3
    for k, v in p1.items():
        assert k in p2 and p2[k].distance_km == v.distance_km

    # 3. Quality compliance without time_in_zones_min does NOT falsely auto-fail from whole-run avg_pace
    zones = estimate_lthr_and_zones([], [], cfg)
    rx_q = PrescriptionRecord(
        day=date(2026, 11, 19), workout_type="THRESHOLD", title="4x8m Z4",
        target_duration_min=65.0, target_zone="Z4", target_quality_min=32.0,
        target_pace_sec_km=260.0
    )
    # Whole-run pace 394s/km (includes WU/CD/rest), duration 62m (~95% of 65m), good HR=166 -> should NOT auto-fail
    act_q_no_tiz = sanitize_activity(ActivityIn(
        activity_id="q_notiz", activity_date=date(2026, 11, 19), sport_type="Run", name="4x8m Threshold",
        duration_min=62.0, distance_km=9.5, avg_hr=166.0, avg_pace_sec_km=394.0, gap_sec_km=380.0, raw_tss=68.0
    ), cfg)
    comp_no_tiz = evaluate_workout_compliance(rx_q, [act_q_no_tiz], zones_info=zones)
    assert comp_no_tiz["auto_failed_workout"] is False
    assert comp_no_tiz["compliance_score"] >= 80

    # 4. Collinear load-ramp cap: 4 load flags at once (sys_acwr, mech_acwr, ctl_ramp, vol_ramp) capped at 2 pts -> DOWNGRADED, not REST_OVERRIDE
    m_collinear = {
        "date": "2026-11-15", "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.40, "mech_acwr": 1.55, "ctl_ramp_7d": 8.0, "ctl_ramp_exceeded": True,
        "vol_ramp_exceeded": True, "pa_hr_valid_pct": 2.0, "sleep_hours": 7.5, "ctl": 60.0
    }
    ad_col = evaluate_daily_adaptation(m_collinear, [m_collinear], "THRESHOLD", zones, cfg)
    assert ad_col["injury_risk"]["risk_pct"] > 20.0
    assert ad_col["severity"] < 2
    assert ad_col["status"] != "REST_OVERRIDE"

    # 5. SQLite WAL mode enabled
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        conn = get_conn(db_path)
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0].upper()
        conn.close()
        assert mode == "WAL"
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v43_dynamic_long_run_and_strength_baselines():
    from backend.physiology import compute_dynamic_strength_nm_threshold, fit_critical_speed_model
    from backend.selector import compute_dynamic_long_run_threshold, compute_athlete_state_vector

    cfg = EngineConfig()
    today = date(2026, 11, 22)

    # 1. Dynamic 90-day heavy strength NM threshold (0.85 * median)
    # Athlete who routinely lifts heavy (median NM = 60.0) -> dynamic threshold = 51.0 (not static 30.0)
    assert compute_dynamic_strength_nm_threshold([58.0, 60.0, 62.0, 60.0]) == 51.0
    # Sparse (<3 sessions) -> safe fallback to 30.0
    assert compute_dynamic_strength_nm_threshold([50.0, 55.0]) == 30.0

    # Verify compute_daily_metrics uses the rolling 90d threshold causally:
    # 4 prior heavy sessions (~60 NM) raise threshold to ~51 NM, so a light 35 NM lower session does NOT trigger heavy_strength_yesterday
    base = date(2026, 10, 1)
    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(25)]
    str_acts = []
    for offset in (0, 4, 8, 12):
        # 55m RPE 8 lower body -> nm_load = 55 * 0.75 * (8/6) * 1.25 = 68.8
        str_acts.append(sanitize_activity(ActivityIn(
            activity_id=f"heavy_{offset}", activity_date=base + timedelta(days=offset),
            sport_type="WeightTraining", name="Heavy Lower Body Squats", duration_min=55.0, rpe=8.0, raw_tss=45.0
        ), cfg))
    # On day 18: moderate 35m RPE 6 lower body -> nm_load = 35 * 0.75 * 1.0 * 1.25 = 32.8 (> static 30.0, but < dynamic 0.85*68.8 = 58.5)
    str_acts.append(sanitize_activity(ActivityIn(
        activity_id="mod_18", activity_date=base + timedelta(days=18),
        sport_type="WeightTraining", name="Lower Body Mobility & Squats", duration_min=35.0, rpe=6.0, raw_tss=25.0
    ), cfg))
    metrics = compute_daily_metrics(well, str_acts, cfg)
    assert metrics[19]["strength_nm_threshold"] > 50.0
    assert metrics[19]["heavy_strength_yesterday"] is False

    # 2. Dynamic 90-day Long Run duration threshold: max(65m, 1.35 * median_90d_run_duration_min)
    # High-volume runner with median run = 70m -> dynamic long run threshold = 94.5m
    runs_70m = [
        sanitize_activity(ActivityIn(
            activity_id=f"r70_{i}", activity_date=today - timedelta(days=10 + i * 3),
            sport_type="Run", name="Aerobic Run", duration_min=70.0, distance_km=12.0, avg_hr=145
        ), cfg)
        for i in range(6)
    ]
    assert compute_dynamic_long_run_threshold(runs_70m, today) == 94.5
    # Short-run athlete with median run = 40m -> 1.35*40 = 54m -> floored at 65.0m
    runs_40m = [
        sanitize_activity(ActivityIn(
            activity_id=f"r40_{i}", activity_date=today - timedelta(days=10 + i * 3),
            sport_type="Run", name="Short Run", duration_min=40.0, distance_km=6.5, avg_hr=145
        ), cfg)
        for i in range(6)
    ]
    assert compute_dynamic_long_run_threshold(runs_40m, today) == 65.0
    sv = compute_athlete_state_vector(today, [], runs_70m, None, cfg)
    assert sv["stimulus_recency"]["long_run_threshold_min"] == 94.5

    # 3. Intervals.icu embedded best_efforts / icu_intervals allow HYPERBOLIC_2P CS fit on 50-min runs
    raw_interval_run = {
        "id": "icu_be_1",
        "start_date_local": (today - timedelta(days=5)).isoformat() + "T06:00:00",
        "type": "Run",
        "name": "55m Mixed Session",
        "moving_time": 3300,
        "distance": 10000,
        "average_heartrate": 158,
        "icu_training_load": 70,
        "best_efforts": [
            {"duration_sec": 240, "distance_m": 1160},  # 4m effort: D = 4.0*240 + 200
            {"duration_sec": 1200, "distance_m": 5000}, # 20m effort: D = 4.0*1200 + 200
        ],
    }
    parsed_be = parse_intervals_activity(raw_interval_run)
    assert parsed_be is not None and parsed_be.best_efforts is not None and len(parsed_be.best_efforts) == 2
    san_be = sanitize_activity(parsed_be, cfg)
    cs_fit = fit_critical_speed_model([san_be], reference_date=today)
    assert cs_fit["cs_model"] == "HYPERBOLIC_2P"
    assert abs(cs_fit["cs_speed_ms"] - 4.0) < 0.02
    assert abs(cs_fit["d_prime_m"] - 200.0) < 5.0


def test_v44_compliance_scores_all_nine_archetypes():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    d = date(2026, 11, 19)

    # EASY_STRIDES: 8% Z4-Z5 (within 10% stride allowance) passes; 35% fails
    rx_str = PrescriptionRecord(day=d, workout_type="EASY_STRIDES", title="Easy + Strides", target_duration_min=45.0, target_zone="Z2")
    a_str_ok = sanitize_activity(ActivityIn(
        activity_id="es1", activity_date=d, sport_type="Run", duration_min=45.0, distance_km=8.0,
        time_in_zones_min={"Z1": 5.0, "Z2": 36.5, "Z3": 0.0, "Z4": 2.0, "Z5": 1.5}
    ), cfg)
    a_str_bad = sanitize_activity(ActivityIn(
        activity_id="es2", activity_date=d, sport_type="Run", duration_min=45.0, distance_km=9.0,
        time_in_zones_min={"Z1": 5.0, "Z2": 20.0, "Z3": 4.0, "Z4": 12.0, "Z5": 4.0}
    ), cfg)
    assert evaluate_workout_compliance(rx_str, [a_str_ok], zones)["compliance_score"] == 100
    assert evaluate_workout_compliance(rx_str, [a_str_bad], zones)["auto_failed_workout"] is True

    # TEMPO_Z3: hitting Z3+Z4 target passes; missing Z3+Z4 fails
    rx_tmp = PrescriptionRecord(day=d, workout_type="TEMPO_Z3", title="Tempo 20m Z3", target_duration_min=40.0, target_zone="Z3", target_quality_min=20.0)
    a_tmp_ok = sanitize_activity(ActivityIn(
        activity_id="t_ok", activity_date=d, sport_type="Run", duration_min=40.0, distance_km=8.0,
        time_in_zones_min={"Z1": 10.0, "Z2": 10.0, "Z3": 18.0, "Z4": 2.0, "Z5": 0.0}
    ), cfg)
    a_tmp_bad = sanitize_activity(ActivityIn(
        activity_id="t_bad", activity_date=d, sport_type="Run", duration_min=40.0, distance_km=7.0,
        time_in_zones_min={"Z1": 15.0, "Z2": 22.0, "Z3": 3.0, "Z4": 0.0, "Z5": 0.0}
    ), cfg)
    assert evaluate_workout_compliance(rx_tmp, [a_tmp_ok], zones)["compliance_score"] >= 90
    assert evaluate_workout_compliance(rx_tmp, [a_tmp_bad], zones)["auto_failed_workout"] is True

    # HILL_REPS: slow uphill avg pace with >= 50m vert gain passes cleanly
    rx_hill = PrescriptionRecord(day=d, workout_type="HILL_REPS", title="Hill Repeats 6x45s", target_duration_min=42.0, target_zone="Z4", target_quality_min=6.0)
    a_hill_ok = sanitize_activity(ActivityIn(
        activity_id="h_ok", activity_date=d, sport_type="Run", duration_min=42.0, distance_km=6.5,
        elevation_gain_m=140.0, avg_pace_sec_km=390.0, avg_hr=158.0
    ), cfg)
    assert evaluate_workout_compliance(rx_hill, [a_hill_ok], zones)["compliance_score"] >= 90

    # RACE_PACE_LONG: checks Z3+Z4 finish minutes
    rx_rpl = PrescriptionRecord(day=d, workout_type="RACE_PACE_LONG", title="Race-Pace Long", target_duration_min=110.0, target_zone="Z3", target_quality_min=25.0)
    a_rpl_ok = sanitize_activity(ActivityIn(
        activity_id="rpl_ok", activity_date=d, sport_type="Run", duration_min=110.0, distance_km=20.0,
        time_in_zones_min={"Z1": 10.0, "Z2": 74.0, "Z3": 22.0, "Z4": 4.0, "Z5": 0.0}
    ), cfg)
    assert evaluate_workout_compliance(rx_rpl, [a_rpl_ok], zones)["compliance_score"] == 100

    # RACE_EXECUTION: any completed run scores 100 and never auto-fails
    rx_race = PrescriptionRecord(day=d, workout_type="RACE_EXECUTION", title="City Marathon", target_duration_min=210.0, target_zone="Z3")
    a_race = sanitize_activity(ActivityIn(activity_id="race1", activity_date=d, sport_type="Run", duration_min=235.0, distance_km=42.2), cfg)
    comp_race = evaluate_workout_compliance(rx_race, [a_race], zones)
    assert comp_race["compliance_score"] == 100 and comp_race["auto_failed_workout"] is False


def test_v44_cold_start_monotonicity_and_csv_only_tags():
    from backend.periodization import estimate_current_weekly_km
    cfg = EngineConfig()

    # 1. Layoff monotonicity: >=28 days with 0 km/wk returns 15.0 (strictly below active 20.0 floor)
    layoff_metrics = [{"run_km": 0.0} for _ in range(35)]
    active_low_metrics = [{"run_km": 1.0} for _ in range(35)]  # 7 km/wk
    assert estimate_current_weekly_km(layoff_metrics) == 15.0
    assert estimate_current_weekly_km(active_low_metrics) == 20.0
    assert estimate_current_weekly_km(layoff_metrics) < estimate_current_weekly_km(active_low_metrics)

    # 2. CSV-only athlete (zero HRV/RHR wellness rows): synthesized rest days are NORMAL, not SYNC_GAP
    acts = [
        sanitize_activity(ActivityIn(activity_id="c1", activity_date=date(2026, 10, 1), sport_type="Run", duration_min=45.0, distance_km=8.0, raw_tss=45.0), cfg),
        sanitize_activity(ActivityIn(activity_id="c2", activity_date=date(2026, 10, 5), sport_type="Run", duration_min=50.0, distance_km=9.0, raw_tss=50.0), cfg),
    ]
    m_csv_only = compute_daily_metrics([], acts, cfg)
    assert len(m_csv_only) == 5
    assert all(row["state_tag"] == "NORMAL" for row in m_csv_only)

    # Athlete WITH biometrics still gets SYNC_GAP on missing rest days
    well = [WellnessDay(day=date(2026, 10, 1), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5)]
    m_with_bio = compute_daily_metrics(well, acts, cfg)
    assert m_with_bio[2]["state_tag"] == "SYNC_GAP"


def test_v45_intervals_pace_curve_fits_hyperbolic_cs_without_short_runs():
    from backend.intervals_client import parse_pace_curve_response
    from backend.database import save_pace_curve_points, load_pace_curve_points
    from backend.physiology import fit_critical_speed_model

    # Simulated Intervals.icu /pace-curves response (CS = 4.0 m/s, D' = 200 m -> d(t) = 4*t + 200)
    raw_pc = {
        "list": [
            {
                "id": "90d",
                "secs": [180, 240, 300, 1200, 1800],
                "values": [920, 1160, 1400, 5000, 7400],  # meters
            }
        ]
    }
    pts = parse_pace_curve_response(raw_pc, fetched_date="2026-11-23")
    assert len(pts) == 5

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        assert save_pace_curve_points(pts, db_path) == 5
        loaded_pts = load_pace_curve_points(db_path)
        assert len(loaded_pts) == 5

        # Athlete only logged slow 60-min easy runs (zero standalone 3-5m runs)
        cfg = EngineConfig()
        slow_runs = [
            sanitize_activity(ActivityIn(
                activity_id="slow1", activity_date=date(2026, 11, 20), sport_type="Run",
                duration_min=60.0, distance_km=10.0, gap_sec_km=360.0
            ), cfg)
        ]
        fit = fit_critical_speed_model(slow_runs, reference_date=date(2026, 11, 23), pace_curve_points=loaded_pts)
        assert fit["cs_model"] == "HYPERBOLIC_2P"
        assert abs(fit["cs_speed_ms"] - 4.0) < 0.03
        assert abs(fit["d_prime_m"] - 200.0) < 5.0
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v45_rolling_deque_strength_baseline_and_ui_xss_helpers():
    # 1. Verify O(N) rolling deque matches causal 90d strength baseline and DB version bumps on writes
    from backend.database import get_db_version
    cfg = EngineConfig()
    base = date(2026, 6, 1)
    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(130)]
    acts = []
    # 4 heavy sessions in days 0..12 (~68.8 NM), then 100 days later (outside 90d window) threshold resets to fallback 30.0
    for off in (0, 4, 8, 12):
        acts.append(sanitize_activity(ActivityIn(
            activity_id=f"s_{off}", activity_date=base + timedelta(days=off),
            sport_type="WeightTraining", name="Heavy Lower Body Squats", duration_min=55.0, rpe=8.0, raw_tss=45.0
        ), cfg))
    metrics = compute_daily_metrics(well, acts, cfg)
    assert metrics[20]["strength_nm_threshold"] > 50.0  # Inside 90d window
    assert metrics[120]["strength_nm_threshold"] == 30.0  # Expired past 90d window -> fallback 30.0

    # 2. Verify DB version counter increments on writes
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        v0 = get_db_version()
        save_wellness([WellnessDay(day=date(2026, 11, 22), hrv_rmssd=65.0)], db_path)
        assert get_db_version() > v0
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)

    # 3. Verify frontend XSS escHtml helper, debounce timer, and 5-tab invariant
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js_parts = [open(os.path.join(base_dir, "frontend", "app.js"), "r", encoding="utf-8").read()]
    js_dir = os.path.join(base_dir, "frontend", "js")
    if os.path.isdir(js_dir):
        for fn in sorted(os.listdir(js_dir)):
            if fn.endswith(".js"):
                js_parts.append(open(os.path.join(js_dir, fn), "r", encoding="utf-8").read())
    js = "\n".join(js_parts)
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    assert "function escHtml(" in js
    assert "function debouncedRunSimulation(" in js
    assert 'id="todayWeekProgress"' in html and 'id="dynamicBaselinesBox"' in html
    tab_buttons = re.findall(r'class="tab-btn[^"]*"\s+data-tab="([^"]+)"', html)
    assert tab_buttons == ["today", "calendar", "plan", "mobility", "lab", "system"]


def test_v50_empirical_calibration_suggestions():
    from backend.physiology import compute_calibration_suggestions
    cfg = EngineConfig(metabolic_chronic_floor=20.0, mechanical_chronic_floor=18.0, max_ctl_ramp_per_week=6.0)

    # Sparse (<90 healthy days) -> unavailable
    short_m = [{"date": f"2026-01-{i+1:02d}", "state_tag": "NORMAL", "negative_outcome": False, "ctl": 70.0, "mech_chronic_uncoupled": 65.0, "ctl_ramp_7d": 4.0} for i in range(25)]
    sug_short = compute_calibration_suggestions(short_m, cfg)
    assert sug_short["available"] is False

    # 120 injury-free days at high fitness (median CTL = 72, median mech = 68, safe 90th-pct ramp = 4.5)
    base = date(2026, 5, 1)
    high_m = [
        {
            "date": (base + timedelta(days=i)).isoformat(),
            "state_tag": "NORMAL",
            "negative_outcome": False,
            "ctl": 72.0,
            "mech_chronic_uncoupled": 68.0,
            "mechanical_load": 68.0,
            "ctl_ramp_7d": 4.5 if i % 10 != 0 else 5.0,
        }
        for i in range(120)
    ]
    sug = compute_calibration_suggestions(high_m, cfg)
    assert sug["available"] is True
    assert sug["has_suggestions"] is True
    # 0.45 * 72 = 32.4, 0.45 * 68 = 30.6 (both deviate >= 4.0 from 20/18)
    assert abs(sug["suggested_metabolic_chronic_floor"] - 32.4) < 0.2
    assert abs(sug["suggested_mechanical_chronic_floor"] - 30.6) < 0.2
    assert sug["sys_floor_deviates"] is True and sug["mech_floor_deviates"] is True
    # Build rate is never suggested, and past CTL rises alone do not offer an Apply button
    assert not any("ramp" in key for key in sug)
    matched = EngineConfig(metabolic_chronic_floor=32.4, mechanical_chronic_floor=30.6, max_ctl_ramp_per_week=8.5)
    assert compute_calibration_suggestions(high_m, matched)["has_suggestions"] is False


def test_v511_gap_dismissal_no_data_and_updater_chmod():
    cfg = EngineConfig()
    base = date(2026, 10, 1)
    # 12 days of wellness: days 2..6 have missing biometrics (5-day BIOMETRIC_GAP)
    well = []
    for i in range(12):
        missing = 2 <= i <= 6
        well.append(WellnessDay(
            day=base + timedelta(days=i),
            hrv_rmssd=None if missing else 65.0,
            rhr=None if missing else 48.0,
            sleep_hours=None if missing else 7.5,
            state_tag="NORMAL",
        ))
    gaps_before = detect_data_gaps(well, [])
    assert any(g["type"] == "BIOMETRIC_GAP" and g["days"] == 5 for g in gaps_before)

    # Dismiss days 2..6 as NO_DATA in SQLite
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        save_wellness(well, db_path, overwrite_tags=True)
        dismissed = [
            w.model_copy(update={"state_tag": "NO_DATA", "notes": "Data unavailable (dismissed)"})
            for w in well if 2 <= (w.day - base).days <= 6
        ]
        save_wellness(dismissed, db_path, overwrite_tags=True)

        # 1. Gaps are now cleared
        loaded1 = load_wellness(db_path)
        assert len(detect_data_gaps(loaded1, [])) == 0

        # 2. NO_DATA does NOT trigger Return-to-Run Gate or red readiness override
        metrics = compute_daily_metrics(loaded1, [], cfg)
        assert all(m["rtr_gate_active"] is False for m in metrics)
        zones = estimate_lthr_and_zones([], loaded1, cfg)
        ad_nd = evaluate_daily_adaptation(metrics[3], metrics[:4], "THRESHOLD", zones, cfg)
        assert ad_nd["status"] != "REST_OVERRIDE"

        # 3. Future Intervals.icu sync arriving with state_tag="NORMAL" preserves NO_DATA
        save_wellness(well, db_path, overwrite_tags=False)
        loaded2 = load_wellness(db_path)
        assert len(detect_data_gaps(loaded2, [])) == 0
        by_day = {w.day: w for w in loaded2}
        assert by_day[base + timedelta(days=3)].state_tag == "NO_DATA"
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)

    # 4. Verify gui-update.sh & update.sh restore +x after rsync, and UI exposes NO_DATA + dismiss handlers
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for sh_name in ("gui-update.sh", "update.sh"):
        with open(os.path.join(base_dir, sh_name), "r", encoding="utf-8") as f:
            sh_txt = f.read()
        assert "chmod +x" in sh_txt and "gui-update.sh" in sh_txt
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        fe_html = f.read()
    js_parts2 = [open(os.path.join(base_dir, "frontend", "app.js"), "r", encoding="utf-8").read()]
    js_dir2 = os.path.join(base_dir, "frontend", "js")
    if os.path.isdir(js_dir2):
        for fn in sorted(os.listdir(js_dir2)):
            if fn.endswith(".js"):
                js_parts2.append(open(os.path.join(js_dir2, fn), "r", encoding="utf-8").read())
    fe_js = "\n".join(js_parts2)
    assert 'value="NO_DATA"' in fe_html
    assert "function dismissGap(" in fe_js and "function dismissAllGaps(" in fe_js


def test_v52_7zone_z5_aggregation_uphill_cadence_and_pahr_gap():
    cfg = EngineConfig(max_hr_default=190)

    # 1. Intervals.icu 7-zone Friel array sums Z5a+Z5b+Z5c into Z5 instead of truncating [:5]
    z7 = _parse_zone_times([600, 1200, 300, 600, 180, 120, 60])
    assert z7 is not None
    assert z7["Z4"] == 10.0
    assert z7["Z5"] == 6.0  # (180 + 120 + 60) / 60 = 6.0 min

    # 2. Intervals.icu telemetry fields (hr_load, pace_load, power_load, efficiency_factor, avg_altitude_m)
    raw_icu = {
        "id": "icu_v52_1",
        "start_date_local": "2026-11-20T06:00:00",
        "type": "Run",
        "name": "Hilly Road Run",
        "moving_time": 3600,
        "distance": 11000,
        "total_elevation_gain": 240,
        "total_elevation_loss": 210,
        "average_heartrate": 152,
        "gap": 3.35,
        "hr_load": 68.5,
        "pace_load": 64.0,
        "power_load": 71.2,
        "icu_efficiency_factor": 1.32,
        "average_altitude": 1450.0,
        "decoupling": 3.4,
    }
    parsed = parse_intervals_activity(raw_icu)
    assert parsed is not None
    assert parsed.hr_load == 68.5 and parsed.pace_load == 64.0 and parsed.power_load == 71.2
    assert parsed.efficiency_factor == 1.32 and parsed.avg_altitude_m == 1450.0
    san_p = sanitize_activity(parsed, cfg)
    # Without raw_tss, power_load/hr_load telemetry is used cleanly; undulating paved GAP run (21.8 m/km <= 25 m/km) passes Pa:Hr gate
    assert san_p.sanitized_tss == 71.2
    assert san_p.pa_hr_valid is True

    # 3. Steep road/hill climb without distinct GAP does NOT trigger false cadence lock
    steep_climb = ActivityIn(
        activity_id="climb_1", activity_date=date(2026, 11, 21), sport_type="Run", name="Hill Climb",
        duration_min=40.0, distance_km=5.0, elevation_gain_m=300.0, elevation_loss_m=50.0,
        avg_hr=176.0, avg_cadence=160.0, avg_pace_sec_km=480.0, gap_sec_km=None, raw_tss=62.0
    )
    san_climb = sanitize_activity(steep_climb, cfg)
    assert san_climb.cadence_lock_flagged is False
    assert san_climb.sanitized_tss == 62.0

    # 4. RaceGoal elevation_loss_m defaults to elevation_gain_m when omitted, preserves asymmetric loss when set
    r_loop = RaceGoal(race_id="rl", name="Two Oceans", race_date=date(2027, 4, 10), distance_km=56.0, elevation_gain_m=1100.0)
    r_down = RaceGoal(race_id="rd", name="Comrades Down", race_date=date(2027, 6, 13), distance_km=89.0, elevation_gain_m=1150.0, elevation_loss_m=1800.0)
    assert r_loop.effective_elevation_loss_m() == 1100.0
    assert r_down.effective_elevation_loss_m() == 1800.0


def test_v545_sanitizer_gps_separation_zero_tss_climb_cadence_and_trailing_gaps():
    cfg = EngineConfig(max_hr_default=190)
    d = date(2026, 11, 20)

    # 1. Isolated max_speed_ms GPS spike preserves mechanical_load at speed_factor=1.0 (not zeroed)
    isolated_spike = ActivityIn(
        activity_id="gps_iso", activity_date=d, sport_type="Run", name="Threshold + Glitch",
        duration_min=50.0, distance_km=10.0, elevation_gain_m=100.0, elevation_loss_m=200.0,
        avg_pace_sec_km=250.0, gap_sec_km=250.0, max_speed_ms=11.5, raw_tss=68.0,
    )
    san_iso = sanitize_activity(isolated_spike, cfg, threshold_pace_sec_km=255.0)
    assert san_iso.gps_spike_flagged is True
    # base_impact = 10 * 4.5 = 45.0; descent_m_per_km = 20 -> grade_mult = 1.10; descent_stress = 2.0 * 6.5 * 1.10 = 14.3
    # speed_factor forced to 1.0 -> mechanical_load = 59.3 (instead of 0.0 or 1.18x inflated)
    assert abs(san_iso.mechanical_load - 59.3) <= 0.2
    assert san_iso.neuromuscular_load == san_iso.mechanical_load

    # Truly corrupted average speed STILL zeros mechanical_load
    corrupted_avg = ActivityIn(
        activity_id="gps_avg", activity_date=d, sport_type="Run", name="Corrupted GPS",
        duration_min=10.0, distance_km=12.0, avg_pace_sec_km=50.0, max_speed_ms=22.0, raw_tss=50.0,
    )
    san_avg = sanitize_activity(corrupted_avg, cfg)
    assert san_avg.gps_spike_flagged is True
    assert san_avg.mechanical_load == 0.0
    assert san_avg.neuromuscular_load == 0.0

    # 2. raw_tss == 0.0 on non-zero-duration run falls through to hr_load / power_load / GAP TSS
    zero_tss_hr = ActivityIn(
        activity_id="zt_1", activity_date=d, sport_type="Run", name="Missing Load",
        duration_min=45.0, distance_km=8.5, raw_tss=0.0, hr_load=52.4,
    )
    san_zt_hr = sanitize_activity(zero_tss_hr, cfg)
    assert san_zt_hr.sanitized_tss == 52.4

    zero_tss_gap = ActivityIn(
        activity_id="zt_2", activity_date=d, sport_type="Run", name="Missing All Loads",
        duration_min=60.0, distance_km=10.0, gap_sec_km=360.0, raw_tss=0.0,
    )
    san_zt_gap = sanitize_activity(zero_tss_gap, cfg, threshold_pace_sec_km=255.0)
    assert san_zt_gap.sanitized_tss > 40.0

    # Zero-duration stub with raw_tss=0.0 remains 0.0
    zero_stub = ActivityIn(activity_id="rpe_stub", activity_date=d, sport_type="Run", duration_min=0.0, raw_tss=0.0)
    assert sanitize_activity(zero_stub, cfg).sanitized_tss == 0.0

    # 3. Steep unadjusted climb suppresses BOTH cadence-lock branches (including cadence_match + avg_hr > 165)
    steep_match = ActivityIn(
        activity_id="climb_match", activity_date=d, sport_type="Run", name="Steep Hill Grind",
        duration_min=40.0, distance_km=5.0, elevation_gain_m=300.0, elevation_loss_m=50.0,
        avg_hr=170.0, avg_cadence=168.0, avg_pace_sec_km=480.0, gap_sec_km=None, raw_tss=64.0,
    )
    san_sm = sanitize_activity(steep_match, cfg)
    assert san_sm.cadence_lock_flagged is False
    assert san_sm.sanitized_tss == 64.0

    # 4. Contiguous date scan & trailing open BIOMETRIC_GAP and ACTIVITY_GAP flushing
    base = date(2026, 11, 1)
    # Days 0..1 ok, days 2..5 missing rows entirely (4-day missing-row BIOMETRIC_GAP),
    # day 6 ok, days 7..10 trailing missing biometrics (4-day open trailing BIOMETRIC_GAP).
    # Only 1 activity on day 0 -> trailing ACTIVITY_GAP days 1..10 (10 days >= 7).
    well = [
        WellnessDay(day=base, hrv_rmssd=65.0, rhr=48.0),
        WellnessDay(day=base + timedelta(days=1), hrv_rmssd=64.0, rhr=48.0),
        WellnessDay(day=base + timedelta(days=6), hrv_rmssd=66.0, rhr=47.0),
        WellnessDay(day=base + timedelta(days=7), hrv_rmssd=None, rhr=None),
        WellnessDay(day=base + timedelta(days=8), hrv_rmssd=None, rhr=None),
        WellnessDay(day=base + timedelta(days=9), hrv_rmssd=None, rhr=None),
        WellnessDay(day=base + timedelta(days=10), hrv_rmssd=None, rhr=None),
    ]
    acts = [sanitize_activity(ActivityIn(activity_id="a0", activity_date=base, sport_type="Run", duration_min=40.0, distance_km=7.0), cfg)]
    gaps = detect_data_gaps(well, acts)
    bio_gaps = [g for g in gaps if g["type"] == "BIOMETRIC_GAP"]
    act_gaps = [g for g in gaps if g["type"] == "ACTIVITY_GAP"]
    assert len(bio_gaps) == 2
    assert bio_gaps[0]["start_date"] == "2026-11-03" and bio_gaps[0]["days"] == 4
    assert bio_gaps[1]["start_date"] == "2026-11-08" and bio_gaps[1]["end_date"] == "2026-11-11" and bio_gaps[1]["days"] == 4
    assert len(act_gaps) == 1 and act_gaps[0]["start_date"] == "2026-11-02" and act_gaps[0]["end_date"] == "2026-11-11" and act_gaps[0]["days"] == 10


def test_v550_cs_pareto_frontier_r2_gate_and_pace_curve_aging():
    from backend.physiology import fit_critical_speed_model

    cfg = EngineConfig()
    ref = date(2026, 11, 24)

    # 1. Non-monotonic noisy easy run in short bucket (slower than 20m effort) is rejected cleanly
    slow_short = sanitize_activity(ActivityIn(
        activity_id="cs_bad_s", activity_date=ref - timedelta(days=5), sport_type="Run", name="4m Easy Jog",
        duration_min=4.0, distance_km=0.72, gap_sec_km=333.3  # 3.0 m/s
    ), cfg)
    fast_long = sanitize_activity(ActivityIn(
        activity_id="cs_good_l", activity_date=ref - timedelta(days=10), sport_type="Run", name="20m Threshold",
        duration_min=20.0, distance_km=4.8, gap_sec_km=250.0  # 4.0 m/s
    ), cfg)
    fit_nonmono = fit_critical_speed_model([slow_short, fast_long], reference_date=ref)
    assert fit_nonmono["cs_model"] == "FALLBACK_LONG_EFFORT"

    # 2. Implausible drop-off (> 1.28x ratio between short and long speed) is rejected
    sprint_short = sanitize_activity(ActivityIn(
        activity_id="cs_spr", activity_date=ref - timedelta(days=4), sport_type="Run", name="3m Sprint",
        duration_min=3.0, distance_km=1.08, gap_sec_km=166.7  # 6.0 m/s
    ), cfg)
    jog_long = sanitize_activity(ActivityIn(
        activity_id="cs_jog", activity_date=ref - timedelta(days=8), sport_type="Run", name="25m Easy",
        duration_min=25.0, distance_km=5.5, gap_sec_km=272.7  # 3.67 m/s -> ratio 1.63 > 1.28
    ), cfg)
    fit_dropoff = fit_critical_speed_model([sprint_short, jog_long], reference_date=ref)
    assert fit_dropoff["cs_model"] != "HYPERBOLIC_2P"

    # 3. Stale fetched_date reduces pace_curve_points weight vs fresh fetched_date
    fresh_pts = [
        {"window_days": 90, "duration_sec": 240.0, "distance_m": 1160.0, "fetched_date": ref.isoformat()},
        {"window_days": 90, "duration_sec": 1200.0, "distance_m": 5000.0, "fetched_date": ref.isoformat()},
    ]
    stale_pts = [
        {"window_days": 90, "duration_sec": 240.0, "distance_m": 1160.0, "fetched_date": (ref - timedelta(days=200)).isoformat()},
        {"window_days": 90, "duration_sec": 1200.0, "distance_m": 5000.0, "fetched_date": (ref - timedelta(days=200)).isoformat()},
    ]
    fit_fresh = fit_critical_speed_model([], reference_date=ref, pace_curve_points=fresh_pts)
    fit_stale = fit_critical_speed_model([], reference_date=ref, pace_curve_points=stale_pts)
    assert fit_fresh["cs_model"] == "HYPERBOLIC_2P" and fit_stale["cs_model"] == "HYPERBOLIC_2P"
    assert fit_stale["cs_speed_ms"] < fit_fresh["cs_speed_ms"]


def test_v550_rhr_z_parity_gapless_friel_loss_acwr_and_ef_trend():
    from backend.physiology import compute_aerobic_efficiency_trend

    cfg = EngineConfig()
    base = date(2026, 1, 1)

    # 1. RHR Z-score uses 60d daily SD (Plews/Buchheit parity) rather than shrunk 7d-mean SD
    well = []
    for i in range(67):
        if i < 60:
            rhr_val = 48.0 + (2.0 if i % 2 == 0 else -2.0)  # daily SD ~2.0
        else:
            rhr_val = 51.0  # +3.0 bpm sustained rise over 7 days
        well.append(WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=rhr_val, sleep_hours=7.5))
    metrics = compute_daily_metrics(well, [], cfg)
    assert metrics[-1]["rhr_z"] >= 1.2
    assert "loss_acwr" in metrics[-1] and "mech_acute_7d" in metrics[-1]

    # 2. Zero dead gaps in FRIEL_LTHR zones across diverse LTHR values
    for lthr_val in (155, 163, 170, 174, 181):
        z_cfg = EngineConfig(lthr_override_bpm=lthr_val, hr_zone_model="FRIEL_LTHR", max_hr_default=198)
        zs = estimate_lthr_and_zones([], [], z_cfg)["zones"]
        for k in range(len(zs) - 1):
            assert zs[k + 1]["hr_min"] == zs[k]["hr_max"] + 1, f"Gap between {zs[k]} and {zs[k+1]} for LTHR={lthr_val}"

    # 3. compute_aerobic_efficiency_trend detects positive EF gains over 90d
    ref = date(2026, 11, 24)
    z_info = estimate_lthr_and_zones([], [], EngineConfig(lthr_override_bpm=170))
    z2_hr = (z_info["zones"][1]["hr_min"] + z_info["zones"][1]["hr_max"]) / 2.0
    ef_acts = []
    for off in (80, 72, 65, 58):  # early 45d: EF ~ 1.25
        ef_acts.append(sanitize_activity(ActivityIn(
            activity_id=f"ef_e_{off}", activity_date=ref - timedelta(days=off), sport_type="Run",
            name="Easy Base", duration_min=50.0, distance_km=9.0, avg_hr=z2_hr, gap_sec_km=330.0, efficiency_factor=1.25
        ), cfg))
    for off in (30, 22, 14, 5):  # recent 45d: EF ~ 1.38 (+10.4%)
        ef_acts.append(sanitize_activity(ActivityIn(
            activity_id=f"ef_r_{off}", activity_date=ref - timedelta(days=off), sport_type="Run",
            name="Easy Base", duration_min=50.0, distance_km=9.5, avg_hr=z2_hr, gap_sec_km=310.0, efficiency_factor=1.38
        ), cfg))
    ef_res = compute_aerobic_efficiency_trend([{"date": ref.isoformat()}], ef_acts, z_info, lookback_days=90)
    assert ef_res["available"] is True
    assert ef_res["trend"] == "IMPROVING"
    assert ef_res["delta_ef"] > 0.10 and ef_res["delta_pct"] > 8.0


def test_v550_verified_post_race_gate_and_compliance_fixes():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    base = date(2026, 5, 1)
    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(20)]

    # 1. Routine 42 km Comrades training run does NOT trigger post_race_recovery_active
    train_long = sanitize_activity(ActivityIn(
        activity_id="tr_42", activity_date=base + timedelta(days=2), sport_type="Run",
        name="Comrades Long Run Training 42K", duration_min=240.0, distance_km=42.0,
        is_interval_or_race=True, raw_tss=210.0
    ), cfg)
    m_train = compute_daily_metrics(well, [train_long], cfg, races=[])
    assert all(m["post_race_recovery_active"] is False for m in m_train)

    # 2. Verified 89 km race (via RaceGoal match) triggers 14-day progressive recovery gate: Days 1-2 REST (0%), mid 45%, late 70%
    race_day = base + timedelta(days=2)
    comrades_goal = RaceGoal(race_id="com_v", name="Comrades", race_date=race_day, distance_km=89.0, priority="A")
    race_act = sanitize_activity(ActivityIn(
        activity_id="com_race_act", activity_date=race_day, sport_type="Run",
        name="Comrades Marathon", duration_min=520.0, distance_km=89.0, raw_tss=420.0
    ), cfg)
    m_race = compute_daily_metrics(well, [race_act], cfg, races=[comrades_goal])
    # Day 1 post-race (idx 3) -> 0.0 -> REST
    assert m_race[3]["post_race_recovery_active"] is True and m_race[3]["post_race_volume_cap_pct"] == 0.0
    ad_d1 = evaluate_daily_adaptation(m_race[3], m_race[:4], "THRESHOLD", zones, cfg)
    assert ad_d1["status"] == "POST_RACE_RECOVERY" and ad_d1["adapted_type"] == "REST"
    assert ad_d1["post_race_gate"]["active"] is True and ad_d1["post_race_gate"]["volume_cap_pct"] == 0.0
    # Day 2 post-race (idx 4) -> 0.0 -> REST
    assert m_race[4]["post_race_volume_cap_pct"] == 0.0
    # Day 4 post-race (idx 6) -> 0.45 -> EASY_AEROBIC reduced
    assert m_race[6]["post_race_volume_cap_pct"] == 0.45
    ad_d4 = evaluate_daily_adaptation(m_race[6], m_race[3:7], "THRESHOLD", zones, cfg)
    assert ad_d4["status"] == "POST_RACE_RECOVERY" and ad_d4["adapted_type"] == "EASY_AEROBIC"
    # Day 12 post-race (idx 14) -> 0.70 -> EASY_AEROBIC larger than day 4
    assert m_race[14]["post_race_volume_cap_pct"] == 0.70
    ad_d12 = evaluate_daily_adaptation(m_race[14], m_race[11:15], "THRESHOLD", zones, cfg)
    assert ad_d12["status"] == "POST_RACE_RECOVERY" and ad_d12["workout"]["duration_min"] >= ad_d4["workout"]["duration_min"]
    # Day 15 post-race (idx 17) -> gate expired
    assert m_race[17]["post_race_recovery_active"] is False

    # 3. Compliance: flat full-duration DOWNHILL_CONDITIONING run (<80m descent) is penalized (cannot score 100%)
    d = date(2026, 11, 20)
    rx_dh = PrescriptionRecord(day=d, workout_type="DOWNHILL_CONDITIONING", title="Downhill 5x4m", target_duration_min=55.0, target_zone="Z2")
    flat_run = sanitize_activity(ActivityIn(
        activity_id="flat_dh", activity_date=d, sport_type="Run", duration_min=55.0, distance_km=10.0,
        elevation_gain_m=15.0, elevation_loss_m=15.0,
        time_in_zones_min={"Z1": 10.0, "Z2": 45.0, "Z3": 0.0, "Z4": 0.0, "Z5": 0.0}
    ), cfg)
    comp_dh = evaluate_workout_compliance(rx_dh, [flat_run], zones)
    assert comp_dh["compliance_score"] < 100

    # 4. Compliance: two-a-day TIZ aggregation sums across both runs
    rx_thr = PrescriptionRecord(day=d, workout_type="THRESHOLD", title="Threshold 4x8m", target_duration_min=60.0, target_zone="Z4", target_quality_min=24.0)
    am_wu = sanitize_activity(ActivityIn(
        activity_id="two_am", activity_date=d, sport_type="Run", duration_min=35.0, distance_km=6.5,
        time_in_zones_min={"Z1": 10.0, "Z2": 15.0, "Z3": 0.0, "Z4": 10.0, "Z5": 0.0}
    ), cfg)
    pm_main = sanitize_activity(ActivityIn(
        activity_id="two_pm", activity_date=d, sport_type="Run", duration_min=25.0, distance_km=5.0,
        time_in_zones_min={"Z1": 5.0, "Z2": 5.0, "Z3": 0.0, "Z4": 15.0, "Z5": 0.0}
    ), cfg)
    # Combined Z4 = 25m >= 24m target (longest single run alone had only 10m < 50% which would have auto-failed!)
    comp_2a = evaluate_workout_compliance(rx_thr, [am_wu, pm_main], zones)
    assert comp_2a["auto_failed_workout"] is False and comp_2a["compliance_score"] == 100


def test_v560_shoe_mileage_tracker_and_zero_readiness_compliance_impact():
    from backend.physiology import compute_shoe_mileage

    cfg_off = EngineConfig(enable_shoe_alerts=False, shoe_alert_km=600.0)
    cfg_on = EngineConfig(enable_shoe_alerts=True, shoe_alert_km=500.0)

    # Persistence check for enable_shoe_alerts & shoe_alert_km
    dumped = cfg_on.export_persisted()
    assert dumped["enable_shoe_alerts"] is True and dumped["shoe_alert_km"] == 500.0
    cfg_re = EngineConfig()
    cfg_re.apply_persisted(dumped)
    assert cfg_re.enable_shoe_alerts is True and cfg_re.shoe_alert_km == 500.0

    # Parse gear from Intervals.icu dict & from CSV column
    icu_act = parse_intervals_activity({
        "id": "g_icu_1", "start_date_local": "2026-11-20T06:00:00", "type": "Run",
        "name": "Long Road Run", "moving_time": 7200, "distance": 24000,
        "gear": {"id": "shoe_1", "name": "ASICS Superblast 2"},
    })
    assert icu_act is not None and icu_act.gear_id == "shoe_1" and icu_act.gear_name == "ASICS Superblast 2"

    csv_gear = (
        "activity_id,activity_date,sport_type,name,duration_min,distance_km,gear_id,gear_name\n"
        "g_csv_1,2026-11-21,Run,Easy 10K,55,10.0,shoe_1,ASICS Superblast 2\n"
        "g_csv_2,2026-11-22,Run,High-Mileage Pair,60,610.0,shoe_old,Old Daily Trainer\n"
        "g_csv_3,2026-11-22,Ride,Bike Ride,60,30.0,bike_1,Road Bike\n"
    )
    parsed_csv = parse_activities_csv(csv_gear)
    all_san = [sanitize_activity(a, cfg_on) for a in ([icu_act] + parsed_csv)]

    shoes = compute_shoe_mileage(all_san, alert_km=600.0)
    # Non-running bike gear is excluded; sorted highest total_km first
    assert len(shoes) == 2
    assert shoes[0]["gear_id"] == "shoe_old" and shoes[0]["total_km"] == 610.0 and shoes[0]["needs_replacement"] is True
    assert shoes[1]["gear_id"] == "shoe_1" and shoes[1]["total_km"] == 34.0 and shoes[1]["run_count"] == 2 and shoes[1]["needs_replacement"] is False

    # Proof of zero impact on compliance and readiness scoring
    d = date(2026, 11, 22)
    zones = estimate_lthr_and_zones([], [], cfg_on)
    rx = PrescriptionRecord(day=d, workout_type="EASY_AEROBIC", title="Easy 60m", target_duration_min=60.0, target_zone="Z2")
    act_no_gear = sanitize_activity(ActivityIn(activity_id="ng1", activity_date=d, sport_type="Run", duration_min=60.0, distance_km=10.0, avg_hr=142.0), cfg_off)
    act_worn_gear = sanitize_activity(ActivityIn(activity_id="wg1", activity_date=d, sport_type="Run", duration_min=60.0, distance_km=10.0, avg_hr=142.0, gear_id="shoe_old", gear_name="Old Daily Trainer"), cfg_on)
    assert evaluate_workout_compliance(rx, [act_no_gear], zones) == evaluate_workout_compliance(rx, [act_worn_gear], zones)

    m_day = {
        "date": d.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.1, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_7d": 1.0, "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False, "pa_hr_valid_pct": 2.0, "sleep_hours": 8.0, "ctl": 60.0,
    }
    ad_off = evaluate_daily_adaptation(m_day, [m_day], "THRESHOLD", zones, cfg_off)
    ad_on = evaluate_daily_adaptation(m_day, [m_day], "THRESHOLD", zones, cfg_on)
    assert ad_off["status"] == ad_on["status"] and ad_off["adapted_type"] == ad_on["adapted_type"] and ad_off["injury_risk"]["risk_pct"] == ad_on["injury_risk"]["risk_pct"]
