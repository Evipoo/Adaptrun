from contextlib import asynccontextmanager
from dataclasses import asdict
import hmac
import math
import os
import re
import tempfile
import threading
import uuid
from urllib.parse import unquote
from datetime import date, timedelta
from typing import Literal, Any, Dict, Optional
from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, PlainTextResponse, JSONResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel
from .config import (
    EngineConfig, CFG_LOCK, normalize_day_constraints, migrate_weekly_schedule_to_constraints,
    snapshot_config, resolve_day_constraint, normalize_date_overrides, VALID_SHOE_ROLES,
    normalize_next_quality_tss_modifier, VALID_HR_ZONE_MODELS, VALID_HR_TEST_TYPES,
    VALID_CALIBRATION_TEST_TYPES, normalize_hr_test_anchors, normalize_dismissed_zone_proposal,
    normalize_scheduled_calibration_test, normalize_dismissed_calibration_prompts, MIN_LT1_LT2_GAP_BPM,
    MAX_WEEKLY_RUN_HOURS_MIN, MAX_WEEKLY_RUN_HOURS_MAX, normalize_mobility_prefs,
    normalize_risk_tolerance,
)
from .models import DailyOverride, BacktestRequest, WellnessDay, RaceGoal, VALID_STATE_TAGS
from .database import (
    DB_PATH, init_db, load_activities, load_wellness, load_races, load_prescriptions,
    save_wellness, save_activities, save_races, save_synced_races, prune_missing_icu_races, save_prescriptions, get_race, delete_race,
    save_race_course, load_race_course, delete_race_course,
    save_settings, load_settings, log_post_run_feedback, set_state_tag_atomic,
    seed_realistic_dataset, clear_all_training_data, replace_all_training_data,
    save_pace_curve_points, load_pace_curve_points, save_hr_curve_points, load_hr_curve_points,
    load_activity_streams, STREAM_RETENTION_DAYS, STREAM_BACKFILL_WINDOW_DAYS, get_db_version, _bump_db_version,
    save_shadow_plan, load_shadow_plans, create_sqlite_backup, create_rolling_backup, restore_sqlite_backup, restore_sqlite_from_path, has_only_seed_data
)
from .sanitizer import sanitize_activity, detect_data_gaps
from .hr_zones import (
    enrich_activities_with_stream_pahr, apply_local_stream_time_in_zones, presanitize_activity_streams,
    evaluate_calibration_test_prompt,
    should_clear_scheduled_calibration_test,
)
from .physiology import (
    MEDICAL_BREAK_TAGS, compute_daily_metrics, estimate_lthr_and_zones,
    compute_adaptive_deload_status, estimate_threshold_pace_prefit,
    compute_adherence_profile, compute_calibration_suggestions,
    compute_aerobic_efficiency_trend, compute_shoe_mileage,
    recommend_shoe_for_workout, compute_last_execution_summary,
    compute_niggle_correlations, compute_long_run_durability_log, compute_weekly_review
)
from .planner import build_prescription_record
from .mobility import build_daily_mobility_plan, compute_mobility_streak, build_strength_prehab_plan, get_mobility_library
from .gpx_pacing import parse_gpx_course, build_race_split_band
from .selector import compute_athlete_state_vector, select_optimal_workout
from .long_run import long_run_settings
from .periodization import (
    assemble_adaptation_bundle, build_periodization_plan, recovery_inputs, apply_long_run_today, build_14day_schedule, build_training_calendar,
    summarize_plan, build_race_pacing_plan, build_race_week_countdown, project_race_day_fitness_and_times, compute_weekly_time_budget_km,
    get_primary_upcoming_race, get_target_race_distance_km, get_prev_week_phase_for_date, predict_race_times, compute_durability_profile
)
from .race_need import goal_table, normalize_ambition, race_need
from .recovery import PLATEAU_SNOOZE_DAYS, normalize_athlete_recovery
from .backtester import run_backtest
from .follow_plan import WORKOUT_TYPES, followed_adaptation, followed_schedule
from .shadow_plan import LOOKBACK_DAYS, TRIAL_DAYS, comparison, missed_days, record_shadow_plan
from .intervals_client import (
    IntervalsClient, IntervalsAPIError, parse_gap_patch_csv, parse_activities_csv,
    backfill_activity_streams,
)
from .weather import fetch_weather_for_config, maybe_backfill_activities_weather
from .scheduler import (
    start_background_scheduler, stop_background_scheduler, get_scheduler_status, update_scheduler_hour,
    run_morning_sync_and_push, run_focus_delta_sync, add_system_log, fetch_hr_curves_logged, get_system_logs, get_backup_status,
    send_morning_digest_webhook, send_weekly_digest_webhook, _SYNC_PUSH_LOCK
)

cfg = EngineConfig()

@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(os.path.dirname(os.getenv("ADAPTRUN_DB_PATH", "./adaptrun.db")) or ".", exist_ok=True)
    init_db()
    if not load_wellness() and not load_activities():
        seed_realistic_dataset()
        add_system_log("INFO", "startup", "Initialized 730-day deterministic multi-sport seed dataset.")
    persisted = load_settings()
    if persisted:
        with CFG_LOCK:
            cfg.apply_persisted(persisted)
            sync_h = cfg.auto_sync_hour
        update_scheduler_hour(sync_h)
        add_system_log("INFO", "startup", "Loaded persisted calibration, day constraints, and system settings from SQLite.")
    start_background_scheduler(cfg)
    try:
        yield
    finally:
        stop_background_scheduler()

app = FastAPI(title="AdaptRun Engine v5.12.0", version="5.12.0", lifespan=lifespan)

def _extract_request_token(request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    hdr = request.headers.get("x-adaptrun-token")
    if hdr:
        return hdr.strip()
    return unquote(request.cookies.get("adaptrun_token") or "").strip()

@app.middleware("http")
async def api_token_guard(request, call_next):
    """
    Optional shared-secret guard. When ADAPTRUN_AUTH_TOKEN is set, every /api/* call (including the
    database backup download) plus OpenAPI/docs routes must present it as `Authorization: Bearer`,
    `X-AdaptRun-Token`, or the `adaptrun_token` cookie. Unset = open (only safe on localhost).
    """
    expected = os.getenv("ADAPTRUN_AUTH_TOKEN", "").strip()
    norm_path = re.sub(r"^/+", "/", request.url.path or "/")
    is_protected = (
        norm_path.startswith("/api/")
        or norm_path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect")
    )
    if expected and is_protected:
        supplied = _extract_request_token(request)
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            return JSONResponse({"detail": "Unauthorized: missing or invalid AdaptRun access token."}, status_code=401)
    return await call_next(request)

class PlateauResponseRequest(BaseModel):
    action: Literal["accept", "dismiss", "undo"]

class SimulationRequest(BaseModel):
    hrv_z: float
    hrv_cv: float
    rhr_z: float
    sys_acwr: float
    mech_acwr: float
    single_session_spike_ratio: float = 1.0
    foster_monotony_7d: float = 1.2
    high_intensity_share_7d: float = 0.12
    risk_tolerance: Optional[str] = None
    sleep_hours: float = 7.5
    pa_hr_valid_pct: Optional[float] = None
    heavy_strength_yesterday: bool = False
    current_ctl: Optional[float] = None
    target_race_distance_km: Optional[float] = None
    macrocycle_phase: Optional[str] = None
    temp_c: Optional[float] = None
    dew_point_c: Optional[float] = None
    state_tag: str = "NORMAL"
    planned_type: str = "AUTO"
    modality: str = "HYBRID"
    indoor_treadmill: bool = False

class CalibrationRequest(BaseModel):
    tau1_fitness: float = 42.0
    tau2_fatigue: float = 7.0
    max_hr_default: int = 190
    lthr_override_bpm: int = 0
    lt1_override_bpm: Optional[int] = None
    reset_zones_to_auto: bool = False
    hr_zone_model: str = "EMPIRICAL_LT1_LT2"
    metabolic_chronic_floor: float = 20.0
    mechanical_chronic_floor: float = 18.0
    max_ctl_ramp_per_week: float = 6.0
    starting_weekly_km_override: float = 0.0
    sleep_downgrade_hours: float = 5.5
    macrocycle_ramp_pct: Optional[float] = None
    vol_ramp_2w_pct: Optional[float] = None
    vol_ramp_low_vol_floor_km: Optional[float] = None
    single_session_spike_pct: Optional[float] = None
    adaptive_deload_streak_days: Optional[int] = None
    cardiac_cost_drift_ratio: Optional[float] = None
    compliance_min_score_pct: Optional[float] = None
    compliance_max_easy_creep_pct: Optional[float] = None
    ctl_scale_min: Optional[float] = None
    ctl_scale_max: Optional[float] = None
    ctl_factor_min: Optional[float] = None
    ctl_factor_max: Optional[float] = None
    mech_acwr_caution: Optional[float] = None
    vert_acwr_block: Optional[float] = None
    loss_acwr_block: Optional[float] = None
    vert_chronic_floor_m_day: Optional[float] = None
    strength_nm_threshold_multiplier: Optional[float] = None
    strength_nm_fallback_threshold: Optional[float] = None
    enable_heavy_strength_guard: Optional[bool] = None
    assume_generic_strength_is_lower_body: Optional[bool] = None
    risk_tolerance: Optional[str] = None
    auto_schedule_assessments: Optional[bool] = None

class PlanPreviewRequest(BaseModel):
    risk_tolerance: str = "NORMAL"
    max_ctl_ramp_per_week: float = 6.0
    starting_weekly_km_override: float = 0.0

class WeeklyScheduleRequest(BaseModel):
    day_constraints: Optional[Dict[str, Dict[str, Any]]] = None
    weekly_schedule: Optional[Dict[str, str]] = None
    max_weekday_run_min: int = 75

class ThresholdsRequest(BaseModel):
    risk_tolerance: Optional[str] = None
    hrv_z_downgrade: float = -0.75
    hrv_cv_alert: float = 6.0
    rhr_z_alert: float = 1.0
    acwr_caution: float = 1.35

class SystemSettingsRequest(BaseModel):
    intervals_athlete_id: Optional[str] = None
    intervals_api_key: Optional[str] = None
    auto_sync_hour: Optional[int] = None
    training_modality: Optional[str] = None
    weather_enabled: Optional[bool] = None
    weather_lat: Optional[float] = None
    weather_lon: Optional[float] = None
    heat_hr_fallback_threshold_c: Optional[float] = None
    max_heat_dampening_pct: Optional[float] = None
    heat_hr_fallback_wbgt_c: Optional[float] = None
    preferred_run_hour: Optional[int] = None
    push_horizon_days: Optional[int] = None
    sync_intervals_races: Optional[bool] = None
    enable_fueling_cues: Optional[bool] = None
    enable_shoe_alerts: Optional[bool] = None
    compliance_throttle_warn_only: Optional[bool] = None
    shoe_alert_km: Optional[float] = None
    body_weight_kg: Optional[float] = None
    plan_keep_two_days_fixed: Optional[bool] = None
    follow_daily_plan: Optional[bool] = None
    no_race_goal: Optional[str] = None
    max_weekly_run_hours: Optional[float] = None
    clear_max_weekly_run_hours: Optional[bool] = None
    enable_weekly_digest_webhook: Optional[bool] = None
    notification_webhook_url: Optional[str] = None
    clear_notification_webhook: Optional[bool] = None

class DaySwapRequest(BaseModel):
    date_a: date
    date_b: date

class ShoeRoleRequest(BaseModel):
    gear_id: str
    role: str = "DAILY"

class RestoreBackupRequest(BaseModel):
    filename: str

class WebhookTestRequest(BaseModel):
    webhook_url: Optional[str] = None

class MobilityCompleteRequest(BaseModel):
    day: Optional[date] = None
    completed: bool = True

class MobilityPrefsRequest(BaseModel):
    preferred_alts: Optional[list[str]] = None
    sound_enabled: Optional[bool] = None
    voice_enabled: Optional[bool] = None
    transition_sec: Optional[int] = None
    hold_scale: Optional[float] = None
    rest_sec: Optional[int] = None

class RpeLogRequest(BaseModel):
    day: date
    rpe: float
    expected_rpe: float = 5.0
    failed_workout: bool = False
    injury_flag: bool = False
    niggle_notes: str = ""

class RaceCreateRequest(BaseModel):
    name: str
    race_date: date
    distance_km: float
    priority: str = "A"
    elevation_gain_m: float = 0.0
    elevation_loss_m: Optional[float] = None
    terrain: str = "ROAD"
    target_peak_km: Optional[float] = None
    ambition: Optional[str] = None
    goal_time_min: Optional[float] = None
    is_qualifier: bool = False

class MissedDayRequest(BaseModel):
    day: date
    reason: str

class ClearRtrGateRequest(BaseModel):
    clear_date: Optional[date] = None
    restore: bool = False

class QualityTssModifierRequest(BaseModel):
    scale: float
    source_date: date
    reason: str = "Rep-Split Debrief overreach adjustment"

class GapDismissRequest(BaseModel):
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    dismiss_all: bool = False
    gap_type: Optional[str] = None      # Optional filter: BIOMETRIC_GAP | ACTIVITY_GAP
    state_tag: str = "NO_DATA"
    notes: str = "Data unavailable (dismissed)"

class IntervalsSyncRequest(BaseModel):
    athlete_id: Optional[str] = None
    api_key: Optional[str] = None
    lookback_days: int = 365
    replace_existing: bool = False


class ZoneProposalApplyRequest(BaseModel):
    sync_to_intervals: bool = False
    lt1_bpm: Optional[int] = None
    lt2_bpm: Optional[int] = None
    max_hr_bpm: Optional[int] = None
    clear_overrides: bool = False


class ZoneProposalDismissRequest(BaseModel):
    lt1_bpm: Optional[int] = None
    lt2_bpm: Optional[int] = None
    max_hr_bpm: Optional[int] = None


class ZoneResetRequest(BaseModel):
    lt1: bool = True
    lt2: bool = True
    max_hr: bool = True


def _validate_lt1_lt2_pair(lt1: Optional[int], lt2: Optional[int]) -> None:
    """Unified LT1/LT2 guardrail for calibration, proposal apply, and HR test logging (HTTP 400)."""
    if lt1 is None or lt2 is None or int(lt1) <= 0 or int(lt2) <= 0:
        return
    if int(lt2) < int(lt1) + MIN_LT1_LT2_GAP_BPM:
        raise HTTPException(
            status_code=400,
            detail=f"LT2 ({int(lt2)} bpm) must be at least {MIN_LT1_LT2_GAP_BPM} bpm higher than LT1 ({int(lt1)} bpm).",
        )


def _auto_threshold(zones: dict, key: str, override: int, confirmed: int) -> int:
    """Automatic (non-override, non-confirmed) LT1/LT2 ('lt1' | 'lt2') from engine zone state."""
    if int(override or 0) <= 0 and int(confirmed or 0) <= 0:
        return int(zones.get(f"{key}_bpm") or 0)
    return int(zones.get(f"candidate_{key}_bpm") or 0)


def _reset_zone_baselines_locked(lt1: bool = True, lt2: bool = True, max_hr: bool = True) -> None:
    """Clears confirmed/overridden baselines back to AUTO. Caller must hold CFG_LOCK."""
    if lt1:
        cfg.lt1_override_bpm = 0
        cfg.confirmed_lt1_bpm = 0
        cfg.lt1_source = "AUTO"
    if lt2:
        cfg.lthr_override_bpm = 0
        cfg.confirmed_lt2_bpm = 0
        cfg.lthr_source = "AUTO"
    if max_hr:
        cfg.confirmed_max_hr_bpm = 0
        cfg.rejected_max_hr_bpm = 0
    if int(cfg.confirmed_lt1_bpm or 0) == 0 and int(cfg.confirmed_lt2_bpm or 0) == 0 and int(cfg.confirmed_max_hr_bpm or 0) == 0:
        cfg.confirmed_zones_updated_at = ""
    cfg.dismissed_zone_proposal = None


class HrTestCreateRequest(BaseModel):
    test_date: date
    test_type: str = "LAB_LACTATE"
    lt1_bpm: Optional[int] = None
    lt2_bpm: Optional[int] = None
    max_hr_bpm: Optional[int] = None
    notes: str = ""


class CalibrationTestScheduleRequest(BaseModel):
    test_type: str
    scheduled_date: date


def _invalidate_state_cache() -> None:
    with _STATE_CACHE_LOCK:
        _STATE_CACHE["key"] = None
        _STATE_CACHE["value"] = None



_STATE_CACHE_LOCK = threading.RLock()
_STATE_CACHE = {"key": None, "value": None}

def _get_engine_state(cfg_snap: Optional[EngineConfig] = None):
    today = date.today()
    cache_key = (get_db_version(), today.isoformat())
    with _STATE_CACHE_LOCK:
        if _STATE_CACHE["key"] == cache_key and _STATE_CACHE["value"] is not None:
            return _STATE_CACHE["value"]

    raw_acts = load_activities()
    wellness = load_wellness()
    prescriptions = load_prescriptions()
    races = load_races()
    pace_curves = load_pace_curve_points()
    hr_curves = load_hr_curve_points(db_path=DB_PATH)
    act_streams = load_activity_streams(cutoff_date=today - timedelta(days=STREAM_RETENTION_DAYS), db_path=DB_PATH)
    snap = cfg_snap or snapshot_config(cfg)
    # Pre-fit CS pace from raw activities (no stream dependency), then sanitize each cached stream
    # exactly once with CS/GAP-aware cadence-lock scrubbing and reuse it for Pa:Hr, zones, and TIZ.
    prefit_pace = estimate_threshold_pace_prefit(raw_acts, snap, pace_curve_points=pace_curves)
    act_streams = presanitize_activity_streams(act_streams, threshold_pace_sec_km=prefit_pace)
    enriched_acts = enrich_activities_with_stream_pahr(raw_acts, act_streams)
    sanitized = [sanitize_activity(a, snap, threshold_pace_sec_km=prefit_pace) for a in enriched_acts]
    zones = estimate_lthr_and_zones(
        sanitized,
        wellness,
        snap,
        pace_curve_points=pace_curves,
        hr_curve_points=hr_curves,
        activity_streams=act_streams,
        prescriptions=prescriptions,
        reference_date=today,
    )
    apply_local_stream_time_in_zones(sanitized, act_streams, zones)
    metrics = compute_daily_metrics(wellness, sanitized, snap, prescriptions=prescriptions, zones_info=zones, extend_to_today=True, races=races, today_ref=today)
    if not metrics:
        # Cold start on an empty DB: synthesize a single in-memory baseline row for today so
        # /api/dashboard and /api/calendar render cleanly instead of returning HTTP 404.
        metrics = compute_daily_metrics([WellnessDay(day=today, state_tag="NORMAL")], sanitized, snap, prescriptions=prescriptions, zones_info=zones, extend_to_today=True, races=races, today_ref=today)
    gaps = detect_data_gaps(wellness, sanitized)
    deload = compute_adaptive_deload_status(metrics, snap)
    state_tuple = (sanitized, wellness, metrics, zones, gaps, deload)
    with _STATE_CACHE_LOCK:
        _STATE_CACHE["key"] = cache_key
        _STATE_CACHE["value"] = state_tuple
    return state_tuple

def _get_live_weather(cfg_snap: Optional[EngineConfig] = None) -> Optional[dict]:
    snap = cfg_snap or snapshot_config(cfg)
    return fetch_weather_for_config(snap)

_compute_weekly_time_budget_km = compute_weekly_time_budget_km

def _build_plan(cfg_snap: EngineConfig, races, metrics, zones, adherence, horizon_weeks: int = 52) -> dict:
    return build_periodization_plan(
        races,
        horizon_weeks=horizon_weeks,
        daily_metrics=metrics,
        max_volume_ramp_pct=float(getattr(cfg_snap, "macrocycle_ramp_pct", 0.08)),
        compliance_throttle=adherence["compliance_throttle"],
        max_ctl_ramp_per_week=cfg_snap.max_ctl_ramp_per_week,
        weekly_time_budget_km=compute_weekly_time_budget_km(cfg_snap, zones),
        starting_weekly_km_override=cfg_snap.starting_weekly_km_override,
        max_weekly_run_hours=cfg_snap.max_weekly_run_hours,
        risk_tolerance=getattr(cfg_snap, "risk_tolerance", "balanced"),
        long_run_limits=long_run_settings(cfg_snap, zones),
        **recovery_inputs(metrics, cfg_snap),
    )

def _build_today_adaptation_bundle(
    planned_type: str = "AUTO",
    modality: str = "HYBRID",
    horizon_weeks: int = 52,
    indoor_treadmill: bool = False,
):
    """Single-source-of-truth builder shared by dashboard, calendar, lock-prescription, and push-today."""
    cfg_snap = snapshot_config(cfg)
    sanitized, wellness, metrics, zones, gaps, deload = _get_engine_state(cfg_snap)
    if not metrics:
        raise HTTPException(status_code=404, detail="No wellness or activity data loaded yet.")
    today = date.today()
    today_iso = today.isoformat()
    metrics_upto_today = [m for m in metrics if m["date"] <= today_iso] or metrics
    today_m = metrics_upto_today[-1]
    races = load_races()
    prescriptions = load_prescriptions()
    adherence = compute_adherence_profile(
        metrics_upto_today, sanitized, prescriptions, zones, ref_date=today,
        warn_only=cfg_snap.compliance_throttle_warn_only,
        min_compliance_pct=cfg_snap.compliance_min_score_pct,
        max_easy_creep_pct=cfg_snap.compliance_max_easy_creep_pct,
    )
    weather_info = _get_live_weather(cfg_snap)
    assembled = assemble_adaptation_bundle(
        today=today,
        sanitized=sanitized,
        metrics=metrics_upto_today,
        zones=zones,
        deload=deload,
        races=races,
        adherence=adherence,
        cfg_snap=cfg_snap,
        weather_info=weather_info,
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=horizon_weeks,
        prescriptions=prescriptions,
        indoor_treadmill=indoor_treadmill,
    )
    return {
        "cfg": cfg_snap,
        "today": today,
        "today_metric": today_m,
        "sanitized": sanitized,
        "wellness": wellness,
        "metrics": metrics_upto_today,
        "zones": zones,
        "gaps": gaps,
        "deload": deload,
        "races": races,
        "prescriptions": prescriptions,
        "adherence": adherence,
        "weather_info": weather_info,
        **assembled,
    }

@app.get("/api/dashboard")
def get_dashboard(
    planned_type: str = "AUTO",
    modality: str = "HYBRID",
    days: int = 90,
    horizon_weeks: int = 52,
    indoor_treadmill: bool = False,
):
    b = _build_today_adaptation_bundle(
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=horizon_weeks,
        indoor_treadmill=indoor_treadmill,
    )
    cfg_snap = b["cfg"]
    today = b["today"]
    sanitized, metrics, zones = b["sanitized"], b["metrics"], b["zones"]
    gaps, deload, races, adherence = b["gaps"], b["deload"], b["races"], b["adherence"]
    periodization, target_dist, active_phase = b["periodization"], b["target_dist"], b["active_phase"]
    weather_info, state_vec, adaptation = b["weather_info"], b["state_vec"], b["adaptation"]
    heat_acc = b.get("heat_acclimation")
    active_q_mod = b.get("active_quality_tss_modifier")
    ha_pct = float((heat_acc or {}).get("acclimation_pct") or 0.0)
    q_tss_scale = float(active_q_mod["scale"]) if active_q_mod else 1.0
    current_ctl = float(metrics[-1]["ctl"])

    schedule_14d = build_14day_schedule(
        today_adaptation=adaptation,
        zones_info=zones,
        modality=adaptation["modality"],
        current_ctl=current_ctl,
        target_race_distance_km=target_dist,
        macrocycle_phase=active_phase,
        cfg=cfg_snap,
        daily_metrics=metrics,
        sanitized_activities=sanitized,
        state_vector=state_vec,
        start_day=today,
        periodization=periodization,
        races=races,
        weather_info=weather_info,
        indoor_treadmill=indoor_treadmill,
        heat_acclimation_pct=ha_pct,
        quality_tss_scale=q_tss_scale,
        precomputed_horizon=b.get("precomputed_horizon"),
    )

    flagged_acts = [
        a.model_dump() for a in sanitized
        if a.cadence_lock_flagged or a.gps_spike_flagged or a.sanitizer_notes
    ][-30:]

    scored_days = [m for m in metrics if m.get("compliance_score") is not None]
    compliance_audit = [
        {
            "date": m["date"],
            "compliance_score": m["compliance_score"],
            "status": m["compliance_status"],
            "auto_failed_workout": m["auto_failed_workout"],
            "reasons": m["compliance_reasons"],
        }
        for m in reversed(scored_days[-20:])
    ]
    avg_comp = round(sum(m["compliance_score"] for m in scored_days[-14:]) / len(scored_days[-14:]), 1) if scored_days else None

    series = metrics[-days:] if (days > 0 and days < len(metrics)) else metrics
    dur_prof = compute_durability_profile(metrics)
    upcoming_a = next((r for r in races if r.race_date >= today and r.priority.upper() == "A"), None)
    race_gpx = load_race_course(upcoming_a.race_id) if upcoming_a is not None else None
    baseline_wk_km = dur_prof["weekly_km_28d"] or periodization.get("starting_weekly_km")
    race_predictions = predict_race_times(
        cs_pace_sec_km=zones.get("cs_pace_sec_km", 255.0),
        d_prime_m=zones.get("d_prime_m", 180.0),
        ctl=current_ctl,
        median_pahr_90d=dur_prof["median_pahr_90d"],
        weekly_km_28d=baseline_wk_km,
        upcoming_a_race=upcoming_a,
        gpx_course=race_gpx,
    )
    target_pred = next((p for p in race_predictions if p.get("is_target_race")), None)
    if target_pred is None and upcoming_a is not None:
        target_pred = min(
            race_predictions,
            key=lambda p: abs(float(p.get("distance_km", 0.0)) - float(upcoming_a.distance_km)),
            default=None,
        )
    race_pacing_plan = build_race_pacing_plan(
        upcoming_a, target_pred, zones, dur_prof,
        weather_info=weather_info, gpx_course=race_gpx,
        heat_acclimation=heat_acc, today=today,
    )
    proj_periodization = periodization
    if upcoming_a is not None:
        wks_needed = ((upcoming_a.race_date - (today - timedelta(days=today.weekday()))).days // 7) + 2
        if wks_needed > len(periodization.get("weeks", [])):
            proj_periodization = _build_plan(
                cfg_snap, races, metrics, zones, adherence, horizon_weeks=min(104, max(horizon_weeks, wks_needed))
            )
    race_day_projection = project_race_day_fitness_and_times(
        upcoming_a_race=upcoming_a,
        periodization=proj_periodization,
        daily_metrics=metrics,
        zones_info=zones,
        cfg=cfg_snap,
        durability_profile=dur_prof,
        current_predictions=race_predictions,
        gpx_course=race_gpx,
        today=today,
    )
    shoe_mileage = compute_shoe_mileage(sanitized, alert_km=cfg_snap.shoe_alert_km, shoe_roles=cfg_snap.shoe_roles)
    recommended_shoe = recommend_shoe_for_workout(
        shoe_mileage,
        adaptation.get("adapted_type", "REST"),
        terrain=periodization.get("target_race_terrain", "ROAD"),
    )
    last_execution = compute_last_execution_summary(metrics, sanitized, prescriptions=b["prescriptions"], today=today, zones_info=zones)
    daily_mobility = build_daily_mobility_plan(
        adaptation=adaptation,
        today_metrics=metrics[-1],
        activities=sanitized,
        mode="post_run",
        target_minutes=8,
        completed_dates=cfg_snap.mobility_completed_dates,
        today=today,
    )
    daily_mobility["prefs"] = normalize_mobility_prefs(cfg_snap.mobility_prefs)
    strength_prehab = build_strength_prehab_plan(
        macrocycle_phase=active_phase,
        day_constraints=cfg_snap.day_constraints,
        course_profile=periodization.get("target_race_course_profile", "FLAT"),
        today_metrics=metrics[-1],
        activities=sanitized,
        completed_dates=cfg_snap.strength_completed_dates,
        today=today,
        date_overrides=cfg_snap.date_overrides,
        adaptation=adaptation,
    )
    race_split_band = build_race_split_band(race_pacing_plan, gpx_course=race_gpx)
    race_week_countdown = build_race_week_countdown(
        upcoming_a,
        pacing_plan=race_pacing_plan,
        today=today,
        body_weight_kg=cfg_snap.body_weight_kg,
    )
    weekly_review = compute_weekly_review(
        metrics,
        sanitized,
        zones_info=zones,
        prescriptions=b["prescriptions"],
        today=today,
    )
    niggle_patterns = compute_niggle_correlations(metrics, sanitized, shoe_mileage=shoe_mileage)
    durability_log = compute_long_run_durability_log(sanitized, zones_info=zones, limit=15)
    cal_suggestions = compute_calibration_suggestions(metrics, cfg_snap)
    ef_trend = compute_aerobic_efficiency_trend(metrics, sanitized, zones, lookback_days=90)
    calibration_prompt = evaluate_calibration_test_prompt(
        zones_info=zones,
        today_metrics=metrics[-1],
        adaptation=adaptation,
        periodization=periodization,
        races=races,
        cfg=cfg_snap,
        activities=sanitized,
        today=today,
    )

    return {
        "latest": metrics[-1],
        "resolved_planned_type": adaptation["adapted_type"],
        "adaptation": adaptation,
        "calibration_prompt": calibration_prompt,
        "daily_mobility": daily_mobility,
        "strength_prehab": strength_prehab,
        "weekly_review": weekly_review,
        "race_week_countdown": race_week_countdown,
        "race_split_band": race_split_band,
        "niggle_patterns": niggle_patterns,
        "durability_log": durability_log,
        "last_execution": last_execution,
        "recommended_shoe": recommended_shoe,
        "state_vector": state_vec,
        "week_progress": adaptation.get("week_progress") or state_vec.get("week_progress"),
        "weather": weather_info,
        "heat_acclimation": heat_acc,
        "active_quality_tss_modifier": active_q_mod,
        "adaptive_deload": deload,
        "plateau_notice": b.get("plateau_notice"),
        "athlete_recovery": cfg_snap.athlete_recovery,
        "adherence": adherence,
        "calibration_suggestions": cal_suggestions,
        "ef_trend": ef_trend,
        "progression_memory": b.get("progression_memory"),
        "bottleneck_profile": b.get("bottleneck_profile"),
        "assessment_readiness": b.get("assessment_readiness"),
        "race_predictions": race_predictions,
        "race_day_projection": race_day_projection,
        "race_pacing_plan": race_pacing_plan,
        "shoe_mileage": shoe_mileage,
        "weekly_config": {
            "day_constraints": cfg_snap.day_constraints,
            "date_overrides": cfg_snap.date_overrides,
            "weekly_schedule": cfg_snap.weekly_schedule,
            "max_weekday_run_min": cfg_snap.max_weekday_run_min,
        },
        "scheduler": get_scheduler_status(),
        "schedule_14d": schedule_14d,
        "periodization": periodization,
        "zones": zones,
        "gaps": gaps,
        "races": [r.model_dump() for r in races],
        "series": series,
        "compliance": {
            "avg_score_14d": avg_comp,
            "scored_count": len(scored_days),
            "auto_failed_count": sum(1 for m in scored_days if m["auto_failed_workout"]),
            "audit": compliance_audit,
        },
        "calibration": {
            "tau1_fitness": cfg_snap.tau1_fitness,
            "tau2_fatigue": cfg_snap.tau2_fatigue,
            "max_hr_default": cfg_snap.max_hr_default,
            "lthr_override_bpm": cfg_snap.lthr_override_bpm,
            "lthr_source": cfg_snap.lthr_source,
            "lt1_override_bpm": cfg_snap.lt1_override_bpm,
            "lt1_source": cfg_snap.lt1_source,
            "confirmed_lt1_bpm": cfg_snap.confirmed_lt1_bpm,
            "confirmed_lt2_bpm": cfg_snap.confirmed_lt2_bpm,
            "confirmed_max_hr_bpm": cfg_snap.confirmed_max_hr_bpm,
            "confirmed_zones_updated_at": cfg_snap.confirmed_zones_updated_at,
            "hr_test_anchors": cfg_snap.hr_test_anchors,
            "scheduled_calibration_test": cfg_snap.scheduled_calibration_test,
            "hr_zone_model": cfg_snap.hr_zone_model,
            "metabolic_chronic_floor": cfg_snap.metabolic_chronic_floor,
            "mechanical_chronic_floor": cfg_snap.mechanical_chronic_floor,
            "max_ctl_ramp_per_week": cfg_snap.max_ctl_ramp_per_week,
            "starting_weekly_km_override": cfg_snap.starting_weekly_km_override,
            "sleep_downgrade_hours": cfg_snap.sleep_downgrade_hours,
            "macrocycle_ramp_pct": cfg_snap.macrocycle_ramp_pct,
            "vol_ramp_2w_pct": cfg_snap.vol_ramp_2w_pct,
            "vol_ramp_low_vol_floor_km": cfg_snap.vol_ramp_low_vol_floor_km,
            "single_session_spike_pct": cfg_snap.single_session_spike_pct,
            "adaptive_deload_streak_days": cfg_snap.adaptive_deload_streak_days,
            "cardiac_cost_drift_ratio": cfg_snap.cardiac_cost_drift_ratio,
            "compliance_min_score_pct": cfg_snap.compliance_min_score_pct,
            "compliance_max_easy_creep_pct": cfg_snap.compliance_max_easy_creep_pct,
            "ctl_scale_min": cfg_snap.ctl_scale_min,
            "ctl_scale_max": cfg_snap.ctl_scale_max,
            "ctl_factor_min": cfg_snap.ctl_factor_min,
            "ctl_factor_max": cfg_snap.ctl_factor_max,
            "mech_acwr_caution": cfg_snap.mech_acwr_caution,
            "vert_acwr_block": cfg_snap.vert_acwr_block,
            "loss_acwr_block": cfg_snap.loss_acwr_block,
            "vert_chronic_floor_m_day": cfg_snap.vert_chronic_floor_m_day,
            "strength_nm_threshold_multiplier": cfg_snap.strength_nm_threshold_multiplier,
            "strength_nm_fallback_threshold": cfg_snap.strength_nm_fallback_threshold,
            "enable_heavy_strength_guard": cfg_snap.enable_heavy_strength_guard,
            "assume_generic_strength_is_lower_body": cfg_snap.assume_generic_strength_is_lower_body,
            "risk_tolerance": cfg_snap.risk_tolerance,
            "auto_schedule_assessments": cfg_snap.auto_schedule_assessments,
        },
        "thresholds": {
            "risk_tolerance": cfg_snap.risk_tolerance,
            "hrv_z_downgrade": cfg_snap.hrv_z_downgrade,
            "hrv_cv_alert": cfg_snap.hrv_cv_alert,
            "rhr_z_alert": cfg_snap.rhr_z_alert,
            "acwr_caution": cfg_snap.acwr_caution,
        },
        "system": {
            "intervals_athlete_id": cfg_snap.intervals_athlete_id,
            "intervals_api_key_set": bool(cfg_snap.intervals_api_key),
            "auto_sync_hour": cfg_snap.auto_sync_hour,
            "training_modality": cfg_snap.training_modality,
            "weather_enabled": cfg_snap.weather_enabled,
            "weather_lat": cfg_snap.weather_lat,
            "weather_lon": cfg_snap.weather_lon,
            "heat_hr_fallback_threshold_c": cfg_snap.heat_hr_fallback_threshold_c,
            "max_heat_dampening_pct": cfg_snap.max_heat_dampening_pct,
            "heat_hr_fallback_wbgt_c": cfg_snap.heat_hr_fallback_wbgt_c,
            "preferred_run_hour": cfg_snap.preferred_run_hour,
            "push_horizon_days": cfg_snap.push_horizon_days,
            "follow_daily_plan": cfg_snap.follow_daily_plan,
            "sync_intervals_races": cfg_snap.sync_intervals_races,
            "enable_fueling_cues": cfg_snap.enable_fueling_cues,
            "enable_shoe_alerts": cfg_snap.enable_shoe_alerts,
            "compliance_throttle_warn_only": cfg_snap.compliance_throttle_warn_only,
            "shoe_alert_km": cfg_snap.shoe_alert_km,
            "shoe_roles": cfg_snap.shoe_roles,
            "body_weight_kg": cfg_snap.body_weight_kg,
            "max_weekly_run_hours": cfg_snap.max_weekly_run_hours,
            "enable_weekly_digest_webhook": cfg_snap.enable_weekly_digest_webhook,
            "notification_webhook_set": bool(cfg_snap.notification_webhook_url),
            "total_activities_count": len(sanitized),
            "rtr_cleared_date": cfg_snap.rtr_cleared_date,
            "has_only_seed_data": has_only_seed_data(),
            "backup_status": get_backup_status(DB_PATH),
        },
        "sanitizer_audit": list(reversed(flagged_acts)),
    }

@app.get("/api/mobility")
def get_daily_mobility(
    mode: str = "post_run",
    minutes: int = 8,
    planned_type: str = "AUTO",
    modality: str = "HYBRID",
    indoor_treadmill: bool = False,
    focus_area: str = "auto",
):
    b = _build_today_adaptation_bundle(
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=52,
        indoor_treadmill=indoor_treadmill,
    )
    plan = build_daily_mobility_plan(
        adaptation=b["adaptation"],
        today_metrics=b["metrics"][-1],
        activities=b["sanitized"],
        mode=mode,
        target_minutes=minutes,
        completed_dates=b["cfg"].mobility_completed_dates,
        today=b["today"],
        focus_area=focus_area,
    )
    plan["prefs"] = normalize_mobility_prefs(b["cfg"].mobility_prefs)
    return plan

@app.get("/api/mobility/library")
def get_mobility_library_endpoint(mode: str = "post_run"):
    mode_norm = "pre_run" if str(mode or "").strip().lower() in ("pre_run", "pre", "warmup", "dynamic") else "post_run"
    return {"mode": mode_norm, "items": get_mobility_library(mode_norm)}

@app.get("/api/mobility/prefs")
def get_mobility_prefs():
    with CFG_LOCK:
        prefs = normalize_mobility_prefs(cfg.mobility_prefs)
    return {"prefs": prefs}

@app.post("/api/mobility/prefs")
def update_mobility_prefs(req: MobilityPrefsRequest):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    with CFG_LOCK:
        merged = normalize_mobility_prefs(cfg.mobility_prefs)
        merged.update(updates)
        cfg.mobility_prefs = normalize_mobility_prefs(merged)
        save_settings(cfg.export_persisted())
        prefs_snap = normalize_mobility_prefs(cfg.mobility_prefs)
    return {"status": "UPDATED", "prefs": prefs_snap}

@app.post("/api/mobility/complete")
def mark_mobility_complete(req: Optional[MobilityCompleteRequest] = None):
    payload = req or MobilityCompleteRequest()
    target_day = payload.day or date.today()
    iso = target_day.isoformat()
    with CFG_LOCK:
        cur = {str(d)[:10] for d in (cfg.mobility_completed_dates or []) if len(str(d)) >= 10}
        if payload.completed:
            cur.add(iso)
        else:
            cur.discard(iso)
        cfg.mobility_completed_dates = sorted(cur)[-90:]
        save_settings(cfg.export_persisted())
        dates_snap = list(cfg.mobility_completed_dates)
    streak = compute_mobility_streak(dates_snap, today=date.today())
    add_system_log("INFO", "mobility", f"{'Completed' if payload.completed else 'Unmarked'} daily running mobility routine for {iso} (streak: {streak['streak_days']}d).")
    return {"status": "UPDATED", "day": iso, "completed": payload.completed, "streak": streak}

@app.get("/api/strength")
def get_strength_prehab():
    b = _build_today_adaptation_bundle(planned_type="AUTO", modality=cfg.training_modality, horizon_weeks=52)
    plan = build_strength_prehab_plan(
        macrocycle_phase=b["active_phase"],
        day_constraints=b["cfg"].day_constraints,
        course_profile=b["periodization"].get("target_race_course_profile", "FLAT"),
        today_metrics=b["metrics"][-1],
        activities=b["sanitized"],
        completed_dates=b["cfg"].strength_completed_dates,
        today=b["today"],
        date_overrides=b["cfg"].date_overrides,
        adaptation=b["adaptation"],
    )
    plan["prefs"] = normalize_mobility_prefs(b["cfg"].mobility_prefs)
    return plan

@app.post("/api/strength/complete")
def mark_strength_complete(req: Optional[MobilityCompleteRequest] = None):
    payload = req or MobilityCompleteRequest()
    target_day = payload.day or date.today()
    iso = target_day.isoformat()
    with CFG_LOCK:
        cur = {str(d)[:10] for d in (cfg.strength_completed_dates or []) if len(str(d)) >= 10}
        if payload.completed:
            cur.add(iso)
        else:
            cur.discard(iso)
        cfg.strength_completed_dates = sorted(cur)[-90:]
        save_settings(cfg.export_persisted())
    add_system_log("INFO", "strength", f"{'Completed' if payload.completed else 'Unmarked'} runner strength/prehab session for {iso}.")
    return {"status": "UPDATED", "day": iso, "completed": payload.completed, "strength_prehab": get_strength_prehab()}

@app.get("/api/weekly-review")
def get_weekly_review():
    b = _build_today_adaptation_bundle(planned_type="AUTO", modality=cfg.training_modality, horizon_weeks=52)
    return compute_weekly_review(
        b["metrics"], b["sanitized"], zones_info=b["zones"], prescriptions=b["prescriptions"], today=b["today"]
    )

@app.get("/api/calendar")
def get_calendar(
    weeks: int = 4,
    past_weeks: int = 1,
    planned_type: str = "AUTO",
    modality: str = "HYBRID",
    indoor_treadmill: bool = False,
):
    horizon_needed = max(52, min(104, int(weeks) + 4))
    b = _build_today_adaptation_bundle(
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=horizon_needed,
        indoor_treadmill=indoor_treadmill,
    )
    adaptation = b["adaptation"]
    metrics = b["metrics"]
    heat_acc = b.get("heat_acclimation")
    active_q_mod = b.get("active_quality_tss_modifier")
    cal = build_training_calendar(
        today_adaptation=adaptation,
        zones_info=b["zones"],
        modality=adaptation["modality"],
        current_ctl=float(metrics[-1]["ctl"]),
        target_race_distance_km=b["target_dist"],
        macrocycle_phase=b["active_phase"],
        cfg=b["cfg"],
        daily_metrics=metrics,
        sanitized_activities=b["sanitized"],
        state_vector=b["state_vec"],
        start_day=b["today"],
        periodization=b["periodization"],
        races=b["races"],
        weeks=weeks,
        past_weeks=past_weeks,
        weather_info=b["weather_info"],
        indoor_treadmill=indoor_treadmill,
        heat_acclimation_pct=float((heat_acc or {}).get("acclimation_pct") or 0.0),
        quality_tss_scale=float(active_q_mod["scale"]) if active_q_mod else 1.0,
        prescriptions=b["prescriptions"],
        precomputed_horizon=b.get("precomputed_horizon"),
    )
    w_info = b.get("weather_info") or {}
    cal["weather_forecast_5d"] = w_info.get("forecast_5d") or []
    cal["weather_forecast_7d"] = w_info.get("forecast_7d") or cal["weather_forecast_5d"]
    return cal

@app.post("/api/schedule/weekly")
def update_weekly_schedule(req: WeeklyScheduleRequest):
    with CFG_LOCK:
        if req.day_constraints:
            cfg.day_constraints = normalize_day_constraints(req.day_constraints)
        elif req.weekly_schedule:
            cfg.max_weekday_run_min = max(25, min(150, int(req.max_weekday_run_min)))
            cfg.day_constraints = migrate_weekly_schedule_to_constraints(req.weekly_schedule, cfg.max_weekday_run_min)
        save_settings(cfg.export_persisted())
    add_system_log("INFO", "schedule", "Updated v4.0 flexible day constraints & per-day duration caps.")
    return {
        "status": "PERSISTED",
        "day_constraints": cfg.day_constraints,
        "max_weekday_run_min": cfg.max_weekday_run_min,
    }

@app.post("/api/schedule/swap-days")
def swap_schedule_days(req: DaySwapRequest):
    if req.date_a == req.date_b:
        raise HTTPException(status_code=400, detail="Choose two distinct dates to swap.")
    if abs((req.date_b - req.date_a).days) > 28:
        raise HTTPException(status_code=400, detail="Ad-hoc swaps must be within 28 days of each other.")
    cutoff_iso = (date.today() - timedelta(days=7)).isoformat()
    with CFG_LOCK:
        eff_a = resolve_day_constraint(cfg, req.date_a)
        eff_b = resolve_day_constraint(cfg, req.date_b)
        pruned = {
            k: v for k, v in normalize_date_overrides(cfg.date_overrides or {}).items()
            if k >= cutoff_iso
        }
        pruned[req.date_a.isoformat()] = {"role": eff_b["role"], "max_duration_min": int(eff_b["max_duration_min"])}
        pruned[req.date_b.isoformat()] = {"role": eff_a["role"], "max_duration_min": int(eff_a["max_duration_min"])}
        cfg.date_overrides = normalize_date_overrides(pruned)
        save_settings(cfg.export_persisted())
        out_ov = dict(cfg.date_overrides)
    add_system_log(
        "INFO", "schedule",
        f"Swapped single-week schedule roles: {req.date_a.isoformat()} ({eff_b['role']}) <-> {req.date_b.isoformat()} ({eff_a['role']})."
    )
    return {"status": "SWAPPED", "date_a": req.date_a.isoformat(), "date_b": req.date_b.isoformat(), "date_overrides": out_ov}

@app.delete("/api/schedule/date-overrides")
def clear_schedule_date_overrides(day: Optional[date] = None):
    with CFG_LOCK:
        if day is not None:
            cur = dict(cfg.date_overrides or {})
            cur.pop(day.isoformat(), None)
            cfg.date_overrides = normalize_date_overrides(cur)
        else:
            cfg.date_overrides = {}
        save_settings(cfg.export_persisted())
        out_ov = dict(cfg.date_overrides)
    add_system_log("INFO", "schedule", f"Cleared ad-hoc schedule swap override(s){f' for {day.isoformat()}' if day else ''}.")
    return {"status": "CLEARED", "date_overrides": out_ov}

@app.post("/api/recovery/plateau")
def respond_to_plateau_notice(req: PlateauResponseRequest):
    """Accepts, dismisses or undoes the plateau recovery suggestion (ADR-0008)."""
    today = date.today()
    snoozed = (today + timedelta(days=PLATEAU_SNOOZE_DAYS)).isoformat()
    if req.action == "accept":
        notice = _build_today_adaptation_bundle().get("plateau_notice")
        if notice is None:
            raise HTTPException(status_code=409, detail="There is no recovery suggestion to accept right now.")
        with CFG_LOCK:
            cfg.athlete_recovery = dict(notice["recovery"])
            save_settings(cfg.export_persisted())
        log = f"Accepted suggested recovery from {notice['recovery']['start']}."
    elif req.action == "dismiss":
        with CFG_LOCK:
            cfg.plateau_notice_dismissed_until = snoozed
            save_settings(cfg.export_persisted())
        log = f"Kept current plan; plateau notice hidden until {snoozed}."
    else:
        with CFG_LOCK:
            current = normalize_athlete_recovery(cfg.athlete_recovery)
            if current is None or today.isoformat() >= current["end"]:
                raise HTTPException(status_code=409, detail="There is no accepted recovery to undo.")
            # Days already spent recovering stay in history; only the rest is restored.
            started = current["start"] <= today.isoformat()
            cfg.athlete_recovery = {"start": current["start"], "end": today.isoformat()} if started else None
            cfg.plateau_notice_dismissed_until = snoozed
            save_settings(cfg.export_persisted())
        log = "Undid accepted recovery; normal plan restored for the remaining days."
    add_system_log("INFO", "recovery", log)
    return {
        "status": req.action.upper(),
        "athlete_recovery": cfg.athlete_recovery,
        "plateau_notice_dismissed_until": cfg.plateau_notice_dismissed_until,
    }

@app.post("/api/shoes/role")
def set_shoe_role(req: ShoeRoleRequest):
    gid = (req.gear_id or "").strip()
    role = (req.role or "DAILY").strip().upper()
    if not gid:
        raise HTTPException(status_code=400, detail="gear_id cannot be empty.")
    if role not in VALID_SHOE_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid shoe role '{role}'. Valid: {', '.join(sorted(VALID_SHOE_ROLES))}.")
    with CFG_LOCK:
        roles = dict(cfg.shoe_roles or {})
        roles[gid] = role
        cfg.shoe_roles = roles
        save_settings(cfg.export_persisted())
        out_roles = dict(cfg.shoe_roles)
    add_system_log("INFO", "shoes", f"Assigned shoe '{gid}' role -> {role}.")
    return {"status": "PERSISTED", "gear_id": gid, "role": role, "shoe_roles": out_roles}

def _followed_plan(b: dict, planned_type: str) -> Optional[dict]:
    """Puts the daily plan's workout in the bundle when the athlete runs by it. A session picked by hand wins."""
    if not b["cfg"].follow_daily_plan or planned_type.strip().upper() != "AUTO":
        return None
    entry = record_shadow_plan(b["today"], b["metrics"], b["zones"], b["cfg"], b["races"], b)
    b["adaptation"] = followed_adaptation(entry["new"], b)
    return entry["new"]


@app.post("/api/prescriptions/record-today")
def record_today_prescription(planned_type: str = "AUTO", modality: str = "HYBRID", indoor_treadmill: bool = False):
    b = _build_today_adaptation_bundle(
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=52,
        indoor_treadmill=indoor_treadmill,
    )
    if b["adaptation"].get("status") == "COMPLETED_TODAY":
        raise HTTPException(status_code=400, detail="Today's run is already logged. Choose a manual Session Override only if locking an extra double.")
    _followed_plan(b, planned_type)
    rx = build_prescription_record(b["adaptation"], b["zones"])
    save_prescriptions([rx])
    add_system_log("INFO", "compliance", f"Recorded prescription for {rx.day.isoformat()}: {rx.title} ({rx.target_duration_min:.0f}m).")
    return {"status": "RECORDED", "prescription": rx.model_dump()}

@app.post("/api/system/settings")
def update_system_settings(req: SystemSettingsRequest):
    # Validate inputs BEFORE acquiring CFG_LOCK or mutating live config
    wh_url_validated = None
    if not req.clear_notification_webhook and req.notification_webhook_url is not None and req.notification_webhook_url.strip() != "":
        wh_url_validated = req.notification_webhook_url.strip()
        if not (wh_url_validated.startswith("http://") or wh_url_validated.startswith("https://")):
            raise HTTPException(status_code=400, detail="Webhook URL must start with http:// or https://.")

    update_max_weekly_hrs = False
    validated_max_weekly_hrs: Optional[float] = None
    if req.clear_max_weekly_run_hours:
        update_max_weekly_hrs = True
        validated_max_weekly_hrs = None
    elif "max_weekly_run_hours" in req.model_fields_set:
        update_max_weekly_hrs = True
        if req.max_weekly_run_hours is None:
            validated_max_weekly_hrs = None
        else:
            raw_hrs = float(req.max_weekly_run_hours)
            if (not math.isfinite(raw_hrs)) or raw_hrs < MAX_WEEKLY_RUN_HOURS_MIN or raw_hrs > MAX_WEEKLY_RUN_HOURS_MAX:
                raise HTTPException(
                    status_code=400,
                    detail=f"Weekly run hours ceiling must be between {MAX_WEEKLY_RUN_HOURS_MIN:.1f} and {MAX_WEEKLY_RUN_HOURS_MAX:.1f} hours (or blank to disable).",
                )
            validated_max_weekly_hrs = round(raw_hrs, 2)

    with CFG_LOCK:
        if req.intervals_athlete_id is not None:
            cfg.intervals_athlete_id = req.intervals_athlete_id.strip()
        if req.intervals_api_key is not None and req.intervals_api_key.strip() != "":
            cfg.intervals_api_key = req.intervals_api_key.strip()
        if req.auto_sync_hour is not None:
            cfg.auto_sync_hour = max(0, min(23, int(req.auto_sync_hour)))
        if req.training_modality is not None:
            tm_val = req.training_modality.strip().upper()
            if tm_val in ("HYBRID", "HR_ONLY", "PACE_ONLY"):
                cfg.training_modality = tm_val
        if req.weather_enabled is not None:
            cfg.weather_enabled = bool(req.weather_enabled)
        if req.weather_lat is not None:
            cfg.weather_lat = max(-90.0, min(90.0, float(req.weather_lat)))
        if req.weather_lon is not None:
            cfg.weather_lon = max(-180.0, min(180.0, float(req.weather_lon)))
        if req.heat_hr_fallback_threshold_c is not None:
            cfg.heat_hr_fallback_threshold_c = max(30.0, min(65.0, float(req.heat_hr_fallback_threshold_c)))
        if req.max_heat_dampening_pct is not None:
            cfg.max_heat_dampening_pct = round(max(0.0, min(75.0, float(req.max_heat_dampening_pct))), 1)
        if req.heat_hr_fallback_wbgt_c is not None:
            cfg.heat_hr_fallback_wbgt_c = round(max(18.0, min(35.0, float(req.heat_hr_fallback_wbgt_c))), 1)
        if req.preferred_run_hour is not None:
            cfg.preferred_run_hour = max(0, min(23, int(req.preferred_run_hour)))
        if req.push_horizon_days is not None:
            ph = int(req.push_horizon_days)
            cfg.push_horizon_days = ph if ph in (1, 3, 7) else 1
        if req.sync_intervals_races is not None:
            cfg.sync_intervals_races = bool(req.sync_intervals_races)
        if req.enable_fueling_cues is not None:
            cfg.enable_fueling_cues = bool(req.enable_fueling_cues)
        if req.enable_shoe_alerts is not None:
            cfg.enable_shoe_alerts = bool(req.enable_shoe_alerts)
        if req.compliance_throttle_warn_only is not None:
            cfg.compliance_throttle_warn_only = bool(req.compliance_throttle_warn_only)
        if req.shoe_alert_km is not None:
            cfg.shoe_alert_km = round(max(150.0, min(2000.0, float(req.shoe_alert_km))), 1)
        if req.body_weight_kg is not None:
            cfg.body_weight_kg = round(max(40.0, min(130.0, float(req.body_weight_kg))), 1)
        if update_max_weekly_hrs:
            cfg.max_weekly_run_hours = validated_max_weekly_hrs
        if req.enable_weekly_digest_webhook is not None:
            cfg.enable_weekly_digest_webhook = bool(req.enable_weekly_digest_webhook)
        if req.plan_keep_two_days_fixed is not None:
            cfg.plan_keep_two_days_fixed = req.plan_keep_two_days_fixed
        if req.follow_daily_plan is not None:
            cfg.follow_daily_plan = req.follow_daily_plan
        if req.no_race_goal is not None:
            cfg.no_race_goal = "BUILD" if req.no_race_goal.strip().upper() == "BUILD" else "MAINTAIN"
        if req.clear_notification_webhook:
            cfg.notification_webhook_url = ""
        elif wh_url_validated is not None:
            cfg.notification_webhook_url = wh_url_validated
        save_settings(cfg.export_persisted())
        sync_hr = cfg.auto_sync_hour
        out_resp = {
            "status": "PERSISTED",
            "intervals_athlete_id": cfg.intervals_athlete_id,
            "intervals_api_key_set": bool(cfg.intervals_api_key),
            "auto_sync_hour": cfg.auto_sync_hour,
            "training_modality": cfg.training_modality,
            "weather_enabled": cfg.weather_enabled,
            "weather_lat": cfg.weather_lat,
            "weather_lon": cfg.weather_lon,
            "heat_hr_fallback_threshold_c": cfg.heat_hr_fallback_threshold_c,
            "max_heat_dampening_pct": cfg.max_heat_dampening_pct,
            "heat_hr_fallback_wbgt_c": cfg.heat_hr_fallback_wbgt_c,
            "preferred_run_hour": cfg.preferred_run_hour,
            "push_horizon_days": cfg.push_horizon_days,
            "sync_intervals_races": cfg.sync_intervals_races,
            "enable_fueling_cues": cfg.enable_fueling_cues,
            "enable_shoe_alerts": cfg.enable_shoe_alerts,
            "compliance_throttle_warn_only": cfg.compliance_throttle_warn_only,
            "shoe_alert_km": cfg.shoe_alert_km,
            "body_weight_kg": cfg.body_weight_kg,
            "max_weekly_run_hours": cfg.max_weekly_run_hours,
            "enable_weekly_digest_webhook": cfg.enable_weekly_digest_webhook,
            "notification_webhook_set": bool(cfg.notification_webhook_url),
        }
    update_scheduler_hour(sync_hr)
    add_system_log(
        "INFO", "settings",
        f"Updated system settings (Auto-Sync: {sync_hr:02d}:00, Modality: {out_resp['training_modality']}, Push: {out_resp['push_horizon_days']}d, Import Races: {'ON' if out_resp['sync_intervals_races'] else 'OFF'}, Run Hour: {out_resp['preferred_run_hour']:02d}:00)."
    )
    return out_resp

@app.get("/api/system/logs")
def fetch_system_logs():
    return {
        "scheduler": get_scheduler_status(),
        "logs": get_system_logs(),
        "backup_status": get_backup_status(DB_PATH),
    }

@app.post("/api/system/backup-now")
def trigger_rolling_backup_now():
    if not os.path.exists(DB_PATH):
        raise HTTPException(status_code=404, detail="Database file not found.")
    backup_dir = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)) or ".", "backups")
    try:
        bak_path = create_rolling_backup(backup_dir, keep=4, prefix="adaptrun-weekly", db_path=DB_PATH)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Backup failed: {exc}")
    fname = os.path.basename(bak_path) if bak_path else None
    if fname:
        add_system_log("INFO", "backup", f"Created manual rolling SQLite backup: {fname}")
    return {"status": "CREATED", "filename": fname, "backup_status": get_backup_status(DB_PATH)}

MAX_DB_UPLOAD_BYTES = 200 * 1024 * 1024
_ALLOWED_DB_EXTENSIONS = (".db", ".sqlite", ".sqlite3")


def _finalize_db_restore(res: dict, log_verb: str = "Restored") -> dict:
    # Reload persisted settings into live EngineConfig (resetting stale keys first)
    persisted = load_settings(DB_PATH)
    with CFG_LOCK:
        cfg.reset_to_defaults()
        if persisted:
            cfg.apply_persisted(persisted)
        sync_h = cfg.auto_sync_hour
    # Invalidate engine state cache AFTER live cfg reload completes
    with _STATE_CACHE_LOCK:
        _STATE_CACHE["key"] = None
        _STATE_CACHE["value"] = None
    _bump_db_version()
    update_scheduler_hour(sync_h)
    add_system_log(
        "INFO", "backup",
        f"{log_verb} SQLite database from '{res['restored_from']}' (safety snapshot: {res.get('safety_backup') or 'none'})."
    )
    return {"status": "RESTORED", **res, "backup_status": get_backup_status(DB_PATH)}


@app.post("/api/system/restore-backup")
def restore_rolling_backup(req: RestoreBackupRequest):
    backup_dir = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)) or ".", "backups")
    try:
        res = restore_sqlite_backup(req.filename, backup_dir=backup_dir, db_path=DB_PATH)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Restore failed: {exc}")
    return _finalize_db_restore(res, log_verb="Restored")


@app.post("/api/system/import-backup")
async def import_db_backup(file: UploadFile = File(...)):
    clean_name = os.path.basename((file.filename or "").strip().replace("\\", "/")) or "uploaded-backup.db"
    if not clean_name.lower().endswith(_ALLOWED_DB_EXTENSIONS):
        await file.close()
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload an AdaptRun SQLite backup (.db, .sqlite, or .sqlite3).",
        )
    fd, tmp_path = tempfile.mkstemp(prefix="adaptrun-import-", suffix=".db")
    os.close(fd)
    try:
        total_bytes = 0
        with open(tmp_path, "wb") as out_fh:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_DB_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Database backup exceeds 200 MB limit.")
                out_fh.write(chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Uploaded database file is empty.")
        backup_dir = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)) or ".", "backups")
        res = restore_sqlite_from_path(
            tmp_path,
            backup_dir=backup_dir,
            db_path=DB_PATH,
            source_label=clean_name,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        add_system_log("ERROR", "backup", f"Database import failed for '{clean_name}': {exc}")
        raise HTTPException(status_code=500, detail=f"Import failed: {exc}")
    finally:
        await file.close()
        _cleanup_temp_file(tmp_path)
    return _finalize_db_restore(res, log_verb="Imported")

@app.post("/api/system/test-webhook")
def test_notification_webhook(req: Optional[WebhookTestRequest] = None):
    cfg_snap = snapshot_config(cfg)
    target_url = ((req.webhook_url if req else None) or cfg_snap.notification_webhook_url or "").strip()
    if not target_url:
        raise HTTPException(status_code=400, detail="Enter or save a Notification Webhook URL first.")
    b = _build_today_adaptation_bundle(planned_type="AUTO", modality=cfg_snap.training_modality, horizon_weeks=52)
    try:
        res = send_morning_digest_webhook(
            target_url,
            b["adaptation"],
            weather_info=b["weather_info"],
            push_action="TEST_PING",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        add_system_log("ERROR", "webhook", f"Test notification webhook failed: {exc}")
        raise HTTPException(status_code=502, detail=f"Webhook request failed: {exc}")
    add_system_log("INFO", "webhook", f"Test notification webhook delivered (HTTP {res['http_status']}).")
    return res

@app.post("/api/system/test-weekly-digest")
def test_weekly_digest_webhook(req: Optional[WebhookTestRequest] = None):
    cfg_snap = snapshot_config(cfg)
    target_url = ((req.webhook_url if req else None) or cfg_snap.notification_webhook_url or "").strip()
    if not target_url:
        raise HTTPException(status_code=400, detail="Enter or save a Notification Webhook URL first.")
    b = _build_today_adaptation_bundle(planned_type="AUTO", modality=cfg_snap.training_modality, horizon_weeks=52)
    review = compute_weekly_review(
        b["metrics"], b["sanitized"], zones_info=b["zones"], prescriptions=b["prescriptions"], today=b["today"]
    )
    if not review:
        raise HTTPException(status_code=404, detail="No completed prior week found yet for weekly review.")
    try:
        res = send_weekly_digest_webhook(target_url, review)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        add_system_log("ERROR", "webhook", f"Test weekly digest webhook failed: {exc}")
        raise HTTPException(status_code=502, detail=f"Webhook request failed: {exc}")
    add_system_log("INFO", "webhook", f"Test weekly digest webhook delivered (HTTP {res['http_status']}).")
    return res

@app.post("/api/system/run-sync-now")
def trigger_morning_sync_now():
    try:
        res = run_morning_sync_and_push(cfg)
        return {"result": res, "scheduler": get_scheduler_status(), "logs": get_system_logs()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

def _cleanup_temp_file(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass

@app.get("/api/system/backup")
def download_db_backup():
    if not os.path.exists(DB_PATH):
        raise HTTPException(status_code=404, detail="Database file not found.")
    filename = f"adaptrun-backup-{date.today().isoformat()}.db"
    fd, tmp_path = tempfile.mkstemp(prefix="adaptrun-backup-", suffix=".db")
    os.close(fd)
    try:
        create_sqlite_backup(tmp_path, db_path=DB_PATH)
    except Exception as exc:
        _cleanup_temp_file(tmp_path)
        raise HTTPException(status_code=500, detail=f"Backup failed: {exc}")
    add_system_log("INFO", "backup", f"Downloaded atomic SQLite database backup ({filename}).")
    return FileResponse(
        tmp_path,
        media_type="application/octet-stream",
        filename=filename,
        background=BackgroundTask(_cleanup_temp_file, tmp_path),
    )

def _apply_build_settings(target: EngineConfig, req) -> None:
    """Clamps and sets build rate and starting volume; shared by save and preview so they agree."""
    target.max_ctl_ramp_per_week = round(max(2.5, min(10.0, float(req.max_ctl_ramp_per_week))), 1)
    start_km = float(req.starting_weekly_km_override or 0.0)
    target.starting_weekly_km_override = round(max(15.0, min(150.0, start_km)), 1) if start_km > 0 else 0.0

@app.post("/api/plan-preview")
def plan_preview(req: PlanPreviewRequest):
    """Compares the saved plan with one built from unsaved Build & Recovery settings. Saves nothing."""
    saved_cfg = snapshot_config(cfg)
    sanitized, _, metrics, zones, _, _ = _get_engine_state(saved_cfg)
    if not metrics:
        raise HTTPException(status_code=404, detail="No wellness or activity data loaded.")
    today = date.today()
    races = load_races()
    adherence = compute_adherence_profile(
        metrics, sanitized, load_prescriptions(), zones, ref_date=today,
        warn_only=saved_cfg.compliance_throttle_warn_only,
        min_compliance_pct=saved_cfg.compliance_min_score_pct,
        max_easy_creep_pct=saved_cfg.compliance_max_easy_creep_pct,
    )
    proposed_cfg = snapshot_config(saved_cfg)
    proposed_cfg.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
    _apply_build_settings(proposed_cfg, req)
    return {
        name: summarize_plan(_build_plan(c, races, metrics, zones, adherence), today)
        for name, c in (("saved", saved_cfg), ("proposed", proposed_cfg))
    }

@app.post("/api/simulate")
def simulate_today(req: SimulationRequest):
    cfg_snap = snapshot_config(cfg)
    if req.risk_tolerance is not None:
        cfg_snap.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
    req_mod = (req.modality or cfg_snap.training_modality or "HYBRID").upper()
    sanitized, _, metrics, zones, _, deload = _get_engine_state(cfg_snap)
    if not metrics:
        raise HTTPException(status_code=404, detail="No wellness or activity data loaded.")
    today = date.today()
    races = load_races()
    prescriptions = load_prescriptions()
    adherence = compute_adherence_profile(
        metrics, sanitized, prescriptions, zones, ref_date=today,
        min_compliance_pct=cfg_snap.compliance_min_score_pct,
        max_easy_creep_pct=cfg_snap.compliance_max_easy_creep_pct,
    )
    periodization = _build_plan(cfg_snap, races, metrics, zones, adherence)
    target_dist = req.target_race_distance_km if req.target_race_distance_km is not None else get_target_race_distance_km(races)
    phase = req.macrocycle_phase if req.macrocycle_phase is not None else periodization["active_phase"]

    sim_weather = None
    if req.temp_c is not None and req.dew_point_c is not None:
        sim_weather = {"temp_c": req.temp_c, "dew_point_c": req.dew_point_c, "source": "sandbox"}

    sim_metrics = dict(metrics[-1])
    sim_metrics.update({
        "hrv_z": req.hrv_z,
        "hrv_cv": req.hrv_cv,
        "rhr_z": req.rhr_z,
        "sys_acwr": req.sys_acwr,
        "mech_acwr": req.mech_acwr,
        "single_session_spike_ratio": max(0.0, float(req.single_session_spike_ratio)),
        "recent_spike_ratio": max(0.0, float(req.single_session_spike_ratio)),
        "foster_monotony_7d": max(0.0, float(req.foster_monotony_7d)),
        "high_intensity_share_7d": max(0.0, min(1.0, float(req.high_intensity_share_7d))),
        "sleep_hours": req.sleep_hours,
        "pa_hr_valid_pct": req.pa_hr_valid_pct,
        "heavy_strength_yesterday": req.heavy_strength_yesterday,
        "prev_strength_nm_load": 42.0 if req.heavy_strength_yesterday else 0.0,
        "ctl": req.current_ctl if req.current_ctl is not None else sim_metrics["ctl"],
        "run_ctl": req.current_ctl if req.current_ctl is not None else sim_metrics.get("run_ctl", sim_metrics["ctl"]),
        "state_tag": req.state_tag.upper(),
    })
    recent = list(metrics[-7:-1]) + [sim_metrics]
    sim_prev_phase = get_prev_week_phase_for_date(today, periodization)
    state_vec = compute_athlete_state_vector(
        today,
        list(metrics[:-1]) + [sim_metrics],
        sanitized,
        zones,
        cfg_snap,
        adaptive_deload=deload,
        week_target_km=periodization.get("active_week_target_km"),
        week_target_vert_m=periodization.get("active_week_target_vert_m"),
        week_target_loss_m=periodization.get("active_week_target_loss_m"),
        target_race_distance_km=target_dist,
        macrocycle_phase=phase,
        prev_week_phase=sim_prev_phase,
    )
    apply_long_run_today(state_vec, today, periodization, metrics)
    from backend.horizon_optimizer import solve_14day_horizon
    from backend.periodization import _weather_for_horizon_day

    is_sim_auto = (not req.planned_type) or (str(req.planned_type).strip().upper() in ("", "AUTO"))
    sim_horizon = solve_14day_horizon(
        today=today,
        zones_info=zones,
        cfg=cfg_snap,
        daily_metrics=list(metrics[:-1]) + [sim_metrics],
        sanitized_activities=sanitized,
        state_vector=state_vec,
        periodization=periodization,
        macrocycle_phase=phase,
        target_race_distance_km=target_dist,
        races=races,
        weather_info=sim_weather,
        indoor_treadmill=bool(req.indoor_treadmill),
        planned_override=None if is_sim_auto else req.planned_type,
    )
    sim_d0 = sim_horizon["days"][0] if sim_horizon.get("days") else None
    sim_d0_weather = None if bool(req.indoor_treadmill) else (_weather_for_horizon_day(sim_weather, today, fallback_top_level=True) or sim_weather)
    adaptation = select_optimal_workout(
        target_day=today,
        state_vector=state_vec,
        today_metrics=sim_metrics,
        recent_metrics=recent,
        zones_info=zones,
        cfg=cfg_snap,
        target_race_distance_km=target_dist,
        macrocycle_phase=phase,
        weather_info=sim_d0_weather,
        modality_override=req_mod,
        planned_override=req.planned_type,
        week_target_km=periodization.get("active_week_target_km"),
        races=races,
        target_vert_m=periodization.get("active_week_target_vert_m"),
        target_race_terrain=periodization.get("target_race_terrain", "ROAD"),
        adherence_profile=adherence,
        course_profile=periodization.get("target_race_course_profile", "FLAT"),
        indoor_treadmill=bool(req.indoor_treadmill),
        prev_week_phase=sim_prev_phase,
        forced_workout_type=sim_d0["workout_type"] if (sim_d0 and is_sim_auto) else None,
        horizon_meta=sim_d0["horizon_meta"] if sim_d0 else None,
        use_horizon_lookahead=bool(sim_d0 and is_sim_auto),
        allow_lr_week_shift=bool(sim_d0 and sim_d0.get("allow_lr_week_shift")),
    )
    schedule_14d = build_14day_schedule(
        today_adaptation=adaptation,
        zones_info=zones,
        modality=adaptation["modality"],
        current_ctl=float(sim_metrics["ctl"]),
        target_race_distance_km=target_dist,
        macrocycle_phase=phase,
        cfg=cfg_snap,
        daily_metrics=list(metrics[:-1]) + [sim_metrics],
        sanitized_activities=sanitized,
        state_vector=state_vec,
        start_day=today,
        periodization=periodization,
        races=races,
        weather_info=sim_weather,
        indoor_treadmill=bool(req.indoor_treadmill),
        precomputed_horizon=sim_horizon,
    )
    return {"adaptation": adaptation, "schedule_14d": schedule_14d}

@app.post("/api/calibration")
def update_calibration(req: CalibrationRequest):
    # Current engine state is needed to validate a single override against the active opposite threshold
    # and to record the sustained peak a lowered Max HR rejects (computed outside CFG_LOCK, like apply).
    needs_state = (not req.reset_zones_to_auto) and (
        (req.lthr_override_bpm or 0) > 0
        or (req.lt1_override_bpm or 0) > 0
        or (req.lt1_override_bpm is None and int(cfg.lt1_override_bpm or 0) > 0)
        or max(140, min(220, int(req.max_hr_default))) != int(cfg.max_hr_default)
    )
    cur_zones = _get_engine_state()[3] if needs_state else {}
    with CFG_LOCK:
        new_max_hr = max(140, min(220, int(req.max_hr_default)))
        max_hr_changed = new_max_hr != int(cfg.max_hr_default)
        if req.reset_zones_to_auto:
            _reset_zone_baselines_locked()
        else:
            new_lt2_ov = max(110, min(215, int(req.lthr_override_bpm))) if (req.lthr_override_bpm and req.lthr_override_bpm > 0) else 0
            if req.lt1_override_bpm is None:
                new_lt1_ov = int(cfg.lt1_override_bpm or 0)
            else:
                new_lt1_ov = max(90, min(195, int(req.lt1_override_bpm))) if req.lt1_override_bpm > 0 else 0
            if new_lt1_ov > 0 or new_lt2_ov > 0:
                # Validate against the effective opposite threshold: override > confirmed > active automatic
                conf_lt1 = int(cfg.confirmed_lt1_bpm or 0)
                conf_lt2 = int(cfg.confirmed_lt2_bpm or 0)
                _validate_lt1_lt2_pair(
                    new_lt1_ov or conf_lt1 or _auto_threshold(cur_zones, "lt1", cfg.lt1_override_bpm, conf_lt1),
                    new_lt2_ov or conf_lt2 or _auto_threshold(cur_zones, "lt2", cfg.lthr_override_bpm, conf_lt2),
                )
            if new_lt2_ov > 0:
                cfg.lthr_source = "MANUAL"
                cfg.lthr_override_bpm = new_lt2_ov
            else:
                cfg.lthr_override_bpm = 0
                cfg.lthr_source = "CONFIRMED" if int(cfg.confirmed_lt2_bpm or 0) > 0 else "AUTO"
            if req.lt1_override_bpm is not None:
                cfg.lt1_override_bpm = new_lt1_ov
                if new_lt1_ov > 0:
                    cfg.lt1_source = "MANUAL"
                else:
                    cfg.lt1_source = "CONFIRMED" if int(cfg.confirmed_lt1_bpm or 0) > 0 else "AUTO"
        cfg.tau1_fitness = max(15.0, min(65.0, req.tau1_fitness))
        cfg.tau2_fatigue = max(3.0, min(18.0, req.tau2_fatigue))
        cfg.max_hr_default = new_max_hr
        # An explicit Lab Calibration Max HR edit replaces the confirmed Max HR so lowering a bad optical
        # Max HR immediately updates active zones (confirmed Max HR otherwise wins via max(confirmed, default)).
        # The sustained peak above the new value is remembered as rejected so it cannot re-propose.
        if max_hr_changed and (int(cfg.confirmed_lt1_bpm or 0) > 0 or int(cfg.confirmed_lt2_bpm or 0) > 0):
            cfg.confirmed_max_hr_bpm = new_max_hr
            rejected_peak = int(cur_zones.get("sustained_max_hr_bpm") or 0)
            if rejected_peak > new_max_hr:
                cfg.rejected_max_hr_bpm = max(int(cfg.rejected_max_hr_bpm or 0), rejected_peak)
        zm = (req.hr_zone_model or "EMPIRICAL_LT1_LT2").strip().upper()
        cfg.hr_zone_model = zm if zm in VALID_HR_ZONE_MODELS else "EMPIRICAL_LT1_LT2"
        cfg.metabolic_chronic_floor = max(5.0, min(50.0, req.metabolic_chronic_floor))
        cfg.mechanical_chronic_floor = max(5.0, min(50.0, req.mechanical_chronic_floor))
        _apply_build_settings(cfg, req)
        cfg.sleep_downgrade_hours = max(4.0, min(8.0, req.sleep_downgrade_hours))
        if req.macrocycle_ramp_pct is not None:
            cfg.macrocycle_ramp_pct = round(max(0.02, min(0.20, float(req.macrocycle_ramp_pct))), 3)
        if req.vol_ramp_2w_pct is not None:
            cfg.vol_ramp_2w_pct = round(max(0.05, min(0.60, float(req.vol_ramp_2w_pct))), 3)
        if req.vol_ramp_low_vol_floor_km is not None:
            cfg.vol_ramp_low_vol_floor_km = round(max(0.0, min(50.0, float(req.vol_ramp_low_vol_floor_km))), 1)
        if req.single_session_spike_pct is not None:
            cfg.single_session_spike_pct = round(max(0.05, min(0.50, float(req.single_session_spike_pct))), 3)
        if req.adaptive_deload_streak_days is not None:
            cfg.adaptive_deload_streak_days = max(2, min(10, int(req.adaptive_deload_streak_days)))
        if req.cardiac_cost_drift_ratio is not None:
            cfg.cardiac_cost_drift_ratio = round(max(1.05, min(1.60, float(req.cardiac_cost_drift_ratio))), 2)
        if req.compliance_min_score_pct is not None:
            cfg.compliance_min_score_pct = round(max(40.0, min(95.0, float(req.compliance_min_score_pct))), 1)
        if req.compliance_max_easy_creep_pct is not None:
            cfg.compliance_max_easy_creep_pct = round(max(5.0, min(50.0, float(req.compliance_max_easy_creep_pct))), 1)
        if req.ctl_scale_min is not None:
            cfg.ctl_scale_min = round(max(5.0, min(80.0, float(req.ctl_scale_min))), 1)
        if req.ctl_scale_max is not None:
            cfg.ctl_scale_max = round(max(30.0, min(180.0, float(req.ctl_scale_max))), 1)
        cfg.ctl_scale_max = round(max(cfg.ctl_scale_max, cfg.ctl_scale_min + 10.0), 1)
        if req.ctl_factor_min is not None:
            cfg.ctl_factor_min = round(max(0.40, min(1.00, float(req.ctl_factor_min))), 2)
        if req.ctl_factor_max is not None:
            cfg.ctl_factor_max = round(max(1.00, min(1.80, float(req.ctl_factor_max))), 2)
        cfg.ctl_factor_max = round(max(cfg.ctl_factor_max, cfg.ctl_factor_min + 0.10), 2)
        if req.mech_acwr_caution is not None:
            cfg.mech_acwr_caution = round(max(1.10, min(2.50, float(req.mech_acwr_caution))), 2)
        if req.vert_acwr_block is not None:
            cfg.vert_acwr_block = round(max(1.10, min(2.50, float(req.vert_acwr_block))), 2)
        if req.loss_acwr_block is not None:
            cfg.loss_acwr_block = round(max(1.10, min(2.50, float(req.loss_acwr_block))), 2)
        if req.vert_chronic_floor_m_day is not None:
            cfg.vert_chronic_floor_m_day = round(max(5.0, min(200.0, float(req.vert_chronic_floor_m_day))), 1)
        if req.strength_nm_threshold_multiplier is not None:
            cfg.strength_nm_threshold_multiplier = round(max(0.40, min(1.50, float(req.strength_nm_threshold_multiplier))), 2)
        if req.strength_nm_fallback_threshold is not None:
            cfg.strength_nm_fallback_threshold = round(max(10.0, min(100.0, float(req.strength_nm_fallback_threshold))), 1)
        if req.enable_heavy_strength_guard is not None:
            cfg.enable_heavy_strength_guard = bool(req.enable_heavy_strength_guard)
        if req.assume_generic_strength_is_lower_body is not None:
            cfg.assume_generic_strength_is_lower_body = bool(req.assume_generic_strength_is_lower_body)
        if req.risk_tolerance is not None:
            cfg.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
        if req.auto_schedule_assessments is not None:
            cfg.auto_schedule_assessments = bool(req.auto_schedule_assessments)
        save_settings(cfg.export_persisted())
        cal_out = {
            "tau1_fitness": cfg.tau1_fitness,
            "tau2_fatigue": cfg.tau2_fatigue,
            "max_hr_default": cfg.max_hr_default,
            "lthr_override_bpm": cfg.lthr_override_bpm,
            "lthr_source": cfg.lthr_source,
            "lt1_override_bpm": cfg.lt1_override_bpm,
            "lt1_source": cfg.lt1_source,
            "confirmed_lt1_bpm": cfg.confirmed_lt1_bpm,
            "confirmed_lt2_bpm": cfg.confirmed_lt2_bpm,
            "confirmed_max_hr_bpm": cfg.confirmed_max_hr_bpm,
            "hr_zone_model": cfg.hr_zone_model,
            "metabolic_chronic_floor": cfg.metabolic_chronic_floor,
            "mechanical_chronic_floor": cfg.mechanical_chronic_floor,
            "max_ctl_ramp_per_week": cfg.max_ctl_ramp_per_week,
            "starting_weekly_km_override": cfg.starting_weekly_km_override,
            "sleep_downgrade_hours": cfg.sleep_downgrade_hours,
            "macrocycle_ramp_pct": cfg.macrocycle_ramp_pct,
            "vol_ramp_2w_pct": cfg.vol_ramp_2w_pct,
            "vol_ramp_low_vol_floor_km": cfg.vol_ramp_low_vol_floor_km,
            "single_session_spike_pct": cfg.single_session_spike_pct,
            "adaptive_deload_streak_days": cfg.adaptive_deload_streak_days,
            "cardiac_cost_drift_ratio": cfg.cardiac_cost_drift_ratio,
            "compliance_min_score_pct": cfg.compliance_min_score_pct,
            "compliance_max_easy_creep_pct": cfg.compliance_max_easy_creep_pct,
            "ctl_scale_min": cfg.ctl_scale_min,
            "ctl_scale_max": cfg.ctl_scale_max,
            "ctl_factor_min": cfg.ctl_factor_min,
            "ctl_factor_max": cfg.ctl_factor_max,
            "mech_acwr_caution": cfg.mech_acwr_caution,
            "vert_acwr_block": cfg.vert_acwr_block,
            "loss_acwr_block": cfg.loss_acwr_block,
            "vert_chronic_floor_m_day": cfg.vert_chronic_floor_m_day,
            "strength_nm_threshold_multiplier": cfg.strength_nm_threshold_multiplier,
            "strength_nm_fallback_threshold": cfg.strength_nm_fallback_threshold,
            "enable_heavy_strength_guard": cfg.enable_heavy_strength_guard,
            "assume_generic_strength_is_lower_body": cfg.assume_generic_strength_is_lower_body,
            "risk_tolerance": cfg.risk_tolerance,
            "auto_schedule_assessments": cfg.auto_schedule_assessments,
        }
    add_system_log(
        "INFO", "calibration",
        f"Saved calibration (tau1={cal_out['tau1_fitness']}, tau2={cal_out['tau2_fatigue']}, LTHR={cal_out['lthr_override_bpm'] or 'AUTO'}, model={cal_out['hr_zone_model']}, floors={cal_out['metabolic_chronic_floor']}/{cal_out['mechanical_chronic_floor']}, ctl_ramp={cal_out['max_ctl_ramp_per_week']}, risk_tolerance={cal_out['risk_tolerance']})."
    )
    return {"status": "PERSISTED", "calibration": cal_out}

@app.post("/api/thresholds")
def apply_thresholds(req: ThresholdsRequest):
    with CFG_LOCK:
        if req.risk_tolerance is not None:
            cfg.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
        cfg.hrv_z_downgrade = float(req.hrv_z_downgrade)
        cfg.hrv_z_rest = min(cfg.hrv_z_rest, round(cfg.hrv_z_downgrade - 0.3, 2))
        cfg.hrv_cv_alert = float(req.hrv_cv_alert)
        cfg.rhr_z_alert = float(req.rhr_z_alert)
        cfg.acwr_caution = float(req.acwr_caution)
        cfg.acwr_danger = max(cfg.acwr_danger, round(cfg.acwr_caution + 0.15, 2))
        save_settings(cfg.export_persisted())
        out_th = {
            "risk_tolerance": cfg.risk_tolerance,
            "hrv_z_downgrade": cfg.hrv_z_downgrade,
            "hrv_z_rest": cfg.hrv_z_rest,
            "hrv_cv_alert": cfg.hrv_cv_alert,
            "rhr_z_alert": cfg.rhr_z_alert,
            "acwr_caution": cfg.acwr_caution,
            "acwr_danger": cfg.acwr_danger,
        }
    add_system_log("INFO", "backtester", f"Applied backtester settings (tolerance={out_th['risk_tolerance']}, HRV Z={out_th['hrv_z_downgrade']}, CV={out_th['hrv_cv_alert']}%, ACWR={out_th['acwr_caution']}/{out_th['acwr_danger']}).")
    return {"status": "PERSISTED", "thresholds": out_th}

@app.post("/api/log-rpe")
def post_log_rpe(req: RpeLogRequest):
    res = log_post_run_feedback(
        target_date=req.day,
        rpe=req.rpe,
        expected_rpe=req.expected_rpe,
        failed_workout=req.failed_workout,
        injury_flag=req.injury_flag,
        niggle_notes=req.niggle_notes,
    )
    add_system_log("INFO", "rpe", f"Logged post-run RPE {req.rpe}/{req.expected_rpe} for {req.day.isoformat()}.")
    return {"status": "LOGGED", **res}

def _goal_time(minutes: Optional[float]) -> Optional[float]:
    if not minutes:
        return None
    if not math.isfinite(minutes) or not 10.0 <= minutes <= 2880.0:
        raise HTTPException(status_code=400, detail="Goal time must be between 10 minutes and 48 hours.")
    return round(float(minutes), 2)


@app.get("/api/daily-plan")
def get_daily_plan():
    """The daily allowance plan and its comparison with the current engine. It is sent to the watch only with `follow_daily_plan` on."""
    b = _build_today_adaptation_bundle(planned_type="AUTO", modality=cfg.training_modality, horizon_weeks=52)
    entry = record_shadow_plan(b["today"], b["metrics"], b["zones"], b["cfg"], b["races"], b)
    stored = load_shadow_plans(b["today"] - timedelta(days=2 * TRIAL_DAYS))
    recent = stored[-LOOKBACK_DAYS:]
    today_workout = None
    if entry["new"]["days"][0]["kind"] in WORKOUT_TYPES:
        today_workout = followed_adaptation(entry["new"], b)["workout"]
    return {
        "plan": entry["new"],
        "today_workout": today_workout and {k: today_workout[k] for k in ("title", "summary", "duration_min")},
        "missed_days": missed_days(recent, b["metrics"], b["today"]),
        "comparison": comparison(stored, b["metrics"]),
        "settings": {
            "plan_keep_two_days_fixed": b["cfg"].plan_keep_two_days_fixed, "no_race_goal": b["cfg"].no_race_goal,
            "follow_daily_plan": b["cfg"].follow_daily_plan,
        },
    }


@app.post("/api/daily-plan/missed-day")
def explain_missed_day(req: MissedDayRequest):
    """Records why a planned run was missed. Illness and injury also set the day's state tag."""
    reason = req.reason.strip().upper()
    if reason not in ("ILLNESS", "INJURY", "REST", "BUSY", "SKIPPED"):
        raise HTTPException(status_code=400, detail="Reason must be ILLNESS, INJURY, REST, BUSY or SKIPPED.")
    entry = next((e for e in load_shadow_plans(req.day) if e["day"] == req.day.isoformat()), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="No plan is stored for that day.")
    if reason in MEDICAL_BREAK_TAGS:
        set_state_tag_atomic(req.day, reason, "Missed run")
    save_shadow_plan(req.day, {**entry, "missed_reason": reason})
    return {"status": "UPDATED", "day": req.day.isoformat(), "reason": reason}


@app.get("/api/race-need")
def preview_race_need(distance_km: float, ambition: Optional[str] = None, goal_time_min: Optional[float] = None,
                      target_peak_km: Optional[float] = None):
    """Peak week and longest run for a race, for the race form."""
    if not 0 < distance_km <= 500:
        raise HTTPException(status_code=400, detail="Race distance must be between 0.1 and 500 km.")
    race = RaceGoal(race_id="preview", name="", race_date=date.today(), distance_km=distance_km,
                    ambition=normalize_ambition(ambition), goal_time_min=_goal_time(goal_time_min),
                    target_peak_km=target_peak_km or None)
    return {**asdict(race_need(race)), "goal_time_used": goal_table(distance_km) is not None}


@app.post("/api/races")
def add_race(req: RaceCreateRequest):
    clean_name = req.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Race name cannot be empty.")
    if req.distance_km <= 0 or req.distance_km > 500:
        raise HTTPException(status_code=400, detail="Race distance must be between 0.1 and 500 km.")
    prio = req.priority.strip().upper()
    if prio not in ("A", "B", "C"):
        raise HTTPException(status_code=400, detail="Race priority must be A, B, or C.")
    terr = (req.terrain or "ROAD").strip().upper()
    if terr not in ("ROAD", "TRAIL"):
        terr = "ROAD"
    elev = max(0.0, min(20000.0, float(req.elevation_gain_m or 0.0)))
    elev_loss = (
        max(0.0, min(20000.0, float(req.elevation_loss_m)))
        if req.elevation_loss_m is not None
        else elev
    )
    race = RaceGoal(
        race_id=f"r_{uuid.uuid4().hex[:6]}",
        name=clean_name,
        race_date=req.race_date,
        distance_km=round(float(req.distance_km), 2),
        priority=prio,
        elevation_gain_m=round(elev, 1),
        elevation_loss_m=round(elev_loss, 1),
        terrain=terr,
        target_peak_km=round(max(20.0, min(160.0, float(req.target_peak_km))), 1) if (req.target_peak_km is not None and float(req.target_peak_km) > 0) else None,
        ambition=normalize_ambition(req.ambition),
        goal_time_min=_goal_time(req.goal_time_min),
        is_qualifier=bool(req.is_qualifier),
    )
    save_races([race])
    add_system_log("INFO", "races", f"Added {race.priority}-Race: {race.name} ({race.race_date.isoformat()}, {race.distance_km} km).")
    return {"status": "CREATED", "race": race.model_dump()}

@app.put("/api/races/{race_id}")
def update_race(race_id: str, req: RaceCreateRequest):
    existing = get_race(race_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Race ID '{race_id}' not found.")
    clean_name = req.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Race name cannot be empty.")
    if req.distance_km <= 0 or req.distance_km > 500:
        raise HTTPException(status_code=400, detail="Race distance must be between 0.1 and 500 km.")
    prio = req.priority.strip().upper()
    if prio not in ("A", "B", "C"):
        raise HTTPException(status_code=400, detail="Race priority must be A, B, or C.")
    terr = (req.terrain or "ROAD").strip().upper()
    if terr not in ("ROAD", "TRAIL"):
        terr = "ROAD"
    elev = max(0.0, min(20000.0, float(req.elevation_gain_m or 0.0)))
    elev_loss = (
        max(0.0, min(20000.0, float(req.elevation_loss_m)))
        if req.elevation_loss_m is not None
        else elev
    )
    updated = RaceGoal(
        race_id=race_id,
        name=clean_name,
        race_date=req.race_date,
        distance_km=round(float(req.distance_km), 2),
        priority=prio,
        elevation_gain_m=round(elev, 1),
        elevation_loss_m=round(elev_loss, 1),
        terrain=terr,
        target_peak_km=round(max(20.0, min(160.0, float(req.target_peak_km))), 1) if (req.target_peak_km is not None and float(req.target_peak_km) > 0) else None,
        target_pace_sec_km=existing.target_pace_sec_km,
        # Left alone when the form does not send them.
        ambition=normalize_ambition(req.ambition) if req.ambition is not None else existing.ambition,
        goal_time_min=_goal_time(req.goal_time_min) if "goal_time_min" in req.model_fields_set else existing.goal_time_min,
        is_qualifier=bool(req.is_qualifier),
    )
    save_races([updated])
    add_system_log("INFO", "races", f"Updated {updated.priority}-Race: {updated.name} ({updated.race_date.isoformat()}, {updated.distance_km} km).")
    return {"status": "UPDATED", "race": updated.model_dump()}

@app.delete("/api/races/{race_id}")
def remove_race(race_id: str):
    delete_race(race_id)
    add_system_log("INFO", "races", f"Deleted race ID {race_id}.")
    return {"status": "DELETED", "race_id": race_id}

@app.post("/api/races/{race_id}/gpx")
async def upload_race_gpx(race_id: str, file: UploadFile = File(...)):
    race = get_race(race_id)
    if race is None:
        raise HTTPException(status_code=404, detail=f"Race ID '{race_id}' not found.")
    try:
        raw_bytes = await file.read()
        if len(raw_bytes) > 15 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="GPX file exceeds 15 MB limit.")
        content = raw_bytes.decode("utf-8-sig", errors="replace")
        course = parse_gpx_course(content, filename=file.filename or "course.gpx")
        save_race_course(race_id, course)
        # Update race elevation gain/loss from GPX if they were 0
        if float(race.elevation_gain_m or 0.0) <= 0.0 and course["elevation_gain_m"] > 0:
            updated = race.model_copy(update={
                "elevation_gain_m": float(course["elevation_gain_m"]),
                "elevation_loss_m": float(course["elevation_loss_m"]),
            })
            save_races([updated])
        add_system_log(
            "INFO", "races",
            f"Uploaded GPX '{course['filename']}' for {race.name} ({course['distance_km']} km, +{course['elevation_gain_m']}m / -{course['elevation_loss_m']}m)."
        )
        return {"status": "UPLOADED", "race_id": race_id, "course": course}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"GPX parse error: {exc}")

@app.delete("/api/races/{race_id}/gpx")
def remove_race_gpx(race_id: str):
    delete_race_course(race_id)
    add_system_log("INFO", "races", f"Removed uploaded GPX course for race ID {race_id}.")
    return {"status": "DELETED", "race_id": race_id}

@app.post("/api/backtest")
def post_backtest(req: BacktestRequest):
    cfg_snap = snapshot_config(cfg)
    _, _, metrics, _, _, _ = _get_engine_state(cfg_snap)
    return run_backtest(metrics, req, cfg=cfg_snap)

@app.post("/api/gaps/dismiss")
def dismiss_data_gaps(req: GapDismissRequest):
    tag = (req.state_tag or "NO_DATA").strip().upper()
    if tag not in VALID_STATE_TAGS:
        raise HTTPException(status_code=400, detail=f"Invalid state_tag '{tag}'.")

    _, wellness, _, _, gaps, _ = _get_engine_state()
    w_by_day = {w.day: w for w in wellness}
    ranges: list = []

    if req.dismiss_all:
        for g in gaps:
            if req.gap_type and g.get("type") != req.gap_type:
                continue
            ranges.append((date.fromisoformat(g["start_date"]), date.fromisoformat(g["end_date"])))
    else:
        if req.start_date is None or req.end_date is None:
            raise HTTPException(status_code=400, detail="Provide start_date and end_date, or set dismiss_all=true.")
        if req.end_date < req.start_date:
            raise HTTPException(status_code=400, detail="end_date cannot be earlier than start_date.")
        ranges.append((req.start_date, req.end_date))

    updated_days = {}
    for s_d, e_d in ranges:
        span = (e_d - s_d).days + 1
        if span > 1825:
            raise HTTPException(status_code=400, detail="Date range too large (max 1825 days).")
        for offset in range(span):
            d = s_d + timedelta(days=offset)
            existing = w_by_day.get(d)
            if existing is not None:
                updated_days[d] = existing.model_copy(update={"state_tag": tag, "notes": req.notes or existing.notes})
            else:
                updated_days[d] = WellnessDay(day=d, state_tag=tag, notes=req.notes)

    if updated_days:
        save_wellness(list(updated_days.values()), overwrite_tags=True)
        add_system_log("INFO", "gaps", f"Dismissed {len(updated_days)} gap day(s) across {len(ranges)} window(s) as {tag}.")

    return {
        "status": "DISMISSED",
        "state_tag": tag,
        "windows_dismissed": len(ranges),
        "days_updated": len(updated_days),
    }

@app.post("/api/rtr-gate/clear")
def clear_rtr_gate(req: Optional[ClearRtrGateRequest] = None):
    payload = req or ClearRtrGateRequest()
    with CFG_LOCK:
        if payload.restore:
            cfg.rtr_cleared_date = ""
            status_lbl = "RESTORED"
        else:
            clear_d = payload.clear_date or date.today()
            cfg.rtr_cleared_date = clear_d.isoformat()
            status_lbl = "CLEARED"
        save_settings(cfg.export_persisted())
        cleared_val = cfg.rtr_cleared_date
    if status_lbl == "CLEARED":
        add_system_log("INFO", "rtr-gate", f"Manually ended Return-to-Run Gate early (effective {cleared_val}).")
    else:
        add_system_log("INFO", "rtr-gate", "Restored automatic Return-to-Run Gate evaluation.")
    return {"status": status_lbl, "rtr_cleared_date": cleared_val}


@app.post("/api/quality-tss-modifier")
def set_quality_tss_modifier(req: QualityTssModifierRequest):
    normalized = normalize_next_quality_tss_modifier({
        "scale": req.scale,
        "source_date": req.source_date.isoformat(),
        "reason": req.reason,
    })
    if not normalized:
        raise HTTPException(status_code=400, detail="Invalid Quality TSS scale (expected 0.65..0.95).")
    with CFG_LOCK:
        cfg.next_quality_tss_modifier = normalized
        save_settings(cfg.export_persisted())
    with _STATE_CACHE_LOCK:
        _STATE_CACHE["key"] = None
        _STATE_CACHE["value"] = None
    add_system_log("INFO", "coaching", f"Applied one-shot Quality Load Adjustment (-{normalized['pct_reduction']}% TSS) from {normalized['source_date']}.")
    return {"status": "APPLIED", "modifier": normalized}


@app.delete("/api/quality-tss-modifier")
def clear_quality_tss_modifier():
    with CFG_LOCK:
        cfg.next_quality_tss_modifier = None
        save_settings(cfg.export_persisted())
    with _STATE_CACHE_LOCK:
        _STATE_CACHE["key"] = None
        _STATE_CACHE["value"] = None
    add_system_log("INFO", "coaching", "Cleared active one-shot Quality Load Adjustment.")
    return {"status": "CLEARED", "cleared": True}

@app.post("/api/state-tag")
def set_state_tag(override: DailyOverride):
    tag = (override.state_tag or "").strip().upper()
    if tag not in VALID_STATE_TAGS:
        raise HTTPException(status_code=400, detail=f"Invalid state_tag '{tag}'. Valid: {', '.join(sorted(VALID_STATE_TAGS))}.")
    set_state_tag_atomic(override.day, tag, override.notes or "")
    add_system_log("INFO", "state-tag", f"Set state tag {tag} on {override.day.isoformat()}.")
    return {"status": "UPDATED", "day": override.day.isoformat(), "state_tag": tag}

@app.post("/api/patch-csv")
async def upload_patch_csv(file: UploadFile = File(...)):
    try:
        content = (await file.read()).decode("utf-8-sig")
        patched = parse_gap_patch_csv(content)
        if not patched:
            raise HTTPException(status_code=400, detail="No valid wellness rows found. Check CSV headers (date,hrv_rmssd,rhr,sleep_hours,state_tag).")
        count = save_wellness(patched)
        add_system_log("INFO", "csv-import", f"Patched {count} wellness rows from CSV.")
        return {"status": "PATCHED", "rows_updated": count}
    except HTTPException:
        raise
    except Exception as exc:
        add_system_log("ERROR", "csv-import", f"Wellness CSV import failed: {exc}")
        raise HTTPException(status_code=400, detail=f"Invalid wellness CSV: {exc}")

@app.post("/api/import-activities-csv")
async def upload_activities_csv(file: UploadFile = File(...)):
    try:
        content = (await file.read()).decode("utf-8-sig")
        parsed = parse_activities_csv(content)
        if not parsed:
            raise HTTPException(status_code=400, detail="No valid activity rows found. Check CSV headers.")
        maybe_backfill_activities_weather(parsed, snapshot_config(cfg))
        count = save_activities(parsed)
        add_system_log("INFO", "csv-import", f"Imported {count} activities from CSV.")
        return {"status": "IMPORTED", "activities_saved": count}
    except HTTPException:
        raise
    except Exception as exc:
        add_system_log("ERROR", "csv-import", f"Activities CSV import failed: {exc}")
        raise HTTPException(status_code=400, detail=f"Invalid activities CSV: {exc}")

@app.get("/api/templates/wellness-patch.csv", response_class=PlainTextResponse)
def download_wellness_template():
    return "date,hrv_rmssd,rhr,sleep_hours,state_tag\n2026-05-01,64.5,48,7.4,NORMAL\n2026-05-02,61.0,49,7.1,NORMAL\n"

@app.get("/api/templates/activities.csv", response_class=PlainTextResponse)
def download_activities_template():
    return (
        "activity_id,activity_date,sport_type,name,duration_min,distance_km,elevation_gain_m,elevation_loss_m,"
        "avg_hr,max_hr,avg_cadence,avg_pace_sec_km,gap_sec_km,raw_tss,pa_hr_decoupling,rpe,expected_rpe\n"
        "csv_1,2026-05-01,Run,Easy Aerobic Run,50,9.5,60,60,144,158,175,315,310,48,2.8,4,4\n"
        "csv_2,2026-05-02,Ride,Zone 2 Bike,60,30.0,150,150,136,152,,0,0,50,,5,5\n"
    )

@app.post("/api/intervals/test")
def test_intervals_connection(req: IntervalsSyncRequest):
    aid = (req.athlete_id or cfg.intervals_athlete_id or "0").strip() or "0"
    key = (req.api_key or cfg.intervals_api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Provide an Intervals.icu API Key or save one in Settings & Logs first.")
    try:
        client = IntervalsClient(aid, key)
        info = client.test_connection()
        add_system_log("INFO", "intervals", f"Connection test OK: {info['name']} (ID: {info['athlete_id']}).")
        return info
    except IntervalsAPIError as exc:
        add_system_log("ERROR", "intervals", f"Connection test failed: {exc}")
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))
    except Exception as exc:
        add_system_log("ERROR", "intervals", f"Connection test error: {exc}")
        raise HTTPException(status_code=500, detail=f"Connection test error: {exc}")

@app.post("/api/intervals/sync")
def sync_from_intervals(req: IntervalsSyncRequest):
    aid = (req.athlete_id or cfg.intervals_athlete_id or "0").strip() or "0"
    key = (req.api_key or cfg.intervals_api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Provide an Intervals.icu API Key or save one in Settings & Logs.")
    try:
        client = IntervalsClient(aid, key)
        newest = date.today()
        oldest = newest - timedelta(days=req.lookback_days)
        acts, well = client.fetch_multi_year(oldest, newest)
        # Seasonal (181-365d) runs need shade WBGT for the SEASONAL_365D LT1 drift gate
        wx_lookback = max(180, min(365, int(req.lookback_days)))
        maybe_backfill_activities_weather(acts, snapshot_config(cfg), lookback_days=wx_lookback)
        if req.replace_existing and (acts or well):
            backup_dir = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)) or ".", "backups")
            bak_path = create_rolling_backup(backup_dir, keep=4, prefix="pre-wipe", db_path=DB_PATH)
            if bak_path:
                add_system_log("INFO", "backup", f"Created pre-wipe SQLite backup: {os.path.basename(bak_path)}")
            n_a, n_w = replace_all_training_data(acts, well, clear_seed_races=True)
        else:
            n_a = save_activities(acts)
            n_w = save_wellness(well)
        n_pc = 0
        try:
            pc_pts = client.fetch_run_pace_curves()
            if pc_pts:
                n_pc = save_pace_curve_points(pc_pts)
        except Exception:
            pass
        n_hc = 0
        try:
            hc_pts = fetch_hr_curves_logged(client, "intervals")
            if hc_pts:
                n_hc = save_hr_curve_points(hc_pts, db_path=DB_PATH)
        except Exception as exc:
            add_system_log("WARN", "intervals", f"HR curve fetch failed: {exc}")
        stream_res = {
            "fetched_ok": 0,
            "marked_unavailable": 0,
            "errors": 0,
            "rate_limited": False,
            "last_error": None,
            "remaining_candidates": 0,
        }
        try:
            all_stored_acts = load_activities()
            stream_res = backfill_activity_streams(
                client,
                all_stored_acts,
                db_path=DB_PATH,
                max_per_sync=30,
                window_days=STREAM_BACKFILL_WINDOW_DAYS,
                sleep_sec=0.15,
                today_ref=newest,
                retry_unavailable_if_empty=True,
            )
            if stream_res.get("errors", 0) > 0:
                add_system_log(
                    "WARN",
                    "intervals",
                    f"Activity stream backfill hit {stream_res['errors']} error(s)"
                    + (f": {stream_res['last_error']}" if stream_res.get("last_error") else "."),
                )
        except Exception as exc:
            add_system_log("WARN", "intervals", f"Activity stream backfill failed: {exc}")
        n_races = 0
        if cfg.sync_intervals_races:
            try:
                race_end = newest + timedelta(days=365)
                icu_races = client.fetch_race_events(newest, race_end)
                if icu_races:
                    save_synced_races(icu_races)
                    n_races = len(icu_races)
                prune_missing_icu_races(newest, race_end, {r.race_id for r in icu_races})
            except Exception:
                pass
        hr_synced_note = ""
        try:
            hr_prof = client.fetch_athlete_hr_profile()
            with CFG_LOCK:
                settings_changed = False
                # Intervals.icu Max HR only seeds onboarding; confirmed/calibrated Max HR is AdaptRun-owned
                if hr_prof.get("max_hr") and int(cfg.confirmed_max_hr_bpm or 0) == 0:
                    cfg.max_hr_default = int(hr_prof["max_hr"])
                    settings_changed = True
                if hr_prof.get("resting_hr"):
                    cfg.resting_hr_default = int(hr_prof["resting_hr"])
                    settings_changed = True
                if hr_prof.get("weight_kg"):
                    cfg.body_weight_kg = round(max(40.0, min(130.0, float(hr_prof["weight_kg"]))), 1)
                    settings_changed = True
                # Clear completed/expired opt-in calibration test schedule if date passed or test synced
                if should_clear_scheduled_calibration_test(getattr(cfg, "scheduled_calibration_test", None), acts, newest):
                    cfg.scheduled_calibration_test = None
                    settings_changed = True
                if settings_changed:
                    save_settings(cfg.export_persisted())
                    hr_synced_note = f" | Profile synced (MaxHR={cfg.max_hr_default}, RHR={cfg.resting_hr_default}, Wt={cfg.body_weight_kg}kg; AdaptRun owns LTHR)"
        except Exception:
            pass
        with CFG_LOCK:
            if req.api_key and not cfg.intervals_api_key:
                cfg.intervals_athlete_id = aid
                cfg.intervals_api_key = key
                save_settings(cfg.export_persisted())
        add_system_log(
            "INFO",
            "intervals",
            f"Manual sync pulled {n_a} activities & {n_w} wellness days ({req.lookback_days}d, replace={req.replace_existing}, "
            f"HR curves={n_hc}, streams={stream_res['fetched_ok']} ok/{stream_res.get('marked_unavailable', 0)} unavail/"
            f"{stream_res.get('remaining_candidates', 0)} left){hr_synced_note}.",
        )
        return {
            "status": "SYNCED",
            "activities_saved": n_a,
            "wellness_days_saved": n_w,
            "pace_curve_points_saved": n_pc,
            "hr_curve_points_saved": n_hc,
            "streams_fetched": stream_res["fetched_ok"],
            "streams_unavailable": stream_res.get("marked_unavailable", 0),
            "streams_errors": stream_res.get("errors", 0),
            "streams_rate_limited": stream_res["rate_limited"],
            "streams_last_error": stream_res.get("last_error"),
            "streams_remaining": stream_res["remaining_candidates"],
            "races_imported": n_races,
            "replaced_existing": req.replace_existing,
            "synced_lthr": None,
            "synced_max_hr": cfg.max_hr_default,
        }
    except IntervalsAPIError as exc:
        add_system_log("ERROR", "intervals", f"Sync failed: {exc}")
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))
    except Exception as exc:
        add_system_log("ERROR", "intervals", f"Unexpected sync error: {exc}")
        raise HTTPException(status_code=500, detail=f"Unexpected sync error: {exc}")

@app.post("/api/intervals/focus-sync")
def focus_sync_from_intervals(lookback_days: int = 3):
    try:
        return run_focus_delta_sync(cfg, lookback_days=lookback_days, min_interval_sec=300)
    except IntervalsAPIError as exc:
        add_system_log("WARN", "focus-sync", f"Auto focus sync skipped: {exc}")
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))
    except Exception as exc:
        add_system_log("WARN", "focus-sync", f"Auto focus sync error: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))

@app.post("/api/intervals/push-today")
def push_today_to_intervals(planned_type: str = "AUTO", modality: str = "HYBRID", indoor_treadmill: bool = False):
    b = _build_today_adaptation_bundle(
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=52,
        indoor_treadmill=indoor_treadmill,
    )
    cfg_snap = b["cfg"]
    if not cfg_snap.intervals_api_key:
        raise HTTPException(status_code=400, detail="Configure your Intervals.icu API Key in Settings & Logs first.")
    followed = _followed_plan(b, planned_type)
    today = b["today"]
    sanitized, metrics, zones = b["sanitized"], b["metrics"], b["zones"]
    races, periodization, target_dist = b["races"], b["periodization"], b["target_dist"]
    state_vec, adaptation = b["state_vec"], b["adaptation"]
    already_done = adaptation.get("status") == "COMPLETED_TODAY"
    if not already_done:
        save_prescriptions([build_prescription_record(adaptation, zones)])
    try:
        with _SYNC_PUSH_LOCK:
            client = IntervalsClient(cfg_snap.intervals_athlete_id or "0", cfg_snap.intervals_api_key)
            push_days = int(cfg_snap.push_horizon_days) if int(cfg_snap.push_horizon_days) in (1, 3, 7) else 1
            if followed:
                items = followed_schedule(followed, b, adaptation, push_days)
                if not items:
                    return {"status": "SKIPPED", "action": "COMPLETED_TODAY", "event": {}, "workout": adaptation["workout"]}
                resp = client.push_schedule_horizon(items, run_hour=cfg_snap.preferred_run_hour)
                action_lbl = f"SYNCED_{len(items)}D_DAILY_PLAN"
            elif push_days > 1:
                push_heat_acc = b.get("heat_acclimation")
                push_q_mod = b.get("active_quality_tss_modifier")
                sched_h = build_14day_schedule(
                    today_adaptation=adaptation,
                    zones_info=zones,
                    modality=adaptation["modality"],
                    current_ctl=float(metrics[-1]["ctl"]),
                    target_race_distance_km=target_dist,
                    macrocycle_phase=periodization["active_phase"],
                    cfg=cfg_snap,
                    daily_metrics=metrics,
                    sanitized_activities=sanitized,
                    state_vector=state_vec,
                    start_day=today,
                    periodization=periodization,
                    races=races,
                    weather_info=b["weather_info"],
                    indoor_treadmill=indoor_treadmill,
                    heat_acclimation_pct=float((push_heat_acc or {}).get("acclimation_pct") or 0.0),
                    quality_tss_scale=float(push_q_mod["scale"]) if push_q_mod else 1.0,
                    precomputed_horizon=b.get("precomputed_horizon"),
                )[:push_days]
                if already_done:
                    sched_h = sched_h[1:]
                resp = client.push_schedule_horizon(sched_h, run_hour=cfg_snap.preferred_run_hour)
                action_lbl = f"SYNCED_{len(sched_h)}D_UPCOMING" if already_done else f"SYNCED_{push_days}D"
            elif already_done:
                return {"status": "SKIPPED", "action": "COMPLETED_TODAY", "event": {}, "workout": adaptation["workout"]}
            else:
                resp = client.push_daily_workout(
                    today,
                    adaptation["workout"]["title"],
                    adaptation["workout"]["intervals_icu_syntax"],
                    workout_type=adaptation["adapted_type"],
                    run_hour=cfg_snap.preferred_run_hour,
                )
                action_lbl = resp.get("action", "PUSHED") if isinstance(resp, dict) else "PUSHED"
    except IntervalsAPIError as exc:
        add_system_log("ERROR", "intervals", f"Push failed: {exc}")
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))
    add_system_log("INFO", "intervals", f"{action_lbl}: '{adaptation['workout']['title']}' ({adaptation['adapted_type']}) to Intervals.icu calendar.")
    return {"status": "PUSHED", "action": action_lbl, "event": resp, "workout": adaptation["workout"]}


@app.post("/api/zones/apply-proposal")
def apply_zone_proposal(req: Optional[ZoneProposalApplyRequest] = None):
    payload = req or ZoneProposalApplyRequest()
    _, _, _, cur_zones, _, _ = _get_engine_state()
    prop = cur_zones.get("pending_proposal") or {}

    raw_lt1 = payload.lt1_bpm if payload.lt1_bpm is not None else (prop.get("proposed_lt1_bpm") or cur_zones.get("candidate_lt1_bpm") or cur_zones.get("lt1_bpm"))
    raw_lt2 = payload.lt2_bpm if payload.lt2_bpm is not None else (prop.get("proposed_lt2_bpm") or cur_zones.get("candidate_lt2_bpm") or cur_zones.get("lt2_bpm"))
    # Max HR changes only when explicitly requested or when the proposal carries a qualifying Max HR change;
    # an LT1/LT2-only apply must not restore a sustained peak the athlete rejected.
    if payload.max_hr_bpm is not None:
        raw_max = payload.max_hr_bpm
    elif prop.get("has_proposal") and int(prop.get("max_hr_delta_bpm") or 0) != 0:
        raw_max = prop.get("proposed_max_hr_bpm")
    else:
        raw_max = None

    lt1_val = int(round(float(raw_lt1)))
    lt2_val = int(round(float(raw_lt2)))
    max_val = int(round(float(raw_max))) if raw_max is not None else None
    if not (90 <= lt1_val <= 195) or not (110 <= lt2_val <= 215):
        raise HTTPException(status_code=400, detail="Invalid LT1/LT2 thresholds (require LT1 90..195 and LT2 110..215 bpm).")
    _validate_lt1_lt2_pair(lt1_val, lt2_val)

    with CFG_LOCK:
        lt1_ov = int(cfg.lt1_override_bpm or 0)
        lt2_ov = int(cfg.lthr_override_bpm or 0)
        locked = []
        if lt1_ov > 0 and lt1_val != lt1_ov:
            locked.append(f"LT1 (manual override {lt1_ov} bpm)")
        if lt2_ov > 0 and lt2_val != lt2_ov:
            locked.append(f"LT2 (manual override {lt2_ov} bpm)")
        if locked and not payload.clear_overrides:
            raise HTTPException(
                status_code=409,
                detail=f"Proposal would not change active zones: {', '.join(locked)} locks the target threshold. "
                       "Clear the manual override or resend with clear_overrides=true.",
            )
        if payload.clear_overrides:
            lt1_ov = lt2_ov = 0
            cfg.lt1_override_bpm = 0
            cfg.lthr_override_bpm = 0
        # Remaining (matching) overrides stay active, so validate the effective pair too
        _validate_lt1_lt2_pair(lt1_ov or lt1_val, lt2_ov or lt2_val)
        cfg.confirmed_lt1_bpm = lt1_val
        cfg.confirmed_lt2_bpm = lt2_val
        if max_val is not None:
            cfg.confirmed_max_hr_bpm = max(cfg.max_hr_default, min(225, max_val))
        elif int(cfg.confirmed_max_hr_bpm or 0) == 0:
            # First confirmation: freeze the Max HR the active zones already use
            frozen = int(cur_zones.get("max_hr_used") or cfg.max_hr_default)
            cfg.confirmed_max_hr_bpm = max(cfg.max_hr_default, min(225, frozen))
        cfg.confirmed_zones_updated_at = date.today().isoformat()
        if lt1_ov == 0:
            cfg.lt1_source = "CONFIRMED"
        if lt2_ov == 0:
            cfg.lthr_source = "CONFIRMED"
        cfg.dismissed_zone_proposal = None
        save_settings(cfg.export_persisted())
        aid = cfg.intervals_athlete_id or "0"
        api_key = cfg.intervals_api_key or ""
    _invalidate_state_cache()

    _, _, _, updated_zones, _, _ = _get_engine_state(snapshot_config(cfg))
    add_system_log("INFO", "zones", f"Confirmed empirical HR zones: LT1={updated_zones['lt1_bpm']} bpm, LT2={updated_zones['lt2_bpm']} bpm, MaxHR={updated_zones['max_hr_used']} bpm.")

    intervals_sync = {"synced": False, "skipped": not bool(payload.sync_to_intervals)}
    if payload.sync_to_intervals:
        if not api_key:
            intervals_sync = {"synced": False, "warning": "Local zones saved, but Intervals.icu API Key is not configured."}
        else:
            try:
                client = IntervalsClient(aid, api_key)
                put_res = client.update_run_hr_zones(
                    lthr_bpm=updated_zones["lt2_bpm"],
                    zones=updated_zones["zones"],
                    max_hr=updated_zones["max_hr_used"],
                )
                intervals_sync = {"synced": True, **put_res}
                add_system_log("INFO", "zones", f"Synced updated LT2 ({updated_zones['lt2_bpm']} bpm) & 5 HR zones to Intervals.icu sportSettings.")
            except Exception as exc:
                add_system_log("WARN", "zones", f"Confirmed local zones, but Intervals.icu sportSettings sync failed: {exc}")
                intervals_sync = {"synced": False, "warning": f"Local zones saved, but Intervals.icu sync failed: {exc}"}

    return {"status": "APPLIED", "zones": updated_zones, "intervals_sync": intervals_sync}


@app.post("/api/zones/dismiss-proposal")
def dismiss_zone_proposal(req: Optional[ZoneProposalDismissRequest] = None):
    payload = req or ZoneProposalDismissRequest()
    _, _, _, cur_zones, _, _ = _get_engine_state()
    prop = cur_zones.get("pending_proposal") or {}
    lt1_v = int(round(float(payload.lt1_bpm if payload.lt1_bpm is not None else (prop.get("proposed_lt1_bpm") or cur_zones.get("candidate_lt1_bpm") or 0))))
    lt2_v = int(round(float(payload.lt2_bpm if payload.lt2_bpm is not None else (prop.get("proposed_lt2_bpm") or cur_zones.get("candidate_lt2_bpm") or 0))))
    max_raw = payload.max_hr_bpm if payload.max_hr_bpm is not None else prop.get("proposed_max_hr_bpm")
    norm = normalize_dismissed_zone_proposal({
        "lt1_bpm": lt1_v,
        "lt2_bpm": lt2_v,
        "max_hr_bpm": int(round(float(max_raw))) if max_raw else 0,
        "dismissed_at": date.today().isoformat(),
    })
    with CFG_LOCK:
        cfg.dismissed_zone_proposal = norm
        save_settings(cfg.export_persisted())
    _invalidate_state_cache()
    add_system_log("INFO", "zones", f"Dismissed proposed zone update (LT1={lt1_v}, LT2={lt2_v}) for 14 days.")
    return {"status": "DISMISSED", "dismissed_zone_proposal": norm}


@app.post("/api/zones/reset-to-auto")
def reset_zones_to_auto(req: Optional[ZoneResetRequest] = None):
    payload = req or ZoneResetRequest()
    with CFG_LOCK:
        _reset_zone_baselines_locked(lt1=payload.lt1, lt2=payload.lt2, max_hr=payload.max_hr)
        save_settings(cfg.export_persisted())
    _invalidate_state_cache()
    _, _, _, updated_zones, _, _ = _get_engine_state(snapshot_config(cfg))
    cleared = [n for n, on in (("LT1", payload.lt1), ("LT2", payload.lt2), ("Max HR", payload.max_hr)) if on]
    add_system_log("INFO", "zones", f"Reset {', '.join(cleared) or 'no'} baselines to AUTO.")
    return {"status": "RESET", "cleared": cleared, "zones": updated_zones}


@app.post("/api/zones/sync-intervals")
def sync_zones_to_intervals():
    cfg_snap = snapshot_config(cfg)
    if not cfg_snap.intervals_api_key:
        raise HTTPException(status_code=400, detail="Configure your Intervals.icu API Key in Settings & Logs first.")
    _, _, _, cur_zones, _, _ = _get_engine_state(cfg_snap)
    try:
        client = IntervalsClient(cfg_snap.intervals_athlete_id or "0", cfg_snap.intervals_api_key)
        res = client.update_run_hr_zones(
            lthr_bpm=cur_zones["lt2_bpm"],
            zones=cur_zones["zones"],
            max_hr=cur_zones["max_hr_used"],
        )
        add_system_log("INFO", "zones", f"Synced active LT2 ({cur_zones['lt2_bpm']} bpm) & 5 HR zones to Intervals.icu sportSettings.")
        return {"status": "SYNCED", "synced": True, **res}
    except IntervalsAPIError as exc:
        add_system_log("ERROR", "zones", f"Intervals.icu sportSettings zone sync failed: {exc}")
        raise HTTPException(status_code=exc.status_code or 502, detail=str(exc))
    except Exception as exc:
        add_system_log("ERROR", "zones", f"Intervals.icu sportSettings zone sync failed: {exc}")
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/zones/tests")
def log_hr_test_anchor(req: HrTestCreateRequest):
    t_type = (req.test_type or "").strip().upper()
    if t_type not in VALID_HR_TEST_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid test_type '{t_type}'. Valid: {', '.join(sorted(VALID_HR_TEST_TYPES))}.")
    if req.lt1_bpm is None and req.lt2_bpm is None:
        raise HTTPException(status_code=400, detail="Provide at least one threshold value (LT1 bpm and/or LT2 bpm).")
    if req.lt1_bpm is not None and not (90 <= int(req.lt1_bpm) <= 195):
        raise HTTPException(status_code=400, detail="LT1 must be between 90 and 195 bpm.")
    if req.lt2_bpm is not None and not (110 <= int(req.lt2_bpm) <= 215):
        raise HTTPException(status_code=400, detail="LT2 must be between 110 and 215 bpm.")
    if req.lt1_bpm is not None and req.lt2_bpm is not None:
        _validate_lt1_lt2_pair(req.lt1_bpm, req.lt2_bpm)
    else:
        # Single-threshold entry: check against the active opposite threshold (override > confirmed > auto)
        cur_zones = _get_engine_state()[3]
        _validate_lt1_lt2_pair(
            req.lt1_bpm if req.lt1_bpm is not None else cur_zones.get("lt1_bpm"),
            req.lt2_bpm if req.lt2_bpm is not None else cur_zones.get("lt2_bpm"),
        )

    entry = {
        "id": f"test_{uuid.uuid4().hex[:8]}",
        "test_date": req.test_date.isoformat(),
        "test_type": t_type,
        "lt1_bpm": int(req.lt1_bpm) if req.lt1_bpm is not None else None,
        "lt2_bpm": int(req.lt2_bpm) if req.lt2_bpm is not None else None,
        "max_hr_bpm": int(req.max_hr_bpm) if (req.max_hr_bpm is not None and 130 <= int(req.max_hr_bpm) <= 225) else None,
        "source": "MANUAL",
        "activity_id": None,
        "notes": (req.notes or "").strip()[:200],
    }
    with CFG_LOCK:
        anchors = list(cfg.hr_test_anchors or [])
        anchors.insert(0, entry)
        cfg.hr_test_anchors = normalize_hr_test_anchors(anchors)
        cfg.dismissed_zone_proposal = None
        save_settings(cfg.export_persisted())
        out_anchors = list(cfg.hr_test_anchors)
    _invalidate_state_cache()
    add_system_log("INFO", "zones", f"Logged {t_type} HR anchor on {entry['test_date']} (LT1={entry['lt1_bpm'] or '-'}, LT2={entry['lt2_bpm'] or '-'}).")
    return {"status": "LOGGED", "test": entry, "hr_test_anchors": out_anchors}


@app.delete("/api/zones/tests/{test_id}")
def delete_hr_test_anchor(test_id: str):
    tid = (test_id or "").strip()
    with CFG_LOCK:
        before = list(cfg.hr_test_anchors or [])
        after = [t for t in before if str(t.get("id")) != tid]
        if len(after) == len(before):
            raise HTTPException(status_code=404, detail=f"Test anchor '{tid}' not found.")
        cfg.hr_test_anchors = after
        save_settings(cfg.export_persisted())
    _invalidate_state_cache()
    add_system_log("INFO", "zones", f"Deleted HR test anchor '{tid}'.")
    return {"status": "DELETED", "test_id": tid, "hr_test_anchors": after}


@app.post("/api/zones/calibration-test/schedule")
def schedule_calibration_test(req: CalibrationTestScheduleRequest):
    t_type = (req.test_type or "").strip().upper()
    if t_type not in VALID_CALIBRATION_TEST_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid calibration test_type '{t_type}'.")
    if req.scheduled_date < date.today():
        raise HTTPException(status_code=400, detail="Scheduled calibration test date cannot be in the past.")
    norm = normalize_scheduled_calibration_test({
        "test_type": t_type,
        "scheduled_date": req.scheduled_date.isoformat(),
        "created_at": date.today().isoformat(),
    })
    with CFG_LOCK:
        cfg.scheduled_calibration_test = norm
        prompts = dict(cfg.dismissed_calibration_prompts or {})
        prompts.pop(t_type, None)
        cfg.dismissed_calibration_prompts = normalize_dismissed_calibration_prompts(prompts)
        save_settings(cfg.export_persisted())
    _invalidate_state_cache()
    add_system_log("INFO", "zones", f"Scheduled opt-in {t_type} calibration test on {norm['scheduled_date']}.")
    return {"status": "SCHEDULED", "scheduled_calibration_test": norm}


@app.delete("/api/zones/calibration-test")
def cancel_or_dismiss_calibration_test(dismiss_type: Optional[str] = None):
    with CFG_LOCK:
        if dismiss_type:
            dt_up = dismiss_type.strip().upper()
            if dt_up in VALID_CALIBRATION_TEST_TYPES:
                prompts = dict(cfg.dismissed_calibration_prompts or {})
                prompts[dt_up] = date.today().isoformat()
                cfg.dismissed_calibration_prompts = normalize_dismissed_calibration_prompts(prompts)
        else:
            cfg.scheduled_calibration_test = None
        save_settings(cfg.export_persisted())
    _invalidate_state_cache()
    return {"status": "UPDATED"}

FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/")
    def serve_index():
        return FileResponse(os.path.join(FRONTEND_DIR, "index.html"))

    @app.get("/manifest.json")
    def serve_manifest():
        return FileResponse(os.path.join(FRONTEND_DIR, "manifest.json"), media_type="application/manifest+json")

    @app.get("/sw.js")
    def serve_sw():
        return FileResponse(os.path.join(FRONTEND_DIR, "sw.js"), media_type="application/javascript")
