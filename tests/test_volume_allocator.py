"""Unit tests for Phase 5 S2: monotony-aware and Frandsen-efficient 7-day volume allocator."""

from datetime import date

from backend.config import EngineConfig, VALID_RISK_TOLERANCES
from backend.selector import (
    allocate_week_volume_plan,
    compute_week_progress,
    effective_single_session_cap_km,
    evaluate_day_candidates,
)


def _zones() -> dict:
    return {
        "cs_pace_sec_km": 270.0,
        "zones": [
            {"zone": "Z1", "hr_min": 115, "hr_max": 135, "pace_fast_sec": 360.0, "pace_slow_sec": 390.0},
            {"zone": "Z2", "hr_min": 136, "hr_max": 152, "pace_fast_sec": 315.0, "pace_slow_sec": 345.0},
            {"zone": "Z3", "hr_min": 153, "hr_max": 164, "pace_fast_sec": 280.0, "pace_slow_sec": 300.0},
            {"zone": "Z4", "hr_min": 165, "hr_max": 175, "pace_fast_sec": 255.0, "pace_slow_sec": 265.0},
            {"zone": "Z5", "hr_min": 176, "hr_max": 192, "pace_fast_sec": 230.0, "pace_slow_sec": 245.0},
        ],
    }


def test_effective_single_session_cap_scales_with_risk_tolerance():
    caps = [
        effective_single_session_cap_km(20.0, EngineConfig(risk_tolerance=rt))
        for rt in VALID_RISK_TOLERANCES
    ]
    assert caps == sorted(caps) and len(set(caps)) == 5
    # Exact 1.15x preserved at NORMAL
    assert effective_single_session_cap_km(20.0, EngineConfig(risk_tolerance="NORMAL")) == 23.0
    # Floor preserved
    assert effective_single_session_cap_km(5.0, EngineConfig(risk_tolerance="VERY_LOW")) == 10.0


def test_frandsen_overflow_redistributes_without_spiking_long_run():
    cfg = EngineConfig(risk_tolerance="NORMAL")
    # Prior max run 10.0 km -> Frandsen cap 11.5 km; LR would normally want 32% of 50 = 16 km
    slots = [
        {"role": "AUTO", "max_duration_min": 75},
        {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
        {"role": "AUTO", "max_duration_min": 75},
        {"role": "AUTO", "max_duration_min": 75},
        {"role": "PIN_LONG_RUN", "max_duration_min": 150},
        {"role": "AUTO", "max_duration_min": 75},
    ]
    plan = allocate_week_volume_plan(
        week_target_km=50.0,
        remaining_slots=slots,
        completed_km=0.0,
        max_run_30d_km=10.0,
        cfg=cfg,
        z2_pace_sec_km=330.0,
    )
    assert plan["frandsen_cap_km"] == 11.5
    assert plan["day_km_list"][4] <= 11.5
    assert all(km <= 11.5 for km in plan["day_km_list"])
    assert plan["redistributed_km"] > 2.0
    assert abs(sum(plan["day_km_list"]) - 50.0) <= 0.6


def test_flat_6day_schedule_reshaped_below_monotony_150():
    cfg = EngineConfig(risk_tolerance="NORMAL")
    flat_slots = [{"role": "PIN_EASY", "max_duration_min": 70} for _ in range(6)]
    plan = allocate_week_volume_plan(
        week_target_km=48.0,
        remaining_slots=flat_slots,
        completed_km=0.0,
        max_run_30d_km=16.0,
        cfg=cfg,
        z2_pace_sec_km=330.0,
    )
    assert plan["monotony_adjusted"] is True
    assert plan["projected_monotony_7d"] <= 1.50
    assert abs(sum(plan["day_km_list"]) - 48.0) <= 0.5


def test_compute_week_progress_emits_slot_caps_and_tss_days():
    cfg = EngineConfig()
    wp = compute_week_progress(date(2026, 11, 25), [], cfg, week_target_km=50.0)
    assert "remaining_slot_caps" in wp
    assert "completed_tss_days" in wp
    assert len(wp["remaining_slot_caps"]) == len(wp["remaining_roles"])
    assert len(wp["completed_tss_days"]) == 2  # Mon, Tue elapsed before Wed


def test_tid_guard_tightened_to_18_pct_in_base_and_build():
    cfg = EngineConfig()
    d = date(2026, 11, 24)
    sv = {
        "stimulus_recency": {
            "days_since_hard_or_long": 4, "days_since_long_run": 7, "days_since_high_intensity": 5,
            "days_since_threshold": 7, "days_since_vo2max": 10, "days_since_hills": 14,
            "days_since_tempo": 10, "days_since_strides": 4, "days_since_rest": 3, "days_since_mlr": 14,
        },
        "tid_7d": {"low_min": 162.0, "mod_min": 0.0, "high_min": 38.0, "low_pct": 81.0, "mod_pct": 0.0, "high_pct": 19.0, "total_run_min": 200.0},
        "fatigue_context": {"adaptive_deload_recommended": False, "last_quality_failed": False},
        "max_run_30d_km": 16.0,
        "week_progress": {"target_km": 50.0, "remaining_km": 50.0, "remaining_roles": ["PIN_SPEEDWORK"]},
    }
    m = {
        "date": d.isoformat(), "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 3.0, "rhr_z": 0.0,
        "sleep_hours": 8.0, "sys_acwr": 1.0, "mech_acwr": 1.0, "vert_acwr": 1.0, "loss_acwr": 1.0,
    }
    ev_build = evaluate_day_candidates(
        target_day=d, state_vector=sv, today_metrics=m, recent_metrics=[m],
        zones_info=_zones(), cfg=cfg, target_race_distance_km=42.2, macrocycle_phase="Build",
    )
    assert ev_build["tid_guard_active"] is True

    ev_peak = evaluate_day_candidates(
        target_day=d, state_vector=sv, today_metrics=m, recent_metrics=[m],
        zones_info=_zones(), cfg=cfg, target_race_distance_km=42.2, macrocycle_phase="Peak / Specific",
    )
    assert ev_peak["tid_guard_active"] is False
