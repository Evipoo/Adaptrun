from datetime import date, timedelta

from backend.config import EngineConfig
from backend.models import ActivityIn, PrescriptionRecord, RaceGoal
from backend.progression import (
    compute_assessment_readiness,
    compute_bottleneck_profile,
    compute_d_prime_interval_sizing,
    compute_progression_memory,
)
from backend.sanitizer import sanitize_activity


def _mk_run(d: date, name: str, dur: float, km: float, act_id: str, **kw):
    return sanitize_activity(
        ActivityIn(
            activity_id=act_id,
            activity_date=d,
            sport_type="Run",
            name=name,
            duration_min=dur,
            distance_km=km,
            avg_hr=kw.get("avg_hr", 160),
            is_interval_or_race=kw.get("is_interval_or_race", False),
            time_in_zones_min=kw.get("tiz", {"Z1": 5.0, "Z2": 20.0, "Z3": 5.0, "Z4": 15.0, "Z5": 0.0}),
        ),
        EngineConfig(),
    )


def test_progression_memory_step_up_hold_consolidate_and_baseline():
    today = date(2026, 8, 1)
    # 1. Cold-start empty -> BASELINE
    pm_empty = compute_progression_memory(today, [], [], {})
    assert all(f["status"] == "BASELINE" and f["scale"] == 1.0 and not f["has_history"] for f in pm_empty["families"].values())

    # 2. Clean completed THRESHOLD -> STEP_UP (1.12x)
    rx_thr = PrescriptionRecord(
        day=today - timedelta(days=5),
        planned_type="THRESHOLD",
        adapted_type="THRESHOLD",
        workout_type="THRESHOLD",
        title="Threshold",
        target_duration_min=50,
        target_quality_min=24.0,
        target_zone="Z4",
        summary="3x8m",
    )
    act_thr = _mk_run(today - timedelta(days=5), "Lactate Threshold 3x8m (Build)", 50.0, 10.5, "thr1", is_interval_or_race=True)
    act_thr.pa_hr_decoupling = 2.8

    # 3. Cut-short VO2MAX -> CONSOLIDATE (0.90x)
    rx_vo2 = PrescriptionRecord(
        day=today - timedelta(days=7),
        planned_type="VO2MAX",
        adapted_type="VO2MAX",
        workout_type="VO2MAX",
        title="VO2max",
        target_duration_min=50,
        target_quality_min=16.0,
        target_zone="Z5",
        summary="4x4m",
    )
    act_vo2 = _mk_run(today - timedelta(days=7), "VO2max Repeats 4x4m", 32.0, 6.5, "vo21", is_interval_or_race=True)

    # 4. Mild drift TEMPO_Z3 -> HOLD (1.00x)
    rx_tmp = PrescriptionRecord(
        day=today - timedelta(days=4),
        planned_type="TEMPO_Z3",
        adapted_type="TEMPO_Z3",
        workout_type="TEMPO_Z3",
        title="Tempo",
        target_duration_min=45,
        target_quality_min=25.0,
        target_zone="Z3",
        summary="25m Z3",
    )
    act_tmp = _mk_run(today - timedelta(days=4), "Aerobic Tempo 25m Z3", 45.0, 9.5, "tmp1", is_interval_or_race=True)
    act_tmp.pa_hr_decoupling = 6.3

    pm = compute_progression_memory(today, [act_thr, act_vo2, act_tmp], [rx_thr, rx_vo2, rx_tmp], {})
    assert pm["families"]["THRESHOLD"]["status"] == "STEP_UP"
    assert pm["families"]["THRESHOLD"]["scale"] == 1.12
    assert pm["families"]["VO2MAX"]["status"] == "CONSOLIDATE"
    assert pm["families"]["VO2MAX"]["scale"] == 0.90
    assert pm["families"]["TEMPO_Z3"]["status"] == "HOLD"
    assert pm["families"]["TEMPO_Z3"]["scale"] == 1.00
    assert pm["families"]["HILL_REPS"]["status"] == "BASELINE"


def test_skiba_d_prime_sizing_low_balanced_high_and_fallback():
    uncal = {"cs_model": "FALLBACK", "cs_speed_ms": 3.8, "d_prime_m": 180.0}
    assert compute_d_prime_interval_sizing("VO2MAX", uncal)["applied"] is False

    low_dp = {"cs_model": "HYPERBOLIC_2P", "cs_speed_ms": 3.9, "d_prime_m": 115.0}
    bal_dp = {"cs_model": "HYPERBOLIC_2P", "cs_speed_ms": 3.9, "d_prime_m": 185.0}
    hi_dp = {"cs_model": "HYPERBOLIC_2P", "cs_speed_ms": 3.9, "d_prime_m": 265.0}

    v_low = compute_d_prime_interval_sizing("VO2MAX", low_dp, "BUILD")
    v_bal = compute_d_prime_interval_sizing("VO2MAX", bal_dp, "BUILD")
    v_hi = compute_d_prime_interval_sizing("VO2MAX", hi_dp, "BUILD")
    assert v_low["applied"] and v_low["rep_min"] == 3
    assert v_bal["applied"] and v_bal["rep_min"] == 4
    assert v_hi["applied"] and v_hi["rep_min"] == 5

    h_low = compute_d_prime_interval_sizing("HILL_REPS", low_dp, "BUILD")
    h_bal = compute_d_prime_interval_sizing("HILL_REPS", bal_dp, "BUILD")
    h_hi = compute_d_prime_interval_sizing("HILL_REPS", hi_dp, "BUILD")
    assert h_low["rep_sec"] == 45 and h_bal["rep_sec"] == 60 and h_hi["rep_sec"] == 75


def test_bottleneck_profile_endurance_speed_balanced_and_insufficient():
    insuff = compute_bottleneck_profile({"trend": "INSUFFICIENT_DATA"}, {"median_pahr_90d": None}, {}, 21.1)
    assert insuff["bottleneck"] == "INSUFFICIENT_DATA" and insuff["nudges"] == {}

    end_lim = compute_bottleneck_profile(
        {"trend": "DECLINING", "delta_pct": -2.5},
        {"median_pahr_90d": 6.2, "weekly_km_28d": 38.0},
        {},
        target_race_distance_km=42.2,
    )
    assert end_lim["bottleneck"] == "ENDURANCE_LIMITED"
    assert end_lim["nudges"] == {"TEMPO_Z3": 6.0, "VO2MAX": -5.0}

    spd_lim = compute_bottleneck_profile(
        {"trend": "IMPROVING", "delta_pct": 3.1},
        {"median_pahr_90d": 2.9, "weekly_km_28d": 55.0},
        {},
        target_race_distance_km=10.0,
    )
    assert spd_lim["bottleneck"] == "SPEED_LIMITED"
    assert spd_lim["nudges"] == {"THRESHOLD": 8.0, "VO2MAX": 8.0, "HILL_REPS": 6.0}

    bal = compute_bottleneck_profile(
        {"trend": "STABLE", "delta_pct": 0.4},
        {"median_pahr_90d": 4.4, "weekly_km_28d": 50.0},
        {},
        target_race_distance_km=21.1,
    )
    assert bal["bottleneck"] == "BALANCED" and bal["nudges"] == {}


def test_assessment_readiness_guards_and_config_roundtrip():
    today = date(2026, 8, 1)
    cfg = EngineConfig(auto_schedule_assessments=True)
    # Roundtrip persistence check
    exp = cfg.export_persisted()
    assert exp["auto_schedule_assessments"] is True
    cfg2 = EngineConfig()
    cfg2.apply_persisted({**exp, "auto_schedule_assessments": False})
    assert cfg2.auto_schedule_assessments is False

    # Sparse runner (<8 runs) -> never due
    sparse = [_mk_run(today - timedelta(days=i * 3), "Easy", 40.0, 7.0, f"s{i}") for i in range(4)]
    r_sparse = compute_assessment_readiness(today, sparse, {}, cfg, [], "Build", readiness_sev=0, current_ctl=40.0)
    assert r_sparse["due"] is False

    # Established runner (>=10 runs over 30d), stale short & long anchors -> due ASSESSMENT_6M_MAS
    base_runs = [_mk_run(today - timedelta(days=i * 3), "Easy", 45.0, 8.0, f"b{i}") for i in range(1, 11)]
    zones_stale = {"cs_points_used": [{"duration_min": 5.0, "age_days": 60}, {"duration_min": 20.0, "age_days": 55}]}
    r_due = compute_assessment_readiness(today, base_runs, zones_stale, cfg, [], "Build", readiness_sev=0, current_ctl=45.0)
    assert r_due["due"] is True and r_due["recommended_type"] == "ASSESSMENT_6M_MAS"

    # Opt-out disables
    assert compute_assessment_readiness(today, base_runs, zones_stale, cfg2, [], "Build", readiness_sev=0, current_ctl=45.0)["due"] is False
    # Taper / <=14d to race blocks
    assert compute_assessment_readiness(today, base_runs, zones_stale, cfg, [], "Taper", readiness_sev=0, current_ctl=45.0)["due"] is False
    near_race = [RaceGoal(race_id="r", name="Half", race_date=today + timedelta(days=10), distance_km=21.1, priority="A")]
    assert compute_assessment_readiness(today, base_runs, zones_stale, cfg, near_race, "Build", readiness_sev=0, current_ctl=45.0)["due"] is False
    # Only short fresh, long stale -> ASSESSMENT_3K_CS
    zones_long_stale = {"cs_points_used": [{"duration_min": 5.0, "age_days": 12}, {"duration_min": 20.0, "age_days": 60}]}
    r_long = compute_assessment_readiness(today, base_runs, zones_long_stale, cfg, [], "Build", readiness_sev=0, current_ctl=45.0)
    assert r_long["due"] is True and r_long["recommended_type"] == "ASSESSMENT_3K_CS"
