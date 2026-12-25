"""
Pure-Python Phase 3 Engine:
- Block Progression Memory (`compute_progression_memory`)
- D'-Profile Interval Sizing Rule Table (`compute_d_prime_interval_sizing`)
- v_m vs. E_l Bottleneck Scoring (`compute_bottleneck_profile`)
- Automated Assessment Freshness & Gating (`compute_assessment_readiness`)

Zero third-party dependencies — safe for Termux Android home-server deployment.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List, Optional

from .config import EngineConfig
from .models import RaceGoal, SanitizedActivity, strip_phase_tag
from .physiology import VALID_RUN_SPORTS, compute_rep_split_debrief

PROGRESSION_FAMILIES = ("THRESHOLD", "VO2MAX", "TEMPO_Z3", "HILL_REPS")


def _classify_activity_family(
    act: SanitizedActivity,
    rx_by_date: Dict[date, object],
) -> Optional[str]:
    rx = rx_by_date.get(act.activity_date)
    if rx is not None:
        rx_wt = str(getattr(rx, "workout_type", "") or "").upper()
        if rx_wt in PROGRESSION_FAMILIES:
            return rx_wt
    clean_name = strip_phase_tag(getattr(act, "name", "") or "").lower()
    if any(tok in clean_name for tok in ("hill repeat", "hill rep", "hill sprint", "hills")):
        return "HILL_REPS"
    if any(tok in clean_name for tok in ("vo2", "v02", "vo2max", "interval")):
        return "VO2MAX"
    if any(tok in clean_name for tok in ("threshold", "cruise", "lthr", "lactate")):
        return "THRESHOLD"
    if "tempo" in clean_name:
        return "TEMPO_Z3"
    return None


def _extract_quality_minutes(act: SanitizedActivity, fam: str, rx: Optional[object]) -> float:
    reps = getattr(act, "work_reps", None) or []
    if reps:
        rep_sec = sum(float(r.get("duration_sec") or 0.0) for r in reps if isinstance(r, dict))
        if rep_sec > 0.0:
            return round(rep_sec / 60.0, 1)
    tiz = getattr(act, "time_in_zones_min", None) or {}
    if fam == "TEMPO_Z3":
        q_m = float(tiz.get("Z3", 0.0) or 0.0) + float(tiz.get("Z4", 0.0) or 0.0)
    else:
        q_m = float(tiz.get("Z4", 0.0) or 0.0) + float(tiz.get("Z5", 0.0) or 0.0)
    if q_m > 0.0:
        return round(q_m, 1)
    if rx is not None and float(getattr(rx, "target_quality_min", 0.0) or 0.0) > 0.0:
        return round(float(getattr(rx, "target_quality_min")), 1)
    return round(float(getattr(act, "duration_min", 0.0) or 0.0) * 0.35, 1)


def compute_progression_memory(
    today: date,
    sanitized_activities: Optional[List[SanitizedActivity]],
    prescriptions: Optional[list],
    zones_info: Optional[dict],
    lookback_days: int = 28,
) -> dict:
    """
    Computes rolling 28-day completed stimulus and execution-quality scaling per workout family.
    Returns BASELINE (1.00x, has_history=False) for any family without a qualifying session.
    """
    start_d = today - timedelta(days=max(7, int(lookback_days)))
    rx_by_date: Dict[date, object] = {}
    for rx in (prescriptions or []):
        d_rx = getattr(rx, "day", None)
        if d_rx is not None:
            rx_by_date[d_rx] = rx

    fam_acts: Dict[str, List[SanitizedActivity]] = {f: [] for f in PROGRESSION_FAMILIES}
    for act in (sanitized_activities or []):
        if act.sport_type not in VALID_RUN_SPORTS:
            continue
        if str(getattr(act, "activity_id", "") or "").startswith("rpe_"):
            continue
        if float(getattr(act, "duration_min", 0.0) or 0.0) < 15.0:
            continue
        if not (start_d < act.activity_date <= today):
            continue
        fam = _classify_activity_family(act, rx_by_date)
        if fam is not None:
            fam_acts[fam].append(act)

    families_out: Dict[str, dict] = {}
    for fam in PROGRESSION_FAMILIES:
        acts = sorted(fam_acts[fam], key=lambda a: (a.activity_date, str(a.activity_id or "")))
        if not acts:
            families_out[fam] = {
                "status": "BASELINE",
                "scale": 1.0,
                "has_history": False,
                "sessions_28d": 0,
                "total_quality_min_28d": 0.0,
                "last_date": None,
                "last_quality_min": 0.0,
                "completion_ratio": None,
                "verdict": None,
                "rationale": f"No {fam} session in last {lookback_days}d — using baseline prescription.",
            }
            continue

        latest = acts[-1]
        rx = rx_by_date.get(latest.activity_date)
        total_q_min = round(sum(_extract_quality_minutes(a, fam, rx_by_date.get(a.activity_date)) for a in acts), 1)
        last_q_min = _extract_quality_minutes(latest, fam, rx)

        verdict = None
        if getattr(latest, "work_reps", None):
            debrief = compute_rep_split_debrief(latest, prescription=rx, zones_info=zones_info)
            if isinstance(debrief, dict):
                verdict = str(debrief.get("verdict") or "").upper() or None

        planned_dur = float(getattr(rx, "target_duration_min", 0.0) or 0.0) if rx is not None else 0.0
        comp_ratio = round(float(latest.duration_min) / planned_dur, 2) if planned_dur > 0.0 else 1.0

        pa_hr_raw = getattr(latest, "pa_hr_decoupling", None)
        pa_hr_conf = bool(getattr(latest, "pa_hr_heat_confounded", False))
        pa_hr_val = float(pa_hr_raw) if (pa_hr_raw is not None and not pa_hr_conf) else None

        if (
            verdict in ("MODERATE_OVERREACH", "SEVERE_OVERREACH")
            or comp_ratio < 0.75
            or (pa_hr_val is not None and pa_hr_val >= 7.0)
        ):
            status = "CONSOLIDATE"
            scale = 0.90
            why_parts = []
            if verdict in ("MODERATE_OVERREACH", "SEVERE_OVERREACH"):
                why_parts.append(f"rep fade ({verdict})")
            if comp_ratio < 0.75:
                why_parts.append(f"cut short ({int(round(comp_ratio * 100))}%)")
            if pa_hr_val is not None and pa_hr_val >= 7.0:
                why_parts.append(f"high drift ({pa_hr_val:.1f}% Pa:Hr)")
            rationale = f"Consolidate {fam} (-10%): {', '.join(why_parts)} on {latest.activity_date.isoformat()}."
        elif (
            verdict == "MILD_OVERREACH"
            or comp_ratio < 0.90
            or (pa_hr_val is not None and pa_hr_val >= 6.0)
        ):
            status = "HOLD"
            scale = 1.00
            why_parts = []
            if verdict == "MILD_OVERREACH":
                why_parts.append("mild late fade")
            if comp_ratio < 0.90:
                why_parts.append(f"{int(round(comp_ratio * 100))}% completed")
            if pa_hr_val is not None and pa_hr_val >= 6.0:
                why_parts.append(f"{pa_hr_val:.1f}% Pa:Hr drift")
            rationale = f"Hold {fam} volume: {', '.join(why_parts)} on {latest.activity_date.isoformat()}."
        else:
            status = "STEP_UP"
            scale = 1.12
            rationale = f"Step up {fam} (+12%): clean execution on {latest.activity_date.isoformat()}."

        families_out[fam] = {
            "status": status,
            "scale": scale,
            "has_history": True,
            "sessions_28d": len(acts),
            "total_quality_min_28d": total_q_min,
            "last_date": latest.activity_date.isoformat(),
            "last_quality_min": last_q_min,
            "completion_ratio": comp_ratio,
            "verdict": verdict,
            "rationale": rationale,
        }

    return {
        "as_of": today.isoformat(),
        "lookback_days": lookback_days,
        "families": families_out,
    }


def compute_d_prime_interval_sizing(
    workout_type: str,
    zones_info: Optional[dict],
    phase_bucket: str = "BUILD",
) -> dict:
    """
    Heuristic D'-profile rule table for VO2MAX and HILL_REPS interval rep/recovery durations
    when CS/D' is empirically fitted (`cs_model == 'HYPERBOLIC_2P'`).

    Bands:
      - Low / Diesel (D' <= 140m): shorter reps, fuller recovery ratio.
      - Balanced (140m < D' < 230m): standard 4m VO2 / 60s hill template.
      - High / Anaerobic (D' >= 230m): longer reps outside BASE/TAPER/RECOVERY.

    Returns `applied=False` neutral fallback when uncalibrated.
    """
    wt = str(workout_type or "").upper()
    zi = zones_info or {}
    cs_model = str(zi.get("cs_model") or "").upper()
    cs_raw = zi.get("cs_speed_ms")
    dp_raw = zi.get("d_prime_m")
    cs_ms = float(cs_raw) if cs_raw is not None else 0.0
    d_prime_m = float(dp_raw) if dp_raw is not None else 180.0

    if wt not in ("VO2MAX", "HILL_REPS") or cs_model != "HYPERBOLIC_2P" or cs_ms <= 2.2 or not (30.0 <= d_prime_m <= 500.0):
        return {
            "applied": False,
            "workout_type": wt,
            "d_prime_m": round(d_prime_m, 1) if dp_raw is not None else None,
            "cs_speed_ms": round(cs_ms, 3) if cs_raw is not None else None,
            "profile_label": "Uncalibrated",
            "rationale": "Fallback template used (requires empirically fitted HYPERBOLIC_2P CS/D').",
        }

    if d_prime_m <= 140.0:
        profile_label = "Diesel / Low D'"
    elif d_prime_m >= 230.0:
        profile_label = "Anaerobic / High D'"
    else:
        profile_label = "Balanced"

    phase_u = str(phase_bucket or "BUILD").upper()

    if wt == "VO2MAX":
        # Rule table: Low (<=140m) -> 3m/3m, Balanced -> 4m/3m, High (>=230m, BUILD/PEAK) -> 5m/3-4m
        if d_prime_m <= 140.0:
            rep_min = 3
            rec_min = 3
        elif d_prime_m >= 230.0 and phase_u not in ("BASE", "TAPER", "RECOVERY"):
            rep_min = 5
            rec_min = 3 if d_prime_m >= 240.0 else 4
        else:
            rep_min = 4
            rec_min = 3

        return {
            "applied": True,
            "workout_type": wt,
            "d_prime_m": round(d_prime_m, 1),
            "cs_speed_ms": round(cs_ms, 3),
            "profile_label": profile_label,
            "rep_min": rep_min,
            "rec_min": rec_min,
            "rationale": f"D'-profile rule ({profile_label}, D'={d_prime_m:.0f}m): {rep_min}m reps / {rec_min}m jog.",
        }

    # HILL_REPS rule table: Low (<=140m) -> 45s/2m, Balanced -> 60s/2m, High (>=230m, non-taper/recovery) -> 75s/3m
    if d_prime_m <= 140.0:
        rep_sec_i = 45
        jog_m = 2
    elif d_prime_m >= 230.0 and phase_u not in ("TAPER", "RECOVERY"):
        rep_sec_i = 75
        jog_m = 3
    else:
        rep_sec_i = 60
        jog_m = 2
    return {
        "applied": True,
        "workout_type": wt,
        "d_prime_m": round(d_prime_m, 1),
        "cs_speed_ms": round(cs_ms, 3),
        "profile_label": profile_label,
        "rep_sec": rep_sec_i,
        "jog_m": jog_m,
        "rationale": f"D'-profile rule ({profile_label}, D'={d_prime_m:.0f}m): {rep_sec_i}s hills / {jog_m}m jog down.",
    }


def compute_bottleneck_profile(
    ef_trend: Optional[dict],
    durability_profile: Optional[dict],
    zones_info: Optional[dict],
    target_race_distance_km: float = 21.1,
) -> dict:
    """
    Closes display-only EF/durability loops into a bounded v_m vs. E_l bottleneck profile
    with small selector score nudges (0.0 when BALANCED or INSUFFICIENT_DATA).
    """
    ef = ef_trend or {}
    dur = durability_profile or {}
    dist = float(target_race_distance_km or 21.1)
    med_pahr_raw = dur.get("median_pahr_90d")
    med_pahr = float(med_pahr_raw) if med_pahr_raw is not None else None
    wk_km_raw = dur.get("weekly_km_28d")
    wk_km = float(wk_km_raw) if wk_km_raw is not None else None
    ef_dir = str(ef.get("trend") or "INSUFFICIENT_DATA").upper()
    ef_delta = ef.get("delta_pct")

    if med_pahr is None and ef_dir == "INSUFFICIENT_DATA":
        return {
            "bottleneck": "INSUFFICIENT_DATA",
            "label": "Insufficient Data",
            "nudges": {},
            "median_pahr_90d": None,
            "weekly_km_28d": wk_km,
            "ef_trend": ef_dir,
            "ef_delta_pct": ef_delta,
            "reasons": ["Need 90d steady Pa:Hr or EF history to diagnose v_m vs E_l bottleneck."],
        }

    endurance_reasons: List[str] = []
    if dist >= 18.0:
        if med_pahr is not None and med_pahr >= 5.5:
            endurance_reasons.append(f"90d median Pa:Hr drift {med_pahr:.1f}% >= 5.5%")
        if ef_dir == "DECLINING":
            endurance_reasons.append(f"Aerobic efficiency declining ({ef_delta:+.1f}%)" if ef_delta is not None else "Aerobic efficiency declining")
        if wk_km is not None and dist >= 35.0 and wk_km < dist * 1.15:
            endurance_reasons.append(f"28d volume ({wk_km:.0f} km/wk) below durability target for {dist:g} km")

    if endurance_reasons:
        return {
            "bottleneck": "ENDURANCE_LIMITED",
            "label": "Endurance Limited (E_l)",
            "nudges": {
                "TEMPO_Z3": 6.0,
                "VO2MAX": -5.0,
            },
            "median_pahr_90d": med_pahr,
            "weekly_km_28d": wk_km,
            "ef_trend": ef_dir,
            "ef_delta_pct": ef_delta,
            "reasons": endurance_reasons,
        }

    if (
        med_pahr is not None
        and med_pahr <= 3.8
        and ef_dir in ("IMPROVING", "STABLE", "INSUFFICIENT_DATA")
        and (dist <= 21.1 or (wk_km is not None and wk_km >= dist * 1.6))
    ):
        reasons = [f"Strong aerobic durability (90d median Pa:Hr {med_pahr:.1f}% <= 3.8%)"]
        if ef_dir == "IMPROVING":
            reasons.append("EF trending upward")
        return {
            "bottleneck": "SPEED_LIMITED",
            "label": "Speed / Power Limited (v_m)",
            "nudges": {
                "THRESHOLD": 8.0,
                "VO2MAX": 8.0,
                "HILL_REPS": 6.0,
            },
            "median_pahr_90d": med_pahr,
            "weekly_km_28d": wk_km,
            "ef_trend": ef_dir,
            "ef_delta_pct": ef_delta,
            "reasons": reasons,
        }

    return {
        "bottleneck": "BALANCED",
        "label": "Balanced (v_m / E_l)",
        "nudges": {},
        "median_pahr_90d": med_pahr,
        "weekly_km_28d": wk_km,
        "ef_trend": ef_dir,
        "ef_delta_pct": ef_delta,
        "reasons": ["Aerobic durability and speed profile are balanced."],
    }


def compute_assessment_readiness(
    today: date,
    sanitized_activities: Optional[List[SanitizedActivity]],
    zones_info: Optional[dict],
    cfg: EngineConfig,
    races: Optional[List[RaceGoal]] = None,
    macrocycle_phase: str = "Build",
    readiness_sev: int = 0,
    rtr_active: bool = False,
    post_race_active: bool = False,
    current_ctl: float = 50.0,
    stale_days: int = 45,
    cooldown_days: int = 28,
) -> dict:
    """
    Evaluates staleness of short (v_m / 6m MAS) and long (CS / 3.2k) model anchors and gates
    automatic assessment scheduling behind established-base, cooldown, phase, and race guards.
    """
    zi = zones_info or {}
    short_age: Optional[int] = None
    long_age: Optional[int] = None
    last_assess_age: Optional[int] = None

    for pt in (zi.get("cs_points_used") or []):
        if not isinstance(pt, dict):
            continue
        age_raw = pt.get("age_days")
        if age_raw is None and pt.get("date"):
            try:
                age_raw = (today - date.fromisoformat(str(pt["date"])[:10])).days
            except ValueError:
                age_raw = None
        dur_m = float(pt.get("duration_min") or 0.0)
        if age_raw is None or age_raw < 0:
            continue
        age_i = int(age_raw)
        if 2.0 <= dur_m <= 8.5:
            short_age = age_i if short_age is None else min(short_age, age_i)
        elif 9.5 <= dur_m <= 40.0:
            long_age = age_i if long_age is None else min(long_age, age_i)

    recent_45d_dates = set()
    recent_45d_runs = 0
    cut_45 = today - timedelta(days=45)
    for act in (sanitized_activities or []):
        if act.sport_type not in VALID_RUN_SPORTS:
            continue
        if str(getattr(act, "activity_id", "") or "").startswith("rpe_"):
            continue
        dur_m = float(getattr(act, "duration_min", 0.0) or 0.0)
        if dur_m <= 0.0 or act.activity_date > today:
            continue
        age_i = (today - act.activity_date).days
        if act.activity_date >= cut_45:
            recent_45d_runs += 1
            recent_45d_dates.add(act.activity_date)

        nm = strip_phase_tag(getattr(act, "name", "") or "").lower()
        is_assess_run = any(tok in nm for tok in ("6m mas", "6-min", "6 minute mas", "3.2 km", "3.2k", "2 mi tt", "cs assessment", "mas assessment"))
        if is_assess_run:
            last_assess_age = age_i if last_assess_age is None else min(last_assess_age, age_i)
            if 2.0 <= dur_m <= 45.0:
                if "6m" in nm or "6-min" in nm or "6 minute" in nm or "mas" in nm:
                    short_age = age_i if short_age is None else min(short_age, age_i)
                else:
                    long_age = age_i if long_age is None else min(long_age, age_i)
        elif bool(getattr(act, "is_interval_or_race", False)):
            if 2.5 <= dur_m <= 8.0:
                short_age = age_i if short_age is None else min(short_age, age_i)
            elif 10.0 <= dur_m <= 35.0:
                long_age = age_i if long_age is None else min(long_age, age_i)

    span_days = (max(recent_45d_dates) - min(recent_45d_dates)).days if len(recent_45d_dates) >= 2 else 0
    short_stale = (short_age is None or short_age > stale_days)
    long_stale = (long_age is None or long_age > stale_days)

    from .planner import normalize_phase

    auto_enabled = bool(getattr(cfg, "auto_schedule_assessments", True))
    phase_bucket = normalize_phase(macrocycle_phase)
    ab_races = [r for r in (races or []) if str(getattr(r, "priority", "")).upper() in ("A", "B") and r.race_date >= today]
    days_to_ab = min(((r.race_date - today).days for r in ab_races), default=999)

    blocked_reason: Optional[str] = None
    if not auto_enabled:
        blocked_reason = "Auto-scheduling disabled in Lab settings."
    elif recent_45d_runs < 8 or span_days < 14:
        blocked_reason = f"Building base ({recent_45d_runs}/8 runs over {span_days}/14d)."
    elif float(current_ctl or 0.0) < 25.0:
        blocked_reason = f"CTL {float(current_ctl or 0.0):.1f} < 25.0 base minimum."
    elif int(readiness_sev) != 0:
        blocked_reason = "Requires GREEN readiness."
    elif rtr_active or post_race_active:
        blocked_reason = "Blocked during Return-to-Run / post-race recovery."
    elif phase_bucket in ("TAPER", "RECOVERY"):
        blocked_reason = f"Blocked during {phase_bucket} phase."
    elif days_to_ab <= 14:
        blocked_reason = f"Within 14d of A/B race ({days_to_ab}d out)."
    elif last_assess_age is not None and last_assess_age < cooldown_days:
        blocked_reason = f"Cooldown active ({last_assess_age}d since last test < {cooldown_days}d)."
    elif not short_stale and not long_stale:
        blocked_reason = "Both short (v_m) and long (CS) anchors are fresh."

    due = (blocked_reason is None) and (short_stale or long_stale)
    rec_type = ("ASSESSMENT_6M_MAS" if short_stale else "ASSESSMENT_3K_CS") if due else None

    return {
        "auto_enabled": auto_enabled,
        "due": due,
        "recommended_type": rec_type,
        "short_age_days": short_age,
        "long_age_days": long_age,
        "short_stale": short_stale,
        "long_stale": long_stale,
        "stale_threshold_days": stale_days,
        "cooldown_days": cooldown_days,
        "days_since_last_assessment": last_assess_age,
        "recent_45d_runs": recent_45d_runs,
        "recent_45d_span_days": span_days,
        "blocked_reason": blocked_reason,
    }
