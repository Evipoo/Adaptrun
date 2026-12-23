"""Back-to-back run sizing."""


from backend.planner import build_structured_workout


def _sample_zones(z2_fast: float = 320.0, z2_slow: float = 340.0) -> dict:
    """Returns realistic zones with Z2 midpoint 330 s/km (5:30/km) by default."""
    return {
        "lthr": 170,
        "cs_pace_sec_km": 265.0,
        "zones": [
            {"zone": "Z1", "hr_min": 115, "hr_max": 135, "pace_fast": "5:45/km", "pace_slow": "6:15/km", "pace_fast_sec": 345.0, "pace_slow_sec": 375.0, "hybrid_metric": "HR"},
            {"zone": "Z2", "hr_min": 136, "hr_max": 150, "pace_fast": "5:20/km", "pace_slow": "5:40/km", "pace_fast_sec": z2_fast, "pace_slow_sec": z2_slow, "hybrid_metric": "HR"},
            {"zone": "Z3", "hr_min": 151, "hr_max": 162, "pace_fast": "4:45/km", "pace_slow": "5:05/km", "pace_fast_sec": 285.0, "pace_slow_sec": 305.0, "hybrid_metric": "PACE"},
            {"zone": "Z4", "hr_min": 163, "hr_max": 173, "pace_fast": "4:15/km", "pace_slow": "4:30/km", "pace_fast_sec": 255.0, "pace_slow_sec": 270.0, "hybrid_metric": "PACE"},
            {"zone": "Z5", "hr_min": 174, "hr_max": 190, "pace_fast": "3:50/km", "pace_slow": "4:10/km", "pace_fast_sec": 230.0, "pace_slow_sec": 250.0, "hybrid_metric": "PACE"},
        ],
    }


def test_b2b_length_and_frandsen_cap():
    """build_structured_workout sizes B2B_FATIGUE_RUN from target_minutes while honoring Frandsen 30d cap (#14)."""
    zones = _sample_zones()  # Z2 = 330 s/km
    wo_budgeted = build_structured_workout(
        "B2B_FATIGUE_RUN",
        zones,
        "HYBRID",
        current_ctl=70.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific",
        week_target_km=90.0,
        target_minutes=90,
        max_duration_cap_min=180,
    )
    assert wo_budgeted["duration_min"] == 90

    # With tight Frandsen cap (max_single_session_km=14.0 -> 77m -> floored to 75m)
    wo_frandsen = build_structured_workout(
        "B2B_FATIGUE_RUN",
        zones,
        "HYBRID",
        current_ctl=70.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific",
        week_target_km=90.0,
        target_minutes=90,
        max_duration_cap_min=180,
        max_single_session_km=14.0,
        max_run_30d_km=12.17,
    )
    assert wo_frandsen["duration_min"] == 77  # longest whole minute inside 14.0 km
    assert wo_frandsen["scaling"]["frandsen_cap_applied"] is True
