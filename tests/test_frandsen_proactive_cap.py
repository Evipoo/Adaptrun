"""
Tests for Issue #14: Proactive Frandsen (2025) 30-day single-session distance cap
for LONG_RUN, RACE_PACE_LONG, and B2B_FATIGUE_RUN with RACE_EXECUTION exemption,
cold-start floor, reactive-vs-proactive parity, and multi-week calendar progression.
"""

from datetime import date, timedelta

from backend.config import EngineConfig
from backend.models import WellnessDay, RaceGoal, SanitizedActivity
from backend.periodization import (
    _estimate_workout_distance_km,
    build_14day_schedule,
    build_periodization_plan,
    build_training_calendar,
)
from backend.physiology import compute_daily_metrics
from backend.planner import build_structured_workout, evaluate_daily_adaptation
from backend.selector import compute_athlete_state_vector, select_optimal_workout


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


def test_proactive_cap_clamps_long_race_pace_and_b2b_with_metadata_and_triggers():
    cfg = EngineConfig(
        single_session_spike_pct=0.15,
        single_session_spike_min_km=10.0,
        day_constraints={
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "AUTO", "max_duration_min": 150},
        },
    )
    zones = _zones(z2_sec=330.0, z3_sec=290.0)
    sat = date(2026, 11, 28)  # Saturday
    acts = [_run(sat - timedelta(days=5), km=9.6, dur_min=52.0, name="Recent Long Run")]
    sv = compute_athlete_state_vector(sat, [_green_metrics(sat, ctl=55.0)], acts, zones, cfg, week_target_km=55.0)
    assert sv["max_run_30d_km"] == 9.6

    expected_cap_km = round(max(10.0, 9.6 * 1.15), 2)  # 11.04 km

    for wt in ("LONG_RUN", "RACE_PACE_LONG", "B2B_FATIGUE_RUN"):
        ad = select_optimal_workout(
            target_day=sat,
            state_vector=sv,
            today_metrics=_green_metrics(sat, ctl=55.0, prior_30d_max_run_km=9.6),
            recent_metrics=[_green_metrics(sat, ctl=55.0, prior_30d_max_run_km=9.6)],
            zones_info=zones,
            cfg=cfg,
            planned_override=wt,
            target_race_distance_km=42.2 if wt != "B2B_FATIGUE_RUN" else 50.0,
            macrocycle_phase="Build",
            week_target_km=60.0,
        )
        wo = ad["workout"]
        est_km = _estimate_workout_distance_km(wt, wo["duration_min"], zones)
        assert est_km <= expected_cap_km, f"{wt} prescribed {est_km} km > cap {expected_cap_km} km"

        scaling = wo["scaling"]
        assert scaling["frandsen_cap_applied"] is True
        assert scaling["frandsen_max_session_km"] == expected_cap_km
        assert scaling["frandsen_ref_30d_km"] == 9.6
        assert scaling["frandsen_uncapped_min"] > wo["duration_min"]

        assert any(
            "Frandsen 30d Single-Session Cap" in t and "9.6 km" in t and "11.0 km" in t
            for t in ad["triggers"]
        ), f"Expected Frandsen trigger for {wt}, got: {ad['triggers']}"


def test_reactive_vs_proactive_parity_zero_next_morning_spike():
    """
    Reproduces Issue #14: after a 9.6 km longest run 5 days ago, an uncapped 13.9 km run
    triggers the reactive Frandsen detector, whereas running the proactively capped
    prescribed LONG_RUN / RACE_PACE_LONG / B2B_FATIGUE_RUN produces zero spike warnings.
    """
    cfg = EngineConfig(
        single_session_spike_pct=0.15,
        single_session_spike_min_km=10.0,
        day_constraints={"5": {"role": "PIN_LONG_RUN", "max_duration_min": 180}},
    )
    zones = _zones(z2_sec=330.0, z3_sec=290.0)
    sat = date(2026, 11, 28)
    start_d = sat - timedelta(days=35)
    wellness = [WellnessDay(day=start_d + timedelta(days=i)) for i in range(37)]

    base_acts = [_run(sat - timedelta(days=5), km=9.6, dur_min=52.0, name="Prior 9.6k")]

    # Control: uncapped 13.9 km run triggers reactive Frandsen spike detector
    uncapped_metrics = compute_daily_metrics(
        wellness,
        base_acts + [_run(sat, km=13.9, dur_min=90.0, name="Uncapped 90m Long Run")],
        cfg,
    )
    sat_uncapped = next(m for m in uncapped_metrics if m["date"] == sat.isoformat())
    assert sat_uncapped["long_run_spike_exceeded"] is True

    # Proactive: run each prescribed session from select_optimal_workout
    sv = compute_athlete_state_vector(sat, [_green_metrics(sat, ctl=55.0)], base_acts, zones, cfg, week_target_km=55.0)
    for wt in ("LONG_RUN", "RACE_PACE_LONG", "B2B_FATIGUE_RUN"):
        ad = select_optimal_workout(
            target_day=sat,
            state_vector=sv,
            today_metrics=_green_metrics(sat, ctl=55.0, prior_30d_max_run_km=9.6),
            recent_metrics=[_green_metrics(sat, ctl=55.0, prior_30d_max_run_km=9.6)],
            zones_info=zones,
            cfg=cfg,
            planned_override=wt,
            target_race_distance_km=21.1 if wt != "B2B_FATIGUE_RUN" else 50.0,
            macrocycle_phase="Build",
            week_target_km=55.0,
        )
        prescribed_dur = ad["workout"]["duration_min"]
        prescribed_km = _estimate_workout_distance_km(wt, prescribed_dur, zones)
        logged_prescribed = _run(sat, km=prescribed_km, dur_min=float(prescribed_dur), name=f"Completed {wt}")

        metrics = compute_daily_metrics(wellness, base_acts + [logged_prescribed], cfg)
        sat_row = next(m for m in metrics if m["date"] == sat.isoformat())
        sun_row = next(m for m in metrics if m["date"] == (sat + timedelta(days=1)).isoformat())
        assert sat_row["long_run_spike_exceeded"] is False, f"{wt} ({prescribed_km} km) tripped reactive spike!"
        assert sun_row["long_run_spike_recent"] is False


def test_race_execution_exempt_from_proactive_cap():
    cfg = EngineConfig(single_session_spike_pct=0.15, single_session_spike_min_km=10.0)
    zones = _zones()
    race_day = date(2026, 11, 29)
    race = RaceGoal(race_id="r_mar", name="City Marathon", race_date=race_day, distance_km=42.2, priority="A")
    acts = [_run(race_day - timedelta(days=7), km=10.0, dur_min=55.0, name="Taper Run")]

    sv = compute_athlete_state_vector(race_day, [_green_metrics(race_day, ctl=60.0)], acts, zones, cfg)
    assert sv["max_run_30d_km"] == 10.0

    # 1. Automatic A-Race lock
    ad_auto = select_optimal_workout(
        target_day=race_day,
        state_vector=sv,
        today_metrics=_green_metrics(race_day, ctl=60.0, prior_30d_max_run_km=10.0),
        recent_metrics=[_green_metrics(race_day, ctl=60.0, prior_30d_max_run_km=10.0)],
        zones_info=zones,
        cfg=cfg,
        target_race_distance_km=42.2,
        macrocycle_phase="Taper",
        races=[race],
    )
    assert ad_auto["adapted_type"] == "RACE_EXECUTION"
    assert ad_auto["workout"]["scaling"]["frandsen_cap_applied"] is False
    assert ad_auto["workout"]["duration_min"] >= 180
    assert not any("Frandsen" in t for t in ad_auto["triggers"])

    # 2. Direct evaluate_daily_adaptation with explicit cap still exempts RACE_EXECUTION
    ad_direct = evaluate_daily_adaptation(
        _green_metrics(race_day, ctl=60.0),
        [_green_metrics(race_day, ctl=60.0)],
        "RACE_EXECUTION",
        zones,
        cfg,
        target_race_distance_km=42.2,
        max_duration_cap_min=360,
        max_single_session_km=11.5,
        max_run_30d_km=10.0,
    )
    assert ad_direct["workout"]["scaling"]["frandsen_cap_applied"] is False
    assert ad_direct["workout"]["duration_min"] >= 180
    assert not any("Frandsen" in t for t in ad_direct["triggers"])


def test_cold_start_and_low_volume_floor_behavior():
    cfg = EngineConfig(
        single_session_spike_pct=0.15,
        single_session_spike_min_km=10.0,
        day_constraints={"5": {"role": "PIN_LONG_RUN", "max_duration_min": 150}},
    )
    zones = _zones(z2_sec=330.0)
    sat = date(2026, 11, 28)

    # Case 1: Cold-start (max_run_30d_km == 0.0) -> allowed up to 10.0 km floor
    sv_zero = compute_athlete_state_vector(sat, [_green_metrics(sat, ctl=45.0)], [], zones, cfg, week_target_km=45.0)
    assert sv_zero["max_run_30d_km"] == 0.0
    ad_zero = select_optimal_workout(
        target_day=sat,
        state_vector=sv_zero,
        today_metrics=_green_metrics(sat, ctl=45.0),
        recent_metrics=[_green_metrics(sat, ctl=45.0)],
        zones_info=zones,
        cfg=cfg,
        planned_override="LONG_RUN",
        target_race_distance_km=21.1,
        macrocycle_phase="Build",
        week_target_km=45.0,
    )
    wo_zero = ad_zero["workout"]
    est_zero_km = _estimate_workout_distance_km("LONG_RUN", wo_zero["duration_min"], zones)
    assert 8.0 <= est_zero_km <= 10.0
    assert wo_zero["scaling"]["frandsen_cap_applied"] is True
    assert wo_zero["scaling"]["frandsen_max_session_km"] == 10.0
    assert wo_zero["scaling"]["frandsen_ref_30d_km"] == 0.0
    assert any("cold-start floor" in t for t in ad_zero["triggers"])

    # Case 2: Low-volume athlete (max_run_30d_km == 7.0 < 10.0) -> 7.0 * 1.15 = 8.05 < 10.0 -> floor 10.0 km
    acts_low = [_run(sat - timedelta(days=4), km=7.0, dur_min=40.0, name="Short Run")]
    sv_low = compute_athlete_state_vector(sat, [_green_metrics(sat, ctl=45.0)], acts_low, zones, cfg, week_target_km=45.0)
    assert sv_low["max_run_30d_km"] == 7.0
    ad_low = select_optimal_workout(
        target_day=sat,
        state_vector=sv_low,
        today_metrics=_green_metrics(sat, ctl=45.0),
        recent_metrics=[_green_metrics(sat, ctl=45.0)],
        zones_info=zones,
        cfg=cfg,
        planned_override="LONG_RUN",
        target_race_distance_km=21.1,
        macrocycle_phase="Build",
        week_target_km=45.0,
    )
    wo_low = ad_low["workout"]
    est_low_km = _estimate_workout_distance_km("LONG_RUN", wo_low["duration_min"], zones)
    assert 8.0 <= est_low_km <= 10.0
    assert wo_low["scaling"]["frandsen_max_session_km"] == 10.0
    assert wo_low["scaling"]["frandsen_ref_30d_km"] == 7.0


def test_multi_week_calendar_and_14d_schedule_progress_without_spikes():
    cfg = EngineConfig(
        single_session_spike_pct=0.15,
        single_session_spike_min_km=10.0,
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 60},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 70},
            "2": {"role": "AUTO", "max_duration_min": 60},
            "3": {"role": "AUTO", "max_duration_min": 60},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "AUTO", "max_duration_min": 60},
        },
    )
    zones = _zones(z2_sec=330.0, z3_sec=290.0)
    today = date(2026, 11, 23)  # Monday
    race = RaceGoal(race_id="r_hm", name="Spring Half", race_date=today + timedelta(days=70), distance_km=21.1, priority="A")

    prior_acts = [
        _run(today - timedelta(days=5), km=9.6, dur_min=53.0, name="Prior Long Run"),
        _run(today - timedelta(days=3), km=6.5, dur_min=36.0, name="Easy Run"),
        _run(today - timedelta(days=1), km=7.0, dur_min=39.0, name="Easy Run"),
    ]
    today_m = _green_metrics(today, ctl=45.0, prior_30d_max_run_km=9.6)
    plan = build_periodization_plan(
        races=[race],
        current_weekly_km=32.0,
        daily_metrics=[today_m],
        today=today,
    )
    sv = compute_athlete_state_vector(
        today, [today_m], prior_acts, zones, cfg, week_target_km=plan["active_week_target_km"]
    )
    today_ad = select_optimal_workout(
        target_day=today,
        state_vector=sv,
        today_metrics=today_m,
        recent_metrics=[today_m],
        zones_info=zones,
        cfg=cfg,
        target_race_distance_km=21.1,
        macrocycle_phase=plan["active_phase"],
        week_target_km=plan["active_week_target_km"],
        races=[race],
    )

    # 1. 14-day rolling schedule respects proactive cap on both Saturdays
    sched_14d = build_14day_schedule(
        today_adaptation=today_ad,
        zones_info=zones,
        modality="HYBRID",
        current_ctl=45.0,
        target_race_distance_km=21.1,
        macrocycle_phase=plan["active_phase"],
        cfg=cfg,
        daily_metrics=[today_m],
        sanitized_activities=prior_acts,
        state_vector=sv,
        start_day=today,
        periodization=plan,
        races=[race],
    )
    sat_runs_14d = [d for d in sched_14d if d["workout_type"] in ("LONG_RUN", "RACE_PACE_LONG", "B2B_FATIGUE_RUN")]
    assert len(sat_runs_14d) >= 2
    sat1_km = _estimate_workout_distance_km(sat_runs_14d[0]["workout_type"], sat_runs_14d[0]["duration_min"], zones)
    sat2_km = _estimate_workout_distance_km(sat_runs_14d[1]["workout_type"], sat_runs_14d[1]["duration_min"], zones)
    assert sat1_km <= round(9.6 * 1.15, 2)
    assert sat2_km <= round(max(10.0, max(9.6, sat1_km) * 1.15), 2)

    # 2. Multi-week calendar (6 weeks ahead) progresses smoothly with ZERO reactive Frandsen spikes
    cal = build_training_calendar(
        today_adaptation=today_ad,
        zones_info=zones,
        modality="HYBRID",
        current_ctl=45.0,
        target_race_distance_km=21.1,
        macrocycle_phase=plan["active_phase"],
        cfg=cfg,
        daily_metrics=[today_m],
        sanitized_activities=prior_acts,
        state_vector=sv,
        start_day=today,
        periodization=plan,
        races=[race],
        past_weeks=1,
        weeks=6,
    )

    projected_acts = list(prior_acts)
    long_run_kms = []
    for wk in cal["weeks"]:
        for day_card in wk["days"]:
            d_obj = date.fromisoformat(day_card["date"])
            if d_obj < today:
                continue
            wt = day_card["workout_type"]
            km = float(day_card.get("estimated_km") or 0.0)
            dur = float(day_card.get("duration_min") or 0.0)
            if wt in ("LONG_RUN", "RACE_PACE_LONG", "B2B_FATIGUE_RUN"):
                long_run_kms.append((d_obj, wt, km))
            if wt not in ("REST", "COMPLETED_RUN") and km > 0 and dur > 0:
                projected_acts.append(_run(d_obj, km=km, dur_min=dur, name=f"Proj {wt}"))

    # Long runs progress. The optimizer only extends sessions inside its 14-day window, so days inside
    # and beyond it are compared separately.
    assert len(long_run_kms) >= 4
    inside = [km for d, _, km in long_run_kms if (d - today).days < 14]
    beyond = [km for d, _, km in long_run_kms if (d - today).days >= 14]
    for kms in (inside, beyond):
        assert kms == sorted(kms) and kms[-1] > kms[0], f"Expected multi-week progression, got: {long_run_kms}"

    # Verify ZERO reactive Frandsen spikes across the entire simulated horizon
    all_dates = sorted({a.activity_date for a in projected_acts})
    span_days = (all_dates[-1] - (today - timedelta(days=35))).days + 1
    wellness = [WellnessDay(day=(today - timedelta(days=35)) + timedelta(days=i)) for i in range(span_days)]
    sim_metrics = compute_daily_metrics(wellness, projected_acts, cfg)
    future_spikes = [
        (m["date"], m["today_max_run_km"], m["prior_30d_max_run_km"])
        for m in sim_metrics
        if m["date"] >= today.isoformat() and m["long_run_spike_exceeded"]
    ]
    assert future_spikes == [], f"Unexpected reactive Frandsen spikes in projected calendar: {future_spikes}"


def test_cold_start_multi_week_calendar_builds_safely_from_floor():
    cfg = EngineConfig(
        single_session_spike_pct=0.15,
        single_session_spike_min_km=10.0,
        day_constraints={
            "0": {"role": "AUTO", "max_duration_min": 60},
            "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 60},
            "2": {"role": "AUTO", "max_duration_min": 60},
            "3": {"role": "AUTO", "max_duration_min": 60},
            "4": {"role": "UNAVAILABLE", "max_duration_min": 0},
            "5": {"role": "PIN_LONG_RUN", "max_duration_min": 180},
            "6": {"role": "AUTO", "max_duration_min": 60},
        },
    )
    zones = _zones(z2_sec=330.0, z3_sec=290.0)
    today = date(2026, 11, 23)  # Monday
    race = RaceGoal(race_id="r_cold", name="Spring Half", race_date=today + timedelta(days=70), distance_km=21.1, priority="A")

    today_m = _green_metrics(today, ctl=45.0, prior_30d_max_run_km=0.0)
    plan = build_periodization_plan(
        races=[race],
        current_weekly_km=35.0,
        daily_metrics=[today_m],
        today=today,
    )
    sv = compute_athlete_state_vector(
        today, [today_m], [], zones, cfg, week_target_km=plan["active_week_target_km"]
    )
    assert sv["max_run_30d_km"] == 0.0

    today_ad = select_optimal_workout(
        target_day=today,
        state_vector=sv,
        today_metrics=today_m,
        recent_metrics=[today_m],
        zones_info=zones,
        cfg=cfg,
        target_race_distance_km=21.1,
        macrocycle_phase=plan["active_phase"],
        week_target_km=plan["active_week_target_km"],
        races=[race],
    )
    cal = build_training_calendar(
        today_adaptation=today_ad,
        zones_info=zones,
        modality="HYBRID",
        current_ctl=45.0,
        target_race_distance_km=21.1,
        macrocycle_phase=plan["active_phase"],
        cfg=cfg,
        daily_metrics=[today_m],
        sanitized_activities=[],
        state_vector=sv,
        start_day=today,
        periodization=plan,
        races=[race],
        past_weeks=0,
        weeks=5,
    )

    projected_acts = []
    long_run_kms = []
    for wk in cal["weeks"]:
        for day_card in wk["days"]:
            d_obj = date.fromisoformat(day_card["date"])
            if d_obj < today:
                continue
            wt = day_card["workout_type"]
            km = float(day_card.get("estimated_km") or 0.0)
            dur = float(day_card.get("duration_min") or 0.0)
            if wt in ("LONG_RUN", "RACE_PACE_LONG", "B2B_FATIGUE_RUN"):
                long_run_kms.append((d_obj, wt, km))
            if wt not in ("REST", "COMPLETED_RUN") and km > 0 and dur > 0:
                projected_acts.append(_run(d_obj, km=km, dur_min=dur, name=f"Proj {wt}"))

    assert len(long_run_kms) >= 3
    assert long_run_kms[0][2] <= 10.0, f"First cold-start long run should respect 10.0 km floor, got {long_run_kms[0]}"
    assert long_run_kms[-1][2] > long_run_kms[0][2], f"Expected cold-start progression, got {long_run_kms}"

    all_dates = sorted({a.activity_date for a in projected_acts})
    span_days = (all_dates[-1] - (today - timedelta(days=35))).days + 1
    wellness = [WellnessDay(day=(today - timedelta(days=35)) + timedelta(days=i)) for i in range(span_days)]
    sim_metrics = compute_daily_metrics(wellness, projected_acts, cfg)
    future_spikes = [
        (m["date"], m["today_max_run_km"], m["prior_30d_max_run_km"])
        for m in sim_metrics
        if m["date"] >= today.isoformat() and m["long_run_spike_exceeded"]
    ]
    assert future_spikes == [], f"Unexpected reactive Frandsen spikes from cold start: {future_spikes}"


def test_no_cap_applied_when_session_within_30d_ceiling():
    cfg = EngineConfig(single_session_spike_pct=0.15, single_session_spike_min_km=10.0)
    zones = _zones(z2_sec=330.0)
    sat = date(2026, 11, 28)
    acts = [_run(sat - timedelta(days=7), km=24.0, dur_min=132.0, name="Big Long Run")]
    sv = compute_athlete_state_vector(sat, [_green_metrics(sat, ctl=60.0)], acts, zones, cfg, week_target_km=55.0)
    assert sv["max_run_30d_km"] == 24.0

    ad = select_optimal_workout(
        target_day=sat,
        state_vector=sv,
        today_metrics=_green_metrics(sat, ctl=60.0, prior_30d_max_run_km=24.0),
        recent_metrics=[_green_metrics(sat, ctl=60.0, prior_30d_max_run_km=24.0)],
        zones_info=zones,
        cfg=cfg,
        planned_override="LONG_RUN",
        target_race_distance_km=21.1,
        macrocycle_phase="Build",
        week_target_km=55.0,
    )
    assert ad["workout"]["scaling"]["frandsen_cap_applied"] is False
    assert not any("Frandsen" in t for t in ad["triggers"])
