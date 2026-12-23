from datetime import date
from pathlib import Path


from backend.config import EngineConfig
from backend.physiology import estimate_lthr_and_zones
from backend.planner import (
    build_prescription_record,
    build_structured_workout,
    evaluate_daily_adaptation,
)


def _green_metrics(day: date, **overrides) -> dict:
    base = {
        "date": day.isoformat(),
        "state_tag": "NORMAL",
        "hrv_z": 0.3,
        "hrv_cv": 5.0,
        "rhr_z": 0.0,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "vert_acwr": 1.0,
        "loss_acwr": 1.0,
        "ctl": 58.0,
        "atl": 56.0,
        "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False,
        "pa_hr_valid_pct": 2.0,
        "sleep_hours": 7.8,
        "rtr_gate_active": False,
        "post_race_recovery_active": False,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. Distance-aware Pyramidal BUILD weights
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 2. Midweek MEDIUM_LONG_RUN (MLR) eligibility & spacing gates
# ---------------------------------------------------------------------------


def test_mlr_manual_override_downgraded_on_caution_readiness():
    wednesday = date(2026, 11, 25)
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    caution_m = _green_metrics(wednesday, hrv_z=-1.2)
    ad = evaluate_daily_adaptation(
        caution_m, [caution_m], "MEDIUM_LONG_RUN", zones, cfg,
        target_race_distance_km=42.2, macrocycle_phase="Build",
    )
    assert ad["adapted_type"] == "EASY_AEROBIC"
    assert ad["status"] == "DOWNGRADED"


# ---------------------------------------------------------------------------
# 3. Frandsen cap, fueling/hydration cues, load/TID, and budget allocation
# ---------------------------------------------------------------------------


def test_mlr_fueling_and_hydration_cues_at_70m_threshold():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)

    wo_65 = build_structured_workout(
        "MEDIUM_LONG_RUN", zones, "HYBRID",
        current_ctl=55.0, target_race_distance_km=21.1,
        macrocycle_phase="Build", max_duration_cap_min=65,
    )
    assert wo_65["duration_min"] == 65
    assert "Fueling" not in wo_65["summary"]
    assert "Fueling" not in wo_65["intervals_icu_syntax"]

    wo_75 = build_structured_workout(
        "MEDIUM_LONG_RUN", zones, "HYBRID",
        current_ctl=55.0, target_race_distance_km=42.2,
        macrocycle_phase="Build", max_duration_cap_min=80,
    )
    assert 70 <= wo_75["duration_min"] <= 80
    assert "Fueling & hydration" in wo_75["summary"]
    assert "Fueling & Hydration Cue" in wo_75["intervals_icu_syntax"]

    rx = build_prescription_record(
        {"date": "2026-11-25", "adapted_type": "MEDIUM_LONG_RUN", "modality": "HYBRID", "workout": wo_75},
        zones,
    )
    assert rx.target_zone == "Z2"
    assert rx.target_quality_min == 0.0


# ---------------------------------------------------------------------------
# 4. State tracking, 14-day schedule & calendar integration
# ---------------------------------------------------------------------------


def test_frontend_files_handle_medium_long_run():
    root = Path(__file__).resolve().parents[1]
    assert "MEDIUM_LONG_RUN" in (root / "frontend" / "index.html").read_text()
    cal_js = (root / "frontend" / "js" / "calendar.js").read_text()
    assert 'MEDIUM_LONG_RUN: "MLR"' in cal_js
    assert 'wtUp === "MEDIUM_LONG_RUN"' in cal_js
    assert "MEDIUM_LONG_RUN" in (root / "frontend" / "js" / "state.js").read_text()
    assert "MEDIUM_LONG_RUN" in (root / "frontend" / "js" / "plan.js").read_text()
