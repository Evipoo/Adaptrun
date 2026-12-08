from datetime import date, timedelta
from pathlib import Path

import pytest

from backend.config import EngineConfig
from backend.models import ActivityIn
from backend.periodization import (
    _advance_recency,
    build_14day_schedule,
    build_training_calendar,
)
from backend.physiology import estimate_lthr_and_zones
from backend.planner import (
    build_prescription_record,
    build_structured_workout,
    evaluate_daily_adaptation,
)
from backend.sanitizer import sanitize_activity
from backend.selector import (
    allocate_day_target_km,
    compute_athlete_state_vector,
    estimate_workout_load_and_tid,
    select_optimal_workout,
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


def _equal_recency_state(
    day: date,
    *,
    days_since_long_run: int = 4,
    days_since_mlr: int = 10,
    days_since_high: int = 5,
    days_since_thr: int = 7,
    days_since_vo2: int = 7,
    days_since_tempo: int = 7,
    days_since_hills: int = 7,
    days_since_strides: int = 5,
    max_run_30d_km: float = 24.0,
    week_target_km: float = 70.0,
    completed_km: float = 12.0,
    remaining_roles=None,
    adaptive_deload: bool = False,
) -> dict:
    rem_roles = remaining_roles if remaining_roles is not None else ["AUTO", "PIN_EASY", "AUTO", "PIN_LONG_RUN", "PIN_EASY"]
    return {
        "target_day": day.isoformat(),
        "max_run_30d_km": max_run_30d_km,
        "yesterday_run_km": 0.0,
        "prev_week_phase": "Build",
        "week_progress": {
            "week_start": (day - timedelta(days=day.weekday())).isoformat(),
            "completed_km": completed_km,
            "target_km": week_target_km,
            "remaining_km": max(0.0, round(week_target_km - completed_km, 1)),
            "completed_vert_m": 0,
            "target_vert_m": 0,
            "completed_loss_m": 0,
            "target_loss_m": 0,
            "remaining_run_days": len(rem_roles),
            "remaining_roles": rem_roles,
            "b2b_week_eligible": False,
            "b2b_reserved": False,
            "pct_complete": round((completed_km / week_target_km) * 100.0, 1) if week_target_km else 0.0,
        },
        "stimulus_recency": {
            "days_since_long_run": days_since_long_run,
            "days_since_mlr": days_since_mlr,
            "long_run_threshold_min": 75.0,
            "days_since_high_intensity": days_since_high,
            "days_since_threshold": days_since_thr,
            "days_since_vo2max": days_since_vo2,
            "days_since_hills": days_since_hills,
            "days_since_tempo": days_since_tempo,
            "days_since_strides": days_since_strides,
            "days_since_hard_or_long": min(days_since_long_run, days_since_high),
            "days_since_rest": 2,
        },
        "tid_7d": {"low_pct": 85.0, "mod_pct": 10.0, "high_pct": 5.0, "total_run_min": 240.0},
        "tid_14d": {"low_pct": 85.0, "mod_pct": 10.0, "high_pct": 5.0, "total_run_min": 480.0},
        "fatigue_context": {
            "hrv_z": 0.3,
            "hrv_cv": 5.0,
            "rhr_z": 0.0,
            "sleep_hours": 7.8,
            "sys_acwr": 1.0,
            "mech_acwr": 1.0,
            "ctl": 58.0,
            "heavy_strength_yesterday": False,
            "pa_hr_valid_pct": 2.0,
            "rtr_gate_active": False,
            "state_tag": "NORMAL",
            "adaptive_deload_recommended": adaptive_deload,
            "last_quality_failed": False,
        },
    }


def _score_map(ad: dict) -> dict:
    return {item["workout_type"]: item["score"] for item in ad["selection_rationale"]["score_breakdown"]}


# ---------------------------------------------------------------------------
# 1. Distance-aware Pyramidal BUILD weights
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dist_km", [35.0, 42.2, 56.0, 90.0])
def test_pyramidal_build_marathon_ultra_prioritizes_threshold_and_tempo_over_vo2max(dist_km):
    tuesday = date(2026, 11, 24)  # weekday 1
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "PIN_EASY", "max_duration_min": 50},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
            "2": {"role": "AUTO", "max_duration_min": 75},
            "3": {"role": "PIN_EASY", "max_duration_min": 50},
            "4": {"role": "AUTO", "max_duration_min": 50},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "PIN_EASY", "max_duration_min": 50},
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(tuesday)
    sv = _equal_recency_state(tuesday, days_since_thr=7, days_since_tempo=7, days_since_vo2=7, days_since_hills=7)

    ad = select_optimal_workout(
        tuesday, sv, m, [m], zones, cfg,
        target_race_distance_km=dist_km,
        macrocycle_phase="Build",
        week_target_km=75.0,
    )
    scores = _score_map(ad)
    assert ad["adapted_type"] == "THRESHOLD"
    assert scores["THRESHOLD"] > scores["TEMPO_Z3"] > scores["VO2MAX"]
    assert scores["THRESHOLD"] - scores["VO2MAX"] == pytest.approx(10.0)
    assert scores["TEMPO_Z3"] - scores["VO2MAX"] == pytest.approx(8.0)


@pytest.mark.parametrize("dist_km", [10.0, 21.1, 34.9])
def test_shorter_distance_build_preserves_existing_vo2max_weights(dist_km):
    tuesday = date(2026, 11, 24)
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "PIN_EASY", "max_duration_min": 50},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
            "2": {"role": "AUTO", "max_duration_min": 75},
            "3": {"role": "PIN_EASY", "max_duration_min": 50},
            "4": {"role": "AUTO", "max_duration_min": 50},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150},
            "6": {"role": "PIN_EASY", "max_duration_min": 50},
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(tuesday)
    sv = _equal_recency_state(tuesday, days_since_thr=7, days_since_tempo=7, days_since_vo2=7, days_since_hills=7)

    ad = select_optimal_workout(
        tuesday, sv, m, [m], zones, cfg,
        target_race_distance_km=dist_km,
        macrocycle_phase="Build",
        week_target_km=55.0,
    )
    scores = _score_map(ad)
    assert ad["adapted_type"] == "THRESHOLD"
    assert scores["VO2MAX"] > scores["TEMPO_Z3"]
    assert scores["THRESHOLD"] - scores["VO2MAX"] == pytest.approx(4.0)
    assert scores["VO2MAX"] - scores["TEMPO_Z3"] == pytest.approx(4.0)


def test_marathon_build_vo2max_retains_periodic_rotation_eligibility():
    tuesday = date(2026, 11, 24)
    cfg = EngineConfig(
        day_constraints={
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(tuesday)
    # Threshold & Tempo done recently; VO2max overdue -> rotation recency (+10) lifts VO2MAX
    sv = _equal_recency_state(
        tuesday,
        days_since_high=3,
        days_since_thr=1,
        days_since_tempo=1,
        days_since_hills=1,
        days_since_vo2=14,
    )
    ad = select_optimal_workout(
        tuesday, sv, m, [m], zones, cfg,
        target_race_distance_km=42.2,
        macrocycle_phase="Build",
        week_target_km=75.0,
    )
    scores = _score_map(ad)
    assert "VO2MAX" in scores
    assert scores["VO2MAX"] >= scores["TEMPO_Z3"]


# ---------------------------------------------------------------------------
# 2. Midweek MEDIUM_LONG_RUN (MLR) eligibility & spacing gates
# ---------------------------------------------------------------------------

def _midweek_cfg(wed_role="PIN_EASY", wed_cap=75, thu_role="AUTO"):
    return EngineConfig(
        day_constraints={
            "0": {"role": "PIN_EASY", "max_duration_min": 50},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 65},
            "2": {"role": wed_role, "max_duration_min": wed_cap},
            "3": {"role": thu_role, "max_duration_min": 50},
            "4": {"role": "PIN_EASY", "max_duration_min": 45},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "PIN_EASY", "max_duration_min": 50},
        }
    )


@pytest.mark.parametrize("wed_role", ["AUTO", "PIN_EASY"])
@pytest.mark.parametrize("phase", ["Base", "Build", "Peak"])
def test_mlr_selected_on_eligible_midweek_day_and_sizes_60_to_80m(wed_role, phase):
    wednesday = date(2026, 11, 25)  # weekday 2
    cfg = _midweek_cfg(wed_role=wed_role, wed_cap=80, thu_role="AUTO")
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(wednesday)
    # Day after Tuesday speedwork (days_since_high=1), 4d after Saturday long run, 10d since MLR
    sv = _equal_recency_state(
        wednesday,
        days_since_long_run=4,
        days_since_mlr=10,
        days_since_high=1,
        week_target_km=72.0,
        completed_km=16.0,
    )
    ad = select_optimal_workout(
        wednesday, sv, m, [m], zones, cfg,
        target_race_distance_km=42.2,
        macrocycle_phase=phase,
        week_target_km=72.0,
    )
    assert ad["adapted_type"] == "MEDIUM_LONG_RUN"
    assert 60 <= ad["workout"]["duration_min"] <= 80
    assert ad["selection_rationale"]["pin_honored"] is True


def test_mlr_eligibility_gates_block_when_violated():
    wednesday = date(2026, 11, 25)
    zones = estimate_lthr_and_zones([], [], EngineConfig())
    m = _green_metrics(wednesday)

    def run_case(cfg=None, sv_kw=None, dist_km=42.2, phase="Build", m_ov=None):
        c = cfg or _midweek_cfg(wed_role="PIN_EASY", wed_cap=80, thu_role="AUTO")
        sv = _equal_recency_state(wednesday, **(sv_kw or {"days_since_long_run": 4, "days_since_mlr": 10, "days_since_high": 1}))
        met = _green_metrics(wednesday, **(m_ov or {}))
        return select_optimal_workout(
            wednesday, sv, met, [met], zones, c,
            target_race_distance_km=dist_km,
            macrocycle_phase=phase,
            week_target_km=72.0,
        )

    # 1. Distance < 21.1 km
    ad_10k = run_case(dist_km=10.0)
    assert ad_10k["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "MEDIUM_LONG_RUN" in ad_10k["selection_rationale"]["blocked_candidates"]

    # 2. Taper & Recovery & Deload
    for ph in ("Taper", "Recovery", "Build (Deload)"):
        ad_ph = run_case(phase=ph)
        assert ad_ph["adapted_type"] != "MEDIUM_LONG_RUN"
        assert "MEDIUM_LONG_RUN" in ad_ph["selection_rationale"]["blocked_candidates"]

    # 3. Adaptive deload
    ad_ad = run_case(sv_kw={"days_since_long_run": 4, "days_since_mlr": 10, "days_since_high": 1, "adaptive_deload": True})
    assert ad_ad["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "MEDIUM_LONG_RUN" in ad_ad["selection_rationale"]["blocked_candidates"]

    # 4. Day cap < 60m
    ad_cap = run_case(cfg=_midweek_cfg(wed_role="PIN_EASY", wed_cap=55))
    assert ad_cap["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "60m" in ad_cap["selection_rationale"]["blocked_candidates"]["MEDIUM_LONG_RUN"]

    # 5. < 48h from Long Run (days_since_long_run == 1)
    ad_lr = run_case(sv_kw={"days_since_long_run": 1, "days_since_mlr": 10, "days_since_high": 4})
    assert ad_lr["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "48h" in ad_lr["selection_rationale"]["blocked_candidates"]["MEDIUM_LONG_RUN"]

    # 6. Weekly limit: days_since_mlr < 6
    ad_rec = run_case(sv_kw={"days_since_long_run": 4, "days_since_mlr": 5, "days_since_high": 1})
    assert ad_rec["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "6d" in ad_rec["selection_rationale"]["blocked_candidates"]["MEDIUM_LONG_RUN"]

    # 7. Tomorrow is PIN_LONG_RUN or PIN_SPEEDWORK
    for nxt_role in ("PIN_LONG_RUN", "PIN_SPEEDWORK"):
        ad_nxt = run_case(cfg=_midweek_cfg(wed_role="PIN_EASY", wed_cap=80, thu_role=nxt_role))
        assert ad_nxt["adapted_type"] != "MEDIUM_LONG_RUN"
        assert nxt_role in ad_nxt["selection_rationale"]["blocked_candidates"]["MEDIUM_LONG_RUN"]

    # 8. Caution readiness (hrv_z = -1.2 -> severity 1)
    ad_caut = run_case(m_ov={"hrv_z": -1.2})
    assert ad_caut["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "Caution" in ad_caut["selection_rationale"]["blocked_candidates"]["MEDIUM_LONG_RUN"]

    # 9. Red readiness (state_tag = ILLNESS -> severity 2)
    ad_red = run_case(m_ov={"state_tag": "ILLNESS"})
    assert ad_red["adapted_type"] == "REST"
    assert "MEDIUM_LONG_RUN" in ad_red["selection_rationale"]["blocked_candidates"]

    # 10. RTR gate active
    ad_rtr = run_case(m_ov={"rtr_gate_active": True, "rtr_day": 2, "rtr_total_days": 7, "rtr_volume_cap_pct": 0.5})
    assert ad_rtr["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "Return-to-Run" in ad_rtr["selection_rationale"]["blocked_candidates"]["MEDIUM_LONG_RUN"]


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

def test_mlr_respects_proactive_frandsen_30d_cap():
    wednesday = date(2026, 11, 25)
    cfg = _midweek_cfg(wed_role="PIN_EASY", wed_cap=80, thu_role="AUTO")
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(wednesday)
    # 30d longest run = 9.0 km -> cap = max(10.0, 9.0 * 1.15) = 10.35 km (~55m at Z2)
    sv = _equal_recency_state(
        wednesday,
        days_since_long_run=4,
        days_since_mlr=10,
        days_since_high=1,
        max_run_30d_km=9.0,
        week_target_km=72.0,
        completed_km=16.0,
    )
    ad = select_optimal_workout(
        wednesday, sv, m, [m], zones, cfg,
        target_race_distance_km=42.2,
        macrocycle_phase="Build",
        week_target_km=72.0,
    )
    assert ad["adapted_type"] == "MEDIUM_LONG_RUN"
    scaling = ad["workout"]["scaling"]
    assert scaling["frandsen_cap_applied"] is True
    assert ad["workout"]["duration_min"] < scaling["frandsen_uncapped_min"]
    assert any("Frandsen" in t for t in ad["triggers"])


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


def test_mlr_allocate_day_target_km_and_estimate_load_tid():
    # Weight 0.22, max_share 0.26
    wp = {
        "target_km": 70.0,
        "remaining_km": 60.0,
        "remaining_roles": ["PIN_EASY", "AUTO", "PIN_LONG_RUN"],
    }
    alloc = allocate_day_target_km("MEDIUM_LONG_RUN", wp)
    # raw = 60 * (0.22 / (0.22 + 0.16 + 0.32)) = 18.86, clamped to 0.26 * 70 = 18.2 km
    assert alloc == pytest.approx(18.2, abs=0.1)

    # Low remaining weekly budget blocks MLR in selector
    wednesday = date(2026, 11, 25)
    cfg = _midweek_cfg(wed_role="PIN_EASY", wed_cap=80, thu_role="AUTO")
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(wednesday)
    sv_tight = _equal_recency_state(
        wednesday,
        days_since_long_run=4,
        days_since_mlr=10,
        days_since_high=1,
        week_target_km=50.0,
        completed_km=45.0,
    )
    ad_tight = select_optimal_workout(
        wednesday, sv_tight, m, [m], zones, cfg,
        target_race_distance_km=42.2,
        macrocycle_phase="Build",
        week_target_km=50.0,
    )
    assert ad_tight["adapted_type"] != "MEDIUM_LONG_RUN"
    assert "Weekly budget cap" in ad_tight["selection_rationale"]["blocked_candidates"]["MEDIUM_LONG_RUN"]

    # estimate_workout_load_and_tid: ~90% low / 10% mod / 0% high
    tss, mech, (low_m, mod_m, high_m) = estimate_workout_load_and_tid("MEDIUM_LONG_RUN", 70.0)
    assert tss > 0 and mech > 0
    assert low_m == pytest.approx(63.0, abs=0.1)
    assert mod_m == pytest.approx(7.0, abs=0.1)
    assert high_m == 0.0


# ---------------------------------------------------------------------------
# 4. State tracking, 14-day schedule & calendar integration
# ---------------------------------------------------------------------------

def test_state_vector_tracks_days_since_mlr_without_resetting_long_run():
    today = date(2026, 11, 27)  # Friday
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(today)
    acts = [
        sanitize_activity(ActivityIn(
            activity_id="lr_sat", activity_date=today - timedelta(days=6), sport_type="Run",
            name="Aerobic Long Run (130m)", duration_min=130.0, distance_km=23.5, avg_hr=145,
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="mlr_wed", activity_date=today - timedelta(days=2), sport_type="Run",
            name="Medium-Long Run (75m • Build)", duration_min=75.0, distance_km=14.2, avg_hr=144,
        ), cfg),
    ]
    sv = compute_athlete_state_vector(today, [m], acts, zones, cfg, target_race_distance_km=42.2, macrocycle_phase="Build")
    assert sv["stimulus_recency"]["days_since_mlr"] == 2
    assert sv["stimulus_recency"]["days_since_long_run"] == 6

    rec_next = _advance_recency(sv["stimulus_recency"], "MEDIUM_LONG_RUN")
    assert rec_next["days_since_mlr"] == 1
    assert rec_next["days_since_long_run"] == 7


def test_14day_schedule_and_calendar_limit_mlr_to_once_per_week_within_budget():
    monday = date(2026, 11, 23)
    cfg = EngineConfig(
        day_constraints={
            "0": {"role": "PIN_EASY", "max_duration_min": 50},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 70},
            "2": {"role": "AUTO", "max_duration_min": 80},
            "3": {"role": "PIN_EASY", "max_duration_min": 75},
            "4": {"role": "PIN_EASY", "max_duration_min": 45},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "PIN_EASY", "max_duration_min": 50},
        }
    )
    zones = estimate_lthr_and_zones([], [], cfg)
    m = _green_metrics(monday)
    prior_lr = sanitize_activity(ActivityIn(
        activity_id="lr_prev", activity_date=monday - timedelta(days=2), sport_type="Run",
        name="Aerobic Long Run (125m)", duration_min=125.0, distance_km=22.5, avg_hr=144,
    ), cfg)
    sv = compute_athlete_state_vector(
        monday, [m], [prior_lr], zones, cfg,
        week_target_km=72.0, target_race_distance_km=42.2, macrocycle_phase="Build",
    )
    today_ad = select_optimal_workout(
        monday, sv, m, [m], zones, cfg,
        target_race_distance_km=42.2, macrocycle_phase="Build", week_target_km=72.0,
    )

    periodization = {
        "weeks": [
            {"week_start": monday.isoformat(), "phase": "Build", "target_km": 72.0},
            {"week_start": (monday + timedelta(days=7)).isoformat(), "phase": "Build", "target_km": 75.0},
        ],
        "target_race_terrain": "ROAD",
        "target_race_course_profile": "FLAT",
    }

    sched = build_14day_schedule(
        today_adaptation=today_ad,
        zones_info=zones,
        modality="HYBRID",
        current_ctl=58.0,
        target_race_distance_km=42.2,
        macrocycle_phase="Build",
        cfg=cfg,
        daily_metrics=[m],
        sanitized_activities=[prior_lr],
        state_vector=sv,
        start_day=monday,
        periodization=periodization,
    )
    assert len(sched) == 14
    mlr_indices = [i for i, d in enumerate(sched) if d["workout_type"] == "MEDIUM_LONG_RUN"]
    assert len(mlr_indices) >= 1
    # At most once per week (minimum 6 days between any two MLRs)
    for a, b in zip(mlr_indices, mlr_indices[1:]):
        assert (b - a) >= 6
    # Never placed on Friday (before Sat PIN_LONG_RUN) or Monday (before Tue PIN_SPEEDWORK)
    for idx in mlr_indices:
        assert sched[idx]["weekday"] not in ("Mon", "Fri", "Sat")
        assert 60 <= sched[idx]["duration_min"] <= 80

    cal = build_training_calendar(
        today_adaptation=today_ad,
        zones_info=zones,
        modality="HYBRID",
        current_ctl=58.0,
        target_race_distance_km=42.2,
        macrocycle_phase="Build",
        cfg=cfg,
        daily_metrics=[m],
        sanitized_activities=[prior_lr],
        state_vector=sv,
        start_day=monday,
        weeks=2,
        past_weeks=0,
        periodization=periodization,
    )
    for wk in cal["weeks"][:2]:
        mlr_in_wk = [d for d in wk["days"] if d["workout_type"] == "MEDIUM_LONG_RUN"]
        assert len(mlr_in_wk) <= 1
        # Weekly km budget conserved (within +/- 15% of weekly target)
        planned_km = sum(float(d.get("estimated_km") or 0.0) for d in wk["days"])
        assert planned_km <= float(wk["target_km"]) * 1.15


def test_frontend_files_handle_medium_long_run():
    root = Path(__file__).resolve().parents[1]
    assert "MEDIUM_LONG_RUN" in (root / "frontend" / "index.html").read_text()
    cal_js = (root / "frontend" / "js" / "calendar.js").read_text()
    assert 'MEDIUM_LONG_RUN: "MLR"' in cal_js
    assert 'wtUp === "MEDIUM_LONG_RUN"' in cal_js
    assert "MEDIUM_LONG_RUN" in (root / "frontend" / "js" / "state.js").read_text()
    assert "MEDIUM_LONG_RUN" in (root / "frontend" / "js" / "plan.js").read_text()
