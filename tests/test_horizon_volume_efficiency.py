"""Unit tests for Phase 5 S3: post-action marginal-risk MPC, volume branching, and Lagrangian objective."""

import time
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.horizon_optimizer import _phase_specificity_alpha, solve_14day_horizon
from backend.models import RaceGoal, SanitizedActivity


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


def _fixture_history(today: date, km_per_day: float = 8.0):
    dm = []
    acts = []
    for back in range(35, 0, -1):
        d = today - timedelta(days=back)
        is_rest = (back % 7 == 0)
        km = 0.0 if is_rest else km_per_day
        tss = 0.0 if is_rest else km * 5.8
        dm.append({
            "date": d.isoformat(),
            "state_tag": "NORMAL",
            "ctl": 45.0,
            "atl": 46.0,
            "mechanical_load": km * 4.5,
            "elevation_gain_m": 40.0 if not is_rest else 0.0,
            "elevation_loss_m": 40.0 if not is_rest else 0.0,
            "hrv_z": 0.1,
            "hrv_cv": 3.5,
            "rhr_z": 0.0,
            "sleep_hours": 7.8,
            "prior_30d_max_run_km": 16.0,
            "prior_365d_peak_wk_km": 55.0,
            "chronic_capacity_ratio": 0.95,
            "sys_acwr": 1.02,
            "mech_acwr": 1.0,
            "vert_acwr": 1.0,
            "loss_acwr": 1.0,
            "vol_ramp_2w_ratio": 1.04,
            "foster_monotony_7d": 1.3,
            "high_intensity_share_7d": 0.12,
            "rtr_gate_active": False,
            "post_race_recovery_active": False,
        })
        if not is_rest:
            acts.append(
                SanitizedActivity(
                    activity_id=f"a_{back}",
                    activity_date=d,
                    sport_type="Run",
                    name="Easy Run",
                    duration_min=km * 5.5,
                    distance_km=km,
                    sanitized_tss=tss,
                    mechanical_load=km * 4.5,
                    elevation_gain_m=40.0,
                    elevation_loss_m=40.0,
                )
            )
    sv = {
        "target_day": today.isoformat(),
        "max_run_30d_km": 16.0,
        "yesterday_run_km": km_per_day,
        "stimulus_recency": {
            "days_since_hard_or_long": 3, "days_since_long_run": 6, "days_since_high_intensity": 4,
            "days_since_threshold": 6, "days_since_vo2max": 10, "days_since_hills": 12,
            "days_since_tempo": 10, "days_since_strides": 4, "days_since_rest": 3, "days_since_mlr": 10,
        },
        "tid_7d": {"low_min": 210.0, "mod_min": 0.0, "high_min": 25.0, "low_pct": 89.4, "mod_pct": 0.0, "high_pct": 10.6, "total_run_min": 235.0},
        "fatigue_context": {"adaptive_deload_recommended": False, "last_quality_failed": False},
        "week_progress": {"target_km": 52.0, "completed_km": 0.0, "remaining_km": 52.0, "remaining_roles": ["AUTO", "PIN_SPEEDWORK", "AUTO", "AUTO", "PIN_LONG_RUN", "AUTO"]},
    }
    periodization = {
        "target_race_course_profile": "FLAT",
        "weeks": [
            {"week_num": 1, "start_date": (today - timedelta(days=today.weekday())).isoformat(), "phase": "Build", "target_km": 52.0, "target_vert_m": 0},
            {"week_num": 2, "start_date": (today - timedelta(days=today.weekday()) + timedelta(weeks=1)).isoformat(), "phase": "Build", "target_km": 55.0, "target_vert_m": 0},
            {"week_num": 3, "start_date": (today - timedelta(days=today.weekday()) + timedelta(weeks=2)).isoformat(), "phase": "Build", "target_km": 58.0, "target_vert_m": 0},
        ],
    }
    return dm, acts, sv, periodization


def test_horizon_emits_post_action_risk_efficiency_metrics_and_latency():
    today = date(2026, 11, 23)  # Monday
    dm, acts, sv, per = _fixture_history(today)
    cfg = EngineConfig(risk_tolerance="NORMAL")
    races = [RaceGoal(race_id="r1", name="City Marathon", race_date=today + timedelta(weeks=14), distance_km=42.2, priority="A")]

    t0 = time.perf_counter()
    res = solve_14day_horizon(
        today=today, zones_info=_zones(), cfg=cfg, daily_metrics=dm,
        sanitized_activities=acts, state_vector=sv, periodization=per,
        macrocycle_phase="Build", target_race_distance_km=42.2, races=races,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 150.0, f"Chained 14d MPC took {elapsed_ms:.1f}ms (budget <150ms)"

    s7 = res["summary_7d"]
    for key in (
        "day0_post_risk_pct",
        "day0_delta_risk_pct",
        "projected_7d_km",
        "projected_7d_peak_risk_pct",
        "projected_7d_monotony",
        "volume_per_risk_ratio",
        "risk_budget",
    ):
        assert key in s7
    assert s7["projected_7d_km"] > 20.0
    assert s7["volume_per_risk_ratio"] > 0.0
    assert "remaining_load_logit_budget" in s7["risk_budget"]

    # Post-action risk reflects actual day action load
    active_days = [d for d in res["days"][:7] if d["workout_type"] != "REST"]
    assert any(d["post_risk_pct"] > 0.0 for d in active_days)
    assert all("delta_risk_pct" in d for d in res["days"][:7])


def test_horizon_volume_scales_with_risk_tolerance_and_phase_alpha():
    today = date(2026, 11, 23)
    dm, acts, sv, per = _fixture_history(today)
    races = [RaceGoal(race_id="r1", name="City Marathon", race_date=today + timedelta(weeks=14), distance_km=42.2, priority="A")]

    res_low = solve_14day_horizon(
        today=today, zones_info=_zones(), cfg=EngineConfig(risk_tolerance="VERY_LOW"),
        daily_metrics=dm, sanitized_activities=acts, state_vector=sv, periodization=per,
        macrocycle_phase="Build", target_race_distance_km=42.2, races=races,
    )
    res_high = solve_14day_horizon(
        today=today, zones_info=_zones(), cfg=EngineConfig(risk_tolerance="VERY_HIGH"),
        daily_metrics=dm, sanitized_activities=acts, state_vector=sv, periodization=per,
        macrocycle_phase="Build", target_race_distance_km=42.2, races=races,
    )
    assert res_high["summary_7d"]["projected_7d_km"] >= res_low["summary_7d"]["projected_7d_km"]
    assert _phase_specificity_alpha("General Base") < _phase_specificity_alpha("Build") < _phase_specificity_alpha("Peak / Specific") < _phase_specificity_alpha("Taper")


def test_periodization_preserves_adr0008_0009_with_additive_risk_metadata():
    from backend.periodization import build_periodization_plan

    today = date(2026, 11, 23)
    race = RaceGoal(race_id="m_adr", name="City Marathon", race_date=today + timedelta(weeks=18), distance_km=42.2, priority="A")
    plan = build_periodization_plan([race], horizon_weeks=18, current_weekly_km=45.0, today=today)
    assert plan["recovery_model"] == "recovery_debt_v1"
    for wk in plan["weeks"]:
        assert "projected_risk_pct" in wk and wk["projected_risk_pct"] > 0.0
        assert "planned_max_run_km" in wk and wk["planned_max_run_km"] >= 0.0
        if wk.get("long_run_km"):
            assert wk["planned_max_run_km"] == round(float(wk["long_run_km"]), 1)
