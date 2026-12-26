import re
import tempfile
from datetime import date, timedelta
from backend.config import EngineConfig
from backend.models import ActivityIn, BacktestRequest, RaceGoal, WellnessDay
from backend.sanitizer import sanitize_activity, detect_data_gaps
from backend.physiology import (
    estimate_lthr_and_zones,
    estimate_threshold_pace_prefit,
    evaluate_workout_compliance,
)
from backend.planner import evaluate_daily_adaptation
from backend.periodization import predict_race_times
from backend.backtester import run_backtest
from backend.intervals_client import parse_activities_csv, parse_intervals_activity, _convert_gap_to_sec_km, IntervalsClient, _parse_zone_times
from backend.database import (
    init_db, seed_realistic_dataset, save_activities, load_activities, save_wellness, load_wellness,
    save_settings, load_settings, log_post_run_feedback, save_prescriptions,
    load_prescriptions, save_races, load_races, delete_race, get_conn
)
from backend.daily_plan import build_daily_plan
from backend.season import add_volumes, build_season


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


def test_dashboard_race_day_projection_not_slower_with_gpx_and_zero_28d_volume(tmp_path, monkeypatch):
    import backend.database as db_mod
    import backend.main as main_mod
    from backend.database import init_db, save_races, save_race_course, save_wellness

    db_file = str(tmp_path / "test_proj.db")
    orig_get_conn = db_mod.get_conn
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "get_conn", lambda db_path=db_file: orig_get_conn(db_file))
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
    proj = data["race_outlooks"][0]["projection"]
    assert proj is not None
    for row in proj["comparison_rows"]:
        assert row["realistic_85_delta_sec"] <= 0, f"85% projected slower than current for {row['event']}: {row}"
        assert row["ceiling_100_delta_sec"] <= row["realistic_85_delta_sec"], (
            f"100% projected slower than 85% for {row['event']}: {row}"
        )


def test_v53_grade_weighted_load_course_profiles_and_up_down_prediction():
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

    comrades_down = RaceGoal(
        race_id="com_d", name="Comrades Down Run", race_date=today + timedelta(weeks=20),
        distance_km=89.0, priority="A", elevation_gain_m=1150.0, elevation_loss_m=1850.0, terrain="ROAD"
    )
    # 3. Asymmetric Up vs Down Comrades race prediction
    comrades_up = RaceGoal(
        race_id="com_u", name="Comrades Up Run", race_date=today + timedelta(weeks=20),
        distance_km=87.0, priority="A", elevation_gain_m=1850.0, elevation_loss_m=1150.0, terrain="ROAD"
    )
    pred_up = predict_race_times(255.0, ctl=65.0, upcoming_a_race=comrades_up)[-1]
    pred_down = predict_race_times(255.0, ctl=65.0, upcoming_a_race=comrades_down)[-1]
    assert pred_up["course_profile"] == "UPHILL" and pred_down["course_profile"] == "DOWNHILL"
    assert pred_up["pace_sec_km"] > pred_down["pace_sec_km"]


def _season(races, metrics, cfg, zones, today):
    season = build_season(races, today, metrics, cfg, zones)
    add_volumes(season, build_daily_plan(today, metrics, zones, cfg, races, season["weeks"]), races, today=today)
    return season


def test_v562_race_day_fitness_and_times_projection_85_vs_100_with_capped_cs():
    from backend.periodization import project_race_day_fitness_and_times, compute_durability_profile

    cfg = EngineConfig(tau1_fitness=42.0, tau2_fatigue=7.0)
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
    plan = _season([comrades], metrics, cfg, zones, today)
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

    # 5. Split 3A: Busso projection keys removed while Emig E_l and PMC CTL/ATL/TSB remain.
    assert "current_busso_performance_index" not in proj
    assert "current_emig_endurance_el" in proj
    for scen in (s85, s100):
        for dead in ("busso_performance_index", "busso_fatigue_gain_k2", "busso_readiness_delta_pct"):
            assert dead not in scen
        assert scen["emig_endurance_el"] > 0.0


def test_race_day_projection_forwards_gpx_course_and_never_slower_than_current():
    from backend.periodization import project_race_day_fitness_and_times, compute_durability_profile

    cfg = EngineConfig(tau1_fitness=42.0, tau2_fatigue=7.0)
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
    plan = _season([race], metrics, cfg, zones, today)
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
