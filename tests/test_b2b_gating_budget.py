"""Regression tests for GitHub Issue #15:
B2B_FATIGUE_RUN minimum weekly volume gate, Build Week 1 deferral,
2-day weekend share cap (<=50% week_target_km with 70m floor fallback),
upfront weekly km budget reservation, and calendar/14d schedule consistency.
"""

from datetime import date, timedelta
from typing import List

from backend.config import EngineConfig
from backend.models import ActivityIn, RaceGoal
from backend.periodization import (
    _estimate_workout_distance_km,
    build_14day_schedule,
    build_training_calendar,
    get_prev_week_phase_for_date,
)
from backend.planner import build_structured_workout
from backend.sanitizer import sanitize_activity
from backend.selector import (
    allocate_day_target_km,
    compute_athlete_state_vector,
    compute_week_progress,
    select_optimal_workout,
)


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


def _ultra_cfg() -> EngineConfig:
    """5-day/week ultra schedule: Mon Rest, Tue Speedwork, Wed Auto, Thu Speedwork, Fri Easy, Sat Long Run, Sun Auto (180m)."""
    cfg = EngineConfig()
    cfg.day_constraints = {
        "0": {"role": "UNAVAILABLE", "max_duration_min": 0},
        "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 90},
        "2": {"role": "AUTO", "max_duration_min": 75},
        "3": {"role": "PIN_SPEEDWORK", "max_duration_min": 90},
        "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
        "5": {"role": "PIN_LONG_RUN", "max_duration_min": 210},
        "6": {"role": "AUTO", "max_duration_min": 180},
    }
    return cfg


def _green_metrics(day: date, ctl: float = 65.0) -> dict:
    return {
        "date": day.isoformat(),
        "state_tag": "NORMAL",
        "hrv_z": 0.1,
        "hrv_cv": 5.0,
        "rhr_z": 0.0,
        "sys_acwr": 1.15,
        "mech_acwr": 1.10,
        "vert_acwr": 1.0,
        "loss_acwr": 1.0,
        "ctl": ctl,
        "atl": ctl * 1.10,
        "ctl_ramp_7d": 2.0,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False,
        "pa_hr_valid_pct": 2.0,
        "sleep_hours": 8.0,
    }


def _sat_long_run_activity(sun: date, cfg: EngineConfig, dist_km: float, dur_min: float = 120.0) -> list:
    return [
        sanitize_activity(
            ActivityIn(
                activity_id="sat_lr",
                activity_date=sun - timedelta(days=1),
                sport_type="Run",
                name="Long Run",
                duration_min=dur_min,
                distance_km=dist_km,
                avg_hr=144.0,
            ),
            cfg,
        )
    ]


def test_b2b_blocked_below_minimum_weekly_volume_and_falls_back_to_easy():
    """AC1: B2B_FATIGUE_RUN is blocked when week_target_km < 60.0 with a clear rationale."""
    cfg = _ultra_cfg()
    zones = _sample_zones()
    sun = date(2026, 6, 7)  # Sunday
    assert sun.weekday() == 6

    acts = _sat_long_run_activity(sun, cfg, dist_km=13.9, dur_min=90.0)
    m = _green_metrics(sun, ctl=45.0)
    sv = compute_athlete_state_vector(
        sun, [m], acts, zones, cfg,
        week_target_km=48.2,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        prev_week_phase="Build",
    )
    ad = select_optimal_workout(
        sun, sv, m, [m], zones, cfg,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        week_target_km=48.2,
        prev_week_phase="Build",
    )

    assert ad["adapted_type"] in ("EASY_AEROBIC", "EASY_STRIDES")
    blocked = ad["selection_rationale"]["blocked_candidates"]
    assert "B2B_FATIGUE_RUN" in blocked
    assert "48.2" in blocked["B2B_FATIGUE_RUN"] and "60" in blocked["B2B_FATIGUE_RUN"]

    # Boundary check: 59.9 km still blocked
    sv_59 = compute_athlete_state_vector(
        sun, [m], acts, zones, cfg,
        week_target_km=59.9,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        prev_week_phase="Build",
    )
    ad_59 = select_optimal_workout(
        sun, sv_59, m, [m], zones, cfg,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        week_target_km=59.9,
        prev_week_phase="Build",
    )
    assert ad_59["adapted_type"] != "B2B_FATIGUE_RUN"
    assert "59.9" in ad_59["selection_rationale"]["blocked_candidates"]["B2B_FATIGUE_RUN"]


def test_b2b_deferred_out_of_build_week_1_from_base():
    """Build Week 1 transitioning directly from Base defers B2B_FATIGUE_RUN even when week_target_km >= 60."""
    cfg = _ultra_cfg()
    zones = _sample_zones()
    sun = date(2026, 6, 7)
    acts = _sat_long_run_activity(sun, cfg, dist_km=20.0, dur_min=110.0)
    m = _green_metrics(sun, ctl=60.0)

    # Build W1 directly after General Prep (Base) -> blocked & not reserved
    sv_w1 = compute_athlete_state_vector(
        sun, [m], acts, zones, cfg,
        week_target_km=75.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        prev_week_phase="General Prep",
    )
    assert sv_w1["week_progress"]["b2b_week_eligible"] is False
    assert sv_w1["week_progress"]["b2b_reserved"] is False

    ad_w1 = select_optimal_workout(
        sun, sv_w1, m, [m], zones, cfg,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        week_target_km=75.0,
        prev_week_phase="General Prep",
    )
    assert ad_w1["adapted_type"] in ("EASY_AEROBIC", "EASY_STRIDES")
    blocked_msg = ad_w1["selection_rationale"]["blocked_candidates"]["B2B_FATIGUE_RUN"]
    assert "Build Week 1" in blocked_msg and "Base" in blocked_msg

    # Build W2 (prev_week_phase="Build") -> unlocks B2B_FATIGUE_RUN
    sv_w2 = compute_athlete_state_vector(
        sun, [m], acts, zones, cfg,
        week_target_km=75.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        prev_week_phase="Build",
    )
    assert sv_w2["week_progress"]["b2b_week_eligible"] is True
    assert sv_w2["week_progress"]["b2b_reserved"] is True

    ad_w2 = select_optimal_workout(
        sun, sv_w2, m, [m], zones, cfg,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        week_target_km=75.0,
        prev_week_phase="Build",
    )
    assert ad_w2["adapted_type"] == "B2B_FATIGUE_RUN"


def test_upfront_budget_reservation_weights_b2b_slot_and_reduces_midweek_spend():
    """AC2: Eligible ultra Build/Peak weeks reserve Sunday B2B weight (0.24) upfront in compute_week_progress."""
    cfg = _ultra_cfg()
    tue = date(2026, 6, 2)  # Tuesday of the week
    assert tue.weekday() == 1

    wp_eligible = compute_week_progress(
        tue, [], cfg,
        week_target_km=80.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        prev_week_phase="Build",
    )
    wp_non_ultra = compute_week_progress(
        tue, [], cfg,
        week_target_km=80.0,
        target_race_distance_km=21.1,
        macrocycle_phase="Build",
        prev_week_phase="Build",
    )
    wp_low_vol = compute_week_progress(
        tue, [], cfg,
        week_target_km=48.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Build",
        prev_week_phase="Build",
    )

    assert wp_eligible["b2b_week_eligible"] is True
    assert wp_eligible["b2b_reserved"] is True
    assert wp_eligible["remaining_roles"][-1] == "B2B_SLOT"

    assert wp_non_ultra["b2b_week_eligible"] is False
    assert "B2B_SLOT" not in wp_non_ultra["remaining_roles"]

    assert wp_low_vol["b2b_week_eligible"] is False
    assert "B2B_SLOT" not in wp_low_vol["remaining_roles"]

    # Midweek quality allocation is trimmed when Sunday B2B (0.24) is reserved vs standard AUTO (0.16)
    tue_km_b2b = allocate_day_target_km("THRESHOLD", wp_eligible)
    tue_km_std = allocate_day_target_km("THRESHOLD", wp_non_ultra)
    assert tue_km_b2b is not None and tue_km_std is not None
    assert tue_km_b2b < tue_km_std


def test_48h_weekend_share_cap_trims_b2b_and_falls_back_below_70m_floor():
    """AC3: Combined Sat Long Run + Sun B2B never exceeds 50% of week_target_km; falls back below 70m."""
    cfg = _ultra_cfg()
    zones = _sample_zones(z2_fast=320.0, z2_slow=340.0)  # 330 s/km -> 70m = 12.73 km
    sun = date(2026, 6, 7)
    m = _green_metrics(sun, ctl=70.0)

    # Case 1: Trimming — week=80 km (50% = 40.0 km), Sat LR = 25.0 km -> 15.0 km headroom (~82m >= 70m)
    # B2B runs, trimmed so Sat + Sun <= 40.0 km and duration >= 70m
    acts_trim = _sat_long_run_activity(sun, cfg, dist_km=25.0, dur_min=140.0)
    sv_trim = compute_athlete_state_vector(
        sun, [m], acts_trim, zones, cfg,
        week_target_km=80.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific",
        prev_week_phase="Build",
    )
    ad_trim = select_optimal_workout(
        sun, sv_trim, m, [m], zones, cfg,
        target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific",
        week_target_km=80.0,
        prev_week_phase="Build",
    )
    assert ad_trim["adapted_type"] == "B2B_FATIGUE_RUN"
    b2b_dur = ad_trim["workout"]["duration_min"]
    b2b_km = _estimate_workout_distance_km("B2B_FATIGUE_RUN", b2b_dur, zones)
    assert b2b_dur >= 70
    assert (25.0 + b2b_km) <= 40.0 + 1e-6

    # Case 2: Fallback below 70m floor — week=65 km (50% = 32.5 km), Sat LR = 22.0 km -> 10.5 km headroom (~57m < 70m)
    acts_fallback = _sat_long_run_activity(sun, cfg, dist_km=22.0, dur_min=120.0)
    sv_fb = compute_athlete_state_vector(
        sun, [m], acts_fallback, zones, cfg,
        week_target_km=65.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific",
        prev_week_phase="Build",
    )
    ad_fb = select_optimal_workout(
        sun, sv_fb, m, [m], zones, cfg,
        target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific",
        week_target_km=65.0,
        prev_week_phase="Build",
    )
    assert ad_fb["adapted_type"] in ("EASY_AEROBIC", "EASY_STRIDES")
    blocked_fb = ad_fb["selection_rationale"]["blocked_candidates"]
    assert "B2B_FATIGUE_RUN" in blocked_fb
    assert "48h weekend share cap" in blocked_fb["B2B_FATIGUE_RUN"]


def _run_full_week_simulation(
    start_monday: date,
    weeks_spec: List[dict],
    prior_longest_km: float,
    ctl: float,
    cfg: EngineConfig = None,
) -> tuple:
    """Runs both build_14day_schedule and build_training_calendar from `start_monday`."""
    cfg = cfg or _ultra_cfg()
    zones = _sample_zones()
    # Seed one long run 8 days before start_monday so Frandsen 30d ceiling is explicit and controlled
    prior_acts = [
        sanitize_activity(
            ActivityIn(
                activity_id="seed_lr",
                activity_date=start_monday - timedelta(days=8),
                sport_type="Run",
                name="Long Run",
                duration_min=round((prior_longest_km * 330.0) / 60.0, 1),
                distance_km=prior_longest_km,
                avg_hr=144.0,
            ),
            cfg,
        )
    ]
    base_mech = max(30.0, ctl * 1.15)
    daily_metrics_28d = [
        {
            **_green_metrics(start_monday - timedelta(days=offset), ctl=ctl),
            "mechanical_load": base_mech,
            "sanitized_tss": ctl,
        }
        for offset in range(28, -1, -1)
    ]
    m_today = daily_metrics_28d[-1]
    periodization = {
        "weeks": weeks_spec,
        "target_race_terrain": "ROAD",
        "target_race_course_profile": "FLAT",
    }
    races = [
        RaceGoal(
            race_id="ultra_89",
            name="Comrades 89K",
            race_date=start_monday + timedelta(weeks=10),
            distance_km=89.0,
            priority="A",
        )
    ]
    w0_phase = weeks_spec[0]["phase"]
    w0_prev = get_prev_week_phase_for_date(start_monday, periodization)
    w0_km = weeks_spec[0]["target_km"]

    sv0 = compute_athlete_state_vector(
        start_monday, daily_metrics_28d, prior_acts, zones, cfg,
        week_target_km=w0_km,
        target_race_distance_km=89.0,
        macrocycle_phase=w0_phase,
        prev_week_phase=w0_prev,
    )
    ad0 = select_optimal_workout(
        start_monday, sv0, m_today, daily_metrics_28d[-7:], zones, cfg,
        target_race_distance_km=89.0,
        macrocycle_phase=w0_phase,
        week_target_km=w0_km,
        races=races,
        prev_week_phase=w0_prev,
    )
    sched_14d = build_14day_schedule(
        today_adaptation=ad0,
        zones_info=zones,
        modality="HYBRID",
        current_ctl=ctl,
        target_race_distance_km=89.0,
        macrocycle_phase=w0_phase,
        cfg=cfg,
        state_vector=sv0,
        daily_metrics=daily_metrics_28d,
        sanitized_activities=prior_acts,
        start_day=start_monday,
        periodization=periodization,
        races=races,
    )
    cal = build_training_calendar(
        today_adaptation=ad0,
        zones_info=zones,
        modality="HYBRID",
        current_ctl=ctl,
        target_race_distance_km=89.0,
        macrocycle_phase=w0_phase,
        cfg=cfg,
        state_vector=sv0,
        daily_metrics=daily_metrics_28d,
        sanitized_activities=prior_acts,
        start_day=start_monday,
        periodization=periodization,
        races=races,
        weeks=2,
        past_weeks=0,
    )
    return sched_14d, cal


def test_low_volume_build_w1_no_b2b_and_no_weekly_overshoot_in_14d_and_calendar():
    """AC1 & AC4: Low-volume Build W1 (48.2 km) blocks B2B and stays within +/-5% of week_target_km."""
    mon = date(2026, 6, 1)  # Monday
    assert mon.weekday() == 0
    weeks_spec = [
        {"week_num": 1, "start_date": mon.isoformat(), "phase": "Build", "prev_phase": "General Prep", "target_km": 48.2, "target_vert_m": 0},
        {"week_num": 2, "start_date": (mon + timedelta(days=7)).isoformat(), "phase": "Build", "prev_phase": "Build", "target_km": 52.0, "target_vert_m": 0},
    ]
    sched_14d, cal = _run_full_week_simulation(mon, weeks_spec, prior_longest_km=16.0, ctl=48.0)

    # Both weeks are < 60 km -> zero B2B_FATIGUE_RUN in 14d schedule and calendar
    assert all(d["workout_type"] != "B2B_FATIGUE_RUN" for d in sched_14d)
    w1_days = sched_14d[:7]
    w2_days = sched_14d[7:14]
    w1_km = float(w1_days[-1]["week_completed_km"])
    w2_km = float(w2_days[-1]["week_completed_km"])
    assert abs(w1_km - 48.2) / 48.2 <= 0.05, f"W1 projected {w1_km:.1f} km vs target 48.2 km"
    assert abs(w2_km - 52.0) / 52.0 <= 0.05, f"W2 projected {w2_km:.1f} km vs target 52.0 km"

    # Calendar matches 14d consistency
    cal_w1 = cal["weeks"][0]
    cal_w2 = cal["weeks"][1]
    assert all(day["workout_type"] != "B2B_FATIGUE_RUN" for day in cal_w1["days"] + cal_w2["days"])
    assert abs(cal_w1["estimated_total_km"] - 48.2) / 48.2 <= 0.05
    assert abs(cal_w2["estimated_total_km"] - 52.0) / 52.0 <= 0.05


def test_eligible_high_volume_ultra_week_reserves_b2b_budget_and_caps_weekend_share():
    """AC2, AC3, AC4: High-volume ultra Build W1 defers B2B; Build W2 unlocks B2B within +/-5% budget and <=50% weekend share."""
    mon = date(2026, 6, 1)  # Monday
    zones = _sample_zones()
    weeks_spec = [
        {"week_num": 1, "start_date": mon.isoformat(), "phase": "Build", "prev_phase": "General Prep", "target_km": 82.0, "target_vert_m": 0},
        {"week_num": 2, "start_date": (mon + timedelta(days=7)).isoformat(), "phase": "Build", "prev_phase": "Build", "target_km": 88.0, "target_vert_m": 0},
    ]
    cfg_6d = _ultra_cfg()
    cfg_6d.day_constraints["4"] = {"role": "PIN_EASY", "max_duration_min": 75}
    sched_14d, cal = _run_full_week_simulation(mon, weeks_spec, prior_longest_km=28.0, ctl=72.0, cfg=cfg_6d)

    # Week 1: Build W1 transitioning directly from General Prep (Base) -> B2B deferred
    w1_days = sched_14d[:7]
    assert all(d["workout_type"] != "B2B_FATIGUE_RUN" for d in w1_days)
    w1_km = float(w1_days[-1]["week_completed_km"])
    assert abs(w1_km - 82.0) / 82.0 <= 0.05, f"W1 projected {w1_km:.1f} km vs target 82.0 km"

    # Week 2: Build W2 (88.0 km >= 60 km) -> B2B fires on Sunday, total within +/-5%, Sat+Sun <= 50%
    w2_days = sched_14d[7:14]
    sat_w2, sun_w2 = w2_days[5], w2_days[6]
    assert sat_w2["workout_type"] in ("LONG_RUN", "RACE_PACE_LONG")
    assert sun_w2["workout_type"] == "B2B_FATIGUE_RUN"
    assert sun_w2["duration_min"] >= 70

    w2_km = float(w2_days[-1]["week_completed_km"])
    assert abs(w2_km - 88.0) / 88.0 <= 0.05, f"W2 projected {w2_km:.1f} km vs target 88.0 km"

    sat_w2_km = _estimate_workout_distance_km(sat_w2["workout_type"], sat_w2["duration_min"], zones)
    sun_w2_km = _estimate_workout_distance_km(sun_w2["workout_type"], sun_w2["duration_min"], zones)
    weekend_w2_km = sat_w2_km + sun_w2_km
    assert weekend_w2_km <= (0.50 * 88.0) + 1e-6, f"Weekend {weekend_w2_km:.1f} km > 50% of 88.0 km"

    # Calendar simulation matches identically
    cal_w2 = cal["weeks"][1]
    cal_sat, cal_sun = cal_w2["days"][5], cal_w2["days"][6]
    assert cal_sun["workout_type"] == "B2B_FATIGUE_RUN"
    assert abs(cal_w2["estimated_total_km"] - 88.0) / 88.0 <= 0.05
    cal_wknd_km = (
        _estimate_workout_distance_km(cal_sat["workout_type"], cal_sat["duration_min"], zones)
        + _estimate_workout_distance_km(cal_sun["workout_type"], cal_sun["duration_min"], zones)
    )
    assert cal_wknd_km <= (0.50 * 88.0) + 1e-6


def test_b2b_day_target_km_and_frandsen_cap_integration():
    """build_structured_workout sizes B2B_FATIGUE_RUN from day_target_km while honoring Frandsen 30d cap (#14)."""
    zones = _sample_zones()  # Z2 = 330 s/km
    wo_budgeted = build_structured_workout(
        "B2B_FATIGUE_RUN",
        zones,
        "HYBRID",
        current_ctl=70.0,
        target_race_distance_km=89.0,
        macrocycle_phase="Peak / Specific",
        week_target_km=90.0,
        day_target_km=16.5,  # 16.5 * 330 / 60 = 90.75m -> 90m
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
        day_target_km=16.5,
        max_duration_cap_min=180,
        max_single_session_km=14.0,
        max_run_30d_km=12.17,
    )
    assert wo_frandsen["duration_min"] == 77  # longest whole minute inside 14.0 km
    assert wo_frandsen["scaling"]["frandsen_cap_applied"] is True
