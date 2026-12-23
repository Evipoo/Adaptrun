import math
import os
import threading
from dataclasses import dataclass, asdict, replace
from typing import Optional

CFG_LOCK = threading.RLock()

# Minimum LT1 -> LT2 separation (bpm) enforced by the zone engine and every zone-mutating API endpoint
MIN_LT1_LT2_GAP_BPM = 7

VALID_DAY_ROLES = {"AUTO", "PIN_LONG_RUN", "PIN_SPEEDWORK", "PIN_EASY", "UNAVAILABLE"}

DEFAULT_DAY_CONSTRAINTS = {
    "0": {"role": "AUTO", "max_duration_min": 60},          # Mon
    "1": {"role": "PIN_SPEEDWORK", "max_duration_min": 75}, # Tue
    "2": {"role": "AUTO", "max_duration_min": 60},          # Wed
    "3": {"role": "AUTO", "max_duration_min": 75},          # Thu
    "4": {"role": "UNAVAILABLE", "max_duration_min": 0},    # Fri
    "5": {"role": "PIN_LONG_RUN", "max_duration_min": 150}, # Sat
    "6": {"role": "AUTO", "max_duration_min": 75},          # Sun
}

PERSISTED_KEYS = {
    "tau1_fitness",
    "tau2_fatigue",
    "max_hr_default",
    "resting_hr_default",
    "lthr_override_bpm",
    "lthr_source",
    "lt1_override_bpm",
    "lt1_source",
    "confirmed_lt1_bpm",
    "confirmed_lt2_bpm",
    "confirmed_max_hr_bpm",
    "rejected_max_hr_bpm",
    "confirmed_zones_updated_at",
    "dismissed_zone_proposal",
    "hr_test_anchors",
    "scheduled_calibration_test",
    "dismissed_calibration_prompts",
    "auto_schedule_assessments",
    "hr_zone_model",
    "metabolic_chronic_floor",
    "mechanical_chronic_floor",
    "max_ctl_ramp_per_week",
    "starting_weekly_km_override",
    "ctl_scale_min",
    "ctl_scale_max",
    "ctl_factor_min",
    "ctl_factor_max",
    "hrv_z_downgrade",
    "hrv_z_rest",
    "hrv_cv_alert",
    "rhr_z_alert",
    "acwr_caution",
    "acwr_danger",
    "mech_acwr_caution",
    "vert_acwr_block",
    "loss_acwr_block",
    "vert_chronic_floor_m_day",
    "cardiac_cost_drift_ratio",
    "vol_ramp_2w_pct",
    "vol_ramp_low_vol_floor_km",
    "single_session_spike_pct",
    "single_session_spike_min_km",
    "adaptive_deload_streak_days",
    "macrocycle_ramp_pct",
    "compliance_min_score_pct",
    "compliance_max_easy_creep_pct",
    "sleep_downgrade_hours",
    "sleep_rest_hours",
    "training_modality",
    "intervals_athlete_id",
    "intervals_api_key",
    "auto_sync_hour",
    "weather_enabled",
    "weather_lat",
    "weather_lon",
    "heat_hr_fallback_threshold_c",
    "max_heat_dampening_pct",
    "heat_hr_fallback_wbgt_c",
    "preferred_run_hour",
    "enable_heavy_strength_guard",
    "strength_nm_threshold_multiplier",
    "strength_nm_fallback_threshold",
    "assume_generic_strength_is_lower_body",
    "push_horizon_days",
    "sync_intervals_races",
    "enable_fueling_cues",
    "enable_shoe_alerts",
    "compliance_throttle_warn_only",
    "shoe_alert_km",
    "shoe_roles",
    "date_overrides",
    "mobility_completed_dates",
    "mobility_prefs",
    "strength_completed_dates",
    "body_weight_kg",
    "enable_weekly_digest_webhook",
    "last_weekly_digest_date",
    "notification_webhook_url",
    "rtr_cleared_date",
    "next_quality_tss_modifier",
    "day_constraints",
    "weekly_schedule",
    "max_weekday_run_min",
    "max_weekly_run_hours",
    "risk_tolerance",
    "athlete_recovery",
    "plateau_notice_dismissed_until",
    "plan_keep_two_days_fixed",
    "follow_daily_plan",
    "no_race_goal",
}

VALID_SHOE_ROLES = {"DAILY", "TEMPO", "LONG_RACE", "TRAIL"}
VALID_HR_ZONE_MODELS = {"EMPIRICAL_LT1_LT2", "FRIEL_LTHR", "KARVONEN_HRR", "PCT_MAX_HR"}
VALID_HR_TEST_TYPES = {"LAB_LACTATE", "LTHR_30M", "AET_DRIFT_60M"}
VALID_CALIBRATION_TEST_TYPES = {"LTHR_30M", "AET_DRIFT_60M"}
VALID_RISK_TOLERANCES = ("VERY_LOW", "LOW", "NORMAL", "HIGH", "VERY_HIGH")
RISK_TOLERANCE_PRESETS = {
    "VERY_LOW": {"multiplier": 0.75, "caution_pct": 22.0, "rest_pct": 42.0, "label": "Very Low"},
    "LOW": {"multiplier": 0.88, "caution_pct": 26.0, "rest_pct": 48.0, "label": "Low"},
    "NORMAL": {"multiplier": 1.00, "caution_pct": 30.0, "rest_pct": 55.0, "label": "Normal"},
    "HIGH": {"multiplier": 1.12, "caution_pct": 35.0, "rest_pct": 62.0, "label": "High"},
    "VERY_HIGH": {"multiplier": 1.25, "caution_pct": 40.0, "rest_pct": 70.0, "label": "Very High"},
}


def normalize_risk_tolerance(raw) -> str:
    """Normalizes 5-level TrainAsONE-style risk tolerance; invalid values fall back to NORMAL."""
    val = str(raw or "NORMAL").strip().upper()
    return val if val in VALID_RISK_TOLERANCES else "NORMAL"
MAX_WEEKLY_RUN_HOURS_MIN = 2.0
MAX_WEEKLY_RUN_HOURS_MAX = 20.0

DEFAULT_MOBILITY_PREFS = {
    "preferred_alts": [],
    "sound_enabled": True,
    "voice_enabled": False,
    "transition_sec": 5,
    "hold_scale": 1.0,
    "rest_sec": 45,
}


def normalize_mobility_prefs(raw: Optional[dict]) -> dict:
    """Normalizes persisted mobility UI preferences with safe defaults and bounds."""
    src = raw if isinstance(raw, dict) else {}
    out = {
        "preferred_alts": [],
        "sound_enabled": DEFAULT_MOBILITY_PREFS["sound_enabled"],
        "voice_enabled": DEFAULT_MOBILITY_PREFS["voice_enabled"],
        "transition_sec": DEFAULT_MOBILITY_PREFS["transition_sec"],
        "hold_scale": DEFAULT_MOBILITY_PREFS["hold_scale"],
        "rest_sec": DEFAULT_MOBILITY_PREFS["rest_sec"],
    }
    raw_alts = src.get("preferred_alts")
    if isinstance(raw_alts, list):
        seen = set()
        cleaned = []
        for item in raw_alts:
            s = str(item or "").strip()
            if s and len(s) <= 64 and s not in seen:
                seen.add(s)
                cleaned.append(s)
        out["preferred_alts"] = cleaned[:64]

    if "sound_enabled" in src and src["sound_enabled"] is not None:
        v = src["sound_enabled"]
        out["sound_enabled"] = v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "yes")
    if "voice_enabled" in src and src["voice_enabled"] is not None:
        v = src["voice_enabled"]
        out["voice_enabled"] = v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "yes")
    if "transition_sec" in src and src["transition_sec"] is not None:
        try:
            out["transition_sec"] = max(0, min(15, int(round(float(src["transition_sec"])))))
        except (ValueError, TypeError):
            pass
    if "hold_scale" in src and src["hold_scale"] is not None:
        try:
            hs = float(src["hold_scale"])
            out["hold_scale"] = round(max(0.75, min(1.5, hs)), 2)
        except (ValueError, TypeError):
            pass
    if "rest_sec" in src and src["rest_sec"] is not None:
        try:
            out["rest_sec"] = max(15, min(120, int(round(float(src["rest_sec"])))))
        except (ValueError, TypeError):
            pass
    return out


def normalize_max_weekly_run_hours(raw) -> Optional[float]:
    """Normalizes optional weekly time-on-feet ceiling (hours, 2.0-20.0; None = disabled)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str) and raw.strip() == "":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0.0:
        return None
    return round(max(MAX_WEEKLY_RUN_HOURS_MIN, min(MAX_WEEKLY_RUN_HOURS_MAX, val)), 2)


def _valid_iso_date(raw) -> str:
    s = str(raw or "").strip()[:10]
    if len(s) != 10 or s[4] != "-" or s[7] != "-":
        return ""
    try:
        int(s[:4]); int(s[5:7]); int(s[8:10])
    except ValueError:
        return ""
    return s


def normalize_hr_test_anchors(raw) -> list:
    """Normalizes structured lab/field HR test anchors (sorted newest-first, capped at 20)."""
    if not isinstance(raw, list):
        return []
    cleaned = []
    seen_ids = set()
    seen_keys = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        t_date = _valid_iso_date(item.get("test_date"))
        t_type = str(item.get("test_type") or "").strip().upper()
        if not t_date or t_type not in VALID_HR_TEST_TYPES:
            continue

        def _opt_bpm(val, lo: int, hi: int) -> "int | None":
            if val is None or val == "":
                return None
            try:
                iv = int(round(float(val)))
            except (TypeError, ValueError):
                return None
            return iv if lo <= iv <= hi else None

        lt1 = _opt_bpm(item.get("lt1_bpm"), 90, 195)
        lt2 = _opt_bpm(item.get("lt2_bpm"), 110, 215)
        max_hr = _opt_bpm(item.get("max_hr_bpm"), 130, 225)
        if lt1 is None and lt2 is None:
            continue
        if lt1 is not None and lt2 is not None and lt2 <= lt1:
            continue
        src = str(item.get("source") or "MANUAL").strip().upper()
        if src not in ("MANUAL", "AUTO_DETECTED"):
            src = "MANUAL"
        act_id = str(item.get("activity_id") or "").strip() or None
        raw_id = str(item.get("id") or "").strip()
        if not raw_id:
            raw_id = f"test_{t_date}_{t_type}_{act_id or 'manual'}"
        dedup_key = (t_date, t_type, act_id or raw_id)
        if raw_id in seen_ids or dedup_key in seen_keys:
            continue
        seen_ids.add(raw_id)
        seen_keys.add(dedup_key)
        cleaned.append({
            "id": raw_id[:64],
            "test_date": t_date,
            "test_type": t_type,
            "lt1_bpm": lt1,
            "lt2_bpm": lt2,
            "max_hr_bpm": max_hr,
            "source": src,
            "activity_id": act_id,
            "notes": str(item.get("notes") or "").strip()[:200],
        })
    cleaned.sort(key=lambda x: (x["test_date"], x["id"]), reverse=True)
    return cleaned[:20]


def normalize_dismissed_zone_proposal(raw) -> "dict | None":
    """Normalizes persisted dismissed LT1/LT2 zone proposal marker."""
    if not isinstance(raw, dict):
        return None
    d_at = _valid_iso_date(raw.get("dismissed_at"))
    if not d_at:
        return None
    try:
        lt1 = int(round(float(raw.get("lt1_bpm", 0) or 0)))
        lt2 = int(round(float(raw.get("lt2_bpm", 0) or 0)))
        mx = int(round(float(raw.get("max_hr_bpm", 0) or 0)))
    except (TypeError, ValueError):
        return None
    if lt1 <= 0 and lt2 <= 0:
        return None
    out = {"lt1_bpm": max(0, lt1), "lt2_bpm": max(0, lt2), "dismissed_at": d_at}
    if mx > 0:
        out["max_hr_bpm"] = mx
    return out


def normalize_scheduled_calibration_test(raw) -> "dict | None":
    """Normalizes an active opt-in scheduled calibration test swap."""
    if not isinstance(raw, dict):
        return None
    t_type = str(raw.get("test_type") or "").strip().upper()
    s_date = _valid_iso_date(raw.get("scheduled_date"))
    if t_type not in VALID_CALIBRATION_TEST_TYPES or not s_date:
        return None
    c_at = _valid_iso_date(raw.get("created_at")) or s_date
    return {"test_type": t_type, "scheduled_date": s_date, "created_at": c_at}


def normalize_dismissed_calibration_prompts(raw) -> dict:
    """Normalizes snoozed calibration prompt dates keyed by LTHR_30M | AET_DRIFT_60M."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        tk = str(k or "").strip().upper()
        ds = _valid_iso_date(v)
        if tk in VALID_CALIBRATION_TEST_TYPES and ds:
            out[tk] = ds
    return out


def normalize_date_overrides(raw: dict) -> dict:
    """Normalizes single-date schedule overrides ('YYYY-MM-DD' -> {role, max_duration_min})."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, entry in raw.items():
        day_s = str(k or "").strip()[:10]
        if len(day_s) != 10 or day_s[4] != "-" or day_s[7] != "-" or not isinstance(entry, dict):
            continue
        role = str(entry.get("role", "AUTO")).strip().upper()
        if role not in VALID_DAY_ROLES:
            role = "AUTO"
        try:
            max_min = int(round(float(entry.get("max_duration_min", 60))))
        except (ValueError, TypeError):
            max_min = 60
        if role == "UNAVAILABLE":
            max_min = 0
        else:
            max_min = max(25, min(240, max_min))
        out[day_s] = {"role": role, "max_duration_min": max_min}
    return out


def normalize_shoe_roles(raw: dict) -> dict:
    """Normalizes display-only shoe role map (gear_id -> DAILY | TEMPO | LONG_RACE | TRAIL)."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        gid = str(k or "").strip()
        role = str(v or "").strip().upper()
        if gid and role in VALID_SHOE_ROLES:
            out[gid] = role
    return out


def resolve_day_constraint(cfg: "EngineConfig", target_day) -> dict:
    """Resolves effective {role, max_duration_min, is_override} for `target_day`, honoring one-off `date_overrides`."""
    constraints = normalize_day_constraints(cfg.day_constraints)
    overrides = normalize_date_overrides(getattr(cfg, "date_overrides", None) or {})
    iso = target_day.isoformat()
    if iso in overrides:
        return {**overrides[iso], "is_override": True}
    return {**constraints[str(target_day.weekday())], "is_override": False}


def normalize_next_quality_tss_modifier(raw) -> "dict | None":
    """Normalizes one-shot opt-in quality TSS scale modifier persisted in SQLite."""
    if not isinstance(raw, dict):
        return None
    try:
        scale = float(raw.get("scale", 1.0))
    except (TypeError, ValueError):
        return None
    if not (0.65 <= scale <= 0.95):
        return None
    src_date = str(raw.get("source_date") or "").strip()[:10]
    if len(src_date) != 10 or src_date[4] != "-" or src_date[7] != "-":
        return None
    try:
        pct_red = int(round(float(raw.get("pct_reduction", (1.0 - scale) * 100.0))))
    except (TypeError, ValueError):
        pct_red = int(round((1.0 - scale) * 100.0))
    pct_red = max(5, min(35, pct_red))
    return {
        "scale": round(scale, 2),
        "pct_reduction": pct_red,
        "source_date": src_date,
        "reason": str(raw.get("reason") or "Rep-Split Debrief overreach adjustment").strip()[:200],
    }


def normalize_day_constraints(raw: dict) -> dict:
    """Normalizes a 7-day constraint map ('0'..'6') with valid roles and duration caps."""
    out = {k: dict(v) for k, v in DEFAULT_DAY_CONSTRAINTS.items()}
    if not isinstance(raw, dict):
        return out
    for k, entry in raw.items():
        try:
            dow_i = int(k)
        except (ValueError, TypeError):
            continue
        if not (0 <= dow_i <= 6) or not isinstance(entry, dict):
            continue
        role = str(entry.get("role", "AUTO")).strip().upper()
        if role not in VALID_DAY_ROLES:
            role = "AUTO"
        try:
            max_min = int(round(float(entry.get("max_duration_min", out[str(dow_i)]["max_duration_min"]))))
        except (ValueError, TypeError):
            max_min = out[str(dow_i)]["max_duration_min"]
        if role == "UNAVAILABLE":
            max_min = 0
        else:
            max_min = max(25, min(240, max_min))
        out[str(dow_i)] = {"role": role, "max_duration_min": max_min}
    return out


def migrate_weekly_schedule_to_constraints(weekly_schedule: dict, max_weekday_run_min: int = 75) -> dict:
    """
    Backward-compatible migration from v3.0 fixed `weekly_schedule` ('0'..'6' -> archetype)
    into v4.0 flexible `day_constraints` ('0'..'6' -> {role, max_duration_min}).
    """
    wk_cap = max(25, min(180, int(max_weekday_run_min or 75)))
    migrated = {}
    for dow_i in range(7):
        k = str(dow_i)
        raw_val = None
        if isinstance(weekly_schedule, dict):
            raw_val = weekly_schedule.get(k) or weekly_schedule.get(dow_i)
        wtype = str(raw_val or "").strip().upper()
        is_wkday = dow_i < 5

        if wtype == "REST":
            migrated[k] = {"role": "UNAVAILABLE", "max_duration_min": 0}
        elif wtype in ("LONG_RUN", "RACE_PACE_LONG"):
            migrated[k] = {"role": "PIN_LONG_RUN", "max_duration_min": 150 if not is_wkday else max(90, wk_cap)}
        elif wtype in ("THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3"):
            migrated[k] = {"role": "PIN_SPEEDWORK", "max_duration_min": wk_cap if is_wkday else 90}
        elif wtype in ("EASY_AEROBIC", "EASY_STRIDES"):
            migrated[k] = {"role": "PIN_EASY", "max_duration_min": wk_cap if is_wkday else 75}
        else:
            migrated[k] = {"role": "AUTO", "max_duration_min": wk_cap if is_wkday else 120}
    return normalize_day_constraints(migrated)


@dataclass
class EngineConfig:
    # Coggan PMC EWMA decay constants (42d/7d; Hellard 2006 / Busso 2003 note individual Banister time constants are poorly identifiable and time-varying)
    tau1_fitness: float = 42.0
    tau2_fatigue: float = 7.0

    # Heuristic chronic floors & load ramp caps (prevents low-volume return-to-run false positives)
    metabolic_chronic_floor: float = 20.0   # heuristic minimum rTSS/day denominator
    mechanical_chronic_floor: float = 18.0  # heuristic minimum mechanical load/day denominator
    max_ctl_ramp_per_week: float = 6.0      # coaching convention max +CTL/week
    starting_weekly_km_override: float = 0.0  # 0.0 = Auto; >0 = manual Week 1 macrocycle anchor (km/wk)
    max_volume_ramp_pct: float = 0.12       # legacy weekly ramp reference (retained for compatibility)
    min_volume_ramp_km: float = 5.0         # minimum absolute km ramp floor
    vol_ramp_2w_pct: float = 0.25           # +25% 2-week running volume cap (Nielsen 2014: >30% over 2w raises risk)
    vol_ramp_low_vol_floor_km: float = 20.0 # exempt low-volume comebacks <= 20 km/wk from 2w volume ramp caution
    single_session_spike_pct: float = 0.15  # Frandsen (2025) single-session spike >15% above 30d longest run
    single_session_spike_min_km: float = 10.0  # minimum run distance (km) before single-session spike guard fires
    b2b_min_weekly_km: float = 60.0         # minimum weekly target km required before B2B_FATIGUE_RUN unlocks
    b2b_max_weekend_share: float = 0.50     # max combined 48h share (Sat Long Run + Sun B2B) of week_target_km
    adaptive_deload_streak_days: int = 4    # consecutive strain days to trigger adaptive deload
    risk_tolerance: str = "NORMAL"          # 5-level TrainAsONE-style scale: VERY_LOW | LOW | NORMAL | HIGH | VERY_HIGH
    athlete_recovery: dict = None           # accepted plateau recovery {"start", "end"} ISO dates, end exclusive (ADR-0008)
    plan_keep_two_days_fixed: bool = True   # daily allowance plan: only safety may change today and tomorrow
    follow_daily_plan: bool = False         # trial: send the daily allowance plan to the watch instead of the engine in charge
    no_race_goal: str = "MAINTAIN"          # daily allowance plan without a race: MAINTAIN | BUILD
    plateau_notice_dismissed_until: str = ""  # ISO date until which the plateau notice stays hidden
    macrocycle_ramp_pct: float = 0.08       # macrocycle weekly progression ramp target
    compliance_min_score_pct: float = 75.0  # heuristic 14d adherence warning/throttle threshold
    compliance_max_easy_creep_pct: float = 15.0  # heuristic 14d easy-day Z3-Z5 creep threshold

    # Heuristic CTL -> workout volume scaling bounds (Model 1.4)
    ctl_scale_min: float = 20.0
    ctl_scale_max: float = 95.0
    ctl_factor_min: float = 0.72
    ctl_factor_max: float = 1.32

    # Biometric readiness thresholds (ln(RMSSD) & 60d daily SD scale; persisted in SQLite & tunable via backtester)
    hrv_z_downgrade: float = -0.75          # Plews/Buchheit SWC-anchored (beyond -0.5 SD_daily)
    hrv_z_rest: float = -1.5
    hrv_cv_alert: float = 6.0               # % 7-day ln(RMSSD) CV volatility (Flatt & Esco 2015, 2016)
    rhr_z_alert: float = 1.0                # 60d daily-SD scale
    acwr_caution: float = 1.35
    acwr_danger: float = 1.50
    mech_acwr_caution: float = 1.50         # musculoskeletal heuristic mechanical ACWR caution threshold
    vert_acwr_block: float = 1.45           # musculoskeletal heuristic vertical climb ACWR block threshold
    loss_acwr_block: float = 1.35           # musculoskeletal heuristic eccentric descent ACWR block threshold
    vert_chronic_floor_m_day: float = 35.7  # heuristic 250 m/wk vertical/loss chronic floor (m/day)
    cardiac_cost_drift_ratio: float = 1.22  # heuristic hr_load / pace_load drift ratio (confounded by heat stress)
    pa_hr_decoupling_alert: float = 5.0     # % steady-state cardiac drift
    sleep_downgrade_hours: float = 5.5      # conservative safety margin: <5.5h sleep downgrades quality
    sleep_rest_hours: float = 4.5           # conservative safety margin: <=4.5h sleep forces rest/recovery

    # Strength neuromuscular guard heuristics (Model 5)
    enable_heavy_strength_guard: bool = True
    strength_nm_threshold_multiplier: float = 0.85
    strength_nm_fallback_threshold: float = 30.0
    assume_generic_strength_is_lower_body: bool = True

    # HR & Sanitizer thresholds
    max_hr_default: int = 190
    resting_hr_default: int = 48
    lthr_override_bpm: int = 0              # 0 = auto-detect/confirmed; >0 = locked manual LTHR (LT2)
    lthr_source: str = "AUTO"               # AUTO | CONFIRMED | MANUAL | LAB_TEST | FIELD_TEST | INTERVALS_ICU
    lt1_override_bpm: int = 0               # 0 = auto-detect/confirmed; >0 = locked manual LT1 (Z2 ceiling)
    lt1_source: str = "AUTO"                # AUTO | CONFIRMED | MANUAL | LAB_TEST | FIELD_TEST
    confirmed_lt1_bpm: int = 0              # Last explicitly confirmed active LT1 (propose-and-confirm)
    confirmed_lt2_bpm: int = 0              # Last explicitly confirmed active LT2 (propose-and-confirm)
    confirmed_max_hr_bpm: int = 0           # Last confirmed sustained Max HR
    rejected_max_hr_bpm: int = 0            # Sustained peak the athlete rejected by lowering Max HR (only higher peaks re-propose)
    confirmed_zones_updated_at: str = ""    # ISO date when active zones were last confirmed
    dismissed_zone_proposal: dict = None    # {"lt1_bpm", "lt2_bpm", "dismissed_at"}
    hr_test_anchors: list = None            # Logged/detected lab & field HR tests
    scheduled_calibration_test: dict = None # Opt-in scheduled calibration test swap
    dismissed_calibration_prompts: dict = None  # {"LTHR_30M": "YYYY-MM-DD", "AET_DRIFT_60M": "YYYY-MM-DD"}
    auto_schedule_assessments: bool = True      # Phase 3: auto-schedule stale 6m MAS / 3.2k CS assessments when GREEN
    hr_zone_model: str = "EMPIRICAL_LT1_LT2"  # EMPIRICAL_LT1_LT2 | FRIEL_LTHR | KARVONEN_HRR | PCT_MAX_HR
    cadence_lock_hr_pct: float = 0.92       # >92% MaxHR during easy GAP triggers flag
    max_plausible_speed_ms: float = 7.5     # GPS spike guard (2:13/km)
    pa_hr_min_duration_min: float = 45.0    # steady-state gate
    pa_hr_max_elev_gain_per_km: float = 15.0

    # v4.0 Flexible Day Constraints (0=Mon..6=Sun -> {role, max_duration_min})
    day_constraints: dict = None
    # Optional standalone weekly time-on-feet ceiling (hours, 2.0-20.0; None = disabled/use daily caps only)
    max_weekly_run_hours: Optional[float] = None
    # Legacy v3.0 fields retained for backward-compatible migration
    weekly_schedule: dict = None
    max_weekday_run_min: int = 75

    # Modality: "HYBRID" | "HR_ONLY" | "PACE_ONLY"
    training_modality: str = "HYBRID"

    # Weather / Heat Adaptation (Open-Meteo, persisted in SQLite)
    weather_enabled: bool = False
    weather_lat: float = 0.0
    weather_lon: float = 0.0
    heat_hr_fallback_threshold_c: float = 45.0  # Temp + Dew Point (°C) threshold for auto HR_ONLY fallback
    max_heat_dampening_pct: float = 45.0        # Configurable heuristic max heat-acclimation pace dampening (%)
    heat_hr_fallback_wbgt_c: float = 25.6       # ACSM WBGT Red band threshold (°C) for auto HR_ONLY fallback
    preferred_run_hour: int = 6                 # Planned run hour (0-23) for Open-Meteo hourly forecast

    # Intervals.icu credentials & scheduler (defaults from env, overridable via SQLite settings UI)
    intervals_athlete_id: str = os.getenv("INTERVALS_ATHLETE_ID", "")
    intervals_api_key: str = os.getenv("INTERVALS_API_KEY", "")
    auto_sync_hour: int = int(os.getenv("AUTO_SYNC_HOUR", "5"))
    push_horizon_days: int = 1              # 1, 3, or 7 days pushed to Intervals.icu calendar
    sync_intervals_races: bool = False      # Import RACE_A/B/C events from Intervals.icu calendar
    enable_fueling_cues: bool = False       # Opt-in display-only fueling cues on >=90m runs (zero compliance impact)
    enable_shoe_alerts: bool = False        # Opt-in display-only shoe retirement badge (zero readiness/compliance impact)
    compliance_throttle_warn_only: bool = False  # True = warn on low 14d adherence/creep without holding weekly ramp flat
    shoe_alert_km: float = 600.0            # Midsole replacement alert threshold (km)
    shoe_roles: dict = None                 # gear_id -> DAILY | TEMPO | LONG_RACE | TRAIL
    date_overrides: dict = None             # YYYY-MM-DD -> {role, max_duration_min} for ad-hoc single-week swaps
    mobility_completed_dates: list = None   # ISO dates where athlete completed daily mobility routine (last 90d)
    mobility_prefs: dict = None             # Persisted Stretches tab preferences (preferred alts, audio, transition, scale, rest)
    strength_completed_dates: list = None   # ISO dates where athlete completed runner strength/prehab (last 90d)
    body_weight_kg: float = 70.0            # Optional athlete weight (kg) for race-week carb-load grams/day
    enable_weekly_digest_webhook: bool = False  # Optional Sunday weekly review webhook digest
    last_weekly_digest_date: str = ""       # ISO YYYY-MM-DD of last sent weekly digest (idempotency guard)
    notification_webhook_url: str = os.getenv("ADAPTRUN_WEBHOOK_URL", "")
    rtr_cleared_date: str = ""              # ISO YYYY-MM-DD when athlete manually ended an active Return-to-Run Gate early
    next_quality_tss_modifier: dict = None  # One-shot opt-in quality TSS scale from Rep-Split Debrief
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./adaptrun.db")

    def __post_init__(self):
        if not self.weekly_schedule:
            self.weekly_schedule = {
                "0": "EASY_STRIDES",
                "1": "THRESHOLD",
                "2": "EASY_AEROBIC",
                "3": "HILL_REPS",
                "4": "REST",
                "5": "LONG_RUN",
                "6": "EASY_AEROBIC",
            }
        if not self.day_constraints:
            self.day_constraints = normalize_day_constraints(DEFAULT_DAY_CONSTRAINTS)
        else:
            self.day_constraints = normalize_day_constraints(self.day_constraints)
        self.date_overrides = normalize_date_overrides(self.date_overrides or {})
        self.shoe_roles = normalize_shoe_roles(self.shoe_roles or {})
        self.next_quality_tss_modifier = normalize_next_quality_tss_modifier(self.next_quality_tss_modifier)
        self.dismissed_zone_proposal = normalize_dismissed_zone_proposal(self.dismissed_zone_proposal)
        self.hr_test_anchors = normalize_hr_test_anchors(self.hr_test_anchors)
        self.scheduled_calibration_test = normalize_scheduled_calibration_test(self.scheduled_calibration_test)
        self.dismissed_calibration_prompts = normalize_dismissed_calibration_prompts(self.dismissed_calibration_prompts)
        zm = str(self.hr_zone_model or "EMPIRICAL_LT1_LT2").strip().upper()
        self.hr_zone_model = zm if zm in VALID_HR_ZONE_MODELS else "EMPIRICAL_LT1_LT2"
        self.risk_tolerance = normalize_risk_tolerance(self.risk_tolerance)
        self.mobility_completed_dates = sorted({str(d)[:10] for d in (self.mobility_completed_dates or []) if len(str(d)) >= 10})[-90:]
        self.mobility_prefs = normalize_mobility_prefs(self.mobility_prefs)
        self.strength_completed_dates = sorted({str(d)[:10] for d in (self.strength_completed_dates or []) if len(str(d)) >= 10})[-90:]
        self.max_weekly_run_hours = normalize_max_weekly_run_hours(self.max_weekly_run_hours)

    def export_persisted(self) -> dict:
        d = asdict(self)
        return {k: d[k] for k in PERSISTED_KEYS}

    def reset_to_defaults(self) -> None:
        """Resets all persisted configuration fields back to fresh EngineConfig defaults."""
        fresh = EngineConfig()
        for k in PERSISTED_KEYS:
            if hasattr(self, k):
                val = getattr(fresh, k)
                if isinstance(val, dict):
                    setattr(self, k, {dk: (dict(dv) if isinstance(dv, dict) else dv) for dk, dv in val.items()})
                elif isinstance(val, list):
                    setattr(self, k, list(val))
                else:
                    setattr(self, k, val)

    def apply_persisted(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        for k, v in data.items():
            if k in (
                "day_constraints",
                "max_weekly_run_hours",
                "mobility_prefs",
                "next_quality_tss_modifier",
                "dismissed_zone_proposal",
                "hr_test_anchors",
                "scheduled_calibration_test",
                "dismissed_calibration_prompts",
                "athlete_recovery",
            ):
                continue
            if k in PERSISTED_KEYS and hasattr(self, k) and v is not None:
                cur_val = getattr(self, k)
                cur_type = type(cur_val)
                try:
                    if cur_type is bool:
                        if isinstance(v, bool):
                            setattr(self, k, v)
                        else:
                            setattr(self, k, str(v).strip().lower() in ("true", "1", "yes"))
                    elif cur_type is dict and isinstance(v, dict):
                        setattr(self, k, dict(v))
                    elif cur_type is list and isinstance(v, list):
                        setattr(self, k, list(v))
                    else:
                        setattr(self, k, cur_type(v))
                except (ValueError, TypeError):
                    pass

        # Load v4.0 day_constraints if present, otherwise migrate legacy v3.0 weekly_schedule cleanly
        if data.get("day_constraints") and isinstance(data["day_constraints"], dict):
            self.day_constraints = normalize_day_constraints(data["day_constraints"])
        elif data.get("weekly_schedule") and isinstance(data["weekly_schedule"], dict):
            self.day_constraints = migrate_weekly_schedule_to_constraints(
                data["weekly_schedule"], self.max_weekday_run_min
            )
        if isinstance(data.get("date_overrides"), dict):
            self.date_overrides = normalize_date_overrides(data["date_overrides"])
        if isinstance(data.get("shoe_roles"), dict):
            self.shoe_roles = normalize_shoe_roles(data["shoe_roles"])
        if "next_quality_tss_modifier" in data:
            self.next_quality_tss_modifier = normalize_next_quality_tss_modifier(data.get("next_quality_tss_modifier"))
        if "dismissed_zone_proposal" in data:
            self.dismissed_zone_proposal = normalize_dismissed_zone_proposal(data.get("dismissed_zone_proposal"))
        if "hr_test_anchors" in data:
            self.hr_test_anchors = normalize_hr_test_anchors(data.get("hr_test_anchors"))
        if "scheduled_calibration_test" in data:
            self.scheduled_calibration_test = normalize_scheduled_calibration_test(data.get("scheduled_calibration_test"))
        if "dismissed_calibration_prompts" in data:
            self.dismissed_calibration_prompts = normalize_dismissed_calibration_prompts(data.get("dismissed_calibration_prompts"))
        if "athlete_recovery" in data:
            raw_rec = data.get("athlete_recovery")
            self.athlete_recovery = dict(raw_rec) if isinstance(raw_rec, dict) else None
        if "max_weekly_run_hours" in data:
            self.max_weekly_run_hours = normalize_max_weekly_run_hours(data.get("max_weekly_run_hours"))
        zm = str(self.hr_zone_model or "EMPIRICAL_LT1_LT2").strip().upper()
        self.hr_zone_model = zm if zm in VALID_HR_ZONE_MODELS else "EMPIRICAL_LT1_LT2"
        self.risk_tolerance = normalize_risk_tolerance(self.risk_tolerance)
        # Migrate legacy Intervals.icu profile LTHR lock into confirmed baseline so sync no longer overwrites it
        if (
            str(self.lthr_source or "").upper() == "INTERVALS_ICU"
            and int(self.lthr_override_bpm or 0) > 0
            and int(self.confirmed_lt2_bpm or 0) == 0
        ):
            self.confirmed_lt2_bpm = int(self.lthr_override_bpm)
            self.lthr_override_bpm = 0
            self.lthr_source = "CONFIRMED"
        if isinstance(data.get("mobility_completed_dates"), list):
            self.mobility_completed_dates = sorted({
                str(d)[:10] for d in data["mobility_completed_dates"] if len(str(d)) >= 10
            })[-90:]
        if "mobility_prefs" in data:
            self.mobility_prefs = normalize_mobility_prefs(data.get("mobility_prefs"))
        if isinstance(data.get("strength_completed_dates"), list):
            self.strength_completed_dates = sorted({
                str(d)[:10] for d in data["strength_completed_dates"] if len(str(d)) >= 10
            })[-90:]


def snapshot_config(cfg: EngineConfig) -> EngineConfig:
    """Returns a thread-safe deep snapshot of EngineConfig under CFG_LOCK."""
    with CFG_LOCK:
        return replace(
            cfg,
            day_constraints={k: dict(v) for k, v in (cfg.day_constraints or {}).items()},
            weekly_schedule=dict(cfg.weekly_schedule or {}),
            date_overrides={k: dict(v) for k, v in (cfg.date_overrides or {}).items()},
            shoe_roles=dict(cfg.shoe_roles or {}),
            next_quality_tss_modifier=(
                dict(cfg.next_quality_tss_modifier)
                if isinstance(cfg.next_quality_tss_modifier, dict)
                else None
            ),
            dismissed_zone_proposal=(
                dict(cfg.dismissed_zone_proposal)
                if isinstance(cfg.dismissed_zone_proposal, dict)
                else None
            ),
            hr_test_anchors=[dict(a) for a in (cfg.hr_test_anchors or [])],
            scheduled_calibration_test=(
                dict(cfg.scheduled_calibration_test)
                if isinstance(cfg.scheduled_calibration_test, dict)
                else None
            ),
            dismissed_calibration_prompts=dict(cfg.dismissed_calibration_prompts or {}),
            athlete_recovery=dict(cfg.athlete_recovery) if isinstance(cfg.athlete_recovery, dict) else None,
            mobility_completed_dates=list(cfg.mobility_completed_dates or []),
            mobility_prefs=normalize_mobility_prefs(cfg.mobility_prefs),
            strength_completed_dates=list(cfg.strength_completed_dates or []),
        )
