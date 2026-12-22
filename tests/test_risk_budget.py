"""Unit tests for Phase 5 S1: inverse-logit risk budget, chronic capacity guardrail, and post-action evaluator."""

import statistics
import time
from datetime import date, timedelta

from backend.config import EngineConfig, VALID_RISK_TOLERANCES
from backend.injury_risk import (
    compute_load_risk_budget,
    evaluate_injury_risk,
    evaluate_post_action_injury_risk,
    risk_tolerance_volume_params,
)
from backend.recovery import RECOVERY_DEBT_LIMITS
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


def test_risk_tolerance_volume_params_monotonic_and_aliases():
    frandsen = [risk_tolerance_volume_params(k)["frandsen_max_ratio"] for k in VALID_RISK_TOLERANCES]
    lambdas = [risk_tolerance_volume_params(k)["lambda_risk"] for k in VALID_RISK_TOLERANCES]
    ramps = [risk_tolerance_volume_params(k)["max_weekly_ramp_pct"] for k in VALID_RISK_TOLERANCES]
    debts = [risk_tolerance_volume_params(k)["recovery_debt_limit"] for k in VALID_RISK_TOLERANCES]

    assert frandsen == sorted(frandsen) and len(set(frandsen)) == 5
    assert lambdas == sorted(lambdas, reverse=True) and len(set(lambdas)) == 5
    assert ramps == sorted(ramps) and len(set(ramps)) == 5
    assert debts == [RECOVERY_DEBT_LIMITS[k] for k in VALID_RISK_TOLERANCES]
    assert debts == sorted(debts) and len(set(debts)) == 5
    assert "k2_deload_trigger" not in risk_tolerance_volume_params("NORMAL")
    assert "max_build_streak" not in risk_tolerance_volume_params("NORMAL")

    assert risk_tolerance_volume_params("ultra_conservative") == risk_tolerance_volume_params("VERY_LOW")
    assert risk_tolerance_volume_params("balanced") == risk_tolerance_volume_params("NORMAL")
    assert risk_tolerance_volume_params("aggressive") == risk_tolerance_volume_params("VERY_HIGH")


def test_load_risk_budget_monotonic_and_biometric_coupling():
    m = _base_metrics()
    budgets = [
        compute_load_risk_budget(m, [m], EngineConfig(risk_tolerance=k))["remaining_load_logit_budget"]
        for k in VALID_RISK_TOLERANCES
    ]
    assert budgets == sorted(budgets) and budgets[0] < budgets[-1]

    cfg = EngineConfig(risk_tolerance="NORMAL")
    neutral = compute_load_risk_budget(_base_metrics(hrv_z=0.0), None, cfg)
    fresh = compute_load_risk_budget(_base_metrics(hrv_z=1.2), None, cfg)
    suppressed = compute_load_risk_budget(_base_metrics(hrv_z=-1.0, sleep_hours=5.2), None, cfg)
    assert fresh["remaining_load_logit_budget"] > neutral["remaining_load_logit_budget"]
    assert suppressed["remaining_load_logit_budget"] < neutral["remaining_load_logit_budget"]

    # Hard override zeroes remaining load budget
    injured = compute_load_risk_budget(_base_metrics(state_tag="INJURY"), None, cfg)
    assert injured["hard_override"] is True
    assert injured["remaining_load_logit_budget"] == 0.0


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


def test_post_action_injury_risk_efficiency_and_latency():
    cfg = EngineConfig(risk_tolerance="NORMAL")
    m = _base_metrics(prior_30d_max_run_km=16.0)
    tss_hist = (45.0, 0.0, 55.0, 40.0, 0.0, 50.0, 60.0)
    hi_hist = (0.0, 0.0, 3.0, 0.0, 0.0, 2.0, 0.0)
    run_hist = tuple([8.0, 0.0, 9.0, 7.0, 0.0, 8.0, 12.0] * 4)
    mech_hist = tuple([36.0, 0.0, 44.0, 32.0, 0.0, 38.0, 54.0] * 4)

    easy_z2 = evaluate_post_action_injury_risk(
        m, [m], cfg,
        action_km=10.0, action_tss=50.0, action_hi_km=0.0,
        prior_30d_max_km=16.0, tss_hist_7d=tss_hist, hi_km_hist_7d=hi_hist,
        run_km_hist_28d=run_hist, mech_hist_21d=mech_hist, planned_type="EASY_AEROBIC",
    )
    high_int = evaluate_post_action_injury_risk(
        m, [m], cfg,
        action_km=10.0, action_tss=82.0, action_hi_km=7.0,
        prior_30d_max_km=16.0, tss_hist_7d=tss_hist, hi_km_hist_7d=hi_hist,
        run_km_hist_28d=run_hist, mech_hist_21d=mech_hist, consec_hard_prev=1, planned_type="VO2MAX",
    )
    spike_lr = evaluate_post_action_injury_risk(
        m, [m], cfg,
        action_km=21.0, action_tss=120.0, action_hi_km=0.0,
        prior_30d_max_km=16.0, tss_hist_7d=tss_hist, hi_km_hist_7d=hi_hist,
        run_km_hist_28d=run_hist, mech_hist_21d=mech_hist, planned_type="LONG_RUN",
    )

    assert easy_z2["post_risk_pct"] < high_int["post_risk_pct"]
    assert easy_z2["post_risk_pct"] < spike_lr["post_risk_pct"]
    assert easy_z2["km_per_risk_pct"] > high_int["km_per_risk_pct"]
    assert easy_z2["km_per_risk_pct"] > spike_lr["km_per_risk_pct"]

    # Pure-Python latency check (< 0.5 ms median; typically ~0.04 ms)
    timings_ms = []
    for _ in range(100):
        t0 = time.perf_counter()
        evaluate_post_action_injury_risk(
            m, [m], cfg,
            action_km=10.0, action_tss=50.0, action_hi_km=0.0,
            prior_30d_max_km=16.0, tss_hist_7d=tss_hist, hi_km_hist_7d=hi_hist,
            run_km_hist_28d=run_hist, mech_hist_21d=mech_hist, planned_type="EASY_AEROBIC",
        )
        timings_ms.append((time.perf_counter() - t0) * 1000.0)
    assert statistics.median(timings_ms) < 0.5
