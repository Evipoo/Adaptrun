from contextlib import asynccontextmanager
from dataclasses import asdict
import html as html_lib
import hmac
import json
import math
import os
import re
import sys
import tempfile
import uuid
from urllib.parse import unquote, urlparse
from datetime import date, timedelta
from typing import Any, Dict, Optional
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile, File
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from .auth import (
    check_login_rate_limit,
    clear_auth_cookies,
    clear_login_failures,
    client_ip_for_rate_limit,
    effective_request_scheme,
    extract_direct_token,
    get_auth_token,
    get_instance_name,
    is_auth_enabled,
    is_request_authenticated,
    record_login_failure,
    set_session_cookie,
    verify_password,
)
from .config import (
    EngineConfig, CFG_LOCK, normalize_day_constraints,
    snapshot_config, resolve_day_constraint, normalize_date_overrides, VALID_SHOE_ROLES,
    normalize_next_quality_tss_modifier, VALID_HR_ZONE_MODELS, VALID_HR_TEST_TYPES,
    VALID_CALIBRATION_TEST_TYPES, normalize_hr_test_anchors, normalize_dismissed_zone_proposal,
    normalize_scheduled_calibration_test, normalize_dismissed_calibration_prompts, MIN_LT1_LT2_GAP_BPM,
    MAX_WEEKLY_RUN_HOURS_MIN, MAX_WEEKLY_RUN_HOURS_MAX, normalize_mobility_prefs,
    normalize_risk_tolerance,
)
from .env import env_get
from .models import DailyOverride, BacktestRequest, WellnessDay, RaceGoal, VALID_STATE_TAGS
from . import database
from .database import (
    init_db, load_activities, load_wellness, load_races, load_prescriptions,
    save_wellness, save_activities, save_races, save_synced_races, prune_missing_icu_races, save_prescriptions, get_race, delete_race,
    save_race_course, load_race_course, delete_race_course,
    save_settings, save_setting_key, load_settings, log_post_run_feedback, set_state_tag_atomic,
    seed_realistic_dataset, replace_all_training_data,
    save_pace_curve_points, save_hr_curve_points, STREAM_BACKFILL_WINDOW_DAYS,
    create_sqlite_backup, create_rolling_backup, restore_sqlite_backup, restore_sqlite_from_path, has_only_seed_data
)
from .engine_service import (
    _STATE_CACHE,
    _STATE_CACHE_LOCK,
    build_today_bundle,
    get_engine_state,
    invalidate_state_cache,
)
from .hr_zones import (
    evaluate_calibration_test_prompt,
    should_clear_scheduled_calibration_test,
)
from .physiology import (
    MEDICAL_BREAK_TAGS, compute_adherence_profile, compute_calibration_suggestions,
    compute_aerobic_efficiency_trend, compute_shoe_mileage,
    recommend_shoe_for_workout, compute_last_execution_summary,
    compute_niggle_correlations, compute_long_run_durability_log, compute_weekly_review,
    compute_vitals_distributions,
)
from .planner import build_prescription_record, validate_planned_type
from .mobility import build_daily_mobility_plan, compute_mobility_streak, build_strength_prehab_plan, get_mobility_library
from .gpx_pacing import parse_gpx_course
from .periodization import (
    build_race_outlooks, build_race_week_countdown,
    predict_race_times, compute_durability_profile
)
from .daily_plan import build_daily_plan
from .plan_history import missed_days, planned_rest_days, previous_plan, save_missed_reason
from .schedule import assemble_adaptation_bundle, build_training_calendar, logged_runs, workouts_to_push
from .season import build_season
from .race_need import goal_table, normalize_ambition, race_need
from .backtester import run_backtest
from .intervals_client import (
    IntervalsClient, IntervalsAPIError, parse_gap_patch_csv, parse_activities_csv,
    backfill_activity_streams,
)
from .weather import maybe_backfill_activities_weather
from .scheduler import (
    start_background_scheduler, stop_background_scheduler, get_scheduler_status, update_scheduler_hour,
    run_morning_sync_and_push, run_focus_delta_sync, add_system_log, fetch_hr_curves_logged, get_system_logs, get_backup_status,
    send_morning_digest_webhook, send_weekly_digest_webhook, filter_activities_needing_weather, _SYNC_PUSH_LOCK
)

cfg = EngineConfig()

@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(os.path.dirname(database.resolve_db_path()) or ".", exist_ok=True)
    init_db()
    if (
        env_get("DEMO", "").strip() == "1"
        and not load_wellness()
        and not load_activities()
    ):
        seed_realistic_dataset()
        add_system_log("INFO", "startup", "RUNBUG_DEMO=1: initialized 730-day deterministic multi-sport seed dataset.")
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

app = FastAPI(title="RunBug Engine v5.13.0", version="5.13.0", lifespan=lifespan)


def _strip_host_port(host_hdr: str) -> str:
    raw = (host_hdr or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[: end + 1] if end != -1 else raw
    if raw.count(":") == 1:
        return raw.split(":", 1)[0].strip()
    return raw


def _is_host_allowed(host_hdr: str) -> bool:
    """Dynamic per-request Host validation:
    - If RUNBUG_ALLOWED_HOSTS is explicitly set (comma-separated, supports '*'), enforce localhost + allowlist.
    - Else if RUNBUG_AUTH_TOKEN is non-empty, allow any Host (token defends against DNS rebinding on LAN/Tailscale).
    - Else enforce strict localhost-only hosts.
    """
    extra_raw = env_get("ALLOWED_HOSTS", "").strip()
    token = env_get("AUTH_TOKEN", "").strip()
    if not extra_raw and token:
        return True
    base = {"localhost", "127.0.0.1", "[::1]", "::1"}
    if "pytest" in sys.modules:
        base.add("testserver")
    allowed = set(base)
    if extra_raw:
        for entry in extra_raw.split(","):
            tok = entry.strip().lower()
            if not tok:
                continue
            if tok == "*":
                return True
            allowed.add(tok)
    host = _strip_host_port(host_hdr)
    if not host:
        return False
    bare = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    if host in allowed or bare in allowed:
        return True
    for pat in allowed:
        if pat.startswith("*.") and bare.endswith(pat[1:]):
            return True
    return False


class _DynamicHostMiddleware:
    """Outermost ASGI middleware: rejects disallowed Host headers before body parsing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            host_hdr = ""
            for k, v in scope.get("headers") or ():
                if k == b"host":
                    host_hdr = v.decode("latin-1")
                    break
            if not _is_host_allowed(host_hdr):
                body = b"Invalid host header"
                await send({
                    "type": "http.response.start",
                    "status": 400,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def _extract_request_token(request) -> str:
    return extract_direct_token(request)


def _parse_host_port(netloc: str, scheme: str) -> tuple:
    p = urlparse(f"{scheme}://{netloc}")
    host = (p.hostname or "").strip().lower()
    if p.port is not None:
        port = p.port
    else:
        port = 443 if scheme == "https" else 80
    return host, port


def _apply_mobility_hold_scale(plan: dict, prefs: dict) -> dict:
    hold_scale = float(prefs.get("hold_scale", 1.0) or 1.0)
    if abs(hold_scale - 1.0) > 1e-6:
        total_sec = sum(
            max(15, int(round((float(st.get("sec_per_side") or st.get("total_sec") or 30) * hold_scale) / 5.0) * 5))
            * (2 if st.get("bilateral") else 1)
            for st in plan.get("stretches", [])
        )
        plan["estimated_total_sec"] = total_sec
        plan["estimated_total_min"] = round(total_sec / 60.0, 1)
    plan["prefs"] = prefs
    return plan


def _is_cross_origin_request(request) -> bool:
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
        return True
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return False
    if origin.lower() == "null":
        return True
    op = urlparse(origin)
    if op.scheme not in ("http", "https") or not op.netloc:
        return True
    req_host_hdr = (request.headers.get("host") or "").strip()
    if not req_host_hdr:
        return True
    req_scheme = effective_request_scheme(request)
    if op.scheme != req_scheme:
        return True
    o_host, o_port = _parse_host_port(op.netloc, op.scheme)
    r_host, r_port = _parse_host_port(req_host_hdr, req_scheme)
    return (o_host != r_host) or (o_port != r_port)


def _reject_non_finite_constant(token: str):
    raise ValueError(f"Non-finite JSON number '{token}' is not allowed.")


def _intervals_http_exception(exc: IntervalsAPIError) -> HTTPException:
    upstream = int(exc.status_code) if exc.status_code else None
    if upstream in (401, 403):
        return HTTPException(
            status_code=502,
            detail={"message": str(exc), "upstream_status": upstream},
        )
    return HTTPException(status_code=upstream or 502, detail=str(exc))


@app.middleware("http")
async def api_token_guard(request, call_next):
    """
    Cross-origin CSRF guard (always active on mutating /api/* and auth endpoints) plus optional
    shared-secret / signed HttpOnly session guard when RUNBUG_AUTH_TOKEN is set. Also rejects
    non-finite JSON numbers (NaN/Infinity) with HTTP 400.
    """
    expected = get_auth_token()
    norm_path = re.sub(r"^/+", "/", request.url.path or "/")
    is_api = norm_path.startswith("/api/")
    is_auth_public_api = norm_path in ("/api/auth/login", "/api/auth/logout", "/api/auth/status")
    is_protected = (
        (is_api and not is_auth_public_api)
        or norm_path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect")
    )
    if (is_api or norm_path in ("/login", "/logout")) and request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        if _is_cross_origin_request(request):
            return JSONResponse({"detail": "Forbidden: cross-origin request rejected."}, status_code=403)
    if expected and is_protected:
        if not is_request_authenticated(request, expected):
            return JSONResponse({"detail": "Unauthorized: missing or invalid RunBug access token."}, status_code=401)
    if is_api and request.method.upper() in ("POST", "PUT", "PATCH"):
        ctype = (request.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            raw_body = await request.body()
            if raw_body:
                try:
                    parsed_body = json.loads(raw_body, parse_constant=_reject_non_finite_constant)
                except ValueError as exc:
                    return JSONResponse({"detail": f"Invalid JSON payload: {exc}"}, status_code=400)
                if isinstance(parsed_body, dict):
                    for k, v in parsed_body.items():
                        if k in EngineConfig._BOUNDS and isinstance(v, bool):
                            return JSONResponse(
                                {"detail": f"Invalid JSON payload: '{k}' must be a number, not a boolean."},
                                status_code=400,
                            )
    return await call_next(request)


# Register AFTER api_token_guard so Starlette runs _DynamicHostMiddleware outermost (before body parsing).
app.add_middleware(_DynamicHostMiddleware)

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
    tau1_fitness: Optional[float] = None
    tau2_fatigue: Optional[float] = None
    max_hr_default: Optional[int] = None
    lthr_override_bpm: Optional[int] = None
    lt1_override_bpm: Optional[int] = None
    reset_zones_to_auto: bool = False
    hr_zone_model: Optional[str] = None
    metabolic_chronic_floor: Optional[float] = None
    mechanical_chronic_floor: Optional[float] = None
    sleep_downgrade_hours: Optional[float] = None
    risk_tolerance: Optional[str] = None
    auto_schedule_assessments: Optional[bool] = None

class PlanPreviewRequest(BaseModel):
    risk_tolerance: str = "NORMAL"

class WeeklyScheduleRequest(BaseModel):
    day_constraints: Optional[Dict[str, Dict[str, Any]]] = None

class ThresholdsRequest(BaseModel):
    risk_tolerance: Optional[str] = None

class SystemSettingsRequest(BaseModel):
    intervals_athlete_id: Optional[str] = None
    intervals_api_key: Optional[str] = None
    clear_intervals_api_key: Optional[bool] = None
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
    shoe_alert_km: Optional[float] = None
    body_weight_kg: Optional[float] = None
    plan_keep_two_days_fixed: Optional[bool] = None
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
    rpe: float = Field(..., ge=1, le=10)
    expected_rpe: float = Field(default=5.0, ge=1, le=10)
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
    lookback_days: int = Field(default=365, ge=1, le=3650)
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


MAX_CSV_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_GPX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_DB_UPLOAD_BYTES = 200 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 1024 * 1024


async def _read_upload_bytes_capped(file: UploadFile, max_bytes: int, label: str) -> bytes:
    """Reads an UploadFile in fixed chunks, enforcing `max_bytes` and always closing the upload."""
    chunks = []
    total = 0
    try:
        while True:
            chunk = await file.read(_UPLOAD_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                mb = max_bytes // (1024 * 1024)
                raise HTTPException(status_code=413, detail=f"{label} exceeds {mb} MB limit.")
            chunks.append(chunk)
    finally:
        await file.close()
    return b"".join(chunks)


def _invalidate_state_cache() -> None:
    invalidate_state_cache()


def _get_engine_state(cfg_snap: Optional[EngineConfig] = None):
    snap = cfg_snap or snapshot_config(cfg)
    return get_engine_state(snap, db_path=database.resolve_db_path())


def _validate_planned_type_http(planned_type: Optional[str]) -> str:
    try:
        return validate_planned_type(planned_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _build_today_adaptation_bundle(
    planned_type: str = "AUTO",
    modality: str = "HYBRID",
    horizon_weeks: int = 52,
    indoor_treadmill: bool = False,
    persist_plan: bool = False,
) -> dict:
    """Single-source-of-truth builder shared by dashboard, calendar, lock-prescription, and push-today."""
    planned_type = _validate_planned_type_http(planned_type)
    cfg_snap = snapshot_config(cfg)
    bundle = build_today_bundle(
        cfg_snap=cfg_snap,
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=horizon_weeks,
        indoor_treadmill=indoor_treadmill,
        db_path=database.resolve_db_path(),
        persist_plan=persist_plan,
        allow_cold_start_row=True,
    )
    if bundle.get("empty"):
        raise HTTPException(status_code=404, detail="No wellness or activity data loaded yet.")
    return bundle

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
        persist_plan=True,
    )
    cfg_snap = b["cfg"]
    today = b["today"]
    sanitized, metrics, zones = b["sanitized"], b["metrics"], b["zones"]
    gaps, races, adherence = b["gaps"], b["races"], b["adherence"]
    periodization, active_phase = b["periodization"], b["active_phase"]
    weather_info, state_vec, adaptation = b["weather_info"], b["state_vec"], b["adaptation"]
    heat_acc = b.get("heat_acclimation")
    active_q_mod = b.get("active_quality_tss_modifier")
    current_ctl = float(metrics[-1]["ctl"])
    schedule_14d = b["schedule"]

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
    baseline_wk_km = dur_prof["weekly_km_28d"] or periodization["current_weekly_km"]
    race_predictions = predict_race_times(
        cs_pace_sec_km=zones.get("cs_pace_sec_km", 255.0),
        d_prime_m=zones.get("d_prime_m", 180.0),
        ctl=current_ctl,
        median_pahr_90d=dur_prof["median_pahr_90d"],
        weekly_km_28d=baseline_wk_km,
    )
    upcoming_races = [r for r in races if r.race_date >= today]
    race_outlooks = build_race_outlooks(
        upcoming_races, {r.race_id: load_race_course(r.race_id) for r in upcoming_races},
        periodization, metrics, zones, cfg_snap, durability_profile=dur_prof,
        weather_info=weather_info, heat_acclimation=heat_acc, today=today,
    )
    next_a = next((o for o in race_outlooks if upcoming_a is not None and o["race_id"] == upcoming_a.race_id), None)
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
    _apply_mobility_hold_scale(daily_mobility, normalize_mobility_prefs(cfg_snap.mobility_prefs))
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
    race_week_countdown = build_race_week_countdown(
        upcoming_a,
        pacing_plan=next_a["pacing_plan"] if next_a else None,
        today=today,
        body_weight_kg=cfg_snap.body_weight_kg,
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
        calibration_slots=b.get("calibration_slots"),
    )

    return {
        "latest": metrics[-1],
        "vitals_distributions": compute_vitals_distributions(metrics, cfg_snap),
        "adaptation": adaptation,
        "calibration_prompt": calibration_prompt,
        "daily_mobility": daily_mobility,
        "strength_prehab": strength_prehab,
        "race_week_countdown": race_week_countdown,
        "niggle_patterns": niggle_patterns,
        "durability_log": durability_log,
        "last_execution": last_execution,
        "recommended_shoe": recommended_shoe,
        "state_vector": state_vec,
        "week_progress": adaptation.get("week_progress") or state_vec.get("week_progress"),
        "weather": weather_info,
        "heat_acclimation": heat_acc,
        "active_quality_tss_modifier": active_q_mod,
        "daily_plan": {
            **{k: v for k, v in b["daily_plan"].items() if k != "outline"},
            "missed_days": missed_days(today, metrics),
            "settings": {"plan_keep_two_days_fixed": cfg_snap.plan_keep_two_days_fixed, "no_race_goal": cfg_snap.no_race_goal},
        },
        "adherence": adherence,
        "calibration_suggestions": cal_suggestions,
        "ef_trend": ef_trend,
        "progression_memory": b.get("progression_memory"),
        "bottleneck_profile": b.get("bottleneck_profile"),
        "assessment_readiness": b.get("assessment_readiness"),
        "race_predictions": race_predictions,
        "race_outlooks": race_outlooks,
        "shoe_mileage": shoe_mileage,
        "weekly_config": {
            "day_constraints": cfg_snap.day_constraints,
            "date_overrides": cfg_snap.date_overrides,
        },
        "scheduler": get_scheduler_status(),
        "schedule_14d": schedule_14d,
        "periodization": {k: v for k, v in periodization.items() if k != "day_loads"},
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
            "lt1_override_bpm": cfg_snap.lt1_override_bpm,
            "hr_zone_model": cfg_snap.hr_zone_model,
            "metabolic_chronic_floor": cfg_snap.metabolic_chronic_floor,
            "mechanical_chronic_floor": cfg_snap.mechanical_chronic_floor,
            "sleep_downgrade_hours": cfg_snap.sleep_downgrade_hours,
            "risk_tolerance": cfg_snap.risk_tolerance,
            "auto_schedule_assessments": cfg_snap.auto_schedule_assessments,
        },
        "thresholds": {
            "risk_tolerance": cfg_snap.risk_tolerance,
            "hrv_z_downgrade": cfg_snap.hrv_z_downgrade,
            "hrv_z_rest": cfg_snap.hrv_z_rest,
            "hrv_cv_alert": cfg_snap.hrv_cv_alert,
            "rhr_z_alert": cfg_snap.rhr_z_alert,
            "sleep_rest_hours": cfg_snap.sleep_rest_hours,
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
            "sync_intervals_races": cfg_snap.sync_intervals_races,
            "enable_fueling_cues": cfg_snap.enable_fueling_cues,
            "enable_shoe_alerts": cfg_snap.enable_shoe_alerts,
            "shoe_alert_km": cfg_snap.shoe_alert_km,
            "shoe_roles": cfg_snap.shoe_roles,
            "body_weight_kg": cfg_snap.body_weight_kg,
            "max_weekly_run_hours": cfg_snap.max_weekly_run_hours,
            "enable_weekly_digest_webhook": cfg_snap.enable_weekly_digest_webhook,
            "notification_webhook_set": bool(cfg_snap.notification_webhook_url),
            "total_activities_count": len(sanitized),
            "rtr_cleared_date": cfg_snap.rtr_cleared_date,
            "has_only_seed_data": has_only_seed_data(),
            "auth_enabled": is_auth_enabled(),
            "instance_name": get_instance_name(),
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
    prefs = normalize_mobility_prefs(b["cfg"].mobility_prefs)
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
    return _apply_mobility_hold_scale(plan, prefs)

@app.get("/api/mobility/library")
def get_mobility_library_endpoint(mode: str = "post_run"):
    mode_norm = "pre_run" if str(mode or "").strip().lower() in ("pre_run", "pre", "warmup", "dynamic") else "post_run"
    return {"mode": mode_norm, "items": get_mobility_library(mode_norm)}

@app.get("/api/mobility/prefs")
def get_mobility_prefs():
    prefs = normalize_mobility_prefs(snapshot_config(cfg).mobility_prefs)
    return {"prefs": prefs}

@app.post("/api/mobility/prefs")
def update_mobility_prefs(req: MobilityPrefsRequest):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    with CFG_LOCK:
        merged = normalize_mobility_prefs(cfg.mobility_prefs)
        merged.update(updates)
        cfg.mobility_prefs = normalize_mobility_prefs(merged)
        prefs_snap = normalize_mobility_prefs(cfg.mobility_prefs)
        save_setting_key("mobility_prefs", prefs_snap)
    return {"status": "UPDATED", "prefs": prefs_snap}

@app.post("/api/mobility/complete")
def mark_mobility_complete(req: Optional[MobilityCompleteRequest] = None):
    payload = req or MobilityCompleteRequest()
    today = date.today()
    target_day = payload.day or today
    if target_day > today:
        raise HTTPException(status_code=400, detail="Completion date cannot be in the future.")
    iso = target_day.isoformat()
    with CFG_LOCK:
        cur = {str(d)[:10] for d in (cfg.mobility_completed_dates or []) if len(str(d)) >= 10}
        if payload.completed:
            cur.add(iso)
        else:
            cur.discard(iso)
        cfg.mobility_completed_dates = sorted(cur)[-90:]
        dates_snap = list(cfg.mobility_completed_dates)
        save_setting_key("mobility_completed_dates", dates_snap)
    streak = compute_mobility_streak(dates_snap, today=today)
    add_system_log("INFO", "mobility", f"{'Completed' if payload.completed else 'Unmarked'} daily running mobility routine for {iso} (streak: {streak['streak_days']}d).")
    return {"status": "UPDATED", "day": iso, "completed": payload.completed, "streak": streak}

@app.get("/api/strength")
def get_strength_prehab():
    cfg_snap = snapshot_config(cfg)
    b = _build_today_adaptation_bundle(planned_type="AUTO", modality=cfg_snap.training_modality, horizon_weeks=52)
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
    today = date.today()
    target_day = payload.day or today
    if target_day > today:
        raise HTTPException(status_code=400, detail="Completion date cannot be in the future.")
    iso = target_day.isoformat()
    with CFG_LOCK:
        cur = {str(d)[:10] for d in (cfg.strength_completed_dates or []) if len(str(d)) >= 10}
        if payload.completed:
            cur.add(iso)
        else:
            cur.discard(iso)
        cfg.strength_completed_dates = sorted(cur)[-90:]
        dates_snap = list(cfg.strength_completed_dates)
        save_setting_key("strength_completed_dates", dates_snap)
    add_system_log("INFO", "strength", f"{'Completed' if payload.completed else 'Unmarked'} runner strength/prehab session for {iso}.")
    return {"status": "UPDATED", "day": iso, "completed": payload.completed, "strength_prehab": get_strength_prehab()}

@app.get("/api/calendar")
def get_calendar(
    weeks: int = 4,
    past_weeks: int = 1,
    planned_type: str = "AUTO",
    modality: str = "HYBRID",
    indoor_treadmill: bool = False,
):
    b = _build_today_adaptation_bundle(
        planned_type=planned_type,
        modality=modality,
        horizon_weeks=52,
        indoor_treadmill=indoor_treadmill,
    )
    cal = build_training_calendar(b, weeks=weeks, past_weeks=past_weeks)
    w_info = b.get("weather_info") or {}
    cal["weather_forecast_5d"] = w_info.get("forecast_5d") or []
    cal["weather_forecast_7d"] = w_info.get("forecast_7d") or cal["weather_forecast_5d"]
    return cal

@app.post("/api/schedule/weekly")
def update_weekly_schedule(req: WeeklyScheduleRequest):
    with CFG_LOCK:
        if req.day_constraints:
            cfg.day_constraints = normalize_day_constraints(req.day_constraints)
        save_settings(cfg.export_persisted())
        dc_out = {k: dict(v) for k, v in (cfg.day_constraints or {}).items()}
    add_system_log("INFO", "schedule", "Updated v4.0 flexible day constraints & per-day duration caps.")
    return {
        "status": "PERSISTED",
        "day_constraints": dc_out,
    }

_PLAN_KIND_TO_PIN_ROLE = {
    "LONG": "PIN_LONG_RUN",
    "HARD": "PIN_SPEEDWORK",
    "EASY": "PIN_EASY",
    "REST": "UNAVAILABLE",
}


def _resolve_swap_slot(cfg_obj: EngineConfig, target_day: date, planned_kinds: Dict[str, str]) -> dict:
    """Resolves a day's effective {role, max_duration_min} for ad-hoc swapping.

    When a day is `AUTO` in the weekly template, promotes its currently planned
    session kind (`LONG`/`HARD`/`EASY`/`REST`) into the matching explicit pin
    role so swapping two `AUTO` days actually exchanges their workouts.
    """
    eff = resolve_day_constraint(cfg_obj, target_day)
    role = eff["role"]
    max_min = int(eff["max_duration_min"])
    if role == "AUTO":
        mapped = _PLAN_KIND_TO_PIN_ROLE.get(str(planned_kinds.get(target_day.isoformat()) or "").upper())
        if mapped:
            role = mapped
            if role == "UNAVAILABLE":
                max_min = 0
            elif max_min <= 0:
                max_min = 60
    return {"role": role, "max_duration_min": max_min}


@app.post("/api/schedule/swap-days")
def swap_schedule_days(req: DaySwapRequest):
    if req.date_a == req.date_b:
        raise HTTPException(status_code=400, detail="Choose two distinct dates to swap.")
    if abs((req.date_b - req.date_a).days) > 28:
        raise HTTPException(status_code=400, detail="Ad-hoc swaps must be within 28 days of each other.")
    cutoff_iso = (date.today() - timedelta(days=7)).isoformat()
    planned_kinds: Dict[str, str] = {}
    try:
        bundle = _build_today_adaptation_bundle(
            planned_type="AUTO",
            modality=getattr(cfg, "training_modality", "HYBRID") or "HYBRID",
            horizon_weeks=5,
            indoor_treadmill=False,
        )
        for d_row in (bundle.get("daily_plan") or {}).get("days") or []:
            if isinstance(d_row, dict) and d_row.get("date") and d_row.get("kind"):
                planned_kinds[str(d_row["date"])[:10]] = str(d_row["kind"]).upper()
    except Exception:
        planned_kinds = {}
    a_iso, b_iso = req.date_a.isoformat(), req.date_b.isoformat()
    with CFG_LOCK:
        eff_a = _resolve_swap_slot(cfg, req.date_a, planned_kinds)
        eff_b = _resolve_swap_slot(cfg, req.date_b, planned_kinds)
        pruned = {
            k: v for k, v in normalize_date_overrides(cfg.date_overrides or {}).items()
            if k >= cutoff_iso
        }
        pruned[a_iso] = {"role": eff_b["role"], "max_duration_min": int(eff_b["max_duration_min"])}
        pruned[b_iso] = {"role": eff_a["role"], "max_duration_min": int(eff_a["max_duration_min"])}
        cfg.date_overrides = normalize_date_overrides(pruned)
        sched_cal = getattr(cfg, "scheduled_calibration_test", None)
        if isinstance(sched_cal, dict) and sched_cal.get("scheduled_date") in (a_iso, b_iso):
            moved = dict(sched_cal)
            moved["scheduled_date"] = b_iso if sched_cal["scheduled_date"] == a_iso else a_iso
            cfg.scheduled_calibration_test = normalize_scheduled_calibration_test(moved)
        save_settings(cfg.export_persisted())
        out_ov = dict(cfg.date_overrides)
    add_system_log(
        "INFO", "schedule",
        f"Swapped single-week schedule roles: {a_iso} ({eff_b['role']}) <-> {b_iso} ({eff_a['role']})."
    )
    return {"status": "SWAPPED", "date_a": a_iso, "date_b": b_iso, "date_overrides": out_ov}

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
        out_roles = dict(cfg.shoe_roles)
        save_setting_key("shoe_roles", out_roles)
    add_system_log("INFO", "shoes", f"Assigned shoe '{gid}' role -> {role}.")
    return {"status": "PERSISTED", "gear_id": gid, "role": role, "shoe_roles": out_roles}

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

    validated_num: dict = {}
    for num_field in (
        "auto_sync_hour",
        "weather_lat",
        "weather_lon",
        "heat_hr_fallback_threshold_c",
        "max_heat_dampening_pct",
        "heat_hr_fallback_wbgt_c",
        "preferred_run_hour",
        "push_horizon_days",
        "shoe_alert_km",
        "body_weight_kg",
    ):
        val = getattr(req, num_field)
        if num_field in req.model_fields_set and val is not None:
            try:
                coerced = EngineConfig.validate_field(num_field, val)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if num_field == "push_horizon_days" and coerced not in (1, 3, 7):
                raise HTTPException(status_code=400, detail="push_horizon_days must be 1, 3, or 7.")
            validated_num[num_field] = coerced

    with CFG_LOCK:
        if req.intervals_athlete_id is not None:
            cfg.intervals_athlete_id = req.intervals_athlete_id.strip()
        if req.clear_intervals_api_key:
            cfg.intervals_api_key = ""
        elif "intervals_api_key" in req.model_fields_set and req.intervals_api_key is not None:
            cfg.intervals_api_key = req.intervals_api_key.strip()
        if "auto_sync_hour" in validated_num:
            cfg.auto_sync_hour = int(validated_num["auto_sync_hour"])
        if req.training_modality is not None:
            tm_val = req.training_modality.strip().upper()
            if tm_val in ("HYBRID", "HR_ONLY", "PACE_ONLY"):
                cfg.training_modality = tm_val
        if req.weather_enabled is not None:
            cfg.weather_enabled = bool(req.weather_enabled)
        if "weather_lat" in validated_num:
            cfg.weather_lat = float(validated_num["weather_lat"])
        if "weather_lon" in validated_num:
            cfg.weather_lon = float(validated_num["weather_lon"])
        if "heat_hr_fallback_threshold_c" in validated_num:
            cfg.heat_hr_fallback_threshold_c = float(validated_num["heat_hr_fallback_threshold_c"])
        if "max_heat_dampening_pct" in validated_num:
            cfg.max_heat_dampening_pct = round(float(validated_num["max_heat_dampening_pct"]), 1)
        if "heat_hr_fallback_wbgt_c" in validated_num:
            cfg.heat_hr_fallback_wbgt_c = round(float(validated_num["heat_hr_fallback_wbgt_c"]), 1)
        if "preferred_run_hour" in validated_num:
            cfg.preferred_run_hour = int(validated_num["preferred_run_hour"])
        if "push_horizon_days" in validated_num:
            cfg.push_horizon_days = int(validated_num["push_horizon_days"])
        if req.sync_intervals_races is not None:
            cfg.sync_intervals_races = bool(req.sync_intervals_races)
        if req.enable_fueling_cues is not None:
            cfg.enable_fueling_cues = bool(req.enable_fueling_cues)
        if req.enable_shoe_alerts is not None:
            cfg.enable_shoe_alerts = bool(req.enable_shoe_alerts)
        if "shoe_alert_km" in validated_num:
            cfg.shoe_alert_km = round(float(validated_num["shoe_alert_km"]), 1)
        if "body_weight_kg" in validated_num:
            cfg.body_weight_kg = round(float(validated_num["body_weight_kg"]), 1)
            cfg.weight_source = "MANUAL"
        if update_max_weekly_hrs:
            cfg.max_weekly_run_hours = validated_max_weekly_hrs
        if req.enable_weekly_digest_webhook is not None:
            cfg.enable_weekly_digest_webhook = bool(req.enable_weekly_digest_webhook)
        if req.plan_keep_two_days_fixed is not None:
            cfg.plan_keep_two_days_fixed = req.plan_keep_two_days_fixed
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
            "shoe_alert_km": cfg.shoe_alert_km,
            "body_weight_kg": cfg.body_weight_kg,
            "max_weekly_run_hours": cfg.max_weekly_run_hours,
            "enable_weekly_digest_webhook": cfg.enable_weekly_digest_webhook,
            "plan_keep_two_days_fixed": cfg.plan_keep_two_days_fixed,
            "no_race_goal": cfg.no_race_goal,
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
        "backup_status": get_backup_status(database.resolve_db_path()),
    }

@app.post("/api/system/backup-now")
def trigger_rolling_backup_now():
    db_path = database.resolve_db_path()
    if not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail="Database file not found.")
    backup_dir = os.path.join(os.path.dirname(os.path.abspath(db_path)) or ".", "backups")
    try:
        bak_path = create_rolling_backup(backup_dir, keep=4, prefix="runbug-weekly", db_path=db_path)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Backup failed: {exc}")
    fname = os.path.basename(bak_path) if bak_path else None
    if fname:
        add_system_log("INFO", "backup", f"Created manual rolling SQLite backup: {fname}")
    return {"status": "CREATED", "filename": fname, "backup_status": get_backup_status(db_path)}

_ALLOWED_DB_EXTENSIONS = (".db", ".sqlite", ".sqlite3")


def _finalize_db_restore_locked(res: dict, log_verb: str = "Restored") -> dict:
    """Reloads live EngineConfig from restored DB. Caller must hold `_SYNC_PUSH_LOCK`."""
    db_path = database.resolve_db_path()
    # Hold CFG_LOCK across read + reset + apply so concurrent readers never observe half-reset config
    with CFG_LOCK:
        persisted = load_settings(db_path)
        cfg.reset_to_defaults()
        if persisted:
            cfg.apply_persisted(persisted)
        sync_h = cfg.auto_sync_hour
    update_scheduler_hour(sync_h)
    add_system_log(
        "INFO", "backup",
        f"{log_verb} SQLite database from '{res['restored_from']}' (safety snapshot: {res.get('safety_backup') or 'none'})."
    )
    return {"status": "RESTORED", **res, "backup_status": get_backup_status(db_path)}


@app.post("/api/system/restore-backup")
def restore_rolling_backup(req: RestoreBackupRequest):
    if not _SYNC_PUSH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Sync or database operation already in progress. Try again shortly.")
    try:
        db_path = database.resolve_db_path()
        backup_dir = os.path.join(os.path.dirname(os.path.abspath(db_path)) or ".", "backups")
        try:
            res = restore_sqlite_backup(req.filename, backup_dir=backup_dir, db_path=db_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Restore failed: {exc}")
        return _finalize_db_restore_locked(res, log_verb="Restored")
    finally:
        _SYNC_PUSH_LOCK.release()


def _import_db_backup_blocking(tmp_path: str, clean_name: str) -> dict:
    if not _SYNC_PUSH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Sync or database operation already in progress. Try again shortly.")
    try:
        db_path = database.resolve_db_path()
        backup_dir = os.path.join(os.path.dirname(os.path.abspath(db_path)) or ".", "backups")
        res = restore_sqlite_from_path(
            tmp_path,
            backup_dir=backup_dir,
            db_path=db_path,
            source_label=clean_name,
        )
        return _finalize_db_restore_locked(res, log_verb="Imported")
    finally:
        _SYNC_PUSH_LOCK.release()


@app.post("/api/system/import-backup")
async def import_db_backup(file: UploadFile = File(...)):
    clean_name = os.path.basename((file.filename or "").strip().replace("\\", "/")) or "uploaded-backup.db"
    if not clean_name.lower().endswith(_ALLOWED_DB_EXTENSIONS):
        await file.close()
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload a RunBug SQLite backup (.db, .sqlite, or .sqlite3).",
        )
    fd, tmp_path = tempfile.mkstemp(prefix="runbug-import-", suffix=".db")
    os.close(fd)
    try:
        total_bytes = 0
        with open(tmp_path, "wb") as out_fh:
            while True:
                chunk = await file.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_DB_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Database backup exceeds 200 MB limit.")
                out_fh.write(chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Uploaded database file is empty.")
        return await run_in_threadpool(_import_db_backup_blocking, tmp_path, clean_name)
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
        raise HTTPException(status_code=502, detail="Webhook delivery failed.")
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
        raise HTTPException(status_code=502, detail="Webhook delivery failed.")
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
    db_path = database.resolve_db_path()
    if not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail="Database file not found.")
    filename = f"runbug-backup-{date.today().isoformat()}.db"
    fd, tmp_path = tempfile.mkstemp(prefix="runbug-backup-", suffix=".db")
    os.close(fd)
    try:
        create_sqlite_backup(tmp_path, db_path=db_path)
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

def _plan_summary(plan: dict) -> dict:
    """What the plan leads to, for comparing two sets of settings."""
    weeks = plan["forecast"][: plan["forecast_weeks"]]
    outlook = (plan["need"] or {}).get("outlook") or {}
    return {
        "next_7_days_km": round(sum(d["km"] for d in plan["days"][:7] if d["kind"] != "RACE")),
        "peak_week_km": round(outlook["peak_week_km"]) if outlook else max(w["high_km"] for w in weeks),
        "longest_run_km": round(outlook.get("longest_run_km") or max((w["long_km"] or 0.0) for w in weeks)),
    }


@app.post("/api/plan-preview")
def plan_preview(req: PlanPreviewRequest):
    """Compares the saved plan with one built from an unsaved risk level. Saves nothing."""
    saved_cfg = snapshot_config(cfg)
    sanitized, _, metrics, zones, _ = _get_engine_state(saved_cfg)
    if not metrics:
        raise HTTPException(status_code=404, detail="No wellness or activity data loaded.")
    today, races = date.today(), load_races()
    proposed_cfg = snapshot_config(saved_cfg)
    proposed_cfg.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
    prev = previous_plan(today)
    rest_days = planned_rest_days(today)
    out = {}
    for name, c in (("saved", saved_cfg), ("proposed", proposed_cfg)):
        season = build_season(races, today, metrics, c, zones)
        out[name] = _plan_summary(build_daily_plan(
            today, metrics, zones, c, races, season["weeks"],
            previous=prev if name == "saved" else None,
            ran_today=bool(logged_runs(sanitized, today)),
            planned_rest_days=rest_days,
        ))
    return out

@app.post("/api/simulate")
def simulate_today(req: SimulationRequest):
    sim_planned_type = _validate_planned_type_http(req.planned_type)
    cfg_snap = snapshot_config(cfg)
    if req.risk_tolerance is not None:
        cfg_snap.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
    sanitized, _, metrics, zones, _ = _get_engine_state(cfg_snap)
    if not metrics:
        raise HTTPException(status_code=404, detail="No wellness or activity data loaded.")
    today = date.today()
    prescriptions = load_prescriptions()
    adherence = compute_adherence_profile(
        metrics, sanitized, prescriptions, zones, ref_date=today,
        min_compliance_pct=cfg_snap.compliance_min_score_pct,
        max_easy_creep_pct=cfg_snap.compliance_max_easy_creep_pct,
    )
    sim_weather = None
    if req.temp_c is not None and req.dew_point_c is not None:
        sim_weather = {"temp_c": req.temp_c, "dew_point_c": req.dew_point_c, "source": "sandbox"}

    sim_metrics = dict(metrics[-1])
    ctl = req.current_ctl if req.current_ctl is not None else sim_metrics["ctl"]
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
        "ctl": ctl,
        "run_ctl": ctl if req.current_ctl is not None else sim_metrics.get("run_ctl", ctl),
        "state_tag": req.state_tag.upper(),
        "_simulated": True,
    })
    b = assemble_adaptation_bundle(
        today=today,
        sanitized=[a for a in sanitized if a.activity_date < today],  # answers "what would I be told before running?"
        metrics=[*metrics[:-1], sim_metrics],
        zones=zones,
        races=load_races(),
        adherence=adherence,
        cfg_snap=cfg_snap,
        weather_info=sim_weather,
        planned_type=sim_planned_type,
        modality=req.modality,
        prescriptions=prescriptions,
        indoor_treadmill=req.indoor_treadmill,
        phase_override=req.macrocycle_phase,
        race_km_override=req.target_race_distance_km,
        previous_plan=previous_plan(today),
        planned_rest_days=planned_rest_days(today),
    )
    return {"adaptation": b["adaptation"], "schedule_14d": b["schedule"]}

@app.post("/api/calibration")
def update_calibration(req: CalibrationRequest):
    fields = set(req.model_fields_set or ())
    # Validate explicitly provided numeric fields strictly against EngineConfig._BOUNDS (HTTP 400)
    validated: dict = {}
    for k in (
        "tau1_fitness",
        "tau2_fatigue",
        "max_hr_default",
        "lthr_override_bpm",
        "lt1_override_bpm",
        "metabolic_chronic_floor",
        "mechanical_chronic_floor",
        "sleep_downgrade_hours",
    ):
        if k in fields:
            raw_v = getattr(req, k)
            if raw_v is None:
                continue
            try:
                val = EngineConfig.validate_field(k, raw_v)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if k == "lthr_override_bpm" and val > 0 and val < 110:
                raise HTTPException(status_code=400, detail="lthr_override_bpm must be 0 or between 110 and 215.")
            if k == "lt1_override_bpm" and val > 0 and val < 90:
                raise HTTPException(status_code=400, detail="lt1_override_bpm must be 0 or between 90 and 195.")
            validated[k] = val

    if "hr_zone_model" in fields and req.hr_zone_model is not None:
        zm_check = req.hr_zone_model.strip().upper()
        if zm_check not in VALID_HR_ZONE_MODELS:
            raise HTTPException(status_code=400, detail=f"Invalid hr_zone_model '{req.hr_zone_model}'.")
        validated["hr_zone_model"] = zm_check

    # Current engine state is needed to validate a single override against the active opposite threshold
    # and to record the sustained peak a lowered Max HR rejects (computed outside CFG_LOCK, like apply).
    cfg_snap = snapshot_config(cfg)
    needs_state = (not req.reset_zones_to_auto) and (
        (validated.get("lthr_override_bpm") or 0) > 0
        or (validated.get("lt1_override_bpm") or 0) > 0
        or ("max_hr_default" in validated and int(validated["max_hr_default"]) != int(cfg_snap.max_hr_default))
    )
    cur_zones = _get_engine_state(cfg_snap)[3] if needs_state else {}

    with CFG_LOCK:
        eff_tau1 = float(validated["tau1_fitness"]) if "tau1_fitness" in validated else float(cfg.tau1_fitness)
        eff_tau2 = float(validated["tau2_fatigue"]) if "tau2_fatigue" in validated else float(cfg.tau2_fatigue)
        if eff_tau1 < eff_tau2 + 5.0:
            raise HTTPException(
                status_code=400,
                detail=f"tau1_fitness ({eff_tau1}) must be at least 5.0 days greater than tau2_fatigue ({eff_tau2}).",
            )
        eff_sleep_down = float(validated["sleep_downgrade_hours"]) if "sleep_downgrade_hours" in validated else float(cfg.sleep_downgrade_hours)
        if eff_sleep_down < float(cfg.sleep_rest_hours) + 0.5:
            raise HTTPException(
                status_code=400,
                detail=f"sleep_downgrade_hours ({eff_sleep_down}) must be at least 0.5h greater than sleep_rest_hours ({cfg.sleep_rest_hours}).",
            )

        max_hr_changed = "max_hr_default" in validated and int(validated["max_hr_default"]) != int(cfg.max_hr_default)
        new_max_hr = int(validated["max_hr_default"]) if "max_hr_default" in validated else int(cfg.max_hr_default)

        if req.reset_zones_to_auto:
            _reset_zone_baselines_locked()
        else:
            has_lt2 = "lthr_override_bpm" in validated
            has_lt1 = "lt1_override_bpm" in validated
            new_lt2_ov = int(validated["lthr_override_bpm"]) if has_lt2 else int(cfg.lthr_override_bpm or 0)
            new_lt1_ov = int(validated["lt1_override_bpm"]) if has_lt1 else int(cfg.lt1_override_bpm or 0)
            if (has_lt2 and new_lt2_ov > 0) or (has_lt1 and new_lt1_ov > 0):
                # Validate against the effective opposite threshold: override > confirmed > active automatic
                conf_lt1 = int(cfg.confirmed_lt1_bpm or 0)
                conf_lt2 = int(cfg.confirmed_lt2_bpm or 0)
                _validate_lt1_lt2_pair(
                    new_lt1_ov or conf_lt1 or _auto_threshold(cur_zones, "lt1", cfg.lt1_override_bpm, conf_lt1),
                    new_lt2_ov or conf_lt2 or _auto_threshold(cur_zones, "lt2", cfg.lthr_override_bpm, conf_lt2),
                )
            if has_lt2:
                if new_lt2_ov > 0:
                    cfg.lthr_source = "MANUAL"
                    cfg.lthr_override_bpm = new_lt2_ov
                else:
                    cfg.lthr_override_bpm = 0
                    cfg.lthr_source = "CONFIRMED" if int(cfg.confirmed_lt2_bpm or 0) > 0 else "AUTO"
            if has_lt1:
                cfg.lt1_override_bpm = new_lt1_ov
                if new_lt1_ov > 0:
                    cfg.lt1_source = "MANUAL"
                else:
                    cfg.lt1_source = "CONFIRMED" if int(cfg.confirmed_lt1_bpm or 0) > 0 else "AUTO"

        cfg.tau1_fitness = eff_tau1
        cfg.tau2_fatigue = eff_tau2
        if "max_hr_default" in validated:
            cfg.max_hr_default = new_max_hr
            if max_hr_changed:
                cfg.max_hr_source = "MANUAL"
        # An explicit Lab Calibration Max HR edit replaces the confirmed Max HR so lowering a bad optical
        # Max HR immediately updates active zones (confirmed Max HR otherwise wins via max(confirmed, default)).
        # The sustained peak above the new value is remembered as rejected so it cannot re-propose.
        if max_hr_changed and (int(cfg.confirmed_lt1_bpm or 0) > 0 or int(cfg.confirmed_lt2_bpm or 0) > 0):
            cfg.confirmed_max_hr_bpm = new_max_hr
            rejected_peak = int(cur_zones.get("sustained_max_hr_bpm") or 0)
            if rejected_peak > new_max_hr:
                cfg.rejected_max_hr_bpm = max(int(cfg.rejected_max_hr_bpm or 0), rejected_peak)
        if "hr_zone_model" in validated:
            cfg.hr_zone_model = validated["hr_zone_model"]
        if "metabolic_chronic_floor" in validated:
            cfg.metabolic_chronic_floor = float(validated["metabolic_chronic_floor"])
        if "mechanical_chronic_floor" in validated:
            cfg.mechanical_chronic_floor = float(validated["mechanical_chronic_floor"])
        cfg.sleep_downgrade_hours = eff_sleep_down
        if "risk_tolerance" in fields and req.risk_tolerance is not None:
            cfg.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
        if "auto_schedule_assessments" in fields and req.auto_schedule_assessments is not None:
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
            "sleep_downgrade_hours": cfg.sleep_downgrade_hours,
            "risk_tolerance": cfg.risk_tolerance,
            "auto_schedule_assessments": cfg.auto_schedule_assessments,
        }
    add_system_log(
        "INFO", "calibration",
        f"Saved calibration (tau1={cal_out['tau1_fitness']}, tau2={cal_out['tau2_fatigue']}, LTHR={cal_out['lthr_override_bpm'] or 'AUTO'}, model={cal_out['hr_zone_model']}, floors={cal_out['metabolic_chronic_floor']}/{cal_out['mechanical_chronic_floor']}, risk_tolerance={cal_out['risk_tolerance']})."
    )
    return {"status": "PERSISTED", "calibration": cal_out}

@app.post("/api/thresholds")
def apply_thresholds(req: ThresholdsRequest):
    with CFG_LOCK:
        if req.risk_tolerance is not None:
            cfg.risk_tolerance = normalize_risk_tolerance(req.risk_tolerance)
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
    add_system_log("INFO", "backtester", f"Applied backtester risk tolerance ({out_th['risk_tolerance']}).")
    return {"status": "PERSISTED", "thresholds": out_th}

@app.post("/api/log-rpe")
def post_log_rpe(req: RpeLogRequest):
    clean_notes = (req.niggle_notes or "").replace("[", "").replace("]", "")
    res = log_post_run_feedback(
        target_date=req.day,
        rpe=req.rpe,
        expected_rpe=req.expected_rpe,
        failed_workout=req.failed_workout,
        injury_flag=req.injury_flag,
        niggle_notes=clean_notes,
    )
    add_system_log("INFO", "rpe", f"Logged post-run RPE {req.rpe}/{req.expected_rpe} for {req.day.isoformat()}.")
    return {"status": "LOGGED", **res}

def _goal_time(minutes: Optional[float]) -> Optional[float]:
    if not minutes:
        return None
    if not math.isfinite(minutes) or not 10.0 <= minutes <= 2880.0:
        raise HTTPException(status_code=400, detail="Goal time must be between 10 minutes and 48 hours.")
    return round(float(minutes), 2)


@app.post("/api/daily-plan/missed-day")
def explain_missed_day(req: MissedDayRequest):
    """Records why a planned run was missed. Illness and injury also set the day's state tag."""
    reason = req.reason.strip().upper()
    if reason not in ("ILLNESS", "INJURY", "REST", "BUSY", "SKIPPED"):
        raise HTTPException(status_code=400, detail="Reason must be ILLNESS, INJURY, REST, BUSY or SKIPPED.")
    if not save_missed_reason(req.day, reason):
        raise HTTPException(status_code=404, detail="No plan is stored for that day.")
    if reason in MEDICAL_BREAK_TAGS:
        set_state_tag_atomic(req.day, reason, "Missed run")
    return {"status": "UPDATED", "day": req.day.isoformat(), "reason": reason}


def _validate_target_peak_km(val: Optional[float]) -> Optional[float]:
    if val is None:
        return None
    if not math.isfinite(val) or val < 0:
        raise HTTPException(status_code=400, detail="Target peak volume must be non-negative.")
    return round(max(20.0, min(160.0, float(val))), 1) if val > 0 else None


def _clamp_elevation_m(raw: Optional[float], fallback: float = 0.0) -> float:
    val = float(raw if raw is not None else fallback)
    if not math.isfinite(val):
        raise HTTPException(status_code=400, detail="Elevation must be a finite number.")
    return round(max(0.0, min(20000.0, val)), 1)


def _validate_race_request(req: RaceCreateRequest) -> dict:
    clean_name = req.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Race name cannot be empty.")
    if not math.isfinite(req.distance_km) or req.distance_km <= 0 or req.distance_km > 500:
        raise HTTPException(status_code=400, detail="Race distance must be between 0.1 and 500 km.")
    prio = req.priority.strip().upper()
    if prio not in ("A", "B", "C"):
        raise HTTPException(status_code=400, detail="Race priority must be A, B, or C.")
    terr = (req.terrain or "ROAD").strip().upper()
    if terr not in ("ROAD", "TRAIL"):
        terr = "ROAD"
    elev = _clamp_elevation_m(req.elevation_gain_m, 0.0)
    elev_loss = _clamp_elevation_m(req.elevation_loss_m, elev) if req.elevation_loss_m is not None else elev
    return {
        "name": clean_name,
        "race_date": req.race_date,
        "distance_km": round(float(req.distance_km), 2),
        "priority": prio,
        "elevation_gain_m": elev,
        "elevation_loss_m": elev_loss,
        "terrain": terr,
        "target_peak_km": _validate_target_peak_km(req.target_peak_km),
        "is_qualifier": bool(req.is_qualifier),
    }


@app.get("/api/race-need")
def preview_race_need(distance_km: float, ambition: Optional[str] = None, goal_time_min: Optional[float] = None,
                      target_peak_km: Optional[float] = None):
    """Peak week and longest run for a race, for the race form."""
    if not 0 < distance_km <= 500:
        raise HTTPException(status_code=400, detail="Race distance must be between 0.1 and 500 km.")
    peak = _validate_target_peak_km(target_peak_km)
    race = RaceGoal(race_id="preview", name="", race_date=date.today(), distance_km=distance_km,
                    ambition=normalize_ambition(ambition), goal_time_min=_goal_time(goal_time_min),
                    target_peak_km=peak)
    return {**asdict(race_need(race)), "goal_time_used": goal_table(distance_km) is not None}


@app.post("/api/races")
def add_race(req: RaceCreateRequest):
    fields = _validate_race_request(req)
    race = RaceGoal(
        race_id=f"r_{uuid.uuid4().hex[:6]}",
        ambition=normalize_ambition(req.ambition),
        goal_time_min=_goal_time(req.goal_time_min),
        **fields,
    )
    save_races([race])
    add_system_log("INFO", "races", f"Added {race.priority}-Race: {race.name} ({race.race_date.isoformat()}, {race.distance_km} km).")
    return {"status": "CREATED", "race": race.model_dump()}

@app.put("/api/races/{race_id}")
def update_race(race_id: str, req: RaceCreateRequest):
    existing = get_race(race_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Race ID '{race_id}' not found.")
    fields = _validate_race_request(req)
    if race_id.startswith("icu_race_"):
        changed_upstream: list[str] = []
        if fields["name"] != existing.name:
            changed_upstream.append("name")
        if fields["race_date"] != existing.race_date:
            changed_upstream.append("race_date")
        if abs(fields["distance_km"] - round(float(existing.distance_km), 2)) > 1e-6:
            changed_upstream.append("distance_km")
        if fields["priority"] != (existing.priority or "A").strip().upper():
            changed_upstream.append("priority")
        if changed_upstream:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Race '{existing.name}' is synced from Intervals.icu. Edit {', '.join(changed_upstream)} "
                    "in Intervals.icu (local edits are limited to course profile and training goals: "
                    "elevation, terrain, target_peak_km, ambition, goal_time_min, and is_qualifier)."
                ),
            )
    updated = RaceGoal(
        race_id=race_id,
        target_pace_sec_km=existing.target_pace_sec_km,
        # Left alone when the form does not send them.
        ambition=normalize_ambition(req.ambition) if req.ambition is not None else existing.ambition,
        goal_time_min=_goal_time(req.goal_time_min) if "goal_time_min" in req.model_fields_set else existing.goal_time_min,
        **fields,
    )
    save_races([updated])
    add_system_log("INFO", "races", f"Updated {updated.priority}-Race: {updated.name} ({updated.race_date.isoformat()}, {updated.distance_km} km).")
    return {"status": "UPDATED", "race": updated.model_dump()}

@app.delete("/api/races/{race_id}")
def remove_race(race_id: str):
    delete_race(race_id)
    add_system_log("INFO", "races", f"Deleted race ID {race_id}.")
    return {"status": "DELETED", "race_id": race_id}

def _parse_and_save_race_gpx(race_id: str, race_name: str, content: str, filename: str) -> dict:
    course = parse_gpx_course(content, filename=filename)
    save_race_course(race_id, course)
    add_system_log(
        "INFO", "races",
        f"Uploaded GPX '{course['filename']}' for {race_name} ({course['distance_km']} km, +{course['elevation_gain_m']}m / -{course['elevation_loss_m']}m)."
    )
    return {
        "status": "UPLOADED",
        "race_id": race_id,
        "course": course,
        "suggested_elevation_gain_m": course["elevation_gain_m"],
        "suggested_elevation_loss_m": course["elevation_loss_m"],
    }


@app.post("/api/races/{race_id}/gpx")
async def upload_race_gpx(race_id: str, file: UploadFile = File(...)):
    race = get_race(race_id)
    if race is None:
        await file.close()
        raise HTTPException(status_code=404, detail=f"Race ID '{race_id}' not found.")
    try:
        raw_bytes = await _read_upload_bytes_capped(file, MAX_GPX_UPLOAD_BYTES, "GPX file")
        content = raw_bytes.decode("utf-8-sig", errors="replace")
        return await run_in_threadpool(
            _parse_and_save_race_gpx, race_id, race.name, content, file.filename or "course.gpx"
        )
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
    _, _, metrics, _, _ = _get_engine_state(cfg_snap)
    return run_backtest(metrics, req, cfg=cfg_snap)

@app.post("/api/gaps/dismiss")
def dismiss_data_gaps(req: GapDismissRequest):
    tag = (req.state_tag or "NO_DATA").strip().upper()
    if tag not in VALID_STATE_TAGS:
        raise HTTPException(status_code=400, detail=f"Invalid state_tag '{tag}'.")

    _, wellness, _, _, gaps = _get_engine_state()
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
    add_system_log("INFO", "coaching", f"Applied one-shot Quality Load Adjustment (-{normalized['pct_reduction']}% TSS) from {normalized['source_date']}.")
    return {"status": "APPLIED", "modifier": normalized}


@app.delete("/api/quality-tss-modifier")
def clear_quality_tss_modifier():
    with CFG_LOCK:
        cfg.next_quality_tss_modifier = None
        save_settings(cfg.export_persisted())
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


def _import_patch_csv_blocking(content: str) -> dict:
    if not _SYNC_PUSH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Sync or database operation already in progress. Try again shortly.")
    try:
        patched = parse_gap_patch_csv(content)
        if not patched:
            raise HTTPException(status_code=400, detail="No valid wellness rows found. Check CSV headers (date,hrv_rmssd,rhr,sleep_hours,state_tag).")
        count = save_wellness(patched)
        add_system_log("INFO", "csv-import", f"Patched {count} wellness rows from CSV.")
        return {"status": "PATCHED", "rows_updated": count}
    finally:
        _SYNC_PUSH_LOCK.release()


def _import_activities_csv_blocking(content: str) -> dict:
    if not _SYNC_PUSH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Sync or database operation already in progress. Try again shortly.")
    try:
        parsed = parse_activities_csv(content)
        if not parsed:
            raise HTTPException(status_code=400, detail="No valid activity rows found. Check CSV headers.")
        db_path = database.resolve_db_path()
        needs_wx = filter_activities_needing_weather(parsed, db_path=db_path)
        if needs_wx:
            maybe_backfill_activities_weather(needs_wx, snapshot_config(cfg))
        count = save_activities(parsed)
        add_system_log("INFO", "csv-import", f"Imported {count} activities from CSV.")
        return {"status": "IMPORTED", "activities_saved": count}
    finally:
        _SYNC_PUSH_LOCK.release()


@app.post("/api/patch-csv")
async def upload_patch_csv(file: UploadFile = File(...)):
    try:
        raw_bytes = await _read_upload_bytes_capped(file, MAX_CSV_UPLOAD_BYTES, "CSV file")
        content = raw_bytes.decode("utf-8-sig")
        return await run_in_threadpool(_import_patch_csv_blocking, content)
    except HTTPException:
        raise
    except Exception as exc:
        add_system_log("ERROR", "csv-import", f"Wellness CSV import failed: {exc}")
        raise HTTPException(status_code=400, detail=f"Invalid wellness CSV: {exc}")

@app.post("/api/import-activities-csv")
async def upload_activities_csv(file: UploadFile = File(...)):
    try:
        raw_bytes = await _read_upload_bytes_capped(file, MAX_CSV_UPLOAD_BYTES, "CSV file")
        content = raw_bytes.decode("utf-8-sig")
        return await run_in_threadpool(_import_activities_csv_blocking, content)
    except HTTPException:
        raise
    except Exception as exc:
        add_system_log("ERROR", "csv-import", f"Activities CSV import failed: {exc}")
        raise HTTPException(status_code=400, detail=f"Invalid activities CSV: {exc}")

@app.post("/api/intervals/test")
def test_intervals_connection(req: IntervalsSyncRequest):
    cfg_snap = snapshot_config(cfg)
    aid = (req.athlete_id or cfg_snap.intervals_athlete_id or "0").strip() or "0"
    key = (req.api_key or cfg_snap.intervals_api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Provide an Intervals.icu API Key or save one in Settings & Logs first.")
    try:
        client = IntervalsClient(aid, key)
        info = client.test_connection()
        add_system_log("INFO", "intervals", f"Connection test OK: {info['name']} (ID: {info['athlete_id']}).")
        return info
    except IntervalsAPIError as exc:
        add_system_log("ERROR", "intervals", f"Connection test failed: {exc}")
        raise _intervals_http_exception(exc)
    except Exception as exc:
        add_system_log("ERROR", "intervals", f"Connection test error: {exc}")
        raise HTTPException(status_code=500, detail=f"Connection test error: {exc}")

@app.post("/api/intervals/sync")
def sync_from_intervals(req: IntervalsSyncRequest):
    if req.replace_existing and int(req.lookback_days) < 365:
        raise HTTPException(
            status_code=400,
            detail="replace_existing requires lookback_days >= 365 to prevent accidental loss of older history.",
        )
    cfg_snap = snapshot_config(cfg)
    aid = (req.athlete_id or cfg_snap.intervals_athlete_id or "0").strip() or "0"
    key = (req.api_key or cfg_snap.intervals_api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Provide an Intervals.icu API Key or save one in Settings & Logs.")
    if not _SYNC_PUSH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Sync or database operation already in progress. Try again shortly.")
    try:
        client = IntervalsClient(aid, key)
        newest = date.today()
        oldest = newest - timedelta(days=req.lookback_days)
        acts, well = client.fetch_multi_year(oldest, newest)
        failed_chunks = list(getattr(client, "last_failed_chunks", None) or [])
        if failed_chunks:
            add_system_log(
                "WARN",
                "intervals",
                f"Sync succeeded with {len(failed_chunks)} failed chunk(s): "
                + "; ".join(f"{c.get('kind')} {c.get('window')}" for c in failed_chunks[:3]),
            )
        # Seasonal (181-365d) runs need shade WBGT for the SEASONAL_365D LT1 drift gate
        wx_lookback = max(180, min(365, int(req.lookback_days)))
        db_path = database.resolve_db_path()
        wx_targets = acts if req.replace_existing else filter_activities_needing_weather(acts, db_path=db_path)
        if wx_targets:
            maybe_backfill_activities_weather(wx_targets, cfg_snap, lookback_days=wx_lookback)
        if req.replace_existing and (acts or well):
            backup_dir = os.path.join(os.path.dirname(os.path.abspath(db_path)) or ".", "backups")
            bak_path = create_rolling_backup(backup_dir, keep=4, prefix="pre-wipe", db_path=db_path)
            if bak_path:
                add_system_log("INFO", "backup", f"Created pre-wipe SQLite backup: {os.path.basename(bak_path)}")
            n_a, n_w = replace_all_training_data(acts, well, clear_seed_races=True)
        else:
            n_a = save_activities(acts) if acts else 0
            n_w = save_wellness(well) if well else 0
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
                n_hc = save_hr_curve_points(hc_pts, db_path=db_path)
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
                db_path=db_path,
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
        if cfg_snap.sync_intervals_races:
            try:
                race_end = newest + timedelta(days=365)
                icu_races = client.fetch_race_events(newest, race_end)
                if icu_races:
                    save_synced_races(icu_races)
                    n_races = len(icu_races)
                prune_missing_icu_races(newest, race_end, {r.race_id for r in icu_races})
            except Exception as exc:
                add_system_log("WARN", "intervals", f"Race event sync skipped (existing races kept): {exc}")
        hr_synced_note = ""
        try:
            hr_prof = client.fetch_athlete_hr_profile()
            with CFG_LOCK:
                settings_changed = False
                # Intervals.icu Max HR only seeds onboarding; confirmed or manually-set Max HR is RunBug-owned
                if (
                    hr_prof.get("max_hr")
                    and int(cfg.confirmed_max_hr_bpm or 0) == 0
                    and str(getattr(cfg, "max_hr_source", "AUTO") or "AUTO").upper() != "MANUAL"
                ):
                    cfg.max_hr_default = int(hr_prof["max_hr"])
                    cfg.max_hr_source = "INTERVALS_ICU"
                    settings_changed = True
                if hr_prof.get("resting_hr"):
                    cfg.resting_hr_default = int(hr_prof["resting_hr"])
                    settings_changed = True
                if (
                    hr_prof.get("weight_kg")
                    and str(getattr(cfg, "weight_source", "AUTO") or "AUTO").upper() != "MANUAL"
                ):
                    cfg.body_weight_kg = round(max(40.0, min(130.0, float(hr_prof["weight_kg"]))), 1)
                    cfg.weight_source = "INTERVALS_ICU"
                    settings_changed = True
                # Clear completed/expired opt-in calibration test schedule if date passed or test synced
                if should_clear_scheduled_calibration_test(getattr(cfg, "scheduled_calibration_test", None), acts, newest):
                    cfg.scheduled_calibration_test = None
                    settings_changed = True
                if settings_changed:
                    save_settings(cfg.export_persisted())
                    hr_synced_note = f" | Profile synced (MaxHR={cfg.max_hr_default}, RHR={cfg.resting_hr_default}, Wt={cfg.body_weight_kg}kg; RunBug owns LTHR)"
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
            "synced_max_hr": snapshot_config(cfg).max_hr_default,
        }
    except IntervalsAPIError as exc:
        add_system_log("ERROR", "intervals", f"Sync failed: {exc}")
        raise _intervals_http_exception(exc)
    except Exception as exc:
        add_system_log("ERROR", "intervals", f"Unexpected sync error: {exc}")
        raise HTTPException(status_code=500, detail=f"Unexpected sync error: {exc}")
    finally:
        _SYNC_PUSH_LOCK.release()

@app.post("/api/intervals/focus-sync")
def focus_sync_from_intervals(lookback_days: int = 3):
    try:
        return run_focus_delta_sync(cfg, lookback_days=lookback_days, min_interval_sec=300)
    except IntervalsAPIError as exc:
        add_system_log("WARN", "focus-sync", f"Auto focus sync skipped: {exc}")
        raise _intervals_http_exception(exc)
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
    today, zones, adaptation = b["today"], b["zones"], b["adaptation"]
    already_done = adaptation.get("status") == "COMPLETED_TODAY"
    if not already_done:
        save_prescriptions([build_prescription_record(adaptation, zones)])
    try:
        with _SYNC_PUSH_LOCK:
            client = IntervalsClient(cfg_snap.intervals_athlete_id or "0", cfg_snap.intervals_api_key)
            push_days = int(cfg_snap.push_horizon_days) if int(cfg_snap.push_horizon_days) in (1, 3, 7) else 1
            if push_days > 1:
                items = workouts_to_push(b, push_days)
                resp = client.push_schedule_horizon(items, run_hour=cfg_snap.preferred_run_hour)
                failed_days = list(resp.get("failed_days") or []) if isinstance(resp, dict) else []
                if failed_days:
                    add_system_log(
                        "WARN",
                        "intervals",
                        f"Horizon push had {len(failed_days)} failed day(s): "
                        + ", ".join(str(fd.get("date")) for fd in failed_days),
                    )
                action_lbl = f"SYNCED_{len(items)}D_UPCOMING" if already_done else f"SYNCED_{push_days}D"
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
        raise _intervals_http_exception(exc)
    add_system_log("INFO", "intervals", f"{action_lbl}: '{adaptation['workout']['title']}' ({adaptation['adapted_type']}) to Intervals.icu calendar.")
    return {"status": "PUSHED", "action": action_lbl, "event": resp, "workout": adaptation["workout"]}


@app.post("/api/zones/apply-proposal")
def apply_zone_proposal(req: Optional[ZoneProposalApplyRequest] = None):
    payload = req or ZoneProposalApplyRequest()
    _, _, _, cur_zones, _ = _get_engine_state()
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
            cfg.confirmed_max_hr_bpm = max(120, min(225, max_val))
        elif int(cfg.confirmed_max_hr_bpm or 0) == 0:
            # First confirmation: freeze the Max HR the active zones already use
            frozen = int(cur_zones.get("max_hr_used") or cfg.max_hr_default)
            cfg.confirmed_max_hr_bpm = max(120, min(225, frozen))
        cfg.confirmed_zones_updated_at = date.today().isoformat()
        if lt1_ov == 0:
            cfg.lt1_source = "CONFIRMED"
        if lt2_ov == 0:
            cfg.lthr_source = "CONFIRMED"
        cfg.dismissed_zone_proposal = None
        save_settings(cfg.export_persisted())
        aid = cfg.intervals_athlete_id or "0"
        api_key = cfg.intervals_api_key or ""

    _, _, _, updated_zones, _ = _get_engine_state(snapshot_config(cfg))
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
    _, _, _, cur_zones, _ = _get_engine_state()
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
    add_system_log("INFO", "zones", f"Dismissed proposed zone update (LT1={lt1_v}, LT2={lt2_v}) for 14 days.")
    return {"status": "DISMISSED", "dismissed_zone_proposal": norm}


@app.post("/api/zones/sync-intervals")
def sync_zones_to_intervals():
    cfg_snap = snapshot_config(cfg)
    if not cfg_snap.intervals_api_key:
        raise HTTPException(status_code=400, detail="Configure your Intervals.icu API Key in Settings & Logs first.")
    _, _, _, cur_zones, _ = _get_engine_state(cfg_snap)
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
        raise _intervals_http_exception(exc)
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
    add_system_log("INFO", "zones", f"Deleted HR test anchor '{tid}'.")
    return {"status": "DELETED", "test_id": tid, "hr_test_anchors": after}


@app.post("/api/zones/calibration-test/schedule")
def schedule_calibration_test(req: CalibrationTestScheduleRequest):
    t_type = (req.test_type or "").strip().upper()
    if t_type not in VALID_CALIBRATION_TEST_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid calibration test_type '{t_type}'.")
    if req.scheduled_date < date.today():
        raise HTTPException(status_code=400, detail="Scheduled calibration test date cannot be in the past.")
    for r in load_races():
        if r.priority in ("A", "B") and 0 <= (r.race_date - req.scheduled_date).days <= 14:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot schedule calibration test within 14 days before {r.priority}-race '{r.name}' ({r.race_date.isoformat()}).",
            )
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
    return {"status": "UPDATED"}

class AuthLoginRequest(BaseModel):
    password: Optional[str] = None
    token: Optional[str] = None


def _render_login_html(error_msg: str = "") -> str:
    login_path = os.path.join(FRONTEND_DIR, "login.html")
    with open(login_path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    inst = get_instance_name()
    inst_label = html_lib.escape(inst.upper()) if inst else "PRIVATE ENGINE"
    username_hint = html_lib.escape(inst.lower().replace(" ", "-")) if inst else "runbug"
    err_html = (
        f'<div class="login-error" role="alert">{html_lib.escape(error_msg)}</div>'
        if error_msg
        else ""
    )
    return (
        raw.replace("__INSTANCE_LABEL__", inst_label)
        .replace("__USERNAME_HINT__", username_hint)
        .replace("__ERROR_HTML__", err_html)
    )


@app.get("/api/auth/status")
def auth_status(request: Request):
    return JSONResponse(
        {
            "auth_enabled": is_auth_enabled(),
            "authenticated": is_request_authenticated(request),
            "instance_name": get_instance_name(),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/login")
def api_auth_login(payload: AuthLoginRequest, request: Request):
    expected = get_auth_token()
    if not expected:
        return JSONResponse({"authenticated": True, "auth_enabled": False}, headers={"Cache-Control": "no-store"})
    ip = client_ip_for_rate_limit(request)
    allowed, retry_after = check_login_rate_limit(ip)
    if not allowed:
        return JSONResponse(
            {"detail": f"Too many sign-in attempts. Try again in {retry_after}s."},
            status_code=429,
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )
    supplied = payload.password if payload.password is not None else (payload.token or "")
    if not verify_password(supplied, expected):
        record_login_failure(ip)
        return JSONResponse(
            {"detail": "Invalid access passphrase."},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    clear_login_failures(ip)
    resp = JSONResponse({"authenticated": True, "auth_enabled": True}, headers={"Cache-Control": "no-store"})
    set_session_cookie(resp, expected, secure=(effective_request_scheme(request) == "https"))
    return resp


@app.post("/api/auth/logout")
def api_auth_logout(request: Request):
    resp = JSONResponse({"authenticated": False}, headers={"Cache-Control": "no-store"})
    clear_auth_cookies(resp, secure=(effective_request_scheme(request) == "https"))
    return resp


class _RevalidatingStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if not path.startswith("vendor/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp


FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", _RevalidatingStaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/login")
    def serve_login(request: Request):
        if not is_auth_enabled() or is_request_authenticated(request):
            return RedirectResponse("/", status_code=302, headers={"Cache-Control": "no-store"})
        return HTMLResponse(_render_login_html(), headers={"Cache-Control": "no-store"})

    @app.post("/login")
    def submit_login(request: Request, password: str = Form(default=""), token: str = Form(default="")):
        expected = get_auth_token()
        if not expected:
            return RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store"})
        ip = client_ip_for_rate_limit(request)
        allowed, retry_after = check_login_rate_limit(ip)
        if not allowed:
            return HTMLResponse(
                _render_login_html(f"Too many sign-in attempts. Please wait {retry_after} seconds and try again."),
                status_code=429,
                headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
            )
        supplied = password or token
        if not verify_password(supplied, expected):
            record_login_failure(ip)
            return HTMLResponse(
                _render_login_html("Incorrect passphrase. Please try again."),
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )
        clear_login_failures(ip)
        resp = RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store"})
        set_session_cookie(resp, expected, secure=(effective_request_scheme(request) == "https"))
        return resp

    @app.post("/logout")
    def submit_logout(request: Request):
        target = "/login" if is_auth_enabled() else "/"
        resp = RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})
        clear_auth_cookies(resp, secure=(effective_request_scheme(request) == "https"))
        return resp

    @app.get("/")
    def serve_index(request: Request):
        if is_auth_enabled() and not is_request_authenticated(request):
            return RedirectResponse("/login", status_code=302, headers={"Cache-Control": "no-store"})
        cc = "no-cache, no-store" if is_auth_enabled() else "no-cache"
        return FileResponse(os.path.join(FRONTEND_DIR, "index.html"), headers={"Cache-Control": cc})

    @app.get("/manifest.json")
    def serve_manifest():
        return FileResponse(os.path.join(FRONTEND_DIR, "manifest.json"), media_type="application/manifest+json")

    @app.get("/sw.js")
    def serve_sw():
        return FileResponse(
            os.path.join(FRONTEND_DIR, "sw.js"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
