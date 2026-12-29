import json
import logging
import math
import os
import random
import sqlite3
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import re
from .config import ENGINE_KEYS
from .env import env_get
from .models import ActivityIn, WellnessDay, RaceGoal, PrescriptionRecord, VALID_RUN_SPORTS

logger = logging.getLogger("runbug.database")

DB_PATH = env_get("DB_PATH", "runbug.db")
SCHEMA_VERSION = 2


def resolve_db_path(db_path: Optional[str] = None) -> str:
    """Return `db_path`, or the module's current DB_PATH when None.

    Defaults are resolved at call time (not import time) so tests and tools that
    repoint `database.DB_PATH` after import are honoured by every helper.
    """
    return DB_PATH if db_path is None else db_path


_DB_VERSION_LOCK = threading.RLock()
_DB_VERSION = 0
_ENGINE_VERSION = 0

def get_db_version() -> int:
    with _DB_VERSION_LOCK:
        return _DB_VERSION

def get_engine_version() -> int:
    with _DB_VERSION_LOCK:
        return _ENGINE_VERSION

def _bump_db_version(engine_relevant: bool = True) -> int:
    global _DB_VERSION, _ENGINE_VERSION
    with _DB_VERSION_LOCK:
        _DB_VERSION += 1
        if engine_relevant:
            _ENGINE_VERSION += 1
        return _DB_VERSION

def _bump_engine_version() -> int:
    global _ENGINE_VERSION
    with _DB_VERSION_LOCK:
        _ENGINE_VERSION += 1
        return _ENGINE_VERSION

def get_conn(db_path: Optional[str] = None) -> sqlite3.Connection:
    db_path = resolve_db_path(db_path)
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA trusted_schema=OFF;")
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn

def init_db(db_path: Optional[str] = None) -> None:
    db_path = resolve_db_path(db_path)
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = get_conn(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS activities (
                activity_id TEXT PRIMARY KEY,
                activity_date TEXT NOT NULL,
                payload TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS wellness (
                day TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS prescriptions (
                day TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS races (
                race_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS pace_curves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                window_days INTEGER NOT NULL,
                duration_sec REAL NOT NULL,
                distance_m REAL NOT NULL,
                fetched_date TEXT NOT NULL,
                activity_id TEXT,
                activity_date TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS hr_curves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                window_days INTEGER NOT NULL,
                duration_sec REAL NOT NULL,
                bpm REAL NOT NULL,
                activity_id TEXT,
                fetched_date TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS activity_streams (
                activity_id TEXT PRIMARY KEY,
                activity_date TEXT NOT NULL,
                status TEXT NOT NULL,
                sample_step_sec INTEGER NOT NULL DEFAULT 1,
                payload TEXT NOT NULL,
                fetched_date TEXT NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS race_courses (
                race_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS daily_plans (
                day TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            )
        """)

        # Ordered PRAGMA user_version migrations (idempotent via PRAGMA table_info guards)
        cur_ver = int(cur.execute("PRAGMA user_version").fetchone()[0] or 0)
        if cur_ver < 1:
            pc_cols = {r[1] for r in cur.execute("PRAGMA table_info(pace_curves)").fetchall()}
            if "activity_id" not in pc_cols:
                cur.execute("ALTER TABLE pace_curves ADD COLUMN activity_id TEXT")
            if "activity_date" not in pc_cols:
                cur.execute("ALTER TABLE pace_curves ADD COLUMN activity_date TEXT")
            cur.execute("PRAGMA user_version = 1")
            cur_ver = 1
        if cur_ver < 2:
            as_cols = {r[1] for r in cur.execute("PRAGMA table_info(activity_streams)").fetchall()}
            if "retry_count" not in as_cols:
                cur.execute("ALTER TABLE activity_streams ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0")
            cur.execute("PRAGMA user_version = 2")

        # Always ensure secondary indexes exist
        cur.execute("CREATE INDEX IF NOT EXISTS idx_activities_date ON activities(activity_date)")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_activity_streams_status_date "
            "ON activity_streams(status, activity_date)"
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def _extract_bracket_niggle(name: str) -> str:
    m = re.search(r"\s*(\[[^\]]+\])\s*$", name or "")
    if not m:
        return ""
    inner = m.group(1)[1:-1].strip().lower()
    if inner in ("runbug", "adaptrun", "treadmill", "indoor", "zwift") or inner.startswith(("runbug", "adaptrun")):
        return ""
    return m.group(1)

def _merge_feedback(incoming: ActivityIn, existing: ActivityIn) -> ActivityIn:
    updates = {}
    if incoming.rpe is None and existing.rpe is not None:
        updates["rpe"] = existing.rpe
    if incoming.expected_rpe is None and existing.expected_rpe is not None:
        updates["expected_rpe"] = existing.expected_rpe
    if not incoming.failed_workout and existing.failed_workout:
        updates["failed_workout"] = True
    if not incoming.injury_flag and existing.injury_flag:
        updates["injury_flag"] = True
    if incoming.work_reps is None and existing.work_reps is not None:
        updates["work_reps"] = existing.work_reps
    niggle = _extract_bracket_niggle(existing.name)
    if niggle and niggle not in (incoming.name or ""):
        updates["name"] = f"{incoming.name} {niggle}".strip()
    return incoming.model_copy(update=updates) if updates else incoming

_AMBIENT_FIELDS = ("temp_c", "dew_point_c", "wbgt_c", "wbgt_max_c", "wbgt_variant", "start_lat", "start_lon", "start_hour")
# Stream-derived values persisted locally (Intervals.icu often returns `decoupling: null`); an omitted
# incoming value must never erase them on a later sync, while a fresh upstream value still wins.
_PRESERVE_IF_OMITTED_FIELDS = _AMBIENT_FIELDS + ("pa_hr_decoupling",)

# Activity stream cache horizon: 365d backfill window (SEASONAL_365D LT1 / 186-365d LT2 fallbacks) + 5d slack.
STREAM_BACKFILL_WINDOW_DAYS = 365
STREAM_RETENTION_DAYS = STREAM_BACKFILL_WINDOW_DAYS + 5
STREAM_UNAVAILABLE_TTL_DAYS = 14
STREAM_ERROR_MAX_RETRIES = 3

def _merge_ambient(incoming: ActivityIn, existing: ActivityIn) -> ActivityIn:
    """Keeps stored ambient temp / dew point / local start hour and stream-computed Pa:Hr Decoupling when the
    incoming sync row omits them (Intervals.icu rarely reports weather or decoupling; Open-Meteo and stream
    backfills must survive later delta syncs)."""
    updates = {
        fld: getattr(existing, fld)
        for fld in _PRESERVE_IF_OMITTED_FIELDS
        if getattr(incoming, fld, None) is None and getattr(existing, fld, None) is not None
    }
    return incoming.model_copy(update=updates) if updates else incoming

def _is_fuzzy_duplicate(a: ActivityIn, b: ActivityIn) -> bool:
    if a.activity_date != b.activity_date or a.sport_type != b.sport_type:
        return False
    if a.duration_min <= 0 or b.duration_min <= 0:
        return False
    if (
        a.start_hour is not None
        and b.start_hour is not None
        and abs(int(a.start_hour) - int(b.start_hour)) >= 2
    ):
        return False
    dur_tol = max(1.5, 0.05 * max(a.duration_min, b.duration_min))
    if abs(a.duration_min - b.duration_min) > dur_tol:
        return False
    dist_tol = max(0.25, 0.05 * max(a.distance_km, b.distance_km))
    if abs(a.distance_km - b.distance_km) > dist_tol:
        return False
    return True

def _upsert_activities_cur(cur: sqlite3.Cursor, activities: List[ActivityIn], overwrite_feedback: bool = False) -> int:
    saved_count = 0
    batch_saved_ids = set()
    incoming_ids = {x.activity_id for x in activities}
    for a in activities:
        day_iso = a.activity_date.isoformat()
        to_save = a
        is_incoming_csv = to_save.activity_id.startswith("csv_")
        is_incoming_stub = to_save.activity_id.startswith("rpe_")

        # 1. Exact ID lookup across all dates BEFORE same-day scan so upstream date shifts preserve
        # local feedback (RPE, injury_flag, [niggle]) and stored ambient weather / Pa:Hr decoupling.
        exact_match = None
        exact_row = cur.execute(
            "SELECT payload FROM activities WHERE activity_id = ?", (to_save.activity_id,)
        ).fetchone()
        if exact_row is not None:
            try:
                exact_match = ActivityIn.model_validate_json(exact_row["payload"])
            except Exception as exc:
                logger.warning("Skipping malformed stored activity %s during upsert: %s", to_save.activity_id, exc)

        # Fetch existing rows on the incoming date for stub merge and fuzzy cross-source dedup
        same_day_rows = cur.execute(
            "SELECT activity_id, payload FROM activities WHERE activity_date = ?", (day_iso,)
        ).fetchall()
        existing_same_day: List[ActivityIn] = []
        stub_match = None
        for r in same_day_rows:
            if r["activity_id"] == to_save.activity_id:
                continue
            try:
                ex = ActivityIn.model_validate_json(r["payload"])
            except Exception as exc:
                logger.warning("Skipping malformed same-day activity %s during upsert: %s", r["activity_id"], exc)
                continue
            existing_same_day.append(ex)
            if ex.activity_id == f"rpe_{day_iso}":
                stub_match = ex

        # 1a. Exact ID match: preserve local feedback if overwrite_feedback=False
        if exact_match is not None and not overwrite_feedback:
            to_save = _merge_feedback(to_save, exact_match)
        # 1b. Exact ID match: never erase stored ambient weather / start hour with an omitted incoming value
        if exact_match is not None:
            to_save = _merge_ambient(to_save, exact_match)

        # 2. Cross-source fuzzy deduplication (only for non-stub real activities)
        skip_insert = False
        if not is_incoming_stub and to_save.duration_min > 0:
            def _closeness(ex_act: ActivityIn) -> tuple:
                hr_diff = (
                    abs(int(to_save.start_hour) - int(ex_act.start_hour))
                    if (to_save.start_hour is not None and ex_act.start_hour is not None)
                    else 99
                )
                return (
                    hr_diff,
                    abs(to_save.duration_min - ex_act.duration_min),
                    abs(to_save.distance_km - ex_act.distance_km),
                    ex_act.activity_id,
                )

            for ex in sorted(existing_same_day, key=_closeness):
                if ex.activity_id == to_save.activity_id or ex.activity_id.startswith("rpe_"):
                    continue
                if _is_fuzzy_duplicate(to_save, ex):
                    ex_is_csv = ex.activity_id.startswith("csv_")
                    if is_incoming_csv and not ex_is_csv:
                        # Existing richer Intervals.icu row wins; skip overwriting with csv_*
                        skip_insert = True
                        break
                    if not is_incoming_csv and ex_is_csv:
                        # Incoming Intervals.icu native row supersedes the single closest csv_* row;
                        # merge local feedback & delete csv_*
                        if not overwrite_feedback:
                            to_save = _merge_feedback(to_save, ex)
                        to_save = _merge_ambient(to_save, ex)
                        cur.execute("DELETE FROM activities WHERE activity_id = ?", (ex.activity_id,))
                        break
                    elif is_incoming_csv and ex_is_csv:
                        # Preserve distinct same-day doubles imported in the same batch (whether already processed or still pending in incoming_ids)
                        if ex.activity_id in batch_saved_ids or ex.activity_id in incoming_ids:
                            continue
                        # Both csv_* (e.g. legacy hash before rename): merge feedback & replace closest old csv_* row
                        if not overwrite_feedback:
                            to_save = _merge_feedback(to_save, ex)
                        cur.execute("DELETE FROM activities WHERE activity_id = ?", (ex.activity_id,))
                        break

        if skip_insert:
            continue

        # 3. Merge & delete manual pre-sync stub (`rpe_YYYY-MM-DD`) when a real run arrives
        if (
            not is_incoming_stub
            and stub_match is not None
            and to_save.sport_type in VALID_RUN_SPORTS
            and to_save.duration_min > 0
        ):
            to_save = _merge_feedback(to_save, stub_match)
            cur.execute("DELETE FROM activities WHERE activity_id = ?", (stub_match.activity_id,))

        cur.execute(
            "INSERT OR REPLACE INTO activities (activity_id, activity_date, payload) VALUES (?, ?, ?)",
            (to_save.activity_id, day_iso, to_save.model_dump_json()),
        )
        batch_saved_ids.add(to_save.activity_id)
        saved_count += 1
    return saved_count


def save_activities(activities: List[ActivityIn], db_path: Optional[str] = None, overwrite_feedback: bool = False) -> int:
    """
    Upserts activities with:
    - Local RPE/expected_rpe/failed_workout/injury_flag/[niggle] preservation when overwrite_feedback=False.
    - Automatic merging & cleanup of pre-sync manual `rpe_YYYY-MM-DD` stubs onto real running activities.
    - Cross-source fuzzy deduplication (same date + sport + duration ±5%/1.5m + distance ±5%/0.25km),
      preferring native Intervals.icu IDs over `csv_*` IDs.
    """
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        saved_count = _upsert_activities_cur(cur, activities, overwrite_feedback=overwrite_feedback)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return saved_count

def _parse_activity_rows(rows) -> List[ActivityIn]:
    out: List[ActivityIn] = []
    for r in rows:
        try:
            out.append(ActivityIn.model_validate_json(r["payload"]))
        except Exception as exc:
            rid = r["activity_id"] if "activity_id" in r.keys() else "?"
            logger.warning("Skipping malformed activity row %s: %s", rid, exc)
    return out

def load_activities(db_path: Optional[str] = None) -> List[ActivityIn]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute("SELECT activity_id, payload FROM activities ORDER BY activity_date ASC").fetchall()
    finally:
        conn.close()
    return _parse_activity_rows(rows)

def load_activities_since(oldest: date, db_path: Optional[str] = None) -> List[ActivityIn]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT activity_id, payload FROM activities WHERE activity_date >= ? ORDER BY activity_date ASC",
            (oldest.isoformat(),),
        ).fetchall()
    finally:
        conn.close()
    return _parse_activity_rows(rows)

def _upsert_wellness_cur(cur: sqlite3.Cursor, days: List[WellnessDay], overwrite_tags: bool = False) -> int:
    for w in days:
        day_iso = w.day.isoformat()
        to_save = w
        existing_row = cur.execute("SELECT payload FROM wellness WHERE day = ?", (day_iso,)).fetchone()
        if existing_row is not None:
            try:
                existing_w = WellnessDay.model_validate_json(existing_row["payload"])
                updates = {}
                # Preserve existing biometric & subjective fields when incoming row is partial (None)
                for fld in ("hrv_rmssd", "rhr", "sleep_hours", "feel", "soreness", "fatigue", "mood", "sleep_quality"):
                    if getattr(w, fld) is None and getattr(existing_w, fld) is not None:
                        updates[fld] = getattr(existing_w, fld)
                in_tag = (w.state_tag or "NORMAL").strip().upper()
                ex_tag = (existing_w.state_tag or "NORMAL").strip().upper()
                if not overwrite_tags and in_tag == "NORMAL" and ex_tag != "NORMAL":
                    updates["state_tag"] = ex_tag
                if not (w.notes and w.notes.strip()) and (existing_w.notes and existing_w.notes.strip()):
                    updates["notes"] = existing_w.notes
                if updates:
                    to_save = w.model_copy(update=updates)
            except Exception:
                pass
        cur.execute(
            "INSERT OR REPLACE INTO wellness (day, payload) VALUES (?, ?)",
            (day_iso, to_save.model_dump_json()),
        )
    return len(days)

def save_wellness(days: List[WellnessDay], db_path: Optional[str] = None, overwrite_tags: bool = False) -> int:
    """
    Upserts wellness days into SQLite.
    Merges non-None fields onto any existing row so partial patches never clobber existing HRV/RHR/sleep.
    When overwrite_tags=False (default for Intervals.icu sync & CSV patch), preserves any
    existing non-NORMAL state_tag (INJURY, ILLNESS, TRAVEL, OFF_SEASON, SYNC_GAP) and notes
    if the incoming row carries state_tag='NORMAL'. Explicit /api/state-tag calls pass overwrite_tags=True.
    """
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        n = _upsert_wellness_cur(cur, days, overwrite_tags=overwrite_tags)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return n

def set_state_tag_atomic(target_day: date, state_tag: str, notes: str = "", db_path: Optional[str] = None) -> WellnessDay:
    """Atomically updates state_tag and notes on a wellness day inside BEGIN IMMEDIATE without losing biometric fields."""
    db_path = resolve_db_path(db_path)
    day_iso = target_day.isoformat()
    clean_tag = (state_tag or "NORMAL").strip().upper()
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT payload FROM wellness WHERE day = ?", (day_iso,)).fetchone()
        if row is not None:
            w = WellnessDay.model_validate_json(row["payload"])
            w.state_tag = clean_tag
            if notes:
                w.notes = notes
        else:
            w = WellnessDay(day=target_day, state_tag=clean_tag, notes=notes or "")
        conn.execute(
            "INSERT OR REPLACE INTO wellness (day, payload) VALUES (?, ?)",
            (day_iso, w.model_dump_json()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return w

def _parse_wellness_rows(rows) -> List[WellnessDay]:
    out: List[WellnessDay] = []
    for r in rows:
        try:
            out.append(WellnessDay.model_validate_json(r["payload"]))
        except Exception as exc:
            rid = r["day"] if "day" in r.keys() else "?"
            logger.warning("Skipping malformed wellness row %s: %s", rid, exc)
    return out

def load_wellness(db_path: Optional[str] = None) -> List[WellnessDay]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute("SELECT day, payload FROM wellness ORDER BY day ASC").fetchall()
    finally:
        conn.close()
    return _parse_wellness_rows(rows)

def load_wellness_since(oldest: date, db_path: Optional[str] = None) -> List[WellnessDay]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT day, payload FROM wellness WHERE day >= ? ORDER BY day ASC",
            (oldest.isoformat(),),
        ).fetchall()
    finally:
        conn.close()
    return _parse_wellness_rows(rows)

def save_races(races: List[RaceGoal], db_path: Optional[str] = None) -> None:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        for r in races:
            cur.execute(
                "INSERT OR REPLACE INTO races (race_id, payload) VALUES (?, ?)",
                (r.race_id, r.model_dump_json()),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()

_RACE_GENERIC_TOKENS = frozenset({
    "race", "run", "running", "marathon", "half", "ultra", "trail",
    "road", "km", "k", "mi", "mile", "miles", "a", "b", "c", "the", "of",
})
_RACE_DIST_TOKEN_RE = re.compile(r"^\d+(?:k|km|mi|m)?$")
_SYNCED_RACE_LOCAL_GOALS = ("target_peak_km", "target_pace_sec_km", "ambition", "goal_time_min", "is_qualifier")


def _norm_race_name(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (name or "").lower())).strip()


def _is_same_race_event(incoming: RaceGoal, existing: RaceGoal) -> bool:
    """Returns True when an incoming Intervals.icu race represents the same event as an existing local race."""
    if incoming.race_date != existing.race_date:
        return False
    norm_in = _norm_race_name(incoming.name)
    norm_ex = _norm_race_name(existing.name)
    if norm_in and norm_ex and norm_in == norm_ex:
        return True
    dist_in = float(incoming.distance_km or 0.0)
    dist_ex = float(existing.distance_km or 0.0)
    dist_max = max(dist_in, dist_ex)
    dist_diff = abs(dist_in - dist_ex)
    dist_close = dist_diff <= max(1.5, 0.08 * dist_max)
    if dist_close and norm_in and norm_ex:
        shorter = min(len(norm_in), len(norm_ex))
        if shorter >= 4 and (norm_in in norm_ex or norm_ex in norm_in):
            return True
        sig_in = {
            t for t in norm_in.split()
            if len(t) >= 3 and t not in _RACE_GENERIC_TOKENS and not _RACE_DIST_TOKEN_RE.match(t)
        }
        sig_ex = {
            t for t in norm_ex.split()
            if len(t) >= 3 and t not in _RACE_GENERIC_TOKENS and not _RACE_DIST_TOKEN_RE.match(t)
        }
        if sig_in and sig_ex and (sig_in & sig_ex):
            return True
    dist_very_close = dist_diff <= max(0.5, 0.03 * dist_max)
    if (
        dist_very_close
        and (incoming.priority or "A").strip().upper() == "A"
        and (existing.priority or "A").strip().upper() == "A"
    ):
        return True
    return False


def _merge_synced_race(incoming: RaceGoal, prev: RaceGoal) -> RaceGoal:
    """Preserves athlete-set training goals and local course profile (vert/terrain) when Intervals.icu omits them."""
    updates: Dict[str, object] = {g: getattr(prev, g) for g in _SYNCED_RACE_LOCAL_GOALS}
    in_gain = float(incoming.elevation_gain_m or 0.0)
    prev_gain = float(prev.elevation_gain_m or 0.0)
    in_loss = incoming.effective_elevation_loss_m()
    if in_gain <= 0.0 and prev_gain > 0.0:
        updates["elevation_gain_m"] = prev.elevation_gain_m
    if in_loss <= 0.0:
        if prev.elevation_loss_m is not None and float(prev.elevation_loss_m) > 0.0:
            updates["elevation_loss_m"] = prev.elevation_loss_m
        elif in_gain <= 0.0 and prev.elevation_loss_m is None and prev_gain > 0.0:
            updates["elevation_loss_m"] = None
    if (incoming.terrain or "ROAD").strip().upper() == "ROAD" and (prev.terrain or "ROAD").strip().upper() == "TRAIL":
        updates["terrain"] = "TRAIL"
    return incoming.model_copy(update=updates)


def _carry_fields_from_duplicate_icu(local_race: RaceGoal, dup_icu: RaceGoal) -> RaceGoal:
    """Copies any non-default goals or course metadata from a duplicate synced row if missing on the local race."""
    updates: Dict[str, object] = {}
    if local_race.target_peak_km is None and dup_icu.target_peak_km is not None:
        updates["target_peak_km"] = dup_icu.target_peak_km
    if local_race.target_pace_sec_km is None and dup_icu.target_pace_sec_km is not None:
        updates["target_pace_sec_km"] = dup_icu.target_pace_sec_km
    if local_race.goal_time_min is None and dup_icu.goal_time_min is not None:
        updates["goal_time_min"] = dup_icu.goal_time_min
    if not local_race.is_qualifier and dup_icu.is_qualifier:
        updates["is_qualifier"] = True
    if local_race.ambition == "STRONG" and dup_icu.ambition != "STRONG":
        updates["ambition"] = dup_icu.ambition
    if float(local_race.elevation_gain_m or 0.0) <= 0.0 and float(dup_icu.elevation_gain_m or 0.0) > 0.0:
        updates["elevation_gain_m"] = dup_icu.elevation_gain_m
    if local_race.effective_elevation_loss_m() <= 0.0 and dup_icu.effective_elevation_loss_m() > 0.0:
        updates["elevation_loss_m"] = dup_icu.elevation_loss_m
    if (local_race.terrain or "ROAD").strip().upper() == "ROAD" and (dup_icu.terrain or "ROAD").strip().upper() == "TRAIL":
        updates["terrain"] = "TRAIL"
    return local_race.model_copy(update=updates) if updates else local_race


def save_synced_races(races: List[RaceGoal], db_path: Optional[str] = None) -> None:
    """Saves races from Intervals.icu on one BEGIN IMMEDIATE connection, keeping athlete-set goals/vert and avoiding duplicates of local races."""
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        rows = cur.execute("SELECT race_id, payload FROM races").fetchall()
        kept: Dict[str, RaceGoal] = {}
        for row in rows:
            try:
                rg = RaceGoal.model_validate_json(row["payload"])
                kept[rg.race_id] = rg
            except Exception as exc:
                logger.warning("Skipping malformed race row %s during synced save: %s", row["race_id"], exc)
        local_races: List[RaceGoal] = [rg for rid, rg in kept.items() if not rid.startswith("icu_race_")]
        for r in races:
            local_match = (
                next((lr for lr in local_races if _is_same_race_event(r, lr)), None)
                if r.race_id.startswith("icu_race_")
                else None
            )
            if local_match is not None:
                # Local manual race is authoritative for this event; do not create a duplicate icu_race_* row.
                dup_icu = kept.pop(r.race_id, None)
                if dup_icu is not None:
                    updated_local = _carry_fields_from_duplicate_icu(local_match, dup_icu)
                    if updated_local is not local_match:
                        cur.execute(
                            "INSERT OR REPLACE INTO races (race_id, payload) VALUES (?, ?)",
                            (updated_local.race_id, updated_local.model_dump_json()),
                        )
                        kept[updated_local.race_id] = updated_local
                        local_races = [
                            updated_local if lr.race_id == updated_local.race_id else lr
                            for lr in local_races
                        ]
                    has_local_course = cur.execute(
                        "SELECT 1 FROM race_courses WHERE race_id = ?",
                        (local_match.race_id,),
                    ).fetchone()
                    if has_local_course is None:
                        cur.execute(
                            "UPDATE race_courses SET race_id = ? WHERE race_id = ?",
                            (local_match.race_id, r.race_id),
                        )
                    else:
                        cur.execute("DELETE FROM race_courses WHERE race_id = ?", (r.race_id,))
                    cur.execute("DELETE FROM races WHERE race_id = ?", (r.race_id,))
                logger.info(
                    "Skipped duplicate synced race %s ('%s' on %s); matched existing local race %s.",
                    r.race_id, r.name, r.race_date.isoformat(), local_match.race_id,
                )
                continue
            merged = _merge_synced_race(r, kept[r.race_id]) if r.race_id in kept else r
            cur.execute(
                "INSERT OR REPLACE INTO races (race_id, payload) VALUES (?, ?)",
                (merged.race_id, merged.model_dump_json()),
            )
            kept[merged.race_id] = merged
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()


def save_daily_plan(day: date, payload: dict, db_path: Optional[str] = None) -> None:
    """Stores one day's plan. Engine state is computed from training data alone, so its cache stays valid."""
    conn = get_conn(resolve_db_path(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT OR REPLACE INTO daily_plans (day, payload) VALUES (?, ?)",
            (day.isoformat(), json.dumps(payload)),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def load_daily_plans(since: date, db_path: Optional[str] = None) -> List[dict]:
    """Stored daily plans from `since`, oldest first."""
    conn = get_conn(resolve_db_path(db_path))
    try:
        rows = conn.execute(
            "SELECT day, payload FROM daily_plans WHERE day >= ? ORDER BY day",
            (since.isoformat(),),
        ).fetchall()
    finally:
        conn.close()
    out: List[dict] = []
    for r in rows:
        try:
            out.append(json.loads(r["payload"]))
        except Exception as exc:
            logger.warning("Skipping malformed daily_plan row %s: %s", r["day"], exc)
    return out


def prune_missing_icu_races(oldest_date: date, newest_date: date, kept_race_ids: set, db_path: Optional[str] = None) -> int:
    """Removes stale `icu_race_*` rows inside `[oldest_date, newest_date]` that were deleted upstream."""
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    deleted = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT race_id, payload FROM races WHERE race_id LIKE 'icu_race_%'").fetchall()
        for r in rows:
            rid = str(r["race_id"])
            if rid in kept_race_ids:
                continue
            try:
                rg = RaceGoal.model_validate_json(r["payload"])
            except Exception as exc:
                logger.warning("Skipping malformed race row %s during prune: %s", rid, exc)
                continue
            if oldest_date <= rg.race_date <= newest_date:
                conn.execute("DELETE FROM races WHERE race_id = ?", (rid,))
                conn.execute("DELETE FROM race_courses WHERE race_id = ?", (rid,))
                deleted += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    if deleted > 0:
        _bump_db_version()
    return deleted

def load_races(db_path: Optional[str] = None) -> List[RaceGoal]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute("SELECT race_id, payload FROM races").fetchall()
    finally:
        conn.close()
    races: List[RaceGoal] = []
    for r in rows:
        try:
            races.append(RaceGoal.model_validate_json(r["payload"]))
        except Exception as exc:
            logger.warning("Skipping malformed race row %s: %s", r["race_id"], exc)
    races.sort(key=lambda r: r.race_date)
    return races

def get_race(race_id: str, db_path: Optional[str] = None) -> Optional[RaceGoal]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT payload FROM races WHERE race_id = ?", (race_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        return RaceGoal.model_validate_json(row["payload"])
    except Exception as exc:
        logger.warning("Skipping malformed race row %s: %s", race_id, exc)
        return None

def delete_race(race_id: str, db_path: Optional[str] = None) -> None:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM races WHERE race_id = ?", (race_id,))
        conn.execute("DELETE FROM race_courses WHERE race_id = ?", (race_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()


def save_race_course(race_id: str, course_payload: dict, db_path: Optional[str] = None) -> None:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT OR REPLACE INTO race_courses (race_id, payload) VALUES (?, ?)",
            (str(race_id), json.dumps(course_payload)),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()


def load_race_course(race_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT payload FROM race_courses WHERE race_id = ?", (str(race_id),)).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    if row is None:
        return None
    try:
        return json.loads(row["payload"])
    except Exception:
        return None


def delete_race_course(race_id: str, db_path: Optional[str] = None) -> None:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM race_courses WHERE race_id = ?", (str(race_id),))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()

def save_settings(settings_dict: dict, db_path: Optional[str] = None) -> None:
    """Persists all settings keys atomically inside one BEGIN IMMEDIATE write transaction.

    Diffs existing values for `ENGINE_KEYS` so UI-only preference updates never bump
    `_ENGINE_VERSION` or evict the engine-state LRU cache.
    """
    db_path = resolve_db_path(db_path)
    engine_keys_in_write = [str(k) for k in settings_dict.keys() if str(k) in ENGINE_KEYS]
    engine_changed = False
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        if engine_keys_in_write:
            placeholders = ",".join("?" for _ in engine_keys_in_write)
            existing = {
                str(r["key"]): r["value"]
                for r in cur.execute(
                    f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
                    engine_keys_in_write,
                ).fetchall()
            }
            for k in engine_keys_in_write:
                new_canon = json.dumps(settings_dict[k], sort_keys=True)
                old_raw = existing.get(k)
                if old_raw is None:
                    engine_changed = True
                    break
                try:
                    old_canon = json.dumps(json.loads(old_raw), sort_keys=True)
                except Exception:
                    old_canon = str(old_raw)
                if old_canon != new_canon:
                    engine_changed = True
                    break
        for k, v in settings_dict.items():
            cur.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (str(k), json.dumps(v)),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version(engine_relevant=engine_changed)


def save_setting_key(key: str, value, db_path: Optional[str] = None) -> None:
    """Persists a single settings key atomically, bumping `_ENGINE_VERSION` only if it is an engine key that changed."""
    sk = str(key)
    new_canon = json.dumps(value, sort_keys=True)
    is_engine = sk in ENGINE_KEYS
    engine_changed = False
    conn = get_conn(resolve_db_path(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        if is_engine:
            row = cur.execute("SELECT value FROM settings WHERE key = ?", (sk,)).fetchone()
            if row is None:
                engine_changed = True
            else:
                try:
                    old_canon = json.dumps(json.loads(row["value"]), sort_keys=True)
                except Exception:
                    old_canon = str(row["value"])
                engine_changed = (old_canon != new_canon)
        cur.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (sk, new_canon),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version(engine_relevant=engine_changed)


def load_setting_key(key: str, default=None, db_path: Optional[str] = None):
    """Loads a single JSON-decoded setting value, or `default` if absent."""
    conn = get_conn(resolve_db_path(db_path))
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (str(key),)).fetchone()
    finally:
        conn.close()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return row["value"]

def load_settings(db_path: Optional[str] = None) -> dict:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    finally:
        conn.close()
    out = {}
    for r in rows:
        try:
            out[r["key"]] = json.loads(r["value"])
        except Exception:
            out[r["key"]] = r["value"]
    return out

def log_post_run_feedback(
    target_date: date,
    rpe: float,
    expected_rpe: float,
    failed_workout: bool = False,
    injury_flag: bool = False,
    niggle_notes: str = "",
    db_path: Optional[str] = None,
) -> dict:
    db_path = resolve_db_path(db_path)
    day_iso = target_date.isoformat()
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT payload FROM activities WHERE activity_date = ?", (day_iso,)
        ).fetchall()
        day_acts = []
        for r in rows:
            try:
                day_acts.append(ActivityIn.model_validate_json(r["payload"]))
            except Exception:
                continue
        if day_acts:
            run_acts = [a for a in day_acts if a.sport_type in VALID_RUN_SPORTS and not a.activity_id.startswith("rpe_")]
            target = max(run_acts, key=lambda a: a.duration_min) if run_acts else day_acts[-1]
            target.rpe = rpe
            target.expected_rpe = expected_rpe
            target.failed_workout = failed_workout
            target.injury_flag = injury_flag
            if niggle_notes:
                clean_niggle = niggle_notes.strip()
                existing_niggle = _extract_bracket_niggle(target.name)
                base_name = target.name[:-len(existing_niggle)].strip() if existing_niggle and target.name.endswith(existing_niggle) else target.name.strip()
                target.name = f"{base_name} [{clean_niggle}]".strip()
            conn.execute(
                "INSERT OR REPLACE INTO activities (activity_id, activity_date, payload) VALUES (?, ?, ?)",
                (target.activity_id, day_iso, target.model_dump_json()),
            )
            updated_id = target.activity_id
        else:
            fb = ActivityIn(
                activity_id=f"rpe_{day_iso}",
                activity_date=target_date,
                sport_type="Run",
                name=f"Manual RPE Check-in{f' [{niggle_notes}]' if niggle_notes else ''}",
                duration_min=0.0,
                distance_km=0.0,
                raw_tss=0.0,
                rpe=rpe,
                expected_rpe=expected_rpe,
                failed_workout=failed_workout,
                injury_flag=injury_flag,
            )
            conn.execute(
                "INSERT OR REPLACE INTO activities (activity_id, activity_date, payload) VALUES (?, ?, ?)",
                (fb.activity_id, day_iso, fb.model_dump_json()),
            )
            updated_id = fb.activity_id
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return {"updated_activity_id": updated_id, "date": day_iso}

def save_prescriptions(prescriptions: List[PrescriptionRecord], db_path: Optional[str] = None) -> int:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        for p in prescriptions:
            cur.execute(
                "INSERT OR REPLACE INTO prescriptions (day, payload) VALUES (?, ?)",
                (p.day.isoformat(), p.model_dump_json()),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return len(prescriptions)

def load_prescriptions(db_path: Optional[str] = None) -> List[PrescriptionRecord]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute("SELECT day, payload FROM prescriptions ORDER BY day ASC").fetchall()
    finally:
        conn.close()
    out: List[PrescriptionRecord] = []
    for r in rows:
        try:
            out.append(PrescriptionRecord.model_validate_json(r["payload"]))
        except Exception as exc:
            logger.warning("Skipping malformed prescription row %s: %s", r["day"], exc)
    return out



def save_pace_curve_points(points: List[dict], db_path: Optional[str] = None) -> int:
    """Replaces persisted Intervals.icu pace-curve anchor points in SQLite."""
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    saved = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        cur.execute("DELETE FROM pace_curves")
        for pt in points:
            try:
                w_days = int(pt.get("window_days", 90))
                dur_s = float(pt["duration_sec"])
                dist_m = float(pt["distance_m"])
                f_date = str(pt.get("fetched_date") or date.today().isoformat())[:10]
            except (KeyError, TypeError, ValueError):
                continue
            if dur_s <= 0 or dist_m <= 0:
                continue
            raw_aid = pt.get("activity_id")
            act_id = str(raw_aid) if raw_aid is not None and str(raw_aid).strip() else None
            raw_ad = pt.get("activity_date")
            act_date = str(raw_ad)[:10] if raw_ad is not None and len(str(raw_ad).strip()) >= 10 else None
            cur.execute(
                "INSERT INTO pace_curves (window_days, duration_sec, distance_m, fetched_date, activity_id, activity_date) VALUES (?, ?, ?, ?, ?, ?)",
                (w_days, round(dur_s, 1), round(dist_m, 1), f_date, act_id, act_date),
            )
            saved += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return saved

def load_pace_curve_points(db_path: Optional[str] = None) -> List[dict]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT window_days, duration_sec, distance_m, fetched_date, activity_id, activity_date FROM pace_curves ORDER BY window_days ASC, duration_sec ASC"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [
        {
            "window_days": int(r["window_days"]),
            "duration_sec": float(r["duration_sec"]),
            "distance_m": float(r["distance_m"]),
            "fetched_date": str(r["fetched_date"]),
            "activity_id": str(r["activity_id"]) if r["activity_id"] is not None else None,
            "activity_date": str(r["activity_date"])[:10] if r["activity_date"] is not None else None,
        }
        for r in rows
    ]


def save_hr_curve_points(points: List[dict], db_path: Optional[str] = None) -> int:
    """Replaces persisted Intervals.icu HR-curve anchor points in SQLite."""
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    saved = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        cur.execute("DELETE FROM hr_curves")
        for pt in points:
            try:
                w_days = int(pt.get("window_days", 90))
                dur_s = float(pt["duration_sec"])
                bpm_v = float(pt["bpm"])
                act_id = str(pt["activity_id"]).strip() if pt.get("activity_id") else None
                f_date = str(pt.get("fetched_date") or date.today().isoformat())[:10]
            except (KeyError, TypeError, ValueError):
                continue
            if dur_s <= 0 or not (60.0 <= bpm_v <= 230.0):
                continue
            cur.execute(
                "INSERT INTO hr_curves (window_days, duration_sec, bpm, activity_id, fetched_date) VALUES (?, ?, ?, ?, ?)",
                (w_days, round(dur_s, 1), round(bpm_v, 1), act_id, f_date),
            )
            saved += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return saved


def load_hr_curve_points(db_path: Optional[str] = None) -> List[dict]:
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT window_days, duration_sec, bpm, activity_id, fetched_date FROM hr_curves ORDER BY window_days ASC, duration_sec ASC"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [
        {
            "window_days": int(r["window_days"]),
            "duration_sec": float(r["duration_sec"]),
            "bpm": float(r["bpm"]),
            "activity_id": str(r["activity_id"]) if r["activity_id"] else None,
            "fetched_date": str(r["fetched_date"]),
        }
        for r in rows
    ]


def save_activity_streams(streams: List[dict], db_path: Optional[str] = None) -> int:
    """
    Upserts cached per-activity telemetry streams (or UNAVAILABLE / ERROR markers) in SQLite.
    Items carrying a numeric `pa_hr_decoupling` (stream-computed) also fill the stored activity row's missing
    `pa_hr_decoupling` in the same transaction; existing upstream values are never overwritten.
    """
    db_path = resolve_db_path(db_path)
    if not streams:
        return 0
    conn = get_conn(db_path)
    saved = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        for item in streams:
            act_id = str(item.get("activity_id") or "").strip()
            act_date = str(item.get("activity_date") or "")[:10]
            status = str(item.get("status") or "OK").strip().upper()
            if status not in ("OK", "UNAVAILABLE", "ERROR"):
                status = "OK"
            if not act_id or len(act_date) != 10:
                continue
            step_sec = max(1, int(item.get("sample_step_sec") or 1))
            retry_count = max(0, int(item.get("retry_count") or 0))
            raw_payload = item.get("payload")
            if isinstance(raw_payload, str):
                payload_json = raw_payload
            else:
                payload_json = json.dumps(raw_payload if raw_payload is not None else {}, separators=(",", ":"))
            f_date = str(item.get("fetched_date") or date.today().isoformat())[:10]
            cur.execute(
                "INSERT OR REPLACE INTO activity_streams "
                "(activity_id, activity_date, status, sample_step_sec, payload, fetched_date, retry_count) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (act_id, act_date, status, step_sec, payload_json, f_date, retry_count),
            )
            if status == "OK" and item.get("pa_hr_decoupling") is not None:
                _fill_missing_pahr_cur(cur, act_id, float(item["pa_hr_decoupling"]))
            saved += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    if saved > 0:
        _bump_db_version()
    return saved


def _fill_missing_pahr_cur(cur: sqlite3.Cursor, activity_id: str, pa_hr_pct: float) -> bool:
    """Sets `pa_hr_decoupling` on a stored activity only when it is currently missing."""
    row = cur.execute("SELECT payload FROM activities WHERE activity_id = ?", (activity_id,)).fetchone()
    if row is None:
        return False
    act = ActivityIn.model_validate_json(row["payload"])
    if act.pa_hr_decoupling is not None:
        return False
    cur.execute(
        "UPDATE activities SET payload = ? WHERE activity_id = ?",
        (act.model_copy(update={"pa_hr_decoupling": round(pa_hr_pct, 2)}).model_dump_json(), activity_id),
    )
    return True


def load_activity_streams(cutoff_date: Optional[date] = None, db_path: Optional[str] = None) -> Dict[str, dict]:
    """Returns `{activity_id: stream_payload_dict}` for cached status='OK' streams."""
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        if cutoff_date is not None:
            rows = conn.execute(
                "SELECT activity_id, payload FROM activity_streams WHERE status = 'OK' AND activity_date >= ? ORDER BY activity_date ASC",
                (cutoff_date.isoformat(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT activity_id, payload FROM activity_streams WHERE status = 'OK' ORDER BY activity_date ASC"
            ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    out: Dict[str, dict] = {}
    for r in rows:
        try:
            data = json.loads(r["payload"])
            if isinstance(data, dict) and data.get("heartrate"):
                out[str(r["activity_id"])] = data
        except Exception:
            continue
    return out


def load_cached_stream_ids(
    db_path: Optional[str] = None,
    include_unavailable: bool = True,
    today_ref: Optional[date] = None,
    unavailable_ttl_days: int = STREAM_UNAVAILABLE_TTL_DAYS,
    error_max_retries: int = STREAM_ERROR_MAX_RETRIES,
) -> set:
    """Returns activity IDs already cached.

    When `include_unavailable=True`:
    - `OK` rows are always included.
    - `UNAVAILABLE` markers expire after `unavailable_ttl_days` when `today_ref` is supplied.
    - `ERROR` markers (5xx failures) are included only once `retry_count >= error_max_retries`.
    """
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        if not include_unavailable:
            rows = conn.execute("SELECT activity_id FROM activity_streams WHERE status = 'OK'").fetchall()
        elif today_ref is not None:
            ttl_cutoff = (today_ref - timedelta(days=max(1, int(unavailable_ttl_days)))).isoformat()
            rows = conn.execute(
                "SELECT activity_id FROM activity_streams "
                "WHERE status = 'OK' "
                "   OR (status = 'UNAVAILABLE' AND fetched_date > ?) "
                "   OR (status = 'ERROR' AND COALESCE(retry_count, 0) >= ?)",
                (ttl_cutoff, max(1, int(error_max_retries))),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT activity_id FROM activity_streams "
                "WHERE status IN ('OK', 'UNAVAILABLE') "
                "   OR (status = 'ERROR' AND COALESCE(retry_count, 0) >= ?)",
                (max(1, int(error_max_retries)),),
            ).fetchall()
    except sqlite3.OperationalError:
        return set()
    finally:
        conn.close()
    return {str(r["activity_id"]) for r in rows if r["activity_id"]}


def load_stream_retry_counts(db_path: Optional[str] = None) -> Dict[str, int]:
    """Returns `{activity_id: retry_count}` for cached `status='ERROR'` stream rows."""
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT activity_id, COALESCE(retry_count, 0) AS rc FROM activity_streams WHERE status = 'ERROR'"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {str(r["activity_id"]): int(r["rc"]) for r in rows if r["activity_id"]}


def prune_old_activity_streams(keep_days: int = STREAM_RETENTION_DAYS, db_path: Optional[str] = None, today_ref: Optional[date] = None) -> int:
    """Deletes cached streams older than `keep_days` to bound SQLite storage."""
    db_path = resolve_db_path(db_path)
    ref_d = today_ref or date.today()
    cutoff = (ref_d - timedelta(days=max(30, int(keep_days)))).isoformat()
    conn = get_conn(db_path)
    deleted = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("DELETE FROM activity_streams WHERE activity_date < ?", (cutoff,))
        deleted = int(cur.rowcount or 0)
        conn.commit()
    except sqlite3.OperationalError:
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    if deleted > 0:
        _bump_db_version()
    return deleted

def create_sqlite_backup(dest_path: str, db_path: Optional[str] = None, scrub_secrets: bool = True) -> str:
    """
    Creates a WAL-safe atomic SQLite snapshot using sqlite3.Connection.backup().
    When scrub_secrets=True (default), removes plaintext credentials (intervals_api_key,
    notification_webhook_url) from the backup copy's settings table so exported/archived DBs never leak secrets.
    """
    db_path = resolve_db_path(db_path)
    parent = os.path.dirname(os.path.abspath(dest_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    src = get_conn(db_path)
    dst = sqlite3.connect(dest_path, timeout=15.0)
    try:
        src.backup(dst)
        if scrub_secrets:
            try:
                dst.execute("DELETE FROM settings WHERE key IN ('intervals_api_key', 'notification_webhook_url')")
            except sqlite3.OperationalError:
                pass
        dst.commit()
        if scrub_secrets:
            # DELETE can leave the bytes in free space, as can keys replaced earlier in the live DB.
            # VACUUM rebuilds the copy from live rows only. If it fails, the backup must fail too.
            dst.execute("VACUUM")
    finally:
        dst.close()
        src.close()
    return dest_path


def _sqlite_ro_uri(path: str) -> str:
    """Cross-platform SQLite read-only file URI (safe on Windows drive letters & paths with spaces)."""
    return f"{Path(path).resolve().as_uri()}?mode=ro"


_RESTORE_TABLE_ALLOWLIST = frozenset({
    "activities",
    "wellness",
    "settings",
    "prescriptions",
    "races",
    "pace_curves",
    "hr_curves",
    "activity_streams",
    "race_courses",
    "daily_plans",
})


def inspect_sqlite_counts(db_path: str) -> dict:
    """Returns record counts for core tables in a SQLite DB file for snapshot diff previews."""
    out = {"activities": 0, "wellness": 0, "races": 0, "prescriptions": 0}
    if not db_path or not os.path.isfile(db_path):
        return out
    conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA trusted_schema=OFF;")
        for tbl in out:
            try:
                row = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                out[tbl] = int(row[0]) if row else 0
            except sqlite3.OperationalError:
                out[tbl] = 0
    finally:
        conn.close()
    return out


def _validate_json_column(conn: sqlite3.Connection, table: str, col: str, required_dict: bool = True) -> None:
    try:
        rows = conn.execute(f"SELECT rowid, {col} FROM {table}").fetchall()
    except sqlite3.OperationalError:
        return
    for rowid, raw in rows:
        if raw is None:
            raise ValueError(f"Backup table '{table}' row {rowid} has NULL {col}.")
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Backup table '{table}' row {rowid} contains invalid JSON in '{col}'.") from exc
        if required_dict and not isinstance(parsed, dict):
            raise ValueError(f"Backup table '{table}' row {rowid} '{col}' must be a JSON object.")


def restore_sqlite_from_path(
    src_path: str,
    backup_dir: str,
    db_path: Optional[str] = None,
    source_label: Optional[str] = None,
) -> dict:
    """
    Safely restores a SQLite backup file at `src_path` into `db_path`:
    1. Verifies `src_path` exists, is not `db_path` itself, starts with the SQLite 3 header,
       passes `PRAGMA integrity_check`, rejects any triggers/views, validates required tables,
       columns, and JSON payload rows.
    2. Takes a `pre-restore-*.db` safety snapshot of the live DB first (if non-empty).
    3. Drops any non-allowlisted tables and unconditionally deletes imported
       `intervals_api_key` and `notification_webhook_url` before restoring current live secrets.
    4. Atomically copies the backup via `sqlite3.Connection.backup()`, ensures WAL & newer tables
       via `init_db(db_path)`, and bumps `_DB_VERSION`.
    """
    db_path = resolve_db_path(db_path)
    if not src_path or not os.path.isfile(src_path):
        raise FileNotFoundError(f"Backup file '{source_label or src_path}' not found.")
    if db_path and os.path.abspath(src_path) == os.path.abspath(db_path):
        raise ValueError("Cannot restore a database onto itself.")

    with open(src_path, "rb") as fh:
        header = fh.read(16)
    if header != b"SQLite format 3\x00":
        raise ValueError("Uploaded file is not a valid SQLite 3 database.")

    required_cols = {
        "activities": {"activity_id", "activity_date", "payload"},
        "wellness": {"day", "payload"},
        "settings": {"key", "value"},
    }
    optional_cols = {
        "prescriptions": {"day", "payload"},
        "races": {"race_id", "payload"},
        "race_courses": {"race_id", "payload"},
        "daily_plans": {"day", "payload"},
        "pace_curves": {"window_days", "duration_sec", "distance_m", "fetched_date"},
        "hr_curves": {"window_days", "duration_sec", "bpm", "fetched_date"},
        "activity_streams": {"activity_id", "activity_date", "status", "payload", "fetched_date"},
    }
    try:
        chk = sqlite3.connect(_sqlite_ro_uri(src_path), uri=True, timeout=10.0)
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Invalid or corrupted SQLite database: {exc}") from exc
    try:
        chk.execute("PRAGMA trusted_schema=OFF;")
        unsafe_objs = chk.execute(
            "SELECT type, name FROM sqlite_master WHERE type IN ('trigger', 'view')"
        ).fetchall()
        if unsafe_objs:
            names = ", ".join(f"{t}:{n}" for t, n in unsafe_objs[:5])
            raise ValueError(f"Backup rejected: contains disallowed SQLite triggers/views ({names}).")
        integ = chk.execute("PRAGMA integrity_check;").fetchone()
        if not integ or str(integ[0]).lower() != "ok":
            raise ValueError(f"Backup failed integrity check: {integ}")
        tables = {r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        required = set(required_cols.keys())
        if not required.issubset(tables):
            raise ValueError(f"Backup missing required tables: {sorted(required - tables)}")
        for tbl, cols in required_cols.items():
            present = {str(r[1]) for r in chk.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if not cols.issubset(present):
                raise ValueError(f"Backup table '{tbl}' missing required columns: {sorted(cols - present)}")
        for opt_tbl, cols in optional_cols.items():
            if opt_tbl in tables:
                present = {str(r[1]) for r in chk.execute(f"PRAGMA table_info({opt_tbl})").fetchall()}
                if not cols.issubset(present):
                    raise ValueError(f"Backup table '{opt_tbl}' missing required columns: {sorted(cols - present)}")
        # Validate JSON rows BEFORE swapping/backing up over the live DB
        _validate_json_column(chk, "activities", "payload", required_dict=True)
        _validate_json_column(chk, "wellness", "payload", required_dict=True)
        _validate_json_column(chk, "settings", "value", required_dict=False)
        for opt_tbl in ("prescriptions", "races", "race_courses", "daily_plans", "activity_streams"):
            if opt_tbl in tables:
                _validate_json_column(chk, opt_tbl, "payload", required_dict=True)
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Invalid or corrupted SQLite database: {exc}") from exc
    finally:
        chk.close()

    bdir_abs = os.path.abspath(backup_dir)
    # Preserve live secrets before overwriting
    preserved_secrets = {}
    safety_path = None
    if db_path and os.path.exists(db_path) and os.path.getsize(db_path) > 0:
        try:
            live_settings = load_settings(db_path)
        except sqlite3.OperationalError:
            live_settings = {}
        for sk in ("intervals_api_key", "notification_webhook_url"):
            if live_settings.get(sk):
                preserved_secrets[sk] = live_settings[sk]
        safety_path = create_rolling_backup(bdir_abs, keep=4, prefix="pre-restore", db_path=db_path)

    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    src_conn = sqlite3.connect(_sqlite_ro_uri(src_path), uri=True, timeout=15.0)
    dst_conn = get_conn(db_path)
    try:
        src_conn.execute("PRAGMA trusted_schema=OFF;")
        src_conn.backup(dst_conn)
        dst_conn.execute("PRAGMA trusted_schema=OFF;")
        restored_tables = [
            str(r[0])
            for r in dst_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        for tbl in restored_tables:
            if tbl.startswith("sqlite_") or tbl in _RESTORE_TABLE_ALLOWLIST:
                continue
            safe_tbl = tbl.replace('"', '""')
            dst_conn.execute(f'DROP TABLE IF EXISTS "{safe_tbl}"')
        # Unconditionally scrub secrets imported from the uploaded DB before re-inserting live secrets
        dst_conn.execute(
            "DELETE FROM settings WHERE key IN ('intervals_api_key', 'notification_webhook_url')"
        )
        if preserved_secrets:
            for sk, sv in preserved_secrets.items():
                dst_conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (sk, json.dumps(sv)),
                )
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()

    init_db(db_path)
    _bump_db_version()
    return {
        "restored_from": source_label or os.path.basename(src_path),
        "safety_backup": os.path.basename(safety_path) if safety_path else None,
        "counts": inspect_sqlite_counts(db_path),
    }


def restore_sqlite_backup(
    backup_filename: str,
    backup_dir: str,
    db_path: Optional[str] = None,
) -> dict:
    """
    Safely restores a rolling SQLite backup into `db_path`:
    1. Rejects path traversal; resolves strictly inside `backup_dir`.
    2. Delegates validation, safety snapshot, secret preservation, and atomic copy to `restore_sqlite_from_path`.
    """
    db_path = resolve_db_path(db_path)
    clean_name = os.path.basename(str(backup_filename or "").strip())
    if not clean_name or clean_name != str(backup_filename or "").strip() or not clean_name.endswith(".db"):
        raise ValueError("Invalid backup filename.")
    bdir_abs = os.path.realpath(backup_dir)
    src_path = os.path.realpath(os.path.join(bdir_abs, clean_name))
    if not src_path.startswith(bdir_abs + os.sep) or not os.path.isfile(src_path):
        raise FileNotFoundError(f"Backup file '{clean_name}' not found.")
    return restore_sqlite_from_path(src_path, backup_dir=bdir_abs, db_path=db_path, source_label=clean_name)

def create_rolling_backup(
    backup_dir: str,
    keep: int = 4,
    prefix: str = "backup",
    db_path: Optional[str] = None,
) -> Optional[str]:
    """Writes a timestamped atomic SQLite backup (via .tmp + os.replace) and prunes oldest backups beyond `keep`."""
    db_path = resolve_db_path(db_path)
    if not db_path or not os.path.exists(db_path):
        return None
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    fname = f"{prefix}-{stamp}-{uuid.uuid4().hex[:6]}.db"
    dest_path = os.path.join(backup_dir, fname)
    tmp_path = dest_path + ".tmp"
    try:
        create_sqlite_backup(tmp_path, db_path=db_path)
        os.replace(tmp_path, dest_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
    keep_n = max(1, int(keep))
    entries = []
    for f in os.listdir(backup_dir):
        if f.startswith(f"{prefix}-") and f.endswith(".db"):
            p = os.path.join(backup_dir, f)
            try:
                entries.append((os.path.getmtime(p), f, p))
            except OSError:
                continue
    entries.sort(key=lambda item: (item[0], item[1]))
    while len(entries) > keep_n:
        _, _, oldest = entries.pop(0)
        try:
            os.remove(oldest)
        except OSError:
            pass
    return dest_path

_SEED_ACT_RE = re.compile(r"^act_\d+_(ride|str|thr|easy|long)$")
_SEED_RACE_IDS = {"r1", "r2", "r3"}

def has_only_seed_data(db_path: Optional[str] = None) -> bool:
    """Returns True if the database contains only synthetic seed records (no user/synced data)."""
    db_path = resolve_db_path(db_path)
    if not db_path or not os.path.exists(db_path):
        return False
    conn = get_conn(db_path)
    try:
        act_ids = [r["activity_id"] for r in conn.execute("SELECT activity_id FROM activities").fetchall()]
        race_ids = [r["race_id"] for r in conn.execute("SELECT race_id FROM races").fetchall()]
        rx_cnt = conn.execute("SELECT COUNT(*) FROM prescriptions").fetchone()[0]
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()
    if rx_cnt > 0:
        return False
    if not act_ids:
        return False
    if not all(_SEED_ACT_RE.match(aid or "") for aid in act_ids):
        return False
    if any(rid not in _SEED_RACE_IDS for rid in race_ids):
        return False
    return True

def replace_all_training_data(
    activities: List[ActivityIn],
    wellness: List[WellnessDay],
    db_path: Optional[str] = None,
    clear_seed_races: bool = False,
) -> Tuple[int, int]:
    """Atomically replaces activities, wellness, and pace_curves in a single BEGIN IMMEDIATE transaction."""
    db_path = resolve_db_path(db_path)
    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        cur.execute("DELETE FROM activities")
        cur.execute("DELETE FROM wellness")
        cur.execute("DELETE FROM pace_curves")
        cur.execute("DELETE FROM hr_curves")
        cur.execute("DELETE FROM activity_streams")
        cur.execute("DELETE FROM daily_plans")
        if clear_seed_races:
            cur.execute("DELETE FROM races WHERE race_id IN ('r1', 'r2', 'r3')")
            cur.execute("DELETE FROM prescriptions")
        n_act = _upsert_activities_cur(cur, activities, overwrite_feedback=False)
        n_well = _upsert_wellness_cur(cur, wellness, overwrite_tags=False)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _bump_db_version()
    return n_act, n_well

def seed_realistic_dataset(db_path: Optional[str] = None, days: int = 730) -> Tuple[int, int]:
    db_path = resolve_db_path(db_path)
    rng = random.Random(42)
    end_day = date.today()
    start_day = end_day - timedelta(days=days - 1)

    wellness_list: List[WellnessDay] = []
    act_list: List[ActivityIn] = []

    strain_windows = {140, 290, 445, 610, 695}
    injury_start, injury_end = 360, 380

    for i in range(days):
        d = start_day + timedelta(days=i)
        dow = d.weekday()

        in_strain = any(sw <= i <= sw + 4 for sw in strain_windows)
        is_outcome_day = any(i == sw + 3 or i == sw + 4 for sw in strain_windows)

        if 520 <= i <= 525:
            wellness_list.append(WellnessDay(day=d, hrv_rmssd=None, rhr=None, sleep_hours=None, state_tag="NORMAL"))
        elif injury_start <= i <= injury_end:
            wellness_list.append(WellnessDay(
                day=d, hrv_rmssd=round(62 + rng.gauss(0, 3.5), 1), rhr=round(50 + rng.gauss(0, 1.2), 1),
                sleep_hours=round(7.6 + rng.gauss(0, 0.4), 1), state_tag="INJURY", notes="Calf strain rehab"
            ))
        else:
            hrv_base = 65.0 + 4.0 * math.sin(i / 45.0)
            rhr_base = 48.0 - 1.5 * math.sin(i / 45.0)
            if in_strain:
                hrv_val = round(hrv_base - rng.uniform(11.0, 17.0) + rng.gauss(0, 5.0), 1)
                rhr_val = round(rhr_base + rng.uniform(4.0, 7.0), 1)
                sleep_val = round(rng.uniform(5.4, 6.4), 1)
            else:
                hrv_val = round(hrv_base + rng.gauss(0, 4.0), 1)
                rhr_val = round(rhr_base + rng.gauss(0, 1.3), 1)
                sleep_val = round(7.4 + rng.gauss(0, 0.6), 1)
            wellness_list.append(WellnessDay(
                day=d, hrv_rmssd=max(25.0, hrv_val), rhr=max(38.0, rhr_val),
                sleep_hours=max(4.0, sleep_val), state_tag="NORMAL"
            ))

        if injury_start <= i <= injury_end:
            if dow in (2, 5):
                act_list.append(ActivityIn(
                    activity_id=f"act_{i}_ride", activity_date=d, sport_type="Ride", name="Rehab Zone 2 Bike",
                    duration_min=45.0, distance_km=22.0, avg_hr=132.0, max_hr=148.0, raw_tss=36.0, rpe=4.0, expected_rpe=4.0
                ))
            continue

        return_scale = 0.45 if (injury_end < i <= injury_end + 14) else 1.0

        if dow == 0:
            act_list.append(ActivityIn(
                activity_id=f"act_{i}_str", activity_date=d, sport_type="WeightTraining", name="Lower Body Strength",
                duration_min=45.0, distance_km=0.0, avg_hr=118.0, max_hr=145.0, raw_tss=38.0, rpe=6.0, expected_rpe=6.0
            ))
        elif dow == 1:
            dist = round(11.0 * return_scale, 1)
            act_list.append(ActivityIn(
                activity_id=f"act_{i}_thr", activity_date=d, sport_type="Run", name="Threshold Cruise 4x8m",
                duration_min=round(50.0 * return_scale, 1), distance_km=dist, elevation_gain_m=60.0, elevation_loss_m=60.0,
                avg_hr=169.0 + (4.0 if in_strain else 0.0), max_hr=182.0, avg_cadence=178.0,
                avg_pace_sec_km=256.0, gap_sec_km=253.0, max_speed_ms=4.6, raw_tss=round(74.0 * return_scale, 1),
                pa_hr_decoupling=6.8, is_interval_or_race=True,
                rpe=9.0 if is_outcome_day else 7.0, expected_rpe=7.0, failed_workout=is_outcome_day
            ))
        elif dow in (2, 4):
            is_cadence_lock = (dow == 2 and (i // 7) % 12 == 3)
            dist = round(9.5 * return_scale, 1)
            act_list.append(ActivityIn(
                activity_id=f"act_{i}_easy", activity_date=d, sport_type="Run", name="Easy Aerobic Run",
                duration_min=round(52.0 * return_scale, 1), distance_km=dist, elevation_gain_m=55.0, elevation_loss_m=55.0,
                avg_hr=177.0 if is_cadence_lock else (143.0 + rng.gauss(0, 2.5)),
                max_hr=186.0 if is_cadence_lock else 156.0, avg_cadence=176.0,
                avg_pace_sec_km=325.0, gap_sec_km=320.0, max_speed_ms=3.8,
                raw_tss=96.0 if is_cadence_lock else round(46.0 * return_scale, 1),
                pa_hr_decoupling=6.4 if in_strain else round(rng.uniform(1.5, 4.1), 1),
                is_interval_or_race=False,
                rpe=7.5 if is_outcome_day else 4.0, expected_rpe=4.0, failed_workout=False
            ))
        elif dow == 3:
            act_list.append(ActivityIn(
                activity_id=f"act_{i}_ride", activity_date=d, sport_type="Ride", name="Endurance Bike",
                duration_min=65.0, distance_km=32.0, avg_hr=138.0, max_hr=158.0, raw_tss=54.0, rpe=5.0, expected_rpe=5.0
            ))
        elif dow == 5:
            is_trail = (i % 21 == 5)
            dist = round((18.0 if not is_trail else 16.0) * return_scale, 1)
            elev = 420.0 if is_trail else 110.0
            act_list.append(ActivityIn(
                activity_id=f"act_{i}_long", activity_date=d,
                sport_type="TrailRun" if is_trail else "Run",
                name="Hilly Trail Long Run" if is_trail else "Aerobic Long Run",
                duration_min=round((100.0 if not is_trail else 108.0) * return_scale, 1),
                distance_km=dist, elevation_gain_m=elev, elevation_loss_m=elev,
                avg_hr=151.0, max_hr=169.0, avg_cadence=171.0,
                avg_pace_sec_km=335.0 if not is_trail else 390.0, gap_sec_km=322.0, max_speed_ms=4.1,
                raw_tss=round(92.0 * return_scale, 1),
                pa_hr_decoupling=8.2 if is_trail else (6.1 if in_strain else 3.2),
                is_interval_or_race=False,
                rpe=8.5 if is_outcome_day else 6.0, expected_rpe=6.0, failed_workout=is_outcome_day
            ))

    init_db(db_path)
    n_act = save_activities(act_list, db_path)
    n_well = save_wellness(wellness_list, db_path)

    save_races([
        RaceGoal(race_id="r1", name="Spring 21.1 km Half Marathon", race_date=end_day + timedelta(weeks=12), distance_km=21.1, priority="B"),
        RaceGoal(race_id="r2", name="City Marathon (A-Race)", race_date=end_day + timedelta(weeks=24), distance_km=42.2, priority="A"),
        RaceGoal(race_id="r3", name="Autumn 50 km Ultra", race_date=end_day + timedelta(weeks=44), distance_km=50.0, priority="A"),
    ], db_path)
    return n_act, n_well
