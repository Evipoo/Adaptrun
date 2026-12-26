from dataclasses import dataclass
from datetime import date
import re
from typing import List, Optional, Tuple
from .config import EngineConfig
from .injury_risk import evaluate_injury_risk
from .models import PrescriptionRecord, RaceGoal, format_pace
from .weather import compute_heat_adjustment

HEAT_DEFERRED_ASSESSMENTS = {"ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS", "CALIBRATION_LTHR_30M", "CALIBRATION_AET_60M"}
_INTERMITTENT_DEFAULT_TYPES = {"VO2MAX", "HILL_REPS", "DOWNHILL_CONDITIONING"}
_PLANNED_TYPE_ALIASES = {"EASY": "EASY_AEROBIC"}
VALID_PLANNED_TYPES = frozenset({
    "AUTO",
    "REST",
    "EASY_AEROBIC",
    "EASY_STRIDES",
    "MEDIUM_LONG_RUN",
    "LONG_RUN",
    "B2B_FATIGUE_RUN",
    "TEMPO_Z3",
    "THRESHOLD",
    "VO2MAX",
    "HILL_REPS",
    "SUSTAINED_CLIMB",
    "DOWNHILL_CONDITIONING",
    "RACE_EXECUTION",
    "CALIBRATION_LTHR_30M",
    "CALIBRATION_AET_60M",
    "ASSESSMENT_6M_MAS",
    "ASSESSMENT_3K_CS",
})


def validate_planned_type(planned_type: Optional[str]) -> str:
    """Normalizes and validates a `planned_type` against the single allow-list."""
    raw = str(planned_type or "AUTO").strip().upper()
    norm = _PLANNED_TYPE_ALIASES.get(raw, raw or "AUTO")
    if norm not in VALID_PLANNED_TYPES:
        raise ValueError(
            f"Invalid planned_type '{planned_type}'. Expected one of: {', '.join(sorted(VALID_PLANNED_TYPES))}."
        )
    return norm


_REPEAT_HEADER_RE = re.compile(r"\b\d+x\s*$", re.IGNORECASE)
_STEP_DUR_RE = re.compile(r"^\s*-\s*(\d+(?:\.\d+)?)\s*(s|m|h)\b", re.IGNORECASE)


def _step_dur_sec(line: str) -> Optional[float]:
    m = _STEP_DUR_RE.match(line or "")
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit == "h":
        return val * 3600.0
    if unit == "m":
        return val * 60.0
    return val


def classify_intermittent_heat_scale(workout_type: str, intervals_syntax: str = "") -> float:
    """
    Returns 0.5 for intermittent interval workouts whose main work bouts are <= 5 min (300 s)
    with recovery >= 50% of work-bout duration; otherwise returns 1.0 (continuous / long bouts
    such as TEMPO_Z3, THRESHOLD 3x10-12m, LONG_RUN).
    """
    wtype = (workout_type or "").upper()
    if intervals_syntax:
        lines = intervals_syntax.splitlines()
        for i, line in enumerate(lines):
            if _REPEAT_HEADER_RE.search(line.strip()):
                if "strides" in line.lower():
                    continue
                durs: List[float] = []
                for j in range(i + 1, len(lines)):
                    s = lines[j].strip()
                    if not s:
                        break
                    d_sec = _step_dur_sec(s)
                    if d_sec is not None:
                        durs.append(d_sec)
                if len(durs) >= 2:
                    work_sec, rec_sec = durs[0], durs[1]
                    if 0.0 < work_sec <= 300.0 and rec_sec >= 0.5 * work_sec:
                        return 0.5
                    return 1.0
    return 0.5 if wtype in _INTERMITTENT_DEFAULT_TYPES else 1.0


@dataclass(frozen=True)
class CtlVolumeScale:
    """Heuristic running-CTL volume scaling bounds (linear ramp scale_min..scale_max -> factor_min..factor_max)."""

    scale_min: float = 20.0
    scale_max: float = 95.0
    factor_min: float = 0.72
    factor_max: float = 1.32

    @classmethod
    def from_config(cls, cfg: EngineConfig) -> "CtlVolumeScale":
        return cls(
            scale_min=float(getattr(cfg, "ctl_scale_min", 20.0)),
            scale_max=float(getattr(cfg, "ctl_scale_max", 95.0)),
            factor_min=float(getattr(cfg, "ctl_factor_min", 0.72)),
            factor_max=float(getattr(cfg, "ctl_factor_max", 1.32)),
        )

    def clamp_ctl(self, current_ctl: float) -> float:
        return max(float(self.scale_min), min(float(self.scale_max), float(current_ctl)))

    def factor_for(self, current_ctl: float) -> float:
        span = max(1.0, float(self.scale_max) - float(self.scale_min))
        clamped = self.clamp_ctl(current_ctl)
        return float(self.factor_min) + ((clamped - float(self.scale_min)) / span) * (
            float(self.factor_max) - float(self.factor_min)
        )


_STEP_LINE_RE = re.compile(r"^-\s*(\d+(?:\.\d+)?)\s*(m|min|s|sec|km)\s+(.*)$", re.IGNORECASE)
_PARSE_REPEAT_HEADER_RE = re.compile(r"^(.*?)\s+(\d+)x\s*$", re.IGNORECASE)
_ZONE_TOKEN_RE = re.compile(r"\b(Z[1-5])\b", re.IGNORECASE)


def parse_workout_steps(intervals_icu_syntax: str, total_duration_min: int = 0) -> List[dict]:
    """
    Parses Intervals.icu workout builder syntax into a flat list of proportional step segments
    for rendering a visual workout intensity bar in the UI:
      [{"label": str, "zone": "Z1".."Z5", "duration_sec": int, "duration_min": float, "target": str}]
    """
    text = (intervals_icu_syntax or "").strip()
    if not text:
        return []
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    steps: List[dict] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        header = lines[0]
        step_lines = [ln for ln in lines if ln.startswith("-")]
        if not step_lines:
            continue
        reps = 1
        block_label = header if not header.startswith("-") else "Main"
        m_rep = _PARSE_REPEAT_HEADER_RE.match(block_label)
        if m_rep:
            block_label = m_rep.group(1).strip() or "Intervals"
            reps = max(1, min(30, int(m_rep.group(2))))

        parsed_sub = []
        for sl in step_lines:
            m = _STEP_LINE_RE.match(sl)
            if not m:
                continue
            val = float(m.group(1))
            unit = m.group(2).lower()
            rest = m.group(3).strip()
            is_km = False
            if unit in ("m", "min"):
                dur_s = int(round(val * 60.0))
            elif unit in ("s", "sec"):
                dur_s = int(round(val))
            else:  # km (resolved in second pass after subtracting fixed time steps)
                is_km = True
                dur_s = 0
            zm = _ZONE_TOKEN_RE.search(rest)
            rest_l = rest.lower()
            if zm:
                zone = zm.group(1).upper()
            elif "all-out" in rest_l or "maximal" in rest_l or "lthr" in rest_l:
                zone = "Z5" if "mas" in rest_l else "Z4"
            elif "pace" in rest_l:
                zone = "Z4"
            else:
                zone = "Z2"
            parsed_sub.append({
                "label": block_label,
                "zone": zone,
                "duration_sec": max(1, dur_s) if not is_km else 0,
                "duration_min": round(max(1, dur_s) / 60.0, 2) if not is_km else 0.0,
                "target": rest,
                "_km_val": val if is_km else 0.0,
            })
        for r_idx in range(reps):
            for st in parsed_sub:
                item = dict(st)
                if reps > 1:
                    item["rep_index"] = r_idx + 1
                    item["rep_total"] = reps
                steps.append(item)

    km_steps = [s for s in steps if s.get("_km_val", 0.0) > 0.0]
    if km_steps:
        fixed_sec = sum(s["duration_sec"] for s in steps if not s.get("_km_val"))
        total_km_val = sum(float(s["_km_val"]) for s in km_steps)
        rem_sec = (
            max(60.0, float(total_duration_min) * 60.0 - float(fixed_sec))
            if total_duration_min and total_duration_min > 0
            else max(60.0, total_km_val * 300.0)
        )
        for s in km_steps:
            share = float(s["_km_val"]) / max(0.01, total_km_val)
            dur_s = max(1, int(round(rem_sec * share)))
            s["duration_sec"] = dur_s
            s["duration_min"] = round(dur_s / 60.0, 2)
    for s in steps:
        s.pop("_km_val", None)
    return steps

def normalize_phase(macrocycle_phase: str) -> str:
    """
    Maps periodization phase labels to canonical progression buckets:
    BASE | BUILD | PEAK | TAPER | RECOVERY.
    """
    raw = (macrocycle_phase or "Build").lower()
    if "recovery" in raw:
        return "RECOVERY"
    if "taper" in raw or "race week" in raw:
        return "TAPER"
    if "peak" in raw or "specific" in raw:
        return "PEAK"
    if "build" in raw:
        return "BUILD"
    return "BASE"

def _round5(val: float, lo: int, hi: int) -> int:
    if hi < lo:
        return hi
    return max(lo, min(hi, int(round(val / 5.0) * 5)))

_fmt_pace = format_pace

def _parse_pace_sec(pace_str: str) -> float:
    clean = pace_str.replace("/km", "").strip()
    m_s = clean.split(":")
    return int(m_s[0]) * 60.0 + float(m_s[1])

def _fit_interval_session(
    wu: int, cd: int, reps: int, rep_min: int, rec_min: int, cap: int,
    min_reps: int = 2, min_rep_min: int = 4, min_wu: int = 10, min_cd: int = 5,
    min_rec_min: int = 1,
) -> Tuple[int, int, int, int, int, int]:
    """
    Shrinks an interval session until it fits `cap` minutes: first drops reps (down to `min_reps`),
    then shortens the work interval, then trims warm-up/cool-down, then trims recovery and
    warmup/cooldown further if needed for tight caps (<=30m).
    Returns (wu, cd, reps, rep_min, rec_min, total).
    """
    def total() -> int:
        return wu + reps * (rep_min + rec_min) + cd
    while total() > cap and reps > min_reps:
        reps -= 1
    while total() > cap and rep_min > min_rep_min:
        rep_min -= 1
    while total() > cap and wu > min_wu:
        wu -= 1
    while total() > cap and cd > min_cd:
        cd -= 1
    while total() > cap and rec_min > min_rec_min:
        rec_min -= 1
    while total() > cap and wu > 5:
        wu -= 1
    while total() > cap and rep_min > 2:
        rep_min -= 1
    while total() > cap and reps > 1:
        reps -= 1
    while total() > cap and cd > 3:
        cd -= 1
    while total() > cap and wu > 3:
        wu -= 1
    return wu, cd, reps, rep_min, rec_min, total()

def evaluate_daily_gates(
    today_metrics: dict,
    recent_metrics: List[dict],
    planned_type: str,
    cfg: EngineConfig,
    target_race_distance_km: float = 21.1,
    weather_info: Optional[dict] = None,
    modality_override: Optional[str] = None,
    max_duration_cap_min: Optional[int] = None,
    race_priority: Optional[str] = None,
    indoor_treadmill: bool = False,
    heat_acclimation_pct: float = 0.0,
) -> dict:
    """
    Evaluates readiness/injury-risk, RTR/post-race, and heat/weather gates without building a workout.
    Used by `today_adaptation()` on `AUTO` so today's workout is built exactly once.
    """
    requested_modality = (modality_override or cfg.training_modality or "HYBRID").upper()
    state_tag = today_metrics.get("state_tag", "NORMAL")
    hrv_z = float(today_metrics.get("hrv_z", 0.0))
    sleep_h = today_metrics.get("sleep_hours")
    risk_eval = evaluate_injury_risk(today_metrics, recent_metrics, cfg, planned_type=planned_type)
    triggers: List[str] = list(risk_eval["triggers"])
    severity = int(risk_eval["severity"])

    heavy_strength_yest = bool(today_metrics.get("heavy_strength_yesterday", False)) and bool(getattr(cfg, "enable_heavy_strength_guard", True))
    quality_types = {"THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING", "CALIBRATION_LTHR_30M", "ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"}
    downgradable_types = quality_types | {"LONG_RUN", "MEDIUM_LONG_RUN", "CALIBRATION_AET_60M"}

    rtr_active = bool(today_metrics.get("rtr_gate_active", False))
    rtr_day = int(today_metrics.get("rtr_day", 0))
    rtr_total = int(today_metrics.get("rtr_total_days", 0))
    rtr_vol_cap = float(today_metrics.get("rtr_volume_cap_pct", 1.0)) if rtr_active else 1.0
    rtr_break_type = today_metrics.get("rtr_break_type")

    post_race_active = bool(today_metrics.get("post_race_recovery_active", False))
    post_race_day = int(today_metrics.get("post_race_day", 0))
    post_race_total = int(today_metrics.get("post_race_total_days", 0))
    post_race_vol_cap = float(today_metrics.get("post_race_volume_cap_pct", 1.0)) if post_race_active else 1.0

    volume_scale = 1.0
    if planned_type == "RACE_EXECUTION":
        if state_tag in ("INJURY", "ILLNESS"):
            adapted_type = "REST"
            status = "REST_OVERRIDE"
        else:
            adapted_type = "RACE_EXECUTION"
            status = "RACE_DAY"
            if not triggers:
                triggers.append(f"Scheduled {race_priority or 'A'}-Race execution day.")
    elif post_race_active and post_race_vol_cap <= 0.0 and state_tag not in ("INJURY", "ILLNESS"):
        adapted_type = "REST"
        status = "POST_RACE_RECOVERY"
        severity = max(severity, 2)
        triggers.append(
            f"Post-Race Recovery Gate active (Day {post_race_day}/{post_race_total}): mandatory rest (0% volume)."
        )
    elif severity == 2:
        adapted_type = "REST"
        status = "REST_OVERRIDE"
    elif post_race_active and state_tag not in ("INJURY", "ILLNESS") and hrv_z > cfg.hrv_z_rest and (sleep_h is None or sleep_h > cfg.sleep_rest_hours):
        if planned_type == "REST":
            adapted_type = "REST"
            status = "POST_RACE_RECOVERY"
            severity = max(severity, 1)
            triggers.append(
                f"Post-Race Recovery Gate active (Day {post_race_day}/{post_race_total}): rest day honored."
            )
        else:
            volume_scale = post_race_vol_cap
            adapted_type = "EASY_AEROBIC"
            status = "POST_RACE_RECOVERY"
            severity = 1
            triggers.append(
                f"Post-Race Recovery Gate active (Day {post_race_day}/{post_race_total}): "
                f"capped to Easy Aerobic at {int(round(post_race_vol_cap * 100))}% volume."
            )
    elif rtr_active:
        volume_scale = rtr_vol_cap
        if planned_type == "REST":
            adapted_type = "REST"
            status = "AS_PLANNED"
        else:
            adapted_type = "EASY_AEROBIC"
            status = "RETURN_TO_RUN_GATE"
            severity = max(severity, 1)
            triggers.append(
                f"Return-to-Run Gate active (Day {rtr_day}/{rtr_total} post-{rtr_break_type or 'MEDICAL'}): "
                f"capped to Easy Aerobic at {int(round(rtr_vol_cap * 100))}% volume."
            )
    elif severity == 1 and planned_type in downgradable_types:
        adapted_type = "EASY_AEROBIC"
        status = "DOWNGRADED"
    elif today_metrics.get("post_race_hard_hold") and planned_type in quality_types:
        adapted_type = "EASY_AEROBIC"
        status = "DOWNGRADED"
        severity = max(severity, 1)
        triggers.append(
            f"Recent long race: no hard sessions until after {today_metrics.get('post_race_hard_hold_until')}."
        )
    else:
        adapted_type = planned_type
        status = "AS_PLANNED"
        if not triggers:
            triggers.append("All biometric, load-floor, strength-spacing, and decoupling gates green.")

    effective_modality = requested_modality
    heat_adj = None
    cond_adv = None
    effective_heat_penalty = 0.0
    interval_heat_scale = 1.0
    if indoor_treadmill:
        triggers.append("Indoor / Treadmill mode active: outdoor heat/humidity pace adjustment skipped; hill grades mapped to treadmill incline.")
    elif weather_info:
        if weather_info.get("temp_c") is not None and weather_info.get("dew_point_c") is not None:
            wind_ms = weather_info.get("wind_speed_ms")
            if wind_ms is None and weather_info.get("wind_kph") is not None:
                try:
                    wind_ms = round(float(weather_info["wind_kph"]) / 3.6, 2)
                except (TypeError, ValueError):
                    wind_ms = None
            heat_adj = compute_heat_adjustment(
                weather_info["temp_c"],
                weather_info["dew_point_c"],
                hr_fallback_threshold_c=cfg.heat_hr_fallback_threshold_c,
                heat_acclimation_pct=heat_acclimation_pct,
                max_dampening_pct=float(getattr(cfg, "max_heat_dampening_pct", 45.0)),
                hr_fallback_wbgt_c=float(getattr(cfg, "heat_hr_fallback_wbgt_c", 22.3)),
                shortwave_radiation_wm2=weather_info.get("shortwave_radiation_wm2"),
                wind_speed_ms=wind_ms,
                indoor=False,
            )
            heat_adj["source"] = weather_info.get("source", "manual")
            variant_lbl = f" {heat_adj['wbgt_variant']}" if heat_adj.get("wbgt_variant") else ""
            if adapted_type in HEAT_DEFERRED_ASSESSMENTS and (
                float(heat_adj.get("wbgt_c") or 0.0) >= 18.3
                or float(heat_adj.get("pace_penalty_pct") or 0.0) > 1.0
            ):
                heat_deferred_assessment = adapted_type
                adapted_type = "EASY_AEROBIC"
                status = "DOWNGRADED"
                triggers.append(
                    f"Heat guard (WBGT {heat_adj.get('wbgt_c', '?')}°C{variant_lbl}, "
                    f"+{heat_adj.get('pace_penalty_pct', 0.0)}% pace penalty): "
                    f"deferred {heat_deferred_assessment} to EASY_AEROBIC to preserve calibration validity "
                    f"(run indoors or below 18.3°C WBGT)."
                )
            interval_heat_scale = classify_intermittent_heat_scale(adapted_type)
            effective_heat_penalty = round(float(heat_adj["pace_penalty_pct"]) * interval_heat_scale, 2)
            if heat_adj["force_hr_fallback"] and effective_modality in ("HYBRID", "PACE_ONLY"):
                prev_mod = effective_modality
                effective_modality = "HR_ONLY"
                triggers.append(
                    f"Heat/humidity guard (WBGT {heat_adj.get('wbgt_c', '?')}°C{variant_lbl} >= "
                    f"{heat_adj.get('hr_fallback_wbgt_c', 22.3)}°C [{heat_adj.get('level', '')}]): "
                    f"auto-switched modality from {prev_mod} to HR_ONLY."
                )
        raw_adv = weather_info.get("condition_advisory")
        if isinstance(raw_adv, dict):
            cond_adv = dict(raw_adv)
            if cond_adv.get("suggest_treadmill") and adapted_type != "REST":
                triggers.append(
                    f"Condition Advisory: {cond_adv.get('advisory_note') or 'heavy rain/storm forecast'} — "
                    f"consider switching to Indoor / Treadmill mode."
                )
            if cond_adv.get("suggest_wind_hr_cue") and adapted_type in (
                "TEMPO_Z3", "HILL_REPS", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING", "THRESHOLD", "VO2MAX", "ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"
            ):
                triggers.append(
                    f"Condition Advisory: Strong wind ({cond_adv.get('wind_kph', 0)} km/h) — "
                    f"guide quality reps by HR/effort instead of forcing pace into headwinds."
                )

    default_max_cap = 210 if float(target_race_distance_km or 21.1) >= 50.0 else 180
    max_dur = (
        int(max_duration_cap_min)
        if (max_duration_cap_min is not None and max_duration_cap_min > 0)
        else default_max_cap
    )
    if adapted_type == "CALIBRATION_LTHR_30M" and max_dur < 45:
        adapted_type = "EASY_AEROBIC"
        status = "DOWNGRADED"
        triggers.append(
            f"Duration guard ({max_dur}m cap < 45m minimum): "
            "deferred CALIBRATION_LTHR_30M to EASY_AEROBIC rather than truncating the 30m test."
        )
    current_ctl = float(today_metrics["run_ctl"]) if today_metrics.get("run_ctl") is not None else float(today_metrics.get("ctl", 50.0))

    return {
        "date": today_metrics["date"],
        "planned_type": planned_type,
        "adapted_type": adapted_type,
        "status": status,
        "severity": severity,
        "injury_risk": risk_eval,
        "heavy_strength_yesterday": heavy_strength_yest,
        "indoor_treadmill": bool(indoor_treadmill),
        "rtr_gate": {
            "active": rtr_active,
            "day": rtr_day,
            "total_days": rtr_total,
            "volume_cap_pct": rtr_vol_cap,
            "break_type": rtr_break_type,
        },
        "post_race_gate": {
            "active": post_race_active,
            "day": post_race_day,
            "total_days": post_race_total,
            "volume_cap_pct": post_race_vol_cap,
        },
        "weather_adjustment": heat_adj,
        "condition_advisory": cond_adv,
        "triggers": triggers,
        "modality": effective_modality,
        "requested_modality": requested_modality,
        "_volume_scale": volume_scale,
        "_max_dur": max_dur,
        "_current_ctl": current_ctl,
        "_interval_heat_scale": interval_heat_scale,
        "_effective_heat_penalty": effective_heat_penalty,
    }


def append_workout_scaling_triggers(
    triggers: List[str],
    adapted_type: str,
    workout: dict,
    heat_adj: Optional[dict],
    effective_modality: str,
    effective_heat_penalty: float,
    interval_heat_scale: float,
    indoor_treadmill: bool,
) -> None:
    """Appends post-build heat, quality-TSS, and Frandsen cap triggers to `triggers`."""
    if (
        (not indoor_treadmill)
        and heat_adj is not None
        and (not heat_adj.get("force_hr_fallback"))
        and effective_heat_penalty > 0
        and effective_modality in ("HYBRID", "PACE_ONLY")
    ):
        damp_note = ""
        if float(heat_adj.get("raw_pace_penalty_pct", 0.0)) > float(heat_adj["pace_penalty_pct"]):
            damp_note = f", dampened from +{heat_adj['raw_pace_penalty_pct']}% via {heat_adj['acclimation_pct']:.0f}% Heat Acclimation"
        interval_note = ", 50% intermittent-bout heat factor" if interval_heat_scale < 1.0 else ""
        target_scope = "pace targets" if effective_modality == "PACE_ONLY" else "pace-targeted zones"
        variant_lbl = f" {heat_adj['wbgt_variant']}" if heat_adj.get("wbgt_variant") else ""
        triggers.append(
            f"Heat pace adjustment (+{effective_heat_penalty}% to {target_scope} for "
            f"WBGT {heat_adj.get('wbgt_c', '?')}°C{variant_lbl}, "
            f"{heat_adj['temp_c']}°C / Dew {heat_adj['dew_point_c']}°C{damp_note}{interval_note})."
        )
    wo_scaling = workout.get("scaling") or {}
    if wo_scaling.get("quality_tss_applied"):
        pct_red = int(round((1.0 - float((wo_scaling.get("quality_tss_scale") or 1.0))) * 100.0))
        triggers.append(f"Quality Load Adjustment (-{pct_red}% Target TSS from Rep-Split Debrief applied to main set).")
    if wo_scaling.get("frandsen_cap_applied"):
        cap_km = wo_scaling.get("frandsen_max_session_km")
        ref_km = wo_scaling.get("frandsen_ref_30d_km")
        uncapped_m = wo_scaling.get("frandsen_uncapped_min")
        capped_m = workout.get("duration_min")
        if ref_km is not None and float(ref_km) > 0:
            triggers.append(
                f"Frandsen 30d Single-Session Cap: trimmed {adapted_type} from {uncapped_m}m to {capped_m}m "
                f"(<= {float(cap_km):.1f} km vs {float(ref_km):.1f} km 30d longest run)."
            )
        elif ref_km is not None:
            triggers.append(
                f"Frandsen 30d Single-Session Cap: trimmed {adapted_type} from {uncapped_m}m to {capped_m}m "
                f"(<= {float(cap_km):.1f} km cold-start floor; 0.0 km 30d longest run)."
            )
        else:
            triggers.append(
                f"Frandsen 30d Single-Session Cap: trimmed {adapted_type} from {uncapped_m}m to {capped_m}m "
                f"(<= {float(cap_km):.1f} km proactive single-session cap)."
            )


def finalize_gate_dict(gate: dict) -> dict:
    """Strips internal underscore keys from a `evaluate_daily_gates()` result for API payloads."""
    return {k: v for k, v in gate.items() if not k.startswith("_")}


def evaluate_daily_adaptation(
    today_metrics: dict,
    recent_metrics: List[dict],
    planned_type: str,
    zones_info: dict,
    cfg: EngineConfig,
    target_race_distance_km: float = 21.1,
    macrocycle_phase: str = "Build",
    weather_info: Optional[dict] = None,
    modality_override: Optional[str] = None,
    max_duration_cap_min: Optional[int] = None,
    target_minutes: Optional[int] = None,
    race_name: Optional[str] = None,
    race_priority: Optional[str] = None,
    target_race_terrain: str = "ROAD",
    course_profile: str = "FLAT",
    enable_fueling_cues: Optional[bool] = None,
    race_elevation_gain_m: float = 0.0,
    indoor_treadmill: bool = False,
    heat_acclimation_pct: float = 0.0,
    quality_tss_scale: float = 1.0,
    max_single_session_km: Optional[float] = None,
    max_run_30d_km: Optional[float] = None,
    progression_memory: Optional[dict] = None,
) -> dict:
    """
    Compatibility wrapper combining `evaluate_daily_gates()` and `build_structured_workout()`.
    - Evaluates injury risk, heavy lower-body strength guard, RTR/post-race gates, and solar WBGT heat scaling.
    - Respects `modality_override` without mutating the shared `cfg` singleton.
    """
    gate = evaluate_daily_gates(
        today_metrics=today_metrics,
        recent_metrics=recent_metrics,
        planned_type=planned_type,
        cfg=cfg,
        target_race_distance_km=target_race_distance_km,
        weather_info=weather_info,
        modality_override=modality_override,
        max_duration_cap_min=max_duration_cap_min,
        race_priority=race_priority,
        indoor_treadmill=indoor_treadmill,
        heat_acclimation_pct=heat_acclimation_pct,
    )
    adapted_type = gate["adapted_type"]
    effective_modality = gate["modality"]
    volume_scale = gate["_volume_scale"]
    max_dur = gate["_max_dur"]
    current_ctl = gate["_current_ctl"]
    heat_adj = gate["weather_adjustment"]
    interval_heat_scale = gate["_interval_heat_scale"]
    effective_heat_penalty = gate["_effective_heat_penalty"]

    eff_ref_30d_km = max_run_30d_km
    if eff_ref_30d_km is None and max_single_session_km is not None and today_metrics.get("prior_30d_max_run_km") is not None:
        eff_ref_30d_km = float(today_metrics["prior_30d_max_run_km"])
    workout = build_structured_workout(
        workout_type=adapted_type,
        zones_info=zones_info,
        modality=effective_modality,
        volume_scale=volume_scale,
        current_ctl=current_ctl,
        target_race_distance_km=target_race_distance_km,
        macrocycle_phase=macrocycle_phase,
        heat_pace_penalty_pct=0.0 if indoor_treadmill else effective_heat_penalty,
        max_duration_cap_min=max_dur,
        target_minutes=target_minutes,
        race_name=race_name,
        race_priority=race_priority,
        target_race_terrain=target_race_terrain,
        course_profile=course_profile,
        enable_fueling_cues=cfg.enable_fueling_cues if enable_fueling_cues is None else bool(enable_fueling_cues),
        race_elevation_gain_m=race_elevation_gain_m,
        indoor_treadmill=indoor_treadmill,
        quality_tss_scale=quality_tss_scale,
        ctl_scale=CtlVolumeScale.from_config(cfg),
        max_single_session_km=max_single_session_km,
        max_run_30d_km=eff_ref_30d_km,
        progression_memory=progression_memory,
    )
    if (not indoor_treadmill) and heat_adj is not None:
        actual_scale = classify_intermittent_heat_scale(adapted_type, workout.get("intervals_icu_syntax", ""))
        if actual_scale != interval_heat_scale:
            interval_heat_scale = actual_scale
            effective_heat_penalty = round(float(heat_adj["pace_penalty_pct"]) * interval_heat_scale, 2)
            workout = build_structured_workout(
                workout_type=adapted_type,
                zones_info=zones_info,
                modality=effective_modality,
                volume_scale=volume_scale,
                current_ctl=current_ctl,
                target_race_distance_km=target_race_distance_km,
                macrocycle_phase=macrocycle_phase,
                heat_pace_penalty_pct=effective_heat_penalty,
                max_duration_cap_min=max_dur,
                target_minutes=target_minutes,
                race_name=race_name,
                race_priority=race_priority,
                target_race_terrain=target_race_terrain,
                course_profile=course_profile,
                enable_fueling_cues=cfg.enable_fueling_cues if enable_fueling_cues is None else bool(enable_fueling_cues),
                race_elevation_gain_m=race_elevation_gain_m,
                indoor_treadmill=indoor_treadmill,
                quality_tss_scale=quality_tss_scale,
                ctl_scale=CtlVolumeScale.from_config(cfg),
                max_single_session_km=max_single_session_km,
                max_run_30d_km=eff_ref_30d_km,
                progression_memory=progression_memory,
            )
    triggers = list(gate["triggers"])
    append_workout_scaling_triggers(
        triggers, adapted_type, workout, heat_adj,
        effective_modality, effective_heat_penalty, interval_heat_scale, indoor_treadmill,
    )
    out = finalize_gate_dict(gate)
    out["triggers"] = triggers
    out["workout"] = workout
    return out


def build_structured_workout(
    workout_type: str,
    zones_info: dict,
    modality: str = "HYBRID",
    volume_scale: float = 1.0,
    current_ctl: float = 50.0,
    target_race_distance_km: float = 21.1,
    macrocycle_phase: str = "Build",
    heat_pace_penalty_pct: float = 0.0,
    max_duration_cap_min: int = 210,
    target_minutes: Optional[int] = None,
    race_name: Optional[str] = None,
    race_priority: Optional[str] = None,
    target_race_terrain: str = "ROAD",
    course_profile: str = "FLAT",
    enable_fueling_cues: bool = False,
    race_elevation_gain_m: float = 0.0,
    indoor_treadmill: bool = False,
    quality_tss_scale: float = 1.0,
    ctl_scale: Optional[CtlVolumeScale] = None,
    max_single_session_km: Optional[float] = None,
    max_run_30d_km: Optional[float] = None,
    progression_memory: Optional[dict] = None,
) -> dict:
    wo = _build_structured_workout_core(
        workout_type=workout_type,
        zones_info=zones_info,
        modality=modality,
        volume_scale=volume_scale,
        current_ctl=current_ctl,
        target_race_distance_km=target_race_distance_km,
        macrocycle_phase=macrocycle_phase,
        heat_pace_penalty_pct=0.0 if indoor_treadmill else heat_pace_penalty_pct,
        max_duration_cap_min=max_duration_cap_min,
        target_minutes=target_minutes,
        race_name=race_name,
        race_priority=race_priority,
        target_race_terrain=target_race_terrain,
        course_profile=course_profile,
        enable_fueling_cues=enable_fueling_cues,
        race_elevation_gain_m=race_elevation_gain_m,
        quality_tss_scale=quality_tss_scale,
        ctl_scale=ctl_scale,
        max_single_session_km=max_single_session_km,
        max_run_30d_km=max_run_30d_km,
        progression_memory=progression_memory,
    )
    if indoor_treadmill and (workout_type or "").upper() != "REST":
        wtype_u = (workout_type or "").upper()
        if wtype_u == "HILL_REPS":
            tread_note = "Treadmill Mode: set 6-8% incline on work reps, 1% on recovery jogs"
        elif wtype_u == "SUSTAINED_CLIMB":
            tread_note = "Treadmill Mode: set 4-6% incline on climbs, 1% on recovery jogs"
        elif wtype_u == "DOWNHILL_CONDITIONING":
            tread_note = "Treadmill Mode: run steady at 1% incline (skip eccentric downhill indoors)"
        else:
            tread_note = "Treadmill Mode: 1% incline, outdoor heat adjustment skipped"
        if "[Treadmill]" not in wo["title"]:
            wo["title"] = f"{wo['title']} [Treadmill]"
        wo["summary"] = f"{wo['summary']} | {tread_note}"
        wo["intervals_icu_syntax"] = f"{tread_note}\n\n{wo['intervals_icu_syntax']}"
        if isinstance(wo.get("scaling"), dict):
            wo["scaling"]["indoor_treadmill"] = True
    elif isinstance(wo.get("scaling"), dict):
        wo["scaling"]["indoor_treadmill"] = False
    wo["steps"] = parse_workout_steps(wo.get("intervals_icu_syntax", ""), int(wo.get("duration_min") or 0))
    return wo


def _build_structured_workout_core(
    workout_type: str,
    zones_info: dict,
    modality: str = "HYBRID",
    volume_scale: float = 1.0,
    current_ctl: float = 50.0,
    target_race_distance_km: float = 21.1,
    macrocycle_phase: str = "Build",
    heat_pace_penalty_pct: float = 0.0,
    max_duration_cap_min: int = 210,
    target_minutes: Optional[int] = None,
    race_name: Optional[str] = None,
    race_priority: Optional[str] = None,
    target_race_terrain: str = "ROAD",
    course_profile: str = "FLAT",
    enable_fueling_cues: bool = False,
    race_elevation_gain_m: float = 0.0,
    quality_tss_scale: float = 1.0,
    ctl_scale: Optional[CtlVolumeScale] = None,
    max_single_session_km: Optional[float] = None,
    max_run_30d_km: Optional[float] = None,
    progression_memory: Optional[dict] = None,
) -> dict:
    """
    CTL-, Race-Distance-, Phase-, and Heat-Scaled Dynamic Workout Generator.
    - Respects `target_minutes` when sized by the daily-plan engine, and always honors `max_duration_cap_min`.
    - Raises Long Run ceilings to 180 min for Marathon (>= 35 km) and 210 min for Ultra (>= 50 km).
    - Supports Ultra Peak back-to-back moderate aerobic follow-ups (70-150 min) and RACE_EXECUTION.
    """
    wtype = (workout_type or "EASY_AEROBIC").upper()
    z = {item["zone"]: item for item in zones_info["zones"]}
    phase_bucket = normalize_phase(macrocycle_phase)

    # Heuristic running-CTL volume scaling and CTL step cutoffs (50, 55, 60) below that tier rep/stride counts.
    scale_obj = ctl_scale or CtlVolumeScale()
    ctl_clamped = scale_obj.clamp_ctl(current_ctl)
    ctl_factor = scale_obj.factor_for(current_ctl)

    phase_mult_map = {
        "BASE": 0.90,
        "BUILD": 1.00,
        "PEAK": 1.12,
        "TAPER": 0.70,
        "RECOVERY": 0.60,
    }
    has_macro_budget = bool(target_minutes)
    # When a daily-plan duration budget is supplied, phase_bucket governs structure only, not volume scaling.
    phase_mult = 1.0 if has_macro_budget else phase_mult_map[phase_bucket]
    dist_km = max(5.0, float(target_race_distance_km))
    heat_mult = 1.0 + (max(0.0, float(heat_pace_penalty_pct)) / 100.0)
    dur_cap = max(20, int(max_duration_cap_min))

    z2_sec_km = (float(z["Z2"]["pace_fast_sec"]) + float(z["Z2"]["pace_slow_sec"])) / 2.0 if "Z2" in z else 330.0
    z3_sec_km = (float(z["Z3"]["pace_fast_sec"]) + float(z["Z3"]["pace_slow_sec"])) / 2.0 if "Z3" in z else 290.0

    def km_to_min(km_val: float, pace_sec_km: float) -> float:
        return (float(km_val) * float(pace_sec_km)) / 60.0

    # Race-distance Long Run duration ceiling
    if dist_km >= 50.0:
        lr_ceiling = 210
    elif dist_km >= 35.0:
        lr_ceiling = 180
    else:
        lr_ceiling = 150

    def target_str(zone_key: str) -> str:
        zi = z[zone_key]
        use_hr = (modality == "HR_ONLY") or (modality == "HYBRID" and zi["hybrid_metric"] == "HR")
        if use_hr:
            return f"{zi['hr_min']}-{zi['hr_max']} bpm ({zone_key} HR)"
        if heat_mult > 1.0:
            fast_s = zi.get("pace_fast_sec") or _parse_pace_sec(zi["pace_fast"])
            slow_s = zi.get("pace_slow_sec") or _parse_pace_sec(zi["pace_slow"])
            return f"{_fmt_pace(fast_s * heat_mult)}-{_fmt_pace(slow_s * heat_mult)} ({zone_key} Pace, Heat +{heat_pace_penalty_pct:.1f}%)"
        return f"{zi['pace_fast']}-{zi['pace_slow']} ({zone_key} Pace)"

    def icu_target(zone_key: str) -> str:
        zi = z[zone_key]
        use_hr = (modality == "HR_ONLY") or (modality == "HYBRID" and zi["hybrid_metric"] == "HR")
        if use_hr:
            return f"{zone_key} HR"
        if heat_mult > 1.0:
            fast_s = zi.get("pace_fast_sec") or _parse_pace_sec(zi["pace_fast"])
            slow_s = zi.get("pace_slow_sec") or _parse_pace_sec(zi["pace_slow"])
            fast_lbl = _fmt_pace(fast_s * heat_mult).replace("/km", "")
            slow_lbl = _fmt_pace(slow_s * heat_mult)
            return f"{fast_lbl}-{slow_lbl} Pace"
        return f"{zone_key} Pace"

    q_tss_scale = max(0.65, min(1.0, float(quality_tss_scale or 1.0)))
    q_tss_applicable = (q_tss_scale < 0.99) and (wtype in ("TEMPO_Z3", "HILL_REPS", "THRESHOLD", "VO2MAX", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING"))

    # Phase 3: Block Progression Memory (coordinated via min() with opt-in quality_tss_scale to prevent double-cut)
    fam_prog = ((progression_memory or {}).get("families") or {}).get(wtype) if isinstance(progression_memory, dict) else None
    prog_has_hist = bool(fam_prog and fam_prog.get("has_history"))
    prog_status = str(fam_prog.get("status") or "BASELINE").upper() if prog_has_hist else "BASELINE"
    prog_scale_raw = float(fam_prog.get("scale", 1.0)) if prog_has_hist else 1.0
    prog_scale_clamped = max(0.75, min(1.35, prog_scale_raw))
    if q_tss_applicable:
        eff_q_scale = min(prog_scale_clamped, q_tss_scale) if prog_scale_clamped < 1.0 else q_tss_scale
        prog_applied = prog_has_hist and prog_scale_clamped < 1.0 and prog_scale_clamped <= q_tss_scale
    else:
        eff_q_scale = prog_scale_clamped if (prog_has_hist and wtype in ("TEMPO_Z3", "HILL_REPS", "THRESHOLD", "VO2MAX")) else 1.0
        prog_applied = prog_has_hist and wtype in ("TEMPO_Z3", "HILL_REPS", "THRESHOLD", "VO2MAX") and abs(eff_q_scale - 1.0) >= 0.01

    def _apply_q_rep_scale(reps_val: int, min_r: int) -> int:
        if q_tss_applicable:
            if reps_val <= min_r:
                return reps_val
            scaled = int(round(reps_val * eff_q_scale))
            if scaled >= reps_val:
                scaled = reps_val - 1
            return max(min_r, scaled)
        if prog_applied and abs(eff_q_scale - 1.0) >= 0.01:
            if eff_q_scale > 1.0:
                return min(10, reps_val + 1)
            return max(min_r, reps_val - 1)
        return reps_val

    def _apply_q_work_scale(reps_val: int, rep_min_val: int, min_r: int, min_rep_m: int) -> Tuple[int, int]:
        """Scales total work minutes (adjusting rep duration +-1-2m when reps <= 4 instead of jumping +-33%)."""
        base_q = reps_val * rep_min_val
        if q_tss_applicable:
            if reps_val <= 4 and rep_min_val > min_rep_m:
                delta_per_rep = max(1, min(2, int(round((base_q * (1.0 - eff_q_scale)) / max(1, reps_val)))))
                new_rep_m = max(min_rep_m, rep_min_val - delta_per_rep)
                # If still substantially above target work minutes, trim a rep too
                if reps_val * new_rep_m > base_q * eff_q_scale + max(1.5, new_rep_m * 0.5) and reps_val > min_r:
                    return reps_val - 1, new_rep_m
                return reps_val, new_rep_m
            return _apply_q_rep_scale(reps_val, min_r), rep_min_val
        if prog_applied and abs(eff_q_scale - 1.0) >= 0.01:
            if eff_q_scale > 1.0:
                if reps_val <= 4 and rep_min_val >= 5:
                    delta_per_rep = max(1, min(2, int(round((base_q * (eff_q_scale - 1.0)) / max(1, reps_val)))))
                    return reps_val, min(15, rep_min_val + delta_per_rep)
                return min(10, reps_val + 1), rep_min_val
            if reps_val <= 4 and rep_min_val > min_rep_m:
                delta_per_rep = max(1, min(2, int(round((base_q * (1.0 - eff_q_scale)) / max(1, reps_val)))))
                return reps_val, max(min_rep_m, rep_min_val - delta_per_rep)
            return max(min_r, reps_val - 1), rep_min_val
        return reps_val, rep_min_val

    from .progression import compute_d_prime_interval_sizing
    d_sizing = compute_d_prime_interval_sizing(wtype, zones_info, phase_bucket) if wtype in ("VO2MAX", "HILL_REPS") else {"applied": False}

    frandsen_cap_km = float(max_single_session_km) if (max_single_session_km is not None and float(max_single_session_km) > 0) else None
    frandsen_ref_30d_km = round(max(0.0, float(max_run_30d_km)), 2) if max_run_30d_km is not None else None

    scaling_meta = {
        "current_ctl": round(current_ctl, 1),
        "target_race_distance_km": round(dist_km, 1),
        "macrocycle_phase": macrocycle_phase,
        "phase_bucket": phase_bucket,
        "volume_scale": round(volume_scale, 2),
        "target_minutes": target_minutes,
        "heat_pace_penalty_pct": round(heat_pace_penalty_pct, 2),
        "target_race_terrain": (target_race_terrain or "ROAD").upper(),
        "quality_tss_scale": round(q_tss_scale, 2),
        "progression_memory": {
            "status": prog_status,
            "scale": round(prog_scale_clamped, 2),
            "effective_scale": round(eff_q_scale, 2),
            "applied": prog_applied,
        } if prog_has_hist else None,
        "d_prime_sizing": d_sizing if d_sizing.get("applied") else None,
        "quality_tss_applied": q_tss_applicable,
        "frandsen_cap_applied": False,
        "frandsen_max_session_km": round(frandsen_cap_km, 2) if frandsen_cap_km is not None else None,
        "frandsen_ref_30d_km": frandsen_ref_30d_km,
    }

    def _apply_frandsen_cap(uncapped_min: int, eff_pace_sec_km: float) -> int:
        if frandsen_cap_km is None or wtype not in ("LONG_RUN", "B2B_FATIGUE_RUN", "MEDIUM_LONG_RUN"):
            return uncapped_min
        raw_cap_min = km_to_min(frandsen_cap_km, max(180.0, eff_pace_sec_km))
        # Floor to the minute so distance stays <= max_single_session_km. A 5-min floor can swallow the
        # whole step at low risk tolerance, and then the long run never grows.
        cap_min = max(20, int(raw_cap_min))
        if uncapped_min > cap_min:
            scaling_meta["frandsen_cap_applied"] = True
            scaling_meta["frandsen_max_session_km"] = round(frandsen_cap_km, 2)
            scaling_meta["frandsen_ref_30d_km"] = frandsen_ref_30d_km
            scaling_meta["frandsen_uncapped_min"] = int(uncapped_min)
            return cap_min
        return uncapped_min

    is_trail_focus = (
        (
            str(target_race_terrain or "ROAD").upper() == "TRAIL"
            or str(course_profile or "FLAT").upper() in ("UPHILL", "DOWNHILL", "UNDULATING")
        )
        and phase_bucket in ("BUILD", "PEAK")
    )
    def fueling_note(total_m: int) -> str:
        if not enable_fueling_cues or total_m < 90:
            return ""
        return "Fueling Cue (Optional): 60-80g carbs/hr + fluids & electrolytes"

    def vert_cue(share: float) -> str:
        if not is_trail_focus:
            return ""
        wk_v = dist_km * 18.0
        session_v = max(100, int(round((wk_v * share) / 25.0) * 25))
        return f" | Target ~{session_v}m vert gain"

    def vert_note(share: float) -> str:
        if not is_trail_focus:
            return ""
        wk_v = dist_km * 18.0
        session_v = max(100, int(round((wk_v * share) / 25.0) * 25))
        return f"Trail/Climb Specific: Target ~{session_v}m vert gain"

    def with_header_notes(body: str, *notes: str) -> str:
        clean = [n.strip() for n in notes if n and n.strip()]
        if not clean:
            return body
        return "\n".join(clean) + "\n\n" + body

    if wtype == "RACE_EXECUTION":
        r_label = race_name or f"{dist_km:g} km Race"
        r_prio = (race_priority or "A").upper()
        cs_s = float(zones_info.get("cs_pace_sec_km") or 270.0)
        d_prime_m = float(zones_info.get("d_prime_m") or 180.0)
        from .periodization import predict_race_times
        race_goal = RaceGoal(
            race_id="_rx_est",
            name=r_label,
            race_date=date.today(),
            distance_km=dist_km,
            priority=r_prio,
            elevation_gain_m=max(0.0, float(race_elevation_gain_m or 0.0)),
            terrain=str(target_race_terrain or "ROAD").upper(),
        )
        preds = predict_race_times(cs_pace_sec_km=cs_s, d_prime_m=d_prime_m, upcoming_a_race=race_goal)
        matched = next((p for p in preds if p.get("is_target_race")), None) or min(
            preds, key=lambda p: abs(float(p.get("distance_km") or 0.0) - dist_km)
        )
        est_pace_s = float(matched.get("pace_sec_km") or cs_s)
        est_dur = max(20, int(round((dist_km * est_pace_s) / 60.0)))
        race_zone = "Z4" if dist_km <= 21.5 else ("Z3" if dist_km <= 45.0 else "Z2")
        return {
            "title": f"{r_prio}-Race Execution: {r_label}",
            "duration_min": est_dur,
            "quality_min": round(est_dur * 0.60, 1),
            "summary": f"{dist_km:g} km race execution (~{est_dur} min) — controlled start, even effort @ {target_str(race_zone)}",
            "intervals_icu_syntax": f"{r_prio}-Race: {r_label}\n- 10m {icu_target('Z1')} (Warmup)\n- {dist_km:g}km {icu_target(race_zone)} (Race Execution)",
            "scaling": scaling_meta,
        }

    if wtype == "CALIBRATION_LTHR_30M":
        wu_min, test_min, cd_min = 15, 30, 10
        if dur_cap < 55:
            cd_min = max(3, min(10, dur_cap - 40))
            wu_min = max(3, min(15, dur_cap - test_min - cd_min))
            if wu_min + test_min + cd_min > dur_cap:
                test_min = max(10, dur_cap - wu_min - cd_min)
            if wu_min + test_min + cd_min > dur_cap:
                cd_min = max(2, dur_cap - wu_min - test_min)
            if wu_min + test_min + cd_min > dur_cap:
                wu_min = max(2, dur_cap - test_min - cd_min)
        total_min = wu_min + test_min + cd_min
        title = "30m LTHR Calibration Test"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": float(test_min),
            "summary": (
                f"{wu_min}m WU @ {target_str('Z2')} | {test_min}m all-out even effort "
                f"(uncapped; final 20m avg HR = LT2; ignore pace) | {cd_min}m CD @ {target_str('Z1')}"
            ),
            "intervals_icu_syntax": with_header_notes(
                f"Warmup\n- {wu_min}m Z2 HR\n\n"
                f"30m LTHR Calibration Test\n- {test_min}m All-out even effort (no HR ceiling; final 20m avg HR = LTHR)\n\n"
                f"Cooldown\n- {cd_min}m Z1 HR",
                "Protocol: Run evenly all-out for 30 min (no HR cap); AdaptRun extracts final 20m avg HR as LT2",
            ),
            "scaling": scaling_meta,
        }

    if wtype == "CALIBRATION_AET_60M":
        lt1_target = int(round(float(zones_info.get("lt1_bpm") or (z["Z2"]["hr_max"] if "Z2" in z else 150))))
        wu_min, test_min, cd_min = 15, 60, 5
        if dur_cap < 80:
            wu_min = max(5, min(15, dur_cap - test_min - cd_min))
            if wu_min + test_min + cd_min > dur_cap:
                test_min = max(10, dur_cap - wu_min - cd_min)
            if wu_min + test_min + cd_min > dur_cap:
                cd_min = max(2, dur_cap - wu_min - test_min)
            if wu_min + test_min + cd_min > dur_cap:
                wu_min = max(2, dur_cap - test_min - cd_min)
        total_min = wu_min + test_min + cd_min
        title = "60m AeT Drift Test"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": 0.0,
            "summary": (
                f"{wu_min}m WU @ {target_str('Z1')} | {test_min}m flat steady effort pinned near "
                f"{lt1_target} bpm (Pa:Hr < 5% verifies LT1) | {cd_min}m CD @ {target_str('Z1')}"
            ),
            "intervals_icu_syntax": with_header_notes(
                f"Warmup\n- {wu_min}m Z1 HR\n\n"
                f"60m AeT Drift Test\n- {test_min}m Z2 HR (Steady flat effort near {lt1_target} bpm)\n\n"
                f"Cooldown\n- {cd_min}m Z1 HR",
                f"Protocol: Choose flat cool route; hold steady HR near {lt1_target} bpm for Pa:Hr drift test",
            ),
            "scaling": scaling_meta,
        }

    if wtype == "REST":
        return {
            "title": "Rest & Autonomic Recovery",
            "duration_min": 0,
            "quality_min": 0.0,
            "summary": "Complete rest or 20 min mobility walk.",
            "intervals_icu_syntax": "Rest Day\n- 20m Z1 HR (Optional walk / mobility)",
            "scaling": scaling_meta,
        }

    if wtype == "EASY_AEROBIC":
        if volume_scale < 1.0:
            total_min = _round5(45.0 * volume_scale, 20, min(40, dur_cap))
            title = "Return-to-Run Easy Aerobic"
        elif target_minutes:
            total_min = max(20, min(int(target_minutes), dur_cap))
            title = f"Easy Aerobic Run ({phase_bucket.title()})"
        else:
            race_bonus = 1.08 if dist_km >= 35.0 else (1.00 if dist_km >= 18.0 else 0.92)
            total_min = _round5(45.0 * ctl_factor * phase_mult * race_bonus, 25, min(80, dur_cap))
            title = f"Easy Aerobic Run ({phase_bucket.title()})"
        wu_min = 5 if total_min <= 30 else 10
        main_min = total_min - wu_min
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": 0.0,
            "summary": f"{total_min} min steady @ {target_str('Z2')}",
            "intervals_icu_syntax": f"{title}\n- {wu_min}m {icu_target('Z1')}\n- {main_min}m {icu_target('Z2')}",
            "scaling": scaling_meta,
        }

    if wtype == "EASY_STRIDES":
        strides = 4 if phase_bucket in ("TAPER", "RECOVERY") else (8 if ctl_clamped >= 60 else 6)
        if target_minutes:
            base_m = max(20, min(int(target_minutes), dur_cap))
        else:
            taper_s = 1.0 if has_macro_budget else (0.75 if phase_bucket == "TAPER" else 1.0)
            base_m = _round5(42.0 * ctl_factor * taper_s, 25, min(70, dur_cap))
        stride_set_min = strides * 1
        easy_m = max(12, base_m - stride_set_min)
        if easy_m + stride_set_min > dur_cap:
            strides = max(2, min(strides, dur_cap - 12))
            stride_set_min = strides * 1
            easy_m = max(10, dur_cap - stride_set_min)
        total_min = easy_m + stride_set_min
        title = f"Easy + {strides}x20s Strides ({phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": 0.0,
            "summary": f"{easy_m}m @ {target_str('Z2')} + {strides}x20s neuromuscular strides (40s easy jog)",
            "intervals_icu_syntax": (
                f"Easy + Strides\n- {easy_m}m {icu_target('Z2')}\n\n"
                f"Strides {strides}x\n- 20s {icu_target('Z5')}\n- 40s {icu_target('Z1')}"
            ),
            "scaling": scaling_meta,
        }

    if wtype == "ASSESSMENT_6M_MAS":
        wu_min, str_min, test_min, cd_min = 15, 3, 6, 10
        if dur_cap < wu_min + str_min + test_min + cd_min:
            wu_min = max(5, min(wu_min, dur_cap - str_min - test_min - cd_min))
        if dur_cap < wu_min + str_min + test_min + cd_min:
            cd_min = max(3, min(cd_min, dur_cap - wu_min - str_min - test_min))
        if dur_cap < wu_min + str_min + test_min + cd_min:
            str_min = max(0, dur_cap - wu_min - test_min - cd_min)
        if dur_cap < wu_min + str_min + test_min + cd_min:
            test_min = max(4, dur_cap - wu_min - str_min - cd_min)
        total_min = wu_min + str_min + test_min + cd_min

        cs_ms = float(zones_info.get("cs_speed_ms") or 0.0)
        if cs_ms <= 0.0 and zones_info.get("cs_pace_sec_km"):
            cs_ms = 1000.0 / max(150.0, float(zones_info["cs_pace_sec_km"]))
        d_prime_m = float(zones_info.get("d_prime_m") or 180.0)
        if cs_ms > 2.0:
            mas_ms = cs_ms + max(0.0, min(500.0, d_prime_m)) / 360.0
            mas_pace_s = (1000.0 / max(2.2, mas_ms)) * heat_mult
            mas_fast = _fmt_pace(mas_pace_s * 0.97).replace("/km", "")
            mas_slow = _fmt_pace(mas_pace_s * 1.03)
            target_6m_lbl = f"{mas_fast}-{mas_slow} (MAS ±3% / open Z5)"
            icu_6m_tgt = f"{mas_fast}-{mas_slow} Pace" if modality != "HR_ONLY" else "Z5 HR"
        else:
            target_6m_lbl = f"{target_str('Z5')} (all-out even effort)"
            icu_6m_tgt = icu_target("Z5")

        stride_block = (
            f"Activation Strides {str_min}x\n- 20s {icu_target('Z5')}\n- 40s {icu_target('Z1')}\n\n"
            if str_min > 0 else ""
        )
        stride_sum = f" + {str_min}x20s strides" if str_min > 0 else ""
        title = "6-Minute MAS Assessment"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": float(test_min),
            "summary": (
                f"{wu_min}m WU @ {target_str('Z2')}{stride_sum} | "
                f"{test_min}m all-out even-paced effort @ {target_6m_lbl} (calibrates v_m / MAS & D') | "
                f"{cd_min}m CD @ {target_str('Z1')}"
            ),
            "intervals_icu_syntax": with_header_notes(
                f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\n"
                f"{stride_block}"
                f"6m MAS Assessment\n- {test_min}m {icu_6m_tgt}\n\n"
                f"Cooldown\n- {cd_min}m {icu_target('Z1')}",
                "Protocol: Evenly paced 6-minute all-out effort on flat track/road to calibrate v_m (MAS) & D'",
            ),
            "scaling": scaling_meta,
        }

    if wtype == "ASSESSMENT_3K_CS":
        cs_ms = float(zones_info.get("cs_speed_ms") or 0.0)
        if cs_ms <= 0.0 and zones_info.get("cs_pace_sec_km"):
            cs_ms = 1000.0 / max(150.0, float(zones_info["cs_pace_sec_km"]))
        d_prime_m = float(zones_info.get("d_prime_m") or 180.0)
        if cs_ms > 2.0:
            t_3200_s = max(480.0, (3200.0 - max(0.0, min(500.0, d_prime_m))) / cs_ms)
            pred_pace_3k = (t_3200_s / 3.2) * heat_mult
            test_min = max(8, min(25, int(round(t_3200_s / 60.0))))
            pace_fast_3k = _fmt_pace(pred_pace_3k * 0.98).replace("/km", "")
            pace_slow_3k = _fmt_pace(pred_pace_3k * 1.02)
            target_3k_lbl = f"{pace_fast_3k}-{pace_slow_3k} (Z5 model CS+D' pace)"
            icu_3k_tgt = f"{pace_fast_3k}-{pace_slow_3k} Pace" if modality != "HR_ONLY" else "Z5 HR"
        else:
            test_min = 14
            target_3k_lbl = target_str("Z5")
            icu_3k_tgt = icu_target("Z5")

        wu_min, str_min, cd_min = 15, 3, 10
        if dur_cap < wu_min + str_min + test_min + cd_min:
            wu_min = max(5, min(wu_min, dur_cap - str_min - test_min - cd_min))
        if dur_cap < wu_min + str_min + test_min + cd_min:
            cd_min = max(3, min(cd_min, dur_cap - wu_min - str_min - test_min))
        if dur_cap < wu_min + str_min + test_min + cd_min:
            str_min = max(0, dur_cap - wu_min - test_min - cd_min)
        if dur_cap < wu_min + str_min + test_min + cd_min:
            test_min = max(8, dur_cap - wu_min - str_min - cd_min)
        total_min = wu_min + str_min + test_min + cd_min

        stride_block = (
            f"Activation Strides {str_min}x\n- 20s {icu_target('Z5')}\n- 40s {icu_target('Z1')}\n\n"
            if str_min > 0 else ""
        )
        stride_sum = f" + {str_min}x20s strides" if str_min > 0 else ""
        title = "3.2 km Critical Speed Assessment"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": float(test_min),
            "summary": (
                f"{wu_min}m WU @ {target_str('Z2')}{stride_sum} | "
                f"3.2 km (~{test_min}m) steady maximal TT @ {target_3k_lbl} (calibrates CS & E_l) | "
                f"{cd_min}m CD @ {target_str('Z1')}"
            ),
            "intervals_icu_syntax": with_header_notes(
                f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\n"
                f"{stride_block}"
                f"3.2 km CS Assessment\n- 3.2km {icu_3k_tgt}\n\n"
                f"Cooldown\n- {cd_min}m {icu_target('Z1')}",
                "Protocol: Flat 3.2 km (2 mi) steady maximal effort to calibrate Critical Speed (CS) & endurance",
            ),
            "scaling": scaling_meta,
        }

    if wtype == "TEMPO_Z3":
        base_tempo = 15 if phase_bucket in ("TAPER", "RECOVERY") else (30 if (phase_bucket == "PEAK" and dist_km >= 21.1) else 20)
        tempo_min = _round5(base_tempo, 12, 45)
        if q_tss_applicable or prog_applied:
            tempo_min = max(10, min(50, int(round(tempo_min * eff_q_scale))))
        wu_min, cd_min = 10, 10
        if dur_cap < wu_min + tempo_min + cd_min and dur_cap < 40:
            wu_min = cd_min = 5
        total_min = min(dur_cap, wu_min + tempo_min + cd_min)
        tempo_actual = max(10, total_min - wu_min - cd_min)
        total_min = wu_min + tempo_actual + cd_min
        title = f"Aerobic Tempo {tempo_actual}m Z3 ({phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": float(tempo_actual),
            "summary": f"{wu_min}m WU @ {target_str('Z2')} | {tempo_actual}m steady @ {target_str('Z3')} | {cd_min}m CD @ {target_str('Z1')}",
            "intervals_icu_syntax": f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\nTempo\n- {tempo_actual}m {icu_target('Z3')}\n\nCooldown\n- {cd_min}m {icu_target('Z1')}",
            "scaling": scaling_meta,
        }

    if wtype == "HILL_REPS":
        reps = 4 if phase_bucket in ("TAPER", "RECOVERY") else (8 if (phase_bucket in ("BASE", "BUILD") and ctl_clamped >= 55) else 6)
        reps = _apply_q_rep_scale(reps, 3)
        wu_min, cd_min = 15, 10
        rep_s = int(d_sizing["rep_sec"]) if d_sizing.get("applied") else 45
        jog_m = int(d_sizing["jog_m"]) if d_sizing.get("applied") else 2
        def _hill_total(n: int) -> int:
            return wu_min + int(round((n * rep_s) / 60.0)) + n * jog_m + cd_min
        while _hill_total(reps) > dur_cap and reps > 3:
            reps -= 1
        while _hill_total(reps) > dur_cap and wu_min > 10:
            wu_min -= 1
        while _hill_total(reps) > dur_cap and cd_min > 5:
            cd_min -= 1
        while _hill_total(reps) > dur_cap and wu_min > 5:
            wu_min -= 1
        total_min = _hill_total(reps)
        # Target uphill effort/HR instead of flat Z4 pace (grade distorts pace targets on hill repeats)
        z4_hr = z.get("Z4", {})
        hill_tgt_str = f"{z4_hr.get('hr_min', 165)}-{z4_hr.get('hr_max', 176)} bpm (Z4 HR / uphill effort)"
        title = f"Hill Repeats {reps}x{rep_s}s ({phase_bucket.title()})"
        dp_hill_note = f" | {d_sizing['rationale']}" if d_sizing.get("applied") else ""
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": round((reps * rep_s) / 60.0, 2),
            "summary": f"{wu_min}m WU @ {target_str('Z2')} | {reps}x{rep_s}s uphill @ {hill_tgt_str} ({jog_m}m jog down) | {cd_min}m CD @ {target_str('Z1')}{vert_cue(0.25)}{dp_hill_note}",
            "intervals_icu_syntax": with_header_notes(
                f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\n"
                f"Hill Repeats {reps}x\n- {rep_s}s Z4 HR (Uphill effort)\n- {jog_m}m {icu_target('Z1')}\n\n"
                f"Cooldown\n- {cd_min}m {icu_target('Z1')}",
                vert_note(0.25),
            ),
            "scaling": scaling_meta,
        }

    if wtype == "THRESHOLD":
        if phase_bucket in ("TAPER", "RECOVERY"):
            reps, rep_min, rec_min = (2, 6, 2) if ctl_clamped < 55 else (3, 5, 2)
        elif phase_bucket == "BASE":
            reps, rep_min, rec_min = (3, 6, 2) if ctl_clamped < 55 else (3, 8, 2)
        elif phase_bucket == "PEAK":
            if dist_km >= 35.0:
                reps, rep_min, rec_min = (3, 12, 3) if ctl_clamped >= 55 else (3, 10, 2)
            elif dist_km >= 18.0:
                reps, rep_min, rec_min = (4, 10, 2) if ctl_clamped >= 60 else (4, 8, 2)
            else:
                reps, rep_min, rec_min = (5, 6, 2) if ctl_clamped >= 55 else (4, 6, 2)
        else:
            if dist_km >= 35.0:
                reps, rep_min, rec_min = (3, 10, 2) if ctl_clamped >= 55 else (3, 8, 2)
            else:
                reps, rep_min, rec_min = (4, 8, 2) if ctl_clamped >= 50 else (3, 8, 2)

        reps, rep_min = _apply_q_work_scale(reps, rep_min, min_r=2, min_rep_m=5)

        wu_min, cd_min = 15, 10
        eff_cap = dur_cap
        if target_minutes:
            budget_m = int(target_minutes)
            eff_cap = min(dur_cap, max(35, budget_m))
        wu_min, cd_min, reps, rep_min, rec_min, total_min = _fit_interval_session(
            wu_min, cd_min, reps, rep_min, rec_min, eff_cap, min_reps=2, min_rep_min=5
        )

        title = f"Lactate Threshold {reps}x{rep_min}m ({phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": float(reps * rep_min),
            "summary": (
                f"{wu_min}m WU @ {target_str('Z2')} | {reps}x{rep_min}m @ {target_str('Z4')} "
                f"({rec_min}m jog) | {cd_min}m CD @ {target_str('Z1')} (~{total_min} min)"
            ),
            "intervals_icu_syntax": (
                f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\n"
                f"Main Set {reps}x\n- {rep_min}m {icu_target('Z4')}\n- {rec_min}m {icu_target('Z1')}\n\n"
                f"Cooldown\n- {cd_min}m {icu_target('Z1')}"
            ),
            "scaling": scaling_meta,
        }

    if wtype == "VO2MAX":
        if phase_bucket in ("TAPER", "RECOVERY"):
            reps, rep_min, rec_min = 3, 3, 2
        elif phase_bucket == "BASE":
            reps, rep_min, rec_min = (4, 3, 2) if ctl_clamped < 60 else (5, 3, 2)
        elif phase_bucket == "PEAK":
            reps, rep_min, rec_min = (6, 4, 3) if ctl_clamped >= 60 else (5, 4, 3)
        else:
            reps, rep_min, rec_min = (5, 4, 3) if ctl_clamped >= 55 else (4, 4, 3)

        if d_sizing.get("applied"):
            target_q = reps * rep_min
            rep_min = int(d_sizing["rep_min"])
            rec_min = int(d_sizing["rec_min"])
            reps = max(3, min(7, int(round(target_q / max(1, rep_min)))))

        reps, rep_min = _apply_q_work_scale(reps, rep_min, min_r=2, min_rep_m=3)

        wu_min, cd_min = 15, 10
        eff_cap = dur_cap
        if target_minutes:
            budget_m = int(target_minutes)
            eff_cap = min(dur_cap, max(35, budget_m))
        wu_min, cd_min, reps, rep_min, rec_min, total_min = _fit_interval_session(
            wu_min, cd_min, reps, rep_min, rec_min, eff_cap, min_reps=2, min_rep_min=3
        )

        title = f"VO2max Repeats {reps}x{rep_min}m ({phase_bucket.title()})"
        dp_vo2_note = f" | {d_sizing['rationale']}" if d_sizing.get("applied") else ""
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": float(reps * rep_min),
            "summary": (
                f"{wu_min}m WU @ {target_str('Z2')} | {reps}x{rep_min}m @ {target_str('Z5')} "
                f"({rec_min}m jog) | {cd_min}m CD @ {target_str('Z1')} (~{total_min} min){dp_vo2_note}"
            ),
            "intervals_icu_syntax": (
                f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\n"
                f"Main Set {reps}x\n- {rep_min}m {icu_target('Z5')}\n- {rec_min}m {icu_target('Z1')}\n\n"
                f"Cooldown\n- {cd_min}m {icu_target('Z1')}"
            ),
            "scaling": scaling_meta,
        }

    if wtype == "SUSTAINED_CLIMB":
        reps = 3 if (phase_bucket == "PEAK" or ctl_clamped >= 55) else 2
        rep_min = 12 if (dist_km >= 50.0 and phase_bucket == "PEAK") else (10 if ctl_clamped >= 55 else 8)
        rec_min = 3
        reps, rep_min = _apply_q_work_scale(reps, rep_min, min_r=2, min_rep_m=6)
        wu_min, cd_min = 15, 10
        wu_min, cd_min, reps, rep_min, rec_min, total_min = _fit_interval_session(
            wu_min, cd_min, reps, rep_min, rec_min, dur_cap, min_reps=2, min_rep_min=6
        )
        title = f"Sustained Road Climbs {reps}x{rep_min}m ({phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": float(reps * rep_min),
            "summary": (
                f"{wu_min}m WU @ {target_str('Z2')} | {reps}x{rep_min}m continuous climb (4-7% road grade) @ {target_str('Z3')} "
                f"({rec_min}m easy jog down) | {cd_min}m CD @ {target_str('Z1')}{vert_cue(0.30)}"
            ),
            "intervals_icu_syntax": with_header_notes(
                f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\n"
                f"Sustained Climbs {reps}x\n- {rep_min}m {icu_target('Z3')}\n- {rec_min}m {icu_target('Z1')}\n\n"
                f"Cooldown\n- {cd_min}m {icu_target('Z1')}",
                vert_note(0.30),
            ),
            "scaling": scaling_meta,
        }

    if wtype == "DOWNHILL_CONDITIONING":
        reps = 6 if (dist_km >= 55.0 and phase_bucket == "PEAK") else (5 if ctl_clamped >= 55 else 4)
        rep_min, rec_min = 4, 2
        reps = _apply_q_rep_scale(reps, 2)
        wu_min, cd_min = 15, 10
        wu_min, cd_min, reps, rep_min, rec_min, total_min = _fit_interval_session(
            wu_min, cd_min, reps, rep_min, rec_min, dur_cap, min_reps=3, min_rep_min=3
        )
        title = f"Downhill Eccentric Conditioning {reps}x{rep_min}m ({phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": 0.0,
            "summary": (
                f"{wu_min}m WU @ {target_str('Z2')} | {reps}x{rep_min}m controlled paved descent (-3% to -6%, high cadence, light feet) "
                f"@ {target_str('Z2')} ({rec_min}m easy jog) | {cd_min}m CD @ {target_str('Z1')}"
            ),
            "intervals_icu_syntax": with_header_notes(
                f"Warmup\n- {wu_min}m {icu_target('Z2')}\n\n"
                f"Downhill Conditioning {reps}x\n- {rep_min}m {icu_target('Z2')}\n- {rec_min}m {icu_target('Z1')}\n\n"
                f"Cooldown\n- {cd_min}m {icu_target('Z1')}",
                "Eccentric Focus: Relaxed stride, quick cadence, zero overstriding",
            ),
            "scaling": scaling_meta,
        }

    if wtype == "MEDIUM_LONG_RUN":
        base_mlr = 75.0 if dist_km >= 35.0 else 65.0
        mlr_hi = min(80, dur_cap)
        mlr_lo = min(60, mlr_hi)
        if target_minutes:
            total_min = max(mlr_lo, min(mlr_hi, int(target_minutes)))
        else:
            total_min = _round5(base_mlr, mlr_lo, mlr_hi)
        total_min = _apply_frandsen_cap(total_min, z2_sec_km)
        wu_min = 5 if total_min <= 35 else 10
        main_min = max(15, total_min - wu_min)
        total_min = wu_min + main_min
        mlr_fuel_cue = " | Fueling & hydration: fluids + 30-60g carbs/hr" if total_min >= 70 else ""
        mlr_fuel_note = (
            "Fueling & Hydration Cue: fluids, electrolytes + 30-60g carbs/hr"
            if total_min >= 70
            else ""
        )
        title = f"Medium-Long Run ({total_min}m • {phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": 0.0,
            "summary": (
                f"{total_min} min steady aerobic durability: {wu_min}m @ {target_str('Z1')} + "
                f"{main_min}m steady @ {target_str('Z2')}{vert_cue(0.22)}{mlr_fuel_cue}"
            ),
            "intervals_icu_syntax": with_header_notes(
                f"Medium-Long Run\n- {wu_min}m {icu_target('Z1')}\n- {main_min}m {icu_target('Z2')}",
                vert_note(0.22),
                mlr_fuel_note,
            ),
            "scaling": scaling_meta,
        }

    if wtype == "B2B_FATIGUE_RUN":
        base_b2b = 115.0 if dist_km >= 66.0 else 90.0
        b2b_hi = 150 if dist_km >= 66.0 else 115
        if target_minutes:
            total_min = min(b2b_hi, dur_cap, max(70, int(target_minutes)))
        else:
            total_min = _round5(base_b2b, 70, min(b2b_hi, dur_cap))
        total_min = _apply_frandsen_cap(total_min, z2_sec_km)
        wu_min = 5 if total_min <= 35 else 10
        main_min = max(15, total_min - wu_min)
        total_min = wu_min + main_min
        title = f"Back-to-Back Fatigue Run ({total_min}m • {phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": 0.0,
            "summary": f"{total_min} min on pre-fatigued legs: {wu_min}m @ {target_str('Z1')} + {main_min}m steady @ {target_str('Z2')}{vert_cue(0.25)}",
            "intervals_icu_syntax": with_header_notes(
                f"Back-to-Back Fatigue Run\n- {wu_min}m {icu_target('Z1')}\n- {main_min}m {icu_target('Z2')}",
                vert_note(0.25),
                fueling_note(total_min),
            ),
            "scaling": scaling_meta,
        }

    # LONG_RUN: dynamically scaled up to 150m (<=25k), 180m (Marathon), 210m (Ultra)
    if dist_km >= 50.0:
        base_long = 145.0
    elif dist_km >= 35.0:
        base_long = 122.0
    elif dist_km >= 18.0:
        base_long = 95.0
    else:
        base_long = 75.0

    if target_minutes:
        total_min = min(lr_ceiling, dur_cap, max(45, int(target_minutes)))
    else:
        total_min = _round5(base_long * ctl_factor * phase_mult, 60, min(lr_ceiling, dur_cap))

    is_prog_lr = phase_bucket in ("BUILD", "PEAK") and dist_km >= 18.0 and total_min >= 85
    lr_cap_pace = (z2_sec_km * 0.80 + z3_sec_km * 0.20) if is_prog_lr else z2_sec_km
    capped_lr_min = _apply_frandsen_cap(total_min, lr_cap_pace)
    if is_prog_lr and capped_lr_min < 85:
        scaling_meta["frandsen_cap_applied"] = False
        scaling_meta.pop("frandsen_uncapped_min", None)
        total_min = _apply_frandsen_cap(total_min, z2_sec_km)
    else:
        total_min = capped_lr_min

    if phase_bucket in ("BUILD", "PEAK") and dist_km >= 18.0 and total_min >= 85:
        z3_min = 30 if (phase_bucket == "PEAK" and dist_km >= 35.0 and total_min >= 115) else (20 if phase_bucket == "PEAK" else 15)
        z2_min = total_min - z3_min
        title = f"Progressive Long Run ({total_min}m • {phase_bucket.title()})"
        return {
            "title": title,
            "duration_min": total_min,
            "quality_min": 0.0,
            "summary": f"{total_min} min total: {z2_min}m @ {target_str('Z2')} + final {z3_min}m @ {target_str('Z3')}{vert_cue(0.45)}",
            "intervals_icu_syntax": with_header_notes(
                f"Long Run\n- {z2_min}m {icu_target('Z2')}\n- {z3_min}m {icu_target('Z3')}",
                vert_note(0.45),
                fueling_note(total_min),
            ),
            "scaling": scaling_meta,
        }

    title = f"Aerobic Long Run ({total_min}m • {phase_bucket.title()})"
    return {
        "title": title,
        "duration_min": total_min,
        "quality_min": 0.0,
        "summary": f"{total_min} min steady aerobic @ {target_str('Z2')}{vert_cue(0.45)}",
        "intervals_icu_syntax": with_header_notes(
            f"Long Run\n- {total_min}m {icu_target('Z2')}",
            vert_note(0.45),
            fueling_note(total_min),
        ),
        "scaling": scaling_meta,
    }


def build_prescription_record(adaptation: dict, zones_info: dict) -> PrescriptionRecord:
    """Converts a daily adaptation output into a persisted PrescriptionRecord for automated compliance scoring."""
    wtype = adaptation["adapted_type"].upper()
    wo = adaptation["workout"]
    z_map = {z["zone"]: z for z in zones_info.get("zones", [])}
    explicit_q = wo.get("quality_min")

    scaling_d = float((wo.get("scaling") or {}).get("target_race_distance_km") or 21.1)
    if wtype == "REST":
        target_z, q_min = "Z1", 0.0
    elif wtype == "RACE_EXECUTION":
        target_z = "Z4" if scaling_d <= 21.5 else ("Z3" if scaling_d <= 45.0 else "Z2")
        q_min = float(explicit_q) if explicit_q is not None else float(wo.get("duration_min", 60)) * 0.60
    elif wtype in ("EASY_AEROBIC", "EASY_STRIDES", "MEDIUM_LONG_RUN", "LONG_RUN", "B2B_FATIGUE_RUN", "DOWNHILL_CONDITIONING", "CALIBRATION_AET_60M"):
        target_z, q_min = "Z2", 0.0
    elif wtype == "CALIBRATION_LTHR_30M":
        target_z = "Z4"
        q_min = float(explicit_q) if explicit_q is not None else 30.0
    elif wtype == "ASSESSMENT_6M_MAS":
        target_z = "Z5"
        q_min = float(explicit_q) if explicit_q is not None else 6.0
    elif wtype == "ASSESSMENT_3K_CS":
        target_z = "Z5"
        q_min = float(explicit_q) if explicit_q is not None else 14.0
    elif wtype in ("TEMPO_Z3", "SUSTAINED_CLIMB"):
        target_z = "Z3"
        q_min = float(explicit_q) if explicit_q is not None else max(12.0, float(wo.get("duration_min", 60)) * 0.25)
    elif wtype in ("THRESHOLD", "HILL_REPS"):
        target_z = "Z4"
        q_min = float(explicit_q) if explicit_q is not None else max(10.0, float(wo.get("duration_min", 50)) - 25.0) * 0.70
    else:  # VO2MAX
        target_z = "Z5"
        q_min = float(explicit_q) if explicit_q is not None else max(9.0, float(wo.get("duration_min", 45)) - 25.0) * 0.55

    zi = z_map.get(target_z, {})
    target_pace = zi.get("pace_slow_sec")
    use_hr = (adaptation["modality"] == "HR_ONLY") or (
        adaptation["modality"] == "HYBRID" and zi.get("hybrid_metric") == "HR"
    )
    heat_pen = float((wo.get("scaling") or {}).get("heat_pace_penalty_pct") or 0.0)
    if target_pace is not None and (not use_hr) and heat_pen > 0.0:
        target_pace = round(float(target_pace) * (1.0 + heat_pen / 100.0), 1)

    return PrescriptionRecord(
        day=date.fromisoformat(adaptation["date"]),
        workout_type=wtype,
        title=wo["title"],
        target_duration_min=float(wo.get("duration_min", 0)),
        target_zone=target_z,
        target_quality_min=round(q_min, 1),
        modality=adaptation["modality"],
        target_pace_sec_km=target_pace,
        target_hr_max=zi.get("hr_max"),
        indoor_treadmill=bool(adaptation.get("indoor_treadmill", False)),
    )
