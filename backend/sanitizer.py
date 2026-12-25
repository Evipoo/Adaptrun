from typing import List, Optional, Tuple
from datetime import timedelta
from .models import (
    ActivityIn, SanitizedActivity, WellnessDay,
    VALID_RUN_SPORTS, VALID_STRENGTH_SPORTS, is_indoor_activity, name_has,
)
from .config import EngineConfig
from .weather import compute_wbgt_shade_c, compute_wbgt_pace_penalty_pct, classify_acsm_wbgt_band

PA_HR_HEAT_CONFOUND_WBGT_C = 22.3  # ACSM YELLOW shade-WBGT floor

UPPER_ONLY_KEYWORDS = ("upper", "arm", "arms", "chest", "back", "shoulder", "core", "abs", "mobility", "yoga", "stretch")
LOWER_BODY_KEYWORDS = ("lower", "leg", "legs", "squat", "deadlift", "lunge", "plyo", "calf", "hamstring", "glute", "full body", "heavy", "strength", "kettlebell")

def compute_gap_tss(duration_min: float, gap_sec_km: float, threshold_pace_sec_km: float = 255.0) -> float:
    """Fallback pace-based rTSS when running optical HR is corrupted by cadence lock."""
    if duration_min <= 0 or not gap_sec_km or gap_sec_km <= 0:
        return max(0.0, duration_min * 0.75)
    intensity_factor = min(1.25, max(0.50, threshold_pace_sec_km / gap_sec_km))
    return round((duration_min / 60.0) * (intensity_factor ** 2) * 100.0, 1)


def _compute_non_run_fallback_tss(act: ActivityIn) -> float:
    """Conservative sport-specific duration/RPE fallback TSS for non-run activities missing load."""
    dur = float(act.duration_min or 0.0)
    if dur <= 0.0:
        return 0.0
    sport = str(act.sport_type or "")
    if sport in VALID_STRENGTH_SPORTS:
        base_rate_hr = 35.0
    elif sport in ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide"):
        base_rate_hr = 45.0
    elif sport == "Swim":
        base_rate_hr = 50.0
    elif sport in ("Walk", "Hike"):
        base_rate_hr = 25.0
    else:
        base_rate_hr = 35.0
    rpe_mult = 1.0
    if act.rpe is not None and float(act.rpe) > 0.0:
        rpe_mult = max(0.5, min(1.5, float(act.rpe) / 5.0))
    return round((dur / 60.0) * base_rate_hr * rpe_mult, 1)


def activity_ambient_wbgt_c(act: ActivityIn) -> Optional[float]:
    """Return outdoor ambient WBGT (°C), preferring solar-aware wbgt_c when present; None if indoor/missing."""
    if is_indoor_activity(act):
        return None
    raw_wbgt = getattr(act, "wbgt_c", None)
    if raw_wbgt is not None:
        return float(raw_wbgt)
    if act.temp_c is not None and act.dew_point_c is not None:
        return compute_wbgt_shade_c(float(act.temp_c), float(act.dew_point_c))
    return None

def is_lower_body_strength_session(act: ActivityIn, assume_generic_lower_body: bool = True) -> bool:
    """
    Identifies lower-body or full-body strength sessions that impose running-relevant neuromuscular fatigue.

    Unvalidated musculoskeletal heuristic: relies on `UPPER_ONLY_KEYWORDS` vs `LOWER_BODY_KEYWORDS`
    word-boundary token matching on the activity title, falling back to `duration_min >= 25.0`
    for generic untagged strength sessions only when `assume_generic_lower_body` is True.
    """
    if act.sport_type not in VALID_STRENGTH_SPORTS:
        return False
    name = act.name or ""
    has_lower = name_has(name, *LOWER_BODY_KEYWORDS)
    if name_has(name, *UPPER_ONLY_KEYWORDS) and not has_lower:
        return False
    if has_lower:
        return True
    # Default for generic WeightTraining/Crossfit >= 25 min when enabled
    return bool(assume_generic_lower_body) and act.duration_min >= 25.0

def compute_strength_neuromuscular_load(
    act: ActivityIn,
    assume_generic_lower_body: bool = True,
) -> Tuple[float, bool]:
    """
    Computes neuromuscular load for strength sessions.

    Unvalidated musculoskeletal heuristic: scales `duration_min * 0.75 * rpe_mult * body_mult`
    with `body_mult = 1.25` for lower/full-body strength vs `0.35` for upper/core-only sessions
    and `rpe_mult = clamp(rpe / 6.0, 0.6, 1.6)` (default RPE 6.0).
    Returns (neuromuscular_load, is_lower_body_strength).
    """
    if act.sport_type not in VALID_STRENGTH_SPORTS or act.duration_min <= 0:
        return 0.0, False
    is_lower = is_lower_body_strength_session(act, assume_generic_lower_body=assume_generic_lower_body)
    rpe_val = act.rpe if (act.rpe is not None and act.rpe > 0) else 6.0
    rpe_mult = max(0.6, min(1.6, rpe_val / 6.0))
    body_mult = 1.25 if is_lower else 0.35
    nm_load = round(act.duration_min * 0.75 * rpe_mult * body_mult, 1)
    return nm_load, is_lower

def compute_mechanical_load(
    act: ActivityIn,
    threshold_pace_sec_km: float = 255.0,
    ignore_speed_factor: bool = False,
    assume_generic_lower_body: bool = True,
) -> float:
    """
    Mechanical / Musculoskeletal Load Index (unvalidated musculoskeletal heuristic).
    - Running sports: base distance impact (`4.5 * distance_km`) + downhill eccentric descent
      (`(elevation_loss_m / 100) * 6.5 * grade_mult`) scaled by high-speed intensity factor
      (`1.35` Z5 >=1.03x CS, `1.18` Z4 >=0.95x CS, `1.08` Z3 >=0.88x CS, else `1.0`).
    - Lower-body strength training: contributes `0.50 * neuromuscular_load` to mechanical load.
    - Non-impact cross-training (Ride, Swim): contributes `0.0` mechanical load while still feeding Systemic CTL/ATL.
    """
    if act.sport_type in VALID_STRENGTH_SPORTS:
        nm_load, is_lower = compute_strength_neuromuscular_load(
            act, assume_generic_lower_body=assume_generic_lower_body
        )
        return round(nm_load * 0.50, 1) if is_lower else 0.0

    if act.sport_type not in VALID_RUN_SPORTS or act.distance_km <= 0:
        return 0.0

    base_impact = act.distance_km * 4.5
    descent_m_per_km = (act.elevation_loss_m / act.distance_km) if act.distance_km > 0 else 0.0
    grade_mult = 1.0 + max(0.0, min(0.65, (descent_m_per_km - 15.0) * 0.02))
    descent_stress = (act.elevation_loss_m / 100.0) * 6.5 * grade_mult

    speed_factor = 1.0
    if not ignore_speed_factor:
        pace = act.gap_sec_km or act.avg_pace_sec_km
        if pace and pace > 0:
            ratio = threshold_pace_sec_km / pace
            if ratio >= 1.03:       # Z5 / VO2max / fast reps
                speed_factor = 1.35
            elif ratio >= 0.95:     # Z4 / Threshold
                speed_factor = 1.18
            elif ratio >= 0.88:     # Z3 / Tempo
                speed_factor = 1.08

    return round((base_impact + descent_stress) * speed_factor, 1)

def sanitize_activity(
    act: ActivityIn,
    cfg: EngineConfig,
    threshold_pace_sec_km: float = 255.0,
) -> SanitizedActivity:
    notes: List[str] = []
    cadence_lock = False
    gps_spike = False
    pa_hr_valid = False
    pa_hr_heat_confounded = False

    is_run = act.sport_type in VALID_RUN_SPORTS
    pace = (act.gap_sec_km or act.avg_pace_sec_km) if is_run else None
    wbgt_c = activity_ambient_wbgt_c(act) if is_run else None

    # 1. Optical HR Cadence Lock Detector (climb-aware + heat-adjusted + prefers confirmed_max_hr_bpm)
    elev_per_km = (act.elevation_gain_m / act.distance_km) if act.distance_km > 0 else 0.0
    has_distinct_gap = (
        act.gap_sec_km is not None
        and act.avg_pace_sec_km is not None
        and abs(act.gap_sec_km - act.avg_pace_sec_km) >= 3.0
    )
    steep_unadjusted_climb = (elev_per_km >= 25.0) and not has_distinct_gap

    if is_run and act.avg_hr and pace:
        eff_max_hr = float(getattr(cfg, "confirmed_max_hr_bpm", 0) or 0) or float(cfg.max_hr_default)
        hr_pct = act.avg_hr / eff_max_hr
        heat_pen_pct = compute_wbgt_pace_penalty_pct(wbgt_c) if wbgt_c is not None else 0.0
        is_easy_pace = pace >= (threshold_pace_sec_km * 1.16 * (1.0 + heat_pen_pct / 100.0))  # Heat-adjusted Z1-Z2 pace
        cadence_match = (
            act.avg_cadence is not None
            and act.avg_cadence > 155
            and abs(act.avg_hr - act.avg_cadence) / act.avg_cadence <= 0.035
        )
        if not steep_unadjusted_climb and is_easy_pace and (
            hr_pct >= cfg.cadence_lock_hr_pct or (cadence_match and act.avg_hr > 165)
        ):
            cadence_lock = True
            notes.append(
                f"Optical HR cadence lock suspected (HR {act.avg_hr:.0f} bpm at easy pace {pace:.0f}s/km). "
                "Substituted GAP-based rTSS."
            )

    # 2. GPS Spike Detector (separates isolated max_speed_ms spikes from average-speed corruption)
    max_speed_spike = False
    avg_speed_corrupted = False
    if is_run and act.max_speed_ms and act.max_speed_ms > cfg.max_plausible_speed_ms:
        max_speed_spike = True
        gps_spike = True
        notes.append(f"GPS speed spike detected ({act.max_speed_ms:.2f} m/s > {cfg.max_plausible_speed_ms} m/s). Excluded from CS benchmarks.")
    if is_run and act.duration_min > 5 and act.distance_km > 0:
        implied_speed_ms = (act.distance_km * 1000.0) / (act.duration_min * 60.0)
        if implied_speed_ms > cfg.max_plausible_speed_ms:
            avg_speed_corrupted = True
            gps_spike = True
            notes.append(f"Implausible average speed ({implied_speed_ms:.2f} m/s). Flagged GPS corruption.")

    # 3. Steady-State Pa:Hr Aerobic Decoupling Gate (allows GAP-adjusted undulating road runs up to 25 m/km)
    if is_run and act.pa_hr_decoupling is not None and not cadence_lock:
        elev_per_km_gate = (act.elevation_gain_m / act.distance_km) if act.distance_km > 0 else 999.0
        max_elev_gate = (
            max(cfg.pa_hr_max_elev_gain_per_km, 25.0)
            if (act.sport_type == "Run" and act.gap_sec_km is not None and act.gap_sec_km > 0)
            else cfg.pa_hr_max_elev_gain_per_km
        )
        # Heat confound: outdoor YELLOW+ ambient WBGT drift above the alert threshold reflects acute
        # thermoregulatory cardiac drift, not hidden aerobic fatigue. Stable (<= alert) warm runs stay valid.
        alert = float(cfg.pa_hr_decoupling_alert)
        if wbgt_c is not None and wbgt_c >= PA_HR_HEAT_CONFOUND_WBGT_C and float(act.pa_hr_decoupling) > alert:
            pa_hr_heat_confounded = True

        if (
            act.duration_min >= cfg.pa_hr_min_duration_min
            and not act.is_interval_or_race
            and elev_per_km_gate <= max_elev_gate
            and not pa_hr_heat_confounded
        ):
            pa_hr_valid = True
        else:
            reasons = []
            if act.duration_min < cfg.pa_hr_min_duration_min:
                reasons.append(f"duration {act.duration_min:.0f}m < {cfg.pa_hr_min_duration_min:.0f}m")
            if act.is_interval_or_race:
                reasons.append("interval/race session")
            if elev_per_km_gate > max_elev_gate:
                reasons.append(f"hilly ({elev_per_km_gate:.1f} m/km)")
            if pa_hr_heat_confounded:
                reasons.append(
                    f"heat-confounded: {float(act.pa_hr_decoupling):.1f}% drift > {alert:g}% at ambient WBGT "
                    f"{wbgt_c:.1f}°C {classify_acsm_wbgt_band(wbgt_c)}; excluded from readiness strain"
                )
            notes.append(f"Pa:Hr gated off ({', '.join(reasons)}).")

    # 4. Sanitized Systemic TSS (strictly gates compute_gap_tss on running sports)
    if cadence_lock:
        sanitized_tss = compute_gap_tss(act.duration_min, pace or (threshold_pace_sec_km * 1.25), threshold_pace_sec_km)
    elif act.raw_tss is not None and (act.raw_tss > 0 or act.duration_min <= 0):
        sanitized_tss = round(act.raw_tss, 1)
    elif act.power_load is not None and act.power_load > 0:
        sanitized_tss = round(act.power_load, 1)
    elif act.hr_load is not None and act.hr_load > 0:
        sanitized_tss = round(act.hr_load, 1)
    elif act.pace_load is not None and act.pace_load > 0:
        sanitized_tss = round(act.pace_load, 1)
    elif is_run:
        sanitized_tss = compute_gap_tss(act.duration_min, pace or (threshold_pace_sec_km * 1.2), threshold_pace_sec_km)
    else:
        sanitized_tss = _compute_non_run_fallback_tss(act)

    assume_generic_lower = bool(getattr(cfg, "assume_generic_strength_is_lower_body", True))
    if avg_speed_corrupted:
        mech_load = 0.0
    else:
        mech_load = compute_mechanical_load(
            act,
            threshold_pace_sec_km,
            ignore_speed_factor=max_speed_spike,
            assume_generic_lower_body=assume_generic_lower,
        )
    nm_load, is_lower_str = compute_strength_neuromuscular_load(
        act, assume_generic_lower_body=assume_generic_lower
    )
    if is_run and not avg_speed_corrupted:
        nm_load = mech_load

    return SanitizedActivity(
        **act.model_dump(),
        cadence_lock_flagged=cadence_lock,
        gps_spike_flagged=gps_spike,
        max_speed_spike_flagged=max_speed_spike,
        avg_speed_corrupted_flagged=avg_speed_corrupted,
        pa_hr_valid=pa_hr_valid,
        pa_hr_heat_confounded=pa_hr_heat_confounded,
        sanitized_tss=sanitized_tss,
        mechanical_load=mech_load,
        neuromuscular_load=nm_load,
        is_lower_body_strength=is_lower_str,
        sanitizer_notes=notes,
    )

def detect_data_gaps(wellness: List[WellnessDay], activities: List[SanitizedActivity]) -> List[dict]:
    """
    Flags contiguous missing biometric or activity windows (>=3 days) and distinguishes
    untagged SYNC_GAPs from explicit INJURY / ILLNESS / OFF_SEASON / TRAVEL tags.
    """
    if not wellness:
        return []
    w_by_day = {w.day: w for w in wellness}
    act_dates = {a.activity_date for a in activities}
    all_dates = list(w_by_day.keys()) + list(act_dates)
    min_day = min(all_dates)
    max_day = max(all_dates)
    span_days = (max_day - min_day).days + 1
    gaps = []

    def _flush_gap(gap_type: str, start_d, end_d, min_len: int, action_txt: str) -> None:
        if start_d is None:
            return
        length = (end_d - start_d).days + 1
        if length >= min_len:
            gaps.append({
                "type": gap_type,
                "start_date": start_d.isoformat(),
                "end_date": end_d.isoformat(),
                "days": length,
                "status": "UNTAGGED_SYNC_GAP",
                "action": action_txt,
            })

    bio_action = "Patch via CSV, tag as TRAVEL/ILLNESS, or dismiss as NO_DATA (unavailable)."
    act_action = "Patch via CSV, tag as INJURY/ILLNESS/OFF_SEASON, or dismiss as NO_DATA (unavailable)."

    bio_start = None
    act_start = None
    for offset in range(span_days):
        d = min_day + timedelta(days=offset)
        w = w_by_day.get(d)
        tag = (w.state_tag if w is not None else "NORMAL").strip().upper()
        missing_bio = (w is None) or (w.hrv_rmssd is None and w.rhr is None)
        if missing_bio and tag in ("NORMAL", "SYNC_GAP"):
            if bio_start is None:
                bio_start = d
        else:
            _flush_gap("BIOMETRIC_GAP", bio_start, d - timedelta(days=1), 3, bio_action)
            bio_start = None

        no_act = d not in act_dates
        if no_act and tag in ("NORMAL", "SYNC_GAP"):
            if act_start is None:
                act_start = d
        else:
            _flush_gap("ACTIVITY_GAP", act_start, d - timedelta(days=1), 7, act_action)
            act_start = None

    _flush_gap("BIOMETRIC_GAP", bio_start, max_day, 3, bio_action)
    _flush_gap("ACTIVITY_GAP", act_start, max_day, 7, act_action)
    return gaps
