"""Unit tests for chronic capacity guardrail, volume params, and ADR-0011 budget removal."""

from datetime import date, timedelta

from backend.config import EngineConfig, VALID_RISK_TOLERANCES
import backend.injury_risk as IR
from backend.injury_risk import (
    evaluate_injury_risk,
    risk_tolerance_volume_params,
)
from backend.models import ActivityIn, WellnessDay
from backend.physiology import compute_daily_metrics
from backend.sanitizer import sanitize_activity


def _base_metrics(**overrides) -> dict:
    base = {
        "date": "2026-11-15",
        "state_tag": "NORMAL",
        "hrv_rmssd": 56.0,
        "hrv_z": 0.1,
        "hrv_cv": 3.0,
        "rhr_z": 0.0,
        "sleep_hours": 7.8,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "recent_spike_ratio": 1.0,
        "single_session_spike_ratio": 1.0,
        "foster_monotony_7d": 1.1,
        "high_intensity_share_7d": 0.12,
        "consecutive_hard_days": 0,
        "vol_ramp_2w_ratio": 1.05,
        "chronic_capacity_ratio": 1.0,
        "prior_365d_peak_wk_km": 60.0,
        "subjective_distress_score": 0.0,
        "heavy_strength_yesterday": False,
        "cardiac_cost_elevated": False,
        "pa_hr_valid_pct": None,
    }
    base.update(overrides)
    return base


def test_adr0011_budget_island_removed():
    assert not hasattr(IR, "compute_load_risk_budget")
    assert not hasattr(IR, "evaluate_post_action_injury_risk")
    assert not hasattr(IR, "_logit")
    res = evaluate_injury_risk(_base_metrics(), [_base_metrics()], EngineConfig())
    assert "load_budget" not in res
    assert res["is_calibrated"] is False


def test_risk_tolerance_volume_params_monotonic_and_aliases():
    frandsen = [risk_tolerance_volume_params(k)["frandsen_max_ratio"] for k in VALID_RISK_TOLERANCES]
    assert frandsen == sorted(frandsen) and len(set(frandsen)) == 5
    params = risk_tolerance_volume_params("NORMAL")
    for dead_key in ("lambda_risk", "max_weekly_ramp_pct", "recovery_debt_limit", "k2_deload_trigger", "max_build_streak"):
        assert dead_key not in params

    assert risk_tolerance_volume_params("ultra_conservative") == risk_tolerance_volume_params("VERY_LOW")
    assert risk_tolerance_volume_params("balanced") == risk_tolerance_volume_params("NORMAL")
    assert risk_tolerance_volume_params("aggressive") == risk_tolerance_volume_params("VERY_HIGH")


def test_chronic_capacity_guardrail_causal_and_thresholded():
    cfg = EngineConfig()
    # Missing or <= 1.12x contributes zero logit
    m_missing = _base_metrics()
    m_missing.pop("chronic_capacity_ratio", None)
    r_missing = evaluate_injury_risk(m_missing, None, cfg)
    r_safe = evaluate_injury_risk(_base_metrics(chronic_capacity_ratio=1.10), None, cfg)
    r_high = evaluate_injury_risk(_base_metrics(chronic_capacity_ratio=1.35), None, cfg)
    assert r_missing["risk_pct"] == r_safe["risk_pct"]
    assert r_high["risk_pct"] > r_safe["risk_pct"]
    assert any(d["key"] == "chronic_capacity_ratio" for d in r_high["drivers"])

    # Strictly causal in compute_daily_metrics(): cold start (<28 active days) stays 1.0,
    # steady build above prior 365d peak exceeds 1.12x.
    start = date(2026, 6, 1)
    wellness = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=56.0, rhr=50.0, sleep_hours=7.8) for i in range(65)]
    acts = []
    for i in range(65):
        d = start + timedelta(days=i)
        km = 5.0 if i < 37 else 12.0  # 35 km/wk uncoupled prior peak -> 84 km/wk surge
        acts.append(
            ActivityIn(
                activity_id=f"c_{i}",
                activity_date=d,
                sport_type="Run",
                name="Easy Run",
                duration_min=km * 5.5,
                distance_km=km,
                avg_hr=142.0,
                raw_tss=km * 5.5,
                time_in_zones_min={"Z2": km * 5.5},
            )
        )
    rows = compute_daily_metrics(wellness, [sanitize_activity(a, cfg) for a in acts], cfg)
    assert rows[10]["chronic_capacity_ratio"] == 1.0
    assert rows[27]["chronic_capacity_ratio"] == 1.0
    assert rows[-1]["chronic_capacity_ratio"] > 1.12
    assert rows[-1]["prior_365d_peak_wk_km"] >= 25.0
