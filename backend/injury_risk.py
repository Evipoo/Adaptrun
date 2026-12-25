"""Pure-Python probabilistic injury-risk evaluator (Phase 1).

Loads offline-calibrated cohort priors from `backend/priors/injury_risk_priors.json`
(Lövdal et al. 2021 DataverseNL fit + Frandsen et al. 2025 BJSM single-session spike
log-HRR knots + literature biometric/neuromuscular priors) and evaluates a continuous
7-day overload/injury probability bounded by the athlete's 5-level `risk_tolerance`.

Uses Python standard library only (Termux-compatible).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Dict, List, Optional

from .config import EngineConfig, RISK_TOLERANCE_PRESETS, normalize_risk_tolerance
from .models import FEEL_SCALE_1_5, SUBJECTIVE_SCALE_1_4

PRIORS_PATH = Path(__file__).resolve().parent / "priors" / "injury_risk_priors.json"

REQUIRED_PRIOR_FEATURES = frozenset({
    "high_intensity_share_7d",
    "foster_monotony_7d",
    "consecutive_hard_days",
    "vol_ramp_2w_ratio",
    "chronic_capacity_ratio",
    "subjective_distress_score",
    "hrv_z",
    "hrv_cv",
    "rhr_z",
    "sleep_deficit_h",
    "pa_hr_excess",
    "cardiac_cost_elevated",
    "heavy_strength_yesterday",
})

RISK_TOLERANCE_VOLUME_PARAMS: Dict[str, dict] = {
    "VERY_LOW": {
        "operating_ceiling_ratio": 0.88,
        "frandsen_max_ratio": 1.08,
    },
    "LOW": {
        "operating_ceiling_ratio": 0.88,
        "frandsen_max_ratio": 1.10,
    },
    "NORMAL": {
        "operating_ceiling_ratio": 0.88,
        "frandsen_max_ratio": 1.15,
    },
    "HIGH": {
        "operating_ceiling_ratio": 0.88,
        "frandsen_max_ratio": 1.18,
    },
    "VERY_HIGH": {
        "operating_ceiling_ratio": 0.88,
        "frandsen_max_ratio": 1.22,
    },
}


def risk_tolerance_volume_params(risk_tolerance: Optional[str]) -> dict:
    """Return volume-efficiency parameters for a risk_tolerance preset or alias."""
    return dict(RISK_TOLERANCE_VOLUME_PARAMS[normalize_risk_tolerance(risk_tolerance)])

QUALITY_TYPES = frozenset({
    "THRESHOLD",
    "VO2MAX",
    "HILL_REPS",
    "TEMPO_Z3",
    "RACE_PACE_LONG",
    "SUSTAINED_CLIMB",
    "DOWNHILL_CONDITIONING",
    "CALIBRATION_LTHR_30M",
})

_PRIORS_CACHE: Optional[dict] = None


def load_injury_risk_priors(path: Optional[Path] = None) -> dict:
    """Load, validate, and cache injury-risk priors JSON."""
    global _PRIORS_CACHE
    if path is None and _PRIORS_CACHE is not None:
        return _PRIORS_CACHE
    target = path or PRIORS_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    feats = data.get("features")
    if not isinstance(feats, dict):
        raise ValueError(f"Invalid injury-risk priors at {target}: 'features' must be a mapping")
    missing = REQUIRED_PRIOR_FEATURES - set(feats.keys())
    if missing:
        raise ValueError(
            f"Invalid injury-risk priors at {target}: missing required feature(s): {', '.join(sorted(missing))}"
        )
    if path is None:
        _PRIORS_CACHE = data
    return data


def _sigmoid(x: float) -> float:
    if x >= 35.0:
        return 1.0 - 1e-15
    if x <= -35.0:
        return 1e-15
    return 1.0 / (1.0 + math.exp(-x))


def _interp_frandsen_log_odds(spike_ratio: float, knots: list) -> float:
    """Piecewise-linear interpolation of Frandsen (2025) log-HRR knots."""
    if not knots:
        return 0.0
    r = float(spike_ratio)
    if r <= float(knots[0][0]):
        return float(knots[0][1])
    for i in range(1, len(knots)):
        x0, y0 = float(knots[i - 1][0]), float(knots[i - 1][1])
        x1, y1 = float(knots[i][0]), float(knots[i][1])
        if r <= x1:
            t = (r - x0) / max(1e-9, x1 - x0)
            return y0 + t * (y1 - y0)
    return float(knots[-1][1])


def _subjective_score_from_metrics(today_metrics: dict, cfg: EngineConfig) -> float:
    """Normalized 0.0..1.0 subjective wellness distress score (feel 1-5, other fields 1-4)."""
    raw = today_metrics.get("subjective_distress_score")
    if raw is not None:
        try:
            return max(0.0, min(1.0, float(raw)))
        except (TypeError, ValueError):
            pass

    sleep_h = today_metrics.get("sleep_hours")
    sleep_flagged = sleep_h is not None and float(sleep_h) < float(cfg.sleep_downgrade_hours)
    scores: List[float] = []
    for key in ("soreness", "fatigue", "mood"):
        v = today_metrics.get(key)
        if v is not None:
            try:
                iv = int(v)
                if iv in SUBJECTIVE_SCALE_1_4:
                    scores.append(SUBJECTIVE_SCALE_1_4[iv])
            except (TypeError, ValueError):
                pass
    feel_val = today_metrics.get("feel")
    if feel_val is not None:
        try:
            iv = int(feel_val)
            if iv in FEEL_SCALE_1_5:
                scores.append(FEEL_SCALE_1_5[iv])
        except (TypeError, ValueError):
            pass
    sq_val = today_metrics.get("sleep_quality")
    if sq_val is not None and not sleep_flagged:
        try:
            iv = int(sq_val)
            if iv in SUBJECTIVE_SCALE_1_4:
                scores.append(SUBJECTIVE_SCALE_1_4[iv])
        except (TypeError, ValueError):
            pass
    return max(scores) if scores else 0.0


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _feature_delta(spec: dict, value: float) -> float:
    center = float(spec["center"])
    scale = max(1e-6, float(spec["scale"]))
    weight = float(spec["weight"])
    raw = (value - center) / scale
    if spec.get("excess_only", True):
        raw = max(0.0, raw)
    delta = raw * weight
    return _clamp(delta, float(spec.get("clip_min", -2.0)), float(spec.get("clip_max", 2.0)))


def evaluate_injury_risk(
    today_metrics: dict,
    recent_metrics: Optional[List[dict]],
    cfg: EngineConfig,
    *,
    planned_type: Optional[str] = None,
) -> dict:
    """Evaluate continuous 7-day overuse/overload injury risk and readiness severity.

    Returns:
        dict with keys: risk_pct, prob_7d, band, severity, hard_override,
        hard_override_reason, risk_tolerance, caution_threshold_pct,
        rest_threshold_pct, limited_biometrics, drivers, triggers, notes.
    """
    priors = load_injury_risk_priors()
    base_log_odds = float(priors["base_log_odds"])
    feats: Dict[str, dict] = priors["features"]
    knots = priors.get("frandsen_spike_knots", [])

    tol_key = normalize_risk_tolerance(getattr(cfg, "risk_tolerance", "NORMAL"))
    preset = RISK_TOLERANCE_PRESETS[tol_key]
    caution_pct = float(preset["caution_pct"])
    rest_pct = float(preset["rest_pct"])

    recent = recent_metrics if recent_metrics else [today_metrics]
    state_tag = str(today_metrics.get("state_tag", "NORMAL") or "NORMAL").upper()
    hrv_status = today_metrics.get("hrv_status")
    hrv_ok = (hrv_status == "OK") if hrv_status is not None else (today_metrics.get("hrv_z") is not None)
    hrv_z = float(today_metrics.get("hrv_z") or 0.0) if hrv_ok else 0.0
    hrv_cv = float(today_metrics.get("hrv_cv") or 0.0) if hrv_ok else 0.0
    rhr_status = today_metrics.get("rhr_status")
    rhr_ok = (rhr_status == "OK") if rhr_status is not None else (today_metrics.get("rhr_z") is not None)
    rhr_z = float(today_metrics.get("rhr_z") or 0.0) if rhr_ok else 0.0
    sleep_raw = today_metrics.get("sleep_hours")
    sleep_h = float(sleep_raw) if sleep_raw is not None else None

    # 1. Hard non-negotiable safety overrides (independent of risk_tolerance)
    hard_override = False
    hard_reasons: List[str] = []
    if state_tag in ("INJURY", "ILLNESS"):
        hard_override = True
        hard_reasons.append(f"Explicit state tag active: {state_tag}. Mandatory rest/rehab protocol.")
    if hrv_ok and hrv_z <= float(cfg.hrv_z_rest):
        hard_override = True
        hard_reasons.append(f"Critical HRV Z-score ({hrv_z:.2f} <= {cfg.hrv_z_rest}).")
    if sleep_h is not None and sleep_h <= float(cfg.sleep_rest_hours):
        hard_override = True
        hard_reasons.append(f"Severe sleep deficit ({sleep_h:.1f}h <= {cfg.sleep_rest_hours}h). Mandatory recovery.")
    if (
        bool(today_metrics.get("post_race_recovery_active", False))
        and float(today_metrics.get("post_race_volume_cap_pct", 1.0)) <= 0.0
    ):
        hard_override = True
        pr_day = int(today_metrics.get("post_race_day", 0))
        pr_tot = int(today_metrics.get("post_race_total_days", 0))
        hard_reasons.append(f"Post-Race Recovery Gate mandatory rest (Day {pr_day}/{pr_tot}).")

    hard_override_reason = "; ".join(hard_reasons) if hard_reasons else None

    # Detect cold-start / sparse biometrics
    limited_biometrics = (
        (not hrv_ok or (today_metrics.get("hrv_rmssd") is None and hrv_z == 0.0))
        and sleep_h is None
    )

    # 2. Extract continuous features & compute log-odds contributions
    contributions: List[dict] = []

    def _add(key: str, label: str, domain: str, delta_logit: float, detail: str) -> None:
        if abs(delta_logit) > 1e-6:
            contributions.append({
                "key": key,
                "label": label,
                "domain": domain,
                "delta_logit": delta_logit,
                "detail": detail,
            })

    # 2a. Frandsen (2025) single-session spike ratio (48h acute window)
    spike_ratio = today_metrics.get("recent_spike_ratio")
    if spike_ratio is None:
        spike_ratio = today_metrics.get("single_session_spike_ratio")
    if spike_ratio is None:
        prior_max = float(today_metrics.get("prior_30d_max_run_km") or 0.0)
        today_max = float(today_metrics.get("today_max_run_km") or 0.0)
        if prior_max > 0.0 and (today_max - prior_max) >= 2.0:
            spike_ratio = today_max / prior_max
        elif today_metrics.get("long_run_spike_exceeded") or today_metrics.get("long_run_spike_recent"):
            spike_ratio = 1.0 + float(getattr(cfg, "single_session_spike_pct", 0.15)) + 0.05
        else:
            spike_ratio = 1.0
    spike_ratio_f = max(0.0, float(spike_ratio))
    spike_delta = _interp_frandsen_log_odds(spike_ratio_f, knots)
    _add(
        "single_session_spike",
        "Single-Session Spike",
        "load",
        spike_delta,
        f"{spike_ratio_f:.2f}x 30d longest run",
    )

    # 2b. Lövdal-fitted load & monotony features
    hi_share = float(today_metrics.get("high_intensity_share_7d") or 0.0)
    if hi_share > 0.0:
        spec = feats["high_intensity_share_7d"]
        _add(
            "high_intensity_share_7d",
            spec["label"],
            spec["domain"],
            _feature_delta(spec, hi_share),
            f"{hi_share * 100.0:.0f}% Z3-Z5 share (7d)",
        )

    monotony = float(today_metrics.get("foster_monotony_7d") or 0.0)
    if monotony > 0.0:
        spec = feats["foster_monotony_7d"]
        _add(
            "foster_monotony_7d",
            spec["label"],
            spec["domain"],
            _feature_delta(spec, monotony),
            f"Monotony {monotony:.2f} (7d)",
        )

    consec_hard = float(today_metrics.get("consecutive_hard_days") or 0.0)
    if consec_hard > 0.0:
        spec = feats["consecutive_hard_days"]
        _add(
            "consecutive_hard_days",
            spec["label"],
            spec["domain"],
            _feature_delta(spec, consec_hard),
            f"{int(round(consec_hard))} consecutive hard day(s)",
        )

    vol_ramp_ratio = today_metrics.get("vol_ramp_2w_ratio")
    if vol_ramp_ratio is None:
        vol_ramp_ratio = 1.30 if today_metrics.get("vol_ramp_exceeded") else 1.0
    vol_ramp_f = float(vol_ramp_ratio)
    if vol_ramp_f > 0.0:
        spec = feats["vol_ramp_2w_ratio"]
        _add(
            "vol_ramp_2w_ratio",
            spec["label"],
            spec["domain"],
            _feature_delta(spec, vol_ramp_f),
            f"{(vol_ramp_f - 1.0) * 100.0:+.0f}% vs prior 14d",
        )

    # 2b-ii. Chronic tissue-capacity guardrail (prevents ratio-only Goodhart compounding)
    chronic_cap_raw = today_metrics.get("chronic_capacity_ratio")
    if chronic_cap_raw is not None:
        chronic_cap_f = max(0.0, float(chronic_cap_raw))
        spec = feats["chronic_capacity_ratio"]
        _add(
            "chronic_capacity_ratio",
            spec["label"],
            spec["domain"],
            _feature_delta(spec, chronic_cap_f),
            f"{chronic_cap_f:.2f}x 365d weekly peak",
        )

    # 2c. Subjective wellness distress
    subj_score = _subjective_score_from_metrics(today_metrics, cfg)
    if subj_score > 0.0:
        spec = feats["subjective_distress_score"]
        _add(
            "subjective_distress_score",
            spec["label"],
            spec["domain"],
            _feature_delta(spec, subj_score),
            f"Subjective distress {subj_score:.2f}/1.0",
        )

    # 2d. Biometric readiness (keyed on baseline sufficiency status; gracefully 0 when insufficient)
    if hrv_ok and hrv_z != 0.0:
        spec = feats["hrv_z"]
        center = float(spec["center"])
        if hrv_z < center:
            delta_hrv = _clamp(((center - hrv_z) / float(spec["scale"])) * float(spec["weight"]), 0.0, float(spec["clip_max"]))
            _add("hrv_z", spec["label"], spec["domain"], delta_hrv, f"HRV Z {hrv_z:+.2f}")
        elif hrv_z > 0.50:
            relief = -min(abs(float(spec.get("protective_min", -0.20))), (hrv_z - 0.50) * 0.20)
            _add("hrv_z", spec["label"], spec["domain"], relief, f"HRV Z {hrv_z:+.2f} (fresh)")

    if hrv_ok and hrv_cv > 0.0 and hrv_z < 0.0:
        spec = feats["hrv_cv"]
        cv_center = max(float(spec["center"]), float(cfg.hrv_cv_alert) - 0.5)
        if hrv_cv > cv_center:
            delta_cv = _clamp(((hrv_cv - cv_center) / float(spec["scale"])) * float(spec["weight"]), 0.0, float(spec["clip_max"]))
            _add("hrv_cv", spec["label"], spec["domain"], delta_cv, f"HRV CV {hrv_cv:.1f}%")

    if rhr_ok and rhr_z > 0.0:
        spec = feats["rhr_z"]
        rhr_center = min(float(spec["center"]), float(cfg.rhr_z_alert))
        if rhr_z > rhr_center:
            delta_rhr = _clamp(((rhr_z - rhr_center) / float(spec["scale"])) * float(spec["weight"]), 0.0, float(spec["clip_max"]))
            _add("rhr_z", spec["label"], spec["domain"], delta_rhr, f"RHR Z +{rhr_z:.2f}")

    if sleep_h is not None:
        sleep_target = max(6.0, float(cfg.sleep_downgrade_hours) + 1.0)
        sleep_deficit = max(0.0, sleep_target - sleep_h)
        if sleep_deficit > 0.0:
            spec = feats["sleep_deficit_h"]
            _add(
                "sleep_deficit_h",
                spec["label"],
                spec["domain"],
                _feature_delta(spec, sleep_deficit),
                f"{sleep_h:.1f}h sleep",
            )

    recent_pahr = [
        float(m["pa_hr_valid_pct"])
        for m in recent[-3:]
        if m.get("pa_hr_valid_pct") is not None
    ]
    if recent_pahr:
        max_pahr = max(recent_pahr)
        pahr_excess = max(0.0, max_pahr - float(cfg.pa_hr_decoupling_alert))
        if pahr_excess > 0.0:
            spec = feats["pa_hr_excess"]
            _add(
                "pa_hr_excess",
                spec["label"],
                spec["domain"],
                _feature_delta(spec, pahr_excess),
                f"Pa:Hr drift {max_pahr:.1f}%",
            )
    elif bool(today_metrics.get("cardiac_cost_elevated", False)):
        spec = feats["cardiac_cost_elevated"]
        cc_thresh = float(getattr(cfg, "cardiac_cost_drift_ratio", 1.22))
        cc_ratio_raw = today_metrics.get("cardiac_cost_ratio")
        cc_w = float(spec["weight"])
        if cc_ratio_raw is not None:
            cc_ratio_f = float(cc_ratio_raw)
            cc_delta = _clamp(((cc_ratio_f - cc_thresh) / 0.25) * cc_w, 0.35 * cc_w, cc_w)
            cc_detail = f"HR/Pace load {cc_ratio_f:.2f}x baseline (thresh {cc_thresh:.2f}x)"
        else:
            cc_delta = cc_w
            cc_detail = f"HR/Pace load >= {cc_thresh:.2f}x baseline"
        _add(
            "cardiac_cost_elevated",
            spec["label"],
            spec["domain"],
            cc_delta,
            cc_detail,
        )

    # 2e. Lower-body strength in last 24h (neuromuscular interference before quality sessions)
    if (
        bool(today_metrics.get("heavy_strength_yesterday", False))
        and bool(getattr(cfg, "enable_heavy_strength_guard", True))
        and (planned_type is None or str(planned_type).upper() in QUALITY_TYPES)
    ):
        spec = feats["heavy_strength_yesterday"]
        _add(
            "heavy_strength_yesterday",
            spec["label"],
            spec["domain"],
            float(spec["weight"]),
            "Lower-body strength in last 24h",
        )

    # 3. Combine into uncalibrated Overload Risk Index & marginal driver % impacts
    logit = base_log_odds + sum(c["delta_logit"] for c in contributions)
    prob_7d = _sigmoid(logit)
    risk_pct = round(prob_7d * 100.0, 1)

    drivers: List[dict] = []
    for c in contributions:
        without = _sigmoid(logit - c["delta_logit"])
        delta_pct = round((prob_7d - without) * 100.0, 1)
        if abs(delta_pct) >= 0.5:
            drivers.append({
                "key": c["key"],
                "label": c["label"],
                "domain": c["domain"],
                "delta_pct": delta_pct,
                "delta_logit": round(c["delta_logit"], 3),
                "detail": c["detail"],
            })
    drivers.sort(key=lambda d: abs(d["delta_pct"]), reverse=True)

    # 4. Classify severity & band against active 5-level risk_tolerance budget
    if hard_override:
        severity = 2
        band = "HIGH"
    elif risk_pct >= rest_pct:
        severity = 2
        band = "HIGH"
    elif risk_pct >= caution_pct:
        severity = 1
        band = "ELEVATED"
    else:
        severity = 0
        band = "LOW"

    triggers: List[str] = list(hard_reasons)
    notes: List[str] = []
    if hard_override:
        notes.append("safety override")
    top_pos = [d for d in drivers if d["delta_pct"] > 0]
    if severity >= 1:
        budget = rest_pct if severity == 2 else caution_pct
        if not hard_override:
            triggers.append(
                f"Overload Risk Index {risk_pct:.1f}% >= {budget:.0f}% {preset['label']} "
                f"{'Rest' if severity == 2 else 'Caution'} threshold."
            )
        for d in top_pos[:4]:
            triggers.append(f"[{d['delta_pct']:+.1f}%] {d['label']}: {d['detail']}")
            notes.append(f"{d['label']} ({d['detail']})")
    if limited_biometrics and not hard_override:
        triggers.append("Limited biometrics — using load & cohort priors.")

    return {
        "risk_pct": risk_pct,
        "prob_7d": round(prob_7d, 4),
        "is_calibrated": False,
        "band": band,
        "severity": severity,
        "hard_override": hard_override,
        "hard_override_reason": hard_override_reason,
        "risk_tolerance": tol_key,
        "risk_tolerance_label": preset["label"],
        "caution_threshold_pct": caution_pct,
        "rest_threshold_pct": rest_pct,
        "limited_biometrics": limited_biometrics,
        "drivers": drivers[:6],
        "triggers": triggers,
        "notes": notes[:5],
    }
