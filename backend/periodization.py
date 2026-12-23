import math
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple
from .config import EngineConfig, RISK_TOLERANCE_PRESETS, normalize_day_constraints, normalize_risk_tolerance, resolve_day_constraint
from .injury_risk import evaluate_injury_risk, risk_tolerance_volume_params
from .models import RaceGoal, SanitizedActivity, VALID_RUN_SPORTS, name_has, STRICT_EASY_NAME_TOKENS, strip_phase_tag
from .long_run import (
    LongRunSettings,
    add_long_runs,
    apply_long_run,
    is_long_race,
    long_run_context,
    long_run_settings,
    post_race_recovery_weeks,
    reference_from_history,
    reference_km,
    return_volume_mult,
    training_runs,
)
from .post_race import HARD_SESSION_HOLD_DAYS, LONG_RACE_KM, LongRace, gate_active, gate_days, metric_fields
from .planner import normalize_phase
from .selector import (
    compute_athlete_state_vector,
    compute_week_progress,
    select_optimal_workout,
    estimate_workout_load_and_tid,
    _classify_activity_zones_min,
    _is_high_intensity_activity,
    _is_long_run_activity,
    _is_mlr_activity,
    LONG_TYPES,
    SPEEDWORK_TYPES,
    HIGH_INTENSITY_TYPES,
)
from .physiology import (
    SIM_RUN_KM_HISTORY_DAYS,
    advance_sim_peak_week,
    compute_heat_acclimation,
    get_active_quality_tss_modifier,
    compute_rep_split_debrief,
    compute_strain_days,
    last_break_disruption,
    sim_chronic_capacity_ratio,
    sim_load_seed,
    sim_vol_ramp_2w_ratio,
)
from .macrocycle_optimizer import (
    compute_emig_endurance_factor,
    optimize_taper_multipliers,
    seed_busso_state_from_metrics,
    steady_state_busso_state,
    step_busso_day_state,
    step_busso_week,
)
from .recovery import (
    MANUAL_RECOVERY_DAYS,
    PLATEAU_NOTICE_DAYS,
    PROLONGED_RECOVERY_DAYS,
    STRAIN_FORECAST_DAYS,
    SUGGESTED_MULT,
    UNIFORM_WEEK,
    absorb_load,
    daily_run_loads,
    days_since_low_load,
    debt_limit,
    decide_day,
    replay_history,
    week_load_weights,
)

DEFAULT_WEEKLY_SCHEDULE = {
    0: "EASY_STRIDES",
    1: "THRESHOLD",
    2: "EASY_AEROBIC",
    3: "HILL_REPS",
    4: "REST",
    5: "LONG_RUN",
    6: "EASY_AEROBIC",
}

def get_primary_upcoming_race(races: List[RaceGoal], today: Optional[date] = None) -> Optional[RaceGoal]:
    ref_day = today or date.today()
    future = sorted([r for r in races if r.race_date >= ref_day], key=lambda r: r.race_date)
    for prio in ("A", "B", "C"):
        matches = [r for r in future if r.priority.upper() == prio]
        if matches:
            return matches[0]
    return None

def get_target_race_distance_km(races: List[RaceGoal], default_km: float = 21.1, today: Optional[date] = None) -> float:
    primary = get_primary_upcoming_race(races, today=today)
    return float(primary.distance_km) if primary is not None else float(default_km)

def compute_weekly_time_budget_km(
    engine_cfg: EngineConfig,
    zones_info: Optional[dict],
    heat_pace_penalty_pct: float = 0.0,
) -> Optional[float]:
    """Computes weekly distance budget ceiling (km) from configured runnable day duration caps
    and optional standalone weekly time-on-feet ceiling (`max_weekly_run_hours`)."""
    constraints = normalize_day_constraints(engine_cfg.day_constraints)
    total_min = sum(
        int(dc.get("max_duration_min", 0) or 0)
        for dc in constraints.values()
        if dc.get("role") != "UNAVAILABLE"
    )
    if total_min <= 0:
        return None
    effective_min = float(total_min)
    max_hrs = getattr(engine_cfg, "max_weekly_run_hours", None)
    if max_hrs is not None and float(max_hrs) > 0.0:
        effective_min = min(effective_min, float(max_hrs) * 60.0)
    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    z2_s = (
        (float(z_map["Z2"]["pace_fast_sec"]) + float(z_map["Z2"]["pace_slow_sec"])) / 2.0
        if "Z2" in z_map
        else 330.0
    )
    heat_pen = max(0.0, min(25.0, float(heat_pace_penalty_pct or 0.0)))
    effective_z2_s = max(180.0, z2_s) * (1.0 + heat_pen / 100.0)
    # Allow 10% headroom above pure Z2 pace since tempo/threshold/race-pace sessions run faster than Z2
    return round(((effective_min * 60.0) / effective_z2_s) * 1.10, 1)

def _build_completed_today_adaptation(
    today: date,
    today_runs: List[SanitizedActivity],
    today_metrics: dict,
    state_vec: dict,
    cfg_snap: EngineConfig,
    req_mod: str,
    target_dist: float,
    active_phase: str,
    prescriptions: Optional[list] = None,
) -> dict:
    """Builds a COMPLETED_TODAY adaptation payload when the athlete has already logged a run today."""
    constraints = normalize_day_constraints(cfg_snap.day_constraints)
    day_cfg = constraints[str(today.weekday())]
    total_km = round(sum(float(a.distance_km or 0.0) for a in today_runs), 1)
    total_min = int(round(sum(float(a.duration_min or 0.0) for a in today_runs)))
    total_tss = round(sum(float(a.sanitized_tss or 0.0) for a in today_runs), 1)
    total_gain = int(round(sum(float(a.elevation_gain_m or 0.0) for a in today_runs)))
    total_loss = int(round(sum(float(a.elevation_loss_m or 0.0) for a in today_runs)))
    primary_run = max(today_runs, key=lambda a: a.duration_min)
    run_label = primary_run.name if len(today_runs) == 1 else f"{primary_run.name} (+{len(today_runs) - 1} more)"

    today_rx = next((p for p in (prescriptions or []) if p.day == today), None)
    comp_score = today_metrics.get("compliance_score")
    comp_status = today_metrics.get("compliance_status")
    comp_reasons = today_metrics.get("compliance_reasons") or []

    # Build inclusive weekly progress for display (keeping state_vec["week_progress"] strictly prior for simulation)
    base_wp = dict(state_vec.get("week_progress") or {})
    if base_wp:
        inc_km = round(float(base_wp.get("completed_km", 0.0)) + total_km, 1)
        inc_vert = int(base_wp.get("completed_vert_m", 0)) + total_gain
        inc_loss = int(base_wp.get("completed_loss_m", 0)) + total_loss
        tgt_km = base_wp.get("target_km")
        rem_km = round(max(0.0, float(tgt_km) - inc_km), 1) if tgt_km else None
        pct = round(min(200.0, (inc_km / float(tgt_km)) * 100.0), 1) if (tgt_km and float(tgt_km) > 0) else 0.0
        rem_days = max(0, int(base_wp.get("remaining_run_days", 1)) - 1)
        display_wp = {
            **base_wp,
            "completed_km": inc_km,
            "remaining_km": rem_km,
            "completed_vert_m": inc_vert,
            "completed_loss_m": inc_loss,
            "remaining_run_days": rem_days,
            "pct_complete": pct,
        }
    else:
        display_wp = None

    triggers = [
        f"Completed {len(today_runs)} run{'' if len(today_runs) == 1 else 's'} today: {total_km:.1f} km in {_fmt_hours_min(total_min)} ({int(round(total_tss))} rTSS)."
    ]
    if today_rx is not None:
        rx_note = f"Morning prescription: {today_rx.title} ({int(round(today_rx.target_duration_min))}m)."
        if comp_score is not None:
            rx_note += f" Compliance: {comp_score}% ({comp_status})."
        triggers.append(rx_note)
    triggers.append("Tomorrow's workout will adapt automatically from today's completed load and overnight biometrics.")

    elev_str = f" • +{total_gain}m / -{total_loss}m" if (total_gain or total_loss) else ""
    phase_bucket, is_deload = normalize_phase(active_phase)
    return {
        "date": today.isoformat(),
        "planned_type": today_rx.workout_type if today_rx else "COMPLETED_RUN",
        "adapted_type": "COMPLETED_RUN",
        "status": "COMPLETED_TODAY",
        "severity": 0,
        "injury_risk": {
            "risk_pct": 0.0,
            "prob_7d": 0.0,
            "band": "LOW",
            "severity": 0,
            "hard_override": False,
            "hard_override_reason": None,
            "risk_tolerance": "NORMAL",
            "risk_tolerance_label": RISK_TOLERANCE_PRESETS["NORMAL"]["label"],
            "caution_threshold_pct": float(RISK_TOLERANCE_PRESETS["NORMAL"]["caution_pct"]),
            "rest_threshold_pct": float(RISK_TOLERANCE_PRESETS["NORMAL"]["rest_pct"]),
            "limited_biometrics": False,
            "drivers": [],
            "triggers": [],
            "notes": [],
        },
        "completed_today": True,
        "logged_activities": [
            {
                "activity_id": a.activity_id,
                "name": a.name,
                "sport_type": a.sport_type,
                "distance_km": round(float(a.distance_km or 0.0), 2),
                "duration_min": round(float(a.duration_min or 0.0), 1),
                "sanitized_tss": round(float(a.sanitized_tss or 0.0), 1),
                "elevation_gain_m": int(round(float(a.elevation_gain_m or 0.0))),
                "elevation_loss_m": int(round(float(a.elevation_loss_m or 0.0))),
                "avg_hr": a.avg_hr,
            }
            for a in today_runs
        ],
        "locked_prescription": today_rx.model_dump() if today_rx is not None else None,
        "compliance": {
            "score": comp_score,
            "status": comp_status,
            "reasons": comp_reasons,
        } if comp_score is not None else None,
        "heavy_strength_yesterday": bool(today_metrics.get("heavy_strength_yesterday", False)),
        "rtr_gate": {
            "active": bool(today_metrics.get("rtr_gate_active", False)),
            "day": int(today_metrics.get("rtr_day", 0)),
            "total_days": int(today_metrics.get("rtr_total_days", 0)),
            "volume_cap_pct": float(today_metrics.get("rtr_volume_cap_pct", 1.0)),
            "break_type": today_metrics.get("rtr_break_type"),
        },
        "post_race_gate": {
            "active": bool(today_metrics.get("post_race_recovery_active", False)),
            "day": int(today_metrics.get("post_race_day", 0)),
            "total_days": int(today_metrics.get("post_race_total_days", 0)),
            "volume_cap_pct": float(today_metrics.get("post_race_volume_cap_pct", 1.0)),
        },
        "weather_adjustment": None,
        "triggers": triggers,
        "modality": req_mod,
        "requested_modality": req_mod,
        "tid_7d": state_vec.get("tid_7d"),
        "week_progress": display_wp,
        "workout": {
            "title": f"Completed: {run_label}",
            "duration_min": total_min,
            "summary": f"{total_km:.1f} km • {_fmt_hours_min(total_min)} • {int(round(total_tss))} TSS{elev_str}",
            "intervals_icu_syntax": "",
            "scaling": {
                "current_ctl": round(float(today_metrics.get("ctl", 50.0)), 1),
                "target_race_distance_km": round(target_dist, 1),
                "macrocycle_phase": active_phase,
                "phase_bucket": phase_bucket,
                "is_deload": is_deload,
                "day_target_km": total_km,
            },
        },
        "selection_rationale": {
            "selected_type": "COMPLETED_RUN",
            "day_role": day_cfg["role"],
            "max_duration_min": int(day_cfg["max_duration_min"]),
            "pin_honored": True,
            "pin_override_reason": None,
            "tid_guard_active": False,
            "summary": f"Already ran today ({total_km:.1f} km, {_fmt_hours_min(total_min)}). Use Session Options override only if planning an extra double.",
            "score_breakdown": [],
            "top_alternative": None,
            "tid_7d": state_vec.get("tid_7d"),
            "stimulus_recency": state_vec.get("stimulus_recency"),
        },
    }

def assemble_adaptation_bundle(
    today: date,
    sanitized: List[SanitizedActivity],
    metrics: List[dict],
    zones: dict,
    deload: dict,
    races: List[RaceGoal],
    adherence: dict,
    cfg_snap: EngineConfig,
    weather_info: Optional[dict] = None,
    planned_type: str = "AUTO",
    modality: Optional[str] = None,
    horizon_weeks: int = 52,
    prescriptions: Optional[list] = None,
    indoor_treadmill: bool = False,
) -> dict:
    """Single-source periodization + state-vector + daily adaptation assembly shared by API & scheduler."""
    req_mod = (modality or cfg_snap.training_modality or "HYBRID").upper()
    plan_args = {
        "races": races,
        "horizon_weeks": horizon_weeks,
        "daily_metrics": metrics,
        "max_volume_ramp_pct": float(getattr(cfg_snap, "macrocycle_ramp_pct", 0.08)),
        "compliance_throttle": adherence["compliance_throttle"],
        "max_ctl_ramp_per_week": cfg_snap.max_ctl_ramp_per_week,
        "weekly_time_budget_km": compute_weekly_time_budget_km(cfg_snap, zones),
        "starting_weekly_km_override": cfg_snap.starting_weekly_km_override,
        "today": today,
        "max_weekly_run_hours": cfg_snap.max_weekly_run_hours,
        "risk_tolerance": getattr(cfg_snap, "risk_tolerance", "balanced"),
        "long_run_limits": long_run_settings(cfg_snap, zones),
        **recovery_inputs(metrics, cfg_snap),
    }
    periodization = build_periodization_plan(**plan_args)
    primary_race = get_primary_upcoming_race(races, today=today)
    target_dist = float(primary_race.distance_km) if primary_race is not None else 21.1
    active_phase = periodization["active_phase"]
    active_prev_phase = get_prev_week_phase_for_date(today, periodization)
    active_week_km = periodization.get("active_week_target_km")
    active_week_vert = periodization.get("active_week_target_vert_m")
    active_week_loss = periodization.get("active_week_target_loss_m")
    active_terrain = periodization.get("target_race_terrain", "ROAD")
    state_vec = compute_athlete_state_vector(
        today,
        metrics,
        sanitized,
        zones,
        cfg_snap,
        adaptive_deload=deload,
        week_target_km=active_week_km,
        week_target_vert_m=active_week_vert,
        week_target_loss_m=active_week_loss,
        target_race_distance_km=target_dist,
        macrocycle_phase=active_phase,
        prev_week_phase=active_prev_phase,
    )
    apply_long_run_today(state_vec, today, periodization, metrics)
    is_auto_mode = (not planned_type) or (str(planned_type).strip().upper() in ("", "AUTO"))
    today_runs = [
        a for a in sanitized
        if a.activity_date == today
        and a.sport_type in VALID_RUN_SPORTS
        and float(a.duration_min or 0.0) > 0
        and not str(a.activity_id or "").startswith("rpe_")
    ]
    plateau_notice = build_plateau_notice(
        periodization,
        rebuild=lambda offer: build_periodization_plan(**{**plan_args, "athlete_recovery": offer}),
        today=today,
        dismissed_until=cfg_snap.plateau_notice_dismissed_until,
        ran_today=bool(today_runs),
    )
    metrics_upto = [m for m in (metrics or []) if str(m.get("date") or "")[:10] <= today.isoformat()]
    eff_metrics = metrics_upto if metrics_upto else (metrics or [])
    today_m_row = eff_metrics[-1] if eff_metrics else {}
    heat_acc = compute_heat_acclimation(sanitized, ref_day=today, max_dampening_pct=cfg_snap.max_heat_dampening_pct)
    active_q_mod = get_active_quality_tss_modifier(cfg_snap, today, sanitized, zones)
    q_scale_val = float(active_q_mod["scale"]) if active_q_mod else 1.0

    from .physiology import compute_aerobic_efficiency_trend
    from .progression import (
        ASSESSMENT_TYPES,
        compute_assessment_readiness,
        compute_bottleneck_profile,
        compute_progression_memory,
    )
    from .injury_risk import evaluate_injury_risk

    progression_memory = compute_progression_memory(today, sanitized, prescriptions or [], zones)
    ef_trend_b = compute_aerobic_efficiency_trend(eff_metrics, sanitized, zones, lookback_days=90)
    dur_prof_b = compute_durability_profile(eff_metrics)
    bottleneck_profile = compute_bottleneck_profile(ef_trend_b, dur_prof_b, zones, target_race_distance_km=target_dist)
    d0_ir_b = evaluate_injury_risk(today_m_row, eff_metrics[-7:], cfg_snap) if today_m_row else {"severity": 0}
    assessment_readiness = compute_assessment_readiness(
        today=today,
        sanitized_activities=sanitized,
        zones_info=zones,
        cfg=cfg_snap,
        races=races,
        macrocycle_phase=active_phase,
        readiness_sev=int(d0_ir_b.get("severity", 0)),
        rtr_active=bool(today_m_row.get("rtr_gate_active", False)),
        post_race_active=bool(today_m_row.get("post_race_recovery_active") or today_m_row.get("post_race_hard_hold")),
        current_ctl=float(today_m_row.get("ctl", 50.0) or 50.0),
    )
    state_vec["progression_memory"] = progression_memory
    state_vec["bottleneck_profile"] = bottleneck_profile
    state_vec["assessment_readiness"] = assessment_readiness

    from .horizon_optimizer import solve_14day_horizon

    completed_runs_arg = today_runs if (is_auto_mode and today_runs) else None
    precomputed_horizon = solve_14day_horizon(
        today=today,
        zones_info=zones,
        cfg=cfg_snap,
        daily_metrics=eff_metrics,
        sanitized_activities=sanitized,
        state_vector=state_vec,
        periodization=periodization,
        macrocycle_phase=active_phase,
        target_race_distance_km=target_dist,
        races=races,
        weather_info=weather_info,
        indoor_treadmill=indoor_treadmill,
        planned_override=None if is_auto_mode else planned_type,
        completed_today_runs=completed_runs_arg,
    )
    day0_h = precomputed_horizon["days"][0] if precomputed_horizon.get("days") else None

    if is_auto_mode and today_runs:
        adaptation = _build_completed_today_adaptation(
            today=today,
            today_runs=today_runs,
            today_metrics=today_m_row,
            state_vec=state_vec,
            cfg_snap=cfg_snap,
            req_mod=req_mod,
            target_dist=target_dist,
            active_phase=active_phase,
            prescriptions=prescriptions,
        )
        if day0_h and isinstance(adaptation.get("selection_rationale"), dict):
            adaptation["selection_rationale"]["horizon_plan"] = precomputed_horizon["summary_7d"]
    else:
        day0_weather = None if indoor_treadmill else (_weather_for_horizon_day(weather_info, today, fallback_top_level=True) or weather_info)
        adaptation = select_optimal_workout(
            target_day=today,
            state_vector=state_vec,
            today_metrics=today_m_row,
            recent_metrics=eff_metrics[-7:],
            zones_info=zones,
            cfg=cfg_snap,
            target_race_distance_km=target_dist,
            macrocycle_phase=active_phase,
            weather_info=day0_weather,
            modality_override=req_mod,
            planned_override=planned_type,
            week_target_km=active_week_km,
            races=races,
            target_vert_m=active_week_vert,
            target_race_terrain=active_terrain,
            adherence_profile=adherence,
            course_profile=periodization.get("target_race_course_profile", "FLAT"),
            indoor_treadmill=indoor_treadmill,
            heat_acclimation_pct=float(heat_acc.get("acclimation_pct") or 0.0),
            quality_tss_scale=q_scale_val,
            prev_week_phase=active_prev_phase,
            forced_workout_type=day0_h["workout_type"] if (day0_h and is_auto_mode) else None,
            horizon_meta=day0_h["horizon_meta"] if day0_h else None,
            use_horizon_lookahead=bool(day0_h and is_auto_mode),
            allow_lr_week_shift=bool(day0_h and day0_h.get("allow_lr_week_shift")),
            assessment_candidate=day0_h["workout_type"] if (day0_h and is_auto_mode and day0_h["workout_type"] in ASSESSMENT_TYPES) else None,
            forced_day_target_km=day0_h.get("est_km") if (day0_h and is_auto_mode and day0_h.get("volume_tier") in ("EXTENDED", "TRIMMED")) else None,
        )
    return {
        "req_mod": req_mod,
        "periodization": periodization,
        "primary_race": primary_race,
        "target_dist": target_dist,
        "active_phase": active_phase,
        "plateau_notice": plateau_notice,
        "active_week_km": active_week_km,
        "active_week_vert": active_week_vert,
        "active_week_loss": active_week_loss,
        "active_terrain": active_terrain,
        "state_vec": state_vec,
        "heat_acclimation": heat_acc,
        "active_quality_tss_modifier": active_q_mod,
        "adaptation": adaptation,
        "precomputed_horizon": precomputed_horizon,
        "progression_memory": progression_memory,
        "bottleneck_profile": bottleneck_profile,
        "assessment_readiness": assessment_readiness,
    }

def resolve_planned_workout_for_day(
    target_day: date,
    macrocycle_phase: str = "Build",
    weekly_schedule: Optional[dict] = None,
    planned_override: Optional[str] = None,
) -> str:
    """Legacy v3.0 helper retained for backward compatibility with existing tests."""
    if planned_override and planned_override.strip().upper() not in ("", "AUTO"):
        return planned_override.strip().upper()

    sched_map: Dict[int, str] = dict(DEFAULT_WEEKLY_SCHEDULE)
    if isinstance(weekly_schedule, dict):
        for k, v in weekly_schedule.items():
            try:
                dow_i = int(k)
                if 0 <= dow_i <= 6 and v:
                    sched_map[dow_i] = str(v).strip().upper()
            except (ValueError, TypeError):
                pass

    dow = target_day.weekday()
    base_type = sched_map.get(dow, "EASY_AEROBIC")
    phase_bucket, is_deload = normalize_phase(macrocycle_phase)

    if base_type == "REST":
        return "REST"
    if is_deload and base_type in ("THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3", "RACE_PACE_LONG"):
        return "EASY_STRIDES" if dow in (0, 2, 6) else "EASY_AEROBIC"
    if phase_bucket == "TAPER" and base_type in ("VO2MAX", "HILL_REPS", "RACE_PACE_LONG"):
        return "THRESHOLD" if base_type == "RACE_PACE_LONG" else "EASY_STRIDES"
    if phase_bucket in ("PEAK", "BUILD") and base_type == "LONG_RUN":
        return "RACE_PACE_LONG" if phase_bucket == "PEAK" else "LONG_RUN"
    if phase_bucket == "BASE" and base_type == "THRESHOLD":
        return "TEMPO_Z3"
    return base_type

def _fmt_duration(sec: float) -> str:
    s_int = max(1, int(round(sec)))
    h = s_int // 3600
    m = (s_int % 3600) // 60
    s = s_int % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"

def compute_durability_profile(daily_metrics: Optional[List[dict]]) -> dict:
    """
    Extracts 90-day median valid steady-state Pa:Hr decoupling (%) and 28-day weekly running volume (km/wk)
    to individualize Half Marathon and Marathon fatigue exponents.
    """
    if not daily_metrics:
        return {"median_pahr_90d": None, "weekly_km_28d": None}
    valid_pahr = [
        float(m["pa_hr_valid_pct"])
        for m in daily_metrics[-90:]
        if m.get("pa_hr_valid_pct") is not None
    ]
    med_pahr = round(statistics.median(valid_pahr), 2) if valid_pahr else None
    recent_28 = daily_metrics[-28:]
    span_wks = max(1.0, len(recent_28) / 7.0)
    wk_km_28d = round(sum(float(m.get("run_km", 0.0) or 0.0) for m in recent_28) / span_wks, 1)
    return {
        "median_pahr_90d": med_pahr,
        "weekly_km_28d": wk_km_28d if wk_km_28d > 0 else None,
    }


def predict_race_times(
    cs_pace_sec_km: float,
    d_prime_m: float = 180.0,
    ctl: float = 50.0,
    median_pahr_90d: Optional[float] = None,
    weekly_km_28d: Optional[float] = None,
    upcoming_a_race: Optional[RaceGoal] = None,
    gpx_course: Optional[dict] = None,
) -> List[dict]:
    """
    Course- & Volume-Adjusted Race-Time Predictor (v6.0):
    - 5 km & 10 km: 2-parameter hyperbolic CS/D' model: t(D) = (D - D') / CS.
    - Half Marathon (21.1 km): standard Riegel 1.06 scaling from 10 km.
    - Marathon (42.2 km): Vickers & Vertosick (2016, 10.1186/s13102-016-0052-y, Additional File 1)
      1-race + weekly mileage velocity equation.
    - Upcoming A-race: uses Minetti et al. (2002) integrated GPX equivalent distance when a GPX course
      is supplied, or Scarf (2007) 0.8 km/100m equivalence otherwise, plus coaching heuristics for
      asymmetric road descents, trail penalty, and ultra exponent scaling.
    """
    cs_s = max(180.0, min(480.0, float(cs_pace_sec_km or 255.0)))
    cs_ms = 1000.0 / cs_s
    d_prime = max(30.0, min(500.0, float(d_prime_m or 180.0)))

    # 2-parameter hyperbolic anchor for <= 10 km: t(D) = (D - D') / CS
    def _hyperbolic_pace_s(dist_km_val: float) -> float:
        d_m = max(1000.0, float(dist_km_val) * 1000.0)
        t_hyp = max(1.0, (d_m - d_prime) / cs_ms)
        pace_out = t_hyp / (d_m / 1000.0)
        if dist_km_val <= 5.5:
            pace_out = min(pace_out, cs_s * 0.992)
        return pace_out

    t_5k = _hyperbolic_pace_s(5.0) * 5.0
    t_10k = _hyperbolic_pace_s(10.0) * 10.0
    t_hm = t_10k * ((21.0975 / 10.0) ** 1.06)

    # Vickers & Vertosick (2016, Additional File 1) 1-race + weekly mileage marathon velocity equation
    t_riegel_m = t_10k * ((42.195 / 10.0) ** 1.07)
    v_riegel_m = 42195.0 / t_riegel_m
    weekly_miles = (float(weekly_km_28d) / 1.609344) if (weekly_km_28d is not None and float(weekly_km_28d) > 0) else 30.0
    v_vv = max(1.0, 0.16018617 + 0.83076202 * v_riegel_m + 0.06423826 * (weekly_miles / 10.0))
    t_vv_m = 42195.0 / v_vv
    k_vv = max(1.04, min(1.22, math.log(t_vv_m / t_10k) / math.log(42.195 / 10.0)))

    std_specs = [
        ("5 km", 5.0, t_5k, 0.0, 0.0),
        ("10 km", 10.0, t_10k, 0.0, 0.0),
        ("21.1 km (Half)", 21.0975, t_hm, 0.0, 0.0),
        ("42.2 km (Marathon)", 42.195, t_vv_m, round(k_vv - 1.06, 4), 0.0),
    ]

    preds = []
    prev_pace = 0.0
    for label, dist_km, total_sec, dur_exp, elev_m in std_specs:
        pace_s = total_sec / dist_km
        if prev_pace > 0 and pace_s <= prev_pace:
            pace_s = prev_pace + 0.5
            total_sec = pace_s * dist_km
        prev_pace = pace_s
        preds.append({
            "event": label,
            "distance_km": round(dist_km, 2),
            "elevation_gain_m": round(elev_m, 0),
            "predicted_time": _fmt_duration(total_sec),
            "predicted_pace": f"{_fmt_duration(pace_s)}/km",
            "pace_sec_km": round(pace_s, 1),
            "durability_adj_exp": dur_exp,
            "is_target_race": False,
        })

    if upcoming_a_race is not None and float(upcoming_a_race.distance_km) > 0:
        d_km = float(upcoming_a_race.distance_km)
        elev_m = max(0.0, float(getattr(upcoming_a_race, "elevation_gain_m", 0.0) or 0.0))
        raw_loss = getattr(upcoming_a_race, "elevation_loss_m", None)
        loss_m = max(0.0, float(raw_loss)) if raw_loss is not None else elev_m
        terrain = str(getattr(upcoming_a_race, "terrain", "ROAD") or "ROAD").upper()
        course_prof = classify_course_profile(d_km, elev_m, loss_m, terrain)
        is_nonstandard = (
            elev_m >= 100.0
            or loss_m >= 100.0
            or terrain == "TRAIL"
            or all(abs(d_km - std) > 1.5 for std in (5.0, 10.0, 21.1, 42.2))
        )
        if is_nonstandard:
            use_gpx_minetti = False
            if gpx_course is not None:
                from .gpx_pacing import compute_gpx_course_difficulty
                gpx_diff = compute_gpx_course_difficulty(gpx_course)
                if gpx_diff.get("minetti_equiv_km", 0.0) > 0:
                    use_gpx_minetti = True
                    gpx_dist = float(gpx_course.get("distance_km") or d_km)
                    minetti_scaled = float(gpx_diff["minetti_equiv_km"]) * (d_km / max(0.5, gpx_dist))
                    # Unvalidated coaching heuristic: eccentric quad-fade penalty (0.35 km/100m > 600m loss) for long road descents
                    eccentric_km = ((loss_m - 600.0) / 100.0) * 0.35 if (terrain == "ROAD" and d_km >= 45.0 and loss_m >= 800.0) else 0.0
                    d_eff = max(d_km * 0.96, minetti_scaled + eccentric_km)
            if not use_gpx_minetti:
                if terrain == "ROAD" and (abs(loss_m - elev_m) >= 50.0 or (d_km >= 45.0 and loss_m >= 800.0)):
                    # Scarf (2007) 0.8 km/100m uphill equivalence + unvalidated coaching heuristics for
                    # net-downhill credit (0.25 km/100m) and eccentric quad-fade penalty (0.35 km/100m > 600m loss)
                    net_excess_down = max(0.0, loss_m - elev_m)
                    down_credit_km = (net_excess_down / 100.0) * 0.25
                    eccentric_km = ((loss_m - 600.0) / 100.0) * 0.35 if (d_km >= 45.0 and loss_m >= 800.0) else 0.0
                    d_eff = max(d_km * 0.96, d_km + (elev_m / 100.0) * 0.8 - down_credit_km + eccentric_km)
                else:
                    # Scarf (2007) uphill equivalence (0.8 km per 100 m gain)
                    d_eff = d_km + (elev_m / 100.0) * 0.8

            # Unvalidated coaching heuristic: flat 1.04x trail surface/technicality multiplier
            terrain_pen = 1.04 if terrain == "TRAIL" else 1.0
            if d_eff <= 10.0:
                total_sec = _hyperbolic_pace_s(d_eff) * d_eff * terrain_pen
            elif d_eff <= 21.0975:
                total_sec = t_10k * ((d_eff / 10.0) ** 1.06) * terrain_pen
            elif d_eff <= 42.195:
                frac = (d_eff - 21.0975) / (42.195 - 21.0975)
                exp_i = 1.06 + frac * (k_vv - 1.06)
                total_sec = t_10k * ((d_eff / 10.0) ** exp_i) * terrain_pen
            else:
                # Unvalidated coaching heuristic: progressive ultra exponent beyond marathon distance
                ultra_exp = max(k_vv, 1.12) + min(0.075, ((d_eff - 42.195) / 50.0) * 0.045)
                total_sec = t_vv_m * ((d_eff / 42.195) ** ultra_exp) * terrain_pen

            actual_pace_s = total_sec / d_km
            vert_lbl = f", +{int(round(elev_m))}m/-{int(round(loss_m))}m" if (abs(loss_m - elev_m) >= 50.0 and (elev_m > 0 or loss_m > 0)) else (f", +{int(round(elev_m))}m" if elev_m > 0 else "")
            preds.append({
                "event": f"A-Race: {upcoming_a_race.name} ({d_km:g} km{vert_lbl})",
                "distance_km": round(d_km, 2),
                "effective_gap_km": round(d_eff, 2),
                "elevation_gain_m": round(elev_m, 0),
                "elevation_loss_m": round(loss_m, 0),
                "course_profile": course_prof,
                "terrain": terrain,
                "predicted_time": _fmt_duration(total_sec),
                "predicted_pace": f"{_fmt_duration(actual_pace_s)}/km",
                "pace_sec_km": round(actual_pace_s, 1),
                "durability_adj_exp": round(k_vv - 1.06, 4) if d_eff > 25.0 else 0.0,
                "is_target_race": True,
            })

    return preds

def build_race_pacing_plan(
    race: Optional[RaceGoal],
    prediction: Optional[dict],
    zones_info: Optional[dict],
    durability_profile: Optional[dict] = None,
    weather_info: Optional[dict] = None,
    gpx_course: Optional[dict] = None,
    heat_acclimation: Optional[dict] = None,
    today: Optional[date] = None,
) -> Optional[dict]:
    """
    Asymmetric Road-Ultra Race-Day Pacing & Medal-Band Planner (v5.6.0).
    Produces course-profile-specific first/second-half pace & HR ceiling guidance,
    metric climb/descent execution cues, and Marathon/Two Oceans/Comrades medal & seeding bands.
    """
    if race is None or float(race.distance_km or 0.0) < 21.0:
        return None

    d_km = float(race.distance_km)
    elev_gain = max(0.0, float(getattr(race, "elevation_gain_m", 0.0) or 0.0))
    elev_loss = float(race.effective_elevation_loss_m()) if hasattr(race, "effective_elevation_loss_m") else elev_gain
    terrain = str(getattr(race, "terrain", "ROAD") or "ROAD").upper()
    course_profile = classify_course_profile(d_km, elev_gain, elev_loss, terrain)

    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    lthr = int(round(float((zones_info or {}).get("lthr_bpm") or 170)))
    z2_max = int(round(float(z_map["Z2"]["hr_max"]))) if "Z2" in z_map else int(round(lthr * 0.89))
    z3_min = int(round(float(z_map["Z3"]["hr_min"]))) if "Z3" in z_map else (z2_max + 1)
    z3_max = int(round(float(z_map["Z3"]["hr_max"]))) if "Z3" in z_map else int(round(lthr * 0.94))
    z4_min = int(round(float(z_map["Z4"]["hr_min"]))) if "Z4" in z_map else (z3_max + 1)

    cs_s = float((zones_info or {}).get("cs_pace_sec_km") or 255.0)
    if prediction and prediction.get("pace_sec_km"):
        avg_pace_s = float(prediction["pace_sec_km"])
    else:
        mult = 1.07 if d_km < 30.0 else (1.14 if d_km <= 45.0 else (1.24 if d_km <= 65.0 else 1.34))
        avg_pace_s = cs_s * mult
    total_sec = avg_pace_s * d_km

    # Unvalidated coaching heuristic: base HR ceilings and half-split pace/HR offsets by race distance & profile
    if d_km >= 66.0:
        base_hr = z2_max
    elif d_km >= 48.0:
        base_hr = min(z3_min + 2, z3_max - 2)
    elif d_km >= 35.0:
        base_hr = z3_max
    else:
        base_hr = z4_min

    gain_per_km = round(elev_gain / d_km, 1)
    loss_per_km = round(elev_loss / d_km, 1)
    med_pahr = (durability_profile or {}).get("median_pahr_90d")
    drift_guard = " (tighten early HR cap by 2–3 bpm due to >5% Pa:Hr drift)" if (med_pahr is not None and float(med_pahr) > 5.0) else ""

    if course_profile == "UPHILL":
        h1_pace_s = round(avg_pace_s * 1.022, 1)
        h2_pace_s = round(avg_pace_s * 0.978, 1)
        h1_hr_cap = max(120, base_hr - 2)
        h2_hr_cap = min(lthr, base_hr + 4)
        strategy_label = "Conservative Climb Cap -> Strong Upper-Hills Finish"
        cues = [
            f"First half: hold climbing HR <= {h1_hr_cap} bpm and stay ~2% conservative to protect glycogen for the upper climbs (+{int(round(elev_gain))}m total, {gain_per_km} m/km){drift_guard}.",
            "Power-walk steep grades > 7–8% early rather than redlining HR; shorten stride and maintain quick turnover on sustained 4–6% road climbs.",
            f"Second half: release gradually toward {_fmt_duration(h2_pace_s)}/km once the major ascent passes while keeping HR <= {h2_hr_cap} bpm.",
        ]
    elif course_profile == "DOWNHILL":
        h1_pace_s = round(avg_pace_s * 0.975, 1)
        h2_pace_s = round(avg_pace_s * 1.025, 1)
        h1_hr_cap = max(120, min(z2_max, base_hr - 3))
        h2_hr_cap = min(lthr, base_hr + 3)
        strategy_label = "Quad-Protective Early Cap + Planned Late Eccentric Fade"
        cues = [
            f"First half: do NOT bank reckless time on early descents (-{int(round(elev_loss))}m total, {loss_per_km} m/km); cap early pace near {_fmt_duration(h1_pace_s)}/km and HR <= {h1_hr_cap} bpm{drift_guard}.",
            "On -3% to -6% paved descents, raise cadence (+5–8 spm), lean slightly from the ankles, and avoid heel-striking braking forces that destroy quads.",
            f"Second half: budget a controlled ~5% eccentric fade toward {_fmt_duration(h2_pace_s)}/km (HR <= {h2_hr_cap} bpm) so late downhills stay runnable.",
        ]
    elif course_profile == "UNDULATING":
        h1_pace_s = round(avg_pace_s * 0.995, 1)
        h2_pace_s = round(avg_pace_s * 1.005, 1)
        h1_hr_cap = max(120, base_hr - 1)
        h2_hr_cap = min(lthr, base_hr + 4)
        strategy_label = "Even GAP Effort Across Rollers + Late HR Cap"
        cues = [
            f"Pace by Grade-Adjusted Effort (~{_fmt_duration(avg_pace_s)}/km avg) across +{int(round(elev_gain))}m / -{int(round(elev_loss))}m rather than forcing flat splits on climbs{drift_guard}.",
            f"Keep first-half HR <= {h1_hr_cap} bpm on major mid-course climbs; relax shoulders and spin light feet on descents without overstriding.",
            f"Final third: cap cardiac drift at <= {h2_hr_cap} bpm and hold steady rhythm through the final rollers.",
        ]
    else:  # FLAT
        h1_pace_s = round(avg_pace_s * 1.01, 1)
        h2_pace_s = round(avg_pace_s * 0.99, 1)
        h1_hr_cap = max(120, base_hr - 2)
        h2_hr_cap = min(lthr, base_hr + 3)
        strategy_label = "Controlled Even / Slight Negative Split"
        cues = [
            f"First half: settle ~1% below goal effort ({_fmt_duration(h1_pace_s)}/km, HR <= {h1_hr_cap} bpm) through halfway{drift_guard}.",
            "Keep cadence smooth and avoid surging in the opening 5 km; lock into rhythm on flat stretches.",
            f"Second half: build smoothly toward {_fmt_duration(h2_pace_s)}/km after 65% distance while respecting HR ceiling <= {h2_hr_cap} bpm.",
        ]

    # Unvalidated coaching heuristic: GPX half-by-half climb asymmetry shift (+/-1.5% split adjustment)
    if gpx_course is not None:
        from .gpx_pacing import compute_gpx_course_difficulty
        gpx_diff = compute_gpx_course_difficulty(gpx_course)
        h1_share = float(gpx_diff.get("h1_gain_share", 0.5))
        if h1_share >= 0.65:
            h1_pace_s = round(h1_pace_s * 1.015, 1)
            h2_pace_s = round(h2_pace_s * 0.985, 1)
            cues.append(f"GPX profile note: {int(round(h1_share * 100))}% of climbing is in the first half — expect a slower H1 split and faster H2 return.")
        elif h1_share <= 0.35:
            h1_pace_s = round(h1_pace_s * 0.985, 1)
            h2_pace_s = round(h2_pace_s * 1.015, 1)
            cues.append(f"GPX profile note: {int(round((1.0 - h1_share) * 100))}% of climbing is in the second half — bank patience early and expect slower H2 climbs.")

    # Race-specific medal / seeding band classification
    medal_context = None
    if 80.0 <= d_km <= 95.0:
        bands = [
            ("Silver", 7.5 * 3600),
            ("Bill Rowan", 9.0 * 3600),
            ("Robert Mtshali", 10.0 * 3600),
            ("Bronze", 11.0 * 3600),
            ("Vic Clapham", 12.0 * 3600),
        ]
        proj_band = "Over 12:00 Cut-off"
        next_band = None
        for idx_b, (bname, bsec) in enumerate(bands):
            if total_sec < bsec:
                proj_band = bname
                if idx_b > 0:
                    nb_name, nb_sec = bands[idx_b - 1]
                    next_band = {"name": nb_name, "cutoff": _fmt_duration(nb_sec), "gap_sec": int(round(total_sec - nb_sec))}
                break
        else:
            next_band = {"name": "Vic Clapham", "cutoff": "12:00:00", "gap_sec": int(round(total_sec - 12.0 * 3600))}
        medal_context = {
            "category": "Comrades Medal Band",
            "projected_band": proj_band,
            "seeding_batch": None,
            "next_faster_band": next_band,
            "bands": [{"name": n, "cutoff": _fmt_duration(s)} for n, s in bands],
        }
    elif 50.0 <= d_km <= 60.0:
        bands = [
            ("Silver", 4.0 * 3600),
            ("Sainsbury", 5.0 * 3600),
            ("Bronze", 6.0 * 3600),
            ("Blue", 7.0 * 3600),
        ]
        proj_band = "Over 7:00 Cut-off"
        next_band = None
        for idx_b, (bname, bsec) in enumerate(bands):
            if total_sec < bsec:
                proj_band = bname
                if idx_b > 0:
                    nb_name, nb_sec = bands[idx_b - 1]
                    next_band = {"name": nb_name, "cutoff": _fmt_duration(nb_sec), "gap_sec": int(round(total_sec - nb_sec))}
                break
        else:
            next_band = {"name": "Blue", "cutoff": "7:00:00", "gap_sec": int(round(total_sec - 7.0 * 3600))}
        medal_context = {
            "category": "Two Oceans Medal Band",
            "projected_band": proj_band,
            "seeding_batch": None,
            "next_faster_band": next_band,
            "bands": [{"name": n, "cutoff": _fmt_duration(s)} for n, s in bands],
        }
    elif 40.0 <= d_km <= 45.0:
        time_bands = [
            ("Sub-2:50", 170 * 60),
            ("Sub-3:00", 180 * 60),
            ("Sub-3:20", 200 * 60),
            ("Sub-3:40", 220 * 60),
            ("Sub-4:00", 240 * 60),
            ("Sub-4:20", 260 * 60),
            ("Sub-4:50", 290 * 60),
        ]
        seeding_batches = [
            ("A", 170 * 60),
            ("B", 180 * 60),
            ("C", 200 * 60),
            ("D", 220 * 60),
            ("F", 240 * 60),
            ("G", 260 * 60),
            ("H", 290 * 60),
        ]
        proj_band = "4:50+ Finisher"
        for bname, bsec in time_bands:
            if total_sec < bsec:
                proj_band = bname
                break
        batch = "Unseeded (>4:50)"
        next_band = None
        for idx_s, (bcode, bsec) in enumerate(seeding_batches):
            if total_sec < bsec:
                batch = f"Batch {bcode}"
                if idx_s > 0:
                    nb_code, nb_sec = seeding_batches[idx_s - 1]
                    next_band = {"name": f"Batch {nb_code}", "cutoff": _fmt_duration(nb_sec), "gap_sec": int(round(total_sec - nb_sec))}
                break
        else:
            next_band = {"name": "Batch H", "cutoff": "4:50:00", "gap_sec": int(round(total_sec - 290 * 60))}
        medal_context = {
            "category": "Marathon & Comrades Seeding",
            "projected_band": proj_band,
            "seeding_batch": batch,
            "next_faster_band": next_band,
            "bands": [{"name": f"Batch {c}", "cutoff": _fmt_duration(s)} for c, s in seeding_batches],
        }
    else:
        medal_context = {
            "category": "Distance Target",
            "projected_band": _fmt_duration(total_sec),
            "seeding_batch": None,
            "next_faster_band": None,
            "bands": [],
        }

    # Race-day fueling & hydration calculator (carbs/hr, gels, fluids/hr, sodium/hr, heat-adjusted)
    est_hours = max(0.5, total_sec / 3600.0)
    if d_km >= 50.0 or est_hours >= 4.5:
        carbs_lo, carbs_hi = 70, 90
    elif d_km >= 35.0 or est_hours >= 2.5:
        carbs_lo, carbs_hi = 60, 80
    else:
        carbs_lo, carbs_hi = 45, 60
    mid_carbs = (carbs_lo + carbs_hi) / 2.0
    total_carbs_g = int(round(mid_carbs * est_hours))
    est_gels = max(1, int(round(total_carbs_g / 25.0)))

    # Prefer exact race-day entry from forecast_7d (or legacy forecast_5d) when race falls inside forecast window
    race_iso = race.race_date.isoformat()
    forecast_matched_race_day = False
    w_temp = None
    w_dew = None
    if isinstance(weather_info, dict):
        f_list = weather_info.get("forecast_7d") or weather_info.get("forecast_5d")
        if isinstance(f_list, list):
            for fday in f_list:
                if isinstance(fday, dict) and str(fday.get("date") or "")[:10] == race_iso:
                    if fday.get("temp_c") is not None and fday.get("dew_point_c") is not None:
                        w_temp = fday.get("temp_c")
                        w_dew = fday.get("dew_point_c")
                        forecast_matched_race_day = True
                    break
        if not forecast_matched_race_day:
            w_temp = weather_info.get("temp_c")
            w_dew = weather_info.get("dew_point_c")
    heat_sum = (float(w_temp) + float(w_dew)) if (w_temp is not None and w_dew is not None) else None
    is_warm = (w_temp is not None and float(w_temp) >= 24.0) or (heat_sum is not None and heat_sum >= 38.0)
    is_hot = (w_temp is not None and float(w_temp) >= 29.0) or (heat_sum is not None and heat_sum >= 46.0)

    if is_hot:
        fluid_lo, fluid_hi = 750, 950
        sodium_lo, sodium_hi = 700, 1000
    elif is_warm:
        fluid_lo, fluid_hi = 650, 800
        sodium_lo, sodium_hi = 550, 800
    else:
        fluid_lo, fluid_hi = 500, 650
        sodium_lo, sodium_hi = 400, 600
    total_fluid_l = round(((fluid_lo + fluid_hi) / 2.0) * est_hours / 1000.0, 2)
    fueling_cues = [
        f"Start fueling at 25–30 min and hit {carbs_lo}–{carbs_hi}g carbs/hr (~1×25g gel every {max(15, int(round(60.0 / (mid_carbs / 25.0))))} min, or split gels + carb drink).",
        f"Target {fluid_lo}–{fluid_hi} ml/hr fluids (~{total_fluid_l:.1f} L total) and {sodium_lo}–{sodium_hi} mg/hr sodium across aid stations.",
    ]
    if is_warm or is_hot:
        t_str = f"{float(w_temp):.1f}°C" if w_temp is not None else "N/A"
        d_str = f"{float(w_dew):.1f}°C" if w_dew is not None else "N/A"
        fueling_cues.append(
            f"Warm/humid adjustment applied ({t_str} / Dew {d_str}): pre-load 500 ml electrolyte drink 90 min pre-start and use ice/sponges early."
        )
    heat_acclimation_warning = None
    ref_day = today or date.today()
    days_to_race = (race.race_date - ref_day).days
    if (
        0 <= days_to_race <= 21
        and (is_warm or is_hot)
        and isinstance(heat_acclimation, dict)
        and float(heat_acclimation.get("acclimation_pct", 100.0)) < 50.0
    ):
        ha_pct = float(heat_acclimation.get("acclimation_pct", 0.0))
        heat_acclimation_warning = (
            f"Low Heat Acclimation ({ha_pct:.0f}% < 50% with warm/hot race forecast in {days_to_race}d): "
            f"target 2–4 warm 45–60m runs (or post-run hot-bath/sauna sessions) before final taper and start conservatively."
        )
        cues.append(heat_acclimation_warning)
    if d_km >= 50.0:
        fueling_cues.append("Ultra gut-protection cue: mix glucose+fructose gels with a small savory/real-food bite after hour 3 to avoid palate fatigue.")

    fueling_plan = {
        "est_duration_hr": round(est_hours, 2),
        "carbs_g_per_hr": f"{carbs_lo}–{carbs_hi}",
        "total_carbs_g": total_carbs_g,
        "est_gels_25g": est_gels,
        "fluid_ml_per_hr": f"{fluid_lo}–{fluid_hi}",
        "total_fluid_l": total_fluid_l,
        "sodium_mg_per_hr": f"{sodium_lo}–{sodium_hi}",
        "heat_adjusted": bool(is_warm or is_hot),
        "forecast_matched_race_day": forecast_matched_race_day,
        "weather_temp_c": round(float(w_temp), 1) if w_temp is not None else None,
        "weather_dew_c": round(float(w_dew), 1) if w_dew is not None else None,
        "cues": fueling_cues,
    }

    return {
        "race_id": race.race_id,
        "race_name": race.name,
        "race_date": race.race_date.isoformat(),
        "distance_km": round(d_km, 2),
        "elevation_gain_m": int(round(elev_gain)),
        "elevation_loss_m": int(round(elev_loss)),
        "terrain": terrain,
        "course_profile": course_profile,
        "strategy_label": strategy_label,
        "predicted_time": _fmt_duration(total_sec),
        "avg_pace_sec_km": round(avg_pace_s, 1),
        "avg_pace_fmt": f"{_fmt_duration(avg_pace_s)}/km",
        "first_half": {
            "target_pace_sec_km": h1_pace_s,
            "target_pace_fmt": f"{_fmt_duration(h1_pace_s)}/km",
            "hr_ceiling_bpm": h1_hr_cap,
        },
        "second_half": {
            "target_pace_sec_km": h2_pace_s,
            "target_pace_fmt": f"{_fmt_duration(h2_pace_s)}/km",
            "hr_ceiling_bpm": h2_hr_cap,
        },
        "execution_cues": cues,
        "medal_context": medal_context,
        "fueling_plan": fueling_plan,
        "heat_acclimation_warning": heat_acclimation_warning,
    }


def build_race_week_countdown(
    upcoming_a_race: Optional[RaceGoal],
    pacing_plan: Optional[dict] = None,
    today: Optional[date] = None,
    body_weight_kg: float = 70.0,
) -> Optional[dict]:
    """
    Auto-activates during the final 14 days before an upcoming A-race (0 <= days_to_race <= 14).
    Produces a day-by-day taper, 48-72h carb-load (g/day scaled to body weight), electrolyte
    pre-load, gear lock, and race-morning breakfast timeline (v5.8.0).
    """
    if upcoming_a_race is None:
        return None
    ref_day = today or date.today()
    days_out = (upcoming_a_race.race_date - ref_day).days
    if days_out < 0 or days_out > 14:
        return None

    wt_kg = max(40.0, min(130.0, float(body_weight_kg or 70.0)))
    d_km = float(upcoming_a_race.distance_km or 21.1)
    is_long_race = d_km >= 30.0
    carb_lo_g = int(round(wt_kg * (8.0 if is_long_race else 6.5)))
    carb_hi_g = int(round(wt_kg * (10.0 if is_long_race else 8.0)))
    carb_days = 3 if d_km >= 50.0 else (2 if is_long_race else 1)

    milestones = [
        {
            "days_out": 14,
            "label": "T-14d • Final Race-Shoe & Kit Check",
            "detail": "Confirm race-day shoes have 50–250 km broken in; test race vest/gels/anti-chafe on your last moderate long run.",
            "done": days_out < 14,
            "is_today": days_out == 14,
        },
        {
            "days_out": 10,
            "label": "T-10d • Taper Discipline Begins",
            "detail": "Cut mileage 25–35% while keeping short rhythm strides. Stop heavy lower-body strength; bank extra sleep.",
            "done": days_out < 10,
            "is_today": 7 < days_out <= 10,
        },
        {
            "days_out": 4,
            "label": "T-4d • Final Brief Touchpoint + Sleep Bank",
            "detail": "Last short threshold/race-pace touchpoint (2–3 × 5m) and prioritize 8h+ sleep (sleep 2 nights before race matters most).",
            "done": days_out < 4,
            "is_today": days_out in (4, 5, 6, 7),
        },
        {
            "days_out": carb_days,
            "label": f"T-{carb_days}d to T-1d • Carb-Load ({carb_lo_g}–{carb_hi_g}g carbs/day)",
            "detail": f"Target {carb_lo_g}–{carb_hi_g}g easy-to-digest carbs/day ({'8–10' if is_long_race else '6.5–8'} g/kg @ {wt_kg:g} kg): rice, oats, pasta, bananas, sports drink. Trim heavy fiber/fat.",
            "done": days_out < 1,
            "is_today": 1 <= days_out <= carb_days,
        },
        {
            "days_out": 1,
            "label": "T-1d • Rest, Electrolytes & Flat-Lay Kit",
            "detail": "Complete rest or 15m walk. Drink 500–750 ml electrolyte mix across the afternoon. Charge watch, pin bib, pack gels & pace band.",
            "done": days_out == 0,
            "is_today": days_out == 1,
        },
        {
            "days_out": 0,
            "label": "Race Morning • Breakfast & Controlled Start",
            "detail": f"Eat {int(round(wt_kg * 1.5))}–{int(round(wt_kg * 2.0))}g familiar carbs 2.5–3h pre-start + 500 ml fluids. Honor your 1st-half HR ceiling and start fueling at 25–30 min.",
            "done": False,
            "is_today": days_out == 0,
        },
    ]

    if days_out == 0:
        today_headline = f"RACE DAY: {upcoming_a_race.name} ({d_km:g} km) — Trust your taper and execute your pacing plan!"
    elif days_out <= carb_days:
        today_headline = f"T-{days_out}d • Carb-Load Active: aim for {carb_lo_g}–{carb_hi_g}g carbs + steady electrolytes today."
    else:
        today_headline = f"T-{days_out}d to {upcoming_a_race.name}: stay fresh, protect sleep, and avoid extra junk miles."

    return {
        "active": True,
        "race_id": upcoming_a_race.race_id,
        "race_name": upcoming_a_race.name,
        "race_date": upcoming_a_race.race_date.isoformat(),
        "distance_km": round(d_km, 1),
        "days_to_race": days_out,
        "body_weight_kg": round(wt_kg, 1),
        "carb_load_days": carb_days,
        "carb_load_g_per_day": f"{carb_lo_g}–{carb_hi_g}",
        "today_headline": today_headline,
        "milestones": milestones,
    }

def _fmt_signed_delta(delta_sec: float) -> str:
    s_int = int(round(delta_sec))
    if s_int == 0:
        return "0:00"
    sign = "-" if s_int < 0 else "+"
    a = abs(s_int)
    h = a // 3600
    m = (a % 3600) // 60
    s = a % 60
    if h > 0:
        return f"{sign}{h}:{m:02d}:{s:02d}"
    return f"{sign}{m}:{s:02d}"

def project_race_day_fitness_and_times(
    upcoming_a_race: Optional[RaceGoal],
    periodization: Optional[dict],
    daily_metrics: List[dict],
    zones_info: dict,
    cfg: EngineConfig,
    durability_profile: Optional[dict] = None,
    current_predictions: Optional[List[dict]] = None,
    gpx_course: Optional[dict] = None,
    today: Optional[date] = None,
) -> Optional[dict]:
    """
    Forward-simulates daily Coggan PMC EWMA (CTL/ATL/TSB) to the morning of the primary upcoming A-race
    and projects Race-Day finish times under both 100% Compliance (Upper-Bound Ceiling) and
    85% Realistic Compliance scenarios (v5.6.2).
    - Carries forward 28-day average daily cross-training TSS (scaled 50% in Taper, 25% in Race Week).
    - Uses pre-taper Peak CTL and Peak 4-week rolling running volume so tapering sheds fatigue without
      falsely penalizing endurance durability.
    - Holds Critical Speed and Pa:Hr at current baseline (no speculative CTL -> CS/Pa:Hr gain projections).
    """
    if upcoming_a_race is None or not daily_metrics or not periodization or not periodization.get("weeks"):
        return None

    ref_day = today or date.today()
    days_to_race = (upcoming_a_race.race_date - ref_day).days
    if days_to_race < 0:
        return None

    latest = daily_metrics[-1]
    cur_ctl = float(latest.get("ctl", 0.0) or 0.0)
    cur_atl = float(latest.get("atl", cur_ctl) or 0.0)
    cur_tsb = round(cur_ctl - cur_atl, 1)

    # Carry forward 28-day average daily cross-training TSS
    recent_28 = daily_metrics[-28:]
    avg_xt_tss = (
        sum(float(m.get("cross_train_tss", 0.0) or 0.0) for m in recent_28) / max(1, len(recent_28))
    )

    cs_s = float((zones_info or {}).get("cs_pace_sec_km") or 255.0)
    d_prime = float((zones_info or {}).get("d_prime_m") or 180.0)
    dur_prof = durability_profile or compute_durability_profile(daily_metrics)
    cur_pahr = dur_prof.get("median_pahr_90d")
    cur_wk_km = float(dur_prof.get("weekly_km_28d") or periodization.get("starting_weekly_km") or 30.0)

    base_preds = current_predictions or predict_race_times(
        cs_pace_sec_km=cs_s,
        d_prime_m=d_prime,
        ctl=cur_ctl,
        median_pahr_90d=cur_pahr,
        weekly_km_28d=cur_wk_km,
        upcoming_a_race=upcoming_a_race,
        gpx_course=gpx_course,
    )

    # Index periodization weeks by date span
    parsed_weeks = []
    for wk in periodization.get("weeks", []):
        try:
            ws = date.fromisoformat(str(wk["start_date"])[:10])
        except (KeyError, ValueError, TypeError):
            continue
        parsed_weeks.append((ws, ws + timedelta(days=7), wk))
    if not parsed_weeks:
        return None

    def _week_for_day(d: date) -> dict:
        for ws, we, wk in parsed_weeks:
            if ws <= d < we:
                return wk
        return parsed_weeks[-1][2]

    alpha_ctl = 1.0 - math.exp(-1.0 / max(10.0, float(cfg.tau1_fitness)))
    alpha_atl = 1.0 - math.exp(-1.0 / max(2.0, float(cfg.tau2_fatigue)))
    base_busso_state = seed_busso_state_from_metrics(daily_metrics, fallback_daily_tss=max(10.0, cur_ctl))
    cur_busso_p = float(base_busso_state.get("p", 0.0))
    cur_emig = compute_emig_endurance_factor(
        weekly_km=cur_wk_km,
        median_pahr_90d=cur_pahr,
        ctl=cur_ctl,
        taper_tsb=cur_tsb,
    )
    cur_emig_el = float(cur_emig["emig_endurance_el"])

    def _simulate_scenario(compliance_ratio: float, label: str) -> dict:
        sim_ctl = cur_ctl
        sim_atl = cur_atl
        sim_busso = dict(base_busso_state)
        peak_ctl = cur_ctl
        pre_taper_week_kms: List[float] = []
        seen_pre_taper_wks = set()

        for step in range(1, days_to_race + 1):
            d = ref_day + timedelta(days=step)
            if d >= upcoming_a_race.race_date:
                break
            wk = _week_for_day(d)
            phase = str(wk.get("phase") or "Build")
            wk_tss = float(wk.get("target_tss", 0.0) or 0.0)
            wk_km = float(wk.get("target_km", 0.0) or 0.0)
            wk_num = int(wk.get("week_num", 0))
            is_taper = "taper" in phase.lower()
            is_race_wk = "race week" in phase.lower()

            if is_race_wk:
                # Pre-race shakeout days carry reduced load (exclude race-day TSS itself); day before race = rest
                if d == (upcoming_a_race.race_date - timedelta(days=1)):
                    daily_run_tss = 0.0
                    daily_xt = 0.0
                else:
                    daily_run_tss = (wk_tss * 0.45 / 5.0) * compliance_ratio
                    daily_xt = avg_xt_tss * 0.25 * compliance_ratio
            elif is_taper:
                daily_run_tss = (wk_tss / 7.0) * compliance_ratio
                daily_xt = avg_xt_tss * 0.50 * compliance_ratio
            else:
                daily_run_tss = (wk_tss / 7.0) * compliance_ratio
                daily_xt = avg_xt_tss * compliance_ratio
                if wk_num not in seen_pre_taper_wks:
                    seen_pre_taper_wks.add(wk_num)
                    pre_taper_week_kms.append(wk_km * compliance_ratio)

            day_tss = daily_run_tss + daily_xt
            sim_ctl = sim_ctl + alpha_ctl * (day_tss - sim_ctl)
            sim_atl = sim_atl + alpha_atl * (day_tss - sim_atl)
            sim_busso = step_busso_day_state(sim_busso, day_tss)
            if not is_taper and not is_race_wk:
                peak_ctl = max(peak_ctl, sim_ctl)

        race_ctl = round(sim_ctl, 1)
        race_atl = round(sim_atl, 1)
        race_tsb = round(sim_ctl - sim_atl, 1)
        peak_ctl_r = round(max(peak_ctl, race_ctl), 1)
        ctl_delta = round(peak_ctl_r - cur_ctl, 1)

        # Peak 4-week rolling running volume before Taper (falls back to current 28d volume if already tapering)
        if pre_taper_week_kms:
            if len(pre_taper_week_kms) >= 4:
                peak_4wk_km = max(
                    sum(pre_taper_week_kms[j:j + 4]) / 4.0
                    for j in range(len(pre_taper_week_kms) - 3)
                )
            else:
                peak_4wk_km = sum(pre_taper_week_kms) / len(pre_taper_week_kms)
            eff_peak_wk_km = max(cur_wk_km, round(peak_4wk_km, 1))
        else:
            eff_peak_wk_km = cur_wk_km

        # Hold Critical Speed and Pa:Hr at current baseline (no speculative CTL -> CS/Pa:Hr gain projections)
        cs_gain_pct = 0.0
        proj_cs_s = cs_s
        proj_pahr = round(float(cur_pahr), 2) if cur_pahr is not None else None

        if 10.0 <= race_tsb <= 25.0:
            taper_status = "OPTIMAL_FRESH"
        elif race_tsb > 25.0:
            taper_status = "VERY_FRESH"
        elif race_tsb >= 0.0:
            taper_status = "MILDLY_FRESH"
        else:
            taper_status = "FATIGUED"

        preds = predict_race_times(
            cs_pace_sec_km=proj_cs_s,
            d_prime_m=d_prime,
            ctl=peak_ctl_r,
            median_pahr_90d=proj_pahr,
            weekly_km_28d=eff_peak_wk_km,
            upcoming_a_race=upcoming_a_race,
            gpx_course=gpx_course,
        )
        busso_p_race = round(float(sim_busso.get("p", 0.0)), 2)
        busso_k2_race = round(float(sim_busso.get("busso_k2_ratio", 1.0)), 3)
        busso_delta_pct = round(((busso_p_race - cur_busso_p) / max(abs(cur_busso_p), 10.0)) * 100.0, 1)
        emig_scen = compute_emig_endurance_factor(
            weekly_km=eff_peak_wk_km,
            median_pahr_90d=proj_pahr,
            ctl=peak_ctl_r,
            taper_tsb=race_tsb,
        )
        return {
            "label": label,
            "compliance_pct": int(round(compliance_ratio * 100)),
            "peak_ctl": peak_ctl_r,
            "ctl_build_delta": ctl_delta,
            "race_day_ctl": race_ctl,
            "race_day_atl": race_atl,
            "race_day_tsb": race_tsb,
            "taper_status": taper_status,
            "peak_4wk_km": round(eff_peak_wk_km, 1),
            "projected_cs_pace_sec_km": round(proj_cs_s, 1),
            "projected_cs_pace_fmt": f"{_fmt_duration(proj_cs_s)}/km",
            "cs_gain_pct": cs_gain_pct,
            "projected_pahr_pct": proj_pahr,
            "busso_performance_index": busso_p_race,
            "busso_fatigue_gain_k2": busso_k2_race,
            "busso_readiness_delta_pct": busso_delta_pct,
            "emig_endurance_el": emig_scen["emig_endurance_el"],
            "predictions": preds,
        }

    scen_100 = _simulate_scenario(1.00, "100% Compliance (Upper-Bound Ceiling)")
    scen_85 = _simulate_scenario(0.85, "85% Compliance (Realistic Target)")

    # Align Current vs 85% Realistic vs 100% Ceiling rows
    comparison_rows = []
    for idx_r, cur_p in enumerate(base_preds):
        p85 = scen_85["predictions"][idx_r] if idx_r < len(scen_85["predictions"]) else cur_p
        p100 = scen_100["predictions"][idx_r] if idx_r < len(scen_100["predictions"]) else cur_p
        d_km = float(cur_p["distance_km"])
        cur_tot = float(cur_p["pace_sec_km"]) * d_km
        tot_85 = float(p85["pace_sec_km"]) * d_km
        tot_100 = float(p100["pace_sec_km"]) * d_km
        d85 = round(tot_85 - cur_tot)
        d100 = round(tot_100 - cur_tot)
        comparison_rows.append({
            "event": cur_p["event"],
            "distance_km": cur_p["distance_km"],
            "is_target_race": bool(cur_p.get("is_target_race", False)),
            "current_time": cur_p["predicted_time"],
            "current_pace": cur_p["predicted_pace"],
            "realistic_85_time": p85["predicted_time"],
            "realistic_85_pace": p85["predicted_pace"],
            "realistic_85_pace_sec_km": p85["pace_sec_km"],
            "realistic_85_delta_sec": d85,
            "realistic_85_delta_fmt": _fmt_signed_delta(d85),
            "ceiling_100_time": p100["predicted_time"],
            "ceiling_100_pace": p100["predicted_pace"],
            "ceiling_100_pace_sec_km": p100["pace_sec_km"],
            "ceiling_100_delta_sec": d100,
            "ceiling_100_delta_fmt": _fmt_signed_delta(d100),
        })

    return {
        "race_id": upcoming_a_race.race_id,
        "race_name": upcoming_a_race.name,
        "race_date": upcoming_a_race.race_date.isoformat(),
        "distance_km": round(float(upcoming_a_race.distance_km), 2),
        "days_to_race": days_to_race,
        "weeks_to_race": round(days_to_race / 7.0, 1),
        "current_ctl": round(cur_ctl, 1),
        "current_atl": round(cur_atl, 1),
        "current_tsb": cur_tsb,
        "carried_daily_cross_train_tss": round(avg_xt_tss, 1),
        "current_busso_performance_index": round(cur_busso_p, 2),
        "current_emig_endurance_el": round(cur_emig_el, 3),
        "cs_gain_cap_pct": 0.0,
        "realistic_85": scen_85,
        "ceiling_100": scen_100,
        "comparison_rows": comparison_rows,
    }

def estimate_current_weekly_km(daily_metrics: Optional[List[dict]], fallback_km: float = 25.0) -> float:
    """
    Computes recency-weighted & disruption-resilient Week 1 starting volume (km/wk) (v5.6.1):
    - True layoff / detraining (>= 28 days of history and avg_28d < 5.0 km/wk) -> 15.0 km safe ramp-in.
    - Recency boost: when the athlete is actively building (last 14d avg > 28d avg), lifts anchor
      toward last 14d average, capped at max(1.20 * avg_28d, 0.75 * proven_365d_peak) so recent ramp-ups
      are not dragged down by older low-mileage weeks.
    - Disruption resilience: when recent 28d contains INJURY/ILLNESS/TRAVEL/RTR/Post-Race recovery days,
      blends toward prior 90d healthy volume (capped at max(1.25 * avg_wk, 0.75 * proven_365d_peak)).
    - Active low-volume runners (< 20.0 km/wk) -> floored at 20.0 km/wk.
    """
    floor_km = 20.0
    if not daily_metrics:
        return round(max(floor_km, float(fallback_km)), 1)
    recent = daily_metrics[-28:]
    span_weeks = max(1.0, len(recent) / 7.0)
    total_km = sum(float(m.get("run_km", 0.0) or 0.0) for m in recent)
    avg_28d = total_km / span_weeks
    if avg_28d < 5.0:
        if len(daily_metrics) >= 28:
            return 15.0
        return round(max(floor_km, float(fallback_km)), 1)

    hist_peak_km = estimate_historical_peak_weekly_km(daily_metrics)
    avg_wk = avg_28d

    # Recency-weighted anchor when athlete is actively ramping up over the last 14 days
    if len(recent) >= 14:
        recent_14 = recent[-14:]
        avg_14d = sum(float(m.get("run_km", 0.0) or 0.0) for m in recent_14) / 2.0
        if avg_14d > avg_28d:
            recency_cap = max(avg_28d * 1.20, hist_peak_km * 0.75) if hist_peak_km > 0 else (avg_28d * 1.20)
            avg_wk = min(avg_14d, recency_cap)

    # Disruption resilience for illness, injury, travel, RTR gate, or post-race recovery down weeks
    has_recent_disruption = any(
        (m.get("state_tag") in ("INJURY", "ILLNESS", "TRAVEL"))
        or bool(m.get("rtr_gate_active"))
        or bool(m.get("post_race_recovery_active"))
        for m in recent
    )
    if has_recent_disruption:
        healthy_90 = [
            float(m.get("run_km", 0.0) or 0.0)
            for m in daily_metrics[-90:]
            if m.get("state_tag") not in ("INJURY", "ILLNESS", "TRAVEL", "SYNC_GAP", "OFF_SEASON")
            and not bool(m.get("rtr_gate_active"))
            and not bool(m.get("post_race_recovery_active"))
        ]
        if len(healthy_90) >= 14:
            healthy_wk = (sum(healthy_90) / len(healthy_90)) * 7.0
            if healthy_wk > avg_wk:
                disrupt_cap = max(avg_wk * 1.25, hist_peak_km * 0.75) if hist_peak_km > 0 else (avg_wk * 1.25)
                avg_wk = min(healthy_wk, disrupt_cap)

    return round(max(floor_km, min(140.0, avg_wk)), 1)


def estimate_historical_peak_weekly_km(daily_metrics: Optional[List[dict]]) -> float:
    """
    Finds the athlete's highest sustained 28-day rolling weekly running volume (km/wk)
    over the last 365 days so peak projections reflect proven capacity rather than a temporary dip.
    """
    if not daily_metrics:
        return 0.0
    window = daily_metrics[-365:]
    if len(window) < 14:
        return 0.0
    kms = [float(m.get("run_km", 0.0) or 0.0) for m in window]
    best_wk = 0.0
    span = min(28, len(kms))
    cur_sum = sum(kms[:span])
    best_wk = max(best_wk, (cur_sum / span) * 7.0)
    for i in range(span, len(kms)):
        cur_sum += kms[i] - kms[i - span]
        best_wk = max(best_wk, (cur_sum / span) * 7.0)
    return round(min(150.0, best_wk), 1)


def estimate_tss_per_km(daily_metrics: Optional[List[dict]], fallback_ratio: float = 6.8) -> float:
    """
    Computes the athlete's personal 60-day median `run_tss / run_km` ratio (clamped to 4.5..11.0).
    Falls back to `6.8` when fewer than 5 valid running days exist in the 60-day window.
    """
    if not daily_metrics:
        return round(float(fallback_ratio), 2)
    ratios: List[float] = []
    for m in daily_metrics[-60:]:
        r_km = float(m.get("run_km", 0.0) or 0.0)
        r_tss = float(m.get("run_tss", 0.0) or 0.0)
        if r_km >= 3.0 and r_tss > 0.0:
            ratio = r_tss / r_km
            if 3.0 <= ratio <= 15.0:
                ratios.append(ratio)
    if len(ratios) < 5:
        return round(float(fallback_ratio), 2)
    med = statistics.median(ratios)
    return round(max(4.5, min(11.0, med)), 2)


def _completed_weeks(daily_metrics: Optional[List[dict]], current_monday: date, lookback_weeks: int = 6):
    """Returns (weekly_km, disrupted) for the last `lookback_weeks` completed Mon-Sun weeks (oldest first).
    Weeks with incomplete daily history are reported as km = -1.0 and disrupted = True."""
    by_date = {}
    for m in (daily_metrics or []):
        try:
            by_date[date.fromisoformat(str(m["date"])[:10])] = m
        except (KeyError, ValueError, TypeError):
            continue
    weeks_km: List[float] = []
    disrupted: List[bool] = []
    for k in range(lookback_weeks, 0, -1):
        w_start = current_monday - timedelta(weeks=k)
        days = [w_start + timedelta(days=i) for i in range(7)]
        if not all(d in by_date for d in days):
            weeks_km.append(-1.0)
            disrupted.append(True)
            continue
        weeks_km.append(sum(float(by_date[d].get("run_km", 0.0) or 0.0) for d in days))
        n_dis = sum(
            1 for d in days
            if by_date[d].get("state_tag") in ("INJURY", "ILLNESS")
            or by_date[d].get("rtr_gate_active")
            or by_date[d].get("post_race_recovery_active")
        )
        disrupted.append(n_dis >= 3)
    return weeks_km, disrupted


def _is_deload_week(weeks_km: List[float], i: int) -> bool:
    """Planning heuristic: a completed week is treated as a planned deload when it sits in 45%–85%
    of the mean of the two weeks before it (excluding 0 km / <45% full layoff weeks)."""
    if i < 2 or weeks_km[i] < 0 or weeks_km[i - 1] < 0 or weeks_km[i - 2] < 0:
        return False
    ref = (weeks_km[i - 1] + weeks_km[i - 2]) / 2.0
    return ref >= 15.0 and (0.45 * ref) <= weeks_km[i] <= (0.85 * ref)


def last_week_supports_build_step(daily_metrics: Optional[List[dict]], current_monday: date) -> bool:
    """True when this week may step up from last week's volume: at least 3 completed weeks are logged and
    the latest was not a cutback, layoff, injury/illness, return-to-run or post-race week."""
    weeks_km, disrupted = _completed_weeks(daily_metrics, current_monday, lookback_weeks=6)
    if sum(1 for v in weeks_km if v >= 0) < 3:
        return False
    i = len(weeks_km) - 1
    if weeks_km[i] < 0 or disrupted[i] or _is_deload_week(weeks_km, i):
        return False
    if i >= 2 and weeks_km[i - 1] >= 0 and weeks_km[i - 2] >= 0:
        ref = (weeks_km[i - 1] + weeks_km[i - 2]) / 2.0
        return not (ref >= 15.0 and weeks_km[i] < 0.45 * ref)
    return True


def pre_deload_baseline_km(daily_metrics: Optional[List[dict]], current_monday: date) -> Optional[float]:
    """When the most recent completed week was a deload, returns the mean of the two weeks before it
    (the volume to rebound to); otherwise None."""
    weeks_km, disrupted = _completed_weeks(daily_metrics, current_monday)
    i = len(weeks_km) - 1
    if i >= 2 and not disrupted[i] and _is_deload_week(weeks_km, i):
        return round((weeks_km[i - 1] + weeks_km[i - 2]) / 2.0, 1)
    return None


@dataclass(frozen=True)
class ShortBreak:
    """One week off running (7 days, or up to about 10 with adjacent rest), not caused by injury, illness or a race."""
    start: date
    end: date                # inclusive
    pre_break_km: float      # weekly volume the planner was anchored to when the break began


def find_short_break(
    daily_metrics: Optional[List[dict]],
    today: date,
    race_managed_days: Optional[set] = None,
    lookback_days: int = 42,
) -> Optional[ShortBreak]:
    """Finds a recent 7-day window, on any weekday, at < 45% of the volume of the two consistent weeks before it.

    Returns None for longer layoffs and when the window or the return contains injury, illness,
    return-to-run or race days: those must re-anchor on reduced volume. Thresholds are planning heuristics.
    """
    by_date: Dict[date, dict] = {}
    for m in daily_metrics or []:
        try:
            d = date.fromisoformat(str(m["date"])[:10])
        except (KeyError, ValueError, TypeError):
            continue
        if d < today:
            by_date[d] = m

    def _km(start: date, n: int) -> Optional[float]:
        rows = [by_date.get(start + timedelta(days=i)) for i in range(n)]
        return None if None in rows else sum(float(r.get("run_km") or 0.0) for r in rows)

    def _disrupted(d: date) -> bool:
        row = by_date.get(d, {})
        return (
            str(row.get("state_tag") or "").upper() in ("INJURY", "ILLNESS")
            or bool(row.get("rtr_gate_active"))
            or bool(row.get("post_race_recovery_active"))
        )

    managed = race_managed_days or set()
    found = []
    for back in range(7, lookback_days + 1):
        start = today - timedelta(days=back)
        off_km, w1, w2 = _km(start, 7), _km(start - timedelta(days=7), 7), _km(start - timedelta(days=14), 7)
        if off_km is None or w1 is None or w2 is None or min(w1, w2) < 15.0 or min(w1, w2) < 0.45 * max(w1, w2):
            continue
        ref = (w1 + w2) / 2.0
        if off_km >= 0.45 * ref:
            continue
        if any(d in managed for d in (start + timedelta(days=i) for i in range(7))):
            continue
        if any(_disrupted(start + timedelta(days=i)) for i in range(back)):
            continue
        if any(sum(_disrupted(start - timedelta(days=k + i)) for i in range(1, 8)) >= 3 for k in (0, 7)):
            continue
        # A longer layoff leaves some 14-day window around the break nearly empty.
        around = [_km(start - timedelta(days=k), 14) for k in range(8)]
        if any(v is not None and v < 0.25 * 2.0 * ref for v in around):
            continue
        # Prefer a calendar week so the result does not shift from day to day, then the emptiest window.
        found.append((start.weekday() != 0, round(off_km, 2), back, start))
    if not found:
        return None
    start = min(found)[3]
    before = [by_date[d] for d in sorted(by_date) if d < start]
    return ShortBreak(start=start, end=start + timedelta(days=6), pre_break_km=_auto_anchor_km(before, start))


def bridge_short_break(daily_metrics: List[dict], brk: ShortBreak) -> List[dict]:
    """History with the break cut out and earlier days moved up a week, so it does not dilute volume averages."""
    out = []
    for m in daily_metrics:
        d = date.fromisoformat(str(m["date"])[:10])
        if d < brk.start:
            out.append({**m, "date": (d + timedelta(days=7)).isoformat()})
        elif d > brk.end:
            out.append(m)
    return out


def _auto_anchor_km(daily_metrics: Optional[List[dict]], week_start: date, fallback_km: float = 25.0) -> float:
    """Weekly volume to plan from at `week_start`: recent average, corrected for planned deloads and one-off dips."""
    km = estimate_current_weekly_km(daily_metrics, fallback_km=fallback_km)
    rebound_km = pre_deload_baseline_km(daily_metrics, week_start)
    if rebound_km is None or rebound_km <= km:
        rebound_km = robust_build_anchor_km(daily_metrics, week_start) if km >= 20.0 else None
    if rebound_km is not None and rebound_km > km:
        km = min(rebound_km, round(km * 1.25, 1))
    return km


def robust_build_anchor_km(daily_metrics: Optional[List[dict]], current_monday: date) -> Optional[float]:
    """
    Returns a deload- & single-missed-week-resilient anchor (km/wk) from the last 4 completed
    weeks so a planned deload in the 28-day window or sporadic ~82% compliance does not drag
    down Build Week 2/3 or trigger a downward volume spiral.
    Skips rebound when the most recent completed week was a full layoff (<15 km or <45% prior avg).
    """
    weeks_km, disrupted = _completed_weeks(daily_metrics, current_monday, lookback_weeks=6)
    recent_idxs = [i for i in range(max(0, len(weeks_km) - 4), len(weeks_km)) if weeks_km[i] >= 0 and not disrupted[i]]
    if len(recent_idxs) < 2:
        return None
    latest_i = len(weeks_km) - 1
    if latest_i >= 2 and weeks_km[latest_i] >= 0:
        ref_latest = (max(0.0, weeks_km[latest_i - 1]) + max(0.0, weeks_km[latest_i - 2])) / 2.0
        if weeks_km[latest_i] < 15.0 or (ref_latest >= 15.0 and weeks_km[latest_i] < 0.45 * ref_latest):
            return None
    non_deload = [weeks_km[i] for i in recent_idxs if not _is_deload_week(weeks_km, i) and weeks_km[i] >= 15.0]
    if not non_deload:
        return None
    has_recent_deload = any(_is_deload_week(weeks_km, i) for i in recent_idxs)
    if has_recent_deload:
        # Preserve the latest pre-/post-deload build volume instead of averaging in the 78% deload week
        return round(max(non_deload[-2:]), 1)
    # Without a deload, 2nd-highest of the last 3-4 completed weeks ignores a single busy/missed week
    # while still honoring a genuine multi-week voluntary step-down.
    recent_vals = [weeks_km[i] for i in recent_idxs]
    if len(recent_vals) >= 3:
        return round(sorted(recent_vals)[-2], 1)
    return round(max(recent_vals), 1)


def classify_course_profile(
    distance_km: float,
    elevation_gain_m: float = 0.0,
    elevation_loss_m: Optional[float] = None,
    terrain: str = "ROAD",
) -> str:
    """
    Classifies a race course into FLAT | UPHILL | DOWNHILL | UNDULATING.
    Triggers hilly road specificity at >= 10 m/km gain OR >= 12 m/km loss (covering
    hilly marathons, Two Oceans 56 km, and Comrades Up/Down ~89 km).
    """
    d = max(1.0, float(distance_km or 21.1))
    gain = max(0.0, float(elevation_gain_m or 0.0))
    loss = max(0.0, float(elevation_loss_m)) if elevation_loss_m is not None else gain
    gain_ratio = gain / d
    loss_ratio = loss / d
    is_hilly = (str(terrain or "ROAD").upper() == "TRAIL") or (gain_ratio >= 10.0) or (loss_ratio >= 12.0)
    if not is_hilly:
        return "FLAT"
    if loss_ratio >= 12.0 and loss_ratio >= gain_ratio * 1.25:
        return "DOWNHILL"
    if gain_ratio >= 10.0 and gain_ratio >= loss_ratio * 1.25:
        return "UPHILL"
    return "UNDULATING"


def _peak_km_target_for_race(
    start_km: float,
    distance_km: Optional[float],
    historical_peak_km: float = 0.0,
    target_peak_km_override: Optional[float] = None,
    weekly_time_budget_km: Optional[float] = None,
) -> float:
    """
    Physiological Envelope Peak Volume Model (v5.4.4) — replaces static start_km multipliers:
    1. Honors explicit athlete `target_peak_km_override` when provided (clamped 20..160 km/wk).
    2. Uses race-distance physiological envelopes (recommended peak floor -> ceiling) combined
       with the athlete's 365-day proven historical capacity (`historical_peak_km * 1.12`),
       letting the week-by-week progressive ramp & CTL ramp cap govern what is safely reachable.
    3. Optionally respects the athlete's weekly available time budget from `day_constraints`.
    """
    if target_peak_km_override is not None and float(target_peak_km_override) > 0:
        return round(max(20.0, min(160.0, float(target_peak_km_override))), 1)

    s = max(15.0, float(start_km))
    hist = max(0.0, float(historical_peak_km or 0.0))

    if distance_km is None:
        base_target = max(s * 1.25, hist * 1.05, 35.0)
        peak = min(base_target, 85.0)
    else:
        d = float(distance_km)
        if d <= 12.0:
            floor_t, ceil_t, mult = 42.0, 90.0, 1.20
        elif d <= 25.0:
            floor_t, ceil_t, mult = 55.0, 105.0, 1.30
        elif d <= 45.0:
            floor_t, ceil_t, mult = 70.0, 120.0, 1.45
        elif d <= 65.0:
            floor_t, ceil_t, mult = 85.0, 130.0, 1.55
        else:
            floor_t, ceil_t, mult = 100.0, 145.0, 1.65

        proven_target = hist * 1.12 if hist > 0 else 0.0
        peak = min(ceil_t, max(floor_t, s * mult, proven_target))

    if weekly_time_budget_km is not None and float(weekly_time_budget_km) >= 20.0:
        peak = min(peak, float(weekly_time_budget_km))

    return round(max(s, peak), 1)


def day_phase_label(week: dict, day: date) -> str:
    """Phase for one day. Recovery can start or end mid-week, so `(Deload)` applies per day, not per week."""
    if "recovery_days" not in week:
        return str(week.get("phase") or "")
    base = str(week.get("base_phase") or week.get("phase") or "")
    return f"{base} (Deload)" if day.isoformat() in week["recovery_days"] else base


def get_week_context_for_date(
    target_day: date,
    periodization: Optional[dict],
    fallback_phase: str = "Build",
    fallback_km: Optional[float] = None,
) -> Tuple[str, Optional[float], float]:
    """Resolves `(macrocycle_phase, week_target_km, week_target_vert_m)` for `target_day`."""
    if not periodization or not periodization.get("weeks"):
        return fallback_phase, fallback_km, 0.0
    for wk in periodization["weeks"]:
        try:
            w_start = date.fromisoformat(wk["start_date"])
        except (KeyError, ValueError, TypeError):
            continue
        if w_start <= target_day < (w_start + timedelta(days=7)):
            return day_phase_label(wk, target_day) or fallback_phase, float(wk["target_km"]), float(wk.get("target_vert_m", 0.0))
    last_wk = periodization["weeks"][-1]
    return (
        str(last_wk.get("phase") or fallback_phase),
        float(last_wk.get("target_km", fallback_km or 50.0)),
        float(last_wk.get("target_vert_m", 0.0)),
    )


def get_prev_week_phase_for_date(
    target_day: date,
    periodization: Optional[dict],
) -> Optional[str]:
    """Returns the macrocycle phase string of the week immediately preceding `target_day`'s week, or None."""
    if not periodization or not periodization.get("weeks"):
        return None
    weeks = periodization["weeks"]
    for idx, wk in enumerate(weeks):
        try:
            w_start = date.fromisoformat(wk["start_date"])
        except (KeyError, ValueError, TypeError):
            continue
        if w_start <= target_day < (w_start + timedelta(days=7)):
            if idx > 0:
                prev_p = str(weeks[idx - 1].get("phase") or "").strip()
                return prev_p or None
            raw_prev = wk.get("prev_phase")
            return str(raw_prev).strip() if raw_prev else None
    return None


_RECOVERY_REASONS = {
    "LOAD_DEBT": "recent training has outpaced the load you are used to",
    "STRAIN": "sustained strain detected",
    "ATHLETE": "you accepted the suggested recovery",
}


def _race_managed_days(races: List[RaceGoal]) -> set:
    """Days whose volume is set by race rules (taper, race week, post-race), so recovery cannot start there."""
    out = set()
    for r in races:
        prio, dist = r.priority.upper(), float(r.distance_km)
        if prio not in ("A", "B"):
            continue
        race_monday = r.race_date - timedelta(days=r.race_date.weekday())
        ultra = dist > 65.0
        before = (3 if ultra else 2) if prio == "A" else 0
        after = post_race_recovery_weeks(r)
        out.update(race_monday + timedelta(days=i) for i in range(-7 * before, 7 * (after + 1)))
    return out


def apply_long_run_today(state_vector: dict, today: date, periodization: dict, daily_metrics: List[dict]) -> None:
    """Applies this week's planned long run to today's state vector."""
    context = long_run_context(today, periodization)
    if context is not None:
        apply_long_run(
            state_vector, today, context, reference_km(training_runs(daily_metrics, context["race_dates"]), today)
        )


def _pre_race_weekly_km(daily_metrics: Optional[List[dict]], race: RaceGoal) -> float:
    """Usual weekly volume before a race that has already been run (the best three of the last four full weeks)."""
    race_monday = race.race_date - timedelta(days=race.race_date.weekday())
    weeks_km = sorted(_completed_weeks(daily_metrics, race_monday, lookback_weeks=4)[0])[1:]
    return sum(weeks_km) / 3.0 if weeks_km and weeks_km[0] > 0.0 else 0.0


def recovery_inputs(daily_metrics: List[dict], cfg_snap: EngineConfig) -> dict:
    """Recovery arguments for `build_periodization_plan()`, shared by every caller so plans agree."""
    return {
        "strain_days": compute_strain_days(daily_metrics, cfg_snap),
        "athlete_recovery": cfg_snap.athlete_recovery,
        "day_load_weights": week_load_weights(cfg_snap),
    }


def build_plateau_notice(periodization: dict, rebuild, today: date, dismissed_until: str = "", ran_today: bool = False) -> Optional[dict]:
    """Suggests a recovery week after a long steady stretch. Never changes the plan by itself.

    `rebuild(athlete_recovery)` returns the plan that accepting the notice would produce.
    """
    status = periodization["recovery_status"]
    since = status["days_since_low_load"]
    week = periodization["weeks"][0]
    if since is None or since < PLATEAU_NOTICE_DAYS or status["active"] or week["plan_mode"] != "build":
        return None
    if dismissed_until and today.isoformat() < dismissed_until:
        return None
    start = today + timedelta(days=1) if ran_today else today
    offer = {"start": start.isoformat(), "end": (start + timedelta(days=MANUAL_RECOVERY_DAYS)).isoformat()}
    preview = rebuild(offer)
    pairs = [
        {"start_date": a["start_date"], "current_km": a["target_km"], "suggested_km": b["target_km"]}
        for a, b in zip(periodization["weeks"][:2], preview["weeks"][:2])
        if b["target_km"] < a["target_km"]
    ]
    if not pairs:
        return None
    return {
        "days_since_low_load": since,
        "recovery": offer,
        "days": MANUAL_RECOVERY_DAYS,
        "multiplier": SUGGESTED_MULT,
        "weeks": pairs,
    }


PEAK_STRETCH_WARN_RATIO = 1.5  # planning heuristic, not an injury threshold


def summarize_plan(periodization: dict, today: date, default_weeks: int = 16) -> dict:
    """Headline numbers up to and including the next A-race week, or `default_weeks` when there is none."""
    weeks = periodization["weeks"]
    race_idx, race_name = next(
        ((i, r["name"]) for i, w in enumerate(weeks) for r in w["races"] if str(r["priority"]).upper() == "A"),
        (default_weeks - 1, None),
    )
    weeks = weeks[:race_idx + 1]
    recovery_days = [d for w in weeks for d in w["recovery_days"] if d >= today.isoformat()]
    peak_km = max(w["target_km"] for w in weeks)
    best_km = periodization["historical_peak_km"]
    return {
        "peak_km": round(peak_km, 1),
        "best_4wk_km": best_km,
        "peak_is_stretch": bool(best_km > 0 and peak_km > PEAK_STRETCH_WARN_RATIO * best_km),
        "build_rate_pct": periodization["effective_ramp_cap_pct"],
        "recovery_days": len(recovery_days),
        "first_recovery": recovery_days[0] if recovery_days else None,
        "load_triggers_recovery": any(w["recovery_trigger"] == "LOAD_DEBT" for w in weeks),
        "build_on_hold": periodization["compliance_throttle"],
        "time_capped": periodization["time_ceiling_capped"],
        "race_name": race_name,
        "weeks": [
            {
                "start_date": w["start_date"],
                "km": w["target_km"],
                "kind": "recovery" if w["plan_mode"] == "recovery" else ("build" if w["base_phase"] in BUILD_PHASES else "race"),
            }
            for w in weeks
        ],
    }


BUILD_PHASES = {"General Base", "Long-Term Foundation", "General Prep", "Build", "Peak / Specific"}


def build_periodization_plan(
    races: List[RaceGoal],
    horizon_weeks: int = 52,
    base_weekly_km: Optional[float] = None,
    current_weekly_km: Optional[float] = None,
    daily_metrics: Optional[List[dict]] = None,
    tss_per_km: Optional[float] = None,
    max_volume_ramp_pct: float = 0.08,
    compliance_throttle: bool = False,
    max_ctl_ramp_per_week: float = 6.0,
    weekly_time_budget_km: Optional[float] = None,
    starting_weekly_km_override: Optional[float] = None,
    today: Optional[date] = None,
    max_weekly_run_hours: Optional[float] = None,
    risk_tolerance: str = "NORMAL",
    strain_days: Optional[List[date]] = None,
    athlete_recovery: Optional[dict] = None,
    day_load_weights: Optional[Tuple[float, ...]] = None,
    long_run_limits: Optional[LongRunSettings] = None,
) -> dict:
    """
    Individualized Progressive 104-week Multi-Goal Periodization Engine.
    - Anchors Week 1 to actual 28-day rolling running volume (floored at 20.0 km),
      protected against deload-window drag and single-week dips.
    - Uses personal 60-day median `run_tss / run_km` (fallback 6.8) for weekly `target_tss`.
    - Starts recovery periods from recovery debt, observed strain (`strain_days`) or an athlete-accepted
      plateau recovery, never from a count of weeks (ADR-0008).
    - Sets a long-run distance for each week before A/B races of 42 km or more (ADR-0009).
    - Uses the Busso (2003) coordinate search for taper multipliers only (ADR-0007).
    """
    today = today or date.today()
    monday = today - timedelta(days=today.weekday())

    # Retain recently completed races (past 3 weeks) so Post-Race Recovery and Post-B-Race Recovery
    # continue to execute live after race day instead of vanishing at midnight.
    recent_race_cutoff = monday - timedelta(weeks=3)
    relevant_races = sorted([r for r in races if r.race_date >= recent_race_cutoff], key=lambda r: r.race_date)
    future_races = [r for r in relevant_races if r.race_date >= today]
    a_races = [r for r in relevant_races if r.priority.upper() == "A"]

    if horizon_weeks <= 0:
        if future_races:
            max_w = ((future_races[-1].race_date - monday).days // 7) + 4
            horizon_weeks = max(16, min(104, max_w))
        else:
            horizon_weeks = 26
    horizon_weeks = max(16, min(104, horizon_weeks))

    # Index upcoming races for display (w_idx >= 0) and recent races (w_idx >= -3) for recovery.
    race_by_week: Dict[int, List[RaceGoal]] = {}
    for r in future_races:
        w_idx = (r.race_date - monday).days // 7
        if w_idx >= 0:
            race_by_week.setdefault(w_idx, []).append(r)

    a_race_week_map: Dict[int, RaceGoal] = {}
    for r in a_races:
        w_idx = (r.race_date - monday).days // 7
        if w_idx >= -3:
            if w_idx not in a_race_week_map or r.distance_km > a_race_week_map[w_idx].distance_km:
                a_race_week_map[w_idx] = r
    a_race_weeks = sorted(a_race_week_map.keys())

    # Track stepping-stone qualifier B-races (>= 40 km or is_qualifier=True) preceding an ultra A-race (>= 50 km)
    qualifier_b_map: Dict[int, RaceGoal] = {}
    long_b_race_weeks = set()
    for r in relevant_races:
        if r.priority.upper() == "B":
            w_idx = (r.race_date - monday).days // 7
            if w_idx < -2:
                continue
            is_qual_dist = float(r.distance_km) >= 40.0 or bool(getattr(r, "is_qualifier", False))
            has_later_ultra_a = any(
                aw > w_idx and float(a_race_week_map[aw].distance_km) >= 50.0
                for aw in a_race_weeks
            )
            if is_qual_dist and has_later_ultra_a:
                if w_idx not in qualifier_b_map or r.distance_km > qualifier_b_map[w_idx].distance_km:
                    qualifier_b_map[w_idx] = r
            elif float(r.distance_km) >= 40.0:
                long_b_race_weeks.add(w_idx)

    auto_detected_km = (
        estimate_current_weekly_km(daily_metrics, fallback_km=base_weekly_km or 25.0)
        if daily_metrics is not None
        else (max(20.0, float(base_weekly_km)) if base_weekly_km is not None else 40.0)
    )
    starting_anchor_source = "AUTO_28D"
    single_week_rebound_target_km: Optional[float] = None
    hold_first_week = False
    race_managed_days = _race_managed_days(relevant_races)
    short_break = find_short_break(daily_metrics, today, race_managed_days)
    if current_weekly_km is not None:
        initial_km = max(15.0, float(current_weekly_km))
    elif starting_weekly_km_override is not None and float(starting_weekly_km_override) > 0:
        initial_km = round(max(15.0, min(150.0, float(starting_weekly_km_override))), 1)
        starting_anchor_source = "MANUAL_OVERRIDE"
    else:
        initial_km = _auto_anchor_km(daily_metrics, monday, base_weekly_km or 25.0) if daily_metrics else auto_detected_km
        if short_break is not None:
            pre_break_km = short_break.pre_break_km
            days_back = (monday - short_break.end).days - 1  # days between the break and this week
            last_week_km = _completed_weeks(daily_metrics, monday, lookback_weeks=1)[0][0]
            if days_back >= 11:
                # Return finished: plan from history without the break, so it stops diluting the averages.
                initial_km = max(
                    initial_km,
                    _auto_anchor_km(bridge_short_break(daily_metrics, short_break), monday, base_weekly_km or 25.0),
                )
            elif initial_km < pre_break_km:
                starting_anchor_source = "SINGLE_WEEK_RETURN"
                if days_back >= 4 and last_week_km >= 0.70 * pre_break_km:
                    initial_km = pre_break_km  # second week back, after a completed step-in week
                    hold_first_week = True
                else:
                    initial_km = max(initial_km, round(max(20.0, pre_break_km * 0.85), 1))
                    single_week_rebound_target_km = pre_break_km
                    hold_first_week = True

    personal_tss_ratio = (
        round(max(4.5, min(11.0, float(tss_per_km))), 2)
        if tss_per_km is not None
        else estimate_tss_per_km(daily_metrics, fallback_ratio=6.8)
    )
    historical_peak_km = estimate_historical_peak_weekly_km(daily_metrics)
    _rt_alias = {
        "ULTRA_CONSERVATIVE": "VERY_LOW",
        "CONSERVATIVE": "LOW",
        "BALANCED": "NORMAL",
        "ASSERTIVE": "HIGH",
        "AGGRESSIVE": "VERY_HIGH",
    }
    _raw_rt = str(risk_tolerance or "NORMAL").strip().upper().replace("-", "_").replace(" ", "_")
    eff_risk_tolerance = normalize_risk_tolerance(_rt_alias.get(_raw_rt, _raw_rt))
    rt_vol = risk_tolerance_volume_params(eff_risk_tolerance)
    _frandsen_ladder_ratio = float(rt_vol["frandsen_max_ratio"])
    rt_max_ramp = float(rt_vol["max_weekly_ramp_pct"])
    ctl_ramp_scale = max(0.65, min(1.45, float(max_ctl_ramp_per_week or 6.0) / 6.0))
    base_ramp = max(0.03, min(0.25, float(max_volume_ramp_pct)))
    if rt_max_ramp < 0.08:
        base_ramp = min(base_ramp, rt_max_ramp)
    ramp_cap = round(max(0.03, min(0.25, base_ramp * ctl_ramp_scale)), 4)
    abs_step_cap = round(max(2.2, min(6.5, 3.8 * ctl_ramp_scale)), 2)

    start_km = initial_km
    running_base_km = start_km
    peak_reached_km = start_km
    time_ceiling_active = (
        max_weekly_run_hours is not None
        and float(max_weekly_run_hours) > 0.0
        and weekly_time_budget_km is not None
        and float(weekly_time_budget_km) > 0.0
    )
    time_ceiling_km = round(float(weekly_time_budget_km), 1) if time_ceiling_active else None
    time_ceiling_capped = False
    if time_ceiling_active and running_base_km > time_ceiling_km + 0.05:
        running_base_km = time_ceiling_km
        peak_reached_km = time_ceiling_km
        time_ceiling_capped = True
    busso_state = (
        seed_busso_state_from_metrics(daily_metrics, fallback_daily_tss=(initial_km * personal_tss_ratio) / 7.0)
        if daily_metrics
        else steady_state_busso_state((initial_km * personal_tss_ratio) / 7.0)
    )
    _macro_cfg = EngineConfig(risk_tolerance=eff_risk_tolerance)
    planned_wk_km_hist: List[float] = [float(initial_km)] * 4
    seed_max_run_km = round(max(10.0, min(0.32 * float(initial_km), 18.0)), 1)
    if daily_metrics:
        recent_mr = [
            float(m.get("today_max_run_km") or m.get("prior_30d_max_run_km") or 0.0)
            for m in daily_metrics[-30:]
            if isinstance(m, dict)
        ]
        if recent_mr and max(recent_mr) > 0.0:
            seed_max_run_km = round(max(10.0, max(recent_mr)), 1)
    max_run_ladder: List[float] = [seed_max_run_km] * 4
    # Recovery state (ADR-0008): replay logged days, then keep stepping the same machine through planned days.
    rec_limit = debt_limit(eff_risk_tolerance)
    weights = day_load_weights or UNIFORM_WEEK
    logged_loads = daily_run_loads(daily_metrics, personal_tss_ratio)
    strain_set = set(strain_days or [])
    history_strain = {d for d in strain_set if d < today}
    strained_today = today in strain_set
    # Chronic load is held through a short break, and until it leaves the 7-day mean. Otherwise returning to
    # the volume already absorbed before the break would register as overload.
    hold_chronic = (
        {short_break.start + timedelta(days=i) for i in range(13)} if short_break is not None else set()
    )
    rec_state, rec_log = replay_history(
        logged_loads,
        until=today,
        limit=rec_limit,
        floor=20.0 * personal_tss_ratio / 7.0,
        fallback_daily_load=(initial_km * personal_tss_ratio) / 7.0,
        strain_days=history_strain,
        athlete_recovery=athlete_recovery,
        race_managed_days=race_managed_days,
        hold_chronic_days=hold_chronic,
    )
    last_week = {monday - timedelta(days=i) for i in range(1, 8)}
    step_up_first_week = not hold_first_week and last_week_supports_build_step(daily_metrics, monday) and not any(
        r["recovery"] for r in rec_log if r["date"] in last_week
    )
    logged_recovery = {r["date"]: r for r in rec_log if r["date"] >= monday and r["recovery"]}
    forecast_strain_until = today
    if strained_today:
        # The detector cannot be forecast. Assume strain lasts a week in total, or 2 more days if longer already.
        ran = rec_state.days_active(today - timedelta(days=1)) if rec_state.trigger == "STRAIN" else 0
        forecast_strain_until = today + timedelta(days=max(2, STRAIN_FORECAST_DAYS - ran))
    taper_plan_by_a_race: Dict[int, dict] = {}
    pre_qual_base_by_week: Dict[int, float] = {}
    # Weekly volume climbs back in steps after a B-race of 42 km or more (ADR-0009 section 4).
    long_b_races = [r for r in relevant_races if r.priority.upper() == "B" and is_long_race(r)]
    pre_race_km: Dict[str, float] = {
        r.race_id: _pre_race_weekly_km(daily_metrics, r) for r in long_b_races if r.race_date < today
    }
    weeks = []

    for w in range(horizon_weeks):
        w_start = monday + timedelta(weeks=w)
        w_races = race_by_week.get(w, [])

        post_a_matches = [
            (w - aw, 3 if float(a_race_week_map[aw].distance_km) > 65.0 else 2)
            for aw in a_race_weeks
            if 0 < (w - aw) <= (3 if float(a_race_week_map[aw].distance_km) > 65.0 else 2)
        ]
        post_a = bool(post_a_matches)
        next_a_list = [aw for aw in a_race_weeks if aw >= w]
        weeks_to_a = (next_a_list[0] - w) if next_a_list else None
        next_a_obj = a_race_week_map[next_a_list[0]] if next_a_list else None
        next_a_dist = next_a_obj.distance_km if next_a_obj else None
        next_a_elev = float(getattr(next_a_obj, "elevation_gain_m", 0.0) or 0.0) if next_a_obj else 0.0
        next_a_loss = (
            float(next_a_obj.effective_elevation_loss_m())
            if (next_a_obj is not None and hasattr(next_a_obj, "effective_elevation_loss_m"))
            else next_a_elev
        )
        next_a_terrain = str(getattr(next_a_obj, "terrain", "ROAD") or "ROAD").upper() if next_a_obj else "ROAD"
        next_a_vert_ratio = (next_a_elev / next_a_dist) if (next_a_dist and next_a_dist > 0) else 0.0
        next_a_loss_ratio = (next_a_loss / next_a_dist) if (next_a_dist and next_a_dist > 0) else 0.0
        course_profile = classify_course_profile(next_a_dist or 21.1, next_a_elev, next_a_loss, next_a_terrain)
        is_trail_or_hilly = (course_profile != "FLAT")
        eff_vert_ratio = max(next_a_vert_ratio, 18.0 if next_a_terrain == "TRAIL" else 10.0) if is_trail_or_hilly else 0.0
        eff_loss_ratio = max(next_a_loss_ratio, eff_vert_ratio) if is_trail_or_hilly else 0.0
        next_a_peak_override = getattr(next_a_obj, "target_peak_km", None) if next_a_obj is not None else None
        peak_anchor_km = max(start_km, single_week_rebound_target_km or 0.0)
        cycle_peak_km = _peak_km_target_for_race(
            peak_anchor_km,
            next_a_dist,
            historical_peak_km=historical_peak_km,
            target_peak_km_override=next_a_peak_override,
            weekly_time_budget_km=weekly_time_budget_km,
        )
        uncapped_cycle_peak_km = cycle_peak_km
        if time_ceiling_active:
            uncapped_cycle_peak_km = _peak_km_target_for_race(
                peak_anchor_km,
                next_a_dist,
                historical_peak_km=historical_peak_km,
                target_peak_km_override=next_a_peak_override,
                weekly_time_budget_km=None,
            )
            cycle_peak_km = min(cycle_peak_km, time_ceiling_km)
        taper_len = 3 if (next_a_dist is not None and float(next_a_dist) > 65.0) else 2

        same_week_past_a = (w == 0 and 0 in a_race_week_map and a_race_week_map[0].race_date < today)
        same_week_past_q = (w == 0 and 0 in qualifier_b_map and qualifier_b_map[0].race_date < today)
        next_a_idx = next_a_list[0] if next_a_list else None
        busso_k2_pre = float(busso_state.get("busso_k2_ratio", 1.0))
        plan_mode = "build"
        volume_multiplier: Optional[float] = None
        plan_rationale = ""
        is_build_week = False
        returning = False
        recovery_dates: List[date] = []
        recovery_trigger: Optional[str] = None
        reset_cycle_busso = False

        is_deload = False
        if any(r.priority == "A" for r in w_races):
            phase = "Race Week (A)"
            plan_mode = "race"
            volume_multiplier = 0.50
            target_km = round(peak_reached_km * 0.50, 1)
            focus = "Race execution, neuromuscular sharpness, full glycogen loading."
            key_sessions = "2x 20m easy + strides | A-Race Execution"
            plan_rationale = f"Race week shakeout (k₂ {busso_k2_pre:.2f}×): sharpen freshness for execution."
        elif post_a or same_week_past_a:
            phase = "Post-Race Recovery"
            plan_mode = "post_race"
            if same_week_past_a:
                rec_len = 3 if float(a_race_week_map[0].distance_km) > 65.0 else 2
                off = 1
            else:
                off, rec_len = min(post_a_matches, key=lambda x: x[0])
            if rec_len == 3:
                rec_mult = 0.35 if off == 1 else (0.55 if off == 2 else 0.72)
            else:
                rec_mult = 0.42 if off == 1 else 0.62
            volume_multiplier = rec_mult
            target_km = round(peak_reached_km * rec_mult, 1)
            focus = "Tissue repair, autonomic rebound, zero structured intensity."
            key_sessions = "Easy Z1-Z2 jogging / cross-training only"
            plan_rationale = f"Post-race recovery step ({int(round(rec_mult * 100))}%, k₂ {busso_k2_pre:.2f}×)."
            if not same_week_past_a and off == rec_len:
                running_base_km = max(20.0, round(peak_reached_km * 0.72, 1))
                peak_reached_km = running_base_km
                start_km = running_base_km
                reset_cycle_busso = True
        elif weeks_to_a is not None and weeks_to_a <= taper_len:
            phase = "Taper"
            plan_mode = "taper"
            tp_key = next_a_idx if next_a_idx is not None else -1
            if tp_key not in taper_plan_by_a_race:
                taper_plan_by_a_race[tp_key] = optimize_taper_multipliers(
                    peak_weekly_km=peak_reached_km,
                    tss_per_km=personal_tss_ratio,
                    taper_weeks=taper_len,
                    pre_taper_busso=busso_state,
                    risk_tolerance=eff_risk_tolerance,
                )
            tp = taper_plan_by_a_race[tp_key]
            taper_idx = max(0, min(len(tp["multipliers"]) - 1, taper_len - weeks_to_a))
            taper_mult = float(tp["multipliers"][taper_idx])
            volume_multiplier = taper_mult
            target_km = round(peak_reached_km * taper_mult, 1)
            focus = "Reduce volume with intensity touchpoints to shed fatigue while retaining >=95% fitness."
            key_sessions = "Short Threshold touchpoint | Easy Z2 + Strides"
            plan_rationale = str(tp["rationale"])
        else:
            if weeks_to_a is not None:
                # Distance-aware build urgency (still strictly bounded by CTL-coupled ramp_cap)
                dist_urgency = 0.78 if (next_a_dist is not None and next_a_dist <= 12.0) else (
                    0.88 if (next_a_dist is not None and next_a_dist <= 25.0) else (
                        0.96 if (next_a_dist is not None and next_a_dist <= 45.0) else 1.0
                    )
                )
                if weeks_to_a <= (taper_len + 4):
                    phase = "Peak / Specific"
                    phase_step = ramp_cap * 0.85 * dist_urgency
                    phase_cap = cycle_peak_km
                    focus = "Race-pace finish long runs, threshold intervals, and race fueling."
                    key_sessions = "Race-Pace Long Run | Threshold | VO2max"
                elif weeks_to_a <= 14:
                    phase = "Build"
                    phase_step = ramp_cap * 1.00 * dist_urgency
                    phase_cap = cycle_peak_km * 0.96
                    focus = "Lactate threshold expansion, hill strength, and progressive aerobic volume."
                    key_sessions = "Threshold | Hill Repeats | Progressive Long Run"
                elif weeks_to_a <= 24:
                    phase = "General Prep"
                    phase_step = ramp_cap * 0.88 * dist_urgency
                    phase_cap = cycle_peak_km * 0.88
                    focus = "Aerobic base, hill repeats, strides, and mechanical durability."
                    key_sessions = "Easy + Strides | Hill Repeats | Long Run"
                else:
                    phase = "Long-Term Foundation"
                    phase_step = ramp_cap * 0.72 * dist_urgency
                    phase_cap = cycle_peak_km * 0.82
                    focus = "Consistent aerobic frequency, strides, and injury resilience."
                    key_sessions = "Aerobic Base | Strides | Cross-Training"
            else:
                phase = "General Base"
                phase_step = ramp_cap * 0.75
                phase_cap = cycle_peak_km
                focus = "Build aerobic durability, with recovery when accumulated load calls for it."
                key_sessions = "Easy + Strides | Tempo Z3 | Long Run"

            for r in long_b_races:
                if r in w_races:
                    pre_race_km.setdefault(r.race_id, running_base_km)
            return_cap_km: Optional[float] = None
            for r in long_b_races:
                mult = return_volume_mult(r, w_start)
                if mult is not None and pre_race_km.get(r.race_id, 0.0) > 0.0:
                    return_cap_km = max(20.0, mult * pre_race_km[r.race_id])

            returning = return_cap_km is not None and return_cap_km < running_base_km

            has_b_race = any(r.priority == "B" for r in w_races)
            post_qual_match = None
            for qw, q_race in qualifier_b_map.items():
                q_rec_len = 2 if float(q_race.distance_km) >= 50.0 else 1
                if 0 < (w - qw) <= q_rec_len:
                    post_qual_match = (qw, w - qw, q_rec_len, q_race)
                    break

            # Planning heuristics: B-race / qualifier mini-taper and recovery volume multipliers
            # (0.72, 0.78 mini-tapers; 0.45, 0.55, 0.62, 0.68 recovery steps; 0.92 post-qualifier base handoff)
            if same_week_past_q:
                q_race = qualifier_b_map[0]
                is_deload = True
                phase = "Post-B-Race Recovery"
                q_rec_len = 2 if float(q_race.distance_km) >= 50.0 else 1
                rec_mult = 0.45 if q_rec_len == 2 else 0.55
                target_km = round(running_base_km * rec_mult, 1)
                focus = f"Post-qualifier tissue repair ({q_race.name}, {q_race.distance_km:g} km); easy aerobic only before ultra peak."
                key_sessions = "Easy Z1-Z2 recovery runs only"
            elif w in qualifier_b_map:
                pre_qual_base_by_week[w] = running_base_km
                phase = "Qualifier Mini-Taper"
                target_km = round(running_base_km * 0.72, 1)
                focus = "Fresh legs for seeding qualifier / stepping-stone B-race without losing ultra aerobic base."
                key_sessions = "2x Easy Z2 + Strides | Qualifier B-Race Execution"
            elif post_qual_match is not None:
                qw, q_off, q_rec_len, q_race = post_qual_match
                pre_q_km = pre_qual_base_by_week.get(qw, running_base_km)
                is_deload = True
                phase = "Post-B-Race Recovery"
                if q_rec_len == 2:
                    rec_mult = 0.45 if q_off == 1 else 0.68
                else:
                    rec_mult = 0.55
                target_km = round(pre_q_km * rec_mult, 1)
                focus = f"Post-qualifier tissue repair ({q_race.name}, {q_race.distance_km:g} km); easy aerobic only before ultra peak."
                key_sessions = "Easy Z1-Z2 recovery runs only"
                if q_off == q_rec_len:
                    # Preserve >= 90% of pre-qualifier base for smooth handoff into ultra Peak / Specific
                    running_base_km = max(20.0, round(pre_q_km * 0.92, 1))
            elif has_b_race:
                phase = "B-Race Mini-Taper"
                target_km = round(running_base_km * 0.78, 1)
                key_sessions = "Easy Z2 + Strides | B-Race Effort"
            elif (w - 1) in long_b_race_weeks:
                is_deload = True
                phase = "Post-B-Race Recovery"
                target_km = round(running_base_km * 0.62, 1)
                focus = "Post-stepping-stone race tissue repair (marathon/ultra B-race); easy aerobic only."
                key_sessions = "Easy Z1-Z2 recovery runs only"
            else:
                is_build_week = True
                if w_start < today:
                    monday_recovering = w_start in logged_recovery
                else:
                    monday_recovering = decide_day(
                        rec_state, w_start, rec_limit, strained_today and w_start < forecast_strain_until, athlete_recovery
                    ).active
                # Hold volume while recovering and for the first week back, so load does not outrun adaptation again.
                if not compliance_throttle and not monday_recovering and not returning:
                    if w == 1 and single_week_rebound_target_km is not None:
                        if (
                            time_ceiling_active
                            and cycle_peak_km < uncapped_cycle_peak_km - 0.05
                            and single_week_rebound_target_km > phase_cap + 0.05
                        ):
                            time_ceiling_capped = True
                        running_base_km = round(max(running_base_km, min(phase_cap, single_week_rebound_target_km)), 1)
                    elif (w > 0 and not weeks[-1]["recovery_days"]) or (w == 0 and step_up_first_week):
                        step_km = max(running_base_km * phase_step, 1.5 * ctl_ramp_scale)
                        max_allowed_step = max(running_base_km * ramp_cap, abs_step_cap)
                        next_km = running_base_km + min(step_km, max_allowed_step)
                        if time_ceiling_active and cycle_peak_km < uncapped_cycle_peak_km - 0.05 and next_km > phase_cap + 0.05:
                            time_ceiling_capped = True
                        running_base_km = round(max(running_base_km, min(phase_cap, next_km)), 1)
                if time_ceiling_active and running_base_km > time_ceiling_km + 0.05:
                    running_base_km = time_ceiling_km
                    time_ceiling_capped = True

        if is_build_week:
            held_until = max(
                (r.race_date + timedelta(days=HARD_SESSION_HOLD_DAYS) for r in (races or [])
                 if float(r.distance_km or 0.0) >= LONG_RACE_KM and r.race_date < w_start),
                default=None,
            )
            if held_until is not None and held_until >= w_start:
                key_sessions += f" (no hard sessions until after {held_until.isoformat()})"

        # Step recovery state through the week. Race-managed weeks keep their own volume.
        build_km = return_cap_km if (is_build_week and returning) else running_base_km
        normal_km = build_km if is_build_week else target_km
        week_share = 0.0
        for i in range(7):
            d = w_start + timedelta(days=i)
            if d < today:
                past = logged_recovery.get(d)
                mult = past["multiplier"] if (past and is_build_week) else 1.0
                if mult < 1.0:
                    recovery_dates.append(d)
                    recovery_trigger = past["trigger"]
            else:
                rec_state = decide_day(
                    rec_state,
                    d,
                    rec_limit,
                    strained=strained_today and d < forecast_strain_until,
                    athlete_recovery=athlete_recovery,
                    race_managed=not is_build_week,
                )
                mult = rec_state.multiplier if rec_state.active else 1.0
                if rec_state.active:
                    recovery_dates.append(d)
                    recovery_trigger = rec_state.trigger
                if d == today:
                    state_today = rec_state
                done_today = logged_loads.get(d, 0.0) if d == today else 0.0
                rec_state = absorb_load(
                    rec_state,
                    done_today or normal_km * weights[i] * mult * personal_tss_ratio,
                    hold_chronic=d in hold_chronic,
                )
            week_share += weights[i] * mult

        base_phase = phase
        if is_build_week:
            target_km = round(build_km * week_share, 1)
            if not recovery_dates:
                peak_reached_km = max(peak_reached_km, target_km)
                plan_rationale = (
                    "Returning to full volume in steps after the race. " if returning else "Build week. "
                ) + f"Recovery debt {rec_state.debt:.1f} of {rec_limit:.1f} by Sunday."
            else:
                volume_multiplier = round(week_share, 3)
                is_deload = len(recovery_dates) >= 4
                if is_deload:
                    plan_mode = "recovery"
                    phase = f"{phase} (Deload)"
                n_rec = len(recovery_dates)
                plan_rationale = (
                    f"{n_rec} recovery day{'' if n_rec == 1 else 's'} from {recovery_dates[0].strftime('%a %d %b')}: "
                    f"{_RECOVERY_REASONS[recovery_trigger]}."
                    + (" Forecast; moves as you log training." if recovery_dates[0] > today else "")
                )

        target_tss = int(round(target_km * personal_tss_ratio))
        if reset_cycle_busso:
            busso_state = steady_state_busso_state((running_base_km * personal_tss_ratio) / 7.0)
        else:
            busso_state = step_busso_week(busso_state, target_tss)
        if not plan_rationale:
            plan_rationale = "Race-adjusted transition."

        # Weekly vertical gain target (m) for Trail/hilly A-races, tapering cleanly before race week
        if is_trail_or_hilly and eff_vert_ratio > 0:
            if phase == "Race Week (A)":
                vert_phase_scale = 0.25
            elif phase == "Post-Race Recovery":
                vert_phase_scale = 0.20
            elif phase == "Taper":
                vert_phase_scale = 0.55 if weeks_to_a == 2 else 0.35
            elif is_deload or phase == "B-Race Mini-Taper":
                vert_phase_scale = 0.65
            elif phase == "Peak / Specific":
                vert_phase_scale = 1.00
            elif phase == "Build":
                vert_phase_scale = 0.85
            else:
                vert_phase_scale = 0.65
            target_vert_m = int(round((target_km * eff_vert_ratio * vert_phase_scale) / 25.0) * 25)
            target_loss_m = int(round((target_km * eff_loss_ratio * vert_phase_scale) / 25.0) * 25)
        else:
            target_vert_m = 0
            target_loss_m = 0

        proj_2w_ratio = (float(target_km) + planned_wk_km_hist[-1]) / max(
            1.0, planned_wk_km_hist[-2] + planned_wk_km_hist[-3]
        )
        proj_cap_ratio = (
            (sum(planned_wk_km_hist[-3:]) + float(target_km)) / 4.0
        ) / max(25.0, float(historical_peak_km or running_base_km))
        proj_hi_share = (
            0.0
            if (is_deload or plan_mode in ("post_race", "recovery"))
            else (0.10 if plan_mode in ("taper", "race") else 0.16)
        )
        proj_monotony = (
            1.15
            if (is_deload or plan_mode in ("post_race", "recovery", "taper", "race"))
            else 1.35
        )
        proj_week_risk_pct = float(
            evaluate_injury_risk(
                {
                    "state_tag": "NORMAL",
                    "vol_ramp_2w_ratio": proj_2w_ratio,
                    "chronic_capacity_ratio": proj_cap_ratio,
                    "high_intensity_share_7d": proj_hi_share,
                    "foster_monotony_7d": proj_monotony,
                },
                None,
                _macro_cfg,
            )["risk_pct"]
        )

        if reset_cycle_busso:
            planned_wk_km_hist = [float(running_base_km)] * 4
        else:
            planned_wk_km_hist.append(float(target_km))
        prev_phase = (
            weeks[-1]["phase"]
            if weeks
            else ("General Prep" if (phase == "Build" and weeks_to_a == 14) else None)
        )
        weeks.append({
            "week_num": w + 1,
            "start_date": w_start.isoformat(),
            "phase": phase,
            "base_phase": base_phase,
            "prev_phase": prev_phase,
            "is_deload": is_deload,
            "target_km": target_km,
            "target_tss": target_tss,
            "target_vert_m": target_vert_m,
            "target_loss_m": target_loss_m,
            "course_profile": course_profile,
            "focus": focus,
            "key_sessions": key_sessions,
            "plan_mode": plan_mode,
            "volume_multiplier": round(volume_multiplier, 3) if volume_multiplier is not None else None,
            "busso_k2_ratio": round(float(busso_state.get("busso_k2_ratio", 1.0)), 3),
            "busso_performance_index": round(float(busso_state.get("p", 0.0)), 2),
            "plan_rationale": plan_rationale,
            "recovery_days": [d.isoformat() for d in recovery_dates],
            "recovery_trigger": recovery_trigger,
            "recovery_debt": round(rec_state.debt, 2),
            "projected_risk_pct": round(proj_week_risk_pct, 1),
            "races": [{
                "race_id": r.race_id, "name": r.name, "priority": r.priority,
                "distance_km": r.distance_km, "elevation_gain_m": r.elevation_gain_m,
                "elevation_loss_m": r.effective_elevation_loss_m(),
                "terrain": r.terrain, "is_qualifier": bool(getattr(r, "is_qualifier", False)),
                "date": r.race_date.isoformat()
            } for r in w_races],
        })

    primary_race = get_primary_upcoming_race(races, today=today)
    primary_terrain = str(getattr(primary_race, "terrain", "ROAD") or "ROAD").upper() if primary_race else "ROAD"
    primary_elev = float(getattr(primary_race, "elevation_gain_m", 0.0) or 0.0) if primary_race else 0.0
    primary_loss = float(primary_race.effective_elevation_loss_m()) if primary_race else 0.0
    primary_dist = float(primary_race.distance_km) if primary_race else 21.1
    primary_profile = classify_course_profile(primary_dist, primary_elev, primary_loss, primary_terrain)
    peak_proj_km = round(max((wk["target_km"] for wk in weeks), default=initial_km), 1)
    long_run_outlook = add_long_runs(
        weeks, races, daily_metrics, today, primary_dist, long_run_limits,
        first_week_back=single_week_rebound_target_km is not None,
        step_mult=_frandsen_ladder_ratio,
    )
    # Attach planned_max_run_km per week (honors ADR-0009 long_run_km when set, else Frandsen ladder)
    ladder_hist: List[float] = [seed_max_run_km] * 4
    for wk in weeks:
        adr9_lr = wk.get("long_run_km")
        if adr9_lr is not None and float(adr9_lr) > 0.0:
            wk_max = round(float(adr9_lr), 1)
        elif wk.get("phase") == "Race Week (A)":
            wk_races = wk.get("races") or []
            a_dist = next((float(r["distance_km"]) for r in wk_races if r.get("priority") == "A"), None)
            wk_max = round(a_dist if a_dist else float(wk["target_km"]) * 0.35, 1)
        else:
            ladder_cap = round(max(10.0, max(ladder_hist[-4:]) * _frandsen_ladder_ratio), 1)
            share = 0.30 if (wk.get("is_deload") or wk.get("phase") in ("Taper", "Post-Race Recovery")) else 0.32
            wk_max = round(min(ladder_cap, max(10.0, float(wk["target_km"]) * share)), 1)
        wk["planned_max_run_km"] = wk_max
        if wk.get("plan_mode") == "post_race":
            ladder_hist = [round(max(10.0, min(0.32 * float(wk["target_km"]), 20.0)), 1)] * 4
        else:
            ladder_hist.append(wk_max)

    # Peak feasibility check against next upcoming A-race target peak
    upcoming_a_weeks = [aw for aw in a_race_weeks if aw >= 0]
    first_a_idx = upcoming_a_weeks[0] if upcoming_a_weeks else None
    first_a_race = a_race_week_map[first_a_idx] if first_a_idx is not None else None
    goal_peak_km = None
    peak_feasible = True
    shortfall_km = 0.0
    feasibility_warning = None
    if first_a_race is not None:
        goal_peak_km = _peak_km_target_for_race(
            max(initial_km, single_week_rebound_target_km or 0.0),
            float(first_a_race.distance_km),
            historical_peak_km=historical_peak_km,
            target_peak_km_override=getattr(first_a_race, "target_peak_km", None),
            weekly_time_budget_km=weekly_time_budget_km,
        )
        if time_ceiling_active:
            goal_peak_km = min(goal_peak_km, time_ceiling_km)
        pre_race_end = min(len(weeks), first_a_idx + 1)
        pre_race_peak = round(max((wk["target_km"] for wk in weeks[:pre_race_end]), default=initial_km), 1)
        if pre_race_end > 0 and first_a_idx < horizon_weeks and pre_race_peak < (goal_peak_km - 1.5):
            peak_feasible = False
            shortfall_km = round(goal_peak_km - pre_race_peak, 1)
            feasibility_warning = (
                f"Projected peak ({pre_race_peak:.1f} km/wk) falls {shortfall_km:.1f} km/wk short of your "
                f"{goal_peak_km:.1f} km/wk target before {first_a_race.name} ({first_a_idx}w out). "
                "Increase Starting Volume Override, raise Build Rate, or lower Peak km/wk on the race."
            )

    override_guardrail_note = None
    if starting_anchor_source == "MANUAL_OVERRIDE" and daily_metrics is not None:
        jump_km = round(initial_km - auto_detected_km, 1)
        if jump_km > max(auto_detected_km * 0.15, 6.0):
            override_guardrail_note = (
                f"Manual Starting Volume ({initial_km:.1f} km/wk) is +{jump_km:.1f} km/wk above recent logged "
                f"volume ({auto_detected_km:.1f} km/wk); bridging rapidly may trigger daily volume-ramp or ACWR cautions."
            )

    return {
        "horizon_weeks": horizon_weeks,
        "recovery_model": "recovery_debt_v1",
        "taper_model": "busso_2003",
        "risk_tolerance": eff_risk_tolerance,
        "starting_weekly_km": round(initial_km, 1),
        "auto_detected_weekly_km": round(auto_detected_km, 1),
        "starting_anchor_source": starting_anchor_source,
        "historical_peak_km": historical_peak_km,
        "effective_ramp_cap_pct": round(ramp_cap * 100.0, 1),
        "max_ctl_ramp_per_week": round(float(max_ctl_ramp_per_week or 6.0), 1),
        "tss_per_km": personal_tss_ratio,
        "compliance_throttle": bool(compliance_throttle),
        "max_weekly_run_hours": round(float(max_weekly_run_hours), 2) if max_weekly_run_hours is not None else None,
        "weekly_time_budget_km": round(float(weekly_time_budget_km), 1) if weekly_time_budget_km is not None else None,
        "time_ceiling_capped": bool(time_ceiling_capped),
        "time_ceiling_note": (
            f"Weekly targets soft-capped at {time_ceiling_km:g} km/wk by {round(float(max_weekly_run_hours), 2):g}h/wk time-on-feet ceiling."
            if time_ceiling_capped and time_ceiling_active and time_ceiling_km is not None
            else None
        ),
        "peak_projected_km": peak_proj_km,
        "peak_feasibility": {
            "feasible": peak_feasible,
            "goal_peak_km": goal_peak_km,
            "projected_peak_km": peak_proj_km,
            "shortfall_km": shortfall_km,
            "warning": feasibility_warning,
            "override_guardrail_note": override_guardrail_note,
        },
        "long_run_outlook": long_run_outlook,
        "peak_projected_vert_m": max((wk.get("target_vert_m", 0) for wk in weeks), default=0),
        "peak_projected_loss_m": max((wk.get("target_loss_m", 0) for wk in weeks), default=0),
        "active_phase": day_phase_label(weeks[0], today) if weeks else "General Base",
        "recovery_status": {
            "active": state_today.active,
            "trigger": state_today.trigger,
            "multiplier": state_today.multiplier,
            "start": state_today.start.isoformat() if state_today.active else None,
            "day": state_today.days_active(today),
            "prolonged": state_today.trigger == "STRAIN" and state_today.days_active(today) > PROLONGED_RECOVERY_DAYS,
            "debt": round(state_today.debt, 2),
            "debt_limit": rec_limit,
            "reason": _RECOVERY_REASONS.get(state_today.trigger or ""),
            "days_since_low_load": days_since_low_load(rec_log),
        },
        "active_week_target_km": weeks[0]["target_km"] if weeks else round(initial_km, 1),
        "active_week_target_vert_m": weeks[0].get("target_vert_m", 0) if weeks else 0,
        "active_week_target_loss_m": weeks[0].get("target_loss_m", 0) if weeks else 0,
        "target_race_distance_km": primary_dist,
        "target_race_terrain": primary_terrain,
        "target_race_elevation_gain_m": round(primary_elev, 0),
        "target_race_elevation_loss_m": round(primary_loss, 0),
        "target_race_course_profile": primary_profile,
        "weeks": weeks,
    }


def _advance_recency(rec: dict, executed_type: str) -> dict:
    """Updates stimulus recency counters by +1 day, resetting counters satisfied by executed_type."""
    nxt = {k: min(30, int(v) + 1) for k, v in rec.items()}
    if "long_run_threshold_min" in rec:
        nxt["long_run_threshold_min"] = rec["long_run_threshold_min"]
    wt = (executed_type or "REST").upper()
    if wt == "REST":
        nxt["days_since_rest"] = 1
    if wt in LONG_TYPES or wt in ("RACE_EXECUTION", "B2B_FATIGUE_RUN", "CALIBRATION_AET_60M"):
        nxt["days_since_long_run"] = 1
    if wt == "MEDIUM_LONG_RUN":
        nxt["days_since_mlr"] = 1
    if wt in HIGH_INTENSITY_TYPES or wt in ("TEMPO_Z3", "RACE_EXECUTION", "DOWNHILL_CONDITIONING", "CALIBRATION_LTHR_30M", "ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"):
        nxt["days_since_high_intensity"] = 1
    if wt in ("THRESHOLD", "CALIBRATION_LTHR_30M", "ASSESSMENT_3K_CS"):
        nxt["days_since_threshold"] = 1
    elif wt in ("VO2MAX", "ASSESSMENT_6M_MAS"):
        nxt["days_since_vo2max"] = 1
    elif wt in ("HILL_REPS", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING"):
        nxt["days_since_hills"] = 1
    elif wt == "TEMPO_Z3":
        nxt["days_since_tempo"] = 1
    elif wt == "EASY_STRIDES":
        nxt["days_since_strides"] = 1
    nxt["days_since_hard_or_long"] = min(nxt["days_since_long_run"], nxt["days_since_high_intensity"])
    return nxt


def _advance_recency_from_activities(
    rec: dict,
    day_runs: List[SanitizedActivity],
    zones_info: Optional[dict] = None,
) -> dict:
    """Advances stimulus recency by +1 day using the actual running activities logged on that day."""
    nxt = {k: min(30, int(v) + 1) for k, v in rec.items()}
    if "long_run_threshold_min" in rec:
        nxt["long_run_threshold_min"] = rec["long_run_threshold_min"]
    lr_thresh = float(rec.get("long_run_threshold_min", 75.0) or 75.0)
    for a in day_runs:
        name_clean = strip_phase_tag(a.name).lower()
        easy_named = name_has(name_clean, *STRICT_EASY_NAME_TOKENS)
        if _is_long_run_activity(a, min_duration_min=lr_thresh):
            nxt["days_since_long_run"] = 1
        if _is_mlr_activity(a, long_run_threshold_min=lr_thresh, zones_info=zones_info):
            nxt["days_since_mlr"] = 1
        if _is_high_intensity_activity(a, zones_info):
            nxt["days_since_high_intensity"] = 1
        if name_has(name_clean, "threshold") or (a.is_interval_or_race and not name_has(name_clean, "vo2", "vo2max", "vo2 max", "hill")):
            nxt["days_since_threshold"] = 1
        if name_has(name_clean, "vo2", "vo2max", "vo2 max") or (not a.cadence_lock_flagged and (a.time_in_zones_min or {}).get("Z5", 0.0) >= 6.0):
            nxt["days_since_vo2max"] = 1
        if name_has(name_clean, "hill", "climb", "climbing", "descent", "downhill"):
            nxt["days_since_hills"] = 1
        if (not easy_named and name_has(name_clean, "tempo")) or (not a.cadence_lock_flagged and (a.time_in_zones_min or {}).get("Z3", 0.0) >= 15.0):
            nxt["days_since_tempo"] = 1
            nxt["days_since_high_intensity"] = 1
        if name_has(name_clean, "stride"):
            nxt["days_since_strides"] = 1
    nxt["days_since_hard_or_long"] = min(nxt["days_since_long_run"], nxt["days_since_high_intensity"])
    return nxt

def _tid_from_daily_deque(daily_tid_list: List[tuple]) -> dict:
    last7 = daily_tid_list[-7:]
    low_m = sum(x[0] for x in last7)
    mod_m = sum(x[1] for x in last7)
    high_m = sum(x[2] for x in last7)
    total = low_m + mod_m + high_m
    if total <= 0:
        return {"low_pct": 100.0, "mod_pct": 0.0, "high_pct": 0.0, "total_run_min": 0.0}
    return {
        "low_pct": round((low_m / total) * 100.0, 1),
        "mod_pct": round((mod_m / total) * 100.0, 1),
        "high_pct": round((high_m / total) * 100.0, 1),
        "total_run_min": round(total, 1),
    }


def _weather_for_horizon_day(
    weather_info: Optional[dict],
    sim_day: date,
    fallback_top_level: bool = False,
) -> Optional[dict]:
    """Extracts a day-specific forecast dict from Open-Meteo `forecast_7d` / `forecast_5d` preserving WBGT & condition flags."""
    if not isinstance(weather_info, dict):
        return None
    from .weather import compute_heat_adjustment, evaluate_condition_advisory

    f_list = weather_info.get("forecast_7d") or weather_info.get("forecast_5d")
    by_day = (
        {
            str(d.get("date") or "")[:10]: d
            for d in f_list
            if isinstance(d, dict) and d.get("date")
        }
        if isinstance(f_list, list)
        else {}
    )
    cur = by_day.get(sim_day.isoformat())
    if (not cur or cur.get("temp_c") is None or cur.get("dew_point_c") is None) and fallback_top_level:
        if weather_info.get("temp_c") is not None and weather_info.get("dew_point_c") is not None:
            cur = weather_info
    if not cur or cur.get("temp_c") is None or cur.get("dew_point_c") is None:
        return None

    temp_c = float(cur["temp_c"])
    dew_c = float(cur["dew_point_c"])
    cur_sum = float(cur.get("heat_sum_c") if cur.get("heat_sum_c") is not None else (temp_c + dew_c))

    if cur.get("wbgt_c") is not None and cur.get("wbgt_band"):
        wbgt_c = float(cur["wbgt_c"])
        wbgt_band = str(cur["wbgt_band"]).upper()
        pace_pen = float(cur.get("pace_penalty_pct") or 0.0)
        force_hr = bool(cur.get("force_hr_fallback", False))
    else:
        adj = compute_heat_adjustment(temp_c, dew_c)
        wbgt_c = float(adj.get("wbgt_c") or 0.0)
        wbgt_band = str(adj.get("wbgt_band") or adj.get("level") or "GREEN").upper()
        pace_pen = float(adj.get("pace_penalty_pct") or 0.0)
        force_hr = bool(cur.get("force_hr_fallback", adj.get("force_hr_fallback", False)))

    raw_lvl = str(cur.get("level") or "").upper()
    if raw_lvl in ("HOT", "EXTREME", "WARM", "COOL"):
        level_out = raw_lvl
    else:
        level_out = wbgt_band

    nxt = by_day.get((sim_day + timedelta(days=1)).isoformat())
    cooler_ahead = False
    if nxt and nxt.get("temp_c") is not None and nxt.get("dew_point_c") is not None:
        nxt_temp = float(nxt["temp_c"])
        nxt_dew = float(nxt["dew_point_c"])
        nxt_sum = float(nxt.get("heat_sum_c") if nxt.get("heat_sum_c") is not None else (nxt_temp + nxt_dew))
        if nxt.get("wbgt_c") is not None and nxt.get("wbgt_band"):
            nxt_wbgt = float(nxt["wbgt_c"])
            nxt_band = str(nxt["wbgt_band"]).upper()
        else:
            nxt_adj = compute_heat_adjustment(nxt_temp, nxt_dew)
            nxt_wbgt = float(nxt_adj.get("wbgt_c") or 0.0)
            nxt_band = str(nxt_adj.get("wbgt_band") or nxt_adj.get("level") or "GREEN").upper()
        cur_lvl_u = raw_lvl or wbgt_band
        nxt_lvl_u = str(nxt.get("level") or nxt_band).upper()
        if (
            (wbgt_c - nxt_wbgt) >= 2.5
            or (wbgt_band in ("RED", "BLACK") and nxt_band in ("GREEN", "MODERATE"))
            or (cur_sum - nxt_sum) >= 4.0
            or (cur_lvl_u in ("HOT", "EXTREME") and nxt_lvl_u in ("COOL", "WARM"))
        ):
            cooler_ahead = True

    c_adv_src = cur.get("condition_advisory") if isinstance(cur.get("condition_advisory"), dict) else cur
    c_adv = evaluate_condition_advisory(
        precip_mm=c_adv_src.get("precip_mm", 0.0),
        precip_prob=c_adv_src.get("precip_prob", 0.0),
        wind_kph=c_adv_src.get("wind_kph", 0.0),
        wind_gust_kph=c_adv_src.get("wind_gust_kph", 0.0),
        weather_code=c_adv_src.get("weather_code", 0),
    )
    is_rainy = bool(cur.get("is_rainy", c_adv["is_rainy"]))
    is_storm = bool(cur.get("is_heavy_rain_or_storm", c_adv["is_heavy_rain_or_storm"]))
    is_wind = bool(cur.get("is_strong_wind", c_adv["is_strong_wind"]))
    return {
        "date": sim_day.isoformat(),
        "temp_c": temp_c,
        "dew_point_c": dew_c,
        "heat_sum_c": round(cur_sum, 1),
        "wbgt_c": round(wbgt_c, 1),
        "wbgt_band": wbgt_band,
        "pace_penalty_pct": round(pace_pen, 2),
        "force_hr_fallback": force_hr,
        "level": level_out,
        "cooler_day_ahead": cooler_ahead,
        "condition_advisory": c_adv,
        "precip_mm": float(c_adv["precip_mm"]),
        "precip_prob": float(c_adv["precip_prob"]),
        "wind_kph": float(c_adv["wind_kph"]),
        "wind_gust_kph": float(c_adv["wind_gust_kph"]),
        "weather_code": int(c_adv["weather_code"]),
        "is_rainy": is_rainy,
        "is_heavy_rain_or_storm": is_storm,
        "is_strong_wind": is_wind,
    }


def _weather_for_sim_day(weather_info: Optional[dict], sim_day: date) -> Optional[dict]:
    """Extracts a day-specific forecast dict from Open-Meteo `forecast_7d` / `forecast_5d` for forward simulation."""
    return _weather_for_horizon_day(weather_info, sim_day, fallback_top_level=False)


def _init_rolling_max_run_hist(
    today: date,
    acts_by_day: Dict[date, List[SanitizedActivity]],
    state_vector: Optional[dict],
) -> List[float]:
    """Builds the 30-day rolling daily max single-run distance history strictly prior to `today`."""
    hist: List[float] = []
    for back in range(30, 0, -1):
        d_prev = today - timedelta(days=back)
        day_max_km = max(
            (
                float(a.distance_km or 0.0)
                for a in acts_by_day.get(d_prev, [])
                if a.sport_type in VALID_RUN_SPORTS
            ),
            default=0.0,
        )
        hist.append(day_max_km)
    if max(hist, default=0.0) == 0.0 and isinstance(state_vector, dict):
        sv_max = state_vector.get("max_run_30d_km")
        if sv_max is not None and float(sv_max) > 0.0:
            hist[-1] = round(float(sv_max), 2)
    return hist


def _logged_day_load(d_acts: List[SanitizedActivity], zones_info: Optional[dict]) -> tuple:
    """Returns one logged day's `(TSS, high-intensity km, run km)`."""
    d_tss = sum(float(a.sanitized_tss or 0.0) for a in d_acts)
    d_km = sum(float(a.distance_km or 0.0) for a in d_acts if a.sport_type in VALID_RUN_SPORTS)
    d_hi = 0.0
    for a in d_acts:
        if a.sport_type not in VALID_RUN_SPORTS:
            continue
        al, am, ah = _classify_activity_zones_min(a, zones_info)
        tot_z = al + am + ah
        if tot_z > 0.0:
            d_hi += float(a.distance_km or 0.0) * ((am + ah) / tot_z)
        elif a.is_interval_or_race:
            d_hi += float(a.distance_km or 0.0)
    return d_tss, d_hi, d_km


def _absorb_logged_day(
    runs: List[SanitizedActivity],
    zones_info: Optional[dict],
    tss_hist: List[float],
    hi_km_hist: List[float],
    run_km_hist: List[float],
    consec_hard: int,
    prior_max_km: float,
    cfg: EngineConfig,
) -> tuple:
    """Appends today's logged runs to the simulated histories. Returns the new `(hard streak, spike ratio)`."""
    tss, hi_km, km = _logged_day_load(runs, zones_info)
    tss_hist.append(tss)
    hi_km_hist.append(hi_km)
    run_km_hist.append(km)
    longest = max((float(a.distance_km or 0.0) for a in runs), default=0.0)
    hard = hi_km >= 2.0 or tss >= 75.0 or any(a.is_interval_or_race for a in runs)
    spike_min = float(getattr(cfg, "single_session_spike_min_km", 10.0))
    spike = round(longest / prior_max_km, 3) if (prior_max_km > 0.0 and longest > spike_min) else 0.0
    return (consec_hard + 1 if hard else 0), spike


def _init_sim_load_histories(
    today: date,
    acts_by_day: Dict[date, List[SanitizedActivity]],
    zones_info: Optional[dict],
) -> tuple:
    """Seeds 7d TSS, 7d HI km, and 35d run km rolling lists prior to `today`."""
    tss_hist: List[float] = []
    hi_km_hist: List[float] = []
    run_km_hist: List[float] = []
    for back in range(SIM_RUN_KM_HISTORY_DAYS, 0, -1):
        d_tss, d_hi, d_km = _logged_day_load(acts_by_day.get(today - timedelta(days=back), []), zones_info)
        run_km_hist.append(d_km)
        if back <= 7:
            tss_hist.append(d_tss)
            hi_km_hist.append(d_hi)
    return tss_hist, hi_km_hist, run_km_hist


def _compute_sim_risk_features(
    tss_hist: List[float],
    hi_km_hist: List[float],
    run_km_hist: List[float],
    consec_hard: int,
    max_run_30d_km: float,
    prev_day_km: float,
    prev_spike_ratio: float,
    spike_min_km: float = 10.0,
    recent_disruption: bool = False,
) -> dict:
    """Computes continuous Phase 1 load/spike/monotony features for simulated future days."""
    loads_7d = tss_hist[-7:]
    if sum(1 for x in loads_7d if x > 0.0) >= 3:
        monotony = round(min(10.0, statistics.mean(loads_7d) / max(statistics.stdev(loads_7d), 1.0)), 2)
    else:
        monotony = 0.0
    vol_7d = sum(run_km_hist[-7:])
    hi_7d = sum(hi_km_hist[-7:])
    hi_share = round(max(0.0, min(1.0, hi_7d / max(vol_7d, 1.0))), 3) if vol_7d >= 5.0 else 0.0
    cur_spike = (
        round(prev_day_km / max_run_30d_km, 3)
        if (max_run_30d_km > 0.0 and prev_day_km > spike_min_km)
        else (1.0 if prev_day_km > 0.0 else 0.0)
    )
    return {
        "single_session_spike_ratio": cur_spike,
        "recent_spike_ratio": round(max(cur_spike, prev_spike_ratio), 3),
        "foster_monotony_7d": monotony,
        "high_intensity_share_7d": hi_share,
        "consecutive_hard_days": consec_hard,
        "vol_ramp_2w_ratio": sim_vol_ramp_2w_ratio(run_km_hist, recent_disruption),
    }


def build_14day_schedule(
    today_adaptation: dict,
    zones_info: dict,
    modality: str = "HYBRID",
    current_ctl: float = 50.0,
    target_race_distance_km: float = 21.1,
    macrocycle_phase: str = "Build",
    weekly_schedule: Optional[dict] = None,
    max_weekday_run_min: int = 75,
    cfg: Optional[EngineConfig] = None,
    daily_metrics: Optional[List[dict]] = None,
    sanitized_activities: Optional[List[SanitizedActivity]] = None,
    state_vector: Optional[dict] = None,
    start_day: Optional[date] = None,
    periodization: Optional[dict] = None,
    races: Optional[List[RaceGoal]] = None,
    weather_info: Optional[dict] = None,
    indoor_treadmill: bool = False,
    heat_acclimation_pct: float = 0.0,
    quality_tss_scale: float = 1.0,
    precomputed_horizon: Optional[dict] = None,
) -> List[dict]:
    """
    v4.2 Phase- & Race-Aware Rolling 14-Day Forward Simulator.
    - Resolves each projected day's `macrocycle_phase` and `week_target_km` from
      `periodization['weeks']` by date instead of freezing today's phase across all 14 days.
    - Locks scheduled A/B race dates as `RACE_EXECUTION` with a 48h pre-race shakeout (`EASY_STRIDES`/`REST`).
    - Updates simulated CTL, ATL, mechanical load, stimulus recency, and 7-day TID day-by-day.
    """
    sim_cfg = cfg or EngineConfig()
    today = start_day or (date.fromisoformat(today_adaptation["date"]) if today_adaptation.get("date") else date.today())
    constraints = normalize_day_constraints(sim_cfg.day_constraints)

    if state_vector is None:
        state_vector = compute_athlete_state_vector(
            today,
            daily_metrics or [],
            sanitized_activities or [],
            zones_info,
            sim_cfg,
        )

    upto_dm = [m for m in (daily_metrics or []) if str(m.get("date") or "")[:10] <= today.isoformat()]
    eff_dm = upto_dm if upto_dm else (daily_metrics or [])
    latest_m = (eff_dm[-1] if eff_dm else {})
    sim_ctl = float(latest_m.get("ctl", current_ctl))
    sim_atl = float(latest_m.get("atl", current_ctl))
    alpha_ctl = 1.0 - math.exp(-1.0 / sim_cfg.tau1_fitness)
    alpha_atl = 1.0 - math.exp(-1.0 / sim_cfg.tau2_fatigue)

    mech_hist = [float(m.get("mechanical_load", 0.0)) for m in eff_dm[-28:]]
    while len(mech_hist) < 28:
        mech_hist.insert(0, 0.0)
    vert_hist = [float(m.get("elevation_gain_m", 0.0)) for m in eff_dm[-28:]]
    while len(vert_hist) < 28:
        vert_hist.insert(0, 0.0)
    loss_hist = [float(m.get("elevation_loss_m", 0.0)) for m in eff_dm[-28:]]
    while len(loss_hist) < 28:
        loss_hist.insert(0, 0.0)

    # Propagate active RTR / Post-Race Recovery gates across simulated days i >= 1
    sim_rtr_active = bool(latest_m.get("rtr_gate_active", False))
    sim_rtr_day = int(latest_m.get("rtr_day", 0) or 0)
    sim_rtr_total = int(latest_m.get("rtr_total_days", 0) or 0)
    sim_rtr_break_type = latest_m.get("rtr_break_type")
    sim_long_race = LongRace.from_metrics(latest_m, today)

    def _sim_rtr_cap(day_n: int, tot_n: int) -> float:
        return 0.50 if day_n <= max(1, tot_n // 2) else 0.75

    daily_tid_hist: List[tuple] = []
    acts_by_day: Dict[date, List[SanitizedActivity]] = {}
    for a in (sanitized_activities or []):
        acts_by_day.setdefault(a.activity_date, []).append(a)
    daily_max_run_hist = _init_rolling_max_run_hist(today, acts_by_day, state_vector)
    sim_tss_hist, sim_hi_km_hist, sim_run_km_hist = _init_sim_load_histories(today, acts_by_day, zones_info)
    sim_consec_hard, sim_prev_spike_ratio, sim_peak_wk_km = sim_load_seed(eff_dm, today)
    sim_last_disruption = last_break_disruption(eff_dm)
    races_by_date_14d: Dict[date, List[RaceGoal]] = {}
    for r in (races or []):
        races_by_date_14d.setdefault(r.race_date, []).append(r)
    for back in range(7, 0, -1):
        d_prev = today - timedelta(days=back)
        l_m = m_m = h_m = 0.0
        for a in acts_by_day.get(d_prev, []):
            al, am, ah = _classify_activity_zones_min(a, zones_info)
            l_m += al
            m_m += am
            h_m += ah
        daily_tid_hist.append((l_m, m_m, h_m))

    sim_rec = dict(state_vector["stimulus_recency"])
    sim_fatigue = dict(state_vector["fatigue_context"])
    sim_fatigue["last_quality_failed"] = False

    init_wp = state_vector.get("week_progress") or compute_week_progress(today, sanitized_activities or [], sim_cfg)
    sim_week_completed_km = float(init_wp.get("completed_km", 0.0))
    sim_week_monday = today - timedelta(days=today.weekday())
    sim_yesterday_run_km = float(state_vector.get("yesterday_run_km") or 0.0)
    z_map_sim = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    sim_z2_sec_km = (float(z_map_sim["Z2"]["pace_fast_sec"]) + float(z_map_sim["Z2"]["pace_slow_sec"])) / 2.0 if "Z2" in z_map_sim else 330.0

    schedule: List[dict] = []
    sim_q_scale = max(0.65, min(1.0, float(quality_tss_scale or 1.0)))

    if precomputed_horizon is None:
        from .horizon_optimizer import solve_14day_horizon

        is_done_d0 = today_adaptation.get("status") == "COMPLETED_TODAY"
        done_runs_d0 = (
            [a for a in acts_by_day.get(today, []) if a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0 and not str(a.activity_id or "").startswith("rpe_")]
            if is_done_d0 else None
        )
        precomputed_horizon = solve_14day_horizon(
            today=today,
            zones_info=zones_info,
            cfg=sim_cfg,
            daily_metrics=eff_dm,
            sanitized_activities=sanitized_activities or [],
            state_vector=state_vector,
            periodization=periodization,
            macrocycle_phase=macrocycle_phase,
            target_race_distance_km=target_race_distance_km,
            races=races,
            weather_info=weather_info,
            indoor_treadmill=indoor_treadmill,
            locked_day0_type=None if is_done_d0 else today_adaptation.get("adapted_type"),
            completed_today_runs=done_runs_d0,
        )
    h_days_14 = list((precomputed_horizon or {}).get("days") or [])

    for i in range(14):
        d = today + timedelta(days=i)
        d_monday = d - timedelta(days=d.weekday())
        if d_monday != sim_week_monday:
            sim_week_monday = d_monday
            sim_week_completed_km = 0.0
        sim_peak_wk_km = advance_sim_peak_week(sim_peak_wk_km, sim_run_km_hist)
        day_dc = resolve_day_constraint(sim_cfg, d)
        day_role = day_dc["role"]
        day_is_override = bool(day_dc.get("is_override", False))
        day_phase, day_week_km, day_week_vert = get_week_context_for_date(
            d, periodization, fallback_phase=macrocycle_phase, fallback_km=None
        )
        day_prev_phase = get_prev_week_phase_for_date(d, periodization)
        day_wp = compute_week_progress(
            d, sanitized_activities or [], sim_cfg,
            week_target_km=day_week_km,
            completed_km_override=sim_week_completed_km,
            target_race_distance_km=target_race_distance_km,
            macrocycle_phase=day_phase,
            prev_week_phase=day_prev_phase,
        )

        if i == 0:
            ad = today_adaptation
            wtype = ad["adapted_type"]
            wo = ad["workout"]
            rationale = ad.get("selection_rationale") or {}
            note = rationale.get("summary") or "Adapted today"
        else:
            eff_chronic_sys = max(sim_ctl, sim_cfg.metabolic_chronic_floor)
            sim_sys_acwr = round(sim_atl / eff_chronic_sys, 2)
            mech_ac7 = sum(mech_hist[-7:]) / 7.0
            mech_ch21 = sum(mech_hist[-28:-7]) / 21.0
            sim_mech_acwr = round(mech_ac7 / max(mech_ch21, sim_cfg.mechanical_chronic_floor), 2)
            vert_ac7 = sum(vert_hist[-7:]) / 7.0
            vert_ch21 = sum(vert_hist[-28:-7]) / 21.0
            sim_vert_acwr = round(vert_ac7 / max(vert_ch21, 35.7), 2)
            loss_ac7 = sum(loss_hist[-7:]) / 7.0
            loss_ch21 = sum(loss_hist[-28:-7]) / 21.0
            sim_loss_acwr = round(loss_ac7 / max(loss_ch21, 35.7), 2)

            sim_tid_7d = _tid_from_daily_deque(daily_tid_hist)
            sim_max_run_30d_km = round(max(daily_max_run_hist[-30:], default=0.0), 2)
            sim_state = {
                "target_day": d.isoformat(),
                "max_run_30d_km": sim_max_run_30d_km,
                "yesterday_run_km": round(sim_yesterday_run_km, 2),
                "prev_week_phase": day_prev_phase,
                "week_progress": day_wp,
                "stimulus_recency": dict(sim_rec),
                "tid_7d": sim_tid_7d,
                "tid_14d": sim_tid_7d,
                "fatigue_context": {
                    **sim_fatigue,
                    "hrv_z": 0.0,
                    "hrv_cv": 5.5,
                    "rhr_z": 0.0,
                    "sleep_hours": 7.5,
                    "sys_acwr": sim_sys_acwr,
                    "mech_acwr": sim_mech_acwr,
                    "ctl": round(sim_ctl, 1),
                    "heavy_strength_yesterday": bool(i == 1 and today.isoformat() in set(getattr(sim_cfg, "strength_completed_dates", None) or [])),
                    "pa_hr_valid_pct": None,
                    "rtr_gate_active": sim_rtr_active,
                    "post_race_recovery_active": gate_active(sim_long_race, d),
                    "state_tag": "NORMAL",
                    "adaptive_deload_recommended": False,
                },
            }
            lr_context = long_run_context(d, periodization)
            if lr_context is not None:
                apply_long_run(
                    sim_state, d, lr_context, reference_from_history(daily_max_run_hist, d, lr_context["race_dates"])
                )
            sim_today_m = {
                "date": d.isoformat(),
                "state_tag": "NORMAL",
                "hrv_z": 0.0,
                "hrv_cv": 5.5,
                "rhr_z": 0.0,
                "sleep_hours": 7.5,
                "sys_acwr": sim_sys_acwr,
                "mech_acwr": sim_mech_acwr,
                "vert_acwr": sim_vert_acwr,
                "loss_acwr": sim_loss_acwr,
                "ctl": round(sim_ctl, 1),
                "ctl_ramp_7d": 2.0,
                "ctl_ramp_exceeded": False,
                "vol_ramp_exceeded": False,
                "prior_30d_max_run_km": sim_max_run_30d_km,
                "prior_365d_peak_wk_km": sim_peak_wk_km,
                "chronic_capacity_ratio": sim_chronic_capacity_ratio(sim_run_km_hist, sim_peak_wk_km),
                **_compute_sim_risk_features(
                    sim_tss_hist,
                    sim_hi_km_hist,
                    sim_run_km_hist,
                    sim_consec_hard,
                    sim_max_run_30d_km,
                    sim_yesterday_run_km,
                    sim_prev_spike_ratio,
                    float(getattr(sim_cfg, "single_session_spike_min_km", 10.0)),
                    recent_disruption=sim_last_disruption is not None and (d - sim_last_disruption).days <= 27,
                ),
                "heavy_strength_yesterday": bool(i == 1 and today.isoformat() in set(getattr(sim_cfg, "strength_completed_dates", None) or [])),
                "pa_hr_valid_pct": None,
                "rtr_gate_active": sim_rtr_active,
                "rtr_day": sim_rtr_day if sim_rtr_active else 0,
                "rtr_total_days": sim_rtr_total if sim_rtr_active else 0,
                "rtr_volume_cap_pct": _sim_rtr_cap(sim_rtr_day, sim_rtr_total) if sim_rtr_active else 1.0,
                "rtr_break_type": sim_rtr_break_type if sim_rtr_active else None,
                **metric_fields(sim_long_race, d),
            }
            sim_day_weather = None if indoor_treadmill else _weather_for_sim_day(weather_info, d)
            h_day = h_days_14[i] if i < len(h_days_14) else None
            ad = select_optimal_workout(
                target_day=d,
                state_vector=sim_state,
                today_metrics=sim_today_m,
                recent_metrics=[sim_today_m],
                zones_info=zones_info,
                cfg=sim_cfg,
                target_race_distance_km=target_race_distance_km,
                macrocycle_phase=day_phase,
                weather_info=sim_day_weather,
                modality_override=modality,
                week_target_km=day_week_km,
                races=races,
                target_vert_m=day_week_vert,
                target_race_terrain=(periodization or {}).get('target_race_terrain', 'ROAD'),
                course_profile=(periodization or {}).get('target_race_course_profile', 'FLAT'),
                indoor_treadmill=indoor_treadmill,
                heat_acclimation_pct=heat_acclimation_pct,
                quality_tss_scale=sim_q_scale,
                prev_week_phase=day_prev_phase,
                forced_workout_type=h_day["workout_type"] if h_day else None,
                horizon_meta=h_day["horizon_meta"] if h_day else None,
                use_horizon_lookahead=(h_day is not None),
                allow_lr_week_shift=bool(h_day and h_day.get("allow_lr_week_shift")),
                assessment_candidate=h_day["workout_type"] if (h_day and h_day["workout_type"] in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS")) else None,
                forced_day_target_km=h_day.get("est_km") if (h_day and h_day.get("volume_tier") in ("EXTENDED", "TRIMMED")) else None,
            )
            wtype = ad["adapted_type"]
            wo = ad["workout"]
            rationale = ad.get("selection_rationale") or {}
            note = rationale.get("summary") or "Auto-selected"

        if wtype in SPEEDWORK_TYPES and (wo.get("scaling") or {}).get("quality_tss_applied", sim_q_scale < 0.99):
            sim_q_scale = 1.0
        elif i == 0 and wtype in SPEEDWORK_TYPES and today_adaptation.get("status") != "COMPLETED_TODAY":
            sim_q_scale = 1.0

        est_tss, est_mech, est_tid = estimate_workout_load_and_tid(wtype, wo.get("duration_min", 0))
        day_races_14d = races_by_date_14d.get(d, [])
        race_dist_14d = day_races_14d[0].distance_km if day_races_14d else None
        est_day_km = (
            _estimate_workout_distance_km(wtype, wo.get("duration_min", 0), zones_info, race_distance_km=race_dist_14d)
            if wtype not in ("REST", "COMPLETED_RUN")
            else 0.0
        )
        logged_today_runs = (
            [a for a in acts_by_day.get(d, []) if a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0 and not str(a.activity_id or "").startswith("rpe_")]
            if i == 0 else []
        )
        if i == 0 and logged_today_runs:
            logged_today_km = round(sum(float(a.distance_km or 0.0) for a in logged_today_runs), 1)
            logged_today_max_km = max((float(a.distance_km or 0.0) for a in logged_today_runs), default=0.0)
            sim_consec_hard, sim_prev_spike_ratio = _absorb_logged_day(
                logged_today_runs, zones_info, sim_tss_hist, sim_hi_km_hist, sim_run_km_hist,
                sim_consec_hard, max(daily_max_run_hist[-30:], default=0.0), sim_cfg,
            )
            daily_max_run_hist.append(logged_today_max_km)
            sim_yesterday_run_km = logged_today_km
            sim_week_completed_km += logged_today_km
            act_l = act_m = act_h = 0.0
            for a in logged_today_runs:
                al, am, ah = _classify_activity_zones_min(a, zones_info)
                act_l += al; act_m += am; act_h += ah
            daily_tid_hist.append((act_l, act_m, act_h))
            sim_rec = _advance_recency_from_activities(sim_rec, logged_today_runs, zones_info)
            # Only update sim_ctl/sim_atl/mech_hist if latest_m did not already include today
            if str(latest_m.get("date") or "") != d.isoformat():
                act_tss = sum(float(a.sanitized_tss or 0.0) for a in logged_today_runs)
                act_mech = sum(float(a.mechanical_load or 0.0) for a in logged_today_runs)
                act_vert = sum(float(a.elevation_gain_m or 0.0) for a in logged_today_runs)
                act_loss = sum(float(a.elevation_loss_m or 0.0) for a in logged_today_runs)
                sim_ctl = sim_ctl + alpha_ctl * (act_tss - sim_ctl)
                sim_atl = sim_atl + alpha_atl * (act_tss - sim_atl)
                mech_hist.append(act_mech)
                vert_hist.append(act_vert)
                loss_hist.append(act_loss)
        else:
            daily_max_run_hist.append(est_day_km)
            sim_yesterday_run_km = est_day_km
            sim_week_completed_km += est_day_km
            if i == 0 and str(latest_m.get("date") or "") == d.isoformat():
                # latest_m already decayed today with 0 logged runs: add est_tss without double-decaying or duplicating slot
                sim_ctl = sim_ctl + alpha_ctl * est_tss
                sim_atl = sim_atl + alpha_atl * est_tss
                if mech_hist:
                    mech_hist[-1] = est_mech
                else:
                    mech_hist.append(est_mech)
            else:
                sim_ctl = sim_ctl + alpha_ctl * (est_tss - sim_ctl)
                sim_atl = sim_atl + alpha_atl * (est_tss - sim_atl)
                mech_hist.append(est_mech)
                est_day_vert = float((wo.get("scaling") or {}).get("target_vert_m") or 0.0)
                vert_hist.append(est_day_vert)
                loss_hist.append(est_day_vert if wtype != "SUSTAINED_CLIMB" else est_day_vert * 0.5)
            daily_tid_hist.append(est_tid)
            sim_rec = _advance_recency(sim_rec, wtype)
            est_tot_z = max(1e-6, est_tid[0] + est_tid[1] + est_tid[2])
            est_hi_km = est_day_km * ((est_tid[1] + est_tid[2]) / est_tot_z) if wtype not in ("REST", "COMPLETED_RUN") else 0.0
            sim_tss_hist.append(est_tss)
            sim_hi_km_hist.append(est_hi_km)
            sim_run_km_hist.append(est_day_km if wtype not in ("REST", "COMPLETED_RUN") else 0.0)
            sim_consec_hard = (sim_consec_hard + 1) if (est_hi_km >= 2.0 or wtype in SPEEDWORK_TYPES or est_tss >= 75.0) else 0
            sim_prev_spike_ratio = (
                round(est_day_km / max(daily_max_run_hist[-30:-1], default=0.0), 3)
                if (max(daily_max_run_hist[-30:-1], default=0.0) > 0.0 and est_day_km > float(getattr(sim_cfg, "single_session_spike_min_km", 10.0)))
                else 0.0
            )

        # Advance RTR & Post-Race Recovery gates for next simulated day (i + 1)
        if sim_rtr_active or gate_active(sim_long_race, d):
            sim_last_disruption = d
        if sim_rtr_active:
            if sim_rtr_day < sim_rtr_total:
                sim_rtr_day += 1
            else:
                sim_rtr_active = False
        if wtype == "RACE_EXECUTION":
            sim_day_races = [r for r in (races or []) if r.race_date == d]
            max_sim_r_km = max((float(r.distance_km or 0.0) for r in sim_day_races), default=0.0)
            if max_sim_r_km >= LONG_RACE_KM:
                sim_long_race = LongRace(d, gate_days(max_sim_r_km))

        h_item = h_days_14[i] if i < len(h_days_14) else None
        h_shifted = bool(h_item and h_item.get("horizon_shifted")) if i > 0 else bool(h_item and h_item.get("shifted_from") or (h_item and h_item.get("shifted_to")))
        h_reason = (h_item.get("shift_reason") if h_shifted else None) if h_item else None
        schedule.append({
            "day_offset": i,
            "date": d.isoformat(),
            "weekday": d.strftime("%a"),
            "day_role": day_role,
            "is_date_override": day_is_override,
            "macrocycle_phase": day_phase,
            "week_target_km": day_week_km,
            "week_target_vert_m": int(round(day_week_vert)),
            "week_completed_km": round(sim_week_completed_km, 1),
            "workout_type": wtype,
            "title": wo["title"],
            "duration_min": wo.get("duration_min", 0),
            "summary": wo["summary"],
            "intervals_icu_syntax": wo["intervals_icu_syntax"],
            "note": note,
            "pin_honored": rationale.get("pin_honored", True),
            "horizon_shifted": h_shifted,
            "shift_reason": h_reason,
        })

    return schedule


def _fmt_hours_min(total_min: float) -> str:
    mins = max(0, int(round(float(total_min or 0.0))))
    h = mins // 60
    m = mins % 60
    if h > 0:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def _estimate_workout_distance_km(
    workout_type: str,
    duration_min: float,
    zones_info: Optional[dict],
    race_distance_km: Optional[float] = None,
) -> float:
    wt = (workout_type or "REST").upper()
    dur = max(0.0, float(duration_min or 0.0))
    if wt == "REST" or dur <= 0.0:
        return 0.0
    if wt == "RACE_EXECUTION" and race_distance_km is not None and float(race_distance_km) > 0:
        return round(float(race_distance_km), 1)

    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    z2_s = (float(z_map["Z2"]["pace_fast_sec"]) + float(z_map["Z2"]["pace_slow_sec"])) / 2.0 if "Z2" in z_map else 330.0
    z3_s = (float(z_map["Z3"]["pace_fast_sec"]) + float(z_map["Z3"]["pace_slow_sec"])) / 2.0 if "Z3" in z_map else 290.0
    z4_s = (float(z_map["Z4"]["pace_fast_sec"]) + float(z_map["Z4"]["pace_slow_sec"])) / 2.0 if "Z4" in z_map else 260.0

    if wt in ("THRESHOLD", "VO2MAX", "HILL_REPS", "CALIBRATION_LTHR_30M"):
        eff_pace = z2_s * 0.55 + z4_s * 0.45
    elif wt in ("TEMPO_Z3", "RACE_PACE_LONG"):
        eff_pace = z2_s * 0.65 + z3_s * 0.35
    else:
        eff_pace = z2_s
    return round((dur * 60.0) / max(180.0, eff_pace), 1)


def build_training_calendar(
    today_adaptation: dict,
    zones_info: dict,
    modality: str = "HYBRID",
    current_ctl: float = 50.0,
    target_race_distance_km: float = 21.1,
    macrocycle_phase: str = "Build",
    cfg: Optional[EngineConfig] = None,
    daily_metrics: Optional[List[dict]] = None,
    sanitized_activities: Optional[List[SanitizedActivity]] = None,
    state_vector: Optional[dict] = None,
    start_day: Optional[date] = None,
    periodization: Optional[dict] = None,
    races: Optional[List[RaceGoal]] = None,
    weeks: int = 4,
    past_weeks: int = 1,
    weather_info: Optional[dict] = None,
    indoor_treadmill: bool = False,
    heat_acclimation_pct: float = 0.0,
    quality_tss_scale: float = 1.0,
    prescriptions: Optional[list] = None,
    precomputed_horizon: Optional[dict] = None,
) -> dict:
    """
    Builds a Monday-Sunday training calendar combining:
    - Completed past days (actual logged duration, km, rTSS, and compliance score)
    - Today's live adapted workout
    - Rolling forward-simulated future days (up to 12 weeks) with estimated duration, mileage,
      Intervals.icu syntax, and per-week totals (estimated weekly time, mileage, rTSS, and phase).
    """
    sim_cfg = cfg or EngineConfig()
    today = start_day or (date.fromisoformat(today_adaptation["date"]) if today_adaptation.get("date") else date.today())
    n_weeks = max(1, min(12, int(weeks)))
    n_past = max(0, min(4, int(past_weeks)))
    constraints = normalize_day_constraints(sim_cfg.day_constraints)

    current_monday = today - timedelta(days=today.weekday())
    cal_start = current_monday - timedelta(weeks=n_past)
    cal_end = current_monday + timedelta(weeks=n_weeks) - timedelta(days=1)

    if state_vector is None:
        state_vector = compute_athlete_state_vector(
            today,
            daily_metrics or [],
            sanitized_activities or [],
            zones_info,
            sim_cfg,
        )

    acts_by_day: Dict[date, List[SanitizedActivity]] = {}
    for a in (sanitized_activities or []):
        acts_by_day.setdefault(a.activity_date, []).append(a)

    metrics_by_date: Dict[str, dict] = {str(m.get("date")): m for m in (daily_metrics or []) if m.get("date")}
    races_by_date: Dict[date, List[RaceGoal]] = {}
    for r in (races or []):
        races_by_date.setdefault(r.race_date, []).append(r)

    # Pre-simulate future days from today through cal_end
    future_days_count = (cal_end - today).days + 1
    upto_dm = [m for m in (daily_metrics or []) if str(m.get("date") or "")[:10] <= today.isoformat()]
    eff_dm = upto_dm if upto_dm else (daily_metrics or [])
    latest_m = (eff_dm[-1] if eff_dm else {})
    sim_ctl = float(latest_m.get("ctl", current_ctl))
    sim_atl = float(latest_m.get("atl", current_ctl))
    alpha_ctl = 1.0 - math.exp(-1.0 / sim_cfg.tau1_fitness)
    alpha_atl = 1.0 - math.exp(-1.0 / sim_cfg.tau2_fatigue)

    mech_hist = [float(m.get("mechanical_load", 0.0)) for m in eff_dm[-28:]]
    while len(mech_hist) < 28:
        mech_hist.insert(0, 0.0)
    vert_hist = [float(m.get("elevation_gain_m", 0.0)) for m in eff_dm[-28:]]
    while len(vert_hist) < 28:
        vert_hist.insert(0, 0.0)
    loss_hist = [float(m.get("elevation_loss_m", 0.0)) for m in eff_dm[-28:]]
    while len(loss_hist) < 28:
        loss_hist.insert(0, 0.0)

    # Propagate active RTR / Post-Race Recovery gates across simulated days i >= 1
    sim_rtr_active = bool(latest_m.get("rtr_gate_active", False))
    sim_rtr_day = int(latest_m.get("rtr_day", 0) or 0)
    sim_rtr_total = int(latest_m.get("rtr_total_days", 0) or 0)
    sim_rtr_break_type = latest_m.get("rtr_break_type")
    sim_long_race = LongRace.from_metrics(latest_m, today)

    def _sim_rtr_cap(day_n: int, tot_n: int) -> float:
        return 0.50 if day_n <= max(1, tot_n // 2) else 0.75

    daily_tid_hist: List[tuple] = []
    daily_max_run_hist = _init_rolling_max_run_hist(today, acts_by_day, state_vector)
    sim_tss_hist, sim_hi_km_hist, sim_run_km_hist = _init_sim_load_histories(today, acts_by_day, zones_info)
    sim_consec_hard, sim_prev_spike_ratio, sim_peak_wk_km = sim_load_seed(eff_dm, today)
    sim_last_disruption = last_break_disruption(eff_dm)
    for back in range(7, 0, -1):
        d_prev = today - timedelta(days=back)
        l_m = m_m = h_m = 0.0
        for a in acts_by_day.get(d_prev, []):
            al, am, ah = _classify_activity_zones_min(a, zones_info)
            l_m += al
            m_m += am
            h_m += ah
        daily_tid_hist.append((l_m, m_m, h_m))

    sim_rec = dict(state_vector["stimulus_recency"])
    sim_fatigue = dict(state_vector["fatigue_context"])
    sim_fatigue["last_quality_failed"] = False

    init_wp = state_vector.get("week_progress") or compute_week_progress(today, sanitized_activities or [], sim_cfg)
    sim_week_completed_km = float(init_wp.get("completed_km", 0.0))
    sim_week_monday = current_monday
    sim_yesterday_run_km = float(state_vector.get("yesterday_run_km") or 0.0)

    projected_by_date: Dict[date, dict] = {}
    sim_q_scale_cal = max(0.65, min(1.0, float(quality_tss_scale or 1.0)))

    if precomputed_horizon is None:
        from .horizon_optimizer import solve_14day_horizon

        is_done_d0_cal = today_adaptation.get("status") == "COMPLETED_TODAY"
        done_runs_d0_cal = (
            [a for a in acts_by_day.get(today, []) if a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0 and not str(a.activity_id or "").startswith("rpe_")]
            if is_done_d0_cal else None
        )
        precomputed_horizon = solve_14day_horizon(
            today=today,
            zones_info=zones_info,
            cfg=sim_cfg,
            daily_metrics=eff_dm,
            sanitized_activities=sanitized_activities or [],
            state_vector=state_vector,
            periodization=periodization,
            macrocycle_phase=macrocycle_phase,
            target_race_distance_km=target_race_distance_km,
            races=races,
            weather_info=weather_info,
            indoor_treadmill=indoor_treadmill,
            locked_day0_type=None if is_done_d0_cal else today_adaptation.get("adapted_type"),
            completed_today_runs=done_runs_d0_cal,
        )
    h_days_cal = list((precomputed_horizon or {}).get("days") or [])
    for i in range(max(0, future_days_count)):
        d = today + timedelta(days=i)
        d_monday = d - timedelta(days=d.weekday())
        if d_monday != sim_week_monday:
            sim_week_monday = d_monday
            sim_week_completed_km = 0.0
        sim_peak_wk_km = advance_sim_peak_week(sim_peak_wk_km, sim_run_km_hist)

        day_dc = resolve_day_constraint(sim_cfg, d)
        day_role = day_dc["role"]
        day_is_override = bool(day_dc.get("is_override", False))
        day_phase, day_week_km, day_week_vert = get_week_context_for_date(
            d, periodization, fallback_phase=macrocycle_phase, fallback_km=None
        )
        day_prev_phase = get_prev_week_phase_for_date(d, periodization)
        day_wp = compute_week_progress(
            d, sanitized_activities or [], sim_cfg,
            week_target_km=day_week_km,
            completed_km_override=sim_week_completed_km,
            target_race_distance_km=target_race_distance_km,
            macrocycle_phase=day_phase,
            prev_week_phase=day_prev_phase,
        )

        if i == 0:
            ad = today_adaptation
            wtype = ad["adapted_type"]
            wo = ad["workout"]
            rationale = ad.get("selection_rationale") or {}
            note = rationale.get("summary") or "Adapted today"
        else:
            eff_chronic_sys = max(sim_ctl, sim_cfg.metabolic_chronic_floor)
            sim_sys_acwr = round(sim_atl / eff_chronic_sys, 2)
            mech_ac7 = sum(mech_hist[-7:]) / 7.0
            mech_ch21 = sum(mech_hist[-28:-7]) / 21.0
            sim_mech_acwr = round(mech_ac7 / max(mech_ch21, sim_cfg.mechanical_chronic_floor), 2)
            vert_ac7 = sum(vert_hist[-7:]) / 7.0
            vert_ch21 = sum(vert_hist[-28:-7]) / 21.0
            sim_vert_acwr = round(vert_ac7 / max(vert_ch21, 35.7), 2)
            loss_ac7 = sum(loss_hist[-7:]) / 7.0
            loss_ch21 = sum(loss_hist[-28:-7]) / 21.0
            sim_loss_acwr = round(loss_ac7 / max(loss_ch21, 35.7), 2)

            sim_tid_7d = _tid_from_daily_deque(daily_tid_hist)
            sim_max_run_30d_km = round(max(daily_max_run_hist[-30:], default=0.0), 2)
            sim_state = {
                "target_day": d.isoformat(),
                "max_run_30d_km": sim_max_run_30d_km,
                "yesterday_run_km": round(sim_yesterday_run_km, 2),
                "prev_week_phase": day_prev_phase,
                "week_progress": day_wp,
                "stimulus_recency": dict(sim_rec),
                "tid_7d": sim_tid_7d,
                "tid_14d": sim_tid_7d,
                "fatigue_context": {
                    **sim_fatigue,
                    "hrv_z": 0.0,
                    "hrv_cv": 5.5,
                    "rhr_z": 0.0,
                    "sleep_hours": 7.5,
                    "sys_acwr": sim_sys_acwr,
                    "mech_acwr": sim_mech_acwr,
                    "ctl": round(sim_ctl, 1),
                    "heavy_strength_yesterday": bool(i == 1 and today.isoformat() in set(getattr(sim_cfg, "strength_completed_dates", None) or [])),
                    "pa_hr_valid_pct": None,
                    "rtr_gate_active": sim_rtr_active,
                    "post_race_recovery_active": gate_active(sim_long_race, d),
                    "state_tag": "NORMAL",
                    "adaptive_deload_recommended": False,
                },
            }
            lr_context = long_run_context(d, periodization)
            if lr_context is not None:
                apply_long_run(
                    sim_state, d, lr_context, reference_from_history(daily_max_run_hist, d, lr_context["race_dates"])
                )
            sim_today_m = {
                "date": d.isoformat(),
                "state_tag": "NORMAL",
                "hrv_z": 0.0,
                "hrv_cv": 5.5,
                "rhr_z": 0.0,
                "sleep_hours": 7.5,
                "sys_acwr": sim_sys_acwr,
                "mech_acwr": sim_mech_acwr,
                "vert_acwr": sim_vert_acwr,
                "loss_acwr": sim_loss_acwr,
                "ctl": round(sim_ctl, 1),
                "ctl_ramp_7d": 2.0,
                "ctl_ramp_exceeded": False,
                "vol_ramp_exceeded": False,
                "prior_30d_max_run_km": sim_max_run_30d_km,
                "prior_365d_peak_wk_km": sim_peak_wk_km,
                "chronic_capacity_ratio": sim_chronic_capacity_ratio(sim_run_km_hist, sim_peak_wk_km),
                **_compute_sim_risk_features(
                    sim_tss_hist,
                    sim_hi_km_hist,
                    sim_run_km_hist,
                    sim_consec_hard,
                    sim_max_run_30d_km,
                    sim_yesterday_run_km,
                    sim_prev_spike_ratio,
                    float(getattr(sim_cfg, "single_session_spike_min_km", 10.0)),
                    recent_disruption=sim_last_disruption is not None and (d - sim_last_disruption).days <= 27,
                ),
                "heavy_strength_yesterday": bool(i == 1 and today.isoformat() in set(getattr(sim_cfg, "strength_completed_dates", None) or [])),
                "pa_hr_valid_pct": None,
                "rtr_gate_active": sim_rtr_active,
                "rtr_day": sim_rtr_day if sim_rtr_active else 0,
                "rtr_total_days": sim_rtr_total if sim_rtr_active else 0,
                "rtr_volume_cap_pct": _sim_rtr_cap(sim_rtr_day, sim_rtr_total) if sim_rtr_active else 1.0,
                "rtr_break_type": sim_rtr_break_type if sim_rtr_active else None,
                **metric_fields(sim_long_race, d),
            }
            cal_day_weather = None if indoor_treadmill else _weather_for_sim_day(weather_info, d)
            h_day_cal = h_days_cal[i] if i < len(h_days_cal) else None
            ad = select_optimal_workout(
                target_day=d,
                state_vector=sim_state,
                today_metrics=sim_today_m,
                recent_metrics=[sim_today_m],
                zones_info=zones_info,
                cfg=sim_cfg,
                target_race_distance_km=target_race_distance_km,
                macrocycle_phase=day_phase,
                weather_info=cal_day_weather,
                modality_override=modality,
                week_target_km=day_week_km,
                races=races,
                target_vert_m=day_week_vert,
                target_race_terrain=(periodization or {}).get("target_race_terrain", "ROAD"),
                course_profile=(periodization or {}).get("target_race_course_profile", "FLAT"),
                indoor_treadmill=indoor_treadmill,
                heat_acclimation_pct=heat_acclimation_pct,
                quality_tss_scale=sim_q_scale_cal,
                prev_week_phase=day_prev_phase,
                forced_workout_type=h_day_cal["workout_type"] if h_day_cal else None,
                horizon_meta=h_day_cal["horizon_meta"] if h_day_cal else None,
                use_horizon_lookahead=(h_day_cal is not None),
                allow_lr_week_shift=bool(h_day_cal and h_day_cal.get("allow_lr_week_shift")),
                assessment_candidate=h_day_cal["workout_type"] if (h_day_cal and h_day_cal["workout_type"] in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS")) else None,
                forced_day_target_km=h_day_cal.get("est_km") if (h_day_cal and h_day_cal.get("volume_tier") in ("EXTENDED", "TRIMMED")) else None,
            )
            wtype = ad["adapted_type"]
            wo = ad["workout"]
            rationale = ad.get("selection_rationale") or {}
            note = rationale.get("summary") or "Auto-selected"

        if wtype in SPEEDWORK_TYPES and (wo.get("scaling") or {}).get("quality_tss_applied", sim_q_scale_cal < 0.99):
            sim_q_scale_cal = 1.0
        elif i == 0 and wtype in SPEEDWORK_TYPES and today_adaptation.get("status") != "COMPLETED_TODAY":
            sim_q_scale_cal = 1.0

        dur_min = int(round(float(wo.get("duration_min", 0) or 0)))
        day_races = races_by_date.get(d, [])
        race_dist = day_races[0].distance_km if day_races else None
        est_km = _estimate_workout_distance_km(wtype, dur_min, zones_info, race_distance_km=race_dist)
        est_tss, est_mech, est_tid = estimate_workout_load_and_tid(wtype, dur_min)

        logged_today_runs = (
            [a for a in acts_by_day.get(d, []) if a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0 and not str(a.activity_id or "").startswith("rpe_")]
            if i == 0 else []
        )
        if i == 0 and logged_today_runs:
            logged_today_km = round(sum(float(a.distance_km or 0.0) for a in logged_today_runs), 1)
            logged_today_max_km = max((float(a.distance_km or 0.0) for a in logged_today_runs), default=0.0)
            sim_consec_hard, sim_prev_spike_ratio = _absorb_logged_day(
                logged_today_runs, zones_info, sim_tss_hist, sim_hi_km_hist, sim_run_km_hist,
                sim_consec_hard, max(daily_max_run_hist[-30:], default=0.0), sim_cfg,
            )
            daily_max_run_hist.append(logged_today_max_km)
            sim_yesterday_run_km = logged_today_km
            sim_week_completed_km += logged_today_km
            act_l = act_m = act_h = 0.0
            for a in logged_today_runs:
                al, am, ah = _classify_activity_zones_min(a, zones_info)
                act_l += al; act_m += am; act_h += ah
            daily_tid_hist.append((act_l, act_m, act_h))
            sim_rec = _advance_recency_from_activities(sim_rec, logged_today_runs, zones_info)
            if str(latest_m.get("date") or "") != d.isoformat():
                act_tss = sum(float(a.sanitized_tss or 0.0) for a in logged_today_runs)
                act_mech = sum(float(a.mechanical_load or 0.0) for a in logged_today_runs)
                act_vert = sum(float(a.elevation_gain_m or 0.0) for a in logged_today_runs)
                act_loss = sum(float(a.elevation_loss_m or 0.0) for a in logged_today_runs)
                sim_ctl = sim_ctl + alpha_ctl * (act_tss - sim_ctl)
                sim_atl = sim_atl + alpha_atl * (act_tss - sim_atl)
                mech_hist.append(act_mech)
                vert_hist.append(act_vert)
                loss_hist.append(act_loss)
        else:
            sim_day_run_km = est_km if wtype not in ("REST", "COMPLETED_RUN") else 0.0
            daily_max_run_hist.append(sim_day_run_km)
            sim_yesterday_run_km = sim_day_run_km
            sim_week_completed_km += sim_day_run_km
            if i == 0 and str(latest_m.get("date") or "") == d.isoformat():
                sim_ctl = sim_ctl + alpha_ctl * est_tss
                sim_atl = sim_atl + alpha_atl * est_tss
                if mech_hist:
                    mech_hist[-1] = est_mech
                else:
                    mech_hist.append(est_mech)
            else:
                sim_ctl = sim_ctl + alpha_ctl * (est_tss - sim_ctl)
                sim_atl = sim_atl + alpha_atl * (est_tss - sim_atl)
                mech_hist.append(est_mech)
                est_day_vert = float((wo.get("scaling") or {}).get("target_vert_m") or 0.0)
                vert_hist.append(est_day_vert)
                loss_hist.append(est_day_vert if wtype != "SUSTAINED_CLIMB" else est_day_vert * 0.5)
            daily_tid_hist.append(est_tid)
            sim_rec = _advance_recency(sim_rec, wtype)
            est_tot_z = max(1e-6, est_tid[0] + est_tid[1] + est_tid[2])
            est_hi_km = sim_day_run_km * ((est_tid[1] + est_tid[2]) / est_tot_z) if wtype not in ("REST", "COMPLETED_RUN") else 0.0
            sim_tss_hist.append(est_tss)
            sim_hi_km_hist.append(est_hi_km)
            sim_run_km_hist.append(sim_day_run_km)
            sim_consec_hard = (sim_consec_hard + 1) if (est_hi_km >= 2.0 or wtype in SPEEDWORK_TYPES or est_tss >= 75.0) else 0
            sim_prev_spike_ratio = (
                round(sim_day_run_km / max(daily_max_run_hist[-30:-1], default=0.0), 3)
                if (max(daily_max_run_hist[-30:-1], default=0.0) > 0.0 and sim_day_run_km > float(getattr(sim_cfg, "single_session_spike_min_km", 10.0)))
                else 0.0
            )

        if sim_rtr_active or gate_active(sim_long_race, d):
            sim_last_disruption = d
        if sim_rtr_active:
            if sim_rtr_day < sim_rtr_total:
                sim_rtr_day += 1
            else:
                sim_rtr_active = False
        if wtype == "RACE_EXECUTION":
            max_sim_r_km = max((float(r.distance_km or 0.0) for r in day_races), default=0.0)
            if max_sim_r_km >= LONG_RACE_KM:
                sim_long_race = LongRace(d, gate_days(max_sim_r_km))

        h_cal_item = h_days_cal[i] if i < len(h_days_cal) else None
        h_cal_shifted = bool(h_cal_item and h_cal_item.get("horizon_shifted")) if i > 0 else bool(h_cal_item and (h_cal_item.get("shifted_from") or h_cal_item.get("shifted_to")))
        h_cal_reason = (h_cal_item.get("shift_reason") if h_cal_shifted else None) if h_cal_item else None
        projected_by_date[d] = {
            "date": d.isoformat(),
            "weekday": d.strftime("%a"),
            "is_today": (d == today),
            "is_past": False,
            "is_completed": False,
            "day_role": day_role,
            "is_date_override": day_is_override,
            "macrocycle_phase": day_phase,
            "workout_type": wtype,
            "title": wo["title"],
            "duration_min": dur_min,
            "duration_fmt": _fmt_hours_min(dur_min),
            "estimated_km": est_km,
            "estimated_tss": int(round(est_tss)),
            "summary": wo["summary"],
            "intervals_icu_syntax": wo["intervals_icu_syntax"],
            "steps": wo.get("steps", []),
            "note": note,
            "compliance_score": None,
            "races": [{"name": r.name, "priority": r.priority, "distance_km": r.distance_km} for r in day_races],
            "horizon_shifted": h_cal_shifted,
            "shift_reason": h_cal_reason,
        }

    # Assemble Monday-Sunday week rows
    rx_by_date_cal = {p.day.isoformat(): p for p in (prescriptions or []) if getattr(p, "day", None) is not None}
    calendar_weeks: List[dict] = []
    total_weeks_span = n_past + n_weeks
    for w_idx in range(total_weeks_span):
        w_mon = cal_start + timedelta(weeks=w_idx)
        w_sun = w_mon + timedelta(days=6)
        is_past_week = w_sun < today
        is_current_week = w_mon <= today <= w_sun

        w_phase, w_target_km, w_target_vert = get_week_context_for_date(
            max(w_mon, today), periodization, fallback_phase=macrocycle_phase, fallback_km=None
        )
        plan_week = next((w for w in (periodization or {}).get("weeks", []) if w.get("start_date") == w_mon.isoformat()), None)
        if plan_week is not None:
            w_phase = str(plan_week.get("phase") or w_phase)
        if is_past_week:
            w_phase = "Completed"

        days_list: List[dict] = []
        wk_est_min = 0
        wk_est_km = 0.0
        wk_est_tss = 0
        wk_comp_km = 0.0
        wk_comp_min = 0
        wk_run_days = 0

        for dow in range(7):
            d = w_mon + timedelta(days=dow)
            d_iso = d.isoformat()
            day_races = races_by_date.get(d, [])
            day_dc = resolve_day_constraint(sim_cfg, d)
            day_role = day_dc["role"]
            day_is_override = bool(day_dc.get("is_override", False))

            if d < today:
                d_acts = [
                    a for a in acts_by_day.get(d, [])
                    if not str(a.activity_id or "").startswith("rpe_") and float(a.duration_min or 0.0) > 0.0
                ]
                m_row = metrics_by_date.get(d_iso, {})
                comp_score = m_row.get("compliance_score")
                if d_acts:
                    run_acts = [a for a in d_acts if a.sport_type in ("Run", "TrailRun", "VirtualRun")]
                    tot_min = int(round(sum(a.duration_min for a in d_acts)))
                    tot_km = round(sum(a.distance_km for a in run_acts), 1)
                    tot_tss = int(round(sum(a.sanitized_tss for a in d_acts)))
                    primary_a = max(d_acts, key=lambda a: a.duration_min)
                    wt = "COMPLETED_RUN" if run_acts else "CROSS_TRAIN"
                    title = primary_a.name if len(d_acts) == 1 else f"{primary_a.name} (+{len(d_acts)-1})"
                    summary = f"{tot_km:.1f} km • {_fmt_hours_min(tot_min)} • {tot_tss} TSS" if run_acts else f"{primary_a.sport_type} • {_fmt_hours_min(tot_min)} • {tot_tss} TSS"
                    if run_acts:
                        wk_run_days += 1
                    wk_est_min += tot_min
                    wk_est_km += tot_km
                    wk_est_tss += tot_tss
                    wk_comp_km += tot_km
                    wk_comp_min += tot_min
                    day_rx = rx_by_date_cal.get(d_iso)
                    day_debrief = None
                    for a in run_acts:
                        if getattr(a, "work_reps", None):
                            day_debrief = compute_rep_split_debrief(a, day_rx, zones_info)
                            if day_debrief:
                                break
                    days_list.append({
                        "date": d_iso,
                        "weekday": d.strftime("%a"),
                        "is_today": False,
                        "is_past": True,
                        "is_completed": True,
                        "day_role": day_role,
                        "macrocycle_phase": w_phase,
                        "workout_type": wt,
                        "title": title,
                        "duration_min": tot_min,
                        "duration_fmt": _fmt_hours_min(tot_min),
                        "estimated_km": tot_km,
                        "estimated_tss": tot_tss,
                        "summary": summary,
                        "intervals_icu_syntax": "",
                        "note": f"Logged ({primary_a.sport_type})" + (f" • Compliance {comp_score}%" if comp_score is not None else ""),
                        "compliance_score": comp_score,
                        "rep_debrief": day_debrief,
                        "races": [{"name": r.name, "priority": r.priority, "distance_km": r.distance_km} for r in day_races],
                    })
                else:
                    tag = m_row.get("state_tag", "NORMAL")
                    days_list.append({
                        "date": d_iso,
                        "weekday": d.strftime("%a"),
                        "is_today": False,
                        "is_past": True,
                        "is_completed": True,
                        "day_role": day_role,
                        "macrocycle_phase": w_phase,
                        "workout_type": "REST",
                        "title": f"Rest ({tag})" if tag not in ("NORMAL", "SYNC_GAP") else "Rest Day",
                        "duration_min": 0,
                        "duration_fmt": "0m",
                        "estimated_km": 0.0,
                        "estimated_tss": 0,
                        "summary": "No activity logged.",
                        "intervals_icu_syntax": "",
                        "note": "Completed rest",
                        "compliance_score": comp_score,
                        "races": [{"name": r.name, "priority": r.priority, "distance_km": r.distance_km} for r in day_races],
                    })
            else:
                card = dict(projected_by_date[d])
                # If today already has a logged run, use actuals so weekly totals are not double-counted
                used_today_actual = False
                if d == today and acts_by_day.get(d):
                    run_today = [a for a in acts_by_day[d] if a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0 and not str(a.activity_id or "").startswith("rpe_")]
                    if run_today:
                        act_km = round(sum(float(a.distance_km or 0.0) for a in run_today), 1)
                        act_min = int(round(sum(float(a.duration_min or 0.0) for a in run_today)))
                        act_tss = int(round(sum(float(a.sanitized_tss or 0.0) for a in run_today)))
                        primary_today = max(run_today, key=lambda a: a.duration_min)
                        m_today_row = metrics_by_date.get(d_iso, {})
                        comp_today = m_today_row.get("compliance_score")
                        card["logged_today_km"] = act_km
                        card["logged_today_min"] = act_min
                        if act_km > 0 or act_min > 0:
                            used_today_actual = True
                            card["is_completed"] = True
                            card["estimated_km"] = act_km
                            card["duration_min"] = act_min
                            card["duration_fmt"] = _fmt_hours_min(act_min)
                            card["estimated_tss"] = act_tss
                            card["compliance_score"] = comp_today
                            if card["workout_type"] == "COMPLETED_RUN" or today_adaptation.get("status") == "COMPLETED_TODAY":
                                card["workout_type"] = "COMPLETED_RUN"
                                card["title"] = primary_today.name if len(run_today) == 1 else f"{primary_today.name} (+{len(run_today) - 1})"
                                card["summary"] = f"{act_km:.1f} km • {_fmt_hours_min(act_min)} • {act_tss} TSS"
                                card["note"] = f"Logged today ({primary_today.sport_type})" + (f" • Compliance {comp_today}%" if comp_today is not None else "")
                                today_rx = rx_by_date_cal.get(d_iso)
                                for rt_a in run_today:
                                    if getattr(rt_a, "work_reps", None):
                                        td_deb = compute_rep_split_debrief(rt_a, today_rx, zones_info)
                                        if td_deb:
                                            card["rep_debrief"] = td_deb
                                            break
                        wk_comp_km += act_km
                        wk_comp_min += act_min
                if card["workout_type"] != "REST" or used_today_actual:
                    wk_run_days += 1
                wk_est_min += int(card["duration_min"])
                wk_est_km += float(card["estimated_km"])
                wk_est_tss += int(card["estimated_tss"])
                days_list.append(card)

        calendar_weeks.append({
            "week_index": w_idx - n_past,
            "start_date": w_mon.isoformat(),
            "end_date": w_sun.isoformat(),
            "is_current_week": is_current_week,
            "is_past_week": is_past_week,
            "phase": w_phase,
            "target_km": round(float(w_target_km), 1) if (w_target_km is not None and not is_past_week) else None,
            "target_vert_m": int(round(w_target_vert)) if (w_target_vert and not is_past_week) else 0,
            "estimated_total_km": round(wk_est_km, 1),
            "estimated_total_min": wk_est_min,
            "estimated_time_fmt": _fmt_hours_min(wk_est_min),
            "estimated_total_tss": wk_est_tss,
            "completed_km": round(wk_comp_km, 1),
            "completed_min": wk_comp_min,
            "run_days_count": wk_run_days,
            "days": days_list,
        })

    future_weeks_only = [w for w in calendar_weeks if not w["is_past_week"]]
    total_proj_km = round(sum(w["estimated_total_km"] for w in future_weeks_only), 1)
    total_proj_min = sum(w["estimated_total_min"] for w in future_weeks_only)
    avg_wk_km = round(total_proj_km / len(future_weeks_only), 1) if future_weeks_only else 0.0
    avg_wk_min = int(round(total_proj_min / len(future_weeks_only))) if future_weeks_only else 0

    return {
        "start_date": cal_start.isoformat(),
        "end_date": cal_end.isoformat(),
        "weeks_requested": n_weeks,
        "past_weeks": n_past,
        "summary": {
            "projected_weeks": len(future_weeks_only),
            "total_projected_km": total_proj_km,
            "total_projected_min": total_proj_min,
            "total_projected_time_fmt": _fmt_hours_min(total_proj_min),
            "avg_weekly_km": avg_wk_km,
            "avg_weekly_min": avg_wk_min,
            "avg_weekly_time_fmt": _fmt_hours_min(avg_wk_min),
        },
        "weeks": calendar_weeks,
    }
