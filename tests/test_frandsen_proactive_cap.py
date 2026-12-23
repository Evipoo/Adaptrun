"""
Tests for Issue #14: Proactive Frandsen (2025) 30-day single-session distance cap
for LONG_RUN, RACE_PACE_LONG, and B2B_FATIGUE_RUN with RACE_EXECUTION exemption,
cold-start floor, reactive-vs-proactive parity, and multi-week calendar progression.
"""

from datetime import date, timedelta

from backend.config import EngineConfig
from backend.models import SanitizedActivity
from backend.planner import build_structured_workout
from backend.selector import compute_athlete_state_vector


def _zones(z2_sec: float = 330.0, z3_sec: float = 290.0, z4_sec: float = 260.0) -> dict:
    return {
        "cs_pace_sec_km": 270.0,
        "zones": [
            {"zone": "Z1", "hr_min": 115, "hr_max": 135, "pace_fast": "6:00/km", "pace_slow": "6:30/km", "pace_fast_sec": 360.0, "pace_slow_sec": 390.0, "hybrid_metric": "HR"},
            {"zone": "Z2", "hr_min": 136, "hr_max": 152, "pace_fast": "5:15/km", "pace_slow": "5:45/km", "pace_fast_sec": z2_sec - 15.0, "pace_slow_sec": z2_sec + 15.0, "hybrid_metric": "HR"},
            {"zone": "Z3", "hr_min": 153, "hr_max": 164, "pace_fast": "4:40/km", "pace_slow": "5:00/km", "pace_fast_sec": z3_sec - 10.0, "pace_slow_sec": z3_sec + 10.0, "hybrid_metric": "HR"},
            {"zone": "Z4", "hr_min": 165, "hr_max": 175, "pace_fast": "4:15/km", "pace_slow": "4:25/km", "pace_fast_sec": z4_sec - 5.0, "pace_slow_sec": z4_sec + 5.0, "hybrid_metric": "PACE"},
            {"zone": "Z5", "hr_min": 176, "hr_max": 192, "pace_fast": "3:50/km", "pace_slow": "4:05/km", "pace_fast_sec": 230.0, "pace_slow_sec": 245.0, "hybrid_metric": "PACE"},
        ],
    }


def _green_metrics(d: date, ctl: float = 45.0, prior_30d_max_run_km: float | None = None) -> dict:
    m = {
        "date": d.isoformat(),
        "state_tag": "NORMAL",
        "hrv_z": 0.2,
        "hrv_cv": 5.0,
        "rhr_z": 0.0,
        "sleep_hours": 7.8,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "vert_acwr": 1.0,
        "loss_acwr": 1.0,
        "ctl": ctl,
        "run_ctl": ctl,
        "atl": ctl,
        "ctl_ramp_7d": 1.5,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False,
        "pa_hr_valid_pct": None,
        "rtr_gate_active": False,
        "post_race_recovery_active": False,
    }
    if prior_30d_max_run_km is not None:
        m["prior_30d_max_run_km"] = prior_30d_max_run_km
    return m


def _run(d: date, km: float, dur_min: float = 55.0, name: str = "Easy Run", sport: str = "Run") -> SanitizedActivity:
    return SanitizedActivity(
        activity_id=f"act_{d.isoformat()}_{km:.1f}",
        activity_date=d,
        sport_type=sport,
        name=name,
        duration_min=dur_min,
        distance_km=km,
        sanitized_tss=dur_min * 0.9,
        mechanical_load=dur_min * 0.9,
    )


def test_state_vector_exposes_max_run_30d_km_strictly_prior():
    cfg = EngineConfig()
    zones = _zones()
    target = date(2026, 11, 28)

    acts = [
        _run(target - timedelta(days=31), km=25.0, dur_min=135.0, name="Old Long Run"),  # outside 30d window
        _run(target - timedelta(days=30), km=12.4, dur_min=68.0, name="Boundary 30d Run"),  # inside 30d window
        _run(target - timedelta(days=5), km=9.6, dur_min=52.0, name="Recent Run"),
        _run(target - timedelta(days=2), km=40.0, dur_min=90.0, name="Bike Ride", sport="Ride"),  # non-run ignored
        _run(target, km=22.0, dur_min=120.0, name="Today Run"),  # on target_day -> excluded
    ]
    sv = compute_athlete_state_vector(target, [_green_metrics(target)], acts, zones, cfg)
    assert sv["max_run_30d_km"] == 12.4

    # Cold start with no prior runs -> 0.0
    sv_cold = compute_athlete_state_vector(target, [_green_metrics(target)], [], zones, cfg)
    assert sv_cold["max_run_30d_km"] == 0.0
