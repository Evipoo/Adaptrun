"""Shared engine-state cache and today-adaptation bundle builder used by both `main.py` and `scheduler.py`."""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from datetime import date, timedelta
from typing import Dict, Optional, Tuple

from . import database
from .config import EngineConfig, engine_cfg_hash
from .database import (
    STREAM_RETENTION_DAYS,
    get_engine_version,
    load_activities,
    load_activity_streams,
    load_hr_curve_points,
    load_pace_curve_points,
    load_prescriptions,
    load_races,
    load_wellness,
)
from .hr_zones import (
    apply_local_stream_time_in_zones,
    enrich_activities_with_stream_pahr,
    presanitize_activity_streams,
)
from .models import WellnessDay
from .physiology import (
    compute_adherence_profile,
    compute_daily_metrics,
    estimate_lthr_and_zones,
    estimate_threshold_pace_prefit,
)
from .plan_history import planned_rest_days, previous_plan, remember_plan
from .sanitizer import detect_data_gaps, sanitize_activity
from .schedule import assemble_adaptation_bundle
from .season import MAX_WEEKS
from .weather import fetch_weather_for_config

CACHE_MAX_ENTRIES = 4

_STATE_CACHE_LOCK = threading.RLock()
_STATE_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()
_KEY_LOCKS: Dict[tuple, threading.Lock] = {}


def make_cache_key(cfg_snap: EngineConfig, today: date, db_path: Optional[str] = None) -> tuple:
    resolved = os.path.abspath(database.resolve_db_path(db_path))
    return (resolved, get_engine_version(), today.isoformat(), engine_cfg_hash(cfg_snap))


def invalidate_state_cache() -> None:
    with _STATE_CACHE_LOCK:
        _STATE_CACHE.clear()


def _get_or_create_key_lock(cache_key: tuple) -> threading.Lock:
    with _STATE_CACHE_LOCK:
        lock = _KEY_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[cache_key] = lock
        return lock


def _compute_engine_entry(cfg_snap: EngineConfig, today: date, db_path: str) -> dict:
    raw_acts = load_activities(db_path)
    wellness = load_wellness(db_path)
    prescriptions = load_prescriptions(db_path)
    races = load_races(db_path)
    pace_curves = load_pace_curve_points(db_path)
    hr_curves = load_hr_curve_points(db_path=db_path)
    act_streams = load_activity_streams(
        cutoff_date=today - timedelta(days=STREAM_RETENTION_DAYS),
        db_path=db_path,
    )
    # Pre-fit CS pace from raw activities (no stream dependency), then sanitize each cached stream
    # exactly once with CS/GAP-aware cadence-lock scrubbing and reuse it for Pa:Hr, zones, and TIZ.
    prefit_pace = estimate_threshold_pace_prefit(raw_acts, cfg_snap, pace_curve_points=pace_curves)
    act_streams = presanitize_activity_streams(act_streams, threshold_pace_sec_km=prefit_pace)
    enriched_acts = enrich_activities_with_stream_pahr(raw_acts, act_streams)
    sanitized = [sanitize_activity(a, cfg_snap, threshold_pace_sec_km=prefit_pace) for a in enriched_acts]
    zones = estimate_lthr_and_zones(
        sanitized,
        wellness,
        cfg_snap,
        pace_curve_points=pace_curves,
        hr_curve_points=hr_curves,
        activity_streams=act_streams,
        prescriptions=prescriptions,
        reference_date=today,
    )
    apply_local_stream_time_in_zones(sanitized, act_streams, zones)
    metrics = compute_daily_metrics(
        wellness,
        sanitized,
        cfg_snap,
        prescriptions=prescriptions,
        zones_info=zones,
        extend_to_today=True,
        races=races,
        today_ref=today,
    )
    has_real_metrics = bool(metrics)
    if not metrics:
        # Cold start on an empty DB: synthesize a single in-memory baseline row for today so
        # /api/dashboard and /api/calendar render cleanly instead of returning HTTP 404.
        metrics = compute_daily_metrics(
            [WellnessDay(day=today, state_tag="NORMAL")],
            sanitized,
            cfg_snap,
            prescriptions=prescriptions,
            zones_info=zones,
            extend_to_today=True,
            races=races,
            today_ref=today,
        )
    gaps = detect_data_gaps(wellness, sanitized)
    return {
        "sanitized": sanitized,
        "wellness": wellness,
        "metrics": metrics,
        "has_real_metrics": has_real_metrics,
        "zones": zones,
        "gaps": gaps,
        "races": races,
        "prescriptions": prescriptions,
    }


def _get_engine_entry(
    cfg_snap: EngineConfig,
    today: Optional[date] = None,
    db_path: Optional[str] = None,
) -> Tuple[date, str, dict]:
    ref_day = today or date.today()
    resolved_db = database.resolve_db_path(db_path)
    cache_key = make_cache_key(cfg_snap, ref_day, resolved_db)
    with _STATE_CACHE_LOCK:
        cached = _STATE_CACHE.get(cache_key)
        if cached is not None:
            _STATE_CACHE.move_to_end(cache_key)
            return ref_day, resolved_db, cached

    # Single-flight per-key lock: concurrent requests for the same uncached key compute once,
    # while distinct keys never block each other.
    key_lock = _get_or_create_key_lock(cache_key)
    with key_lock:
        with _STATE_CACHE_LOCK:
            cached = _STATE_CACHE.get(cache_key)
            if cached is not None:
                _STATE_CACHE.move_to_end(cache_key)
                return ref_day, resolved_db, cached
        entry = _compute_engine_entry(cfg_snap, ref_day, resolved_db)
        with _STATE_CACHE_LOCK:
            _STATE_CACHE[cache_key] = entry
            _STATE_CACHE.move_to_end(cache_key)
            while len(_STATE_CACHE) > CACHE_MAX_ENTRIES:
                evicted_key, _ = _STATE_CACHE.popitem(last=False)
                evicted_lock = _KEY_LOCKS.get(evicted_key)
                if evicted_lock is not None and not evicted_lock.locked():
                    _KEY_LOCKS.pop(evicted_key, None)
            if len(_KEY_LOCKS) > CACHE_MAX_ENTRIES * 4:
                for k in list(_KEY_LOCKS.keys()):
                    if k not in _STATE_CACHE and not _KEY_LOCKS[k].locked():
                        _KEY_LOCKS.pop(k, None)
        return ref_day, resolved_db, entry


def get_engine_state(
    cfg_snap: EngineConfig,
    today: Optional[date] = None,
    db_path: Optional[str] = None,
) -> Tuple[list, list, list, dict, list]:
    """Returns cached 5-tuple `(sanitized, wellness, metrics, zones, gaps)`."""
    _, _, entry = _get_engine_entry(cfg_snap, today=today, db_path=db_path)
    return (entry["sanitized"], entry["wellness"], entry["metrics"], entry["zones"], entry["gaps"])


def build_engine_inputs(
    cfg_snap: EngineConfig,
    today: Optional[date] = None,
    db_path: Optional[str] = None,
    allow_cold_start_row: bool = True,
) -> dict:
    """Builds the shared engine inputs (without duplicate `load_races` / `load_prescriptions` reads)."""
    ref_day, resolved_db, entry = _get_engine_entry(cfg_snap, today=today, db_path=db_path)
    today_iso = ref_day.isoformat()
    raw_metrics = entry["metrics"] if (allow_cold_start_row or entry["has_real_metrics"]) else []
    metrics_upto_today = [m for m in raw_metrics if m["date"] <= today_iso] or raw_metrics
    adherence = (
        compute_adherence_profile(
            metrics_upto_today,
            entry["sanitized"],
            entry["prescriptions"],
            entry["zones"],
            ref_date=ref_day,
            min_compliance_pct=cfg_snap.compliance_min_score_pct,
            max_easy_creep_pct=cfg_snap.compliance_max_easy_creep_pct,
        )
        if metrics_upto_today
        else {}
    )
    return {
        "today": ref_day,
        "db_path": resolved_db,
        "sanitized": entry["sanitized"],
        "wellness": entry["wellness"],
        "metrics": metrics_upto_today,
        "has_real_metrics": entry["has_real_metrics"],
        "zones": entry["zones"],
        "gaps": entry["gaps"],
        "races": entry["races"],
        "prescriptions": entry["prescriptions"],
        "adherence": adherence,
    }


def expand_horizon_weeks(races: list, today: date, horizon_weeks: int = 52) -> int:
    """Ensures the projection horizon covers every week through the primary upcoming A-race."""
    hw = int(horizon_weeks)
    primary_a = next((r for r in races if r.race_date >= today and r.priority.upper() == "A"), None)
    if primary_a is not None:
        hw = max(hw, min(MAX_WEEKS, (primary_a.race_date - today).days // 7 + 3))
    return hw


def build_today_bundle(
    cfg_snap: EngineConfig,
    planned_type: str = "AUTO",
    modality: Optional[str] = None,
    horizon_weeks: int = 52,
    indoor_treadmill: bool = False,
    today: Optional[date] = None,
    db_path: Optional[str] = None,
    weather_info: Optional[dict] = None,
    fetch_weather: bool = True,
    persist_plan: bool = False,
    allow_cold_start_row: bool = True,
) -> dict:
    """Single-source-of-truth bundle builder shared by `main.py` and `scheduler.py`."""
    inputs = build_engine_inputs(
        cfg_snap,
        today=today,
        db_path=db_path,
        allow_cold_start_row=allow_cold_start_row,
    )
    if not inputs["metrics"]:
        return {**inputs, "empty": True}

    ref_day = inputs["today"]
    resolved_db = inputs["db_path"]
    eff_modality = modality if modality is not None else cfg_snap.training_modality
    eff_weather = (
        weather_info
        if weather_info is not None
        else (fetch_weather_for_config(cfg_snap) if fetch_weather else None)
    )
    eff_horizon = expand_horizon_weeks(inputs["races"], ref_day, horizon_weeks)
    assembled = assemble_adaptation_bundle(
        today=ref_day,
        sanitized=inputs["sanitized"],
        metrics=inputs["metrics"],
        zones=inputs["zones"],
        races=inputs["races"],
        adherence=inputs["adherence"],
        cfg_snap=cfg_snap,
        weather_info=eff_weather,
        planned_type=planned_type,
        modality=eff_modality,
        horizon_weeks=eff_horizon,
        prescriptions=inputs["prescriptions"],
        indoor_treadmill=indoor_treadmill,
        previous_plan=previous_plan(ref_day, resolved_db),
        planned_rest_days=planned_rest_days(ref_day, resolved_db),
    )
    if persist_plan and planned_type == "AUTO" and not indoor_treadmill:
        remember_plan(assembled["daily_plan"], db_path=resolved_db)
    return {
        **assembled,
        "wellness": inputs["wellness"],
        "gaps": inputs["gaps"],
        "adherence": inputs["adherence"],
        "has_real_metrics": inputs["has_real_metrics"],
    }
