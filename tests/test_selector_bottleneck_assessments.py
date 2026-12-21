from datetime import date, timedelta

from backend.config import EngineConfig
from backend.periodization import _advance_recency, compute_athlete_state_vector
from backend.physiology import estimate_lthr_and_zones
from backend.selector import estimate_workout_load_and_tid, evaluate_day_candidates, select_optimal_workout


def _base_state(today: date, cfg: EngineConfig, **extra):
    zones = estimate_lthr_and_zones([], [], cfg)
    m = {
        "date": today.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 50.0, "sleep_hours": 7.8,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": 2.5,
    }
    sv = compute_athlete_state_vector(today, [m], [], zones, cfg)
    sv.update(extra)
    return zones, m, sv


def test_bottleneck_nudges_shift_candidate_scores():
    today = date(2026, 8, 5)  # Wed AUTO
    cfg = EngineConfig()
    zones, m, sv_bal = _base_state(today, cfg, bottleneck_profile={"bottleneck": "BALANCED", "label": "Balanced", "nudges": {}})
    sv_end = {**sv_bal, "bottleneck_profile": {"bottleneck": "ENDURANCE_LIMITED", "label": "Endurance Limited (E_l)", "nudges": {"MEDIUM_LONG_RUN": 8.0, "VO2MAX": -5.0}}}
    sv_spd = {**sv_bal, "bottleneck_profile": {"bottleneck": "SPEED_LIMITED", "label": "Speed Limited (v_m)", "nudges": {"VO2MAX": 8.0, "THRESHOLD": 8.0}}}

    s_bal = {x["workout_type"]: x["score"] for x in evaluate_day_candidates(today, sv_bal, m, [m], zones, cfg)["scored"]}
    s_end = {x["workout_type"]: x["score"] for x in evaluate_day_candidates(today, sv_end, m, [m], zones, cfg)["scored"]}
    s_spd = {x["workout_type"]: x["score"] for x in evaluate_day_candidates(today, sv_spd, m, [m], zones, cfg)["scored"]}
    assert s_end["MEDIUM_LONG_RUN"] == s_bal["MEDIUM_LONG_RUN"] + 8.0
    assert s_end["VO2MAX"] == s_bal["VO2MAX"] - 5.0
    assert s_spd["VO2MAX"] == s_bal["VO2MAX"] + 8.0
    assert s_spd["THRESHOLD"] == s_bal["THRESHOLD"] + 8.0


def test_assessment_load_tid_spacing_and_progression_passthrough():
    t6, m6, tid6 = estimate_workout_load_and_tid("ASSESSMENT_6M_MAS", 36)
    t3, m3, tid3 = estimate_workout_load_and_tid("ASSESSMENT_3K_CS", 42)
    assert t6 > 0 and m6 > 0 and tid6[2] > 0
    assert t3 > 0 and m3 > 0 and tid3[2] > 0

    rec_after = _advance_recency({"days_since_hard_or_long": 5, "days_since_long_run": 6, "days_since_high_intensity": 5, "days_since_rest": 3, "days_since_threshold": 5, "days_since_vo2max": 5, "days_since_hills": 5, "days_since_tempo": 5, "days_since_strides": 5, "days_since_mlr": 5}, "ASSESSMENT_6M_MAS")
    assert rec_after["days_since_high_intensity"] == 1
    assert rec_after["days_since_hard_or_long"] == 1

    today = date(2026, 8, 4)  # Tue PIN_SPEEDWORK
    cfg = EngineConfig()
    pm_up = {"families": {"THRESHOLD": {"has_history": True, "status": "STEP_UP", "scale": 1.12}}}
    zones, m, sv = _base_state(today, cfg, progression_memory=pm_up)
    ad = select_optimal_workout(today, sv, m, [m], zones, cfg, planned_override="THRESHOLD")
    assert ad["workout"]["scaling"]["progression_memory"]["applied"] is True
    assert ad["workout"]["scaling"]["progression_memory"]["status"] == "STEP_UP"
