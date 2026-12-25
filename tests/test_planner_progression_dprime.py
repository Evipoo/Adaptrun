from backend.config import EngineConfig
from backend.physiology import estimate_lthr_and_zones
from backend.planner import build_prescription_record, build_structured_workout


def test_progression_memory_step_up_consolidate_and_no_double_cut():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)

    wo_base = build_structured_workout("THRESHOLD", zones, current_ctl=55.0, macrocycle_phase="Build")
    pm_up = {"families": {"THRESHOLD": {"has_history": True, "status": "STEP_UP", "scale": 1.12}}}
    pm_down = {"families": {"THRESHOLD": {"has_history": True, "status": "CONSOLIDATE", "scale": 0.90}}}

    wo_up = build_structured_workout("THRESHOLD", zones, current_ctl=55.0, macrocycle_phase="Build", progression_memory=pm_up)
    wo_down = build_structured_workout("THRESHOLD", zones, current_ctl=55.0, macrocycle_phase="Build", progression_memory=pm_down)
    assert wo_up["quality_min"] > wo_base["quality_min"]
    assert wo_down["quality_min"] < wo_base["quality_min"]
    assert wo_up["scaling"]["progression_memory"]["applied"] is True

    # Coordinated min() with opt-in quality_tss_scale prevents double-cutting
    wo_q_only = build_structured_workout("THRESHOLD", zones, current_ctl=55.0, macrocycle_phase="Build", quality_tss_scale=0.82)
    wo_both = build_structured_workout(
        "THRESHOLD", zones, current_ctl=55.0, macrocycle_phase="Build",
        quality_tss_scale=0.82, progression_memory=pm_down,
    )
    assert wo_both["quality_min"] == wo_q_only["quality_min"]


def test_d_prime_interval_sizing_and_uncalibrated_fallback():
    cfg = EngineConfig()
    zones_base = estimate_lthr_and_zones([], [], cfg)
    zones_uncal = {**zones_base, "cs_model": "FALLBACK", "d_prime_m": 115.0}
    wo_uncal = build_structured_workout("VO2MAX", zones_uncal, current_ctl=55.0, macrocycle_phase="Build")
    assert wo_uncal["scaling"]["d_prime_sizing"] is None

    zones_low = {**zones_base, "cs_model": "HYPERBOLIC_2P", "cs_speed_ms": 3.9, "d_prime_m": 115.0}
    zones_hi = {**zones_base, "cs_model": "HYPERBOLIC_2P", "cs_speed_ms": 3.9, "d_prime_m": 265.0}
    v_low = build_structured_workout("VO2MAX", zones_low, current_ctl=55.0, macrocycle_phase="Build")
    v_hi = build_structured_workout("VO2MAX", zones_hi, current_ctl=55.0, macrocycle_phase="Build")
    assert "x3m" in v_low["title"]
    assert "x5m" in v_hi["title"]
    assert v_low["scaling"]["d_prime_sizing"]["applied"] is True

    h_low = build_structured_workout("HILL_REPS", zones_low, current_ctl=55.0, macrocycle_phase="Build")
    h_hi = build_structured_workout("HILL_REPS", zones_hi, current_ctl=55.0, macrocycle_phase="Build")
    assert "45s" in h_low["title"]
    assert "75s" in h_hi["title"]


def test_assessment_templates_and_prescription_records():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)

    w6 = build_structured_workout("ASSESSMENT_6M_MAS", zones, max_duration_cap_min=60)
    w3 = build_structured_workout("ASSESSMENT_3K_CS", zones, max_duration_cap_min=60)
    assert "6-Minute MAS Assessment" in w6["title"] and w6["quality_min"] == 6.0
    assert "6m" in w6["intervals_icu_syntax"]
    assert "3.2 km Critical Speed Assessment" in w3["title"] and 8.0 <= w3["quality_min"] <= 20.0
    assert "3.2km" in w3["intervals_icu_syntax"]

    rx6 = build_prescription_record(
        {"date": "2026-08-01", "adapted_type": "ASSESSMENT_6M_MAS", "modality": "HYBRID", "workout": w6}, zones
    )
    rx3 = build_prescription_record(
        {"date": "2026-08-01", "adapted_type": "ASSESSMENT_3K_CS", "modality": "HYBRID", "workout": w3}, zones
    )
    assert rx6.target_zone == "Z5" and rx6.target_quality_min == 6.0
    assert rx3.target_zone == "Z5" and rx3.target_quality_min == w3["quality_min"]
