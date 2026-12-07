"""Issue #9: anchor LT1 guardrails to active LT2, harden LT1 bracketing against drift outliers,
and evaluate Heat Acclimation on each YELLOW drift run's historical date."""
from datetime import date, timedelta

import pytest

import backend.hr_zones as HZ
from backend.config import EngineConfig, normalize_hr_test_anchors
from backend.hr_zones import estimate_candidate_lt1, evaluate_hr_zones_full
from backend.models import SanitizedActivity, WellnessDay

TODAY = date(2026, 7, 15)


def _run(act_id, day, avg_hr, pa_hr, duration_min=55.0, temp_c=12.0, dew_point_c=6.0, name="Steady Aerobic Run"):
    return SanitizedActivity(
        activity_id=act_id,
        activity_date=day,
        sport_type="Run",
        name=name,
        duration_min=duration_min,
        distance_km=10.0,
        elevation_gain_m=50.0,
        elevation_loss_m=50.0,
        avg_hr=avg_hr,
        max_hr=avg_hr + 12.0,
        avg_pace_sec_km=duration_min * 6.0,
        gap_sec_km=duration_min * 6.0,
        raw_tss=duration_min * 0.9,
        sanitized_tss=duration_min * 0.9,
        hr_tss=duration_min * 0.9,
        pa_hr_decoupling=pa_hr,
        temp_c=temp_c,
        dew_point_c=dew_point_c,
    )


def _cold_start_lt2(lt2=164):
    def _fake(**_kwargs):
        return {
            "lt2_bpm": lt2,
            "source": "COLD_START",
            "status": "COLD_START",
            "confidence": "LOW",
            "tier": 4,
            "is_stale": False,
            "is_formal_test": False,
            "anchor_date": None,
            "anchor_age_days": None,
            "provenance": f"{lt2} bpm cold-start fallback",
            "supporting_runs": [],
        }
    return _fake


def _well():
    return [WellnessDay(day=TODAY - timedelta(days=i), rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5) for i in range(10)]


def _easy_base_runs():
    # Cool, stable (< 5%) easy-base runs whose 85th percentile lands at 160 bpm
    hrs = [154.0, 156.0, 157.0, 158.0, 159.0, 160.0, 161.0]
    return [_run(f"b{i}", TODAY - timedelta(days=3 + i * 4), hr, 2.4) for i, hr in enumerate(hrs)]


def test_unclamped_empirical_lt1_is_160_against_182_anchor():
    cfg = EngineConfig(max_hr_default=195)
    res = estimate_candidate_lt1(_easy_base_runs(), {}, lt2_bpm=182, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=0.0)
    assert res["lt1_bpm"] == 160
    # ...while a cold-start 164 bpm LT2 candidate would clamp it down to 0.90 * 164 = 148
    res_cold = estimate_candidate_lt1(_easy_base_runs(), {}, lt2_bpm=164, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=0.0)
    assert res_cold["lt1_bpm"] == 148


@pytest.mark.parametrize("lock_kind", ["override", "confirmed"])
def test_locked_or_confirmed_lt2_anchors_empirical_lt1(monkeypatch, lock_kind):
    monkeypatch.setattr(HZ, "estimate_candidate_lt2", _cold_start_lt2(164))
    if lock_kind == "override":
        cfg = EngineConfig(max_hr_default=195, hr_zone_model="EMPIRICAL_LT1_LT2", lthr_override_bpm=182)
    else:
        cfg = EngineConfig(max_hr_default=195, hr_zone_model="EMPIRICAL_LT1_LT2", confirmed_lt2_bpm=182, lthr_source="CONFIRMED")
    res = evaluate_hr_zones_full(_easy_base_runs(), _well(), cfg, reference_date=TODAY, heat_acclimation_pct=0.0)
    assert res["lt2_bpm"] == 182
    assert res["candidate_lt1_bpm"] == 160
    assert res["lt1_bpm"] == 160


@pytest.mark.parametrize("lock_kind", ["override", "confirmed"])
def test_locked_or_confirmed_lt2_anchors_lab_lt1(monkeypatch, lock_kind):
    monkeypatch.setattr(HZ, "estimate_candidate_lt2", _cold_start_lt2(164))
    anchors = normalize_hr_test_anchors([{
        "id": "lab1",
        "test_date": (TODAY - timedelta(days=10)).isoformat(),
        "test_type": "LAB_LACTATE",
        "lt1_bpm": 162,
    }])
    kw = {"lthr_override_bpm": 182} if lock_kind == "override" else {"confirmed_lt2_bpm": 182, "lthr_source": "CONFIRMED"}
    cfg = EngineConfig(max_hr_default=195, hr_zone_model="EMPIRICAL_LT1_LT2", hr_test_anchors=anchors, **kw)
    res = evaluate_hr_zones_full(_easy_base_runs()[:2], _well(), cfg, reference_date=TODAY, heat_acclimation_pct=0.0)
    assert res["lt2_bpm"] == 182
    assert res["candidate_lt1_bpm"] == 162
    assert res["lt1_bpm"] == 162


def test_credible_unlocked_lt2_upgrade_still_proposes_coordinated_lt1():
    cfg = EngineConfig(
        max_hr_default=198, resting_hr_default=48, hr_zone_model="EMPIRICAL_LT1_LT2",
        confirmed_lt1_bpm=145, confirmed_lt2_bpm=172, lt1_source="CONFIRMED", lthr_source="CONFIRMED",
    )
    acts = [_run(f"s{i}", TODAY - timedelta(days=5 + i * 7), 158.0 + i, 2.2) for i in range(4)]
    curves = [{"window_days": 90, "duration_sec": 1200, "bpm": 190.0, "fetched_date": TODAY.isoformat()}]  # LT2 180
    res = evaluate_hr_zones_full(acts, _well(), cfg, hr_curve_points=curves, reference_date=TODAY, heat_acclimation_pct=0.0)
    prop = res["pending_proposal"]
    assert prop["has_proposal"] is True
    assert prop["proposed_lt2_bpm"] == 180
    # LT1 guardrails follow the credible 180 bpm candidate (0.90 * 180 = 162), not the 172 confirmed baseline (155)
    assert prop["proposed_lt1_bpm"] > 155


def test_isolated_mid_z2_drift_outliers_do_not_collapse_lt1():
    cfg = EngineConfig(max_hr_default=195)
    stable = [_run(f"st{i}", TODAY - timedelta(days=2 + i * 3), 150.0 + i, 2.5) for i in range(12)]  # 150..161
    outliers = [
        _run("fatigued1", TODAY - timedelta(days=9), 152.0, 6.8),
        _run("dehydrated1", TODAY - timedelta(days=20), 154.0, 7.1),
    ]
    res = estimate_candidate_lt1(stable + outliers, {}, lt2_bpm=182, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=0.0)
    assert res["filter_diagnostics"]["excluded_drift_outliers"] == 2
    assert res["lt1_bpm"] >= 159
    # Without the outliers the result is identical
    clean = estimate_candidate_lt1(stable, {}, lt2_bpm=182, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=0.0)
    assert res["lt1_bpm"] == clean["lt1_bpm"]


def test_genuine_drift_ceiling_is_kept_as_bracket():
    cfg = EngineConfig(max_hr_default=195)
    stable = [_run(f"st{i}", TODAY - timedelta(days=2 + i * 3), 148.0 + i, 2.5) for i in range(8)]  # 148..155
    drift = [_run(f"dr{i}", TODAY - timedelta(days=4 + i * 5), 158.0 + i, 6.5) for i in range(3)]
    res = estimate_candidate_lt1(stable + drift, {}, lt2_bpm=182, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=0.0)
    assert res["status"] == "BRACKETED"
    assert res["filter_diagnostics"]["excluded_drift_outliers"] == 0
    assert res["lt1_bpm"] <= 156


def test_unacclimated_spring_yellow_drift_not_promoted_in_summer():
    cfg = EngineConfig(max_hr_default=195)
    # Mid-summer: 14 daily short (40m) YELLOW heat runs build current HA >= 80% (too short to qualify for LT1)
    summer_heat = [
        _run(f"hot{i}", TODAY - timedelta(days=i), 140.0, 3.0, duration_min=40.0, temp_c=26.0, dew_point_c=19.0)
        for i in range(14)
    ]
    cool_stable = [_run(f"cs{i}", TODAY - timedelta(days=20 + i * 6), 150.0 + i, 2.4) for i in range(3)]
    # Spring heat-shock (unacclimated) YELLOW drift runs ~100 days ago
    spring_drift = [
        _run(f"spring{i}", TODAY - timedelta(days=100 + i * 9), 151.0 + i, 7.0, temp_c=26.0, dew_point_c=19.0)
        for i in range(2)
    ]
    acts = summer_heat + cool_stable + spring_drift
    from backend.physiology import compute_heat_acclimation
    assert compute_heat_acclimation(acts, ref_day=TODAY)["acclimation_pct"] >= 80.0

    res = estimate_candidate_lt1(acts, {}, lt2_bpm=182, cfg=cfg, ref_date=TODAY)
    d = res["filter_diagnostics"]
    assert d["acclimated_yellow_included"] == 0
    assert d["excluded_hot_drift"] == 2
    assert res["lt1_tier"] != "HEAT_ACCLIMATED_180D"

    # Explicit caller-injected acclimation keeps overriding (unit-test seam preserved)
    res_inj = estimate_candidate_lt1(acts, {}, lt2_bpm=182, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=90.0)
    assert res_inj["filter_diagnostics"]["acclimated_yellow_included"] == 2
