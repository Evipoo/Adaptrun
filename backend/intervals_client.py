import base64
import csv
import hashlib
import http.client
import io
import json
import logging
import math
import re
import statistics
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple
from .models import ActivityIn, WellnessDay, RaceGoal, name_has, STRICT_EASY_NAME_TOKENS, strip_phase_tag, VALID_STATE_TAGS, VALID_RUN_SPORTS, is_lthr_calibration_name

logger = logging.getLogger("runbug.intervals")


class IntervalsAPIError(Exception):
    """Structured error raised for Intervals.icu HTTP, auth, or network failures."""
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def _parse_zone_times(raw_zones) -> Optional[dict]:
    """
    Converts Intervals.icu zone-seconds array [z1_s, z2_s, z3_s, z4_s, z5a_s, z5b_s, z5c_s, ...]
    to a 5-zone minutes dict. Aggregates 7-zone Friel sub-zones (Z5a/Z5b/Z5c, indices 4+) into Z5
    so high-intensity time is never dropped.
    """
    if not raw_zones or not isinstance(raw_zones, list):
        return None
    out = {}
    for idx in range(1, min(5, len(raw_zones) + 1)):
        try:
            out[f"Z{idx}"] = round(float(raw_zones[idx - 1] or 0.0) / 60.0, 2)
        except (ValueError, TypeError):
            out[f"Z{idx}"] = 0.0
    if len(raw_zones) >= 5:
        z5_sec = 0.0
        for sec in raw_zones[4:]:
            try:
                z5_sec += float(sec or 0.0)
            except (ValueError, TypeError):
                pass
        out["Z5"] = round(z5_sec / 60.0, 2)
    return out if any(v > 0 for v in out.values()) else None


def _convert_gap_to_sec_km(raw_gap, fallback_pace_sec_km: Optional[float]) -> Optional[float]:
    """
    Intervals.icu returns `gap` as speed in m/s (e.g., 3.85 m/s).
    Converts m/s -> sec/km (1000 / gap) when in plausible speed range (0.5..15.0 m/s).
    If already in sec/km (>= 120), keeps it as-is.
    """
    if raw_gap is None:
        return fallback_pace_sec_km
    try:
        val = float(raw_gap)
    except (ValueError, TypeError):
        return fallback_pace_sec_km
    if val <= 0:
        return fallback_pace_sec_km
    if 0.5 <= val <= 15.0:
        return round(1000.0 / val, 1)
    if 120.0 <= val <= 1200.0:
        return round(val, 1)
    return fallback_pace_sec_km


def _safe_float(val) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None



def parse_best_efforts(a: dict) -> Optional[List[dict]]:
    """
    Extracts embedded sustained pace/distance best efforts (2.5m..35m) from Intervals.icu
    activity JSON (`best_efforts`, `icu_best_efforts`, `pace_curve`, `icu_intervals`, or `laps`).
    Enables true 2-parameter hyperbolic CS + D' fitting even when distance runners do not
    log standalone 3-5 minute activities.
    """
    if not isinstance(a, dict):
        return None

    efforts: List[dict] = []
    seen = set()

    def _add_effort(dur_s: Optional[float], dist_m: Optional[float], speed_ms: Optional[float] = None):
        if dur_s is None or dur_s < 150.0 or dur_s > 2100.0:
            return
        if dist_m is None or dist_m <= 0:
            if speed_ms is not None and 1.5 <= speed_ms <= 7.5:
                dist_m = speed_ms * dur_s
            else:
                return
        if dist_m < 200.0:
            return
        implied_ms = dist_m / dur_s
        if not (1.8 <= implied_ms <= 7.5):
            return
        key = (int(round(dur_s)), int(round(dist_m)))
        if key in seen:
            return
        seen.add(key)
        efforts.append({"duration_sec": round(float(dur_s), 1), "distance_m": round(float(dist_m), 1)})

    # 1. Explicit best-effort / pace-curve arrays
    for field_name in ("best_efforts", "icu_best_efforts", "pace_curve"):
        raw_list = a.get(field_name)
        if not isinstance(raw_list, list):
            continue
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            dur_s = _safe_float(
                item.get("duration_sec") or item.get("secs") or item.get("duration")
                or item.get("moving_time") or item.get("elapsed_time")
            )
            dist_m = _safe_float(item.get("distance_m") or item.get("meters") or item.get("distance"))
            spd_ms = _safe_float(item.get("speed") or item.get("average_speed") or item.get("gap"))
            _add_effort(dur_s, dist_m, spd_ms)

    # 2. Embedded WORK intervals / laps inside longer runs
    for field_name in ("icu_intervals", "laps"):
        raw_list = a.get(field_name)
        if not isinstance(raw_list, list):
            continue
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            itype = str(item.get("type") or "").strip().upper()
            if itype in ("RECOVERY", "REST", "WARMUP", "COOLDOWN"):
                continue
            dur_s = _safe_float(item.get("moving_time") or item.get("elapsed_time") or item.get("duration"))
            dist_m = _safe_float(item.get("distance"))
            spd_ms = _safe_float(item.get("gap") or item.get("average_speed") or item.get("speed"))
            _add_effort(dur_s, dist_m, spd_ms)

    return efforts if efforts else None


def parse_work_reps(a: dict, is_quality: bool) -> Optional[List[dict]]:
    """
    Extracts compact Work Rep summaries from Intervals.icu `icu_intervals` for quality sessions
    (`type == 'WORK'`, >= 20s, at least 2 reps). Omitted for non-quality runs to prevent
    watch auto-laps from polluting SQLite storage or false-triggering Rep-Split Debriefs.
    """
    if not is_quality or not isinstance(a, dict):
        return None
    raw_ivs = a.get("icu_intervals")
    if not isinstance(raw_ivs, list):
        return None
    reps: List[dict] = []
    for item in raw_ivs:
        if not isinstance(item, dict):
            continue
        itype = str(item.get("type") or "").strip().upper()
        if itype != "WORK":
            continue
        dur_s = _safe_float(item.get("moving_time") or item.get("elapsed_time") or item.get("duration"))
        if dur_s is None or dur_s < 20.0:
            continue
        dist_m = _safe_float(item.get("distance"))
        avg_spd = _safe_float(item.get("average_speed") or item.get("speed"))
        if (dist_m is None or dist_m <= 0) and avg_spd is not None and 1.2 <= avg_spd <= 8.5:
            dist_m = avg_spd * dur_s
        pace_s = None
        if dist_m is not None and dist_m >= 30.0:
            implied_spd = dist_m / dur_s
            if 1.2 <= implied_spd <= 8.5:
                pace_s = round(1000.0 / implied_spd, 1)
        elif avg_spd is not None and 1.2 <= avg_spd <= 8.5:
            pace_s = round(1000.0 / avg_spd, 1)
        gap_s = _convert_gap_to_sec_km(item.get("gap"), pace_s)
        hr_val = _safe_float(item.get("average_heartrate") or item.get("avg_hr"))
        if hr_val is not None and not (60.0 <= hr_val <= 230.0):
            hr_val = None
        reps.append({
            "rep": len(reps) + 1,
            "duration_sec": round(float(dur_s), 1),
            "distance_m": round(float(dist_m), 1) if dist_m is not None else None,
            "pace_sec_km": pace_s,
            "gap_sec_km": gap_s,
            "avg_hr": int(round(hr_val)) if hr_val is not None else None,
        })
        if len(reps) >= 30:
            break
    return reps if len(reps) >= 2 else None

_LOCAL_START_HOUR_RE = re.compile(r"(?:^|[T\s])(\d{1,2}):\d{2}")
_INTERVAL_REP_RE = re.compile(r"\b\d+\s*[x×]\s*\d+(?:\.\d+)?\s*(?:k|km|m|mi|min|s|sec)?\b", re.IGNORECASE)
_QUALITY_KEYWORDS = (
    "race", "interval", "threshold", "vo2", "track", "tempo",
    "time trial", "fartlek", "hill rep", "repeats", "speedwork",
    "sustained climb", "sustained road climb", "road climb",
    "downhill conditioning", "downhill eccentric",
)


def _classify_is_quality_or_race(name: str, is_race_flag: bool = False, work_iv_count: int = 0) -> bool:
    """Shared classifier identifying intervals, tempo/threshold, hill reps, races, and LTHR tests."""
    name_clean = strip_phase_tag(name).lower()
    easy_named = name_has(name_clean, *STRICT_EASY_NAME_TOKENS)
    return (
        bool(is_race_flag)
        or work_iv_count >= 2
        or (
            not easy_named
            and (name_has(name_clean, *_QUALITY_KEYWORDS) or bool(_INTERVAL_REP_RE.search(name_clean)))
        )
        or is_lthr_calibration_name(name_clean)
    )


def _parse_local_start_hour(start_local: Optional[str]) -> Optional[int]:
    """Extracts the local start hour (0-23) from an ISO or space-separated timestamp; None when absent."""
    s = str(start_local or "").strip()
    if not s:
        return None
    m = _LOCAL_START_HOUR_RE.search(s)
    if not m:
        return None
    hr = int(m.group(1))
    return hr if 0 <= hr <= 23 else None

def parse_intervals_activity(a: dict) -> Optional[ActivityIn]:
    """Safely parses one Intervals.icu JSON activity dict, skipping Strava-only stubs lacking dates."""
    if not isinstance(a, dict):
        return None
    start_local = a.get("start_date_local")
    if not start_local or not isinstance(start_local, str) or len(start_local) < 10:
        return None
    try:
        d = date.fromisoformat(start_local[:10])
    except ValueError:
        return None

    act_id = str(a.get("id") or "").strip()
    if not act_id:
        return None

    start_hour = _parse_local_start_hour(start_local)

    note_l = str(a.get("_note") or "").lower()
    if "strava" in note_l or "not available" in note_l:
        return None

    moving_s = _safe_float(a.get("moving_time")) or _safe_float(a.get("elapsed_time")) or 0.0
    dur_min = moving_s / 60.0
    dist_m = _safe_float(a.get("distance")) or 0.0
    dist_km = dist_m / 1000.0
    if moving_s <= 0 and dist_m <= 0 and _safe_float(a.get("icu_training_load")) is None:
        return None

    avg_pace = (dur_min * 60.0 / dist_km) if (dist_km > 0.1 and dur_min > 0) else None
    gap_sec_km = _convert_gap_to_sec_km(a.get("gap"), round(avg_pace, 1) if avg_pace else None)

    raw_cad = _safe_float(a.get("average_cadence"))
    if raw_cad is not None and 0 < raw_cad < 120:
        avg_cadence = round(raw_cad * 2.0, 1)
    else:
        avg_cadence = raw_cad

    elev_gain = _safe_float(a.get("total_elevation_gain")) or 0.0
    elev_loss = _safe_float(a.get("total_elevation_loss"))
    if elev_loss is None:
        elev_loss = elev_gain

    act_name = str(a.get("name") or "Intervals Activity")
    raw_ivs = a.get("icu_intervals")
    work_iv_count = sum(
        1 for iv in (raw_ivs if isinstance(raw_ivs, list) else [])
        if isinstance(iv, dict) and str(iv.get("type") or "").strip().upper() == "WORK"
    )
    is_quality_or_race = _classify_is_quality_or_race(
        act_name,
        is_race_flag=bool(a.get("race")),
        work_iv_count=work_iv_count,
    )

    raw_gear = a.get("gear")
    gear_id = None
    gear_name = None
    if isinstance(raw_gear, dict):
        gid_val = str(raw_gear.get("id") or "").strip()
        gname_val = str(raw_gear.get("name") or raw_gear.get("nickname") or "").strip()
        gear_id = gid_val or None
        gear_name = gname_val or None
    elif isinstance(raw_gear, str) and raw_gear.strip():
        gear_name = raw_gear.strip()
    if not gear_id:
        gid_top = str(a.get("gear_id") or "").strip()
        if gid_top:
            gear_id = gid_top
    if not gear_name:
        gname_top = str(a.get("gear_name") or "").strip()
        if gname_top:
            gear_name = gname_top

    raw_latlng = a.get("start_latlng")
    start_lat: Optional[float] = None
    start_lon: Optional[float] = None
    if isinstance(raw_latlng, (list, tuple)) and len(raw_latlng) >= 2:
        la = _safe_float(raw_latlng[0])
        lo = _safe_float(raw_latlng[1])
        if (
            la is not None
            and lo is not None
            and -90.0 <= la <= 90.0
            and -180.0 <= lo <= 180.0
            and (la != 0.0 or lo != 0.0)
        ):
            start_lat = round(la, 5)
            start_lon = round(lo, 5)

    return ActivityIn(
        activity_id=act_id,
        activity_date=d,
        sport_type=str(a.get("type") or "Run"),
        name=act_name,
        duration_min=round(dur_min, 1),
        distance_km=round(dist_km, 2),
        elevation_gain_m=elev_gain,
        elevation_loss_m=elev_loss,
        avg_hr=_safe_float(a.get("average_heartrate")),
        max_hr=_safe_float(a.get("max_heartrate")),
        avg_cadence=avg_cadence,
        avg_pace_sec_km=round(avg_pace, 1) if avg_pace else None,
        gap_sec_km=gap_sec_km,
        max_speed_ms=_safe_float(a.get("max_speed")),
        raw_tss=_safe_float(a.get("icu_training_load")),
        hr_load=_safe_float(a.get("hr_load")),
        pace_load=_safe_float(a.get("pace_load")),
        power_load=_safe_float(a.get("power_load")),
        efficiency_factor=_safe_float(a.get("icu_efficiency_factor")),
        avg_altitude_m=_safe_float(a.get("average_altitude")),
        pa_hr_decoupling=_safe_float(a.get("decoupling")),
        is_interval_or_race=is_quality_or_race,
        time_in_zones_min=_parse_zone_times(a.get("icu_hr_zone_times")) or _parse_zone_times(a.get("icu_pace_zone_times")),
        best_efforts=parse_best_efforts(a),
        work_reps=parse_work_reps(a, is_quality_or_race),
        rpe=_safe_float(a.get("icu_rpe")),
        temp_c=(
            round(t_raw, 1)
            if (t_raw := _safe_float(a.get("average_weather_temp"))) is not None
            and -30.0 <= t_raw <= 55.0
            else None
        ),
        dew_point_c=(
            round(dp_raw, 1)
            if (dp_raw := _safe_float(a.get("dew_point") if a.get("dew_point") is not None else a.get("average_weather_dew_point"))) is not None
            and -30.0 <= dp_raw <= 35.0
            else None
        ),
        start_lat=start_lat,
        start_lon=start_lon,
        start_hour=start_hour,
        gear_id=gear_id,
        gear_name=gear_name,
    )


def parse_athlete_hr_profile(athlete_json: dict) -> dict:
    """
    Extracts Run LTHR, Max HR, Resting HR, weight, and Run sportSettings ID from Intervals.icu GET /athlete/{id}.
    Prefers the exact 'Run' sportSettings entry, then TrailRun/VirtualRun, then generic/top-level values.
    """
    if not isinstance(athlete_json, dict):
        return {
            "lthr": None,
            "max_hr": None,
            "resting_hr": None,
            "weight_kg": None,
            "run_sport_settings_id": None,
            "intervals_hr_zones": None,
        }

    rhr = _safe_float(athlete_json.get("icu_resting_hr") or athlete_json.get("resting_hr"))
    wt_kg = _safe_float(athlete_json.get("icu_weight") or athlete_json.get("weight"))
    top_max = _safe_float(athlete_json.get("max_hr"))
    lthr = None
    max_hr = None
    run_sport_settings_id = None
    intervals_hr_zones = None

    settings_list = athlete_json.get("sportSettings") or athlete_json.get("sport_settings") or []
    if isinstance(settings_list, list):
        exact_run_entry = None
        other_run_entry = None
        fallback_entry = None
        for entry in settings_list:
            if not isinstance(entry, dict):
                continue
            types = [str(t).lower() for t in (entry.get("types") or [])]
            if "run" in types:
                exact_run_entry = entry
                break
            if other_run_entry is None and any(t in ("trailrun", "virtualrun") for t in types):
                other_run_entry = entry
            if fallback_entry is None and entry.get("lthr"):
                fallback_entry = entry
        # Exact `Run` profile wins over TrailRun/VirtualRun when several running profiles exist
        run_entry = exact_run_entry or other_run_entry

        if run_entry is not None:
            if run_entry.get("id") is not None:
                run_sport_settings_id = str(run_entry.get("id"))
            raw_hz = run_entry.get("hr_zones")
            if isinstance(raw_hz, list) and raw_hz:
                parsed_hz = [int(round(float(x))) for x in raw_hz if _safe_float(x) is not None]
                if parsed_hz:
                    intervals_hr_zones = parsed_hz

        chosen = run_entry or fallback_entry
        if chosen:
            lthr = _safe_float(chosen.get("lthr"))
            max_hr = _safe_float(chosen.get("max_hr"))

    if max_hr is None:
        max_hr = top_max

    return {
        "lthr": int(round(lthr)) if (lthr and 110 <= lthr <= 215) else None,
        "max_hr": int(round(max_hr)) if (max_hr and 130 <= max_hr <= 225) else None,
        "resting_hr": int(round(rhr)) if (rhr and 30 <= rhr <= 100) else None,
        "weight_kg": round(wt_kg, 1) if (wt_kg and 40.0 <= wt_kg <= 130.0) else None,
        "run_sport_settings_id": run_sport_settings_id,
        "intervals_hr_zones": intervals_hr_zones,
    }



def _is_wellness_flag_active(val) -> bool:
    """
    Returns True if an Intervals.icu sickness/injury field indicates an active condition
    on Intervals.icu's 1-4 scale (1=None/Healthy, 2=Niggle/Mild, 3=Poor/Sick, 4=Injured/Very Sick).
    """
    if val is None or isinstance(val, bool):
        return bool(val)
    if isinstance(val, (int, float)):
        return val >= 3
    s = str(val).strip().lower()
    if not s or s in ("0", "0.0", "1", "1.0", "2", "2.0", "false", "none", "null", "no", "normal", "healthy", "niggle", "mild"):
        return False
    try:
        return float(s) >= 3.0
    except ValueError:
        return True


def _is_wellness_niggle(val) -> bool:
    """
    Returns True if an Intervals.icu sickness/injury field indicates level 2 (Niggle/Mild)
    without crossing into active INJURY/ILLNESS (>= 3).
    """
    if val is None or isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        return val == 2
    s = str(val).strip().lower()
    if s in ("niggle", "mild"):
        return True
    try:
        return float(s) == 2.0
    except ValueError:
        return False


def parse_intervals_wellness_row(w: dict) -> Optional[WellnessDay]:
    """
    Parses one Intervals.icu wellness JSON dict into a WellnessDay.
    Maps Intervals.icu `injury` / `sickness` >= 3 to `INJURY` / `ILLNESS` state tags,
    while level 2 (Niggle/Mild) keeps `NORMAL` and records a note.
    """
    if not isinstance(w, dict) or not w.get("id"):
        return None
    try:
        w_day = date.fromisoformat(str(w["id"])[:10])
    except ValueError:
        return None

    sleep_s = _safe_float(w.get("sleepSecs"))
    state_tag = "NORMAL"
    notes_parts = []
    inj_raw = w.get("injury")
    sick_raw = w.get("sickness")
    if _is_wellness_flag_active(inj_raw):
        state_tag = "INJURY"
        notes_parts.append(f"Intervals.icu injury={inj_raw}")
    elif _is_wellness_niggle(inj_raw):
        notes_parts.append("Intervals.icu injury=2 (Niggle)")

    if _is_wellness_flag_active(sick_raw):
        if state_tag == "NORMAL":
            state_tag = "ILLNESS"
        notes_parts.append(f"Intervals.icu sickness={sick_raw}")
    elif _is_wellness_niggle(sick_raw):
        notes_parts.append("Intervals.icu sickness=2 (Mild)")

    raw_comment = str(w.get("comments") or w.get("notes") or "").strip()
    if raw_comment:
        notes_parts.append(raw_comment)

    def _safe_scale(val, hi: int = 4) -> Optional[int]:
        f = _safe_float(val)
        if f is None:
            return None
        iv = int(round(f))
        return iv if 1 <= iv <= hi else None

    raw_hrv = _safe_float(w.get("hrv"))
    raw_rhr = _safe_float(w.get("restingHR"))
    return WellnessDay(
        day=w_day,
        hrv_rmssd=raw_hrv if (raw_hrv is not None and raw_hrv > 0) else None,
        rhr=raw_rhr if (raw_rhr is not None and WELLNESS_RHR_MIN <= raw_rhr <= WELLNESS_RHR_MAX) else None,
        sleep_hours=round(sleep_s / 3600.0, 2) if sleep_s else None,
        feel=_safe_scale(w.get("feel"), hi=5),
        soreness=_safe_scale(w.get("soreness"), hi=4),
        fatigue=_safe_scale(w.get("fatigue"), hi=4),
        mood=_safe_scale(w.get("mood"), hi=4),
        sleep_quality=_safe_scale(w.get("sleepQuality") if w.get("sleepQuality") is not None else w.get("sleep_quality"), hi=4),
        state_tag=state_tag,
        notes=" | ".join(notes_parts),
    )


def parse_pace_curve_response(payload, fetched_date: Optional[str] = None) -> List[dict]:
    """
    Parses Intervals.icu GET /athlete/{id}/pace-curves JSON into normalized CS anchor points:
      [{"window_days": 90|365, "duration_sec": ..., "distance_m": ..., "fetched_date": ...,
        "activity_id": str|None, "activity_date": "YYYY-MM-DD"|None}]
    Supports both Intervals.icu `{list: [{id, secs: [...], values: [...], distance: [...]}]}`
    and `{curves: [...]}` schemas across 180s-1800s.
    """
    f_date = fetched_date or date.today().isoformat()
    raw_curves = []
    if isinstance(payload, dict):
        raw_curves = payload.get("list") or payload.get("curves") or []
    elif isinstance(payload, list):
        raw_curves = payload

    target_secs = (180, 240, 300, 480, 600, 900, 1200, 1500, 1800)
    points: List[dict] = []
    seen = set()

    def _extract_meta(curve: dict, idx: int, dur_s: float) -> Tuple[Optional[str], Optional[str]]:
        act_ids = curve.get("activity_id") or curve.get("activity_ids")
        act_dates = curve.get("activity_date") or curve.get("activity_dates") or curve.get("dates")
        act_map = curve.get("activities") if isinstance(curve.get("activities"), dict) else {}
        act_id: Optional[str] = None
        act_date: Optional[str] = None
        if isinstance(act_ids, list) and idx < len(act_ids) and act_ids[idx] is not None:
            act_id = str(act_ids[idx])
        elif isinstance(act_ids, dict):
            aid_v = act_ids.get(str(int(round(dur_s)))) or act_ids.get(idx)
            if aid_v is not None:
                act_id = str(aid_v)
        if isinstance(act_dates, list) and idx < len(act_dates) and act_dates[idx]:
            cand = str(act_dates[idx])[:10]
            if len(cand) == 10:
                act_date = cand
        elif isinstance(act_dates, dict):
            ad_v = act_dates.get(str(int(round(dur_s)))) or act_dates.get(idx)
            if ad_v and len(str(ad_v)[:10]) == 10:
                act_date = str(ad_v)[:10]
        if act_date is None and act_id and act_id in act_map and isinstance(act_map[act_id], dict):
            raw_d = act_map[act_id].get("start_date_local") or act_map[act_id].get("start_date") or act_map[act_id].get("date")
            if raw_d and len(str(raw_d)[:10]) == 10:
                act_date = str(raw_d)[:10]
        return act_id, act_date

    for curve in raw_curves:
        if not isinstance(curve, dict):
            continue
        cid = str(curve.get("id") or curve.get("label") or "90d").lower()
        win_days = 365 if ("365" in cid or "1y" in cid or "year" in cid or "all" in cid) else 90

        secs = curve.get("secs") or curve.get("times") or []
        raw_dists = curve.get("distance") or curve.get("distances")
        dists = raw_dists if isinstance(raw_dists, list) else []
        raw_vals = curve.get("values") or curve.get("speeds")
        vals = raw_vals if isinstance(raw_vals, list) else []

        # Schema A: secs + values (either meters or m/s) or dists + times
        if isinstance(secs, list) and secs:
            n = len(secs)
            for idx in range(n):
                dur_s = _safe_float(secs[idx])
                if dur_s is None or dur_s < 150.0 or dur_s > 2100.0:
                    continue
                dist_m = _safe_float(dists[idx]) if idx < len(dists) else None
                raw_v = vals[idx] if idx < len(vals) else None
                item_aid: Optional[str] = None
                item_ad: Optional[str] = None
                if isinstance(raw_v, dict):
                    if raw_v.get("activity_id") is not None:
                        item_aid = str(raw_v.get("activity_id"))
                    raw_d = raw_v.get("activity_date") or raw_v.get("start_date_local") or raw_v.get("date")
                    if raw_d and len(str(raw_d)[:10]) == 10:
                        item_ad = str(raw_d)[:10]
                    raw_v = raw_v.get("value")
                if dist_m is None and raw_v is not None:
                    v = _safe_float(raw_v)
                    if v is not None and v > 0:
                        # Values in m/s (1.5..8.0) vs meters (>= 200)
                        dist_m = (v * dur_s) if (1.5 <= v <= 8.0) else v
                if dist_m is None or dist_m < 200.0:
                    continue
                spd = dist_m / dur_s
                if not (1.8 <= spd <= 7.5):
                    continue
                # Keep representative anchor durations or closest match
                key = (win_days, int(round(dur_s)))
                if key in seen:
                    continue
                if n > 25 and not any(abs(dur_s - ts) <= 15.0 for ts in target_secs):
                    continue
                seen.add(key)
                m_aid, m_ad = _extract_meta(curve, idx, dur_s)
                points.append({
                    "window_days": win_days,
                    "duration_sec": round(dur_s, 1),
                    "distance_m": round(dist_m, 1),
                    "fetched_date": f_date,
                    "activity_id": item_aid or m_aid,
                    "activity_date": item_ad or m_ad,
                })
        elif isinstance(dists, list) and isinstance(vals, list) and dists and vals:
            # Intervals.icu sometimes returns distance[] (m) and values[] (seconds to cover distance)
            for idx, (d_raw, t_raw) in enumerate(zip(dists, vals)):
                dist_m = _safe_float(d_raw)
                dur_s = _safe_float(t_raw)
                if dist_m is None or dur_s is None or dur_s < 150.0 or dur_s > 2100.0 or dist_m < 200.0:
                    continue
                spd = dist_m / dur_s
                if not (1.8 <= spd <= 7.5):
                    continue
                key = (win_days, int(round(dur_s)))
                if key in seen:
                    continue
                seen.add(key)
                m_aid, m_ad = _extract_meta(curve, idx, dur_s)
                points.append({
                    "window_days": win_days,
                    "duration_sec": round(dur_s, 1),
                    "distance_m": round(dist_m, 1),
                    "fetched_date": f_date,
                    "activity_id": m_aid,
                    "activity_date": m_ad,
                })
    return points


def parse_hr_curve_response(payload, fetched_date: Optional[str] = None) -> List[dict]:
    """
    Parses Intervals.icu GET /athlete/{id}/hr-curves JSON into normalized HR Curve anchor points:
      [{"window_days": 90|365, "duration_sec": ..., "bpm": ..., "activity_id": ..., "fetched_date": ...}]
    Discards sub-12s optical HR spikes and constrains anchors to physiologically valid 80..230 bpm.
    """
    f_date = fetched_date or date.today().isoformat()
    raw_curves = []
    if isinstance(payload, dict):
        raw_curves = payload.get("list") or payload.get("curves") or []
    elif isinstance(payload, list):
        raw_curves = payload

    target_secs = (15, 30, 60, 180, 300, 600, 900, 1200, 1800, 2700, 3600)
    points: List[dict] = []
    seen = set()

    for curve in raw_curves:
        if not isinstance(curve, dict):
            continue
        cid = str(curve.get("id") or curve.get("label") or "90d").lower()
        win_days = 365 if ("365" in cid or "1y" in cid or "year" in cid or "all" in cid) else 90

        secs = curve.get("secs") or curve.get("times") or []
        vals = curve.get("values") or curve.get("bpm") or curve.get("heartrate") or []
        act_ids = curve.get("activity_id") or curve.get("activity_ids") or []
        if not isinstance(secs, list) or not isinstance(vals, list) or not secs or not vals:
            continue

        n = min(len(secs), len(vals))
        for idx in range(n):
            dur_s = _safe_float(secs[idx])
            if dur_s is None or dur_s < 12.0 or dur_s > 7200.0:
                continue
            raw_v = vals[idx]
            act_id = None
            if isinstance(raw_v, dict):
                bpm_v = _safe_float(raw_v.get("value") or raw_v.get("bpm") or raw_v.get("hr"))
                if raw_v.get("activity_id") is not None:
                    act_id = str(raw_v.get("activity_id"))
            else:
                bpm_v = _safe_float(raw_v)
            if bpm_v is None or not (80.0 <= bpm_v <= 230.0):
                continue
            if act_id is None:
                if isinstance(act_ids, list) and idx < len(act_ids) and act_ids[idx] is not None:
                    act_id = str(act_ids[idx])
                elif isinstance(act_ids, dict):
                    aid_map = act_ids.get(str(int(round(dur_s)))) or act_ids.get(idx)
                    if aid_map is not None:
                        act_id = str(aid_map)
            key = (win_days, int(round(dur_s)))
            if key in seen:
                continue
            if n > 30 and not any(abs(dur_s - ts) <= max(3.0, min(15.0, ts * 0.20)) for ts in target_secs):
                continue
            seen.add(key)
            points.append({
                "window_days": win_days,
                "duration_sec": round(dur_s, 1),
                "bpm": round(bpm_v, 1),
                "activity_id": act_id,
                "fetched_date": f_date,
            })
    return points


HR_STREAM_ALIASES = ("fixed_heartrate", "heartrate", "heart_rate", "hr")
HR_PHYS_MIN = 60.0   # Physiological HR bounds for stream ingestion (matches hr_zones.sanitize_hr_stream)
HR_PHYS_MAX = 230.0
WELLNESS_RHR_MIN = 25.0
WELLNESS_RHR_MAX = 120.0


def parse_activity_streams_response(payload) -> Optional[dict]:
    """
    Parses Intervals.icu GET /activity/{id}/streams.json into aligned numeric arrays:
      {"time": [...], "heartrate": [...], "velocity_smooth": [...], "grade_smooth": [...], ...}
    Supports both Intervals.icu list-of-objects (`[{"type": "heartrate", "data": [...]}]`)
    and dict-of-arrays (`{"time": [...], "heartrate": [...]}`) schemas.
    """
    raw_map: Dict[str, list] = {}
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            stype = str(item.get("type") or item.get("name") or "").strip().lower()
            sdata = item.get("data")
            if stype and isinstance(sdata, list):
                raw_map[stype] = sdata
    elif isinstance(payload, dict):
        for k, v in payload.items():
            if isinstance(v, list):
                raw_map[str(k).strip().lower()] = v
            elif isinstance(v, dict) and isinstance(v.get("data"), list):
                raw_map[str(k).strip().lower()] = v["data"]
    else:
        return None

    # First HR channel (corrected `fixed_heartrate` preferred) carrying >= 30 physiological samples;
    # an empty/garbage raw `heartrate` falls through to the next alias.
    hr_key = None
    for alias in HR_STREAM_ALIASES:
        cand = raw_map.get(alias)
        if not isinstance(cand, list) or not cand:
            continue
        valid_hr_count = sum(1 for x in cand if (v := _safe_float(x)) is not None and HR_PHYS_MIN <= v <= HR_PHYS_MAX)
        if valid_hr_count >= 30:
            hr_key = alias
            break
    if hr_key is None:
        return None
    hr_raw = raw_map[hr_key]

    t_raw = raw_map.get("time")
    n = len(hr_raw)
    if isinstance(t_raw, list) and t_raw:
        n = min(n, len(t_raw))
        time_arr = []
        last_t = 0.0
        for idx in range(n):
            tv = _safe_float(t_raw[idx])
            if tv is None or tv < 0:
                tv = last_t + 1.0 if idx > 0 else 0.0
            last_t = tv
            time_arr.append(round(tv, 1))
    else:
        time_arr = [float(i) for i in range(n)]

    def _clean_arr(key_aliases: tuple, lo: Optional[float] = None, hi: Optional[float] = None, ndigits: int = 2) -> Optional[list]:
        src = None
        for alias in key_aliases:
            if isinstance(raw_map.get(alias), list):
                src = raw_map[alias]
                break
        if src is None:
            return None
        out = []
        for idx in range(n):
            v = _safe_float(src[idx]) if idx < len(src) else None
            if v is not None and lo is not None and v < lo:
                v = None
            if v is not None and hi is not None and v > hi:
                v = None
            out.append(round(v, ndigits) if v is not None else None)
        return out

    hr_arr = _clean_arr((hr_key,), lo=HR_PHYS_MIN, hi=HR_PHYS_MAX, ndigits=1)
    vel_arr = _clean_arr(("velocity_smooth", "velocity"), lo=0.0, hi=12.0, ndigits=2)
    grade_arr = _clean_arr(("grade_smooth", "grade"), lo=-45.0, hi=45.0, ndigits=1)
    cad_arr = _clean_arr(("cadence",), lo=0.0, hi=260.0, ndigits=1)
    gap_arr = _clean_arr(("gap", "ga_velocity"), lo=0.0, hi=12.0, ndigits=2)

    if cad_arr is not None:
        pos_cad = [c for c in cad_arr if c is not None and c > 20.0]
        if pos_cad:
            pos_sorted = sorted(pos_cad)
            med_cad = pos_sorted[len(pos_sorted) // 2]
            if 0.0 < med_cad < 120.0:
                cad_arr = [round(c * 2.0, 1) if (c is not None and c > 0.0) else c for c in cad_arr]

    out = {"time": time_arr, "heartrate": hr_arr}
    if vel_arr is not None:
        out["velocity_smooth"] = vel_arr
    if grade_arr is not None:
        out["grade_smooth"] = grade_arr
    if cad_arr is not None:
        out["cadence"] = cad_arr
    if gap_arr is not None:
        out["gap"] = gap_arr
    return out


def compact_activity_stream(stream_dict: dict, target_step_sec: int = 5) -> dict:
    """
    Downsamples long 1 Hz streams (> 900 samples) into compact fixed-step buckets (default 5s),
    scrubbing out-of-range HR and transient optical spikes first and storing the bucket median HR,
    so 180 days of SQLite stream storage remains tiny while preserving >= 15s sustained HR
    and half-split Pa:Hr Decoupling precision.
    """
    time_arr = stream_dict.get("time") or []
    hr_arr = stream_dict.get("heartrate") or []
    n = min(len(time_arr), len(hr_arr))
    if n == 0:
        return dict(stream_dict)

    if n <= 900 or target_step_sec <= 1:
        step = 1
        if n >= 2:
            diffs = [time_arr[i] - time_arr[i - 1] for i in range(1, min(n, 30)) if time_arr[i] > time_arr[i - 1]]
            if diffs:
                diffs.sort()
                step = max(1, int(round(diffs[len(diffs) // 2])))
        out = {
            "sample_step_sec": step,
            "time": [int(round(t)) for t in time_arr[:n]],
            "heartrate": [round(h, 1) if h is not None else None for h in hr_arr[:n]],
        }
        for k, digits in (("velocity_smooth", 2), ("grade_smooth", 1), ("cadence", 0), ("gap", 2)):
            arr = stream_dict.get(k)
            if isinstance(arr, list):
                out[k] = [
                    (int(round(arr[i])) if digits == 0 else round(arr[i], digits))
                    if (i < len(arr) and arr[i] is not None) else None
                    for i in range(n)
                ]
        return out

    # Scrub 1 Hz out-of-range values & transient optical spikes BEFORE bucketing (raw samples are discarded)
    from .hr_zones import scrub_hr_optical_artifacts
    hr_arr = scrub_hr_optical_artifacts(time_arr[:n], hr_arr[:n])

    step = max(2, int(target_step_sec))
    opt_keys = [k for k in ("velocity_smooth", "grade_smooth", "cadence", "gap") if isinstance(stream_dict.get(k), list)]
    out_t: List[int] = []
    out_hr: List[Optional[float]] = []
    out_opt: Dict[str, List[Optional[float]]] = {k: [] for k in opt_keys}

    cur_bucket = int(float(time_arr[0]) // step) * step
    hr_vals: List[float] = []
    opt_sums = {k: 0.0 for k in opt_keys}
    opt_cnts = {k: 0 for k in opt_keys}

    def _flush(b_t: int) -> None:
        out_t.append(b_t)
        out_hr.append(round(statistics.median(hr_vals), 1) if hr_vals else None)
        for k in opt_keys:
            if opt_cnts[k] > 0:
                val = opt_sums[k] / opt_cnts[k]
                if k == "cadence":
                    out_opt[k].append(int(round(val)))
                elif k == "grade_smooth":
                    out_opt[k].append(round(val, 1))
                else:
                    out_opt[k].append(round(val, 2))
            else:
                out_opt[k].append(None)

    for i in range(n):
        t_val = float(time_arr[i])
        b_idx = int(t_val // step) * step
        if b_idx != cur_bucket:
            _flush(cur_bucket)
            cur_bucket = b_idx
            hr_vals = []
            for k in opt_keys:
                opt_sums[k] = 0.0
                opt_cnts[k] = 0
        hv = hr_arr[i]
        if hv is not None:
            hr_vals.append(float(hv))
        for k in opt_keys:
            arr = stream_dict[k]
            if i < len(arr) and arr[i] is not None:
                opt_sums[k] += float(arr[i])
                opt_cnts[k] += 1
    _flush(cur_bucket)

    res = {"sample_step_sec": step, "time": out_t, "heartrate": out_hr}
    for k in opt_keys:
        res[k] = out_opt[k]
    return res

_RACE_DIST_KM_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*k(?:m)?\b", re.IGNORECASE)
_RACE_DIST_MI_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:mi|miles?|miler)\b", re.IGNORECASE)
_RACE_HALF_RE = re.compile(r"\bhalf(?:\s+marathon)?\b", re.IGNORECASE)
_RACE_MARATHON_RE = re.compile(r"\bmarathon\b", re.IGNORECASE)


def guess_race_distance_km(name: str) -> Optional[float]:
    """Infers race distance (km) from word-bounded title tokens; returns None when unknown."""
    s = str(name or "").strip()
    if not s:
        return None
    m_km = _RACE_DIST_KM_RE.search(s)
    if m_km:
        val = float(m_km.group(1))
        if 1.0 <= val <= 500.0:
            return round(val, 2)
    m_mi = _RACE_DIST_MI_RE.search(s)
    if m_mi:
        val = float(m_mi.group(1)) * 1.60934
        if 1.0 <= val <= 500.0:
            return round(val, 2)
    if _RACE_HALF_RE.search(s):
        return 21.1
    if _RACE_MARATHON_RE.search(s):
        return 42.2
    return None


class IntervalsClient:
    """
    Chunked multi-year Intervals.icu API v1 client (GET activities & wellness)
    plus idempotent GET/PUT/POST /events structured workout pusher for Garmin/Coros/Suunto sync.
    """
    BASE_URL = "https://intervals.icu/api/v1"

    def __init__(self, athlete_id: str, api_key: str):
        self.athlete_id = (athlete_id or "0").strip() or "0"
        self.api_key = (api_key or "").strip()

    def _headers(self, has_body: bool = False) -> dict:
        token = base64.b64encode(f"API_KEY:{self.api_key}".encode()).decode()
        hdrs = {
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "User-Agent": "RunBug/5.13.0",
        }
        if has_body:
            hdrs["Content-Type"] = "application/json"
        return hdrs

    def _request(self, method: str, path: str, body: dict = None, max_retries: int = 2):
        url = f"{self.BASE_URL}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        # Non-idempotent POST requests must not be automatically retried on ambiguous failures
        effective_retries = 0 if str(method).upper() == "POST" else max(0, int(max_retries))
        for attempt in range(effective_retries + 1):
            req = urllib.request.Request(url, data=data, headers=self._headers(has_body=(body is not None)), method=method)
            try:
                with urllib.request.urlopen(req, timeout=25) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 502, 503, 504) and attempt < effective_retries:
                    delay = min(4.0, 1.0 * (2 ** attempt))
                    if exc.code == 429 and exc.headers:
                        ra = _safe_float(exc.headers.get("Retry-After"))
                        if ra is not None:
                            delay = max(1.0, min(15.0, ra))
                    time.sleep(delay)
                    continue
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="ignore")[:240]
                except Exception:
                    pass
                if exc.code in (401, 403):
                    hint = "Check your API Key (Settings -> Developer Settings) and Athlete ID (or use '0')."
                elif exc.code == 404:
                    hint = f"Athlete ID '{self.athlete_id}' not found. Try '0' or your exact ID (e.g., i12345)."
                elif exc.code == 429:
                    hint = "Intervals.icu rate limit reached. Wait 60 seconds and retry."
                else:
                    hint = err_body or exc.reason
                raise IntervalsAPIError(f"Intervals.icu HTTP {exc.code}: {hint}", status_code=exc.code) from exc
            except urllib.error.URLError as exc:
                if attempt < effective_retries:
                    time.sleep(min(4.0, 1.0 * (2 ** attempt)))
                    continue
                raise IntervalsAPIError(f"Network error contacting intervals.icu: {exc.reason}") from exc
            except TimeoutError as exc:
                if attempt < effective_retries:
                    time.sleep(min(4.0, 1.0 * (2 ** attempt)))
                    continue
                raise IntervalsAPIError("Timed out waiting for intervals.icu response (25s).") from exc
            except (http.client.HTTPException, OSError, UnicodeDecodeError) as exc:
                if attempt < effective_retries:
                    time.sleep(min(4.0, 1.0 * (2 ** attempt)))
                    continue
                raise IntervalsAPIError(f"Stream/transport error contacting intervals.icu: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise IntervalsAPIError(f"Invalid JSON returned by intervals.icu: {exc}") from exc

    def test_connection(self) -> dict:
        info = self._request("GET", f"/athlete/{self.athlete_id}")
        hr_prof = parse_athlete_hr_profile(info)
        return {
            "ok": True,
            "athlete_id": str(info.get("id") or self.athlete_id),
            "name": info.get("name") or info.get("firstname") or "Connected Athlete",
            "lthr": hr_prof["lthr"],
            "max_hr": hr_prof["max_hr"],
            "resting_hr": hr_prof["resting_hr"],
        }

    def fetch_athlete_hr_profile(self) -> dict:
        info = self._request("GET", f"/athlete/{self.athlete_id}")
        return parse_athlete_hr_profile(info)

    def fetch_run_pace_curves(self) -> List[dict]:
        """Fetches 90-day and 365-day running pace curves from Intervals.icu; fails gracefully if unavailable."""
        try:
            payload = self._request("GET", f"/athlete/{self.athlete_id}/pace-curves?type=Run&curves=90d,365d")
            return parse_pace_curve_response(payload)
        except Exception:
            return []

    def fetch_run_hr_curves(self) -> List[dict]:
        """
        Fetches 90-day and 1-year/365-day running HR curves from Intervals.icu, trying known
        endpoint/range variants and failing gracefully if unavailable.
        """
        paths = (
            f"/athlete/{self.athlete_id}/hr-curves?type=Run&curves=90d,1y",
            f"/athlete/{self.athlete_id}/activity-hr-curves?type=Run&curves=90d,1y",
            f"/athlete/{self.athlete_id}/hr-curves?type=Run&curves=90d,365d",
        )
        self.last_hr_curve_error: Optional[str] = None
        errors: List[str] = []
        for path in paths:
            try:
                payload = self._request("GET", path)
                pts = parse_hr_curve_response(payload)
                if pts:
                    return pts
            except Exception as exc:
                errors.append(f"{path.split('?')[0].rsplit('/', 1)[-1]}: {exc}")
                continue
        if errors:
            self.last_hr_curve_error = "; ".join(errors)
            logger.warning("HR curve fetch failed on %d endpoint(s): %s", len(errors), self.last_hr_curve_error)
        return []

    def fetch_activity_streams(self, activity_id: str) -> Optional[dict]:
        """
        Fetches time, heartrate, velocity_smooth, grade_smooth, cadence, and GA velocity streams
        for a single Intervals.icu activity and returns a compact stream payload.
        Falls back cleanly on HTTP 400/422 if a specific stream type parameter is unsupported.
        Returns None on HTTP 404 or missing/short HR stream; re-raises on 429/401/403/5xx/network errors.
        """
        paths = (
            f"/activity/{activity_id}/streams.json?types=time,heartrate,fixed_heartrate,velocity_smooth,grade_smooth,cadence,ga_velocity",
            f"/activity/{activity_id}/streams.json?types=time,heartrate,velocity_smooth,grade_smooth,cadence",
            f"/activity/{activity_id}/streams.json",
        )
        payload = None
        for idx, path in enumerate(paths):
            try:
                payload = self._request("GET", path)
                break
            except IntervalsAPIError as exc:
                if exc.status_code == 404:
                    return None
                if exc.status_code in (400, 422) and idx + 1 < len(paths):
                    continue
                raise
        parsed = parse_activity_streams_response(payload)
        if parsed is None:
            return None
        return compact_activity_stream(parsed, target_step_sec=5)

    def update_run_hr_zones(self, lthr_bpm: int, zones: List[dict], max_hr: Optional[int] = None) -> dict:
        """
        Pushes confirmed LT2 (lthr) and custom 5-zone upper boundaries (hr_zones)
        to the athlete's Run sportSettings entry on Intervals.icu.
        """
        info = self._request("GET", f"/athlete/{self.athlete_id}")
        prof = parse_athlete_hr_profile(info)
        target_id = prof.get("run_sport_settings_id") or "Run"

        z_map = {str(z.get("zone") or "").upper(): z for z in (zones or []) if isinstance(z, dict)}
        ordered_keys = ("Z1", "Z2", "Z3", "Z4", "Z5")
        if not all(k in z_map for k in ordered_keys):
            raise ValueError("Five HR zones (Z1..Z5) are required to update Intervals.icu sportSettings.")
        bounds: List[int] = []
        for zk in ordered_keys:
            val = int(round(float(z_map[zk]["hr_max"])))
            if bounds and val <= bounds[-1]:
                val = bounds[-1] + 1
            bounds.append(val)

        payload = {
            "lthr": int(round(float(lthr_bpm))),
            "hr_zones": bounds,
            "hr_zone_names": ["Recovery", "Aerobic Base", "Tempo", "Lactate Threshold", "VO2max"],
        }
        if max_hr is not None and 130 <= int(round(float(max_hr))) <= 225:
            payload["max_hr"] = max(int(round(float(max_hr))), bounds[-1])

        resp = self._request("PUT", f"/athlete/{self.athlete_id}/sport-settings/{target_id}", body=payload)
        return {
            "ok": True,
            "sport_settings_id": target_id,
            "lthr": payload["lthr"],
            "hr_zones": bounds,
            "response": resp,
        }

    def fetch_multi_year(self, oldest: date, newest: date) -> Tuple[List[ActivityIn], List[WellnessDay]]:
        activities: List[ActivityIn] = []
        wellness: List[WellnessDay] = []
        failed_chunks: List[dict] = []
        total_requests = 0
        failed_requests = 0
        last_exc: Optional[IntervalsAPIError] = None

        cursor = oldest
        while cursor <= newest:
            batch_end = min(newest, cursor + timedelta(days=364))
            o_str, n_str = cursor.isoformat(), batch_end.isoformat()

            total_requests += 1
            try:
                raw_acts = self._request("GET", f"/athlete/{self.athlete_id}/activities?oldest={o_str}&newest={n_str}")
                if isinstance(raw_acts, list):
                    for a in raw_acts:
                        parsed = parse_intervals_activity(a)
                        if parsed is not None:
                            activities.append(parsed)
            except IntervalsAPIError as exc:
                if exc.status_code in (401, 403):
                    self.last_failed_chunks = failed_chunks
                    raise
                failed_requests += 1
                last_exc = exc
                failed_chunks.append({"window": f"{o_str}..{n_str}", "kind": "activities", "status_code": exc.status_code, "error": str(exc)})
                logger.warning("Intervals activities chunk %s..%s failed: %s", o_str, n_str, exc)

            total_requests += 1
            try:
                raw_well = self._request("GET", f"/athlete/{self.athlete_id}/wellness?oldest={o_str}&newest={n_str}")
                if isinstance(raw_well, list):
                    for w in raw_well:
                        parsed_w = parse_intervals_wellness_row(w)
                        if parsed_w is not None:
                            wellness.append(parsed_w)
            except IntervalsAPIError as exc:
                if exc.status_code in (401, 403):
                    self.last_failed_chunks = failed_chunks
                    raise
                failed_requests += 1
                last_exc = exc
                failed_chunks.append({"window": f"{o_str}..{n_str}", "kind": "wellness", "status_code": exc.status_code, "error": str(exc)})
                logger.warning("Intervals wellness chunk %s..%s failed: %s", o_str, n_str, exc)

            cursor = batch_end + timedelta(days=1)

        self.last_failed_chunks = failed_chunks
        if failed_requests > 0 and failed_requests == total_requests and last_exc is not None:
            raise last_exc
        return activities, wellness

    def push_daily_workout(
        self,
        target_date: date,
        title: str,
        description_syntax: str,
        workout_type: Optional[str] = None,
        run_hour: int = 6,
    ) -> dict:
        """
        Idempotent two-way sync: queries GET /events for target_date first and updates (PUT)
        any existing [RunBug] event instead of creating duplicates on repeated pushes.
        When workout_type == 'REST', deletes any stale [RunBug] event instead of pushing a Run workout.
        """
        day_iso = target_date.isoformat()
        hr = max(0, min(23, int(run_hour)))
        wt_upper = (workout_type or "").strip().upper()
        existing_ids: List[str] = []
        events = self._request("GET", f"/athlete/{self.athlete_id}/events?oldest={day_iso}&newest={day_iso}")
        if isinstance(events, list):
            for ev in events:
                ev_name = str(ev.get("name") or "") if isinstance(ev, dict) else ""
                if ev_name.startswith(("[RunBug]", "[AdaptRun]")):
                    if ev.get("id") is not None:
                        existing_ids.append(str(ev["id"]))

        if wt_upper == "REST":
            for eid in existing_ids:
                self._request("DELETE", f"/athlete/{self.athlete_id}/events/{eid}")
            return {
                "action": "DELETED" if existing_ids else "SKIPPED_REST",
                "deleted_ids": existing_ids,
            }

        payload = {
            "category": "WORKOUT",
            "start_date_local": f"{day_iso}T{hr:02d}:00:00",
            "type": "Run",
            "name": f"[RunBug] {title}",
            "description": description_syntax,
        }

        if existing_ids:
            primary_id = existing_ids[0]
            resp = self._request("PUT", f"/athlete/{self.athlete_id}/events/{primary_id}", body=payload)
            for extra_id in existing_ids[1:]:
                self._request("DELETE", f"/athlete/{self.athlete_id}/events/{extra_id}")
            if isinstance(resp, dict):
                resp.setdefault("id", primary_id)
                resp["action"] = "UPDATED"
            return resp

        resp = self._request("POST", f"/athlete/{self.athlete_id}/events", body=payload)
        if isinstance(resp, dict):
            resp["action"] = "CREATED"
        return resp

    def push_schedule_horizon(self, schedule_days: List[dict], run_hour: int = 6) -> dict:
        """
        Idempotent multi-day Intervals.icu calendar push (v5.0):
        - Queries GET /events once over the target date window.
        - Updates existing `[RunBug]` events via PUT, creates missing run workouts via POST,
          and DELETEs stale `[RunBug]` events on days that shifted to REST.
        """
        if not schedule_days:
            return {"created": 0, "updated": 0, "deleted": 0, "skipped": 0, "events": [], "failed_days": []}

        dates = sorted(str(d["date"])[:10] for d in schedule_days if d.get("date"))
        if not dates:
            return {"created": 0, "updated": 0, "deleted": 0, "skipped": 0, "events": [], "failed_days": []}
        oldest_iso, newest_iso = dates[0], dates[-1]
        hr = max(0, min(23, int(run_hour)))

        existing_by_day: dict = {}
        events = self._request("GET", f"/athlete/{self.athlete_id}/events?oldest={oldest_iso}&newest={newest_iso}")
        if isinstance(events, list):
            for ev in events:
                if not isinstance(ev, dict):
                    continue
                if not str(ev.get("name") or "").startswith(("[RunBug]", "[AdaptRun]")):
                    continue
                ev_day = str(ev.get("start_date_local") or "")[:10]
                if ev_day and ev.get("id") is not None:
                    existing_by_day.setdefault(ev_day, []).append(str(ev["id"]))

        created = updated = deleted = skipped = 0
        results = []
        failed_days: List[dict] = []

        for item in schedule_days:
            day_iso = str(item.get("date") or "")[:10]
            if not day_iso:
                continue
            wtype = str(item.get("workout_type") or "REST").upper()
            existing_ids = existing_by_day.get(day_iso, [])

            if wtype == "REST":
                if existing_ids:
                    for eid in existing_ids:
                        try:
                            self._request("DELETE", f"/athlete/{self.athlete_id}/events/{eid}")
                            deleted += 1
                            results.append({"date": day_iso, "id": eid, "action": "DELETED"})
                        except IntervalsAPIError as exc:
                            if exc.status_code in (401, 403):
                                raise
                            failed_days.append({"date": day_iso, "id": eid, "action": "DELETE", "error": str(exc)})
                            logger.warning("Failed to delete event %s on %s: %s", eid, day_iso, exc)
                else:
                    skipped += 1
                continue

            title = str(item.get("title") or wtype)
            syntax = str(item.get("intervals_icu_syntax") or "")
            payload = {
                "category": "WORKOUT",
                "start_date_local": f"{day_iso}T{hr:02d}:00:00",
                "type": "Run",
                "name": f"[RunBug] {title}",
                "description": syntax,
            }
            if existing_ids:
                primary_id = existing_ids[0]
                try:
                    self._request("PUT", f"/athlete/{self.athlete_id}/events/{primary_id}", body=payload)
                    updated += 1
                    results.append({"date": day_iso, "id": primary_id, "action": "UPDATED", "name": payload["name"]})
                except IntervalsAPIError as exc:
                    if exc.status_code in (401, 403):
                        raise
                    failed_days.append({"date": day_iso, "id": primary_id, "action": "UPDATE", "error": str(exc)})
                    logger.warning("Failed to update event %s on %s: %s", primary_id, day_iso, exc)
                    continue
                # Clean up any duplicate [RunBug] events on the same day
                for extra_id in existing_ids[1:]:
                    try:
                        self._request("DELETE", f"/athlete/{self.athlete_id}/events/{extra_id}")
                        deleted += 1
                        results.append({"date": day_iso, "id": extra_id, "action": "DELETED"})
                    except IntervalsAPIError as exc:
                        if exc.status_code in (401, 403):
                            raise
                        failed_days.append({"date": day_iso, "id": extra_id, "action": "DELETE", "error": str(exc)})
                        logger.warning("Failed to delete duplicate event %s on %s: %s", extra_id, day_iso, exc)
            else:
                try:
                    resp = self._request("POST", f"/athlete/{self.athlete_id}/events", body=payload)
                    created += 1
                    new_id = str(resp.get("id")) if isinstance(resp, dict) and resp.get("id") is not None else None
                    results.append({"date": day_iso, "id": new_id, "action": "CREATED", "name": payload["name"]})
                except IntervalsAPIError as exc:
                    if exc.status_code in (401, 403):
                        raise
                    failed_days.append({"date": day_iso, "action": "CREATE", "error": str(exc)})
                    logger.warning("Failed to create event on %s: %s", day_iso, exc)

        return {
            "created": created,
            "updated": updated,
            "deleted": deleted,
            "skipped": skipped,
            "events": results,
            "failed_days": failed_days,
        }

    def fetch_race_events(self, oldest: date, newest: date) -> List[RaceGoal]:
        """
        Fetches scheduled A/B/C races (`category` in RACE_A, RACE_B, RACE_C) from Intervals.icu
        and converts them into RaceGoal objects prefixed with `icu_race_<id>`.
        """
        raw = self._request(
            "GET",
            f"/athlete/{self.athlete_id}/events?oldest={oldest.isoformat()}&newest={newest.isoformat()}",
        )
        if not isinstance(raw, list):
            raise IntervalsAPIError(
                f"Malformed Intervals.icu race-events response: expected list, got {type(raw).__name__}."
            )
        races: List[RaceGoal] = []

        cat_map = {"RACE_A": "A", "RACE_B": "B", "RACE_C": "C"}
        for ev in raw:
            if not isinstance(ev, dict):
                continue
            cat = str(ev.get("category") or "").strip().upper()
            if cat not in cat_map:
                continue
            ev_type_raw = str(ev.get("type") or "").strip().lower()
            if ev_type_raw and ("run" not in ev_type_raw) and ev_type_raw not in ("trail", "treadmill", "race"):
                continue
            ev_id = str(ev.get("id") or "").strip()
            start_local = str(ev.get("start_date_local") or "")[:10]
            if not ev_id or len(start_local) < 10:
                continue
            try:
                r_date = date.fromisoformat(start_local)
            except ValueError:
                continue

            name = str(ev.get("name") or f"{cat_map[cat]}-Race").strip()
            dist_raw = _safe_float(ev.get("distance"))
            if dist_raw is not None and dist_raw > 0:
                dist_km = round(dist_raw / 1000.0, 2) if dist_raw > 250.0 else round(dist_raw, 2)
            else:
                dist_km = guess_race_distance_km(name)
                if dist_km is None:
                    logger.warning(
                        "Skipping Intervals.icu race %s ('%s' on %s): unknown distance (no distance field or title match).",
                        ev_id, name, r_date.isoformat(),
                    )
                    continue

            elev_m = _safe_float(ev.get("total_elevation_gain") or ev.get("elevation_gain") or ev.get("elevation")) or 0.0
            elev_loss_raw = _safe_float(ev.get("total_elevation_loss") or ev.get("elevation_loss"))
            elev_loss_m = max(0.0, round(elev_loss_raw, 1)) if elev_loss_raw is not None else max(0.0, round(elev_m, 1))
            ev_type = str(ev.get("type") or "").lower()
            name_l_terr = name.lower()
            is_trail = (
                ("trail" in ev_type)
                or any(tok in name_l_terr for tok in ("trail", "skyrun", "mountain"))
            )

            races.append(RaceGoal(
                race_id=f"icu_race_{ev_id}",
                name=name,
                race_date=r_date,
                distance_km=max(1.0, min(500.0, dist_km)),
                priority=cat_map[cat],
                elevation_gain_m=max(0.0, round(elev_m, 1)),
                elevation_loss_m=elev_loss_m,
                terrain="TRAIL" if is_trail else "ROAD",
            ))
        return races


def parse_gap_patch_csv(csv_text: str) -> List[WellnessDay]:
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    patched: List[WellnessDay] = []
    null_tokens = {"", "--", "null", "none", "n/a", "na"}

    def _opt_num(raw_val: str) -> Optional[float]:
        s = (raw_val or "").strip()
        if s.lower() in null_tokens:
            return None
        v = _safe_float(s)
        if v is None:
            raise ValueError(f"Invalid numeric value '{s}' in gap-patch CSV.")
        return v

    for raw_row in reader:
        row = {str(k).strip().lower(): (v or "").strip() for k, v in raw_row.items() if k is not None}
        d_str = (row.get("date") or row.get("day") or "").strip()[:10]
        if not d_str:
            continue
        tag = (row.get("state_tag") or "NORMAL").strip().upper()
        if tag not in VALID_STATE_TAGS:
            raise ValueError(f"Invalid state_tag '{tag}' for {d_str}. Allowed: {sorted(VALID_STATE_TAGS)}")
        hrv_val = _opt_num(row.get("hrv_rmssd") or row.get("hrv") or "")
        rhr_val = _opt_num(row.get("rhr") or row.get("resting_hr") or "")
        sleep_val = _opt_num(row.get("sleep_hours") or row.get("sleep") or "")
        patched.append(WellnessDay(
            day=date.fromisoformat(d_str),
            hrv_rmssd=hrv_val if (hrv_val is not None and hrv_val > 0) else None,
            rhr=rhr_val if (rhr_val is not None and WELLNESS_RHR_MIN <= rhr_val <= WELLNESS_RHR_MAX) else None,
            sleep_hours=sleep_val if (sleep_val is not None and sleep_val > 0) else None,
            state_tag=tag,
        ))
    return patched


SPORT_TYPE_MAP = {
    "running": "Run",
    "run": "Run",
    "street running": "Run",
    "track running": "Run",
    "trail running": "TrailRun",
    "trailrun": "TrailRun",
    "treadmill running": "VirtualRun",
    "virtual running": "VirtualRun",
    "virtualrun": "VirtualRun",
    "strength training": "WeightTraining",
    "weighttraining": "WeightTraining",
    "strength": "WeightTraining",
    "crossfit": "Crossfit",
    "cycling": "Ride",
    "road cycling": "Ride",
    "indoor cycling": "Ride",
    "mountain biking": "Ride",
    "virtual cycling": "Ride",
    "ride": "Ride",
    "pool swim": "Swim",
    "open water swimming": "Swim",
    "lap swimming": "Swim",
    "swimming": "Swim",
    "swim": "Swim",
    "hiking": "Hike",
    "hike": "Hike",
    "walking": "Walk",
    "walk": "Walk",
}

def _normalize_sport_type(raw: str) -> str:
    cleaned = (raw or "Run").strip()
    return SPORT_TYPE_MAP.get(cleaned.lower(), cleaned or "Run")

def _parse_duration_min(val) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("--", "-", "N/A", "nan"):
        return None
    if ":" in s:
        parts = s.split(":")
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return None
        if len(nums) == 3:
            total_min = nums[0] * 60.0 + nums[1] + nums[2] / 60.0
            return round(total_min, 2) if total_min > 0 else 0.0
        if len(nums) == 2:
            total_min = nums[0] + nums[1] / 60.0
            return round(total_min, 2) if total_min > 0 else 0.0
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None

def _parse_pace_sec_km(val) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("--", "-", "N/A", "nan"):
        return None
    if ":" in s:
        parts = s.split(":")
        try:
            if len(parts) == 2:
                sec = float(parts[0]) * 60.0 + float(parts[1])
                return round(sec, 1) if 120.0 <= sec <= 1800.0 else None
            if len(parts) == 3:
                sec = float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
                return round(sec, 1) if 120.0 <= sec <= 1800.0 else None
        except ValueError:
            return None
        return None
    try:
        v = float(s.replace(",", ""))
        return round(v, 1) if v > 0 else None
    except ValueError:
        return None

def parse_activities_csv(csv_text: str) -> List[ActivityIn]:
    """
    Parses offline Activities CSV exports from Garmin Connect, Intervals.icu, or RunBug.
    Uses a deterministic content hash (SHA-1) when activity_id is omitted so re-importing
    newest-first exports never duplicates rows or inflates CTL/ATL/volume.
    """
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    out: List[ActivityIn] = []
    seen_fp_counts = {}
    for raw_row in reader:
        row = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k is not None}

        d_raw = (row.get("start_date_local") or row.get("date") or row.get("activity_date") or "").strip()
        if not d_raw or len(d_raw) < 10:
            continue
        try:
            d = date.fromisoformat(d_raw[:10])
        except ValueError:
            continue

        raw_sport = row.get("activity type") or row.get("type") or row.get("sport_type") or "Run"
        sport = _normalize_sport_type(raw_sport)
        name = (row.get("title") or row.get("name") or f"{sport} Session").strip()

        def fnum(keys, default=None):
            for k in keys:
                val = row.get(k)
                if val is not None:
                    s = str(val).strip().replace(",", "")
                    if s and s not in ("--", "-", "N/A", "nan"):
                        try:
                            return float(s)
                        except ValueError:
                            pass
            return default

        dur_min = fnum(["duration_min"])
        if dur_min is None:
            for tk in ("moving time", "time", "elapsed time", "moving_time", "elapsed_time"):
                raw_t = row.get(tk)
                if not raw_t or str(raw_t).strip() in ("--", "-", ""):
                    continue
                if ":" in str(raw_t):
                    parsed_m = _parse_duration_min(raw_t)
                    if parsed_m is not None and parsed_m > 0:
                        dur_min = round(parsed_m, 1)
                        break
                else:
                    sec_val = fnum([tk])
                    if sec_val and sec_val > 0:
                        dur_min = round(sec_val / 60.0, 1)
                        break
        if dur_min is None:
            dur_min = 0.0

        dist_km = fnum(["distance_km"])
        if dist_km is None:
            raw_d = fnum(["distance"], 0.0)
            raw_d = 0.0 if raw_d is None else raw_d
            implied_kmh = (raw_d / (dur_min / 60.0)) if (dur_min > 0 and raw_d > 0) else 0.0
            is_foot_sport = sport in ("Run", "TrailRun", "VirtualRun", "Walk", "Hike")
            if sport == "Swim" and raw_d > 50:
                dist_km = round(raw_d / 1000.0, 3)
            elif dur_min > 0 and ((is_foot_sport and implied_kmh > 30.0) or (not is_foot_sport and implied_kmh > 60.0)):
                dist_km = round(raw_d / 1000.0, 3 if raw_d < 1000 else 2)
            elif dur_min <= 0 and raw_d > 500:
                dist_km = round(raw_d / 1000.0, 3 if raw_d < 1000 else 2)
            else:
                dist_km = round(raw_d, 2)

        avg_pace = _parse_pace_sec_km(row.get("avg_pace_sec_km"))
        if avg_pace is None and sport != "Swim":
            avg_pace = _parse_pace_sec_km(row.get("avg pace"))
        if avg_pace is None and sport != "Swim" and dist_km > 0.1 and dur_min > 0:
            avg_pace = round((dur_min * 60.0) / dist_km, 1)

        gap_val = _parse_pace_sec_km(row.get("gap_sec_km") or row.get("gap"))
        gap_sec_km = _convert_gap_to_sec_km(gap_val, avg_pace)

        elev_gain_val = fnum(["elevation_gain_m", "total_elevation_gain", "total ascent"])
        elev_gain = 0.0 if elev_gain_val is None else elev_gain_val
        elev_loss_val = fnum(["elevation_loss_m", "total_elevation_loss", "total descent"])
        elev_loss = elev_gain if elev_loss_val is None else elev_loss_val

        raw_cad = fnum(["avg_cadence", "average_cadence", "avg run cadence"])
        if raw_cad is not None and 0 < raw_cad < 120:
            raw_cad = round(raw_cad * 2.0, 1)

        raw_tss = fnum(["raw_tss", "icu_training_load", "load", "training stress score®", "training stress score"])
        if raw_tss is not None and raw_tss <= 0.0 and dur_min > 0:
            raw_tss = None

        temp_val = fnum(["ambient_temp_c", "weather_temp_c"])
        temp_c = round(temp_val, 1) if (temp_val is not None and -30.0 <= temp_val <= 55.0) else None
        dew_val = fnum(["dew_point_c", "weather_dew_point_c"])
        dew_point_c = round(dew_val, 1) if (dew_val is not None and -30.0 <= dew_val <= 35.0) else None

        explicit_id = (row.get("id") or row.get("activity_id") or "").strip()
        if explicit_id:
            act_id = "csv_" + hashlib.sha1(f"{explicit_id}|{d.isoformat()}".encode("utf-8")).hexdigest()[:12]
        else:
            start_time_part = (row.get("start_time") or "").strip()
            if not start_time_part and len(d_raw) > 10:
                start_time_part = d_raw[10:].lstrip(" Tt").strip()
            base_fp = f"{d.isoformat()}|{sport}|{round(dur_min, 1)}|{round(dist_km, 2)}"
            if start_time_part:
                base_fp = f"{base_fp}|{start_time_part}"
            occ_idx = seen_fp_counts.get(base_fp, 0)
            seen_fp_counts[base_fp] = occ_idx + 1
            fp = base_fp if occ_idx == 0 else f"{base_fp}|#{occ_idx}"
            act_id = "csv_" + hashlib.sha1(fp.encode("utf-8")).hexdigest()[:12]

        out.append(ActivityIn(
            activity_id=act_id,
            activity_date=d,
            sport_type=sport,
            name=name,
            duration_min=dur_min,
            distance_km=dist_km,
            elevation_gain_m=elev_gain,
            elevation_loss_m=elev_loss,
            avg_hr=fnum(["avg_hr", "average_heartrate", "avg hr"]),
            max_hr=fnum(["max_hr", "max_heartrate", "max hr"]),
            avg_cadence=raw_cad,
            avg_pace_sec_km=avg_pace,
            gap_sec_km=gap_sec_km,
            max_speed_ms=fnum(["max_speed_ms", "max_speed"]),
            raw_tss=raw_tss,
            pa_hr_decoupling=fnum(["pa_hr_decoupling", "decoupling"]),
            is_interval_or_race=_classify_is_quality_or_race(name),
            rpe=fnum(["rpe", "icu_rpe"]),
            expected_rpe=fnum(["expected_rpe"]),
            failed_workout=str(row.get("failed_workout", "")).strip().lower() in ("true", "1", "yes"),
            injury_flag=str(row.get("injury_flag", "")).strip().lower() in ("true", "1", "yes"),
            temp_c=temp_c,
            dew_point_c=dew_point_c,
            start_hour=_parse_local_start_hour(d_raw),
            gear_id=(row.get("gear_id") or "").strip() or None,
            gear_name=(row.get("gear_name") or row.get("gear") or row.get("shoe") or row.get("shoes") or "").strip() or None,
        ))
    return out


def backfill_activity_streams(
    client: IntervalsClient,
    activities: List[ActivityIn],
    db_path: str,
    max_per_sync: int = 15,
    window_days: Optional[int] = None,
    sleep_sec: float = 0.15,
    today_ref: Optional[date] = None,
    retry_unavailable_if_empty: bool = False,
) -> dict:
    """
    Incrementally backfills missing per-activity telemetry streams over the last `window_days`
    (default 365, so SEASONAL_365D LT1 and 186-365d LT2 stream fallbacks have data) into SQLite
    `activity_streams`, capping requests per sync and stopping gracefully on HTTP 429.
    Ordering: every `<= 180d` run first (>= 45m steady, then >= 20m, then short; newest first), then
    `181-365d` seasonal steady/threshold (>= 20m) runs, so recent backfill speed is unaffected.
    For steady >= 45m runs lacking `pa_hr_decoupling`, the stream-computed Pa:Hr Decoupling is persisted
    onto the stored activity row in the same transaction as the stream (upstream values are never overwritten).
    Negative/unavailable markers are cached for 404/empty-HR runs so they are never re-fetched
    unless `retry_unavailable_if_empty=True` and zero OK streams are cached yet.
    """
    from .database import (
        load_cached_stream_ids, load_stream_retry_counts, save_activity_streams,
        prune_old_activity_streams, STREAM_BACKFILL_WINDOW_DAYS,
    )
    from .hr_zones import compute_stream_pa_hr_decoupling

    win = max(30, int(STREAM_BACKFILL_WINDOW_DAYS if window_days is None else window_days))
    ref_d = today_ref or date.today()
    cutoff = ref_d - timedelta(days=win)
    recent_cutoff = ref_d - timedelta(days=180)
    if retry_unavailable_if_empty:
        ok_ids = load_cached_stream_ids(db_path, include_unavailable=False)
        cached_ids = (
            set()
            if len(ok_ids) == 0
            else load_cached_stream_ids(db_path, include_unavailable=True, today_ref=ref_d)
        )
    else:
        cached_ids = load_cached_stream_ids(db_path, include_unavailable=True, today_ref=ref_d)
    retry_counts = load_stream_retry_counts(db_path=db_path)

    def _is_steady_45(a: ActivityIn) -> bool:
        return float(a.duration_min or 0.0) >= 45.0 and not a.is_interval_or_race

    candidates = [
        a for a in (activities or [])
        if a.sport_type in VALID_RUN_SPORTS
        and float(a.duration_min or 0.0) >= 15.0
        and a.activity_date >= cutoff
        # Seasonal (181-365d) runs only feed steady LT1 / >= 20m LT2 fallbacks; skip short ones
        and (a.activity_date >= recent_cutoff or float(a.duration_min or 0.0) >= 20.0)
        and not str(a.activity_id or "").startswith(("csv_", "rpe_"))
        and str(a.activity_id) not in cached_ids
    ]
    candidates.sort(
        key=lambda a: (
            0 if a.activity_date >= recent_cutoff else 1,
            0 if _is_steady_45(a) else (1 if float(a.duration_min or 0.0) >= 20.0 else 2),
            -a.activity_date.toordinal(),
            str(a.activity_id),
        )
    )

    limit = max(0, int(max_per_sync))
    batch = candidates[:limit]
    to_save: List[dict] = []
    fetched_ok = 0
    marked_unavailable = 0
    marked_error = 0
    errors = 0
    rate_limited = False
    last_error: Optional[str] = None
    processed = 0
    pahr_persisted = 0

    for idx, act in enumerate(batch):
        processed += 1
        try:
            stream = client.fetch_activity_streams(act.activity_id)
            if stream is not None:
                item = {
                    "activity_id": act.activity_id,
                    "activity_date": act.activity_date.isoformat(),
                    "status": "OK",
                    "sample_step_sec": int(stream.get("sample_step_sec", 1)),
                    "payload": stream,
                    "fetched_date": ref_d.isoformat(),
                    "retry_count": 0,
                }
                if act.pa_hr_decoupling is None and _is_steady_45(act):
                    try:
                        pahr_res = compute_stream_pa_hr_decoupling(stream)
                    except Exception:
                        pahr_res = None
                    if pahr_res is not None:
                        item["pa_hr_decoupling"] = pahr_res["pa_hr_pct"]
                        pahr_persisted += 1
                to_save.append(item)
                fetched_ok += 1
            else:
                to_save.append({
                    "activity_id": act.activity_id,
                    "activity_date": act.activity_date.isoformat(),
                    "status": "UNAVAILABLE",
                    "sample_step_sec": 1,
                    "payload": {},
                    "fetched_date": ref_d.isoformat(),
                    "retry_count": 0,
                })
                marked_unavailable += 1
        except IntervalsAPIError as exc:
            errors += 1
            last_error = str(exc)
            if exc.status_code == 429:
                rate_limited = True
                break
            if exc.status_code in (401, 403):
                break
            if exc.status_code is not None and 500 <= exc.status_code < 600:
                next_rc = int(retry_counts.get(act.activity_id, 0)) + 1
                retry_counts[act.activity_id] = next_rc
                to_save.append({
                    "activity_id": act.activity_id,
                    "activity_date": act.activity_date.isoformat(),
                    "status": "ERROR",
                    "sample_step_sec": 1,
                    "payload": {"status_code": exc.status_code, "error": str(exc)[:240]},
                    "fetched_date": ref_d.isoformat(),
                    "retry_count": next_rc,
                })
                marked_error += 1
        except Exception as exc:
            errors += 1
            last_error = str(exc)
        if len(to_save) >= 5:
            save_activity_streams(to_save, db_path=db_path)
            to_save.clear()
        if sleep_sec > 0 and idx + 1 < len(batch):
            time.sleep(sleep_sec)

    if to_save:
        save_activity_streams(to_save, db_path=db_path)
    prune_old_activity_streams(keep_days=win + 5, db_path=db_path, today_ref=ref_d)

    return {
        "fetched_ok": fetched_ok,
        "pahr_persisted": pahr_persisted,
        "marked_unavailable": marked_unavailable,
        "marked_error": marked_error,
        "errors": errors,
        "rate_limited": rate_limited,
        "last_error": last_error,
        "remaining_candidates": max(0, len(candidates) - processed),
    }
