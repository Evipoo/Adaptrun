from collections import deque
import math
import re
import statistics
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple
from .models import (
    SanitizedActivity,
    WellnessDay,
    PrescriptionRecord,
    RaceGoal,
    VALID_RUN_SPORTS,
    STRICT_EASY_NAME_TOKENS,
    HIGH_INTENSITY_ZONE_KEYS,
    SUBJECTIVE_SCALE_1_4,
    FEEL_SCALE_1_5,
    format_pace,
    is_indoor_activity,
    name_has,
    strip_phase_tag,
)
from .config import (
    EngineConfig,
    RISK_TOLERANCE_PRESETS,
    normalize_next_quality_tss_modifier,
    normalize_risk_tolerance,
)
from .post_race import LONG_RACE_KM, LongRace, gate_active, gate_days, metric_fields
from .injury_risk import evaluate_injury_risk
from .sanitizer import PA_HR_HEAT_CONFOUND_WBGT_C, activity_ambient_wbgt_c
from .selector import classify_run_zones
from .weather import compute_heat_adjustment, compute_wbgt_shade_c

MEDICAL_BREAK_TAGS = {"INJURY", "ILLNESS"}
VERT_RAMP_FLOOR_M = 350.0
VERT_RAMP_MULT = 1.45
LOSS_RAMP_FLOOR_M = 350.0
LOSS_RAMP_MULT = 1.35


def is_vert_ramp_exceeded(metrics_row: dict, floor_m: float = VERT_RAMP_FLOOR_M, mult: float = VERT_RAMP_MULT) -> bool:
    """Transparent 7d vs prior-21d weekly average ascent ramp cap with 350m absolute floor."""
    vert_7d = float(metrics_row.get("vert_7d_m") or 0.0)
    prior_wk = float(metrics_row.get("prior_wk_vert_m") or 0.0)
    return vert_7d > max(floor_m, mult * prior_wk)


def is_loss_ramp_exceeded(metrics_row: dict, floor_m: float = LOSS_RAMP_FLOOR_M, mult: float = LOSS_RAMP_MULT) -> bool:
    """Transparent 7d vs prior-21d weekly average descent ramp cap with 350m absolute floor."""
    loss_7d = float(metrics_row.get("loss_7d_m") or 0.0)
    prior_wk = float(metrics_row.get("prior_wk_loss_m") or 0.0)
    return loss_7d > max(floor_m, mult * prior_wk)
def is_break_disruption(row: dict) -> bool:
    """True when a metrics row belongs to an injury, illness, return-to-run or post-race period."""
    return (
        str(row.get("state_tag") or "").upper() in MEDICAL_BREAK_TAGS
        or bool(row.get("rtr_gate_active"))
        or bool(row.get("post_race_recovery_active"))
    )


def rebound_volume_ref_14d(run_km: Sequence[float], prev_14d_km: float, recent_disruption: bool) -> float:
    """Reference volume for the 2-week ramp check. `run_km` is daily and ends on the day being checked.

    Grants a rebound exemption after a genuine planned cutback/deload, 2-week qualifier mini-taper +
    recovery, or a single non-injury/non-illness missed week (never after a >=2-week layoff,
    medical/post-race recovery break, or a single-week outlier spike). Using the 2nd-highest of the
    prior 3-4 weeks defeats single-week outlier spikes while surviving those short dips.
    """
    n = len(run_km)
    if n < 29:
        return prev_14d_km
    prev_wks: List[float] = []
    for w_back in range(1, 5):
        w_end = n - 7 * w_back
        w_start = max(0, w_end - 7)
        if w_end - w_start >= 4:
            prev_wks.append(sum(run_km[w_start:w_end]) * (7.0 / (w_end - w_start)))
    if len(prev_wks) < 3:
        return prev_14d_km
    cand_ref = sorted(prev_wks)[-2]
    if cand_ref < 15.0 or prev_wks[0] < 0.45 * cand_ref:
        return prev_14d_km
    missed_weeks = sum(1 for wk_km in prev_wks if wk_km < 0.35 * cand_ref)
    if missed_weeks == 0 or (missed_weeks == 1 and len(prev_wks) >= 4 and not recent_disruption):
        return max(prev_14d_km, 2.0 * cand_ref)
    return prev_14d_km


def sim_vol_ramp_2w_ratio(run_km: Sequence[float], recent_disruption: bool) -> float:
    """2-week volume ratio for simulated days, with the same rebound exemption as logged days."""
    prior = run_km[-28:-14] if len(run_km) >= 28 else ()
    prior_km = sum(prior)
    # Cold-start guard: too little prior running to compare against.
    if sum(run_km[-7:]) <= 20.0 or prior_km < 20.0 or sum(1 for x in prior if x > 0.0) < 6:
        return 1.0
    ref = rebound_volume_ref_14d(run_km, prior_km, recent_disruption)
    return round(sum(run_km[-14:]) / max(ref, 1.0), 3)


def sim_load_seed(daily_metrics: Sequence[dict], today: date) -> Tuple[int, float, float]:
    """Yesterday's hard-day streak and spike ratio, plus the 365-day peak week, for seeding a simulation.

    Today's own row is skipped for the first two: before today's run it reads as a rest day.
    The peak is 0.0 when history is too short for a real one.
    """
    yesterday = (today - timedelta(days=1)).isoformat()
    prev = next((m for m in reversed(daily_metrics) if str(m.get("date") or "")[:10] == yesterday), {})
    latest = daily_metrics[-1] if daily_metrics else {}
    peak = float(latest.get("prior_365d_peak_wk_km") or 0.0) if latest.get("chronic_capacity_known", True) else 0.0
    return int(prev.get("consecutive_hard_days") or 0), float(prev.get("single_session_spike_ratio") or 0.0), peak


def advance_sim_peak_week(peak_wk_km: float, run_km: Sequence[float]) -> float:
    """Rolls the prior-peak week forward one day. `run_km` ends the day before the simulated day."""
    if peak_wk_km <= 0.0 or len(run_km) < 35:
        return peak_wk_km
    return max(peak_wk_km, sum(run_km[-35:-28]))


def sim_chronic_capacity_ratio(run_km: Sequence[float], peak_wk_km: float) -> float:
    """28-day mean weekly km against the prior 365-day peak week; neutral when there is no real peak."""
    if peak_wk_km <= 0.0 or len(run_km) < 28:
        return 1.0
    return round((sum(run_km[-28:]) / 4.0) / max(25.0, peak_wk_km), 3)


def _heat_adjust_ef(ef_val: float, temp_c: Optional[float] = None, dew_point_c: Optional[float] = None) -> float:
    """
    Adjusts aerobic Efficiency Factor (EF) upward for heat/humidity slowdown so warm runs stay comparable to cool runs.
    Returns `ef_val` unadjusted when `temp_c` or `dew_point_c` is missing (`None`) rather than imputing defaults.
    """
    if temp_c is None or dew_point_c is None:
        return round(float(ef_val), 3)
    pen_pct = float(compute_heat_adjustment(float(temp_c), float(dew_point_c)).get("pace_penalty_pct") or 0.0)
    return round(float(ef_val) * (1.0 + pen_pct / 100.0), 3)


_fmt_pace = format_pace

def evaluate_workout_compliance(
    prescription: PrescriptionRecord,
    day_activities: List[SanitizedActivity],
    zones_info: Optional[dict] = None,
) -> dict:
    """
    Automated Workout Compliance Loop (v4.4).
    Compares actual completed running activity (duration, time-in-zone, pace, HR, elevation)
    against the day's prescribed workout across all 9 workout archetypes + RACE_EXECUTION.
    """
    run_acts = [a for a in day_activities if a.sport_type in VALID_RUN_SPORTS and a.duration_min > 0]
    wtype = prescription.workout_type.upper()

    # 1. REST prescription compliance
    if wtype == "REST":
        if not run_acts:
            return {
                "date": prescription.day.isoformat(),
                "workout_type": wtype,
                "compliance_score": 100,
                "status": "REST_HONORED",
                "auto_failed_workout": False,
                "reasons": ["Rest day honored."],
            }
        total_run_min = sum(a.duration_min for a in run_acts)
        if total_run_min <= 25.0 and not any(a.is_interval_or_race for a in run_acts):
            return {
                "date": prescription.day.isoformat(),
                "workout_type": wtype,
                "compliance_score": 85,
                "status": "REST_HONORED",
                "auto_failed_workout": False,
                "reasons": [f"Light recovery jog ({total_run_min:.0f}m) within rest tolerance."],
            }
        return {
            "date": prescription.day.isoformat(),
            "workout_type": wtype,
            "compliance_score": 30,
            "status": "REST_IGNORED",
            "auto_failed_workout": True,
            "reasons": [f"Ignored prescribed REST day with {total_run_min:.0f}m running."],
        }

    # 2. Missed workout (no running recorded on a prescribed run / race day)
    if not run_acts:
        return {
            "date": prescription.day.isoformat(),
            "workout_type": wtype,
            "compliance_score": 0,
            "status": "MISSED",
            "auto_failed_workout": True,
            "reasons": [f"No running activity recorded for prescribed {wtype} ({prescription.target_duration_min:.0f}m)."],
        }

    # 3. RACE_EXECUTION: completing any running activity on race day scores 100 and never auto-fails
    if wtype == "RACE_EXECUTION":
        total_dur = sum(a.duration_min for a in run_acts)
        return {
            "date": prescription.day.isoformat(),
            "workout_type": wtype,
            "title": prescription.title,
            "actual_duration_min": round(total_dur, 1),
            "target_duration_min": round(float(prescription.target_duration_min or total_dur), 1),
            "compliance_score": 100,
            "status": "COMPLETED",
            "auto_failed_workout": False,
            "reasons": [f"Race executed ({total_dur:.0f}m logged)."],
        }

    act = max(run_acts, key=lambda a: a.duration_min)
    total_dur = sum(a.duration_min for a in run_acts)
    target_dur = max(15.0, float(prescription.target_duration_min or 45.0))
    dur_ratio = total_dur / target_dur

    score = 100.0
    reasons: List[str] = []
    auto_fail = False

    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    tiz: Dict[str, float] = {}
    for ra in run_acts:
        for zk, zv in (ra.time_in_zones_min or {}).items():
            tiz[zk] = round(tiz.get(zk, 0.0) + float(zv or 0.0), 2)
    tiz_total = sum(tiz.values()) if tiz else 0.0

    # A. Duration completion check
    if dur_ratio < 0.65:
        score -= 45.0
        auto_fail = True
        reasons.append(f"Prematurely cut short ({total_dur:.0f}m vs {target_dur:.0f}m target; {dur_ratio*100:.0f}%).")
    elif dur_ratio < 0.85:
        score -= 18.0
        reasons.append(f"Shortened duration ({total_dur:.0f}m vs {target_dur:.0f}m target).")
    elif dur_ratio > 1.35:
        score -= 15.0
        reasons.append(f"Excessive over-distance ({total_dur:.0f}m vs {target_dur:.0f}m target).")

    # B. Easy / Long Run intensity discipline check
    if wtype in ("EASY_AEROBIC", "MEDIUM_LONG_RUN", "LONG_RUN", "B2B_FATIGUE_RUN", "CALIBRATION_AET_60M"):
        if tiz_total >= 15.0 and not act.cadence_lock_flagged:
            high_z_min = tiz.get("Z4", 0.0) + tiz.get("Z5", 0.0)
            high_pct = high_z_min / tiz_total
            if high_pct > 0.25:
                score -= 35.0
                auto_fail = True
                reasons.append(f"Intensity creep on {wtype}: {high_pct*100:.0f}% of run spent in Z4–Z5.")
            elif high_pct > 0.12:
                score -= 12.0
                reasons.append(f"Moderate drift into Z4–Z5 ({high_pct*100:.0f}%).")
        elif act.avg_hr and not act.cadence_lock_flagged:
            z2_max = prescription.target_hr_max or (z_map["Z2"]["hr_max"] if "Z2" in z_map else 155)
            z3_max = z_map["Z3"]["hr_max"] if "Z3" in z_map else z2_max + 10
            hr_limit = z3_max if wtype == "LONG_RUN" else (z2_max + 5)
            if act.avg_hr > hr_limit + 8:
                score -= 30.0
                auto_fail = True
                reasons.append(f"Excessive HR on {wtype} (avg {act.avg_hr:.0f} bpm vs ceiling {hr_limit:.0f} bpm).")
            elif act.avg_hr > hr_limit:
                score -= 12.0
                reasons.append(f"Elevated HR on {wtype} (avg {act.avg_hr:.0f} bpm > {hr_limit:.0f} bpm).")

    # C. EASY_STRIDES: Z1-Z2 discipline allowing up to 10% Z4-Z5 for strides
    elif wtype == "EASY_STRIDES":
        if tiz_total >= 15.0 and not act.cadence_lock_flagged:
            high_z_min = tiz.get("Z4", 0.0) + tiz.get("Z5", 0.0)
            high_pct = high_z_min / tiz_total
            if high_pct > 0.25:
                score -= 35.0
                auto_fail = True
                reasons.append(f"Excessive intensity on EASY_STRIDES: {high_pct*100:.0f}% in Z4–Z5 (>25%).")
            elif high_pct > 0.10:
                score -= 12.0
                reasons.append(f"Moderate drift above stride allowance ({high_pct*100:.0f}% in Z4–Z5 > 10%).")
        elif act.avg_hr and not act.cadence_lock_flagged:
            z2_max = prescription.target_hr_max or (z_map["Z2"]["hr_max"] if "Z2" in z_map else 155)
            if act.avg_hr > z2_max + 8:
                score -= 30.0
                auto_fail = True
                reasons.append(f"Excessive HR on EASY_STRIDES (avg {act.avg_hr:.0f} bpm > {z2_max + 8:.0f} bpm).")
            elif act.avg_hr > z2_max + 4:
                score -= 10.0
                reasons.append(f"Slightly elevated HR on EASY_STRIDES (avg {act.avg_hr:.0f} bpm).")

    # D. TEMPO_Z3 & RACE_PACE_LONG: check Z3 + Z4 time against target_quality_min
    elif wtype in ("TEMPO_Z3", "RACE_PACE_LONG"):
        expected_q_min = float(prescription.target_quality_min or (20.0 if wtype == "TEMPO_Z3" else 20.0))
        if tiz_total >= 15.0:
            achieved_q = tiz.get("Z3", 0.0) + tiz.get("Z4", 0.0)
            q_ratio = achieved_q / max(5.0, expected_q_min)
            if q_ratio < 0.50:
                score -= 38.0
                auto_fail = True
                reasons.append(f"Missed {wtype} Z3–Z4 volume ({achieved_q:.1f}m vs {expected_q_min:.0f}m prescribed).")
            elif q_ratio < 0.75:
                score -= 16.0
                reasons.append(f"Partial {wtype} Z3–Z4 volume ({achieved_q:.1f}m vs {expected_q_min:.0f}m prescribed).")
        else:
            pace = act.gap_sec_km or act.avg_pace_sec_km
            target_pace = prescription.target_pace_sec_km or (
                z_map["Z3"]["pace_slow_sec"] if "Z3" in z_map and "pace_slow_sec" in z_map["Z3"] else None
            )
            if pace and target_pace and pace > target_pace * 1.38 and dur_ratio >= 0.85:
                score -= 18.0
                reasons.append(f"Pace much slower than {wtype} target ({_fmt_pace(pace)} vs {_fmt_pace(target_pace)}).")
            if act.avg_hr and not act.cadence_lock_flagged and "Z2" in z_map:
                if act.avg_hr < z_map["Z2"]["hr_min"] - 4:
                    score -= 22.0
                    reasons.append(f"Average HR too low for {wtype} ({act.avg_hr:.0f} bpm).")

    # E. HILL_REPS: check Z4 + Z5 time OR elevation gain >= 50m / HR engagement without penalizing slow uphill pace
    elif wtype == "SUSTAINED_CLIMB":
        expected_q_min = float(prescription.target_quality_min or 20.0)
        elev_gain = sum(float(a.elevation_gain_m or 0.0) for a in run_acts)
        if tiz_total >= 15.0:
            achieved_q = tiz.get("Z3", 0.0) + tiz.get("Z4", 0.0)
            if achieved_q < max(6.0, expected_q_min * 0.45) and elev_gain < 100.0:
                score -= 35.0
                auto_fail = True
                reasons.append(f"Low climb stimulus ({achieved_q:.1f}m Z3-Z4 and only {elev_gain:.0f}m vert gain).")
            elif achieved_q < max(8.0, expected_q_min * 0.70) and elev_gain < 100.0:
                score -= 15.0
                reasons.append(f"Partial climb stimulus ({achieved_q:.1f}m Z3-Z4, {elev_gain:.0f}m vert gain).")
        elif elev_gain < 100.0 and act.avg_hr and not act.cadence_lock_flagged and "Z2" in z_map and act.avg_hr < z_map["Z2"]["hr_min"]:
            score -= 22.0
            reasons.append(f"Low climb vert ({elev_gain:.0f}m) and low HR engagement.")

    elif wtype == "DOWNHILL_CONDITIONING":
        elev_loss = sum(float(a.elevation_loss_m or 0.0) for a in run_acts)
        is_treadmill_exec = bool(getattr(prescription, "indoor_treadmill", False)) or any(
            str(a.sport_type or "") == "VirtualRun" for a in run_acts
        )
        if tiz_total >= 15.0 and not act.cadence_lock_flagged:
            high_pct = (tiz.get("Z4", 0.0) + tiz.get("Z5", 0.0)) / tiz_total
            if high_pct > 0.30:
                score -= 25.0
                reasons.append(f"Excessive Z4-Z5 intensity on DOWNHILL_CONDITIONING ({high_pct*100:.0f}%).")
        if elev_loss < 80.0 and not is_treadmill_exec:
            score -= 22.0
            reasons.append(f"Insufficient downhill descent stimulus ({elev_loss:.0f}m loss < 80m).")

    elif wtype == "HILL_REPS":
        expected_q_min = float(prescription.target_quality_min or 8.0)
        elev_gain = sum(float(a.elevation_gain_m or 0.0) for a in run_acts)
        if tiz_total >= 15.0:
            achieved_q = tiz.get("Z4", 0.0) + tiz.get("Z5", 0.0)
            if achieved_q < max(3.0, expected_q_min * 0.45) and elev_gain < 50.0:
                score -= 35.0
                auto_fail = True
                reasons.append(f"Low hill intensity ({achieved_q:.1f}m Z4–Z5 and only {elev_gain:.0f}m vert gain).")
            elif achieved_q < max(4.0, expected_q_min * 0.70) and elev_gain < 50.0:
                score -= 15.0
                reasons.append(f"Partial hill stimulus ({achieved_q:.1f}m Z4–Z5, {elev_gain:.0f}m vert gain).")
        else:
            hr_engaged = (
                act.avg_hr is not None
                and not act.cadence_lock_flagged
                and ("Z3" not in z_map or act.avg_hr >= z_map["Z3"]["hr_min"] - 6)
            )
            if elev_gain < 50.0 and not hr_engaged:
                score -= 25.0
                reasons.append(f"Low vert gain ({elev_gain:.0f}m) and low HR engagement for HILL_REPS.")

    # F. Quality & maximal assessment sessions execution check (no "too hard" penalties on test days)
    elif wtype in ("THRESHOLD", "VO2MAX", "CALIBRATION_LTHR_30M", "ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"):
        is_test_day = wtype in ("CALIBRATION_LTHR_30M", "ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS")
        target_z = "Z4" if wtype in ("THRESHOLD", "CALIBRATION_LTHR_30M") else "Z5"
        default_q = (
            25.0 if wtype == "CALIBRATION_LTHR_30M"
            else (6.0 if wtype == "ASSESSMENT_6M_MAS"
                  else (14.0 if wtype == "ASSESSMENT_3K_CS"
                        else (24.0 if wtype == "THRESHOLD" else 15.0)))
        )
        expected_q_min = float(prescription.target_quality_min or default_q)

        if tiz_total >= 15.0:
            achieved_q_min = (
                tiz.get("Z4", 0.0) + tiz.get("Z5", 0.0)
                if (target_z == "Z4" or wtype in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"))
                else tiz.get("Z5", 0.0)
            )
            q_ratio = achieved_q_min / max(5.0, expected_q_min)
            if q_ratio < 0.50:
                score -= 45.0 if is_test_day else 40.0
                auto_fail = True
                reasons.append(
                    f"Missed {'assessment' if is_test_day else 'quality'} target in {target_z} "
                    f"({achieved_q_min:.1f}m achieved vs {expected_q_min:.0f}m prescribed)."
                )
            elif q_ratio < 0.75:
                score -= 18.0
                reasons.append(
                    f"Partial {target_z} volume ({achieved_q_min:.1f}m vs {expected_q_min:.0f}m prescribed)."
                )
        else:
            pace = act.gap_sec_km or act.avg_pace_sec_km
            target_pace = prescription.target_pace_sec_km or (
                z_map[target_z]["pace_slow_sec"] if target_z in z_map and "pace_slow_sec" in z_map[target_z] else None
            )
            pace_slow_lim = 1.35 if wtype in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS") else 1.38
            if pace and target_pace and pace > target_pace * pace_slow_lim and dur_ratio >= 0.85:
                if wtype in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"):
                    score -= 45.0
                    auto_fail = True
                else:
                    score -= 20.0
                reasons.append(f"Session pace much slower than {target_z} target ({_fmt_pace(pace)} vs {_fmt_pace(target_pace)}).")
            if act.avg_hr and not act.cadence_lock_flagged and "Z3" in z_map:
                if act.avg_hr < z_map["Z3"]["hr_min"] - 5:
                    score -= 25.0
                    reasons.append(f"Average HR too low for {wtype} ({act.avg_hr:.0f} bpm).")

    score_int = max(0, min(100, int(round(score))))
    if score_int < 60:
        auto_fail = True
        status = "FAILED"
    elif score_int < 80:
        status = "PARTIAL"
    else:
        status = "COMPLETED"
        if not reasons:
            reasons.append(f"Executed {wtype} on target ({total_dur:.0f}m / {target_dur:.0f}m).")

    return {
        "date": prescription.day.isoformat(),
        "workout_type": wtype,
        "title": prescription.title,
        "actual_duration_min": round(total_dur, 1),
        "target_duration_min": round(target_dur, 1),
        "compliance_score": score_int,
        "status": status,
        "auto_failed_workout": auto_fail,
        "reasons": reasons,
    }

TRAINING_RUN_EXCLUDE_TOKENS = ("long run", "training", "b2b", "simulation", "prep", "easy", "base")

def compute_daily_metrics(
    wellness: List[WellnessDay],
    activities: List[SanitizedActivity],
    cfg: EngineConfig,
    prescriptions: Optional[List[PrescriptionRecord]] = None,
    zones_info: Optional[dict] = None,
    extend_to_today: bool = False,
    races: Optional[List[RaceGoal]] = None,
    today_ref: Optional[date] = None,
) -> List[dict]:
    """
    Computes daily time-series combining:
    - Multi-Sport Systemic/Metabolic Coggan PMC Load (42d CTL, 7d ATL, pre-workout TSB;
      Hellard 2006 / Busso 2003 note individual Banister time constants are poorly identifiable
      and time-varying; 14d initial seed is a cold-start numerical initialization heuristic)
      plus running-only `run_ctl` and floored ACWR heuristics
    - Mechanical/Neuromuscular Load (running impact + weighted lower-body strength; uncoupled 7d/21d ACWR
      with heuristic mechanical/vertical chronic floors)
    - 2-week rolling volume ramp guard + low-volume floor + Frandsen (2025) single-session long-run spike guard
    - Heavy lower-body strength yesterday flag (protects high-intensity running sessions)
    - Log-transformed HRV (`ln(RMSSD)`) 7d CV% (Flatt & Esco 2015, 2016) & Z-score vs 60d daily SD
      (Plews et al. 2013; Buchheit 2014), plus RHR Z-score vs 60d daily SD
    - Validated Steady-State Aerobic Decoupling (Pa:Hr)
    - Deliberate safety-margin Return-to-Run Gate (7d/14d) & Post-Race Recovery Gate (7d/10d/14d)
    - Automated Workout Compliance scoring & auto-flagged workout failures feeding the Backtester (v2.0)
    """
    if not wellness and not activities:
        return []

    ref_today = today_ref or date.today()
    w_map: Dict[date, WellnessDay] = {w.day: w for w in wellness}
    min_candidates = [w.day for w in wellness] + [a.activity_date for a in activities]
    max_candidates = list(min_candidates)
    if extend_to_today:
        max_candidates.append(ref_today)
    start_d = min(min_candidates)
    end_d = max(max_candidates)
    total_span = (end_d - start_d).days + 1
    all_dates = [start_d + timedelta(days=i) for i in range(total_span)]

    acts_by_day: Dict[date, List[SanitizedActivity]] = {}
    for a in activities:
        acts_by_day.setdefault(a.activity_date, []).append(a)

    rx_by_day: Dict[date, PrescriptionRecord] = {p.day: p for p in (prescriptions or [])}
    race_dates_40k = [r.race_date for r in (races or []) if float(r.distance_km or 0.0) >= 40.0]

    # Coggan PMC EWMA seeding (42d/7d; Hellard 2006 / Busso 2003 note Banister time constants are
    # poorly identifiable and time-varying; 14d initial seed is a cold-start numerical initialization heuristic).
    seed_window = min(14, len(all_dates))
    init_tss_values = [
        sum(a.sanitized_tss for a in acts_by_day.get(d, []))
        for d in all_dates[:seed_window]
    ]
    initial_seed = round(sum(init_tss_values) / seed_window, 2) if seed_window > 0 else 0.0
    ctl = initial_seed
    atl = initial_seed

    init_run_tss_values = [
        sum(a.sanitized_tss for a in acts_by_day.get(d, []) if a.sport_type in VALID_RUN_SPORTS)
        for d in all_dates[:seed_window]
    ]
    run_ctl = round(sum(init_run_tss_values) / seed_window, 2) if seed_window > 0 else 0.0

    alpha_ctl = 1.0 - math.exp(-1.0 / cfg.tau1_fitness)
    alpha_atl = 1.0 - math.exp(-1.0 / cfg.tau2_fatigue)

    rows: List[dict] = []
    mech_history: List[float] = []
    vert_history: List[float] = []
    loss_history: List[float] = []
    run_km_history: List[float] = []
    vol_7d_history: List[float] = []
    active_run_days_prior = 0
    max_run_km_history: List[float] = []
    systemic_tss_history: List[float] = []
    hi_km_history: List[float] = []
    consecutive_hard_days = 0
    prev_spike_ratio = 0.0
    ctl_history: List[float] = []
    last_long_race: Optional[LongRace] = None
    hrv_history: List[Optional[float]] = []
    ln_hrv_history: List[Optional[float]] = []
    rhr_history: List[Optional[float]] = []

    current_break_days = 0
    current_break_type: Optional[str] = None
    rtr_days_remaining = 0
    rtr_total_days = 0
    rtr_break_type: Optional[str] = None
    rtr_start_date: Optional[date] = None
    rtr_clear_d: Optional[date] = None
    if getattr(cfg, "rtr_cleared_date", ""):
        try:
            rtr_clear_d = date.fromisoformat(str(cfg.rtr_cleared_date)[:10])
        except ValueError:
            rtr_clear_d = None

    today_ref = ref_today
    has_any_biometrics = any((w.hrv_rmssd is not None or w.rhr is not None) for w in wellness)

    # Short sync gaps or partial-wellness rows (<= MAX_BRIDGE_GAP_DAYS, no running) sandwiched
    # between two INJURY/ILLNESS rows belong to the same medical break, and trailing unsynced
    # days immediately after an active medical break stay in medical hold instead of prematurely
    # starting Return-to-Run and prescribing a run.
    MAX_BRIDGE_GAP_DAYS = 3
    bridged_tags: Dict[date, str] = {}
    med_days = sorted(
        d for d, wd in w_map.items()
        if (wd.state_tag or "NORMAL").upper() in MEDICAL_BREAK_TAGS
    )
    def _has_run_on(day_d: date) -> bool:
        return any(a.sport_type in VALID_RUN_SPORTS and a.duration_min > 0 for a in acts_by_day.get(day_d, []))

    for left, right in zip(med_days, med_days[1:]):
        gap_len = (right - left).days - 1
        if 0 < gap_len <= MAX_BRIDGE_GAP_DAYS:
            lt = (w_map[left].state_tag or "INJURY").upper()
            mids = [left + timedelta(days=k) for k in range(1, gap_len + 1)]
            can_bridge = True
            for mid in mids:
                if _has_run_on(mid):
                    can_bridge = False
                    break
                if mid in w_map:
                    mw = w_map[mid]
                    mt = (mw.state_tag or "NORMAL").upper()
                    # Only bridge an existing row if it's SYNC_GAP or a partial biometric row
                    is_partial = (mw.hrv_rmssd is None or mw.rhr is None)
                    if not (mt == "SYNC_GAP" or (mt == "NORMAL" and is_partial)):
                        can_bridge = False
                        break
            if can_bridge:
                for mid in mids:
                    bridged_tags[mid] = lt

    # Preserve medical hold on trailing unsynced days (up to MAX_BRIDGE_GAP_DAYS) when the latest
    # recorded wellness day was INJURY/ILLNESS and no running activity has been logged since.
    if med_days and w_map:
        latest_w_day = max(w_map.keys())
        if med_days[-1] == latest_w_day and end_d > latest_w_day:
            trail_tag = (w_map[latest_w_day].state_tag or "INJURY").upper()
            for offset in range(1, min(MAX_BRIDGE_GAP_DAYS, (end_d - latest_w_day).days) + 1):
                td = latest_w_day + timedelta(days=offset)
                if td in w_map or _has_run_on(td):
                    break
                bridged_tags[td] = trail_tag

    strength_done_dates = {
        str(s)[:10] for s in (getattr(cfg, "strength_completed_dates", None) or [])
        if len(str(s)) >= 10
    }
    cardiac_cost_60d_deque: deque = deque()
    _RX_EXPECTED_RPE_MAP = {
        "EASY_AEROBIC": 4.0,
        "EASY_STRIDES": 4.5,
        "CALIBRATION_AET_60M": 4.5,
        "MEDIUM_LONG_RUN": 5.0,
        "LONG_RUN": 6.0,
        "B2B_FATIGUE_RUN": 6.0,
        "DOWNHILL_CONDITIONING": 6.0,
        "TEMPO_Z3": 6.5,
        "SUSTAINED_CLIMB": 6.5,
        "RACE_PACE_LONG": 7.0,
        "THRESHOLD": 7.5,
        "HILL_REPS": 7.5,
        "VO2MAX": 8.5,
        "CALIBRATION_LTHR_30M": 9.0,
        "RACE_EXECUTION": 9.0,
        "ASSESSMENT_6M_MAS": 9.5,
        "ASSESSMENT_3K_CS": 9.5,
    }

    for idx, d in enumerate(all_dates):
        if d in w_map:
            w = w_map[d]
            if d in bridged_tags:
                w = w.model_copy(update={"state_tag": bridged_tags[d]})
        else:
            has_acts_today = bool(acts_by_day.get(d))
            w = WellnessDay(
                day=d,
                hrv_rmssd=None,
                rhr=None,
                sleep_hours=None,
                state_tag=bridged_tags.get(
                    d,
                    "NORMAL" if (has_acts_today or not has_any_biometrics) else "SYNC_GAP",
                ),
            )
        day_acts = acts_by_day.get(d, [])

        systemic_tss = sum(a.sanitized_tss for a in day_acts)
        cross_train_tss = sum(a.sanitized_tss for a in day_acts if a.sport_type not in VALID_RUN_SPORTS)
        run_tss = systemic_tss - cross_train_tss

        mech_load = sum(a.mechanical_load for a in day_acts)
        strength_nm_load = sum(a.neuromuscular_load for a in day_acts if a.is_lower_body_strength)
        run_km = sum(a.distance_km for a in day_acts if a.sport_type in VALID_RUN_SPORTS)
        run_duration_min = sum(float(a.duration_min or 0.0) for a in day_acts if a.sport_type in VALID_RUN_SPORTS)
        elev_gain_m = sum(float(a.elevation_gain_m or 0.0) for a in day_acts if a.sport_type in VALID_RUN_SPORTS)
        elev_loss_m = sum(float(a.elevation_loss_m or 0.0) for a in day_acts if a.sport_type in VALID_RUN_SPORTS)
        ef_vals = []
        heat_adj_ef_vals = []
        for a in day_acts:
            if a.sport_type not in VALID_RUN_SPORTS:
                continue
            raw_ef_i = None
            if a.efficiency_factor is not None and float(a.efficiency_factor) > 0:
                raw_ef_i = float(a.efficiency_factor)
            elif (
                not a.is_interval_or_race
                and not a.cadence_lock_flagged
                and not a.gps_spike_flagged
                and float(a.duration_min or 0.0) >= 25.0
                and a.avg_hr is not None
                and float(a.avg_hr) > 60.0
            ):
                pace_ef = a.gap_sec_km or a.avg_pace_sec_km
                if pace_ef is not None and float(pace_ef) > 0:
                    raw_ef_i = ((1000.0 / float(pace_ef)) * 60.0) / float(a.avg_hr)
            if raw_ef_i is not None and raw_ef_i > 0:
                ef_vals.append(raw_ef_i)
                heat_adj_ef_vals.append(_heat_adjust_ef(raw_ef_i, getattr(a, "temp_c", None), getattr(a, "dew_point_c", None)))
        avg_ef_today = round(statistics.mean(ef_vals), 3) if ef_vals else None
        avg_heat_adj_ef_today = round(statistics.mean(heat_adj_ef_vals), 3) if heat_adj_ef_vals else None

        prev_day_acts = acts_by_day.get(d - timedelta(days=1), [])
        prev_strength_nm = sum(a.neuromuscular_load for a in prev_day_acts if a.is_lower_body_strength)
        prev_day_iso = (d - timedelta(days=1)).isoformat()
        heavy_strength_yesterday = (
            any(
                a.is_lower_body_strength
                and (
                    float(a.duration_min or 0.0) >= 25.0
                    or (a.rpe is not None and float(a.rpe) >= 6.0)
                )
                for a in prev_day_acts
            )
            or (prev_day_iso in strength_done_dates)
        )

        # Coggan PMC convention: TSB (pre-workout freshness) is computed BEFORE applying today's load
        ctl_before = max(ctl, run_ctl)
        tsb = ctl - atl
        ctl = ctl + alpha_ctl * (systemic_tss - ctl)
        atl = atl + alpha_atl * (systemic_tss - atl)
        run_ctl = run_ctl + alpha_ctl * (run_tss - run_ctl)

        today_max_run_km = max(
            (float(a.distance_km or 0.0) for a in day_acts if a.sport_type in VALID_RUN_SPORTS),
            default=0.0,
        )
        ctl_history.append(ctl)
        mech_history.append(mech_load)
        vert_history.append(elev_gain_m)
        loss_history.append(elev_loss_m)
        run_km_history.append(run_km)
        max_run_km_history.append(today_max_run_km)
        hrv_history.append(w.hrv_rmssd)
        ln_hrv_history.append(
            math.log(w.hrv_rmssd)
            if (w.hrv_rmssd is not None and math.isfinite(float(w.hrv_rmssd)) and float(w.hrv_rmssd) > 0)
            else None
        )
        rhr_history.append(w.rhr)

        # 1. Systemic ACWR WITH CHRONIC FLOOR (heuristic floor prevents low-volume false positives)
        eff_chronic_sys = max(ctl, cfg.metabolic_chronic_floor)
        sys_acwr = round(atl / eff_chronic_sys, 2)
        sys_floor_active = ctl < cfg.metabolic_chronic_floor

        # 2. Uncoupled Mechanical ACWR (acute 7d sum / 7.0 vs prior 21d excluding current 7d) for display/charts
        acute_slice = mech_history[max(0, idx - 6): idx + 1]
        mech_acute_7d = sum(acute_slice) / 7.0

        prior_end = max(0, idx - 6)
        prior_start = max(0, idx - 27)
        chronic_slice = mech_history[prior_start:prior_end]
        mech_chronic_uncoupled = (sum(chronic_slice) / len(chronic_slice)) if chronic_slice else 0.0

        eff_chronic_mech = max(mech_chronic_uncoupled, cfg.mechanical_chronic_floor)
        mech_acwr = round(mech_acute_7d / eff_chronic_mech, 2)
        mech_floor_active = mech_chronic_uncoupled < cfg.mechanical_chronic_floor

        # Vertical/eccentric 7d totals & prior-21d weekly averages (plus display-only ACWR ratios)
        vert_floor = float(getattr(cfg, "vert_chronic_floor_m_day", 35.7))
        vert_7d_m = round(sum(vert_history[max(0, idx - 6): idx + 1]), 1)
        loss_7d_m = round(sum(loss_history[max(0, idx - 6): idx + 1]), 1)
        vert_acute_daily = vert_7d_m / 7.0
        vert_chronic_slice = vert_history[prior_start:prior_end]
        vert_chronic_daily = (sum(vert_chronic_slice) / len(vert_chronic_slice)) if vert_chronic_slice else 0.0
        prior_wk_vert_m = round(vert_chronic_daily * 7.0, 1)
        vert_acwr = round(vert_acute_daily / max(vert_chronic_daily, vert_floor), 2)
        loss_acute_daily = loss_7d_m / 7.0
        loss_chronic_slice = loss_history[prior_start:prior_end]
        loss_chronic_daily = (sum(loss_chronic_slice) / len(loss_chronic_slice)) if loss_chronic_slice else 0.0
        prior_wk_loss_m = round(loss_chronic_daily * 7.0, 1)
        loss_acwr = round(loss_acute_daily / max(loss_chronic_daily, vert_floor), 2)

        # 3. Absolute Ramp Caps (2-week rolling volume ramp + low-volume floor + Frandsen 2025 single-session spike guard)
        ctl_7d_ago = ctl_history[idx - 7] if idx >= 7 else ctl_history[0]
        ctl_ramp_7d = round(ctl - ctl_7d_ago, 2)

        vol_this_7d = sum(run_km_history[max(0, idx - 6): idx + 1])
        vol_this_28d = sum(run_km_history[max(0, idx - 27): idx + 1])
        raw_prior_365d_peak = max(vol_7d_history[max(0, idx - 393): max(0, idx - 28)], default=0.0)
        chronic_capacity_known = idx >= 35 and active_run_days_prior >= 28 and raw_prior_365d_peak > 0.0
        if chronic_capacity_known:
            prior_365d_peak_wk_km = round(max(25.0, float(raw_prior_365d_peak)), 1)
            chronic_capacity_ratio = round((vol_this_28d / 4.0) / prior_365d_peak_wk_km, 3)
        else:
            prior_365d_peak_wk_km = round(max(25.0, vol_this_28d / 4.0), 1)
            chronic_capacity_ratio = 1.0
        vol_7d_history.append(vol_this_7d)
        if run_km > 0.0:
            active_run_days_prior += 1
        vol_prev_7d = sum(run_km_history[max(0, idx - 13): max(0, idx - 6)]) if idx >= 7 else vol_this_7d
        vol_this_14d = sum(run_km_history[max(0, idx - 13): idx + 1])
        if idx >= 27:
            vol_prev_14d = sum(run_km_history[idx - 27: idx - 13])
        elif idx >= 14:
            prev_slice = run_km_history[0: idx - 13]
            vol_prev_14d = (sum(prev_slice) * (14.0 / len(prev_slice))) if prev_slice else vol_this_14d
        else:
            vol_prev_14d = vol_this_14d

        recent_disruption = (
            (w.state_tag or "NORMAL").upper() in MEDICAL_BREAK_TAGS
            or gate_active(last_long_race, d)
            or any(is_break_disruption(r) for r in rows[max(0, idx - 27):idx])
        )
        vol_ref_14d = rebound_volume_ref_14d(run_km_history[: idx + 1], vol_prev_14d, recent_disruption)
        low_vol_floor = float(getattr(cfg, "vol_ramp_low_vol_floor_km", 20.0))
        ramp_2w_pct = float(getattr(cfg, "vol_ramp_2w_pct", 0.25))
        allowed_14d = max(vol_ref_14d * (1.0 + ramp_2w_pct), vol_ref_14d + 2.0 * cfg.min_volume_ramp_km)
        vol_ramp_exceeded = (idx >= 14) and (vol_this_7d > low_vol_floor) and (vol_this_14d > allowed_14d)

        # Single-session long-run spike guard (Frandsen et al. 2025): ratio > 1+spike_pct AND delta >= 2.0 km
        prior_30d_max_run_km = max(max_run_km_history[max(0, idx - 30): idx], default=0.0)
        spike_pct = float(getattr(cfg, "single_session_spike_pct", 0.15))
        spike_delta_km = today_max_run_km - prior_30d_max_run_km
        raw_spike_ratio = (today_max_run_km / prior_30d_max_run_km) if prior_30d_max_run_km > 0.0 else 0.0
        long_run_spike_exceeded = (
            (prior_30d_max_run_km > 0.0)
            and (raw_spike_ratio > (1.0 + spike_pct))
            and (spike_delta_km >= 2.0)
        )
        long_run_spike_recent = long_run_spike_exceeded or (idx > 0 and bool(rows[-1].get("long_run_spike_exceeded", False)))

        # Continuous Overload Risk Index features
        if prior_30d_max_run_km > 0.0 and spike_delta_km >= 2.0:
            single_session_spike_ratio = round(raw_spike_ratio, 3)
        elif today_max_run_km > 0.0:
            single_session_spike_ratio = 1.0
        else:
            single_session_spike_ratio = 0.0
        recent_spike_ratio = round(max(single_session_spike_ratio, prev_spike_ratio), 3)
        prev_spike_ratio = single_session_spike_ratio

        systemic_tss_history.append(systemic_tss)
        loads_7d_raw = systemic_tss_history[max(0, idx - 6): idx + 1]
        if idx >= 6 and sum(1 for x in loads_7d_raw if x > 0.0) >= 3:
            loads_7d = loads_7d_raw
            mean_7d_tss = statistics.mean(loads_7d)
            sd_floor = max(10.0, 0.15 * mean_7d_tss)
            foster_monotony_7d = round(
                min(10.0, mean_7d_tss / max(statistics.stdev(loads_7d), sd_floor)),
                2,
            )
        else:
            loads_7d = [0.0] * (7 - len(loads_7d_raw)) + loads_7d_raw
            foster_monotony_7d = 0.0
        foster_strain_7d = round(sum(loads_7d) * foster_monotony_7d, 1)

        hi_km_today = 0.0
        has_interval_run = False
        for a in day_acts:
            if a.sport_type not in VALID_RUN_SPORTS:
                continue
            if a.is_interval_or_race:
                has_interval_run = True
            low_m, mod_m, high_m = classify_run_zones(a, zones_info=zones_info)
            tot_m = low_m + mod_m + high_m
            hi_frac = max(0.0, min(1.0, high_m / tot_m)) if tot_m > 0.0 else 0.0
            hi_km_today += float(a.distance_km or 0.0) * hi_frac
        hi_km_history.append(hi_km_today)
        high_intensity_km_7d = round(sum(hi_km_history[max(0, idx - 6): idx + 1]), 2)
        high_intensity_share_7d = (
            round(max(0.0, min(1.0, high_intensity_km_7d / max(vol_this_7d, 1.0))), 3)
            if vol_this_7d >= 5.0
            else 0.0
        )

        is_hard_day_today = (
            hi_km_today >= 2.0
            or has_interval_run
            or run_tss >= max(75.0, 1.35 * ctl_before)
            or today_max_run_km >= max(16.0, 0.28 * max(vol_this_7d, 20.0))
        )
        consecutive_hard_days = (consecutive_hard_days + 1) if is_hard_day_today else 0
        prior_14d_slice = run_km_history[idx - 27: idx - 13] if idx >= 27 else run_km_history[0: max(0, idx - 13)]
        prior_14d_active_days = sum(1 for x in prior_14d_slice if x > 0.0)
        vol_ramp_2w_ratio = (
            round(vol_this_14d / max(vol_ref_14d, 1.0), 3)
            if (idx >= 27 and vol_this_7d > low_vol_floor and vol_prev_14d >= low_vol_floor and prior_14d_active_days >= 6)
            else 1.0
        )

        _sleep_flagged = w.sleep_hours is not None and float(w.sleep_hours) < float(cfg.sleep_downgrade_hours)
        _subj_vals: List[float] = []
        for _sv in (w.soreness, w.fatigue, w.mood):
            if _sv is not None and int(_sv) in SUBJECTIVE_SCALE_1_4:
                _subj_vals.append(SUBJECTIVE_SCALE_1_4[int(_sv)])
        if w.feel is not None and int(w.feel) in FEEL_SCALE_1_5:
            _subj_vals.append(FEEL_SCALE_1_5[int(w.feel)])
        if w.sleep_quality is not None and not _sleep_flagged and int(w.sleep_quality) in SUBJECTIVE_SCALE_1_4:
            _subj_vals.append(SUBJECTIVE_SCALE_1_4[int(w.sleep_quality)])
        subjective_distress_score = round(max(_subj_vals), 3) if _subj_vals else 0.0

        # 4. Log-transformed HRV (ln(RMSSD)) CV% & uncoupled 60d daily-SD Z-score ([idx-66:idx-6])
        hrv_7 = [x for x in hrv_history[max(0, idx - 6): idx + 1] if x is not None]
        mean7_hrv = statistics.mean(hrv_7) if len(hrv_7) >= 3 else None

        ln_hrv_7 = [x for x in ln_hrv_history[max(0, idx - 6): idx + 1] if x is not None]
        ln_hrv_base_end = max(0, idx - 6)
        ln_hrv_base_start = max(0, idx - 66)
        ln_hrv_60 = [x for x in ln_hrv_history[ln_hrv_base_start:ln_hrv_base_end] if x is not None]
        hrv_z = 0.0
        hrv_cv = 0.0
        if len(ln_hrv_7) < 3:
            hrv_status = "INSUFFICIENT_7D"
        elif len(ln_hrv_60) < 14:
            hrv_status = "INSUFFICIENT_BASELINE"
        else:
            hrv_status = "OK"
            mean7_ln = statistics.mean(ln_hrv_7)
            hrv_cv = round((statistics.stdev(ln_hrv_7) / mean7_ln) * 100.0, 2) if mean7_ln > 0 else 0.0
            baseline_mean_ln = statistics.mean(ln_hrv_60)
            baseline_sd_ln = max(statistics.stdev(ln_hrv_60), 0.05)  # 60d daily SD (Plews et al. 2013; Buchheit 2014)
            hrv_z = round((mean7_ln - baseline_mean_ln) / baseline_sd_ln, 2)

        rhr_7 = [x for x in rhr_history[max(0, idx - 6): idx + 1] if x is not None]
        rhr_base_end = max(0, idx - 6)
        rhr_base_start = max(0, idx - 66)
        rhr_60 = [x for x in rhr_history[rhr_base_start:rhr_base_end] if x is not None]
        rhr_z = 0.0
        if len(rhr_7) < 3:
            rhr_status = "INSUFFICIENT_7D"
        elif len(rhr_60) < 14:
            rhr_status = "INSUFFICIENT_BASELINE"
        else:
            rhr_status = "OK"
            mean7_rhr = statistics.mean(rhr_7)
            base_rhr_mean = statistics.mean(rhr_60)
            base_rhr_sd = max(statistics.stdev(rhr_60), 1.0)
            rhr_z = round((mean7_rhr - base_rhr_mean) / base_rhr_sd, 2)

        # 5. Progressive Return-to-Run Gate Tracking (deliberate conservative safety margin after medical breaks)
        tag_upper = w.state_tag.upper()
        rtr_gate_active = False
        rtr_day = 0
        rtr_volume_cap_pct = 1.0

        if tag_upper in MEDICAL_BREAK_TAGS:
            current_break_days += 1
            current_break_type = tag_upper
            rtr_days_remaining = 0
            rtr_total_days = 0
            rtr_break_type = None
            rtr_start_date = None
        else:
            if current_break_days > 0:
                rtr_total_days = 14 if current_break_days >= 7 else 7
                rtr_days_remaining = rtr_total_days
                rtr_break_type = current_break_type
                rtr_start_date = d
                current_break_days = 0
                current_break_type = None

            if (
                rtr_days_remaining > 0
                and rtr_clear_d is not None
                and rtr_start_date is not None
                and rtr_start_date <= rtr_clear_d <= d
            ):
                rtr_days_remaining = 0
                rtr_total_days = 0
                rtr_break_type = None
                rtr_start_date = None

            if rtr_days_remaining > 0:
                rtr_gate_active = True
                rtr_day = (rtr_total_days - rtr_days_remaining) + 1
                midpoint = rtr_total_days / 2.0
                rtr_volume_cap_pct = 0.50 if rtr_day <= midpoint else 0.75
                rtr_days_remaining -= 1

        # 5b. Verified Post-Marathon / Post-Ultra Recovery Gate
        # Deliberate conservative musculoskeletal safety margin (7d/10d/14d progressive cap after >=40k/50k/66k race).
        post_race_fields = metric_fields(last_long_race, d)

        is_rx_race_day = (d in rx_by_day and rx_by_day[d].workout_type.upper() == "RACE_EXECUTION")
        is_goal_race_day = any(abs((d - rd).days) <= 1 for rd in race_dates_40k)
        max_race_km = max(
            (
                a.distance_km for a in day_acts
                if a.sport_type in VALID_RUN_SPORTS
                and a.distance_km >= 40.0
                and (
                    is_rx_race_day
                    or is_goal_race_day
                    or (
                        bool(a.is_interval_or_race)
                        and not name_has(a.name, *TRAINING_RUN_EXCLUDE_TOKENS)
                    )
                )
            ),
            default=0.0,
        )
        if max_race_km >= LONG_RACE_KM:
            last_long_race = LongRace(d, gate_days(max_race_km))

        # 6. Validated Steady-State Pa:Hr
        valid_pahr = [a.pa_hr_decoupling for a in day_acts if a.pa_hr_valid and a.pa_hr_decoupling is not None]
        pa_hr_today = round(max(valid_pahr), 2) if valid_pahr else None

        # 7. Automated Workout Compliance Evaluation (v2.0)
        compliance_eval = None
        auto_failed_workout = False
        has_run_today = any(
            a.sport_type in VALID_RUN_SPORTS
            and float(a.duration_min or 0.0) > 0.0
            and not str(a.activity_id or "").startswith("rpe_")
            for a in day_acts
        )
        if d in rx_by_day and (has_run_today or d < today_ref):
            compliance_eval = evaluate_workout_compliance(rx_by_day[d], day_acts, zones_info=zones_info)
            auto_failed_workout = bool(compliance_eval["auto_failed_workout"])

        # Ground-truth negative outcome markers (used by backtester)
        rx_inferred_rpe = _RX_EXPECTED_RPE_MAP.get(rx_by_day[d].workout_type.upper()) if d in rx_by_day else None
        rpe_excess = False
        for a in day_acts:
            if a.rpe is None:
                continue
            exp_r = a.expected_rpe if a.expected_rpe is not None else rx_inferred_rpe
            if exp_r is not None and (float(a.rpe) - float(exp_r)) >= 2.0:
                rpe_excess = True
                break
        failed_workout = any(a.failed_workout for a in day_acts) or auto_failed_workout
        injury_event = any(a.injury_flag for a in day_acts) or (tag_upper == "INJURY")

        # Internal/External Cardiac Cost Drift (hr_load / pace_load >= cc_ratio_thresh * 60d median on >=10 baseline runs).
        # Directly gated on outdoor ambient (solar-aware) WBGT >= 22.3°C for BOTH today and baseline,
        # covering short (<45m) and streamless runs as well as heat-confounded Pa:Hr runs.
        cc_ratio_thresh = float(getattr(cfg, "cardiac_cost_drift_ratio", 1.22))
        cutoff_cc = d - timedelta(days=60)
        while cardiac_cost_60d_deque and cardiac_cost_60d_deque[0][0] < cutoff_cc:
            cardiac_cost_60d_deque.popleft()
        today_cc_ratios = []
        for a in day_acts:
            act_wbgt = activity_ambient_wbgt_c(a)
            heat_conf = (act_wbgt is not None and act_wbgt >= PA_HR_HEAT_CONFOUND_WBGT_C)
            if (
                a.sport_type in VALID_RUN_SPORTS
                and not a.cadence_lock_flagged
                and not a.pa_hr_heat_confounded
                and not heat_conf
                and a.hr_load is not None
                and a.pace_load is not None
                and float(a.hr_load) > 5.0
                and float(a.pace_load) > 5.0
            ):
                today_cc_ratios.append(float(a.hr_load) / float(a.pace_load))
        cardiac_cost_elevated = False
        cardiac_cost_ratio = None
        if today_cc_ratios and pa_hr_today is None and len(cardiac_cost_60d_deque) >= 10:
            base_cc_med = statistics.median(val for _, val in cardiac_cost_60d_deque)
            if base_cc_med > 0:
                rel_ratio = max(today_cc_ratios) / base_cc_med
                cardiac_cost_ratio = round(rel_ratio, 3)
                if rel_ratio >= cc_ratio_thresh:
                    cardiac_cost_elevated = True
        for r_val in today_cc_ratios:
            cardiac_cost_60d_deque.append((d, r_val))

        rows.append({
            "date": d.isoformat(),
            "state_tag": tag_upper,
            "cardiac_cost_elevated": cardiac_cost_elevated,
            "cardiac_cost_ratio": cardiac_cost_ratio,
            "systemic_tss": round(systemic_tss, 1),
            "run_tss": round(run_tss, 1),
            "cross_train_tss": round(cross_train_tss, 1),
            "mechanical_load": round(mech_load, 1),
            "strength_neuromuscular_load": round(strength_nm_load, 1),
            "heavy_strength_yesterday": heavy_strength_yesterday,
            "prev_strength_nm_load": round(prev_strength_nm, 1),
            "run_km": round(run_km, 2),
            "run_duration_min": round(run_duration_min, 1),
            "elevation_gain_m": round(elev_gain_m, 1),
            "elevation_loss_m": round(elev_loss_m, 1),
            "vert_7d_m": vert_7d_m,
            "loss_7d_m": loss_7d_m,
            "prior_wk_vert_m": prior_wk_vert_m,
            "prior_wk_loss_m": prior_wk_loss_m,
            "vert_acwr": vert_acwr,
            "loss_acwr": loss_acwr,
            "efficiency_factor": avg_ef_today,
            "heat_adj_efficiency_factor": avg_heat_adj_ef_today,
            **post_race_fields,
            "last_long_race_date": last_long_race.day.isoformat() if last_long_race else None,
            "last_long_race_gate_days": last_long_race.total_days if last_long_race else 0,
            "vol_7d_km": round(vol_this_7d, 1),
            "vol_14d_km": round(vol_this_14d, 1),
            "vol_28d_km": round(vol_this_28d, 2),
            "prior_365d_peak_wk_km": prior_365d_peak_wk_km,
            "chronic_capacity_ratio": chronic_capacity_ratio,
            "chronic_capacity_known": chronic_capacity_known,
            "prior_30d_max_run_km": round(prior_30d_max_run_km, 2),
            "today_max_run_km": round(today_max_run_km, 2),
            "long_run_spike_exceeded": long_run_spike_exceeded,
            "long_run_spike_recent": long_run_spike_recent,
            "single_session_spike_ratio": single_session_spike_ratio,
            "recent_spike_ratio": recent_spike_ratio,
            "foster_monotony_7d": foster_monotony_7d,
            "foster_strain_7d": foster_strain_7d,
            "high_intensity_km_7d": high_intensity_km_7d,
            "high_intensity_share_7d": high_intensity_share_7d,
            "consecutive_hard_days": consecutive_hard_days,
            "vol_ramp_2w_ratio": vol_ramp_2w_ratio,
            "subjective_distress_score": subjective_distress_score,
            "ctl": round(ctl, 1),
            "run_ctl": round(run_ctl, 1),
            "atl": round(atl, 1),
            "tsb": round(tsb, 1),
            "ewma_seed_tss": initial_seed,
            "sys_acwr": sys_acwr,
            "sys_floor_active": sys_floor_active,
            "mech_acwr": mech_acwr,
            "mech_acute_7d": round(mech_acute_7d, 1),
            "mech_chronic_uncoupled": round(mech_chronic_uncoupled, 1),
            "mech_floor_active": mech_floor_active,
            "ctl_ramp_7d": ctl_ramp_7d,
            "vol_ramp_exceeded": vol_ramp_exceeded,
            "hrv_rmssd": w.hrv_rmssd,
            "hrv_7d_mean": round(mean7_hrv, 1) if mean7_hrv is not None else None,
            "rhr": w.rhr,
            "sleep_hours": w.sleep_hours,
            "feel": w.feel,
            "soreness": w.soreness,
            "fatigue": w.fatigue,
            "mood": w.mood,
            "sleep_quality": w.sleep_quality,
            "hrv_z": hrv_z,
            "hrv_cv": hrv_cv,
            "hrv_status": hrv_status,
            "hrv_baseline_n": len(ln_hrv_60),
            "hrv_7d_n": len(ln_hrv_7),
            "rhr_z": rhr_z,
            "rhr_status": rhr_status,
            "rhr_baseline_n": len(rhr_60),
            "rhr_7d_n": len(rhr_7),
            "pa_hr_valid_pct": pa_hr_today,
            "rtr_gate_active": rtr_gate_active,
            "rtr_day": rtr_day,
            "rtr_total_days": rtr_total_days if rtr_gate_active else 0,
            "rtr_volume_cap_pct": rtr_volume_cap_pct,
            "rtr_break_type": rtr_break_type if rtr_gate_active else None,
            "compliance_score": compliance_eval["compliance_score"] if compliance_eval else None,
            "compliance_status": compliance_eval["status"] if compliance_eval else None,
            "compliance_reasons": compliance_eval["reasons"] if compliance_eval else [],
            "auto_failed_workout": auto_failed_workout,
            "cadence_lock_count": sum(1 for a in day_acts if a.cadence_lock_flagged),
            "gps_spike_count": sum(1 for a in day_acts if a.gps_spike_flagged),
            "negative_outcome": bool(rpe_excess or failed_workout or injury_event),
            "outcome_reasons": [
                r for r, flag in [
                    ("RPE_EXCESS", rpe_excess),
                    ("FAILED_WORKOUT", any(a.failed_workout for a in day_acts)),
                    ("AUTO_COMPLIANCE_FAIL", auto_failed_workout),
                    ("INJURY", injury_event),
                ] if flag
            ],
        })
        risk_eval = evaluate_injury_risk(rows[-1], rows[-3:], cfg)
        rows[-1]["injury_risk_pct"] = risk_eval["risk_pct"]
        rows[-1]["injury_risk_band"] = risk_eval["band"]

    return rows

def fit_critical_speed_model(
    activities: List[SanitizedActivity],
    reference_date: Optional[date] = None,
    max_lookback_days: int = 365,
    pace_curve_points: Optional[List[dict]] = None,
    activity_streams: Optional[Dict[str, dict]] = None,
) -> dict:
    """
    2-Parameter Hyperbolic Critical Speed (CS & D') model:
        D(t) = CS * t + D'
    Cascades across 90d -> 180d -> 365d pools (preferring GAP stream efforts across
    180..1800s when `activity_streams` is supplied, else pace curves + whole runs
    across 7 bands up to 30m):
      - Upper Pareto speed frontier -> upper concave hull in `(t_sec, dist_m)`
      - Distance-Time OLS `d(t) = CS * t + D'` with `SE(CS) <= 3%`
        (reporting `d_prime_reliable` separately when `SE(D') <= 15%`)
      - Recency decay beyond 90d: `0.0003/d` floored at `0.88`
      - Sparse long-effort fallback: `v(t) - 180/t` for `t >= 720s` (else `0.96 * v(t)`)
    """
    default_cs_pace = 255.0
    default_cs_ms = round(1000.0 / default_cs_pace, 3)

    def _is_cs_unreliable_gps(a) -> bool:
        if getattr(a, "avg_speed_corrupted_flagged", False):
            return True
        if getattr(a, "gps_spike_flagged", False) and not getattr(a, "max_speed_spike_flagged", False):
            return True
        return False

    valid_runs = [
        a for a in activities
        if a.sport_type in VALID_RUN_SPORTS
        and not _is_cs_unreliable_gps(a)
        and a.duration_min >= 2.5
        and ((a.gap_sec_km and a.gap_sec_km > 0) or (a.avg_pace_sec_km and a.avg_pace_sec_km > 0) or a.distance_km > 0.2)
    ]
    if not valid_runs and not pace_curve_points:
        return {
            "cs_speed_ms": default_cs_ms,
            "cs_pace_sec_km": default_cs_pace,
            "cs_pace_fmt": _fmt_pace(default_cs_pace),
            "d_prime_m": 180.0,
            "d_prime_reliable": False,
            "se_passed": False,
            "cs_model": "DEFAULT_FALLBACK",
            "cs_points_used": [],
        }

    ref_date = reference_date or (max(a.activity_date for a in valid_runs) if valid_runs else date.today())
    cutoff = ref_date - timedelta(days=max_lookback_days)
    recent_runs = [a for a in valid_runs if a.activity_date >= cutoff]
    if not recent_runs:
        recent_runs = valid_runs

    NARROW_BANDS = [
        (2.5, 4.0, "short"),
        (4.0, 6.5, "short"),
        (6.5, 10.0, "medium"),
        (10.0, 14.0, "medium"),
        (14.0, 17.0, "long"),
        (17.0, 20.0, "long"),
        (20.0, 30.0, "long"),
    ]
    STREAM_DURS_SEC = (180, 240, 360, 480, 600, 720, 900, 1080, 1200, 1500, 1800)
    D_PRIME_MIN_M = 30.0
    D_PRIME_MAX_M = 320.0

    def _band_info(dur_min: float) -> Optional[tuple]:
        for b_idx, (lo, hi, bname) in enumerate(NARROW_BANDS):
            if b_idx < len(NARROW_BANDS) - 1:
                if lo <= dur_min < hi:
                    return b_idx, bname
            else:
                if lo <= dur_min <= hi:
                    return b_idx, bname
        return None

    def _make_pt(
        act_id: str,
        dt_str: Optional[str],
        age_days: Optional[int],
        dur_min: float,
        t_sec: float,
        raw_speed_ms: float,
        decay_factor: float = 1.0,
        staleness_age_days: Optional[int] = None,
    ) -> Optional[dict]:
        b_info = _band_info(dur_min)
        if b_info is None:
            return None
        b_idx, bname = b_info
        eff_stale_age = staleness_age_days if staleness_age_days is not None else age_days
        age_decay = 1.0 if (eff_stale_age is None or eff_stale_age <= 90) else max(0.88, 1.0 - 0.0003 * (eff_stale_age - 90))
        eff_speed_ms = raw_speed_ms * decay_factor
        return {
            "activity_id": act_id,
            "date": dt_str,
            "age_days": age_days,
            "_staleness_age_days": eff_stale_age,
            "duration_min": round(dur_min, 1),
            "t_sec": t_sec,
            "raw_speed_ms": raw_speed_ms,
            "age_decay": round(age_decay, 3),
            "eff_speed_ms": round(eff_speed_ms, 3),
            "eff_dist_m": eff_speed_ms * t_sec,
            "decay_factor": round(decay_factor, 3),
            "eff_pace_fmt": _fmt_pace(1000.0 / eff_speed_ms),
            "bucket": bname,
            "_band_idx": b_idx,
        }

    pool_90_pts: List[dict] = []
    pool_180_pts: List[dict] = []
    pool_365_pts: List[dict] = []
    stream_90_pts: List[dict] = []
    stream_180_pts: List[dict] = []
    stream_365_pts: List[dict] = []

    if activity_streams:
        from .hr_zones import extract_stream_gap_efforts
        for a in activities:
            if a.sport_type not in VALID_RUN_SPORTS or getattr(a, "avg_speed_corrupted_flagged", False):
                continue
            age_days = (ref_date - a.activity_date).days
            if age_days < 0 or age_days > max_lookback_days:
                continue
            st = activity_streams.get(str(a.activity_id))
            if not st:
                continue
            eff_map = extract_stream_gap_efforts(st, STREAM_DURS_SEC)
            dt_iso = a.activity_date.isoformat()
            for dur_s, spd_ms in eff_map.items():
                pt_s = _make_pt(str(a.activity_id), dt_iso, age_days, dur_s / 60.0, float(dur_s), spd_ms, 1.0)
                if pt_s is not None:
                    stream_365_pts.append(pt_s)
                    if age_days <= 180:
                        stream_180_pts.append(dict(pt_s))
                    if age_days <= 90:
                        stream_90_pts.append(dict(pt_s))

    for a in recent_runs:
        t_sec = a.duration_min * 60.0
        pace = a.gap_sec_km or a.avg_pace_sec_km
        if pace and pace > 0:
            raw_speed_ms = 1000.0 / pace
        else:
            raw_speed_ms = (a.distance_km * 1000.0) / t_sec

        age_days = max(0, (ref_date - a.activity_date).days)
        dt_iso = a.activity_date.isoformat()

        pt_365 = _make_pt(a.activity_id, dt_iso, age_days, a.duration_min, t_sec, raw_speed_ms, 1.0)
        if pt_365 is not None:
            pool_365_pts.append(pt_365)
            if age_days <= 180:
                pool_180_pts.append(dict(pt_365))
            if age_days <= 90:
                pool_90_pts.append(dict(pt_365))

        for eff in (getattr(a, "best_efforts", None) or []):
            try:
                e_t_sec = float(eff.get("duration_sec", 0.0))
                e_dist_m = float(eff.get("distance_m", 0.0))
            except (TypeError, ValueError, AttributeError):
                continue
            if e_t_sec < 150.0 or e_t_sec > 2100.0 or e_dist_m < 200.0:
                continue
            e_raw_speed = e_dist_m / e_t_sec
            if not (1.8 <= e_raw_speed <= 7.5):
                continue
            e_dur_min = e_t_sec / 60.0
            e_pt_365 = _make_pt(a.activity_id, dt_iso, age_days, e_dur_min, e_t_sec, e_raw_speed, 1.0)
            if e_pt_365 is not None:
                pool_365_pts.append(e_pt_365)
                if age_days <= 180:
                    pool_180_pts.append(dict(e_pt_365))
                if age_days <= 90:
                    pool_90_pts.append(dict(e_pt_365))

    act_date_by_id = {str(a.activity_id): a.activity_date for a in valid_runs}

    for pc in (pace_curve_points or []):
        try:
            p_t_sec = float(pc.get("duration_sec", 0.0))
            p_dist_m = float(pc.get("distance_m", 0.0))
            p_win = int(pc.get("window_days", 90))
        except (TypeError, ValueError, AttributeError):
            continue
        if p_t_sec < 150.0 or p_t_sec > 1800.0 or p_dist_m < 200.0:
            continue
        p_raw_speed = p_dist_m / p_t_sec
        if not (1.8 <= p_raw_speed <= 7.5):
            continue
        fetched_str = str(pc.get("fetched_date") or "")[:10]
        fetch_lag: Optional[int] = None
        if len(fetched_str) == 10:
            try:
                fetch_lag = max(0, (ref_date - date.fromisoformat(fetched_str)).days)
            except ValueError:
                fetch_lag = None
        raw_act_date = str(pc.get("activity_date") or "")[:10]
        resolved_act_date: Optional[date] = None
        if len(raw_act_date) == 10:
            try:
                resolved_act_date = date.fromisoformat(raw_act_date)
            except ValueError:
                resolved_act_date = None
        pc_aid = str(pc.get("activity_id")) if pc.get("activity_id") is not None else ""
        if resolved_act_date is None and pc_aid and pc_aid in act_date_by_id:
            resolved_act_date = act_date_by_id[pc_aid]

        p_age: Optional[int] = max(0, (ref_date - resolved_act_date).days) if resolved_act_date is not None else None
        dt_label = resolved_act_date.isoformat() if resolved_act_date is not None else (fetched_str or None)
        staleness_age = p_age if p_age is not None else fetch_lag
        p_dur_min = p_t_sec / 60.0
        is_fresh_90 = (p_win <= 90) and (
            (p_age is not None and p_age <= 90)
            or (p_age is None and (fetch_lag is None or fetch_lag <= 45))
        )
        p_pt = _make_pt(
            f"pace_curve_{p_win}d",
            dt_label,
            p_age,
            p_dur_min,
            p_t_sec,
            p_raw_speed,
            1.0,
            staleness_age_days=staleness_age,
        )
        if p_pt is not None:
            if is_fresh_90:
                pool_90_pts.append(p_pt)
                pool_180_pts.append(dict(p_pt))
            else:
                pool_365_pts.append(p_pt)
                if p_age is not None and p_age <= 180:
                    pool_180_pts.append(dict(p_pt))

    def _upper_concave_hull_dt(pts: List[dict]) -> List[dict]:
        best_by_t: Dict[float, dict] = {}
        for pt in pts:
            t_key = round(pt["t_sec"], 1)
            prev = best_by_t.get(t_key)
            if prev is None or pt["eff_speed_ms"] > prev["eff_speed_ms"]:
                best_by_t[t_key] = pt
        sorted_pts = [best_by_t[k] for k in sorted(best_by_t)]
        frontier_rev: List[dict] = []
        max_longer_speed = 0.0
        for pt in reversed(sorted_pts):
            if pt["eff_speed_ms"] > max_longer_speed:
                frontier_rev.append(pt)
                max_longer_speed = pt["eff_speed_ms"]
        frontier = list(reversed(frontier_rev))
        if len(frontier) <= 2:
            return frontier
        hull: List[dict] = []
        for p in frontier:
            while len(hull) >= 2:
                p1, p2 = hull[-2], hull[-1]
                slope12 = (p2["eff_dist_m"] - p1["eff_dist_m"]) / (p2["t_sec"] - p1["t_sec"])
                slope23 = (p["eff_dist_m"] - p2["eff_dist_m"]) / (p["t_sec"] - p2["t_sec"])
                if slope23 > slope12 + 1e-6:
                    hull.pop()
                else:
                    break
            hull.append(p)
        return hull

    def _try_ols_fit(pts: List[dict]) -> Optional[dict]:
        if len(pts) < 2:
            return None
        pts_s = sorted(pts, key=lambda p: p["t_sec"])
        for j in range(len(pts_s) - 1):
            if pts_s[j]["eff_speed_ms"] <= pts_s[j + 1]["eff_speed_ms"]:
                return None
        if pts_s[-1]["eff_speed_ms"] <= 0 or (pts_s[0]["eff_speed_ms"] / pts_s[-1]["eff_speed_ms"]) > 1.55:
            return None
        has_s = any(p["bucket"] == "short" for p in pts_s)
        has_l = any(p["bucket"] == "long" for p in pts_s)
        if not ((has_s and has_l) or (pts_s[-1]["t_sec"] - pts_s[0]["t_sec"] >= 480.0)):
            return None

        n_pts = len(pts_s)
        ts = [p["t_sec"] for p in pts_s]
        ds = [p["eff_dist_m"] for p in pts_s]
        t_mean = statistics.mean(ts)
        d_mean = statistics.mean(ds)
        s_tt = sum((t - t_mean) ** 2 for t in ts)
        if s_tt <= 0.0:
            return None
        cs_ms = sum((t - t_mean) * (d - d_mean) for t, d in zip(ts, ds)) / s_tt
        d_prime_m = d_mean - cs_ms * t_mean

        if d_prime_m > D_PRIME_MAX_M and n_pts == 2:
            d_prime_m = D_PRIME_MAX_M
            cs_ms = max(cs_ms, (pts_s[-1]["eff_dist_m"] - d_prime_m) / pts_s[-1]["t_sec"])
        if not (2.2 <= cs_ms <= 6.5 and D_PRIME_MIN_M <= d_prime_m <= D_PRIME_MAX_M):
            return None

        se_passed = False
        se_cs_pct: Optional[float] = None
        se_d_prime_pct: Optional[float] = None
        r2_vt: Optional[float] = None
        if n_pts >= 3:
            ss_d = sum((d - (cs_ms * t + d_prime_m)) ** 2 for t, d in zip(ts, ds))
            s2_d = ss_d / (n_pts - 2)
            se_cs = math.sqrt(max(0.0, s2_d / s_tt))
            se_d_prime = math.sqrt(max(0.0, s2_d * (1.0 / n_pts + (t_mean ** 2) / s_tt)))
            se_cs_pct = (se_cs / max(1e-6, cs_ms)) * 100.0
            se_d_prime_pct = (se_d_prime / max(1e-6, abs(d_prime_m))) * 100.0
            xs = [1.0 / p["t_sec"] for p in pts_s]
            ys = [p["eff_dist_m"] / p["t_sec"] for p in pts_s]
            y_mean = statistics.mean(ys)
            ss_res = sum((y - (cs_ms + d_prime_m * x)) ** 2 for x, y in zip(xs, ys))
            ss_tot = sum((y - y_mean) ** 2 for y in ys)
            r2_vt = (1.0 - ss_res / ss_tot) if ss_tot > 0.0 else 0.0
            if se_cs_pct > 3.0:
                return None
            se_passed = True

        stale_ages = [p["_staleness_age_days"] for p in pts_s if p.get("_staleness_age_days") is not None]
        min_age = min(stale_ages) if stale_ages else None
        stale_decay = 1.0 if (min_age is None or min_age <= 90) else max(0.88, 1.0 - 0.0003 * (min_age - 90))
        cs_ms_decayed = max(2.2, min(6.5, cs_ms * stale_decay))
        d_prime_decayed = max(D_PRIME_MIN_M, d_prime_m * stale_decay)
        cs_pace = round(1000.0 / cs_ms_decayed, 1)
        points_out = []
        for p in pts_s:
            eff_sp = p["eff_speed_ms"] * stale_decay
            points_out.append({
                "bucket": p["bucket"],
                "date": p["date"],
                "age_days": p["age_days"],
                "duration_min": p["duration_min"],
                "decay_factor": round(stale_decay, 3),
                "eff_pace_fmt": _fmt_pace(1000.0 / eff_sp),
            })
        return {
            "cs_speed_ms": round(cs_ms_decayed, 3),
            "cs_pace_sec_km": cs_pace,
            "cs_pace_fmt": _fmt_pace(cs_pace),
            "d_prime_m": round(d_prime_decayed, 1),
            "d_prime_reliable": bool(se_d_prime_pct is not None and se_d_prime_pct <= 15.0),
            "cs_model": "HYPERBOLIC_2P",
            "se_passed": se_passed,
            "se_cs_pct": round(se_cs_pct, 2) if se_cs_pct is not None else None,
            "se_d_prime_pct": round(se_d_prime_pct, 2) if se_d_prime_pct is not None else None,
            "r2_vt": round(r2_vt, 4) if r2_vt is not None else None,
            "cs_points_used": points_out,
        }

    def _fit_pool(pool_pts: List[dict], use_midpoint_bands: bool) -> Optional[dict]:
        if not pool_pts:
            return None
        if not use_midpoint_bands:
            return _try_ols_fit(_upper_concave_hull_dt(pool_pts))

        best_by_t: Dict[float, dict] = {}
        for pt in pool_pts:
            t_key = round(pt["t_sec"], 1)
            prev = best_by_t.get(t_key)
            if prev is None or pt["eff_speed_ms"] > prev["eff_speed_ms"]:
                best_by_t[t_key] = pt
        sorted_pts = [best_by_t[k] for k in sorted(best_by_t)]
        frontier_rev: List[dict] = []
        max_longer_speed = 0.0
        for pt in reversed(sorted_pts):
            if pt["eff_speed_ms"] > max_longer_speed:
                frontier_rev.append(pt)
                max_longer_speed = pt["eff_speed_ms"]
        frontier = list(reversed(frontier_rev))

        band_buckets: Dict[int, List[dict]] = {i: [] for i in range(len(NARROW_BANDS))}
        for pt in frontier:
            b_idx = pt.get("_band_idx")
            if b_idx is not None:
                band_buckets[b_idx].append(pt)

        anchors: List[dict] = []
        for b_idx, (lo, hi, _) in enumerate(NARROW_BANDS):
            pts_in_band = band_buckets[b_idx]
            if pts_in_band:
                band_mid = (lo + hi) / 2.0
                rep = min(
                    pts_in_band,
                    key=lambda p: (abs(p["duration_min"] - band_mid), -p["eff_speed_ms"]),
                )
                anchors.append(rep)
        return _try_ols_fit(_upper_concave_hull_dt(anchors))

    fit_res = None
    for s_pool, ns_pool, is_365 in (
        (stream_90_pts, pool_90_pts, False),
        (stream_180_pts, pool_180_pts, False),
        (stream_365_pts, pool_365_pts, True),
    ):
        if s_pool:
            fit_res = _fit_pool(s_pool, use_midpoint_bands=False)
            if fit_res is not None:
                break
        if is_365:
            pc_365_only = [p for p in ns_pool if str(p.get("activity_id", "")).startswith("pace_curve_")]
            if pc_365_only:
                fit_res = _fit_pool(pc_365_only, use_midpoint_bands=True)
        if fit_res is None and ns_pool:
            fit_res = _fit_pool(ns_pool, use_midpoint_bands=True)
        if fit_res is not None:
            break
    if fit_res is not None:
        return fit_res

    all_pts = stream_365_pts + pool_90_pts + pool_365_pts
    all_long_pts = [p for p in all_pts if p["bucket"] == "long"]
    all_short_pts = [p for p in all_pts if p["bucket"] == "short"]

    if all_long_pts:
        best_l = max(
            all_long_pts,
            key=lambda p: (p["raw_speed_ms"] * p["age_decay"]) - ((180.0 * p["age_decay"]) / p["t_sec"] if p["t_sec"] >= 720.0 else 0.0),
        )
        best_l_eff = best_l["raw_speed_ms"] * best_l["age_decay"]
        d_prior = 180.0 * best_l["age_decay"]
        if best_l["t_sec"] >= 720.0:
            cs_ms = max(2.2, min(6.5, best_l_eff - d_prior / best_l["t_sec"]))
        else:
            cs_ms = max(2.2, min(6.5, best_l_eff * 0.96))
        cs_pace = round(1000.0 / cs_ms, 1)
        return {
            "cs_speed_ms": round(cs_ms, 3),
            "cs_pace_sec_km": cs_pace,
            "cs_pace_fmt": _fmt_pace(cs_pace),
            "d_prime_m": round(d_prior, 1),
            "d_prime_reliable": False,
            "cs_model": "FALLBACK_LONG_EFFORT",
            "se_passed": False,
            "cs_points_used": [{
                "bucket": best_l["bucket"],
                "date": best_l["date"],
                "age_days": best_l["age_days"],
                "duration_min": best_l["duration_min"],
                "decay_factor": round(best_l["age_decay"], 3),
                "eff_pace_fmt": _fmt_pace(1000.0 / best_l_eff),
            }],
        }

    sustained_candidates = [a for a in recent_runs if a.duration_min >= 15.0]
    if sustained_candidates:
        best_eff_speed = 0.0
        best_decay = 1.0
        best_t_sec = 900.0
        best_point = None
        for a in sustained_candidates:
            t_sec = a.duration_min * 60.0
            pace = a.gap_sec_km or a.avg_pace_sec_km
            raw_speed_ms = (1000.0 / pace) if (pace and pace > 0) else ((a.distance_km * 1000.0) / t_sec)
            age_days = max(0, (ref_date - a.activity_date).days)
            decay = 1.0 if age_days <= 90 else max(0.88, 1.0 - 0.0003 * (age_days - 90))
            eff_speed = raw_speed_ms * decay
            if eff_speed > best_eff_speed:
                best_eff_speed = eff_speed
                best_decay = decay
                best_t_sec = t_sec
                best_point = {
                    "bucket": "long",
                    "date": a.activity_date.isoformat(),
                    "age_days": age_days,
                    "duration_min": round(a.duration_min, 1),
                    "decay_factor": round(decay, 3),
                    "eff_pace_fmt": _fmt_pace(1000.0 / eff_speed),
                }
        if best_eff_speed > 0:
            short_floor_ms = 0.0
            if all_short_pts:
                best_short_ms = max(p["eff_speed_ms"] * p["age_decay"] for p in all_short_pts)
                short_floor_ms = best_short_ms * 0.85
            d_prior = 180.0 * best_decay
            raw_long_cs = (best_eff_speed - d_prior / best_t_sec) if best_t_sec >= 720.0 else (best_eff_speed * 0.96)
            cs_ms = max(2.2, min(6.5, max(raw_long_cs, short_floor_ms)))
            cs_pace = round(1000.0 / cs_ms, 1)
            return {
                "cs_speed_ms": round(cs_ms, 3),
                "cs_pace_sec_km": cs_pace,
                "cs_pace_fmt": _fmt_pace(cs_pace),
                "d_prime_m": round(d_prior, 1),
                "d_prime_reliable": False,
                "cs_model": "FALLBACK_LONG_EFFORT",
                "se_passed": False,
                "cs_points_used": [best_point] if best_point else [],
            }

    return {
        "cs_speed_ms": default_cs_ms,
        "cs_pace_sec_km": default_cs_pace,
        "cs_pace_fmt": _fmt_pace(default_cs_pace),
        "d_prime_m": 180.0,
        "d_prime_reliable": False,
        "se_passed": False,
        "cs_model": "DEFAULT_FALLBACK",
        "cs_points_used": [],
    }

def estimate_threshold_pace_prefit(
    activities: list,
    cfg: EngineConfig,
    default_pace_sec_km: float = 255.0,
    pace_curve_points: Optional[List[dict]] = None,
) -> float:
    """
    Pre-fits Critical Speed threshold pace (sec/km) from raw activities before sanitization,
    filtering out obvious GPS speed spikes (> max_plausible_speed_ms).
    Prevents the sanitizer from using a hardcoded 4:15/km threshold pace on slower runners.
    """
    clean_runs = []
    for a in activities:
        if a.sport_type not in VALID_RUN_SPORTS or a.duration_min < 2.5:
            continue
        if a.max_speed_ms and a.max_speed_ms > cfg.max_plausible_speed_ms:
            continue
        if a.duration_min > 5 and a.distance_km > 0:
            implied_ms = (a.distance_km * 1000.0) / (a.duration_min * 60.0)
            if implied_ms > cfg.max_plausible_speed_ms:
                continue
        clean_runs.append(a)

    if not clean_runs and not pace_curve_points:
        return default_pace_sec_km

    # Temporarily wrap or duck-type gps_spike_flagged=False for fit_critical_speed_model
    class _RunProxy:
        def __init__(self, act):
            self.activity_id = act.activity_id
            self.activity_date = act.activity_date
            self.sport_type = act.sport_type
            self.duration_min = act.duration_min
            self.distance_km = act.distance_km
            self.gap_sec_km = act.gap_sec_km
            self.avg_pace_sec_km = act.avg_pace_sec_km
            self.best_efforts = getattr(act, "best_efforts", None)
            self.gps_spike_flagged = False

    fit = fit_critical_speed_model([_RunProxy(a) for a in clean_runs], pace_curve_points=pace_curve_points)
    return float(fit["cs_pace_sec_km"])

def _extract_cool_steady_5m_blocks(
    activities: List[SanitizedActivity],
    activity_streams: Optional[Dict[str, dict]],
    ref_date: date,
    window_days: int,
) -> List[dict]:
    if not activity_streams:
        return []
    from .hr_zones import _is_hr_unreliable_gps, _minetti_gap_multiplier, sanitize_hr_stream

    cutoff = ref_date - timedelta(days=window_days)
    blocks: List[dict] = []
    for a in activities:
        if a.sport_type not in VALID_RUN_SPORTS or not (cutoff <= a.activity_date <= ref_date):
            continue
        if getattr(a, "cadence_lock_flagged", False) or _is_hr_unreliable_gps(a):
            continue
        elev_per_km = (float(a.elevation_gain_m or 0.0) / float(a.distance_km)) if float(a.distance_km or 0.0) > 0.0 else 999.0
        if elev_per_km > 25.0:
            continue
        wbgt = activity_ambient_wbgt_c(a)
        if wbgt is None or wbgt >= 22.3:
            continue
        st = activity_streams.get(str(a.activity_id))
        if not st or not st.get("time"):
            continue
        san = st if "dt" in st and "is_pause" in st else sanitize_hr_stream(st)
        dts = san["dt"]
        hrs = san["heartrate"]
        vel = san["velocity_smooth"]
        grade = san["grade_smooth"]
        gap_arr = san["gap"]

        mov = 0.0
        cur_blk: List[Tuple[float, float, float]] = []
        blk_dt = 0.0
        for i in range(len(dts)):
            d = dts[i]
            h = hrs[i]
            if d <= 0.0 or h is None:
                continue
            gp = gap_arr[i]
            v = vel[i]
            if gp is not None and 0.5 <= gp <= 8.0:
                if v is not None and v < 1.0:
                    continue
                gv = gp
            elif v is not None and 1.0 <= v <= 8.0:
                gv = v * _minetti_gap_multiplier(grade[i])
            else:
                continue
            mov += d
            if mov < 600.0:
                continue
            cur_blk.append((gv, h, d))
            blk_dt += d
            if blk_dt >= 300.0:
                mean_gap = sum(g * dt for g, _, dt in cur_blk) / blk_dt
                mean_hr = sum(hr * dt for _, hr, dt in cur_blk) / blk_dt
                gaps = [g for g, _, _ in cur_blk]
                gap_cv = (statistics.stdev(gaps) / statistics.mean(gaps)) if (len(gaps) > 2 and statistics.mean(gaps) > 0.0) else 0.0
                if gap_cv <= 0.12 and 80.0 <= mean_hr <= 215.0 and 1.5 <= mean_gap <= 6.5:
                    blocks.append({"hr": mean_hr, "gap_ms": mean_gap})
                cur_blk = []
                blk_dt = 0.0
    return blocks


def _estimate_empirical_v_lt1(
    blocks: List[dict],
    lt1_bpm: int,
    v_lt2: float,
) -> Tuple[float, str]:
    z2_blks = [b for b in blocks if (lt1_bpm - 18) <= b["hr"] <= (lt1_bpm + 6)]
    if len(z2_blks) < 8:
        return 0.85 * v_lt2, "CS_MLSS_FALLBACK"
    med_hr = statistics.median(b["hr"] for b in z2_blks)
    med_spd = statistics.median(b["gap_ms"] for b in z2_blks)
    hr_span = max(b["hr"] for b in blocks) - min(b["hr"] for b in blocks)
    slope = 0.028
    if len(blocks) >= 15 and hr_span >= 20.0:
        pts = [(b["hr"], b["gap_ms"]) for b in blocks]
        if len(pts) > 120:
            step = len(pts) / 120.0
            pts = [pts[int(i * step)] for i in range(120)]
        slopes = [
            (pts[j][1] - pts[i][1]) / (pts[j][0] - pts[i][0])
            for i in range(len(pts))
            for j in range(i + 1, len(pts))
            if abs(pts[j][0] - pts[i][0]) >= 8.0
        ]
        if slopes:
            slope = max(0.018, min(0.045, statistics.median(slopes)))
    v_lt1 = med_spd + slope * (lt1_bpm - med_hr)
    return max(0.70 * v_lt2, min(0.88 * v_lt2, v_lt1)), "EMPIRICAL_TWO_ANCHOR"


def _attach_contiguous_paces(z_list: List[dict], v_lt1: float, v_lt2: float) -> None:
    v_z1_max = v_lt1 * 0.90
    v_z1_min = v_z1_max * 0.88
    v_z3_max = (v_lt1 + v_lt2) / 2.0
    v_z5_max = v_lt2 * 1.15
    p_z1_slow = round(1000.0 / v_z1_min, 1)
    p_z1_fast = round(1000.0 / v_z1_max, 1)
    p_z2_fast = round(1000.0 / v_lt1, 1)
    p_z3_fast = round(1000.0 / v_z3_max, 1)
    p_z4_fast = round(1000.0 / v_lt2, 1)
    p_z5_fast = round(1000.0 / v_z5_max, 1)
    bounds = [
        (p_z1_fast, p_z1_slow),
        (p_z2_fast, p_z1_fast),
        (p_z3_fast, p_z2_fast),
        (p_z4_fast, p_z3_fast),
        (p_z5_fast, p_z4_fast),
    ]
    for z, (fast_s, slow_s) in zip(z_list, bounds):
        z["pace_fast_sec"] = fast_s
        z["pace_slow_sec"] = slow_s
        z["pace_fast"] = _fmt_pace(fast_s)
        z["pace_slow"] = _fmt_pace(slow_s)


def _build_domains(z_list: List[dict]) -> List[dict]:
    return [
        {
            "domain": "D1",
            "name": "Moderate",
            "label": "<= LT1",
            "zones": ["Z1", "Z2"],
            "hr_min": z_list[0]["hr_min"],
            "hr_max": z_list[1]["hr_max"],
            "pace_fast_sec": z_list[1]["pace_fast_sec"],
            "pace_slow_sec": z_list[0]["pace_slow_sec"],
            "pace_fast": z_list[1]["pace_fast"],
            "pace_slow": z_list[0]["pace_slow"],
        },
        {
            "domain": "D2",
            "name": "Heavy",
            "label": "LT1-LT2",
            "zones": ["Z3", "Z4"],
            "hr_min": z_list[2]["hr_min"],
            "hr_max": z_list[3]["hr_max"],
            "pace_fast_sec": z_list[3]["pace_fast_sec"],
            "pace_slow_sec": z_list[2]["pace_slow_sec"],
            "pace_fast": z_list[3]["pace_fast"],
            "pace_slow": z_list[2]["pace_slow"],
        },
        {
            "domain": "D3",
            "name": "Severe",
            "label": "> LT2",
            "zones": ["Z5"],
            "hr_min": z_list[4]["hr_min"],
            "hr_max": z_list[4]["hr_max"],
            "pace_fast_sec": z_list[4]["pace_fast_sec"],
            "pace_slow_sec": z_list[4]["pace_slow_sec"],
            "pace_fast": z_list[4]["pace_fast"],
            "pace_slow": z_list[4]["pace_slow"],
        },
    ]


def estimate_lthr_and_zones(
    activities: List[SanitizedActivity],
    wellness: List[WellnessDay],
    cfg: EngineConfig,
    lookback_days: int = 90,
    pace_curve_points: Optional[List[dict]] = None,
    hr_curve_points: Optional[List[dict]] = None,
    activity_streams: Optional[Dict[str, dict]] = None,
    prescriptions: Optional[List[PrescriptionRecord]] = None,
    reference_date: Optional[date] = None,
) -> dict:
    """
    Empirical Two-Threshold HR & 5-Zone Engine (EMPIRICAL_LT1_LT2 + legacy models):
    - Evaluates personal LT1 (Pa:Hr EF-ratio / Theil-Sen) and LT2 (4-tier sustained-effort hierarchy)
      alongside sustained >= 15s Max HR from HR Curves and cached telemetry streams.
    - Pairs HR zones with contiguous two-anchor pace zones (v_LT2 = 0.96 * CS; empirical v_LT1 from
      cool flat steady 5m stream blocks with 0.85 * v_LT2 cold-start fallback) and a 3-domain view.
    """
    from .hr_zones import evaluate_hr_zones_full

    cs_fit = fit_critical_speed_model(
        activities,
        pace_curve_points=pace_curve_points,
        reference_date=reference_date,
        activity_streams=activity_streams,
    )
    cs_pace = cs_fit["cs_pace_sec_km"]
    v_lt2 = 0.96 * float(cs_fit["cs_speed_ms"])

    hr_res = evaluate_hr_zones_full(
        activities=activities,
        wellness=wellness,
        cfg=cfg,
        hr_curve_points=hr_curve_points,
        activity_streams=activity_streams,
        prescriptions=prescriptions,
        reference_date=reference_date,
        cs_fit=cs_fit,
    )

    ref_d = reference_date or (max((a.activity_date for a in activities), default=None) or date.today())
    blocks_90 = _extract_cool_steady_5m_blocks(activities, activity_streams, ref_d, 90)
    blocks_180: Optional[List[dict]] = None

    def _resolve_v_lt1(lt1_bpm_val: int) -> Tuple[float, str]:
        nonlocal blocks_180
        v_est, src = _estimate_empirical_v_lt1(blocks_90, lt1_bpm_val, v_lt2)
        if src == "EMPIRICAL_TWO_ANCHOR":
            return v_est, src
        if blocks_180 is None:
            blocks_180 = _extract_cool_steady_5m_blocks(activities, activity_streams, ref_d, 180)
        return _estimate_empirical_v_lt1(blocks_180, lt1_bpm_val, v_lt2)

    v_lt1, pace_zones_source = _resolve_v_lt1(int(hr_res["lt1_bpm"]))
    _attach_contiguous_paces(hr_res["zones"], v_lt1, v_lt2)
    domains = _build_domains(hr_res["zones"])

    prop = hr_res.get("pending_proposal")
    if isinstance(prop, dict) and prop.get("has_proposal") and isinstance(prop.get("proposed_zones"), list):
        prop_v_lt1, _ = _resolve_v_lt1(int(prop.get("proposed_lt1_bpm", hr_res["lt1_bpm"])))
        _attach_contiguous_paces(prop["proposed_zones"], prop_v_lt1, v_lt2)

    return {
        **hr_res,
        "domains": domains,
        "pace_zones_source": pace_zones_source,
        "lt1_pace_sec_km": round(1000.0 / v_lt1, 1),
        "lt2_pace_sec_km": round(1000.0 / v_lt2, 1),
        "cs_speed_ms": cs_fit["cs_speed_ms"],
        "cs_pace_sec_km": cs_pace,
        "cs_pace_fmt": cs_fit["cs_pace_fmt"],
        "d_prime_m": cs_fit["d_prime_m"],
        "d_prime_reliable": bool(cs_fit.get("d_prime_reliable", False)),
        "cs_model": cs_fit["cs_model"],
        "cs_points_used": cs_fit["cs_points_used"],
    }

# Intensity share describes the training mix, not a strain response, and cutting volume does not lower
# it. Alone it can exceed the NORMAL caution budget, so it gates daily quality but not deloads.
_DELOAD_EXCLUDED_DRIVERS = {"high_intensity_share_7d"}


def _evaluate_deload_days(rows: List[dict], cfg: EngineConfig, caution_pct: float) -> List[tuple]:
    """Per-day `(risk_pct, elevated, risk_eval)` used by the adaptive deload detector."""
    evals: List[tuple] = []
    for idx, m in enumerate(rows):
        risk_eval = evaluate_injury_risk(m, rows[max(0, idx - 2): idx + 1], cfg)
        # Re-evaluate against active cfg when risk_tolerance may differ from computation time;
        # fall back to cached injury_risk_pct only when caller provides precomputed values without raw fields.
        pct = float(risk_eval["risk_pct"])
        for d in risk_eval["drivers"]:
            if d["key"] in _DELOAD_EXCLUDED_DRIVERS:
                odds = float(risk_eval["prob_7d"]) / max(1e-6, 1.0 - float(risk_eval["prob_7d"]))
                odds *= math.exp(-float(d["delta_logit"]))
                pct = round(100.0 * odds / (1.0 + odds), 1)
        if m.get("injury_risk_pct") is not None and float(risk_eval["risk_pct"]) <= 10.1 and float(m["injury_risk_pct"]) > 10.1:
            pct = float(m["injury_risk_pct"])
        evals.append((pct, bool(risk_eval["hard_override"]) or pct >= caution_pct, risk_eval))
    return evals


def _deload_signal(evals: List[tuple], min_streak: int, caution_pct: float) -> dict:
    """Applies the streak / rolling-mean deload rule to the days up to and including the last one."""
    window = evals[-14:]
    streak = 0
    for _, elevated, _ in reversed(window):
        if not elevated:
            break
        streak += 1
    last_7 = window[-7:]
    mean_7d = round(sum(x[0] for x in last_7) / len(last_7), 1) if last_7 else 0.0
    sustained = sum(1 for x in last_7 if x[1]) >= 3 and mean_7d >= 0.90 * caution_pct
    return {
        "streak": streak,
        "rolling_7d": mean_7d,
        "sustained": sustained,
        "recommended": streak >= min_streak or sustained,
    }


def compute_adaptive_deload_status(daily_metrics: List[dict], cfg: EngineConfig) -> dict:
    """
    Detects sustained elevated probabilistic injury risk (scaled by 5-level `risk_tolerance`).
    A recommendation slows the daily allowance (ADR-0012). High-intensity share is
    excluded here; it still counts toward daily readiness.
    Triggers when EITHER:
    - Trailing consecutive days with `injury_risk_pct >= caution_threshold_pct` (or hard override)
      reaches `adaptive_deload_streak_days` (default 4), OR
    - Rolling 7-day mean `injury_risk_pct >= 0.90 * caution_threshold_pct` with >= 3 elevated days in 7d.
    """
    tol_key = normalize_risk_tolerance(getattr(cfg, "risk_tolerance", "NORMAL"))
    caution_pct = float(RISK_TOLERANCE_PRESETS[tol_key]["caution_pct"])
    min_streak = max(2, int(getattr(cfg, "adaptive_deload_streak_days", 4)))
    evals = _evaluate_deload_days(list(daily_metrics or [])[-14:], cfg, caution_pct)
    sig = _deload_signal(evals, min_streak, caution_pct)

    reasons_set = set()
    if sig["recommended"]:
        n = len(evals)
        for idx, (_, elevated, risk_eval) in enumerate(evals):
            in_streak = idx >= n - sig["streak"]
            if not (in_streak or (sig["sustained"] and idx >= n - 7 and elevated)):
                continue
            relevant = [d for d in risk_eval.get("drivers", []) if d["key"] not in _DELOAD_EXCLUDED_DRIVERS]
            for d in relevant[:2]:
                if float(d.get("delta_pct", 0.0)) > 0:
                    reasons_set.add(d["label"])
            if in_streak and risk_eval.get("hard_override_reason"):
                reasons_set.add("Hard safety/medical override")
        if not reasons_set:
            reasons_set.add(f"Sustained risk >= {caution_pct:.0f}% ({RISK_TOLERANCE_PRESETS[tol_key]['label']} budget)")

    return {
        "recommended": sig["recommended"],
        "consecutive_strain_days": sig["streak"],
        "rolling_7d_risk_pct": sig["rolling_7d"],
        "caution_threshold_pct": caution_pct,
        "risk_tolerance": tol_key,
        "reasons": sorted(reasons_set),
    }


def compute_strain_days(daily_metrics: List[dict], cfg: EngineConfig, lookback_days: int = 120) -> List[date]:
    """Logged days on which the adaptive deload detector recommended a deload, judged causally."""
    tol_key = normalize_risk_tolerance(getattr(cfg, "risk_tolerance", "NORMAL"))
    caution_pct = float(RISK_TOLERANCE_PRESETS[tol_key]["caution_pct"])
    min_streak = max(2, int(getattr(cfg, "adaptive_deload_streak_days", 4)))
    rows = list(daily_metrics or [])[-(lookback_days + 14):]
    evals = _evaluate_deload_days(rows, cfg, caution_pct)
    out: List[date] = []
    for i, m in enumerate(rows):
        if _deload_signal(evals[max(0, i - 13): i + 1], min_streak, caution_pct)["recommended"]:
            try:
                out.append(date.fromisoformat(str(m["date"])[:10]))
            except (KeyError, ValueError, TypeError):
                continue
    return out


def compute_adherence_profile(
    daily_metrics: List[dict],
    activities: List[SanitizedActivity],
    prescriptions: Optional[List[PrescriptionRecord]] = None,
    zones_info: Optional[dict] = None,
    ref_date: Optional[date] = None,
    min_compliance_pct: float = 75.0,
    max_easy_creep_pct: float = 15.0,
) -> dict:
    """
    Computes a 14-day closed-loop adherence profile (v5.0):
    - `avg_compliance_14d`: mean compliance score over scored prescriptions in last 14 days.
    - `scored_count_14d`: count of scored prescriptions in last 14 days.
    - `easy_creep_pct_14d`: average Z3-Z5 percentage on completed Easy runs (`EASY_AEROBIC`,
      `EASY_STRIDES`, or easy-named runs) over the last 14 days.
    - `compliance_warning`: True when `scored_count_14d >= 3` and (`avg_compliance_14d < min_compliance_pct`
      or `easy_creep_pct_14d > max_easy_creep_pct`; default 75% / 15% are coaching heuristics).
    """
    anchor = ref_date or (date.fromisoformat(daily_metrics[-1]["date"]) if daily_metrics else date.today())
    cutoff = anchor - timedelta(days=14)

    scored_14 = []
    for m in daily_metrics:
        try:
            d = date.fromisoformat(m["date"])
        except Exception:
            continue
        if cutoff <= d <= anchor and m.get("compliance_score") is not None:
            scored_14.append(float(m["compliance_score"]))

    avg_comp = round(sum(scored_14) / len(scored_14), 1) if scored_14 else None
    scored_cnt = len(scored_14)

    rx_by_day = {p.day: p.workout_type.upper() for p in (prescriptions or [])}
    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    z2_max_hr = z_map["Z2"]["hr_max"] if "Z2" in z_map else 155

    creep_samples: List[float] = []
    for a in activities:
        if a.sport_type not in VALID_RUN_SPORTS or a.duration_min < 15.0:
            continue
        if not (cutoff <= a.activity_date <= anchor):
            continue
        rx_wt = rx_by_day.get(a.activity_date)
        name_l = (a.name or "").lower()
        is_easy_session = (
            rx_wt in ("EASY_AEROBIC", "EASY_STRIDES")
            or (rx_wt is None and ("easy" in name_l or "recovery" in name_l) and not a.is_interval_or_race)
        )
        if not is_easy_session:
            continue

        tiz = a.time_in_zones_min or {}
        tiz_total = sum(tiz.values()) if tiz else 0.0
        if tiz_total >= 10.0 and not a.cadence_lock_flagged:
            z3_5_pct = ((tiz.get("Z3", 0.0) + tiz.get("Z4", 0.0) + tiz.get("Z5", 0.0)) / tiz_total) * 100.0
            creep_samples.append(round(z3_5_pct, 1))
        elif a.avg_hr and not a.cadence_lock_flagged:
            # Conservative HR proxy when zone-time arrays are absent
            if a.avg_hr > z2_max_hr + 6:
                creep_samples.append(25.0)
            elif a.avg_hr > z2_max_hr + 2:
                creep_samples.append(16.0)
            else:
                creep_samples.append(5.0)

    easy_creep_pct = round(sum(creep_samples) / len(creep_samples), 1) if creep_samples else 0.0

    min_comp = float(min_compliance_pct)
    max_creep = float(max_easy_creep_pct)
    reasons = []
    if scored_cnt >= 3:
        if avg_comp is not None and avg_comp < min_comp:
            reasons.append(f"14d adherence {avg_comp:.0f}%")
        if easy_creep_pct > max_creep:
            reasons.append(f"easy-day Z3–Z5 creep {easy_creep_pct:.0f}%")

    compliance_warning = bool(reasons)
    coaching_cue = f"Recent runs differ from the plan: {' / '.join(reasons)}." if reasons else None

    return {
        "avg_compliance_14d": avg_comp,
        "scored_count_14d": scored_cnt,
        "easy_creep_pct_14d": easy_creep_pct,
        "easy_runs_checked_14d": len(creep_samples),
        "compliance_warning": compliance_warning,
        "coaching_cue": coaching_cue,
    }


def compute_calibration_suggestions(daily_metrics: List[dict], cfg: EngineConfig) -> dict:
    """
    Descriptive 90-day training-scale summary (no arbitrary floor suggestions).
    Legacy `0.45 * median_90d_ctl` / `0.45 * median_90d_mech_load` floor heuristics were retired.
    """
    healthy = [
        m for m in daily_metrics
        if m.get("state_tag") not in ("INJURY", "ILLNESS", "SYNC_GAP", "OFF_SEASON")
        and not m.get("negative_outcome")
    ]
    if len(healthy) < 90:
        return {
            "available": False,
            "healthy_days_analyzed": len(healthy),
            "min_days_required": 90,
            "has_suggestions": False,
            "notes": [f"Need at least 90 injury-free days ({len(healthy)}/90 available) for 90-day summary."],
        }

    recent_90 = healthy[-90:]
    med_ctl = statistics.median([float(m.get("ctl", 0.0)) for m in recent_90])
    mech_vals = [float(m.get("mech_chronic_uncoupled", 0.0)) for m in recent_90 if float(m.get("mech_chronic_uncoupled", 0.0)) > 0]
    if not mech_vals:
        mech_vals = [float(m.get("mechanical_load", 0.0)) for m in recent_90]
    med_mech = statistics.median(mech_vals) if mech_vals else 0.0

    return {
        "available": True,
        "healthy_days_analyzed": len(healthy),
        "median_90d_ctl": round(med_ctl, 1),
        "median_90d_mech_load": round(med_mech, 1),
        "sys_floor_deviates": False,
        "mech_floor_deviates": False,
        "has_suggestions": False,
        "notes": [
            f"90-day medians: CTL {med_ctl:.1f}, mechanical load {med_mech:.1f}. "
            "Automatic ACWR floor suggestions were retired (use explicit risk tolerance and ramp caps)."
        ],
    }


def compute_aerobic_efficiency_trend(
    daily_metrics: List[dict],
    activities: List[SanitizedActivity],
    zones_info: Optional[dict] = None,
    lookback_days: int = 90,
) -> dict:
    """
    Compares early-half vs recent-half median Zone-2 Aerobic Efficiency Factor (EF) over `lookback_days`.
    Uses Intervals.icu `efficiency_factor` when present, or derives `speed (m/min) / avg_hr` from steady Z2 runs.
    Display heuristics: duration `>= 25 min`, HR gated to `[Z2_min - 5, Z2_max + 3]`, minimum `>= 3` runs
    in both halves, and `±1.5%` delta classification bands (`IMPROVING` / `DECLINING` / `STABLE`).
    """
    span = max(30, int(lookback_days))
    half = span // 2

    ref_date = date.today()
    if daily_metrics:
        try:
            ref_date = date.fromisoformat(str(daily_metrics[-1]["date"])[:10])
        except (KeyError, ValueError, TypeError):
            pass
    elif activities:
        ref_date = max(a.activity_date for a in activities)

    start_d = ref_date - timedelta(days=span)
    mid_d = ref_date - timedelta(days=half)

    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    z2_min = float(z_map["Z2"]["hr_min"]) if "Z2" in z_map else None
    z2_max = float(z_map["Z2"]["hr_max"]) if "Z2" in z_map else None

    early_efs: List[float] = []
    recent_efs: List[float] = []
    early_heat_efs: List[float] = []
    recent_heat_efs: List[float] = []

    for a in activities:
        if a.sport_type not in VALID_RUN_SPORTS:
            continue
        if a.cadence_lock_flagged or a.gps_spike_flagged or a.is_interval_or_race:
            continue
        if a.duration_min < 25.0:
            continue
        if not (start_d <= a.activity_date <= ref_date):
            continue

        # Gate to steady aerobic Zone-2 effort when HR zones are known
        if a.avg_hr is not None and z2_min is not None and z2_max is not None:
            if not ((z2_min - 5.0) <= float(a.avg_hr) <= (z2_max + 3.0)):
                continue

        ef_val: Optional[float] = None
        if a.efficiency_factor is not None and float(a.efficiency_factor) > 0:
            ef_val = float(a.efficiency_factor)
        else:
            pace = a.gap_sec_km or a.avg_pace_sec_km
            if pace and pace > 0 and a.avg_hr and float(a.avg_hr) > 60.0:
                speed_m_per_min = (1000.0 / float(pace)) * 60.0
                ef_val = speed_m_per_min / float(a.avg_hr)

        if ef_val is None or ef_val <= 0:
            continue

        heat_ef = _heat_adjust_ef(ef_val, getattr(a, "temp_c", None), getattr(a, "dew_point_c", None))
        if a.activity_date <= mid_d:
            early_efs.append(ef_val)
            early_heat_efs.append(heat_ef)
        else:
            recent_efs.append(ef_val)
            recent_heat_efs.append(heat_ef)

    if len(early_efs) < 3 or len(recent_efs) < 3:
        return {
            "available": False,
            "lookback_days": span,
            "early_count": len(early_efs),
            "recent_count": len(recent_efs),
            "early_median_ef": round(statistics.median(early_efs), 3) if early_efs else None,
            "recent_median_ef": round(statistics.median(recent_efs), 3) if recent_efs else None,
            "early_heat_adj_median_ef": round(statistics.median(early_heat_efs), 3) if early_heat_efs else None,
            "recent_heat_adj_median_ef": round(statistics.median(recent_heat_efs), 3) if recent_heat_efs else None,
            "delta_ef": None,
            "delta_pct": None,
            "heat_adj_delta_pct": None,
            "trend": "INSUFFICIENT_DATA",
            "summary": f"Need >=3 steady Zone-2 runs in both halves of the {span}d window ({len(early_efs)} early, {len(recent_efs)} recent).",
        }

    early_med = statistics.median(early_efs)
    recent_med = statistics.median(recent_efs)
    early_heat_med = statistics.median(early_heat_efs)
    recent_heat_med = statistics.median(recent_heat_efs)
    delta_ef = round(recent_med - early_med, 3)
    delta_pct = round(((recent_med - early_med) / early_med) * 100.0, 2) if early_med > 0 else 0.0
    heat_adj_delta_pct = round(((recent_heat_med - early_heat_med) / early_heat_med) * 100.0, 2) if early_heat_med > 0 else 0.0
    if delta_pct >= 1.5:
        trend = "IMPROVING"
    elif delta_pct <= -1.5:
        trend = "DECLINING"
    else:
        trend = "STABLE"

    return {
        "available": True,
        "lookback_days": span,
        "early_count": len(early_efs),
        "recent_count": len(recent_efs),
        "early_median_ef": round(early_med, 3),
        "recent_median_ef": round(recent_med, 3),
        "early_heat_adj_median_ef": round(early_heat_med, 3),
        "recent_heat_adj_median_ef": round(recent_heat_med, 3),
        "delta_ef": delta_ef,
        "delta_pct": delta_pct,
        "heat_adj_delta_pct": heat_adj_delta_pct,
        "trend": trend,
        "summary": f"Zone-2 Aerobic Efficiency {trend.lower()}: {early_med:.3f} -> {recent_med:.3f} ({delta_pct:+.1f}% over {span}d).",
    }


def compute_shoe_mileage(
    activities: List[SanitizedActivity],
    alert_km: float = 600.0,
    shoe_roles: Optional[Dict[str, str]] = None,
) -> List[dict]:
    """
    Display-only Midsole Cushioning / Shoe Mileage Tracker (v5.6.0 + v5.7.0 shoe roles).
    Aggregates running distance per gear_id / gear_name with zero effect on
    compliance, readiness, or workout selection.
    """
    thresh = max(100.0, float(alert_km or 600.0))
    role_map = {str(k).strip(): str(v).strip().upper() for k, v in (shoe_roles or {}).items() if str(k).strip()}
    buckets: Dict[str, dict] = {}
    for a in activities:
        if a.sport_type not in VALID_RUN_SPORTS or float(a.distance_km or 0.0) <= 0.0:
            continue
        gid = (getattr(a, "gear_id", None) or "").strip()
        gname = (getattr(a, "gear_name", None) or "").strip()
        if not gid and not gname:
            continue
        key = gid if gid else f"name:{gname.lower()}"
        entry = buckets.get(key)
        if entry is None:
            entry = {
                "gear_id": gid or key,
                "name": gname or gid,
                "total_km": 0.0,
                "run_count": 0,
                "last_used": a.activity_date,
            }
            buckets[key] = entry
        elif gname and entry["name"] == entry["gear_id"]:
            entry["name"] = gname
        entry["total_km"] += float(a.distance_km or 0.0)
        entry["run_count"] += 1
        if a.activity_date > entry["last_used"]:
            entry["last_used"] = a.activity_date

    results: List[dict] = []
    for entry in buckets.values():
        tot = round(entry["total_km"], 1)
        pct = round((tot / thresh) * 100.0, 1)
        role = role_map.get(entry["gear_id"], "DAILY")
        results.append({
            "gear_id": entry["gear_id"],
            "name": entry["name"],
            "role": role,
            "total_km": tot,
            "alert_km": round(thresh, 1),
            "pct_used": pct,
            "run_count": entry["run_count"],
            "last_used": entry["last_used"].isoformat(),
            "needs_replacement": tot >= thresh,
        })
    results.sort(key=lambda r: (-r["total_km"], r["name"].lower()))
    return results


def recommend_shoe_for_workout(
    shoe_mileage: List[dict],
    workout_type: str,
    terrain: str = "ROAD",
) -> Optional[dict]:
    """
    Display-only shoe rotation suggestion for today's workout archetype.
    Prefers an active (non-retired) shoe matching the session's target role.
    """
    if not shoe_mileage:
        return None
    wtype = (workout_type or "REST").upper()
    if wtype in ("REST", "COMPLETED_RUN"):
        return None
    terr = (terrain or "ROAD").upper()
    if terr == "TRAIL":
        target_role = "TRAIL"
    elif wtype in ("THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3", "SUSTAINED_CLIMB"):
        target_role = "TEMPO"
    elif wtype in ("LONG_RUN", "RACE_PACE_LONG", "RACE_EXECUTION", "B2B_FATIGUE_RUN"):
        target_role = "LONG_RACE"
    else:
        target_role = "DAILY"

    active = [s for s in shoe_mileage if not s.get("needs_replacement")]
    pool = active if active else list(shoe_mileage)
    exact = [s for s in pool if str(s.get("role", "DAILY")).upper() == target_role]
    if exact:
        pick = min(exact, key=lambda s: float(s.get("total_km", 0.0)))
        reason = f"Matches {target_role.replace('_', '/').title()} rotation"
    else:
        daily = [s for s in pool if str(s.get("role", "DAILY")).upper() == "DAILY"]
        pick = min(daily or pool, key=lambda s: float(s.get("total_km", 0.0)))
        reason = f"Lowest-mileage active pair (assign a {target_role.replace('_', '/').title()} shoe in System)"
    return {
        "gear_id": pick["gear_id"],
        "name": pick["name"],
        "role": pick.get("role", "DAILY"),
        "target_role": target_role,
        "total_km": pick["total_km"],
        "needs_replacement": bool(pick.get("needs_replacement")),
        "reason": reason,
    }


def compute_last_execution_summary(
    daily_metrics: List[dict],
    activities: List[SanitizedActivity],
    prescriptions: Optional[List[PrescriptionRecord]] = None,
    today: Optional[date] = None,
    zones_info: Optional[dict] = None,
) -> Optional[dict]:
    """
    Summarizes the most recent prescribed vs. actual running execution (today or up to 3 days back)
    so the Today tab surfaces immediate compliance feedback alongside the RPE check-in and Rep-Split Debrief.
    """
    ref_day = today or date.today()
    metrics_by_date = {str(m.get("date"))[:10]: m for m in (daily_metrics or []) if m.get("date")}
    rx_by_date = {p.day.isoformat(): p for p in (prescriptions or [])}
    runs_by_date: Dict[str, List[SanitizedActivity]] = {}
    for a in (activities or []):
        if a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0 and not str(a.activity_id or "").startswith("rpe_"):
            runs_by_date.setdefault(a.activity_date.isoformat(), []).append(a)

    def _fmt_p(sec: Optional[float]) -> Optional[str]:
        if sec is None or sec <= 0:
            return None
        m = int(sec // 60)
        s = int(round(sec % 60))
        if s == 60:
            m += 1
            s = 0
        return f"{m}:{s:02d}/km"

    for offset in range(0, 4):
        d = ref_day - timedelta(days=offset)
        d_iso = d.isoformat()
        rx = rx_by_date.get(d_iso)
        day_runs = runs_by_date.get(d_iso, [])
        if rx is None and not day_runs:
            continue
        if rx is not None and rx.workout_type == "REST" and not day_runs:
            continue
        if not day_runs and offset == 0:
            # Today's morning prescription hasn't been executed yet — look back to yesterday
            continue
        m_row = metrics_by_date.get(d_iso, {})
        act_min = round(sum(float(a.duration_min or 0.0) for a in day_runs), 1)
        act_km = round(sum(float(a.distance_km or 0.0) for a in day_runs), 1)
        act_tss = round(sum(float(a.sanitized_tss or 0.0) for a in day_runs), 1)
        act_pace = None
        if act_km > 0 and act_min > 0:
            act_pace = round((act_min * 60.0) / act_km, 1)
        primary_run = max(day_runs, key=lambda a: float(a.duration_min or 0.0)) if day_runs else None
        comp_score = m_row.get("compliance_score")
        comp_status = m_row.get("compliance_status")
        comp_reasons = m_row.get("compliance_reasons") or []
        has_rpe = any(a.rpe is not None for a in day_runs)
        rep_debrief = None
        for a in day_runs:
            if getattr(a, "work_reps", None):
                rep_debrief = compute_rep_split_debrief(a, rx, zones_info)
                if rep_debrief:
                    break

        if rx is not None:
            rx_min = int(round(float(rx.target_duration_min or 0.0)))
            if day_runs:
                score_bit = f" — {comp_score}% ({comp_status})" if comp_score is not None else ""
                headline = f"Prescribed {rx.title} ({rx_min}m) → Ran {int(round(act_min))}m ({act_km:.1f} km){score_bit}"
            else:
                headline = f"Prescribed {rx.title} ({rx_min}m) → No run logged"
        else:
            headline = f"Completed {primary_run.name}: {act_km:.1f} km in {int(round(act_min))}m ({int(round(act_tss))} rTSS)"

        return {
            "date": d_iso,
            "days_ago": offset,
            "has_prescription": rx is not None,
            "prescribed_title": rx.title if rx else None,
            "prescribed_type": rx.workout_type if rx else None,
            "prescribed_min": int(round(float(rx.target_duration_min))) if rx else None,
            "prescribed_quality_min": round(float(rx.target_quality_min), 1) if rx else None,
            "prescribed_pace_fmt": _fmt_p(rx.target_pace_sec_km) if rx else None,
            "actual_name": primary_run.name if primary_run else None,
            "actual_min": int(round(act_min)),
            "actual_km": act_km,
            "actual_pace_fmt": _fmt_p(act_pace),
            "actual_tss": int(round(act_tss)),
            "compliance_score": comp_score,
            "compliance_status": comp_status,
            "compliance_reasons": comp_reasons,
            "rpe_logged": has_rpe,
            "rep_debrief": rep_debrief,
            "headline": headline,
        }
    return None


_NIGGLE_AREA_MAP = [
    ("Achilles / Lower Calf", ("achilles", "soleus")),
    ("Calf / Gastroc", ("calf", "calves", "gastroc")),
    ("Hamstring", ("hamstring", "hammy", "hamstrings")),
    ("Quad / Knee", ("quad", "quads", "knee", "knees", "patella")),
    ("ITB / Outer Hip", ("itb", "it band", "outer knee", "glute", "glutes", "piriformis")),
    ("Hip Flexor / Groin", ("hip", "hips", "hip flexor", "psoas", "groin", "adductor", "adductors")),
    ("Plantar / Foot", ("plantar", "arch", "heel", "foot", "feet")),
    ("Shin / Ankle", ("shin", "shins", "tibialis", "ankle", "ankles")),
]

_NON_NIGGLE_BRACKET_TAGS = {
    "runbug", "adaptrun", "treadmill", "indoor", "zwift", "garmin", "strava", "race",
    "warmup", "cooldown", "wu", "cd", "z1", "z2", "z3", "z4", "z5",
    "easy", "tempo", "threshold", "vo2", "vo2max", "long", "recovery", "hills",
}

_NIGGLE_SYMPTOM_WORDS = (
    "pain", "ache", "sore", "soreness", "tight", "tightness", "stiff", "stiffness",
    "niggle", "twinge", "strain", "pull", "pulled", "cramp", "tender", "swollen",
    "injury", "injured", "hurt", "hurting", "flare", "discomfort", "pinch", "heavy",
)


def _word_match(text_lower: str, keywords: tuple) -> bool:
    for kw in keywords:
        if re.search(rf"\b{re.escape(kw)}\b", text_lower):
            return True
    return False


def compute_niggle_correlations(
    daily_metrics: List[dict],
    activities: List[SanitizedActivity],
    shoe_mileage: Optional[List[dict]] = None,
) -> dict:
    """
    Correlates logged [niggle] bracket notes and injury_flag events with 7-day volume,
    mechanical/downhill ACWR, and footwear so athletes spot recurring injury triggers early (v5.8.0).
    Explicitly ignores [RunBug] and non-symptom metadata bracket tags (e.g. [Treadmill], [Z2]).
    """
    metrics_by_date = {str(m.get("date"))[:10]: m for m in (daily_metrics or []) if m.get("date")}
    shoe_by_id = {str(s.get("gear_id")): s for s in (shoe_mileage or []) if s.get("gear_id")}
    bracket_re = re.compile(r"\[([^\]]+)\]")
    trailing_re = re.compile(r"\[([^\]]+)\]\s*$")
    meta_tag_re = re.compile(r"^(?:z\d[a-c]?|rpe\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:km|mi|m|min|hr|h))$")

    events: List[dict] = []
    area_buckets: Dict[str, List[dict]] = {}

    for a in sorted((activities or []), key=lambda x: x.activity_date):
        name_str = a.name or ""
        m_trail = trailing_re.search(name_str)
        trail_txt = m_trail.group(1).strip() if m_trail else ""

        valid_notes: List[str] = []
        for raw_br in bracket_re.findall(name_str):
            cand = raw_br.strip()
            low_c = cand.lower()
            if not cand or low_c in _NON_NIGGLE_BRACKET_TAGS or low_c.startswith(("runbug", "adaptrun")) or meta_tag_re.match(low_c):
                continue
            has_area = any(_word_match(low_c, kws) for _, kws in _NIGGLE_AREA_MAP)
            has_symptom = _word_match(low_c, _NIGGLE_SYMPTOM_WORDS)
            is_logged_rpe_trailing = (cand == trail_txt and a.rpe is not None)
            if has_area or has_symptom or a.injury_flag or is_logged_rpe_trailing:
                valid_notes.append(cand)

        niggle_txt = "; ".join(valid_notes)
        if not niggle_txt and not a.injury_flag:
            continue
        low_txt = (niggle_txt or name_str).lower()
        matched_areas = [lbl for lbl, kws in _NIGGLE_AREA_MAP if _word_match(low_txt, kws)]
        if not matched_areas:
            matched_areas = ["General / Unspecified"]

        d_iso = a.activity_date.isoformat()
        m_row = metrics_by_date.get(d_iso, {})
        vol_7d = round(float(m_row.get("vol_7d_km", 0.0) or 0.0), 1)
        mech_acwr = round(float(m_row.get("mech_acwr", 1.0) or 1.0), 2)
        loss_acwr = round(float(m_row.get("loss_acwr", 1.0) or 1.0), 2)
        sys_acwr = round(float(m_row.get("sys_acwr", 1.0) or 1.0), 2)
        shoe_name = (a.gear_name or (shoe_by_id.get(a.gear_id or "", {}).get("name")) or "").strip() or None
        shoe_km = shoe_by_id.get(a.gear_id or "", {}).get("total_km")

        ev = {
            "date": d_iso,
            "activity_name": a.name,
            "note": niggle_txt or ("Injury Flag" if a.injury_flag else ""),
            "areas": matched_areas,
            "injury_flag": bool(a.injury_flag),
            "vol_7d_km": vol_7d,
            "mech_acwr": mech_acwr,
            "loss_acwr": loss_acwr,
            "sys_acwr": sys_acwr,
            "shoe_name": shoe_name,
            "shoe_total_km": shoe_km,
        }
        events.append(ev)
        for area in matched_areas:
            area_buckets.setdefault(area, []).append(ev)

    total_runs = 0
    total_runs_by_shoe: Dict[str, int] = {}
    for a in (activities or []):
        if a.sport_type in VALID_RUN_SPORTS:
            total_runs += 1
            s_nm = (a.gear_name or (shoe_by_id.get(a.gear_id or "", {}).get("name")) or "").strip() or None
            if s_nm:
                total_runs_by_shoe[s_nm] = total_runs_by_shoe.get(s_nm, 0) + 1
    distinct_shoes = len(total_runs_by_shoe)

    healthy_vols = [
        float(m.get("vol_7d_km", 0.0) or 0.0)
        for m in (daily_metrics or [])[-180:]
        if float(m.get("vol_7d_km", 0.0) or 0.0) > 0
    ]
    baseline_vol_med = round(statistics.median(healthy_vols), 1) if healthy_vols else 0.0

    patterns: List[dict] = []
    for area, evs in sorted(area_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        cnt = len(evs)
        med_vol = round(statistics.median([e["vol_7d_km"] for e in evs]), 1)
        med_mech = round(statistics.median([e["mech_acwr"] for e in evs]), 2)
        med_loss = round(statistics.median([e["loss_acwr"] for e in evs]), 2)
        shoes_used = [e["shoe_name"] for e in evs if e["shoe_name"]]
        top_shoe = max(set(shoes_used), key=shoes_used.count) if shoes_used else None
        top_shoe_lift = None
        if distinct_shoes >= 2 and cnt >= 3 and total_runs > 0 and top_shoe:
            p_niggle = cnt / float(total_runs)
            shoe_ev_cnt = shoes_used.count(top_shoe)
            shoe_tot = total_runs_by_shoe.get(top_shoe, 0)
            if shoe_ev_cnt >= 3 and shoe_tot > 0 and p_niggle > 0.0:
                p_given = shoe_ev_cnt / float(shoe_tot)
                top_shoe_lift = round(p_given / p_niggle, 2)
        triggers = []
        if baseline_vol_med > 0 and med_vol >= baseline_vol_med * 1.12:
            triggers.append(f"elevated 7d volume (median {med_vol} km vs {baseline_vol_med} km baseline)")
        if med_mech >= 1.25:
            triggers.append(f"elevated mechanical load ratio (median {med_mech})")
        if med_loss >= 1.25:
            triggers.append(f"elevated downhill eccentric load ratio (median {med_loss})")
        if top_shoe_lift is not None and top_shoe_lift >= 1.5:
            triggers.append(f"shoe '{top_shoe}' lift {top_shoe_lift:.2f}× (P(niggle|shoe)/P(niggle))")
        insight = (
            f"Logged {cnt}× (latest {evs[-1]['date']}); co-occurred with {', '.join(triggers)}."
            if triggers else
            f"Logged {cnt}× (latest {evs[-1]['date']}); occurred at normal volume ({med_vol} km/7d, Mech ACWR {med_mech})."
        )
        patterns.append({
            "area": area,
            "count": cnt,
            "latest_date": evs[-1]["date"],
            "median_vol_7d_km": med_vol,
            "median_mech_acwr": med_mech,
            "median_loss_acwr": med_loss,
            "top_shoe": top_shoe,
            "top_shoe_lift": top_shoe_lift,
            "distinct_shoes": distinct_shoes,
            "insight": insight,
        })

    return {
        "total_events": len(events),
        "baseline_median_vol_7d_km": baseline_vol_med,
        "patterns": patterns[:8],
        "recent_events": list(reversed(events[-12:])),
    }


def compute_long_run_durability_log(
    activities: List[SanitizedActivity],
    zones_info: Optional[dict] = None,
    limit: int = 15,
) -> List[dict]:
    """
    Returns the last `limit` steady aerobic / long runs (>= 45 min, non-interval, non-flagged)
    with pace, HR, EF, Pa:Hr decoupling %, elevation, and temperature so aerobic durability
    breakthroughs and heat acclimation are concretely visible on Lab (v5.8.0).
    """
    def _fmt_p(sec: Optional[float]) -> str:
        if not sec or sec <= 0:
            return "-"
        m = int(sec // 60)
        s = int(round(sec % 60))
        if s == 60:
            m += 1
            s = 0
        return f"{m}:{s:02d}/km"

    rows: List[dict] = []
    for a in sorted((activities or []), key=lambda x: x.activity_date, reverse=True):
        if a.sport_type not in VALID_RUN_SPORTS:
            continue
        if a.cadence_lock_flagged or a.gps_spike_flagged:
            continue
        if float(a.duration_min or 0.0) < 45.0 or float(a.distance_km or 0.0) < 6.0:
            continue
        if a.is_interval_or_race:
            continue
        pace = a.gap_sec_km or a.avg_pace_sec_km or ((a.duration_min * 60.0) / max(0.1, a.distance_km))
        ef_val = a.efficiency_factor
        if (ef_val is None or ef_val <= 0) and pace and pace > 0 and a.avg_hr and float(a.avg_hr) > 60.0:
            ef_val = ((1000.0 / float(pace)) * 60.0) / float(a.avg_hr)
        pahr = round(float(a.pa_hr_decoupling), 1) if (a.pa_hr_decoupling is not None and a.pa_hr_valid) else None
        if pahr is None:
            drift_status = "GATED"
        elif pahr < 3.0:
            drift_status = "ROCK_SOLID"
        elif pahr <= 5.0:
            drift_status = "STEADY"
        else:
            drift_status = "DRIFT"
        rows.append({
            "date": a.activity_date.isoformat(),
            "name": a.name,
            "distance_km": round(float(a.distance_km), 1),
            "duration_min": int(round(float(a.duration_min))),
            "pace_fmt": _fmt_p(pace),
            "avg_hr": int(round(float(a.avg_hr))) if a.avg_hr else None,
            "ef": round(float(ef_val), 3) if ef_val else None,
            "heat_adj_ef": _heat_adjust_ef(float(ef_val), getattr(a, "temp_c", None), getattr(a, "dew_point_c", None)) if ef_val else None,
            "pa_hr_pct": pahr,
            "drift_status": drift_status,
            "elev_gain_m": int(round(float(a.elevation_gain_m or 0.0))),
            "elev_loss_m": int(round(float(a.elevation_loss_m or 0.0))),
            "temp_c": round(float(a.temp_c), 1) if a.temp_c is not None else None,
            "dew_point_c": round(float(a.dew_point_c), 1) if getattr(a, "dew_point_c", None) is not None else None,
        })
        if len(rows) >= max(1, int(limit)):
            break
    return rows


def compute_weekly_review(
    daily_metrics: List[dict],
    activities: List[SanitizedActivity],
    zones_info: Optional[dict] = None,
    prescriptions: Optional[List[PrescriptionRecord]] = None,
    today: Optional[date] = None,
) -> Optional[dict]:
    """
    Computes a 'Last Week in Review' scorecard for the most recently completed Monday-Sunday week:
    actual km, vert gain/loss, run days, actual 80/20 TID split, average compliance %,
    CTL change, top highlight, and coaching takeaway (v5.8.0).
    """
    if not daily_metrics:
        return None
    ref_day = today or date.today()
    cur_monday = ref_day - timedelta(days=ref_day.weekday())
    prev_monday = cur_monday - timedelta(days=7)
    prev_sunday = cur_monday - timedelta(days=1)

    metrics_by_date = {str(m.get("date"))[:10]: m for m in daily_metrics if m.get("date")}
    wk_days = [prev_monday + timedelta(days=i) for i in range(7)]
    wk_metrics = [metrics_by_date[d.isoformat()] for d in wk_days if d.isoformat() in metrics_by_date]
    if not wk_metrics:
        return None

    wk_acts = [a for a in (activities or []) if prev_monday <= a.activity_date <= prev_sunday and not str(a.activity_id or "").startswith("rpe_")]
    wk_runs = [a for a in wk_acts if a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0]
    actual_km = round(sum(float(a.distance_km or 0.0) for a in wk_runs), 1)
    actual_min = int(round(sum(float(a.duration_min or 0.0) for a in wk_runs)))
    actual_vert_m = int(round(sum(float(a.elevation_gain_m or 0.0) for a in wk_runs)))
    actual_loss_m = int(round(sum(float(a.elevation_loss_m or 0.0) for a in wk_runs)))
    actual_tss = int(round(sum(float(a.sanitized_tss or 0.0) for a in wk_acts)))
    run_days = len({a.activity_date for a in wk_runs})

    # Prior-week comparison
    prev2_mon = prev_monday - timedelta(days=7)
    prev2_sun = prev_monday - timedelta(days=1)
    prev2_km = round(sum(
        float(a.distance_km or 0.0) for a in (activities or [])
        if prev2_mon <= a.activity_date <= prev2_sun and a.sport_type in VALID_RUN_SPORTS
    ), 1)
    km_delta = round(actual_km - prev2_km, 1) if prev2_km > 0 else None

    # Actual 80/20 intensity distribution via shared classify_run_zones helper
    low_m = mod_m = high_m = 0.0
    for a in wk_runs:
        l_m, m_m, h_m = classify_run_zones(a, zones_info)
        low_m += l_m
        mod_m += m_m
        high_m += h_m
    tot_tid = low_m + mod_m + high_m
    if tot_tid > 0:
        low_pct = round((low_m / tot_tid) * 100.0, 1)
        mod_pct = round((mod_m / tot_tid) * 100.0, 1)
        high_pct = round((high_m / tot_tid) * 100.0, 1)
    else:
        low_pct, mod_pct, high_pct = 100.0, 0.0, 0.0

    # Compliance & CTL delta
    comp_scores = [float(m["compliance_score"]) for m in wk_metrics if m.get("compliance_score") is not None]
    avg_comp = round(sum(comp_scores) / len(comp_scores), 1) if comp_scores else None
    pre_mon_row = metrics_by_date.get((prev_monday - timedelta(days=1)).isoformat()) or wk_metrics[0]
    ctl_start = round(float(pre_mon_row.get("ctl", 0.0) or 0.0), 1)
    ctl_end = round(float(wk_metrics[-1].get("ctl", ctl_start) or ctl_start), 1)
    ctl_delta = round(ctl_end - ctl_start, 1)

    longest_run = max(wk_runs, key=lambda a: float(a.distance_km or 0.0)) if wk_runs else None
    highlight = (
        f"Longest run: {longest_run.name} ({longest_run.distance_km:.1f} km, {int(round(longest_run.duration_min))}m)"
        if longest_run else "Full rest / cross-training week."
    )
    if actual_km <= 0:
        takeaway = "Zero running km logged last week — ease back smoothly and protect ACWR."
    elif high_pct > 25.0:
        takeaway = f"Intensity skewed hard ({high_pct}% Z4–Z5 vs 20% cap) — keep easy days strictly aerobic Z2 this week."
    elif ctl_delta > 5.5:
        takeaway = f"Big fitness jump (+{ctl_delta} CTL) — prioritize sleep and honor easy days to absorb the load."
    elif avg_comp is not None and avg_comp >= 85.0:
        takeaway = f"Strong execution ({avg_comp}% compliance, {low_pct}% easy aerobic) — ready for steady progression."
    else:
        takeaway = f"Solid consistency ({run_days} run days, {actual_km:.1f} km, {low_pct}% easy) — maintain rhythm."

    return {
        "week_start": prev_monday.isoformat(),
        "week_end": prev_sunday.isoformat(),
        "actual_km": actual_km,
        "prev_week_km": prev2_km,
        "km_delta": km_delta,
        "actual_min": actual_min,
        "actual_vert_m": actual_vert_m,
        "actual_loss_m": actual_loss_m,
        "actual_tss": actual_tss,
        "run_days": run_days,
        "tid": {"low_pct": low_pct, "mod_pct": mod_pct, "high_pct": high_pct},
        "avg_compliance_pct": avg_comp,
        "scored_sessions": len(comp_scores),
        "ctl_start": ctl_start,
        "ctl_end": ctl_end,
        "ctl_delta": ctl_delta,
        "highlight": highlight,
        "takeaway": takeaway,
    }


def compute_heat_acclimation(
    activities: List[SanitizedActivity],
    ref_day: Optional[date] = None,
    max_dampening_pct: float = 45.0,
) -> dict:
    """
    Computes rolling Heat Acclimation (0-100%) over a 45-day window using empirical
    thermophysiology kinetics (Daanen et al. 2018; Tyler et al. 2016; Racinais et al. 2015):
      - Qualifying outdoor Heat Exposure: duration >= 30m (excludes VirtualRun/treadmill),
        requires non-null `temp_c` & `dew_point_c`, anchored to genuine heat stress WBGT >= 21.0°C.
      - Heuristic induction parameterization matching the Racinais (2015) / Tyler (2016) /
        Daanen (2018) ~7–14 day acclimation timescale:
        +10% * clamp(dur/60, 0.5, 1.25) * heat_factor (1.0 at >=21.0°C, 1.15 at >=22.3°C).
      - Decay: 3-day plasma-volume grace period after last exposure, then -2.5%/day thereafter.
      - Pace penalty dampening scales linearly up to `max_dampening_pct` (default 45.0%).
    """
    target_d = ref_day or date.today()
    start_d = target_d - timedelta(days=44)
    exp_start_14d = target_d - timedelta(days=13)

    by_day: Dict[date, float] = {}
    for a in (activities or []):
        if a.sport_type not in VALID_RUN_SPORTS or is_indoor_activity(a):
            continue
        if str(a.activity_id or "").startswith("rpe_"):
            continue
        if not (start_d <= a.activity_date <= target_d):
            continue
        dur_m = float(a.duration_min or 0.0)
        if dur_m < 30.0:
            continue
        wbgt_c = activity_ambient_wbgt_c(a)
        if wbgt_c is None or wbgt_c < 21.0:
            continue
        dur_factor = max(0.5, min(1.25, dur_m / 60.0))
        heat_factor = 1.15 if wbgt_c >= 22.3 else 1.0
        gain = 10.0 * dur_factor * heat_factor
        by_day[a.activity_date] = min(15.0, by_day.get(a.activity_date, 0.0) + gain)

    ha = 0.0
    days_since_exp = 99
    last_exp_date: Optional[date] = None
    exposures_14d = 0
    for off in range(45):
        d = start_d + timedelta(days=off)
        day_gain = by_day.get(d, 0.0)
        if day_gain > 0.0:
            ha = min(100.0, ha + day_gain)
            days_since_exp = 0
            last_exp_date = d
            if d >= exp_start_14d:
                exposures_14d += 1
        else:
            days_since_exp += 1
            if days_since_exp > 3 and ha > 0.0:
                ha = max(0.0, ha - 2.5)

    ha_r = round(ha, 1)
    if ha_r >= 80.0:
        status = "ACCLIMATED"
    elif ha_r >= 50.0:
        status = "PARTIAL"
    elif ha_r >= 20.0:
        status = "BUILDING"
    else:
        status = "UNACCLIMATED"

    max_damp = max(0.0, min(75.0, float(max_dampening_pct)))
    damp_pct = round((max_damp / 100.0) * ha_r, 1)
    days_ago_out = (target_d - last_exp_date).days if last_exp_date is not None else None
    if last_exp_date is None:
        summary = "No qualifying outdoor heat exposures in the last 45 days."
    else:
        summary = (
            f"{ha_r:.0f}% {status} ({exposures_14d} heat exposure{'s' if exposures_14d == 1 else 's'} in 14d; "
            f"last {days_ago_out}d ago) • Dampens Hadley heat pace slowdown up to {damp_pct:.0f}%."
        )

    return {
        "acclimation_pct": ha_r,
        "status": status,
        "exposures_14d": exposures_14d,
        "days_since_last_exposure": days_ago_out,
        "pace_dampening_pct": damp_pct,
        "summary": summary,
    }


def compute_rep_split_debrief(
    act: SanitizedActivity,
    prescription: Optional[PrescriptionRecord] = None,
    zones_info: Optional[dict] = None,
) -> Optional[dict]:
    """
    Builds a display-first Rep-Split Debrief from persisted Work Reps (`act.work_reps`),
    evaluating pacing fade via GAP-first and suggesting a tiered opt-in Quality Load Adjustment.
    """
    raw_reps = getattr(act, "work_reps", None)
    if not isinstance(raw_reps, list) or len(raw_reps) < 2:
        return None

    clean_reps = []
    all_have_gap = True
    for idx, r in enumerate(raw_reps):
        if not isinstance(r, dict):
            continue
        dur_s = float(r.get("duration_sec") or 0.0)
        gap_s = r.get("gap_sec_km")
        pace_s = r.get("pace_sec_km")
        gap_v = float(gap_s) if (gap_s is not None and float(gap_s) > 0) else None
        pace_v = float(pace_s) if (pace_s is not None and float(pace_s) > 0) else None
        if gap_v is None:
            all_have_gap = False
        if (gap_v or pace_v) is None or dur_s <= 0:
            continue
        clean_reps.append({
            "rep": int(r.get("rep") or (idx + 1)),
            "duration_sec": dur_s,
            "distance_m": r.get("distance_m"),
            "gap_sec_km": gap_v,
            "pace_sec_km": pace_v,
            "avg_hr": r.get("avg_hr"),
        })

    if len(clean_reps) < 2:
        return None

    metric_basis = "GAP" if all_have_gap else "PACE"
    eff_paces = [
        float(r["gap_sec_km"] if metric_basis == "GAP" else (r["pace_sec_km"] or r["gap_sec_km"]))
        for r in clean_reps
    ]
    if any(p <= 0 for p in eff_paces):
        return None

    def _fmt_p(sec: float) -> str:
        m = int(sec // 60)
        s = int(round(sec % 60))
        if s == 60:
            m += 1
            s = 0
        return f"{m}:{s:02d}/km"

    def _fmt_d(dur_s: float) -> str:
        sec_i = int(round(dur_s))
        if sec_i >= 60:
            m, s = divmod(sec_i, 60)
            return f"{m}:{s:02d}"
        return f"{sec_i}s"

    rep1 = eff_paces[0]
    last_rep = eff_paces[-1]
    rep1_to_last = ((last_rep - rep1) / rep1) * 100.0
    if len(eff_paces) >= 4:
        first_half = sum(eff_paces[: len(eff_paces) // 2]) / (len(eff_paces) // 2)
        half_to_last = ((last_rep - first_half) / first_half) * 100.0
        fade_pct = round(max(rep1_to_last, half_to_last) if (rep1_to_last > 0 or half_to_last > 0) else rep1_to_last, 1)
    else:
        fade_pct = round(rep1_to_last, 1)

    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    tgt_zone = str(getattr(prescription, "target_zone", "") or "").upper()
    tgt_z_info = z_map.get(tgt_zone) or {}
    tgt_hr_min = float(tgt_z_info["hr_min"]) if "hr_min" in tgt_z_info else None
    z_fast = float(tgt_z_info["pace_fast_sec"]) if tgt_z_info.get("pace_fast_sec") else None
    z_slow = float(tgt_z_info["pace_slow_sec"]) if tgt_z_info.get("pace_slow_sec") else None
    z_mid = ((z_fast + z_slow) / 2.0) if (z_fast and z_slow) else None

    target_pace = float(prescription.target_pace_sec_km) if (prescription and prescription.target_pace_sec_km) else None
    # Compare hot-start against the band midpoint (or explicit prescribed pace), not the zone slow edge.
    if target_pace and z_mid and z_slow and abs(target_pace - z_slow) <= 0.5:
        hot_start_ref = z_mid
    else:
        hot_start_ref = target_pace if (target_pace and target_pace > 0) else z_mid
    hot_start_pct = round(((hot_start_ref - rep1) / hot_start_ref) * 100.0, 1) if (hot_start_ref and hot_start_ref > 0) else None

    hrs = [int(r["avg_hr"]) for r in clean_reps if r.get("avg_hr") is not None]
    avg_work_hr = int(round(sum(hrs) / len(hrs))) if hrs else None

    suggested_action = None
    suggested_tss_scale = None
    suggested_pct_reduction = 0
    if fade_pct > 9.0:
        verdict = "SEVERE_OVERREACH"
        label = "Severe Fade / Overreach"
        suggested_action = "ADJUST_QUALITY_TSS"
        suggested_tss_scale = 0.75
        suggested_pct_reduction = 25
        note = (
            f"Final rep faded {fade_pct:+.1f}% vs opening ({_fmt_p(rep1)} -> {_fmt_p(last_rep)} {metric_basis}). "
            f"Consider trimming next quality session Target TSS by -25%."
        )
    elif fade_pct >= 6.0 or (hot_start_pct is not None and hot_start_pct >= 4.0 and fade_pct >= 5.0):
        verdict = "MODERATE_OVERREACH"
        label = "Positive Fade / Hot Start" if (hot_start_pct is not None and hot_start_pct >= 4.0) else "Moderate Late Fade"
        suggested_action = "ADJUST_QUALITY_TSS"
        suggested_tss_scale = 0.82
        suggested_pct_reduction = 18
        hot_bit = f"Rep 1 started {hot_start_pct:+.1f}% faster than target and faded " if (hot_start_pct is not None and hot_start_pct >= 4.0) else "Splits faded "
        note = f"{hot_bit}{fade_pct:+.1f}% ({_fmt_p(rep1)} -> {_fmt_p(last_rep)} {metric_basis}). Optional: trim next quality TSS -18%."
    elif fade_pct >= 3.5:
        verdict = "MILD_OVERREACH"
        label = "Mild Late Fade"
        suggested_action = "ADJUST_QUALITY_TSS"
        suggested_tss_scale = 0.90
        suggested_pct_reduction = 10
        note = f"Late rep slowed {fade_pct:+.1f}% ({_fmt_p(rep1)} -> {_fmt_p(last_rep)} {metric_basis}). Optional: light -10% next quality TSS trim."
    elif (
        target_pace
        and target_pace > 0
        and all(p >= target_pace * 1.04 for p in eff_paces)
        and (avg_work_hr is None or (tgt_hr_min is not None and avg_work_hr < tgt_hr_min))
    ):
        verdict = "UNDER_PACED"
        label = "Conservative / Under-Paced"
        suggested_action = "REVIEW_CALIBRATION"
        note = (
            f"All {len(clean_reps)} reps stayed >=4% slower than {_fmt_p(target_pace)} ({metric_basis})"
            f"{f' with avg HR {avg_work_hr} bpm below {tgt_zone}' if avg_work_hr and tgt_hr_min else ''}. Review Lab pace/HR calibration if intentional."
        )
    elif fade_pct <= -1.0:
        verdict = "NEGATIVE_SPLIT"
        label = "Strong Negative Split"
        note = f"Finished {abs(fade_pct):.1f}% faster across {len(clean_reps)} {metric_basis} reps ({_fmt_p(rep1)} -> {_fmt_p(last_rep)})."
    else:
        verdict = "EVEN_EXECUTION"
        label = "Controlled Even Splits"
        note = f"Even execution across {len(clean_reps)} reps ({_fmt_p(rep1)} -> {_fmt_p(last_rep)} {metric_basis}, {fade_pct:+.1f}% drift)."

    display_reps = []
    for r, p_val in zip(clean_reps, eff_paces):
        display_reps.append({
            "rep": r["rep"],
            "dur_fmt": _fmt_d(r["duration_sec"]),
            "pace_fmt": _fmt_p(p_val),
            "avg_hr": r["avg_hr"],
        })

    return {
        "rep_count": len(clean_reps),
        "metric_basis": metric_basis,
        "rep1_pace_fmt": _fmt_p(rep1),
        "last_rep_pace_fmt": _fmt_p(last_rep),
        "fade_pct": fade_pct,
        "hot_start_pct": hot_start_pct,
        "avg_work_hr": avg_work_hr,
        "verdict": verdict,
        "label": label,
        "coaching_note": note,
        "suggested_action": suggested_action,
        "suggested_tss_scale": suggested_tss_scale,
        "suggested_pct_reduction": suggested_pct_reduction,
        "reps": display_reps,
    }


def get_active_quality_tss_modifier(
    cfg: EngineConfig,
    ref_day: date,
    activities: Optional[List[SanitizedActivity]] = None,
    zones_info: Optional[dict] = None,
) -> Optional[dict]:
    """
    Returns active one-shot Quality Load Adjustment (`next_quality_tss_modifier`) if not expired
    (>10d old) and not yet consumed by a quality/tempo session strictly after `source_date`.
    """
    mod = normalize_next_quality_tss_modifier(getattr(cfg, "next_quality_tss_modifier", None))
    if not mod:
        return None
    try:
        src_d = date.fromisoformat(mod["source_date"])
    except ValueError:
        return None
    if ref_day < src_d or (ref_day - src_d).days > 10:
        return None

    q_tokens = ("threshold", "vo2", "vo2max", "vo2 max", "interval", "hill", "fartlek", "speed", "speedwork", "race", "time trial", "sustained climb", "downhill conditioning")
    for a in (activities or []):
        if a.sport_type not in VALID_RUN_SPORTS or float(a.duration_min or 0.0) < 12.0:
            continue
        if not (src_d < a.activity_date <= ref_day):
            continue
        nm_clean = strip_phase_tag(a.name).lower()
        easy_named = name_has(nm_clean, *STRICT_EASY_NAME_TOKENS)
        tiz = a.time_in_zones_min or {}
        high_m = sum(float(tiz.get(k, 0.0) or 0.0) for k in HIGH_INTENSITY_ZONE_KEYS) if not a.cadence_lock_flagged else 0.0
        mod_m = float(tiz.get("Z3", 0.0) or 0.0) if not a.cadence_lock_flagged else 0.0
        if (
            a.is_interval_or_race
            or (not easy_named and (name_has(nm_clean, *q_tokens) or name_has(nm_clean, "tempo")))
            or high_m >= 8.0
            or mod_m >= 15.0
        ):
            return None

    return dict(mod)


def _normal_percentile(z: float) -> int:
    """Cumulative normal percentile clamped to [1, 99]."""
    return max(1, min(99, int(round(50.0 * (1.0 + math.erf(z / math.sqrt(2.0)))))))


def _z_histogram_bins(
    z_values: List[float],
    n_bins: int = 12,
    z_min: float = -3.0,
    z_max: float = 3.0,
) -> List[float]:
    """Empirical density histogram normalized against standard normal peak height."""
    if not z_values:
        return []
    counts = [0] * n_bins
    bin_w = (z_max - z_min) / n_bins
    for zv in z_values:
        if z_min <= zv <= z_max:
            bi = min(n_bins - 1, int((zv - z_min) / bin_w))
            counts[bi] += 1
    total = len(z_values)
    std_peak = 0.3989422804  # 1 / sqrt(2 * pi)
    return [
        round(min(1.15, (c / (total * bin_w)) / std_peak), 3)
        for c in counts
    ]


def compute_vitals_distributions(daily_metrics: List[dict], cfg: EngineConfig) -> dict:
    """
    Build personal normal-distribution summaries for Today's vitals (HRV, RHR, Sleep).
    Read-only helper matching compute_daily_metrics windows and Z-score definitions.
    """
    def _empty(unit: str, direction: str, min_base: int, warn_z=None, rest_z=None, warn_val=None, rest_val=None) -> dict:
        return {
            "status": "NO_DATA",
            "unit": unit,
            "direction": direction,
            "current": None,
            "today": None,
            "z": None,
            "today_z": None,
            "percentile": None,
            "baseline_mean": None,
            "baseline_sd": None,
            "ticks": [],
            "bins": [],
            "baseline_n": 0,
            "min_baseline_n": min_base,
            "recent_n": 0,
            "window_days": 60,
            "warn_z": warn_z,
            "rest_z": rest_z,
            "warn_value": warn_val,
            "rest_value": rest_val,
        }

    sleep_warn_val = round(float(cfg.sleep_downgrade_hours), 1)
    sleep_rest_val = round(float(cfg.sleep_rest_hours), 1)

    if not daily_metrics:
        return {
            "hrv": _empty("ms", "higher_better", 14, round(float(cfg.hrv_z_downgrade), 2), round(float(cfg.hrv_z_rest), 2)),
            "rhr": _empty("bpm", "lower_better", 14, round(float(cfg.rhr_z_alert), 2), None),
            "sleep": _empty("h", "higher_better", 7, None, None, sleep_warn_val, sleep_rest_val),
        }

    idx = len(daily_metrics) - 1
    latest = daily_metrics[idx]
    base_slice = daily_metrics[max(0, idx - 66):max(0, idx - 6)]
    recent_slice = daily_metrics[max(0, idx - 6):idx + 1]

    def _pos_finite(v):
        if v is None:
            return None
        fv = float(v)
        return fv if (math.isfinite(fv) and fv > 0.0) else None

    # --- HRV (normal in ln(RMSSD) space, uncoupled 60d baseline, 7d rolling average) ---
    ln_base = [
        math.log(fv)
        for m in base_slice
        if (fv := _pos_finite(m.get("hrv_rmssd"))) is not None
    ]
    hrv_7 = [
        fv
        for m in recent_slice
        if (fv := _pos_finite(m.get("hrv_rmssd"))) is not None
    ]
    ln_7 = [math.log(v) for v in hrv_7]
    _hrv_t = _pos_finite(latest.get("hrv_rmssd"))
    hrv_today = round(_hrv_t, 1) if _hrv_t is not None else None
    hrv_current = round(statistics.mean(hrv_7), 1) if len(hrv_7) >= 3 else None
    hrv_has_base = len(ln_base) >= 14
    hrv_status = str(
        latest.get("hrv_status")
        or ("INSUFFICIENT_7D" if len(ln_7) < 3 else ("INSUFFICIENT_BASELINE" if not hrv_has_base else "OK"))
    )
    if hrv_has_base:
        mu_ln = statistics.mean(ln_base)
        sd_ln = max(statistics.stdev(ln_base), 0.05)
        hrv_base_mean = round(math.exp(mu_ln), 1)
        hrv_ticks = [round(math.exp(mu_ln + k * sd_ln)) for k in (-2, -1, 0, 1, 2)]
        hrv_bins = _z_histogram_bins([(x - mu_ln) / sd_ln for x in ln_base])
        hrv_z = round((statistics.mean(ln_7) - mu_ln) / sd_ln, 2) if (hrv_status == "OK" and len(ln_7) >= 3) else None
        hrv_today_z = round((math.log(hrv_today) - mu_ln) / sd_ln, 2) if hrv_today is not None else None
        hrv_pct = _normal_percentile(hrv_z) if hrv_z is not None else None
    else:
        hrv_base_mean = None
        hrv_ticks = []
        hrv_bins = []
        hrv_z = None
        hrv_today_z = None
        hrv_pct = None

    hrv_dist = {
        "status": hrv_status,
        "unit": "ms",
        "direction": "higher_better",
        "current": hrv_current,
        "today": hrv_today,
        "z": hrv_z,
        "today_z": hrv_today_z,
        "percentile": hrv_pct,
        "baseline_mean": hrv_base_mean,
        "baseline_sd": None,
        "ticks": hrv_ticks,
        "bins": hrv_bins,
        "baseline_n": len(ln_base),
        "min_baseline_n": 14,
        "recent_n": len(ln_7),
        "window_days": 60,
        "warn_z": round(float(cfg.hrv_z_downgrade), 2),
        "rest_z": round(float(cfg.hrv_z_rest), 2),
        "warn_value": None,
        "rest_value": None,
    }

    # --- RHR (normal in bpm space, uncoupled 60d baseline, 7d rolling average) ---
    rhr_base = [
        fv
        for m in base_slice
        if (fv := _pos_finite(m.get("rhr"))) is not None
    ]
    rhr_7 = [
        fv
        for m in recent_slice
        if (fv := _pos_finite(m.get("rhr"))) is not None
    ]
    _rhr_t = _pos_finite(latest.get("rhr"))
    rhr_today = round(_rhr_t, 1) if _rhr_t is not None else None
    rhr_current = round(statistics.mean(rhr_7), 1) if len(rhr_7) >= 3 else None
    rhr_has_base = len(rhr_base) >= 14
    rhr_status = str(
        latest.get("rhr_status")
        or ("INSUFFICIENT_7D" if len(rhr_7) < 3 else ("INSUFFICIENT_BASELINE" if not rhr_has_base else "OK"))
    )
    if rhr_has_base:
        mu_rhr = statistics.mean(rhr_base)
        sd_rhr = max(statistics.stdev(rhr_base), 1.0)
        rhr_base_mean = round(mu_rhr, 1)
        rhr_base_sd = round(sd_rhr, 1)
        rhr_ticks = [int(round(mu_rhr + k * sd_rhr)) if sd_rhr >= 1.5 else round(mu_rhr + k * sd_rhr, 1) for k in (-2, -1, 0, 1, 2)]
        rhr_bins = _z_histogram_bins([(x - mu_rhr) / sd_rhr for x in rhr_base])
        rhr_z = round((statistics.mean(rhr_7) - mu_rhr) / sd_rhr, 2) if (rhr_status == "OK" and len(rhr_7) >= 3) else None
        rhr_today_z = round((rhr_today - mu_rhr) / sd_rhr, 2) if rhr_today is not None else None
        rhr_pct = _normal_percentile(rhr_z) if rhr_z is not None else None
    else:
        rhr_base_mean = None
        rhr_base_sd = None
        rhr_ticks = []
        rhr_bins = []
        rhr_z = None
        rhr_today_z = None
        rhr_pct = None

    rhr_dist = {
        "status": rhr_status,
        "unit": "bpm",
        "direction": "lower_better",
        "current": rhr_current,
        "today": rhr_today,
        "z": rhr_z,
        "today_z": rhr_today_z,
        "percentile": rhr_pct,
        "baseline_mean": rhr_base_mean,
        "baseline_sd": rhr_base_sd,
        "ticks": rhr_ticks,
        "bins": rhr_bins,
        "baseline_n": len(rhr_base),
        "min_baseline_n": 14,
        "recent_n": len(rhr_7),
        "window_days": 60,
        "warn_z": round(float(cfg.rhr_z_alert), 2),
        "rest_z": None,
        "warn_value": None,
        "rest_value": None,
    }

    # --- Sleep (normal in hours space, last night vs prior 60 nights) ---
    sleep_base = [
        fv
        for m in daily_metrics[max(0, idx - 60):idx]
        if (fv := _pos_finite(m.get("sleep_hours"))) is not None
    ]
    _sleep_t = _pos_finite(latest.get("sleep_hours"))
    sleep_today = round(_sleep_t, 1) if _sleep_t is not None else None
    sleep_has_base = len(sleep_base) >= 7
    if sleep_today is None and not sleep_has_base:
        sleep_status = "NO_DATA"
    elif sleep_today is None and sleep_has_base:
        sleep_status = "NO_TODAY"
    elif not sleep_has_base:
        sleep_status = "INSUFFICIENT_BASELINE"
    else:
        sleep_status = "OK"

    if sleep_has_base:
        mu_sl = statistics.mean(sleep_base)
        sd_sl = max(statistics.stdev(sleep_base), 0.25)
        sleep_base_mean = round(mu_sl, 1)
        sleep_base_sd = round(sd_sl, 2)
        sleep_ticks = [round(mu_sl + k * sd_sl, 1) for k in (-2, -1, 0, 1, 2)]
        sleep_bins = _z_histogram_bins([(x - mu_sl) / sd_sl for x in sleep_base])
        sleep_z = round((sleep_today - mu_sl) / sd_sl, 2) if sleep_today is not None else None
        sleep_today_z = sleep_z
        sleep_pct = _normal_percentile(sleep_z) if sleep_z is not None else None
        sleep_warn_z = round((float(cfg.sleep_downgrade_hours) - mu_sl) / sd_sl, 2)
        sleep_rest_z = round((float(cfg.sleep_rest_hours) - mu_sl) / sd_sl, 2)
    else:
        sleep_base_mean = None
        sleep_base_sd = None
        sleep_ticks = []
        sleep_bins = []
        sleep_z = None
        sleep_today_z = None
        sleep_pct = None
        sleep_warn_z = None
        sleep_rest_z = None

    sleep_dist = {
        "status": sleep_status,
        "unit": "h",
        "direction": "higher_better",
        "current": sleep_today,
        "today": sleep_today,
        "z": sleep_z,
        "today_z": sleep_today_z,
        "percentile": sleep_pct,
        "baseline_mean": sleep_base_mean,
        "baseline_sd": sleep_base_sd,
        "ticks": sleep_ticks,
        "bins": sleep_bins,
        "baseline_n": len(sleep_base),
        "min_baseline_n": 7,
        "recent_n": 1 if sleep_today is not None else 0,
        "window_days": 60,
        "warn_z": sleep_warn_z,
        "rest_z": sleep_rest_z,
        "warn_value": sleep_warn_val,
        "rest_value": sleep_rest_val,
    }

    return {"hrv": hrv_dist, "rhr": rhr_dist, "sleep": sleep_dist}
