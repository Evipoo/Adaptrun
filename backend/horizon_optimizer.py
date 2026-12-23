"""
Pure-Python Chained 7-Day Beam-Search Model Predictive Controller (MPC) for AdaptRun.

Jointly optimizes training stimulus, 7-day Open-Meteo WBGT/storm/wind forecasts,
Phase 1 probabilistic injury risk, recovery spacing, and soft-flexible user pins
across Days 0..13 (Window 1: Days 0..6 with weather; Window 2: Days 7..13 neutral).

Zero third-party dependencies — safe for Termux Android home-server deployment.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math
import statistics
from typing import Dict, List, Optional, Set, Tuple

from .config import EngineConfig, RISK_TOLERANCE_PRESETS, normalize_risk_tolerance, resolve_day_constraint
from .injury_risk import evaluate_injury_risk, risk_tolerance_volume_params
from .models import RaceGoal, SanitizedActivity
from .planner import normalize_phase
from .physiology import (
    SIM_RUN_KM_HISTORY_DAYS,
    advance_sim_peak_week,
    last_break_disruption,
    sim_chronic_capacity_ratio,
    sim_load_seed,
    sim_vol_ramp_2w_ratio,
)
from .post_race import LONG_RACE_KM, LongRace, gate_active, gate_days, metric_fields
from .long_run import apply_long_run, long_run_context, reference_from_history
from .selector import (
    EASY_TYPES,
    HARD_OR_LONG_TYPES,
    LONG_TYPES,
    SPEEDWORK_TYPES,
    allocate_day_target_km,
    cap_recovery_long_run_km,
    crowds_out_long_run,
    estimate_workout_load_and_tid,
    evaluate_day_candidates,
    max_session_week_share,
)

# Archetype thermal/storm sensitivity (1.0 = hardest hit by heat/storm)
_WEATHER_SENSITIVITY: Dict[str, float] = {
    "VO2MAX": 1.0,
    "THRESHOLD": 1.0,
    "ASSESSMENT_6M_MAS": 1.0,
    "ASSESSMENT_3K_CS": 1.0,
    "HILL_REPS": 0.95,
    "SUSTAINED_CLIMB": 0.95,
    "DOWNHILL_CONDITIONING": 0.85,
    "TEMPO_Z3": 0.92,
    "RACE_PACE_LONG": 0.95,
    "LONG_RUN": 0.90,
    "B2B_FATIGUE_RUN": 0.90,
    "MEDIUM_LONG_RUN": 0.55,
    "EASY_STRIDES": 0.25,
    "EASY_AEROBIC": 0.15,
    "REST": 0.0,
}

_SHORT_CODES: Dict[str, str] = {
    "REST": "R",
    "EASY_AEROBIC": "E",
    "EASY_STRIDES": "ES",
    "MEDIUM_LONG_RUN": "MLR",
    "TEMPO_Z3": "TMP",
    "HILL_REPS": "HL",
    "SUSTAINED_CLIMB": "CLB",
    "DOWNHILL_CONDITIONING": "DH",
    "THRESHOLD": "T",
    "VO2MAX": "V",
    "LONG_RUN": "LR",
    "RACE_PACE_LONG": "RPL",
    "B2B_FATIGUE_RUN": "B2B",
    "RACE_EXECUTION": "RACE",
    "CALIBRATION_LTHR_30M": "CAL",
    "CALIBRATION_AET_60M": "CAL",
    "ASSESSMENT_6M_MAS": "6mT",
    "ASSESSMENT_3K_CS": "3.2k",
    "COMPLETED_RUN": "DONE",
}

_RECENCY_KEYS = (
    "days_since_hard_or_long",
    "days_since_long_run",
    "days_since_high_intensity",
    "days_since_threshold",
    "days_since_vo2max",
    "days_since_hills",
    "days_since_tempo",
    "days_since_strides",
    "days_since_rest",
    "days_since_mlr",
)


@dataclass(slots=True)
class HorizonStepAction:
    day: date
    day_offset: int
    day_role: str
    max_dur_min: int
    workout_type: str
    est_km: float
    est_dur_min: float
    est_tss: float
    risk_pct: float
    weather_penalty: float
    risk_penalty: float
    step_score: float
    day_weather: Optional[dict]
    locked_kind: Optional[str]
    pin_honored: bool
    allow_lr_week_shift: bool
    day_phase: str
    day_week_km: Optional[float]
    day_week_vert: float
    prev_week_phase: Optional[str]
    hard_blocked_pin: bool = False
    post_risk_pct: float = 0.0
    delta_risk_pct: float = 0.0
    volume_tier: str = "NORMAL"


@dataclass(slots=True)
class HorizonState:
    ctl: float
    atl: float
    mech_hist: Tuple[float, ...]
    vert_hist: Tuple[float, ...]
    loss_hist: Tuple[float, ...]
    tss_hist: Tuple[float, ...]
    hi_km_hist: Tuple[float, ...]
    run_km_hist: Tuple[float, ...]
    max_run_hist: Tuple[float, ...]
    tid_hist: Tuple[Tuple[float, float, float], ...]
    rec: Tuple[int, ...]
    consec_hard: int
    prev_spike_ratio: float
    yesterday_run_km: float
    rtr_active: bool
    rtr_day: int
    rtr_total: int
    rtr_break_type: Optional[str]
    long_race: Optional[LongRace]
    week_monday: date
    week_completed_km: float
    week_long_run_done: bool
    week_speedwork_count: int
    week_mlr_done: bool
    cum_score: float
    actions: Tuple[HorizonStepAction, ...]
    horizon_assessment_done: bool = False


def compute_weather_penalty(
    day_weather: Optional[dict],
    workout_type: str,
    indoor_treadmill: bool = False,
) -> float:
    """Computes continuous WBGT/storm/wind penalty weighted by archetype thermal sensitivity."""
    wt = str(workout_type or "REST").upper()
    if indoor_treadmill or not isinstance(day_weather, dict) or wt == "REST":
        return 0.0
    sens = _WEATHER_SENSITIVITY.get(wt, 0.25)
    if sens <= 0.0:
        return 0.0

    band = str(day_weather.get("wbgt_band") or "").upper()
    lvl = str(day_weather.get("level") or "").upper()
    wbgt_raw = day_weather.get("wbgt_c")
    wbgt_c = float(wbgt_raw) if wbgt_raw is not None else None

    severity = 0.0
    if band == "BLACK" or lvl == "EXTREME" or (wbgt_c is not None and wbgt_c >= 28.0):
        severity = 50.0
    elif band == "RED" or (wbgt_c is not None and wbgt_c >= 25.0):
        severity = 36.0
    elif band == "YELLOW" or (wbgt_c is not None and wbgt_c >= 21.0):
        w_val = wbgt_c if wbgt_c is not None else 22.0
        severity = 12.0 + max(0.0, w_val - 21.0) * 4.0
    elif wbgt_c is not None and wbgt_c > 18.0:
        severity = (wbgt_c - 18.0) * 1.8
    elif lvl == "HOT":
        severity = 28.0

    if bool(day_weather.get("is_heavy_rain_or_storm", False)):
        severity += 34.0
    elif bool(day_weather.get("is_rainy", False)):
        severity += 4.0
    if bool(day_weather.get("is_strong_wind", False)):
        severity += 10.0

    return round(severity * sens, 2)


def _is_weather_stressed(day_weather: Optional[dict], indoor_treadmill: bool = False) -> bool:
    if indoor_treadmill or not isinstance(day_weather, dict):
        return False
    band = str(day_weather.get("wbgt_band") or "").upper()
    lvl = str(day_weather.get("level") or "").upper()
    wbgt_raw = day_weather.get("wbgt_c")
    wbgt_c = float(wbgt_raw) if wbgt_raw is not None else None
    return (
        band in ("RED", "BLACK")
        or lvl == "EXTREME"
        or (wbgt_c is not None and wbgt_c >= 25.0)
        or bool(day_weather.get("is_heavy_rain_or_storm", False))
    )


def _rec_tuple_to_dict(rec_t: Tuple[int, ...]) -> dict:
    return {k: rec_t[i] for i, k in enumerate(_RECENCY_KEYS)}


def _rec_dict_to_tuple(rec_d: dict) -> Tuple[int, ...]:
    defaults = {
        "days_since_hard_or_long": 5,
        "days_since_long_run": 7,
        "days_since_high_intensity": 5,
        "days_since_threshold": 7,
        "days_since_vo2max": 10,
        "days_since_hills": 14,
        "days_since_tempo": 10,
        "days_since_strides": 4,
        "days_since_rest": 3,
        "days_since_mlr": 14,
    }
    return tuple(int(rec_d.get(k, defaults[k])) for k in _RECENCY_KEYS)


def _advance_rec_tuple(rec_t: Tuple[int, ...], wtype: str) -> Tuple[int, ...]:
    """Advances recency counters to tomorrow's frame (matching `periodization._advance_recency`)."""
    wt = str(wtype or "REST").upper()
    d = {k: min(30, rec_t[i] + 1) for i, k in enumerate(_RECENCY_KEYS)}
    if wt == "REST":
        d["days_since_rest"] = 1
    if wt in LONG_TYPES or wt in ("RACE_EXECUTION", "B2B_FATIGUE_RUN", "CALIBRATION_AET_60M"):
        d["days_since_long_run"] = 1
    if wt == "MEDIUM_LONG_RUN":
        d["days_since_mlr"] = 1
    if wt in SPEEDWORK_TYPES or wt in ("RACE_EXECUTION", "CALIBRATION_LTHR_30M", "ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"):
        d["days_since_high_intensity"] = 1
    if wt in ("THRESHOLD", "CALIBRATION_LTHR_30M", "ASSESSMENT_3K_CS"):
        d["days_since_threshold"] = 1
    elif wt in ("VO2MAX", "ASSESSMENT_6M_MAS"):
        d["days_since_vo2max"] = 1
    elif wt in ("HILL_REPS", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING"):
        d["days_since_hills"] = 1
    elif wt == "TEMPO_Z3":
        d["days_since_tempo"] = 1
    elif wt == "EASY_STRIDES":
        d["days_since_strides"] = 1
    d["days_since_hard_or_long"] = min(d["days_since_long_run"], d["days_since_high_intensity"])
    return _rec_dict_to_tuple(d)


def _tid_dict_from_hist(tid_hist: Tuple[Tuple[float, float, float], ...]) -> dict:
    w = tid_hist[-7:]
    l_m = sum(x[0] for x in w)
    m_m = sum(x[1] for x in w)
    h_m = sum(x[2] for x in w)
    tot = l_m + m_m + h_m
    if tot <= 0.0:
        return {"low_min": 0.0, "mod_min": 0.0, "high_min": 0.0, "low_pct": 100.0, "mod_pct": 0.0, "high_pct": 0.0, "total_run_min": 0.0}
    return {
        "low_min": round(l_m, 1),
        "mod_min": round(m_m, 1),
        "high_min": round(h_m, 1),
        "low_pct": round((l_m / tot) * 100.0, 1),
        "mod_pct": round((m_m / tot) * 100.0, 1),
        "high_pct": round((h_m / tot) * 100.0, 1),
        "total_run_min": round(tot, 1),
    }


def _fast_sim_risk_features(
    tss_hist: Tuple[float, ...],
    hi_km_hist: Tuple[float, ...],
    run_km_hist: Tuple[float, ...],
    consec_hard: int,
    max_run_30d_km: float,
    prev_day_km: float,
    prev_spike_ratio: float,
    spike_min_km: float = 10.0,
    recent_disruption: bool = False,
) -> dict:
    """Fast pure-Python Phase 1 feature computation preserving the cold-start `prior_active_days >= 6` guard."""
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


def _pace_for_type(wtype: str, z_map: dict) -> float:
    z2_s = (float(z_map["Z2"]["pace_fast_sec"]) + float(z_map["Z2"]["pace_slow_sec"])) / 2.0 if "Z2" in z_map else 330.0
    z3_s = (float(z_map["Z3"]["pace_fast_sec"]) + float(z_map["Z3"]["pace_slow_sec"])) / 2.0 if "Z3" in z_map else 290.0
    z4_s = (float(z_map["Z4"]["pace_fast_sec"]) + float(z_map["Z4"]["pace_slow_sec"])) / 2.0 if "Z4" in z_map else 260.0
    if wtype in ("THRESHOLD", "VO2MAX", "HILL_REPS", "CALIBRATION_LTHR_30M"):
        return max(180.0, z2_s * 0.55 + z4_s * 0.45)
    if wtype in ("TEMPO_Z3", "RACE_PACE_LONG"):
        return max(180.0, z2_s * 0.65 + z3_s * 0.35)
    return max(180.0, z2_s)


def _estimate_fast_day_load(
    wtype: str,
    max_dur_min: int,
    week_progress: Optional[dict],
    z_map: dict,
    max_single_session_km: Optional[float],
    race_dist_km: Optional[float] = None,
    day_week_vert: float = 0.0,
    recovery_long_run_cap_km: Optional[float] = None,
    max_run_30d_km: Optional[float] = None,
    cfg: Optional[EngineConfig] = None,
) -> Tuple[float, float, float, float, Tuple[float, float, float], float]:
    """Returns (est_dur_min, est_km, est_tss, est_mech, est_tid, est_vert)."""
    wt = str(wtype or "REST").upper()
    if wt in ("REST", "COMPLETED_RUN") or max_dur_min <= 0:
        return 0.0, 0.0, 0.0, 0.0, (0.0, 0.0, 0.0), 0.0
    eff_pace = _pace_for_type(wt, z_map)
    z2_pace = (float(z_map["Z2"]["pace_fast_sec"]) + float(z_map["Z2"]["pace_slow_sec"])) / 2.0 if "Z2" in z_map else 330.0
    if wt == "RACE_EXECUTION" and race_dist_km and race_dist_km > 0:
        est_km = float(race_dist_km)
        est_dur = round((est_km * eff_pace) / 60.0, 0)
    else:
        alloc_raw = allocate_day_target_km(
            wt,
            week_progress,
            max_run_30d_km=max_run_30d_km,
            cfg=cfg,
            z2_pace_sec_km=z2_pace,
        )
        alloc_km = cap_recovery_long_run_km(wt, alloc_raw, recovery_long_run_cap_km)
        if alloc_km is not None and alloc_km > 0:
            est_km = float(alloc_km)
            if max_single_session_km is not None and max_single_session_km > 0:
                est_km = min(est_km, float(max_single_session_km))
            est_dur = min(float(max_dur_min), (est_km * eff_pace) / 60.0)
        else:
            default_dur = {
                "LONG_RUN": 75.0,
                "RACE_PACE_LONG": 95.0,
                "B2B_FATIGUE_RUN": 75.0,
                "MEDIUM_LONG_RUN": 60.0,
                "THRESHOLD": 50.0,
                "VO2MAX": 48.0,
                "TEMPO_Z3": 50.0,
                "HILL_REPS": 48.0,
                "SUSTAINED_CLIMB": 60.0,
                "DOWNHILL_CONDITIONING": 55.0,
                "EASY_STRIDES": 40.0,
                "EASY_AEROBIC": 45.0,
                "CALIBRATION_LTHR_30M": 50.0,
                "CALIBRATION_AET_60M": 75.0,
                "ASSESSMENT_6M_MAS": 36.0,
                "ASSESSMENT_3K_CS": 42.0,
            }.get(wt, 45.0)
            est_dur = min(float(max_dur_min), default_dur)
        est_dur = max(20.0, round(est_dur / 5.0) * 5.0) if max_dur_min >= 20 else float(max_dur_min)
        est_km = round((est_dur * 60.0) / eff_pace, 1)

    est_tss, est_mech, est_tid = estimate_workout_load_and_tid(wt, est_dur)
    est_vert = 0.0
    if day_week_vert and day_week_vert > 0:
        if wt in ("HILL_REPS", "SUSTAINED_CLIMB"):
            est_vert = day_week_vert * 0.35
        elif wt in LONG_TYPES:
            est_vert = day_week_vert * 0.30
    return est_dur, est_km, est_tss, est_mech, est_tid, est_vert


def _build_remaining_roles(d: date, cfg: EngineConfig) -> List[str]:
    wk_sun_rem = 6 - d.weekday()
    return [resolve_day_constraint(cfg, d + timedelta(days=k))["role"] for k in range(wk_sun_rem + 1)]


def _sim_rtr_cap(day_n: int, tot_n: int) -> float:
    return 0.50 if day_n <= max(1, tot_n // 2) else 0.75


def _detect_lr_shift_weeks(
    window_days: List[date],
    weather_by_day: Dict[date, Optional[dict]],
    cfg: EngineConfig,
    indoor_treadmill: bool,
    day0_risk_stressed: bool = False,
    day0_lr_blocked: bool = False,
) -> Set[date]:
    """Determines Mon-Sun weeks where PIN_LONG_RUN soft-shifting is unlocked for weather or risk."""
    shift_weeks: Set[date] = set()
    by_week: Dict[date, List[date]] = {}
    for d in window_days:
        by_week.setdefault(d - timedelta(days=d.weekday()), []).append(d)

    for wk_mon, days in by_week.items():
        pin_days = [
            d for d in days
            if (dc := resolve_day_constraint(cfg, d))["role"] == "PIN_LONG_RUN"
            and int(dc.get("max_duration_min", 0) or 0) >= 60
        ]
        if not pin_days:
            continue
        auto_lr_days = [
            d for d in days
            if (dc := resolve_day_constraint(cfg, d))["role"] == "AUTO"
            and int(dc.get("max_duration_min", 0) or 0) >= 60
        ]
        unlock = False
        for pd in pin_days:
            if pd == window_days[0] and (day0_risk_stressed or day0_lr_blocked):
                unlock = True
                break
            pw = weather_by_day.get(pd)
            if _is_weather_stressed(pw, indoor_treadmill=indoor_treadmill):
                unlock = True
                break
            if not indoor_treadmill and isinstance(pw, dict) and pw.get("wbgt_c") is not None:
                p_wbgt = float(pw["wbgt_c"])
                if p_wbgt >= 24.0:
                    for ad in auto_lr_days:
                        aw = weather_by_day.get(ad)
                        if isinstance(aw, dict) and aw.get("wbgt_c") is not None and float(aw["wbgt_c"]) <= (p_wbgt - 3.0):
                            unlock = True
                            break
            if unlock:
                break
        if unlock:
            shift_weeks.add(wk_mon)
    return shift_weeks


def _phase_specificity_alpha(day_phase: str) -> float:
    """Phase-aware specificity vs. volume-efficiency weight (higher = prioritize specificity over raw km)."""
    bucket, is_deload = normalize_phase(day_phase)
    if is_deload or bucket in ("TAPER", "RECOVERY"):
        return 0.85
    if bucket == "PEAK":
        return 0.70
    if bucket == "BUILD":
        return 0.50
    return 0.25


def _lagrangian_risk_cost(
    post_risk_pct: float,
    delta_risk_pct: float,
    op_ceiling_pct: float,
    caution_pct: float,
    rest_pct: float,
    lambda_risk: float,
    workout_type: str,
    node_risk_pct: float = 0.0,
) -> float:
    """Post-action Lagrangian marginal-risk penalty + chance-constraint barrier."""
    wt = str(workout_type or "REST").upper()
    if wt == "REST":
        return 0.0
    op_excess = max(0.0, post_risk_pct - op_ceiling_pct)
    marginal_cost = lambda_risk * max(0.0, delta_risk_pct)
    if op_excess <= 0.0:
        return round(0.55 * marginal_cost, 2)

    hard = wt in HARD_OR_LONG_TYPES or wt == "MEDIUM_LONG_RUN"

    def caution_cost(risk_pct: float) -> float:
        over = max(0.0, risk_pct - caution_pct)
        if wt == "B2B_FATIGUE_RUN":
            return 4.0 + 0.5 * over  # day 2 of a B2B is allowed under load-only caution
        return 38.0 + 2.0 * over if hard else 4.0 + 0.6 * over

    # Every branch keeps the marginal cost and none is cheaper than the one below it, so for a given
    # starting risk the cost never falls as post-action risk rises.
    if post_risk_pct >= rest_pct:
        return round(marginal_cost + max(80.0, caution_cost(rest_pct)) + (post_risk_pct - rest_pct) * 2.2, 2)
    if post_risk_pct >= caution_pct and (node_risk_pct >= caution_pct or post_risk_pct >= caution_pct + 8.0):
        return round(marginal_cost + caution_cost(post_risk_pct), 2)
    barrier = (0.45 if hard else 0.15) * (op_excess ** 2)
    return round(marginal_cost + min(barrier, caution_cost(post_risk_pct)), 2)


def _risk_penalty(risk_pct: float, caution_pct: float, rest_pct: float, workout_type: str) -> float:
    """Backward-compatible wrapper around `_lagrangian_risk_cost`."""
    return _lagrangian_risk_cost(
        post_risk_pct=risk_pct,
        delta_risk_pct=0.0,
        op_ceiling_pct=caution_pct * 0.88,
        caution_pct=caution_pct,
        rest_pct=rest_pct,
        lambda_risk=1.45,
        workout_type=workout_type,
        node_risk_pct=risk_pct,
    )


def _pick_top_k_diverse(scored: List[dict], max_branch: int = 4) -> List[dict]:
    """Keeps up to `max_branch` candidates ensuring easy/rest, speedwork, and long/MLR/B2B diversity."""
    if len(scored) <= max_branch:
        return list(scored)
    picked: List[dict] = []
    seen: Set[str] = set()

    def _add(item: Optional[dict]):
        if item is not None and item["workout_type"] not in seen and len(picked) < max_branch:
            picked.append(item)
            seen.add(item["workout_type"])

    _add(scored[0])
    _add(next((s for s in scored if s["workout_type"] in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS")), None))
    _add(next((s for s in scored if s["workout_type"] in (EASY_TYPES | {"REST"})), None))
    _add(next((s for s in scored if s["workout_type"] in SPEEDWORK_TYPES), None))
    _add(next((s for s in scored if s["workout_type"] in (LONG_TYPES | {"MEDIUM_LONG_RUN", "B2B_FATIGUE_RUN"})), None))
    for s in scored:
        if len(picked) >= max_branch:
            break
        _add(s)
    return picked


def _build_day_metrics_and_state(
    state: HorizonState,
    d: date,
    day_phase: str,
    day_week_km: Optional[float],
    day_prev_phase: Optional[str],
    week_completed_km: float,
    cfg: EngineConfig,
    base_fatigue_ctx: dict,
    heavy_str_yest: bool,
    is_day0: bool = False,
    day0_metrics_override: Optional[dict] = None,
    day0_state_override: Optional[dict] = None,
    last_disruption: Optional[date] = None,
    long_run: Optional[dict] = None,
    peak_wk_km: float = 0.0,
) -> Tuple[dict, dict, dict]:
    """Constructs (sim_state, sim_today_m, day_wp) for a beam node."""
    eff_chronic_sys = max(state.ctl, cfg.metabolic_chronic_floor)
    sys_acwr = round(state.atl / eff_chronic_sys, 2)
    mech_ac7 = sum(state.mech_hist[-7:]) / 7.0
    mech_ch21 = sum(state.mech_hist[-28:-7]) / 21.0
    mech_acwr = round(mech_ac7 / max(mech_ch21, cfg.mechanical_chronic_floor), 2)
    vert_ac7 = sum(state.vert_hist[-7:]) / 7.0
    vert_ch21 = sum(state.vert_hist[-28:-7]) / 21.0
    vert_acwr = round(vert_ac7 / max(vert_ch21, 35.7), 2)
    loss_ac7 = sum(state.loss_hist[-7:]) / 7.0
    loss_ch21 = sum(state.loss_hist[-28:-7]) / 21.0
    loss_acwr = round(loss_ac7 / max(loss_ch21, 35.7), 2)
    max_run_30d_km = round(max(state.max_run_hist[-30:], default=0.0), 2)

    rem_roles = _build_remaining_roles(d, cfg)
    rem_km = round(max(0.0, float(day_week_km) - week_completed_km), 1) if day_week_km else None
    day_wp = {
        "target_km": round(float(day_week_km), 1) if day_week_km else None,
        "completed_km": round(week_completed_km, 1),
        "remaining_km": rem_km,
        "remaining_roles": rem_roles,
    }
    if is_day0 and day0_metrics_override is not None and day0_state_override is not None:
        return day0_state_override, day0_metrics_override, (day0_state_override.get("week_progress") or day_wp)

    rec_d = _rec_tuple_to_dict(state.rec)
    tid_d = _tid_dict_from_hist(state.tid_hist)
    risk_feats = _fast_sim_risk_features(
        state.tss_hist,
        state.hi_km_hist,
        state.run_km_hist,
        state.consec_hard,
        max_run_30d_km,
        state.yesterday_run_km,
        state.prev_spike_ratio,
        float(getattr(cfg, "single_session_spike_min_km", 10.0)),
        recent_disruption=(
            state.rtr_active
            or gate_active(state.long_race, d)
            or (last_disruption is not None and (d - last_disruption).days <= 27)
        ),
    )
    sim_state = {
        "target_day": d.isoformat(),
        "max_run_30d_km": max_run_30d_km,
        "yesterday_run_km": round(state.yesterday_run_km, 2),
        "prev_week_phase": day_prev_phase,
        "week_progress": day_wp,
        "stimulus_recency": rec_d,
        "tid_7d": tid_d,
        "tid_14d": tid_d,
        "fatigue_context": {
            **base_fatigue_ctx,
            "last_quality_failed": False,
            "hrv_z": 0.0,
            "hrv_cv": 5.5,
            "rhr_z": 0.0,
            "sleep_hours": 7.5,
            "sys_acwr": sys_acwr,
            "mech_acwr": mech_acwr,
            "ctl": round(state.ctl, 1),
            "heavy_strength_yesterday": heavy_str_yest,
            "pa_hr_valid_pct": None,
            "rtr_gate_active": state.rtr_active,
            "post_race_recovery_active": gate_active(state.long_race, d),
            "state_tag": "NORMAL",
            "adaptive_deload_recommended": False,
        },
    }
    if long_run is not None:
        apply_long_run(sim_state, d, long_run, reference_from_history(state.max_run_hist, d, long_run["race_dates"]))
    sim_today_m = {
        "date": d.isoformat(),
        "state_tag": "NORMAL",
        "hrv_z": 0.0,
        "hrv_cv": 5.5,
        "rhr_z": 0.0,
        "sleep_hours": 7.5,
        "sys_acwr": sys_acwr,
        "mech_acwr": mech_acwr,
        "vert_acwr": vert_acwr,
        "loss_acwr": loss_acwr,
        "ctl": round(state.ctl, 1),
        "ctl_ramp_7d": 2.0,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "prior_30d_max_run_km": max_run_30d_km,
        "prior_365d_peak_wk_km": peak_wk_km,
        "chronic_capacity_ratio": sim_chronic_capacity_ratio(state.run_km_hist, peak_wk_km),
        **risk_feats,
        "heavy_strength_yesterday": heavy_str_yest,
        "pa_hr_valid_pct": None,
        "rtr_gate_active": state.rtr_active,
        "rtr_day": state.rtr_day if state.rtr_active else 0,
        "rtr_total_days": state.rtr_total if state.rtr_active else 0,
        "rtr_volume_cap_pct": _sim_rtr_cap(state.rtr_day, state.rtr_total) if state.rtr_active else 1.0,
        "rtr_break_type": state.rtr_break_type if state.rtr_active else None,
        **metric_fields(state.long_race, d),
    }
    return sim_state, sim_today_m, day_wp


def solve_horizon_window(
    initial_state: HorizonState,
    window_days: List[date],
    day_contexts: List[dict],
    weather_by_day: Dict[date, Optional[dict]],
    cfg: EngineConfig,
    zones_info: dict,
    races: Optional[List[RaceGoal]] = None,
    target_race_distance_km: float = 21.1,
    course_profile: str = "FLAT",
    indoor_treadmill: bool = False,
    planned_day0_override: Optional[str] = None,
    locked_day0_type: Optional[str] = None,
    locked_day0_runs: Optional[List[SanitizedActivity]] = None,
    day0_metrics_override: Optional[dict] = None,
    day0_state_override: Optional[dict] = None,
    day0_latest_m_includes_today: bool = False,
    base_fatigue_ctx: Optional[dict] = None,
    next_window_day0_role: Optional[str] = None,
    next_window_day0_weather: Optional[dict] = None,
    beam_width: int = 16,
    max_branch: int = 4,
    is_first_window: bool = True,
    assessment_due_type: Optional[str] = None,
    last_disruption: Optional[date] = None,
) -> HorizonState:
    """Solves a 7-day window via beam search MPC with dominance deduplication."""
    alpha_ctl = 1.0 - math.exp(-1.0 / cfg.tau1_fitness)
    alpha_atl = 1.0 - math.exp(-1.0 / cfg.tau2_fatigue)
    tol_key = normalize_risk_tolerance(getattr(cfg, "risk_tolerance", "NORMAL"))
    preset = RISK_TOLERANCE_PRESETS[tol_key]
    caution_pct = float(preset["caution_pct"])
    rest_pct = float(preset["rest_pct"])
    spike_min_km = float(getattr(cfg, "single_session_spike_min_km", 10.0))
    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    str_dates = set(getattr(cfg, "strength_completed_dates", None) or [])
    races_by_date: Dict[date, List[RaceGoal]] = {}
    for r in (races or []):
        races_by_date.setdefault(r.race_date, []).append(r)

    base_fat = dict(base_fatigue_ctx or {})
    day0_risk_stressed = False
    day0_lr_blocked = False
    if is_first_window and day0_metrics_override is not None and day0_state_override is not None:
        d0_ir = evaluate_injury_risk(day0_metrics_override, [day0_metrics_override], cfg)
        day0_risk_stressed = (d0_ir["severity"] >= 1) or (d0_ir["risk_pct"] >= caution_pct)
        d0_dc = resolve_day_constraint(cfg, window_days[0])
        if d0_dc["role"] == "PIN_LONG_RUN":
            d0_ev = evaluate_day_candidates(
                target_day=window_days[0],
                state_vector=day0_state_override,
                today_metrics=day0_metrics_override,
                recent_metrics=[day0_metrics_override],
                zones_info=zones_info,
                cfg=cfg,
                target_race_distance_km=target_race_distance_km,
                macrocycle_phase=day_contexts[0]["phase"],
                weather_info=weather_by_day.get(window_days[0]),
                planned_override=planned_day0_override,
                week_target_km=day_contexts[0]["week_km"],
                races=races,
                target_vert_m=day_contexts[0]["week_vert"],
                course_profile=course_profile,
                indoor_treadmill=indoor_treadmill,
                prev_week_phase=day_contexts[0]["prev_phase"],
                use_horizon_lookahead=True,
                allow_lr_week_shift=True,
            )
            day0_lr_blocked = all(wt in d0_ev["blocked"] for wt in LONG_TYPES)

    lr_shift_weeks = _detect_lr_shift_weeks(
        window_days=window_days,
        weather_by_day=weather_by_day,
        cfg=cfg,
        indoor_treadmill=indoor_treadmill,
        day0_risk_stressed=day0_risk_stressed,
        day0_lr_blocked=day0_lr_blocked,
    )

    beam: List[HorizonState] = [initial_state]
    offset_base = len(initial_state.actions)

    for step_idx, d in enumerate(window_days):
        d_ctx = day_contexts[step_idx]
        peak_wk_km = float(d_ctx.get("peak_wk_km") or 0.0)
        d_mon = d - timedelta(days=d.weekday())
        day_weather = None if indoor_treadmill else weather_by_day.get(d)
        is_d0 = is_first_window and step_idx == 0
        heavy_str_yest = (d - timedelta(days=1)).isoformat() in str_dates
        allow_lr_shift = d_mon in lr_shift_weeks
        day_races = races_by_date.get(d, [])
        race_dist = float(day_races[0].distance_km) if day_races else None
        day_offset = offset_base + step_idx
        next_beam: List[HorizonState] = []

        for st in beam:
            # Roll Mon-Sun counters
            if d_mon != st.week_monday:
                wk_comp = 0.0
                wk_lr_done = False
                wk_sw_cnt = 0
                wk_mlr_done = False
            else:
                wk_comp = st.week_completed_km
                wk_lr_done = st.week_long_run_done
                wk_sw_cnt = st.week_speedwork_count
                wk_mlr_done = st.week_mlr_done

            sim_state, sim_today_m, day_wp = _build_day_metrics_and_state(
                state=st,
                d=d,
                day_phase=d_ctx["phase"],
                day_week_km=d_ctx["week_km"],
                day_prev_phase=d_ctx["prev_phase"],
                week_completed_km=wk_comp,
                cfg=cfg,
                base_fatigue_ctx=base_fat,
                heavy_str_yest=heavy_str_yest,
                is_day0=is_d0,
                day0_metrics_override=day0_metrics_override,
                day0_state_override=day0_state_override,
                last_disruption=last_disruption,
                long_run=d_ctx.get("long_run"),
                peak_wk_km=peak_wk_km,
            )

            # Locked Day 0 COMPLETED_TODAY fast path
            if is_d0 and locked_day0_runs:
                logged_km = round(sum(float(a.distance_km or 0.0) for a in locked_day0_runs), 1)
                logged_max_km = max((float(a.distance_km or 0.0) for a in locked_day0_runs), default=0.0)
                logged_dur = round(sum(float(a.duration_min or 0.0) for a in locked_day0_runs), 1)
                act_tss = sum(float(a.sanitized_tss or 0.0) for a in locked_day0_runs)
                act_mech = sum(float(a.mechanical_load or 0.0) for a in locked_day0_runs)
                act_vert = sum(float(a.elevation_gain_m or 0.0) for a in locked_day0_runs)
                act_loss = sum(float(a.elevation_loss_m or 0.0) for a in locked_day0_runs)
                n_ctl = st.ctl if day0_latest_m_includes_today else (st.ctl + alpha_ctl * (act_tss - st.ctl))
                n_atl = st.atl if day0_latest_m_includes_today else (st.atl + alpha_atl * (act_tss - st.atl))
                n_mech = st.mech_hist if day0_latest_m_includes_today else (st.mech_hist + (act_mech,))[-28:]
                n_vert = st.vert_hist if day0_latest_m_includes_today else (st.vert_hist + (act_vert,))[-28:]
                n_loss = st.loss_hist if day0_latest_m_includes_today else (st.loss_hist + (act_loss,))[-28:]
                # Infer executed type bucket for weekly flags & 48h spacing
                if logged_max_km >= 18.0:
                    logged_wt = "LONG_RUN"
                elif any(a.is_interval_or_race or float(a.sanitized_tss or 0.0) >= 65.0 for a in locked_day0_runs):
                    logged_wt = "THRESHOLD"
                else:
                    logged_wt = "EASY_AEROBIC"
                n_lr_done = wk_lr_done or (logged_max_km >= 18.0)
                n_rec_done = _advance_rec_tuple(st.rec, logged_wt)
                n_sw_cnt = wk_sw_cnt
                logged_hard = logged_wt == "THRESHOLD" or act_tss >= 75.0
                prior_max_km = max(st.max_run_hist[-30:], default=0.0)
                n_rtr_a, n_rtr_d = st.rtr_active, st.rtr_day
                if n_rtr_a:
                    if n_rtr_d < st.rtr_total:
                        n_rtr_d += 1
                    else:
                        n_rtr_a = False
                dc0 = resolve_day_constraint(cfg, d)
                act = HorizonStepAction(
                    day=d,
                    day_offset=day_offset,
                    day_role=dc0["role"],
                    max_dur_min=int(dc0["max_duration_min"]),
                    workout_type="COMPLETED_RUN",
                    est_km=logged_km,
                    est_dur_min=logged_dur,
                    est_tss=round(act_tss, 1),
                    risk_pct=0.0,
                    weather_penalty=0.0,
                    risk_penalty=0.0,
                    step_score=0.0,
                    day_weather=day_weather,
                    locked_kind="COMPLETED_TODAY",
                    pin_honored=True,
                    allow_lr_week_shift=allow_lr_shift,
                    day_phase=d_ctx["phase"],
                    day_week_km=d_ctx["week_km"],
                    day_week_vert=d_ctx["week_vert"],
                    prev_week_phase=d_ctx["prev_phase"],
                )
                next_beam.append(HorizonState(
                    ctl=n_ctl,
                    atl=n_atl,
                    mech_hist=n_mech,
                    vert_hist=n_vert,
                    loss_hist=n_loss,
                    tss_hist=(st.tss_hist + (act_tss,))[-14:],
                    hi_km_hist=(st.hi_km_hist + (0.0,))[-7:],
                    run_km_hist=(st.run_km_hist + (logged_km,))[-SIM_RUN_KM_HISTORY_DAYS:],
                    max_run_hist=(st.max_run_hist + (logged_max_km,))[-30:],
                    tid_hist=st.tid_hist[-7:],
                    rec=n_rec_done,
                    consec_hard=(st.consec_hard + 1) if logged_hard else 0,
                    prev_spike_ratio=(
                        round(logged_max_km / prior_max_km, 3)
                        if (prior_max_km > 0.0 and logged_max_km > spike_min_km)
                        else 0.0
                    ),
                    yesterday_run_km=logged_km,
                    rtr_active=n_rtr_a,
                    rtr_day=n_rtr_d,
                    rtr_total=st.rtr_total,
                    rtr_break_type=st.rtr_break_type,
                    long_race=st.long_race,
                    week_monday=d_mon,
                    week_completed_km=wk_comp + logged_km,
                    week_long_run_done=n_lr_done,
                    week_speedwork_count=n_sw_cnt,
                    week_mlr_done=wk_mlr_done,
                    cum_score=st.cum_score,
                    actions=st.actions + (act,),
                    horizon_assessment_done=st.horizon_assessment_done,
                ))
                continue

            ev = evaluate_day_candidates(
                target_day=d,
                state_vector=sim_state,
                today_metrics=sim_today_m,
                recent_metrics=[sim_today_m],
                zones_info=zones_info,
                cfg=cfg,
                target_race_distance_km=target_race_distance_km,
                macrocycle_phase=d_ctx["phase"],
                weather_info=day_weather,
                planned_override=planned_day0_override if is_d0 else None,
                week_target_km=d_ctx["week_km"],
                races=races,
                target_vert_m=d_ctx["week_vert"],
                course_profile=course_profile,
                indoor_treadmill=indoor_treadmill,
                prev_week_phase=d_ctx["prev_phase"],
                use_horizon_lookahead=True,
                allow_lr_week_shift=allow_lr_shift,
                assessment_candidate=(assessment_due_type if (is_first_window and assessment_due_type and not st.horizon_assessment_done) else None),
            )
            day_role = ev["day_role"]
            max_dur_min = ev["max_dur_min"]
            locked_kind = ev["locked_kind"]

            if is_d0 and locked_day0_type and locked_kind is None:
                match = next((s for s in ev["scored"] if s["workout_type"] == locked_day0_type), None)
                candidates = [match] if match else [{
                    "workout_type": locked_day0_type,
                    "base_no_pin_score": 40.0,
                    "pin_bonus": 0.0,
                    "score": 40.0,
                    "reasons": ["Locked Day 0"],
                }]
                locked_kind = "LOCKED_DAY0"
            elif locked_kind is not None:
                l_wt = str(ev["locked_type"])
                candidates = [{
                    "workout_type": l_wt,
                    "base_no_pin_score": 100.0,
                    "pin_bonus": 0.0,
                    "score": 100.0,
                    "reasons": [locked_kind],
                }]
            else:
                avail = list(ev["scored"])
                # Prevent duplicate Long Runs in the same Mon-Sun week when soft-pin shift is unlocked
                if wk_lr_done:
                    avail = [s for s in avail if s["workout_type"] not in LONG_TYPES]
                if wk_mlr_done:
                    avail = [s for s in avail if s["workout_type"] != "MEDIUM_LONG_RUN"]
                if not avail:
                    avail = [{"workout_type": "REST", "base_no_pin_score": 20.0, "pin_bonus": 0.0, "score": 20.0, "reasons": ["Fallback rest"]}]
                candidates = _pick_top_k_diverse(avail, max_branch=max_branch)

            # Evaluate base risk & inverse-logit budget once for the node (pre-action)
            node_ir = evaluate_injury_risk(sim_today_m, [sim_today_m], cfg)
            node_risk_pct = float(node_ir["risk_pct"])
            node_budget = node_ir.get("load_budget") or {}
            op_ceiling_pct = float(node_budget.get("operating_ceiling_pct", caution_pct * 0.88))
            rem_logit = float(node_budget.get("remaining_load_logit_budget", 0.0))
            vol_params = risk_tolerance_volume_params(cfg.risk_tolerance)
            lambda_risk = float(vol_params["lambda_risk"])
            alpha_p = _phase_specificity_alpha(d_ctx["phase"])
            _, is_deload_day = normalize_phase(d_ctx["phase"])
            wk_tgt_val = float(d_ctx["week_km"] or 0.0)
            has_adr0009_lr = bool(isinstance(d_ctx.get("long_run"), dict) and d_ctx["long_run"].get("long_run_km"))
            hard_blocked_pin = bool(
                (day_role == "PIN_LONG_RUN" and all(wt in ev["blocked"] for wt in LONG_TYPES))
                or (day_role == "PIN_SPEEDWORK" and all(wt in ev["blocked"] for wt in SPEEDWORK_TYPES))
            )

            max_30d_prev = max(st.max_run_hist[-30:], default=0.0)
            vol_branch_used = False
            expanded_actions: List[Tuple[dict, float, float, float, float, Tuple[float, float, float], float, str]] = []
            for cand in candidates:
                wt = cand["workout_type"]
                est_dur, est_km, est_tss, est_mech, est_tid, est_vert = _estimate_fast_day_load(
                    wt, max_dur_min, day_wp, z_map, ev["max_single_session_km"],
                    race_dist_km=race_dist, day_week_vert=d_ctx["week_vert"],
                    recovery_long_run_cap_km=ev["recovery_long_run_cap_km"],
                    max_run_30d_km=ev["max_run_30d_km_val"], cfg=cfg,
                )
                expanded_actions.append((cand, est_dur, est_km, est_tss, est_mech, est_tid, est_vert, "NORMAL"))
                # Respect ADR-0009 exact planned long_run_km when set
                flex_types = ("EASY_AEROBIC", "MEDIUM_LONG_RUN") if has_adr0009_lr else ("EASY_AEROBIC", "MEDIUM_LONG_RUN", "LONG_RUN")
                if (
                    not vol_branch_used
                    and locked_kind is None
                    and not is_deload_day
                    and wk_tgt_val > 0.0
                    and wt in flex_types
                ):
                    eff_p = _pace_for_type(wt, z_map)
                    if rem_logit > 0.25 and (wk_comp + est_km) < wk_tgt_val:
                        ext_caps = [max_session_week_share(wt) * wk_tgt_val]
                        if max_30d_prev > 0.0:
                            ext_caps.append(1.10 * max_30d_prev)
                        if ev["max_single_session_km"]:
                            ext_caps.append(float(ev["max_single_session_km"]))
                        ext_cap_km = min(ext_caps)
                        ext_dur = min(float(max_dur_min), est_dur + 15.0)
                        ext_km = round((ext_dur * 60.0) / eff_p, 1)
                        if ext_km > ext_cap_km:
                            ext_km = math.floor(ext_cap_km * 10.0) / 10.0
                            ext_dur = float(int((ext_km * eff_p) / 60.0 // 5) * 5)
                        if (
                            ext_dur >= est_dur + 5.0
                            and (wk_comp + ext_km) <= (wk_tgt_val * 1.05)
                            and not crowds_out_long_run(ext_km, day_wp)
                        ):
                            ext_tss, ext_mech, ext_tid = estimate_workout_load_and_tid(wt, ext_dur)
                            expanded_actions.append((cand, ext_dur, ext_km, ext_tss, ext_mech, ext_tid, est_vert, "EXTENDED"))
                            vol_branch_used = True
                    elif node_risk_pct >= op_ceiling_pct * 0.85 and est_dur >= 35.0:
                        trim_dur = max(20.0, float(round((est_dur * 0.75) / 5.0) * 5))
                        if trim_dur <= est_dur - 5.0:
                            trim_km = round((trim_dur * 60.0) / eff_p, 1)
                            trim_tss, trim_mech, trim_tid = estimate_workout_load_and_tid(wt, trim_dur)
                            expanded_actions.append((cand, trim_dur, trim_km, trim_tss, trim_mech, trim_tid, est_vert * 0.75, "TRIMMED"))
                            vol_branch_used = True

            step_recent_disruption = (
                st.rtr_active
                or gate_active(st.long_race, d)
                or (last_disruption is not None and (d - last_disruption).days <= 27)
            )
            for cand, est_dur, est_km, est_tss, est_mech, est_tid, est_vert, vol_tier in expanded_actions:
                wt = cand["workout_type"]
                # Transition state BEFORE scoring so injury risk reflects this candidate's actual load
                if is_d0 and day0_latest_m_includes_today:
                    n_ctl = st.ctl + alpha_ctl * est_tss
                    n_atl = st.atl + alpha_atl * est_tss
                    n_mech = (st.mech_hist[:-1] + (est_mech,)) if st.mech_hist else (est_mech,)
                    n_vert = st.vert_hist
                    n_loss = st.loss_hist
                else:
                    n_ctl = st.ctl + alpha_ctl * (est_tss - st.ctl)
                    n_atl = st.atl + alpha_atl * (est_tss - st.atl)
                    n_mech = (st.mech_hist + (est_mech,))[-28:]
                    n_vert = (st.vert_hist + (est_vert,))[-28:]
                    est_loss = est_vert if wt != "SUSTAINED_CLIMB" else est_vert * 0.5
                    n_loss = (st.loss_hist + (est_loss,))[-28:]

                sim_day_run_km = est_km if wt not in ("REST", "COMPLETED_RUN") else 0.0
                est_tot_z = max(1e-6, est_tid[0] + est_tid[1] + est_tid[2])
                est_hi_km = sim_day_run_km * ((est_tid[1] + est_tid[2]) / est_tot_z) if wt not in ("REST", "COMPLETED_RUN") else 0.0
                n_consec_hard = (st.consec_hard + 1) if (est_hi_km >= 2.0 or wt in SPEEDWORK_TYPES or est_tss >= 75.0) else 0
                n_prev_spike = (
                    round(sim_day_run_km / max_30d_prev, 3)
                    if (max_30d_prev > 0.0 and sim_day_run_km > spike_min_km)
                    else 0.0
                )
                n_tss_hist = (st.tss_hist + (est_tss,))[-14:]
                n_hi_km_hist = (st.hi_km_hist + (est_hi_km,))[-7:]
                n_run_km_hist = (st.run_km_hist + (sim_day_run_km,))[-SIM_RUN_KM_HISTORY_DAYS:]
                n_max_run_hist = (st.max_run_hist + (sim_day_run_km,))[-30:]

                # Post-action marginal risk evaluation (preserves prior_active_days >= 6 guard)
                if wt == "REST":
                    post_risk_pct = node_risk_pct
                    delta_risk_pct = 0.0
                else:
                    post_rf = _fast_sim_risk_features(
                        n_tss_hist,
                        n_hi_km_hist,
                        n_run_km_hist,
                        n_consec_hard,
                        max_30d_prev,
                        sim_day_run_km,
                        st.prev_spike_ratio,
                        spike_min_km=spike_min_km,
                        recent_disruption=step_recent_disruption,
                    )
                    post_sys_acwr = round(n_atl / max(n_ctl, cfg.metabolic_chronic_floor), 2)
                    p_mech_ac7 = sum(n_mech[-7:]) / 7.0
                    p_mech_ch21 = sum(n_mech[-28:-7]) / 21.0
                    post_mech_acwr = round(p_mech_ac7 / max(p_mech_ch21, cfg.mechanical_chronic_floor), 2)
                    post_today_m = {
                        **sim_today_m,
                        **post_rf,
                        "sys_acwr": post_sys_acwr,
                        "mech_acwr": post_mech_acwr,
                    }
                    post_today_m["chronic_capacity_ratio"] = sim_chronic_capacity_ratio(n_run_km_hist, peak_wk_km)
                    post_ir = evaluate_injury_risk(post_today_m, [post_today_m], cfg, planned_type=wt)
                    post_risk_pct = float(post_ir["risk_pct"])
                    delta_risk_pct = round(max(0.0, post_risk_pct - node_risk_pct), 2)

                w_pen = compute_weather_penalty(day_weather, wt, indoor_treadmill=indoor_treadmill)
                r_pen = _lagrangian_risk_cost(
                    post_risk_pct=post_risk_pct,
                    delta_risk_pct=delta_risk_pct,
                    op_ceiling_pct=op_ceiling_pct,
                    caution_pct=caution_pct,
                    rest_pct=rest_pct,
                    lambda_risk=lambda_risk,
                    workout_type=wt,
                    node_risk_pct=node_risk_pct,
                )

                # Regime-aware soft-flexible MPC pin adherence bonus
                day_wx_stressed = _is_weather_stressed(day_weather, indoor_treadmill=indoor_treadmill)
                day_risk_stressed = post_risk_pct >= caution_pct or node_risk_pct >= caution_pct
                mpc_pin_bonus = 0.0
                is_assess = wt in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS")
                if day_role == "PIN_LONG_RUN" and wt in LONG_TYPES:
                    mpc_pin_bonus = 18.0 if allow_lr_shift else 42.0
                elif day_role == "PIN_SPEEDWORK" and (wt in SPEEDWORK_TYPES or is_assess):
                    mpc_pin_bonus = 18.0 if (day_wx_stressed or day_risk_stressed) else 36.0
                elif day_role == "PIN_EASY" and wt in (EASY_TYPES | {"MEDIUM_LONG_RUN"}):
                    mpc_pin_bonus = 22.0

                wk_sw_pen = 18.0 if ((wt in SPEEDWORK_TYPES or is_assess) and wk_sw_cnt >= 2) else 0.0
                d_since_hard = int((sim_state.get("stimulus_recency") or {}).get("days_since_hard_or_long", 5))
                mlr_spacing_pen = 24.0 if (wt == "MEDIUM_LONG_RUN" and d_since_hard < 2) else 0.0
                useful_km = (
                    max(0.0, min(sim_day_run_km, max(0.0, wk_tgt_val * 1.05 - wk_comp)))
                    if wk_tgt_val > 0.0
                    else sim_day_run_km
                )
                vol_bonus = (
                    round(min(5.0, (1.0 - alpha_p) * 0.40 * useful_km), 2)
                    if (wk_tgt_val > 0.0 and d_since_hard >= 2)
                    else 0.0
                )
                step_score = round(
                    float(cand.get("base_no_pin_score", cand["score"]))
                    + mpc_pin_bonus
                    + vol_bonus
                    - w_pen
                    - r_pen
                    - wk_sw_pen
                    - mlr_spacing_pen,
                    2,
                )

                n_rtr_a, n_rtr_d, n_rtr_t = st.rtr_active, st.rtr_day, st.rtr_total
                if n_rtr_a:
                    if n_rtr_d < n_rtr_t:
                        n_rtr_d += 1
                    else:
                        n_rtr_a = False
                n_long_race = st.long_race
                if wt == "RACE_EXECUTION" and race_dist and race_dist >= LONG_RACE_KM:
                    n_long_race = LongRace(d, gate_days(race_dist))

                n_rec = _advance_rec_tuple(st.rec, wt)
                pin_hon = True
                if day_role == "PIN_LONG_RUN" and wt not in LONG_TYPES:
                    pin_hon = False
                elif day_role == "PIN_SPEEDWORK" and wt not in SPEEDWORK_TYPES:
                    pin_hon = False
                elif day_role == "PIN_EASY" and wt not in (EASY_TYPES | {"MEDIUM_LONG_RUN", "REST"}):
                    pin_hon = False

                n_cum = st.cum_score + step_score
                # Small Sunday weekly mileage balance penalty
                if d.weekday() == 6 and d_ctx["week_km"] and d_ctx["week_km"] > 0:
                    vol_err = abs((wk_comp + sim_day_run_km) - float(d_ctx["week_km"]))
                    n_cum -= min(12.0, 0.8 * vol_err)

                act = HorizonStepAction(
                    day=d,
                    day_offset=day_offset,
                    day_role=day_role,
                    max_dur_min=max_dur_min,
                    workout_type=wt,
                    est_km=est_km,
                    est_dur_min=est_dur,
                    est_tss=est_tss,
                    risk_pct=round(node_risk_pct, 1),
                    weather_penalty=w_pen,
                    risk_penalty=round(r_pen, 2),
                    step_score=step_score,
                    day_weather=day_weather,
                    locked_kind=locked_kind,
                    pin_honored=pin_hon,
                    allow_lr_week_shift=allow_lr_shift,
                    day_phase=d_ctx["phase"],
                    day_week_km=d_ctx["week_km"],
                    day_week_vert=d_ctx["week_vert"],
                    prev_week_phase=d_ctx["prev_phase"],
                    hard_blocked_pin=hard_blocked_pin,
                    post_risk_pct=round(post_risk_pct, 1),
                    delta_risk_pct=round(delta_risk_pct, 2),
                    volume_tier=vol_tier,
                )
                next_beam.append(HorizonState(
                    ctl=n_ctl,
                    atl=n_atl,
                    mech_hist=n_mech,
                    vert_hist=n_vert,
                    loss_hist=n_loss,
                    tss_hist=n_tss_hist,
                    hi_km_hist=n_hi_km_hist,
                    run_km_hist=n_run_km_hist,
                    max_run_hist=n_max_run_hist,
                    tid_hist=(st.tid_hist + (est_tid,))[-7:],
                    rec=n_rec,
                    consec_hard=n_consec_hard,
                    prev_spike_ratio=n_prev_spike,
                    yesterday_run_km=sim_day_run_km,
                    rtr_active=n_rtr_a,
                    rtr_day=n_rtr_d,
                    rtr_total=n_rtr_t,
                    rtr_break_type=st.rtr_break_type,
                    long_race=n_long_race,
                    week_monday=d_mon,
                    week_completed_km=wk_comp + sim_day_run_km,
                    week_long_run_done=(wk_lr_done or (wt in LONG_TYPES)),
                    week_speedwork_count=(wk_sw_cnt + (1 if (wt in SPEEDWORK_TYPES or is_assess) else 0)),
                    week_mlr_done=(wk_mlr_done or (wt == "MEDIUM_LONG_RUN")),
                    cum_score=round(n_cum, 3),
                    actions=st.actions + (act,),
                    horizon_assessment_done=(st.horizon_assessment_done or is_assess),
                ))

        # Dominance deduplication: keep top 2 per physiological bucket, then top beam_width overall
        next_beam.sort(key=lambda s: -s.cum_score)
        buckets: Dict[tuple, int] = {}
        pruned: List[HorizonState] = []
        for s in next_beam:
            key = (
                min(2, s.rec[0]),            # days_since_hard_or_long
                0 if s.rec[1] < 5 else 1,    # lr_recency_bucket
                s.week_long_run_done,
                min(2, s.week_speedwork_count),
                min(2, s.consec_hard),
                s.rtr_active or gate_active(s.long_race, d + timedelta(days=1)),
                s.horizon_assessment_done,
            )
            cnt = buckets.get(key, 0)
            if cnt < 2:
                buckets[key] = cnt + 1
                pruned.append(s)
                if len(pruned) >= beam_width:
                    break
        beam = pruned if pruned else next_beam[:beam_width]

    # Cross-window boundary protection: avoid finishing Window 1 Day 6 hard/long
    # immediately before a pinned Window 2 Day 7 Long Run or Speedwork (unless Day 7 itself is weather-stressed).
    if next_window_day0_role in ("PIN_LONG_RUN", "PIN_SPEEDWORK") and not _is_weather_stressed(next_window_day0_weather, indoor_treadmill=indoor_treadmill):
        scored_final: List[HorizonState] = []
        for s in beam:
            adj = -30.0 if s.rec[0] <= 1 else 0.0
            if adj != 0.0:
                s = HorizonState(
                    ctl=s.ctl, atl=s.atl, mech_hist=s.mech_hist, vert_hist=s.vert_hist, loss_hist=s.loss_hist,
                    tss_hist=s.tss_hist, hi_km_hist=s.hi_km_hist, run_km_hist=s.run_km_hist, max_run_hist=s.max_run_hist,
                    tid_hist=s.tid_hist, rec=s.rec, consec_hard=s.consec_hard, prev_spike_ratio=s.prev_spike_ratio,
                    yesterday_run_km=s.yesterday_run_km, rtr_active=s.rtr_active, rtr_day=s.rtr_day, rtr_total=s.rtr_total,
                    rtr_break_type=s.rtr_break_type, long_race=s.long_race,
                    week_monday=s.week_monday, week_completed_km=s.week_completed_km, week_long_run_done=s.week_long_run_done,
                    week_speedwork_count=s.week_speedwork_count, week_mlr_done=s.week_mlr_done,
                    cum_score=round(s.cum_score + adj, 3), actions=s.actions,
                    horizon_assessment_done=s.horizon_assessment_done,
                )
            scored_final.append(s)
        scored_final.sort(key=lambda s: -s.cum_score)
        return scored_final[0]

    beam.sort(key=lambda s: -s.cum_score)
    return beam[0]


def _short_reason_for_source(src: HorizonStepAction, indoor_treadmill: bool) -> str:
    if src.hard_blocked_pin:
        return "safety/readiness gate"
    w = src.day_weather
    if not indoor_treadmill and isinstance(w, dict):
        if w.get("is_heavy_rain_or_storm"):
            return "heavy rain/storm forecast"
        band = str(w.get("wbgt_band") or "").upper()
        lvl = str(w.get("level") or "").upper()
        wbgt_c = w.get("wbgt_c")
        if band in ("RED", "BLACK") or lvl == "EXTREME":
            w_txt = f"{wbgt_c:.1f}°C WBGT" if wbgt_c is not None else band or lvl
            return f"{band or lvl} heat ({w_txt})"
        if wbgt_c is not None and float(wbgt_c) >= 24.0:
            return f"warm forecast ({float(wbgt_c):.1f}°C WBGT)"
    if src.risk_penalty >= 20.0:
        return f"elevated injury risk ({src.risk_pct:.1f}%)"
    return "multi-day spacing & load balance"


def _annotate_horizon_shifts(actions: Tuple[HorizonStepAction, ...], indoor_treadmill: bool) -> Tuple[List[dict], dict]:
    """Builds per-day horizon metadata dicts + Day 0 summary strip & shift narrative."""
    n = len(actions)
    shifted_flags = [False] * n
    shift_reasons: List[Optional[str]] = [None] * n
    shift_from: List[Optional[str]] = [None] * n
    shift_to: List[Optional[str]] = [None] * n

    # Group by Mon-Sun week to pair shifted PIN_LONG_RUN / PIN_SPEEDWORK days with their landing day
    by_week: Dict[date, List[int]] = {}
    for idx, act in enumerate(actions):
        by_week.setdefault(act.day - timedelta(days=act.day.weekday()), []).append(idx)

    for idxs in by_week.values():
        # Long Run pin shifts
        unhonored_lr = [i for i in idxs if actions[i].day_role == "PIN_LONG_RUN" and not actions[i].pin_honored and actions[i].locked_kind is None]
        landed_lr = [i for i in idxs if actions[i].day_role != "PIN_LONG_RUN" and actions[i].workout_type in LONG_TYPES]
        for s_i, t_i in zip(unhonored_lr, landed_lr):
            src, dst = actions[s_i], actions[t_i]
            why = _short_reason_for_source(src, indoor_treadmill)
            w_delta = ""
            if (
                not indoor_treadmill
                and isinstance(src.day_weather, dict)
                and isinstance(dst.day_weather, dict)
                and src.day_weather.get("wbgt_c") is not None
                and dst.day_weather.get("wbgt_c") is not None
            ):
                diff = float(src.day_weather["wbgt_c"]) - float(dst.day_weather["wbgt_c"])
                if diff >= 1.5:
                    w_delta = f" ({diff:.1f}°C cooler)"
            msg_src = f"Rescheduled Long Run from {src.day.strftime('%a')} to {dst.day.strftime('%a')} — {why}{w_delta}."
            msg_dst = f"Rescheduled Long Run from {src.day.strftime('%a')} to {dst.day.strftime('%a')} — {why}{w_delta}."
            shifted_flags[s_i] = True
            shift_reasons[s_i] = msg_src
            shift_to[s_i] = dst.day.isoformat()
            shifted_flags[t_i] = True
            shift_reasons[t_i] = msg_dst
            shift_from[t_i] = src.day.isoformat()

        # Speedwork pin shifts
        unhonored_sw = [i for i in idxs if actions[i].day_role == "PIN_SPEEDWORK" and not actions[i].pin_honored and actions[i].locked_kind is None]
        landed_sw = [i for i in idxs if actions[i].day_role != "PIN_SPEEDWORK" and actions[i].workout_type in SPEEDWORK_TYPES]
        for s_i, t_i in zip(unhonored_sw, landed_sw):
            src, dst = actions[s_i], actions[t_i]
            why = _short_reason_for_source(src, indoor_treadmill)
            w_delta = ""
            if (
                not indoor_treadmill
                and isinstance(src.day_weather, dict)
                and isinstance(dst.day_weather, dict)
                and src.day_weather.get("wbgt_c") is not None
                and dst.day_weather.get("wbgt_c") is not None
            ):
                diff = float(src.day_weather["wbgt_c"]) - float(dst.day_weather["wbgt_c"])
                if diff >= 1.5:
                    w_delta = f" ({diff:.1f}°C cooler)"
            msg = f"Rescheduled {dst.workout_type} from {src.day.strftime('%a')} to {dst.day.strftime('%a')} — {why}{w_delta}."
            shifted_flags[s_i] = True
            shift_reasons[s_i] = msg
            shift_to[s_i] = dst.day.isoformat()
            shifted_flags[t_i] = True
            shift_reasons[t_i] = msg
            shift_from[t_i] = src.day.isoformat()

    seq_7d = [
        {
            "date": act.day.isoformat(),
            "weekday": act.day.strftime("%a"),
            "workout_type": act.workout_type,
            "code": _SHORT_CODES.get(act.workout_type, act.workout_type[:3]),
            "shifted": shifted_flags[i],
            "is_today": (i == 0),
        }
        for i, act in enumerate(actions[:7])
    ]
    any_shift_7d = any(shifted_flags[:7])
    first_shift_reason = next((shift_reasons[i] for i in range(min(7, n)) if shift_reasons[i]), None)
    first_7 = list(actions[:7])
    proj_7d_km = round(sum(float(a.est_km) for a in first_7), 1)
    proj_7d_peak_risk = round(max((float(a.post_risk_pct) for a in first_7), default=0.0), 1)
    tss_7 = [float(a.est_tss) for a in first_7]
    if sum(1 for x in tss_7 if x > 0.0) >= 3:
        proj_7d_monotony = round(min(10.0, statistics.mean(tss_7) / max(statistics.stdev(tss_7), 1.0)), 2)
    else:
        proj_7d_monotony = 0.0
    sum_risk_prob = sum(max(0.0, float(a.post_risk_pct)) / 100.0 for a in first_7)
    vol_per_risk = round(proj_7d_km / max(0.5, sum_risk_prob), 1)
    day0_post_risk = round(float(first_7[0].post_risk_pct), 1) if first_7 else 0.0
    day0_delta_risk = round(float(first_7[0].delta_risk_pct), 2) if first_7 else 0.0
    summary_7d = {
        "optimizer": "beam_search_mpc_7d_chained",
        "horizon_shifted": any_shift_7d,
        "shift_reason": first_shift_reason,
        "sequence_7d": seq_7d,
        "day0_post_risk_pct": day0_post_risk,
        "day0_delta_risk_pct": day0_delta_risk,
        "projected_7d_km": proj_7d_km,
        "projected_7d_peak_risk_pct": proj_7d_peak_risk,
        "projected_7d_monotony": proj_7d_monotony,
        "volume_per_risk_ratio": vol_per_risk,
    }

    per_day: List[dict] = []
    for i, act in enumerate(actions):
        per_day.append({
            "date": act.day.isoformat(),
            "day_offset": act.day_offset,
            "workout_type": act.workout_type,
            "day_role": act.day_role,
            "pin_honored": act.pin_honored,
            "allow_lr_week_shift": act.allow_lr_week_shift,
            "weather_penalty": act.weather_penalty,
            "risk_penalty": act.risk_penalty,
            "risk_pct": act.risk_pct,
            "post_risk_pct": act.post_risk_pct,
            "delta_risk_pct": act.delta_risk_pct,
            "est_km": round(float(act.est_km), 1),
            "est_dur_min": round(float(act.est_dur_min), 1),
            "volume_tier": act.volume_tier,
            "horizon_shifted": shifted_flags[i],
            "shift_reason": shift_reasons[i],
            "shifted_from": shift_from[i],
            "shifted_to": shift_to[i],
            "horizon_meta": {
                **(summary_7d if i == 0 else {"optimizer": "beam_search_mpc_7d_chained"}),
                "horizon_shifted": shifted_flags[i] if i > 0 else any_shift_7d,
                "shift_reason": shift_reasons[i] if i > 0 else first_shift_reason,
                "allow_lr_week_shift": act.allow_lr_week_shift,
                "weather_penalty": act.weather_penalty,
                "risk_penalty": act.risk_penalty,
                "post_risk_pct": act.post_risk_pct,
                "delta_risk_pct": act.delta_risk_pct,
                "volume_tier": act.volume_tier,
                "mpc_target_km": round(float(act.est_km), 1) if act.volume_tier != "NORMAL" else None,
                "mpc_target_dur_min": round(float(act.est_dur_min), 1) if act.volume_tier != "NORMAL" else None,
            },
        })
    return per_day, summary_7d


def solve_14day_horizon(
    today: date,
    zones_info: dict,
    cfg: EngineConfig,
    daily_metrics: List[dict],
    sanitized_activities: List[SanitizedActivity],
    state_vector: dict,
    periodization: Optional[dict],
    macrocycle_phase: str = "Build",
    target_race_distance_km: float = 21.1,
    races: Optional[List[RaceGoal]] = None,
    weather_info: Optional[dict] = None,
    indoor_treadmill: bool = False,
    planned_override: Optional[str] = None,
    locked_day0_type: Optional[str] = None,
    completed_today_runs: Optional[List[SanitizedActivity]] = None,
    beam_width: int = 16,
    max_branch: int = 4,
) -> dict:
    """
    Runs chained 7-day beam-search MPC across Days 0..13:
      - Window 1 (Days 0..6): uses Open-Meteo `forecast_7d` (or `forecast_5d` fallback).
      - Window 2 (Days 7..13): seeded from Window 1 terminal state with neutral weather.
    """
    from .periodization import (
        _classify_activity_zones_min,
        _init_rolling_max_run_hist,
        _init_sim_load_histories,
        _weather_for_horizon_day,
        get_prev_week_phase_for_date,
        get_week_context_for_date,
    )

    upto_dm = [m for m in (daily_metrics or []) if str(m.get("date") or "")[:10] <= today.isoformat()]
    eff_dm = upto_dm if upto_dm else (daily_metrics or [])
    latest_m = eff_dm[-1] if eff_dm else {}
    cur_ctl = float(latest_m.get("ctl", 50.0))
    cur_atl = float(latest_m.get("atl", cur_ctl))

    mech_hist = [float(m.get("mechanical_load", 0.0)) for m in eff_dm[-28:]]
    mech_pad = (
        round(max(float(cfg.mechanical_chronic_floor), cur_ctl * 0.65), 1)
        if (len(eff_dm) < 14 and cur_ctl >= 25.0)
        else 0.0
    )
    while len(mech_hist) < 28:
        mech_hist.insert(0, mech_pad)
    vert_hist = [float(m.get("elevation_gain_m", 0.0)) for m in eff_dm[-28:]]
    while len(vert_hist) < 28:
        vert_hist.insert(0, 0.0)
    loss_hist = [float(m.get("elevation_loss_m", 0.0)) for m in eff_dm[-28:]]
    while len(loss_hist) < 28:
        loss_hist.insert(0, 0.0)

    acts_by_day: Dict[date, List[SanitizedActivity]] = {}
    for a in (sanitized_activities or []):
        acts_by_day.setdefault(a.activity_date, []).append(a)
    max_run_hist = _init_rolling_max_run_hist(today, acts_by_day, state_vector)
    tss_hist, hi_km_hist, run_km_hist = _init_sim_load_histories(today, acts_by_day, zones_info)

    tid_list: List[Tuple[float, float, float]] = []
    for back in range(7, 0, -1):
        d_prev = today - timedelta(days=back)
        l_m = m_m = h_m = 0.0
        for a in acts_by_day.get(d_prev, []):
            al, am, ah = _classify_activity_zones_min(a, zones_info)
            l_m += al
            m_m += am
            h_m += ah
        tid_list.append((l_m, m_m, h_m))

    last_disruption = last_break_disruption(eff_dm)
    seed_consec_hard, seed_spike_ratio, peak_wk_km = sim_load_seed(eff_dm, today)
    init_wp = state_vector.get("week_progress") or {}
    wk_comp_init = float(init_wp.get("completed_km", 0.0))
    init_state = HorizonState(
        ctl=cur_ctl,
        atl=cur_atl,
        mech_hist=tuple(mech_hist[-28:]),
        vert_hist=tuple(vert_hist[-28:]),
        loss_hist=tuple(loss_hist[-28:]),
        tss_hist=tuple(tss_hist[-14:]),
        hi_km_hist=tuple(hi_km_hist[-7:]),
        run_km_hist=tuple(run_km_hist),
        max_run_hist=tuple(max_run_hist[-30:]),
        tid_hist=tuple(tid_list[-7:]),
        rec=_rec_dict_to_tuple(state_vector.get("stimulus_recency") or {}),
        consec_hard=seed_consec_hard,
        prev_spike_ratio=seed_spike_ratio,
        yesterday_run_km=float(state_vector.get("yesterday_run_km") or 0.0),
        rtr_active=bool(latest_m.get("rtr_gate_active", False)),
        rtr_day=int(latest_m.get("rtr_day", 0) or 0),
        rtr_total=int(latest_m.get("rtr_total_days", 0) or 0),
        rtr_break_type=latest_m.get("rtr_break_type"),
        long_race=LongRace.from_metrics(latest_m, today),
        week_monday=today - timedelta(days=today.weekday()),
        week_completed_km=wk_comp_init,
        week_long_run_done=(int((state_vector.get("stimulus_recency") or {}).get("days_since_long_run", 7)) < (today.weekday() + 1)),
        week_speedwork_count=0,
        week_mlr_done=(int((state_vector.get("stimulus_recency") or {}).get("days_since_mlr", 14)) < (today.weekday() + 1)),
        cum_score=0.0,
        actions=(),
    )

    days_14 = [today + timedelta(days=i) for i in range(14)]
    ctx_14 = []
    for i, d in enumerate(days_14):
        # Weeks entering the peak window during the next 14 days are already fully logged.
        peak_wk_km = advance_sim_peak_week(peak_wk_km, run_km_hist[: i + 7] + [0.0] * 28)
        ph, wk_km, wk_vert = get_week_context_for_date(d, periodization, fallback_phase=macrocycle_phase, fallback_km=None)
        prev_ph = get_prev_week_phase_for_date(d, periodization)
        ctx_14.append({"phase": ph, "week_km": wk_km, "week_vert": wk_vert, "prev_phase": prev_ph,
                       "long_run": long_run_context(d, periodization), "peak_wk_km": peak_wk_km})

    weather_by_day: Dict[date, Optional[dict]] = {}
    if not indoor_treadmill and isinstance(weather_info, dict):
        for i, d in enumerate(days_14[:7]):
            weather_by_day[d] = _weather_for_horizon_day(weather_info, d, fallback_top_level=(i == 0))

    c_prof = (periodization or {}).get("target_race_course_profile", "FLAT")
    day7_role = resolve_day_constraint(cfg, days_14[7])["role"]
    ar_info = state_vector.get("assessment_readiness") if isinstance(state_vector, dict) else None
    assess_due = ar_info.get("recommended_type") if (isinstance(ar_info, dict) and ar_info.get("due")) else None
    win1_state = solve_horizon_window(
        initial_state=init_state,
        window_days=days_14[:7],
        day_contexts=ctx_14[:7],
        weather_by_day=weather_by_day,
        cfg=cfg,
        zones_info=zones_info,
        races=races,
        target_race_distance_km=target_race_distance_km,
        course_profile=c_prof,
        indoor_treadmill=indoor_treadmill,
        planned_day0_override=planned_override,
        locked_day0_type=locked_day0_type,
        locked_day0_runs=completed_today_runs,
        day0_metrics_override=latest_m if latest_m else None,
        day0_state_override=state_vector,
        day0_latest_m_includes_today=(str(latest_m.get("date") or "") == today.isoformat()),
        base_fatigue_ctx=state_vector.get("fatigue_context"),
        next_window_day0_role=day7_role,
        next_window_day0_weather=None,
        beam_width=beam_width,
        max_branch=max_branch,
        is_first_window=True,
        assessment_due_type=assess_due,
        last_disruption=last_disruption,
    )

    win2_state = solve_horizon_window(
        initial_state=win1_state,
        window_days=days_14[7:14],
        day_contexts=ctx_14[7:14],
        weather_by_day={},
        cfg=cfg,
        zones_info=zones_info,
        races=races,
        target_race_distance_km=target_race_distance_km,
        course_profile=c_prof,
        indoor_treadmill=indoor_treadmill,
        base_fatigue_ctx=state_vector.get("fatigue_context"),
        beam_width=beam_width,
        max_branch=max_branch,
        is_first_window=False,
        last_disruption=last_disruption,
    )

    per_day, summary_7d = _annotate_horizon_shifts(win2_state.actions, indoor_treadmill=indoor_treadmill)
    if latest_m:
        day0_ir = evaluate_injury_risk(latest_m, [latest_m], cfg)
        summary_7d["risk_budget"] = dict(day0_ir.get("load_budget") or {})
        if per_day and isinstance(per_day[0].get("horizon_meta"), dict):
            per_day[0]["horizon_meta"]["risk_budget"] = summary_7d["risk_budget"]
    else:
        summary_7d["risk_budget"] = {}
    return {
        "days": per_day,
        "summary_7d": summary_7d,
        "terminal_state": win2_state,
        "total_score": win2_state.cum_score,
    }
