import statistics
from datetime import date, timedelta
from typing import List, Optional, Tuple
from .config import EngineConfig, resolve_day_constraint
from .models import SanitizedActivity, VALID_RUN_SPORTS, name_has, STRICT_EASY_NAME_TOKENS, strip_phase_tag
from .injury_risk import risk_tolerance_volume_params

# Word-bounded keywords that mark a run as quality work when no time-in-zone data exists.
QUALITY_NAME_TOKENS = (
    "threshold",
    "vo2",
    "vo2max",
    "vo2 max",
    "interval",
    "hill",
    "fartlek",
    "speed",
    "speedwork",
    "race",
    "time trial",
    "sustained climb",
    "sustained road climb",
    "road climb",
    "downhill conditioning",
    "downhill eccentric",
)

def _classify_activity_zones_min(act: SanitizedActivity, zones_info: Optional[dict] = None) -> Tuple[float, float, float]:
    """
    Returns (low_min [Z1-Z2], mod_min [Z3], high_min [Z4-Z5]) for a running activity.
    Uses exact Intervals.icu time_in_zones_min when present; otherwise estimates from
    activity flags, HR, GAP, and name keywords.
    """
    if act.sport_type not in VALID_RUN_SPORTS or act.duration_min <= 0:
        return 0.0, 0.0, 0.0

    tiz = act.time_in_zones_min or {}
    tiz_total = sum(float(v or 0.0) for v in tiz.values()) if tiz else 0.0
    if tiz and not act.cadence_lock_flagged and tiz_total >= max(5.0, float(act.duration_min) * 0.50):
        low_m = float(tiz.get("Z1", 0.0) or 0.0) + float(tiz.get("Z2", 0.0) or 0.0)
        mod_m = float(tiz.get("Z3", 0.0) or 0.0)
        high_m = sum(
            float(tiz.get(zk, 0.0) or 0.0)
            for zk in ("Z4", "Z5", "Z5a", "Z5b", "Z5c", "Z6", "Z7")
        )
        return round(low_m, 2), round(mod_m, 2), round(high_m, 2)

    dur = float(act.duration_min)
    name_clean = strip_phase_tag(act.name).lower()
    cs_pace = float((zones_info or {}).get("cs_pace_sec_km") or 255.0)
    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    pace = act.gap_sec_km or act.avg_pace_sec_km

    easy_named = name_has(name_clean, *STRICT_EASY_NAME_TOKENS)
    if act.is_interval_or_race or (not easy_named and name_has(name_clean, *QUALITY_NAME_TOKENS)):
        return round(dur * 0.55, 2), round(dur * 0.10, 2), round(dur * 0.35, 2)
    if not easy_named and name_has(name_clean, "tempo", "marathon pace", "progressive"):
        return round(dur * 0.55, 2), round(dur * 0.35, 2), round(dur * 0.10, 2)
    if name_has(name_clean, "stride"):
        return round(dur * 0.90, 2), round(dur * 0.05, 2), round(dur * 0.05, 2)

    # Fallback to HR or GAP vs CS
    if act.avg_hr and not act.cadence_lock_flagged and "Z4" in z_map and "Z3" in z_map:
        if act.avg_hr >= z_map["Z4"]["hr_min"]:
            return round(dur * 0.45, 2), round(dur * 0.15, 2), round(dur * 0.40, 2)
        if act.avg_hr >= z_map["Z3"]["hr_min"]:
            return round(dur * 0.55, 2), round(dur * 0.35, 2), round(dur * 0.10, 2)
    elif pace and pace > 0:
        if pace <= cs_pace * 1.05:
            return round(dur * 0.45, 2), round(dur * 0.15, 2), round(dur * 0.40, 2)
        if pace <= cs_pace * 1.14:
            return round(dur * 0.55, 2), round(dur * 0.35, 2), round(dur * 0.10, 2)

    return round(dur * 0.95, 2), round(dur * 0.05, 2), 0.0


def _is_high_intensity_activity(act: SanitizedActivity, zones_info: Optional[dict] = None) -> bool:
    if act.sport_type not in VALID_RUN_SPORTS or act.duration_min < 12.0:
        return False
    _, _, high_m = _classify_activity_zones_min(act, zones_info)
    if high_m >= 8.0:
        return True
    name_clean = strip_phase_tag(act.name).lower()
    if act.is_interval_or_race or (not name_has(name_clean, *STRICT_EASY_NAME_TOKENS) and name_has(name_clean, *QUALITY_NAME_TOKENS)):
        return True
    return False


def compute_dynamic_long_run_threshold(
    prior_runs: List[SanitizedActivity],
    target_day: date,
    fallback_min: float = 75.0,
) -> float:
    """
    Computes an athlete-relative 90-day Long Run duration threshold (v4.3):
    max(65.0, min(120.0, 1.35 * median_90d_run_duration_min)).
    Falls back to 75.0 min when fewer than 5 runs (>= 15 min) exist in the 90-day window.
    """
    cutoff = target_day - timedelta(days=90)
    durs = [
        float(a.duration_min)
        for a in prior_runs
        if a.sport_type in VALID_RUN_SPORTS
        and cutoff <= a.activity_date < target_day
        and a.duration_min >= 15.0
    ]
    if len(durs) < 5:
        return round(float(fallback_min), 1)
    return round(max(65.0, min(120.0, 1.35 * statistics.median(durs))), 1)


def _is_long_run_activity(act: SanitizedActivity, min_duration_min: float = 75.0) -> bool:
    if act.sport_type not in VALID_RUN_SPORTS:
        return False
    name_clean = strip_phase_tag(act.name).lower()
    if name_has(name_clean, "medium-long", "medium long", "mlr") and act.duration_min < 85.0:
        return False
    is_explicit_long = name_has(name_clean, "long", "b2b", "back-to-back", "marathon", "ultra")
    is_midweek_quality = (
        not is_explicit_long
        and (
            act.is_interval_or_race
            or name_has(
                name_clean,
                "threshold", "vo2", "vo2max", "vo2 max", "interval",
                "hill", "climb", "climbing", "tempo", "downhill", "speedwork", "fartlek",
            )
        )
    )
    if is_midweek_quality:
        return act.duration_min >= max(95.0, float(min_duration_min) * 1.35)
    km_thresh = round(max(12.0, (float(min_duration_min) / 75.0) * 14.0), 1)
    return act.duration_min >= float(min_duration_min) or act.distance_km >= km_thresh


def _is_mlr_activity(
    act: SanitizedActivity,
    long_run_threshold_min: float = 75.0,
    zones_info: Optional[dict] = None,
) -> bool:
    """Identifies a midweek Medium-Long Run (60-80m steady aerobic Z2 or explicitly named MLR)."""
    if act.sport_type not in VALID_RUN_SPORTS or act.duration_min < 55.0:
        return False
    name_clean = strip_phase_tag(act.name).lower()
    if name_has(name_clean, "medium-long", "medium long", "mlr"):
        return True
    if 60.0 <= float(act.duration_min) <= 82.0:
        if _is_long_run_activity(act, min_duration_min=long_run_threshold_min):
            return False
        if _is_high_intensity_activity(act, zones_info):
            return False
        if not name_has(name_clean, *STRICT_EASY_NAME_TOKENS) and name_has(name_clean, "tempo"):
            return False
        return True
    return False


def _compute_tid_window(
    activities: List[SanitizedActivity],
    ref_day: date,
    window_days: int,
    zones_info: Optional[dict] = None,
) -> dict:
    cutoff = ref_day - timedelta(days=window_days)
    low_m = mod_m = high_m = 0.0
    for a in activities:
        if cutoff <= a.activity_date < ref_day and a.sport_type in VALID_RUN_SPORTS:
            l_m, m_m, h_m = _classify_activity_zones_min(a, zones_info)
            low_m += l_m
            mod_m += m_m
            high_m += h_m
    total = low_m + mod_m + high_m
    if total <= 0.0:
        return {"low_pct": 100.0, "mod_pct": 0.0, "high_pct": 0.0, "total_run_min": 0.0}
    return {
        "low_pct": round((low_m / total) * 100.0, 1),
        "mod_pct": round((mod_m / total) * 100.0, 1),
        "high_pct": round((high_m / total) * 100.0, 1),
        "total_run_min": round(total, 1),
    }


def compute_week_progress(
    target_day: date,
    sanitized_activities: List[SanitizedActivity],
    cfg: EngineConfig,
    week_target_km: Optional[float] = None,
    week_target_vert_m: Optional[float] = None,
    week_target_loss_m: Optional[float] = None,
) -> dict:
    """Computes Monday-Sunday intra-week running volume & vertical budget and remaining runnable days."""
    week_monday = target_day - timedelta(days=target_day.weekday())
    week_runs = [
        a for a in sanitized_activities
        if a.sport_type in VALID_RUN_SPORTS and week_monday <= a.activity_date < target_day
    ]
    completed_km = sum(float(a.distance_km or 0.0) for a in week_runs)
    completed_vert_m = round(sum(float(a.elevation_gain_m or 0.0) for a in week_runs), 0)
    completed_loss_m = round(sum(float(a.elevation_loss_m or 0.0) for a in week_runs), 0)

    tgt = float(week_target_km) if (week_target_km is not None and float(week_target_km) > 0) else None
    remaining_days = [
        rule for rule in (resolve_day_constraint(cfg, week_monday + timedelta(days=i)) for i in range(target_day.weekday(), 7))
        if rule["role"] != "UNAVAILABLE" and int(rule["max_duration_min"]) > 0
    ]
    rem_km = max(0.0, tgt - completed_km) if tgt is not None else None
    pct = round(min(200.0, (completed_km / tgt) * 100.0), 1) if (tgt is not None and tgt > 0) else 0.0
    tgt_v = int(round(float(week_target_vert_m))) if (week_target_vert_m is not None and float(week_target_vert_m) > 0) else 0
    tgt_l = int(round(float(week_target_loss_m))) if (week_target_loss_m is not None and float(week_target_loss_m) > 0) else 0
    return {
        "week_start": week_monday.isoformat(),
        "completed_km": round(completed_km, 1),
        "target_km": round(tgt, 1) if tgt is not None else None,
        "remaining_km": round(rem_km, 1) if rem_km is not None else None,
        "completed_vert_m": int(completed_vert_m),
        "target_vert_m": tgt_v,
        "completed_loss_m": int(completed_loss_m),
        "target_loss_m": tgt_l,
        "remaining_run_days": len(remaining_days),
        "pct_complete": pct,
    }


def effective_single_session_cap_km(max_run_30d_km: float, cfg: EngineConfig) -> float:
    """Compute Frandsen (2025) 30d single-session cap coupled to active risk_tolerance."""
    spike_pct = float(getattr(cfg, "single_session_spike_pct", 0.15))
    spike_min_km = float(getattr(cfg, "single_session_spike_min_km", 10.0))
    rt_ratio = float(risk_tolerance_volume_params(getattr(cfg, "risk_tolerance", "NORMAL"))["frandsen_max_ratio"])
    cfg_ratio = 1.0 + spike_pct
    if rt_ratio < 1.15:
        eff_ratio = min(cfg_ratio, rt_ratio)
    elif rt_ratio > 1.15 and abs(spike_pct - 0.15) < 1e-6:
        eff_ratio = rt_ratio
    else:
        eff_ratio = cfg_ratio
    return round(max(spike_min_km, max(0.0, float(max_run_30d_km)) * eff_ratio), 2)


def compute_athlete_state_vector(
    target_day: date,
    daily_metrics: List[dict],
    sanitized_activities: List[SanitizedActivity],
    zones_info: Optional[dict],
    cfg: EngineConfig,
    week_target_km: Optional[float] = None,
    week_target_vert_m: Optional[float] = None,
    week_target_loss_m: Optional[float] = None,
) -> dict:
    """
    Computes the full stimulus-history, rolling TID (7d/14d), fatigue, and compliance
    state vector strictly prior to `target_day` to drive autonomous workout selection.
    """
    prior_runs = [
        a for a in sanitized_activities
        if a.sport_type in VALID_RUN_SPORTS and a.activity_date < target_day and a.duration_min > 0
    ]

    def days_since(predicate) -> int:
        dates = [a.activity_date for a in prior_runs if predicate(a)]
        if not dates:
            return 30
        return min(30, max(1, (target_day - max(dates)).days))

    long_run_thresh_min = compute_dynamic_long_run_threshold(prior_runs, target_day)
    d_long = days_since(lambda a: _is_long_run_activity(a, min_duration_min=long_run_thresh_min))
    d_mlr = days_since(lambda a: _is_mlr_activity(a, long_run_threshold_min=long_run_thresh_min, zones_info=zones_info))
    d_thr = days_since(
        lambda a: name_has(a.name, "threshold")
        or (
            a.is_interval_or_race
            and not name_has(a.name, "vo2", "vo2max", "vo2 max", "hill", "climb", "climbing", "descent", "downhill", "tempo")
        )
    )
    d_vo2 = days_since(lambda a: name_has(a.name, "vo2", "vo2max", "vo2 max") or (not a.cadence_lock_flagged and (a.time_in_zones_min or {}).get("Z5", 0.0) >= 6.0))
    d_hills = days_since(lambda a: name_has(a.name, "hill", "climb", "climbing", "descent", "downhill"))
    d_tempo = days_since(
        lambda a: (
            (not name_has(strip_phase_tag(a.name).lower(), *STRICT_EASY_NAME_TOKENS) and name_has(strip_phase_tag(a.name).lower(), "tempo"))
            or (not a.cadence_lock_flagged and (a.time_in_zones_min or {}).get("Z3", 0.0) >= 15.0)
        )
    )
    d_high = min(days_since(lambda a: _is_high_intensity_activity(a, zones_info)), d_tempo)
    d_strides = days_since(lambda a: name_has(a.name, "stride"))

    run_dates = {a.activity_date for a in prior_runs}
    d_rest = 30
    for back in range(1, 31):
        if (target_day - timedelta(days=back)) not in run_dates:
            d_rest = back
            break

    tid_7d = _compute_tid_window(prior_runs, target_day, 7, zones_info)
    tid_14d = _compute_tid_window(prior_runs, target_day, 14, zones_info)

    # Check if the most recent quality session (within last 10 days) failed compliance or had RPE excess >= 2
    last_quality_failed = False
    recent_q_dates = sorted(
        {a.activity_date for a in prior_runs if _is_high_intensity_activity(a, zones_info) and (target_day - a.activity_date).days <= 10},
        reverse=True,
    )
    if recent_q_dates:
        latest_q_date = recent_q_dates[0]
        latest_q_acts = [a for a in prior_runs if a.activity_date == latest_q_date]
        if any(a.failed_workout or (a.rpe is not None and a.expected_rpe is not None and (a.rpe - a.expected_rpe) >= 2.0) for a in latest_q_acts):
            last_quality_failed = True
        else:
            q_iso = latest_q_date.isoformat()
            for m in reversed(daily_metrics[-14:]):
                if m.get("date") == q_iso and (m.get("auto_failed_workout") or m.get("negative_outcome")):
                    last_quality_failed = True
                    break

    max_run_30d_km = round(
        max(
            (
                float(a.distance_km or 0.0)
                for a in sanitized_activities
                if a.sport_type in VALID_RUN_SPORTS
                and a.activity_date < target_day
                and 1 <= (target_day - a.activity_date).days <= 30
            ),
            default=0.0,
        ),
        2,
    )

    yesterday_date = target_day - timedelta(days=1)
    yesterday_run_km = round(
        sum(
            float(a.distance_km or 0.0)
            for a in sanitized_activities
            if a.sport_type in VALID_RUN_SPORTS and a.activity_date == yesterday_date
        ),
        2,
    )

    week_prog = compute_week_progress(
        target_day, sanitized_activities, cfg,
        week_target_km=week_target_km,
        week_target_vert_m=week_target_vert_m,
        week_target_loss_m=week_target_loss_m,
    )
    tgt_iso = target_day.isoformat()
    upto_m = [m for m in (daily_metrics or []) if str(m.get("date") or "")[:10] <= tgt_iso]
    latest_m = upto_m[-1] if upto_m else (daily_metrics[-1] if daily_metrics else {})
    return {
        "target_day": target_day.isoformat(),
        "max_run_30d_km": max_run_30d_km,
        "yesterday_run_km": yesterday_run_km,
        "week_progress": week_prog,
        "stimulus_recency": {
            "days_since_long_run": d_long,
            "days_since_mlr": d_mlr,
            "long_run_threshold_min": long_run_thresh_min,
            "days_since_high_intensity": d_high,
            "days_since_threshold": d_thr,
            "days_since_vo2max": d_vo2,
            "days_since_hills": d_hills,
            "days_since_tempo": d_tempo,
            "days_since_strides": d_strides,
            "days_since_hard_or_long": min(d_long, d_high),
            "days_since_rest": d_rest,
        },
        "tid_7d": tid_7d,
        "tid_14d": tid_14d,
        "fatigue_context": {
            "hrv_z": latest_m.get("hrv_z", 0.0),
            "hrv_cv": latest_m.get("hrv_cv", 0.0),
            "rhr_z": latest_m.get("rhr_z", 0.0),
            "sleep_hours": latest_m.get("sleep_hours"),
            "sys_acwr": latest_m.get("sys_acwr", 1.0),
            "mech_acwr": latest_m.get("mech_acwr", 1.0),
            "ctl": latest_m.get("ctl", 50.0),
            "heavy_strength_yesterday": bool(latest_m.get("heavy_strength_yesterday", False)),
            "pa_hr_valid_pct": latest_m.get("pa_hr_valid_pct"),
            "rtr_gate_active": bool(latest_m.get("rtr_gate_active", False)),
            "state_tag": latest_m.get("state_tag", "NORMAL"),
            "last_quality_failed": last_quality_failed,
        },
    }


def _has_autonomic_or_medical_strain(today_metrics: dict, recent_metrics: List[dict], cfg: EngineConfig) -> bool:
    """
    Returns True if any autonomic, sleep, subjective distress, Pa:Hr drift, or medical tag
    trigger is active — distinguishing true systemic/autonomic fatigue from expected
    post-long-run acute load spikes on Back-to-Back Day 2.
    """
    if today_metrics.get("state_tag", "NORMAL") in ("INJURY", "ILLNESS"):
        return True
    hrv_z = float(today_metrics.get("hrv_z", 0.0))
    hrv_cv = float(today_metrics.get("hrv_cv", 0.0))
    rhr_z = float(today_metrics.get("rhr_z", 0.0))
    if hrv_z <= cfg.hrv_z_downgrade:
        return True
    if hrv_cv >= cfg.hrv_cv_alert and hrv_z < 0:
        return True
    if rhr_z >= cfg.rhr_z_alert:
        return True
    sleep_h = today_metrics.get("sleep_hours")
    if sleep_h is not None and sleep_h < cfg.sleep_downgrade_hours:
        return True
    recent_pahr = [m["pa_hr_valid_pct"] for m in recent_metrics[-3:] if m.get("pa_hr_valid_pct") is not None]
    if recent_pahr and max(recent_pahr) > cfg.pa_hr_decoupling_alert:
        return True
    if not recent_pahr and today_metrics.get("cardiac_cost_elevated"):
        return True
    for k in ("soreness", "fatigue", "feel", "mood"):
        if today_metrics.get(k) is not None and int(today_metrics[k]) >= 4:
            return True
    sq_val = today_metrics.get("sleep_quality")
    if sq_val is not None and int(sq_val) >= 4:
        return True
    return False
