"""
Empirical Two-Threshold Heart Rate Engine (EMPIRICAL_LT1_LT2).

Derives personal LT1 (aerobic threshold, Z2 ceiling) and LT2 (LTHR / maximal lactate
steady state, Z4 ceiling) from Intervals.icu HR Curves and cached per-activity
telemetry streams:
  - Stream scrubbing for out-of-range HR, isolated optical spikes/dropouts, and cadence-lock bursts.
  - Sustained >= 15s Max HR (eliminating single-second optical HR spikes).
  - Internal Minetti/GAP Pa:Hr Decoupling across steady >= 45m cool/moderate runs (WBGT < 22.3°C).
  - 4-tier LT2 sustained-effort hierarchy + narrow-Z4 5-zone carving around LT1 and LT2.
  - Propose-and-confirm governance (>= 2 bpm shift) + local stream Time-in-Zones recomputation.
  - Confidence-triggered opt-in 30m LTHR & 60m AeT calibration test prompts.
"""
import math
import re
import statistics
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from .config import MIN_LT1_LT2_GAP_BPM, EngineConfig, resolve_day_constraint
from .gpx_pacing import grade_pace_multiplier
from .models import (
    ActivityIn, PrescriptionRecord, SanitizedActivity, VALID_RUN_SPORTS, WellnessDay,
    is_aet_calibration_name, is_lthr_calibration_name,
)
from .weather import activity_ambient_wbgt_c, classify_acsm_wbgt_band


def _is_hr_unreliable_gps(act) -> bool:
    """True when average speed is corrupted (or legacy gps_spike_flagged without max-speed-only split)."""
    if getattr(act, "avg_speed_corrupted_flagged", False):
        return True
    if getattr(act, "gps_spike_flagged", False) and not getattr(act, "max_speed_spike_flagged", False):
        return True
    return False


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, float(pct))) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, int(math.ceil(pos)))
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def _minetti_gap_multiplier(grade_pct: Optional[float]) -> float:
    """Physiological Minetti GAP multiplier without eccentric downhill braking penalty."""
    if grade_pct is None:
        return 1.0
    try:
        g = float(grade_pct) / 100.0
    except (TypeError, ValueError):
        return 1.0
    return grade_pace_multiplier(g, downhill_braking=False)


CADENCE_LOCK_LEGACY_EASY_MS = 3.2      # Flat fallback easy-pace ceiling when no Critical Speed is known
CADENCE_LOCK_EASY_PACE_MULT = 1.16     # Easy (Z1-Z2) pace = slower than 1.16x CS pace (matches sanitizer.py)
CADENCE_LOCK_CLIMB_SPEED_DROP = 0.85   # Raw speed < 85% of median moving speed w/o grade/GAP => possible climb


def _valid_threshold_pace(threshold_pace_sec_km: Optional[float]) -> Optional[float]:
    try:
        p = float(threshold_pace_sec_km) if threshold_pace_sec_km is not None else None
    except (TypeError, ValueError):
        return None
    if p is None or not math.isfinite(p) or p <= 0.0:
        return None
    return p


def _scrub_hr_range_and_spikes(
    times: List[float],
    hr_raw: list,
    is_pause: List[bool],
) -> Tuple[List[Optional[float]], int]:
    """
    Scrubs out-of-range HR (< 60 or > 230 bpm) and transient optical spikes/dropouts
    (> 25 bpm jump returning within <= 10s, plus single samples > 30 bpm off their ±15s median).
    Returns (clean_hr, scrubbed_count).
    """
    n = len(times)
    clean_hr: List[Optional[float]] = []
    scrubbed = 0
    for i in range(n):
        v = hr_raw[i]
        try:
            fv = float(v) if v is not None else None
        except (TypeError, ValueError):
            fv = None
        if fv is None or not math.isfinite(fv) or fv < 60.0 or fv > 230.0:
            clean_hr.append(None)
            if fv is not None:
                scrubbed += 1
        else:
            clean_hr.append(fv)

    # Scrub isolated optical spikes / dropouts (> 25 bpm transient jump returning within <= 10s)
    spike_flags = [False] * n
    i = 0
    while i < n:
        if clean_hr[i] is None:
            i += 1
            continue
        # Find nearest valid predecessor within 10s without pause
        prev_idx = None
        for p in range(i - 1, -1, -1):
            if is_pause[p + 1]:
                break
            if (times[i] - times[p]) > 10.0:
                break
            if clean_hr[p] is not None:
                prev_idx = p
                break
        if prev_idx is None:
            i += 1
            continue
        prev_hr = clean_hr[prev_idx]
        diff_hr = clean_hr[i] - prev_hr
        if abs(diff_hr) > 25.0:
            # Look forward up to 10s to check if HR snaps back toward prev_hr
            j = i + 1
            snapped_back = False
            while j < n and not is_pause[j] and (times[j] - times[i]) <= 10.0:
                if clean_hr[j] is not None:
                    if abs(clean_hr[j] - prev_hr) <= 15.0:
                        snapped_back = True
                        break
                    # Must stay deviated in same direction during burst
                    if (diff_hr > 0 and clean_hr[j] - prev_hr < 15.0) or (diff_hr < 0 and prev_hr - clean_hr[j] < 15.0):
                        break
                j += 1
            if snapped_back:
                for k in range(i, j):
                    spike_flags[k] = True
                i = j
                continue
        i += 1

    # Also catch single-sample boundary spikes against immediate ±15s median
    for idx in range(n):
        if clean_hr[idx] is None or spike_flags[idx]:
            continue
        nbrs = [
            clean_hr[k]
            for k in range(max(0, idx - 6), min(n, idx + 7))
            if k != idx and not spike_flags[k] and clean_hr[k] is not None and abs(times[k] - times[idx]) <= 15.0
        ]
        if len(nbrs) >= 3:
            med_n = statistics.median(nbrs)
            if abs(clean_hr[idx] - med_n) > 30.0:
                spike_flags[idx] = True

    for idx, flag in enumerate(spike_flags):
        if flag and clean_hr[idx] is not None:
            clean_hr[idx] = None
            scrubbed += 1
    return clean_hr, scrubbed


def scrub_hr_optical_artifacts(time_arr: list, hr_arr: list) -> List[Optional[float]]:
    """
    Raw 1 Hz HR scrub (out-of-range values + transient optical spikes) used before stream
    compaction so single-second spikes never contaminate persisted 5s buckets.
    Pause gaps (> 10s) break spike look-back/look-ahead exactly as in `sanitize_hr_stream`.
    """
    n = min(len(time_arr or []), len(hr_arr or []))
    if n == 0:
        return []
    times = [float(time_arr[i]) for i in range(n)]
    is_pause = [False] * n
    for i in range(n - 1):
        if times[i + 1] - times[i] > 10.0:
            is_pause[i + 1] = True
    clean_hr, _ = _scrub_hr_range_and_spikes(times, list(hr_arr[:n]), is_pause)
    return clean_hr


def sanitize_hr_stream(stream: dict, threshold_pace_sec_km: Optional[float] = None) -> dict:
    """
    Cleans raw per-activity telemetry streams:
      1. Computes per-sample forward duration `dt` (pause gaps > 10s get `dt = 0` & mark segment breaks).
      2. Scrubs out-of-range HR (< 60 or > 230 bpm).
      3. Scrubs isolated optical spikes/dropouts (> 25 bpm jump returning within <= 10s).
      4. Scrubs mid-run cadence-lock bursts (>= 30s contiguous at easy effort where HR matches cadence).

    Easy effort for cadence-lock detection:
      - With `threshold_pace_sec_km` (Critical Speed pace): grade-adjusted speed (Intervals.icu `gap`
        stream, else Minetti-adjusted `velocity_smooth` x `grade_smooth`) slower than 1.16x CS pace.
        Samples lacking grade/GAP telemetry whose raw speed collapses below 85% of the run's median
        moving speed are treated as possible unadjusted climbs and never scrubbed.
      - Without it (standalone fallback): legacy flat raw `velocity_smooth < 3.2 m/s`.
    """
    cs_pace = _valid_threshold_pace(threshold_pace_sec_km)
    time_arr = list(stream.get("time") or [])
    hr_raw = list(stream.get("heartrate") or [])
    n = min(len(time_arr), len(hr_raw))
    if n == 0:
        return {
            "time": [],
            "heartrate": [],
            "raw_heartrate": [],
            "dt": [],
            "is_pause": [],
            "velocity_smooth": [],
            "grade_smooth": [],
            "cadence": [],
            "gap": [],
            "scrubbed_count": 0,
            "cadence_lock_threshold_pace_sec_km": cs_pace,
        }

    times = [float(time_arr[i]) for i in range(n)]
    pos_diffs = [times[i + 1] - times[i] for i in range(min(n - 1, 30)) if 0.0 < (times[i + 1] - times[i]) <= 10.0]
    base_step = statistics.median(pos_diffs) if pos_diffs else float(stream.get("sample_step_sec") or 1.0)
    base_step = max(1.0, min(10.0, base_step))

    dt: List[float] = [0.0] * n
    is_pause: List[bool] = [False] * n
    for i in range(n - 1):
        diff = times[i + 1] - times[i]
        if diff <= 0.0:
            dt[i] = 0.0
        elif diff > 10.0:
            dt[i] = 0.0
            is_pause[i + 1] = True
        else:
            dt[i] = diff
    dt[n - 1] = base_step

    def _aligned(key: str) -> List[Optional[float]]:
        arr = stream.get(key)
        if not isinstance(arr, list):
            return [None] * n
        out: List[Optional[float]] = []
        for i in range(n):
            v = arr[i] if i < len(arr) else None
            try:
                fv = float(v) if v is not None else None
                out.append(fv if (fv is not None and math.isfinite(fv)) else None)
            except (TypeError, ValueError):
                out.append(None)
        return out

    vel = _aligned("velocity_smooth")
    grade = _aligned("grade_smooth")
    cad = _aligned("cadence")
    gap = _aligned("gap")

    clean_hr, scrubbed = _scrub_hr_range_and_spikes(times, hr_raw, is_pause)

    # Scrub mid-run cadence-lock bursts (>= 30s contiguous easy-pace HR matching cadence)
    easy_ceiling_ms = (1000.0 / (cs_pace * CADENCE_LOCK_EASY_PACE_MULT)) if cs_pace else CADENCE_LOCK_LEGACY_EASY_MS
    moving = [v for v in vel if v is not None and v >= 1.0]
    median_moving_ms = statistics.median(moving) if moving else None

    def _is_easy_effort(i: int) -> bool:
        v_raw = vel[i]
        if v_raw is None:
            return False
        if cs_pace is None:
            return v_raw < CADENCE_LOCK_LEGACY_EASY_MS
        g_ms = gap[i]
        if g_ms is not None and 0.5 <= g_ms <= 8.0:
            effort_ms = g_ms
        elif grade[i] is not None:
            effort_ms = v_raw * _minetti_gap_multiplier(grade[i])
        else:
            if median_moving_ms is not None and v_raw < CADENCE_LOCK_CLIMB_SPEED_DROP * median_moving_ms:
                return False  # Possible steep climb without grade/GAP telemetry: preserve
            effort_ms = v_raw
        return effort_ms < easy_ceiling_ms

    if any(c is not None for c in cad) and any(v is not None for v in vel):
        cand_run_start: Optional[int] = None
        for idx in range(n + 1):
            is_cand = False
            if idx < n and not is_pause[idx] and clean_hr[idx] is not None:
                c_val = cad[idx]
                h_val = clean_hr[idx]
                if (
                    c_val is not None
                    and _is_easy_effort(idx)
                    and c_val >= 155.0
                    and h_val > 165.0
                    and abs(h_val - c_val) / c_val <= 0.035
                ):
                    is_cand = True
            if is_cand:
                if cand_run_start is None:
                    cand_run_start = idx
            else:
                if cand_run_start is not None:
                    burst_dur = sum(dt[k] for k in range(cand_run_start, idx))
                    if burst_dur >= 30.0:
                        for k in range(cand_run_start, idx):
                            if clean_hr[k] is not None:
                                clean_hr[k] = None
                                scrubbed += 1
                    cand_run_start = None

    return {
        "time": times,
        "heartrate": clean_hr,
        "raw_heartrate": [hr_raw[i] for i in range(n)],
        "dt": dt,
        "is_pause": is_pause,
        "velocity_smooth": vel,
        "grade_smooth": grade,
        "cadence": cad,
        "gap": gap,
        "scrubbed_count": scrubbed,
        "cadence_lock_threshold_pace_sec_km": cs_pace,
        "cadence_lock_easy_ceiling_ms": round(easy_ceiling_ms, 3),
    }


def presanitize_activity_streams(
    activity_streams: Optional[Dict[str, dict]],
    threshold_pace_sec_km: Optional[float] = None,
) -> Dict[str, dict]:
    """
    Sanitizes every cached activity stream exactly once (CS/GAP-aware cadence-lock scrubbing) so
    Pa:Hr enrichment, HR zone evaluation, and local Time-in-Zones reuse the same clean streams.
    Already-sanitized streams (carrying `dt` / `is_pause`) are passed through untouched.
    """
    out: Dict[str, dict] = {}
    for act_id, stream in (activity_streams or {}).items():
        if not isinstance(stream, dict):
            continue
        if "dt" in stream and "is_pause" in stream:
            out[act_id] = stream
        else:
            out[act_id] = sanitize_hr_stream(stream, threshold_pace_sec_km=threshold_pace_sec_km)
    return out


def compute_stream_peak_hrs(
    stream: dict,
    windows_sec: Tuple[int, ...] = (15, 300, 1200, 1800, 3600),
) -> Dict[int, float]:
    """
    Computes peak time-weighted rolling-average HR for each requested window duration (seconds)
    over contiguous non-paused, post-scrub valid HR segments.
    """
    san = stream if "dt" in stream and "is_pause" in stream else sanitize_hr_stream(stream)
    times = san["time"]
    hrs = san["heartrate"]
    dts = san["dt"]
    pauses = san["is_pause"]
    n = len(times)
    if n == 0:
        return {}

    # Split into contiguous valid HR segments (break on pause > 10s or missing/scrubbed HR span > 15s)
    segments: List[List[Tuple[float, float]]] = []
    cur_seg: List[Tuple[float, float]] = []
    last_valid_t: Optional[float] = None
    for i in range(n):
        if pauses[i]:
            if cur_seg:
                segments.append(cur_seg)
                cur_seg = []
            last_valid_t = None
        h = hrs[i]
        d = dts[i]
        if h is not None and d > 0.0:
            if last_valid_t is not None and (times[i] - last_valid_t) > 15.0:
                if cur_seg:
                    segments.append(cur_seg)
                    cur_seg = []
            cur_seg.append((h, d))
            last_valid_t = times[i]
    if cur_seg:
        segments.append(cur_seg)

    # Garmin Smart Recording (>= 6s median step, e.g. 8s) needs only 2 samples to span 15s (2 x 8s = 16s);
    # dense 1s/5s streams keep the 3-sample floor.
    pos_dts = [d for d in dts if d > 0.0]
    median_step = statistics.median(pos_dts) if pos_dts else 1.0
    min_samples = 2 if median_step >= 6.0 else 3

    peaks: Dict[int, float] = {}
    for w_s in windows_sec:
        target_dur = float(w_s)
        if target_dur <= 0.0:
            continue
        best_avg: Optional[float] = None
        for seg in segments:
            seg_tot = sum(d for _, d in seg)
            if seg_tot + 1e-6 < target_dur:
                continue
            l = 0
            win_dt = 0.0
            win_weighted = 0.0
            for r in range(len(seg)):
                hr_r, dt_r = seg[r]
                win_dt += dt_r
                win_weighted += hr_r * dt_r
                while l < r and (win_dt - seg[l][1]) >= target_dur - 1e-6:
                    hr_l, dt_l = seg[l]
                    win_dt -= dt_l
                    win_weighted -= hr_l * dt_l
                    l += 1
                if win_dt + 1e-6 >= target_dur and (r - l + 1) >= min_samples:
                    excess = max(0.0, win_dt - target_dur)
                    # Evaluate both left-trim and right-trim so edge peaks (e.g. 10s [200, 160, 140]) are preserved.
                    trim_l = min(excess, seg[l][1])
                    eff_dt_l = win_dt - trim_l
                    eff_w_l = win_weighted - trim_l * seg[l][0]
                    if eff_dt_l > 0.0:
                        avg_l = eff_w_l / eff_dt_l
                        if best_avg is None or avg_l > best_avg:
                            best_avg = avg_l
                    trim_r = min(excess, seg[r][1])
                    eff_dt_r = win_dt - trim_r
                    eff_w_r = win_weighted - trim_r * seg[r][0]
                    if eff_dt_r > 0.0:
                        avg_r = eff_w_r / eff_dt_r
                        if best_avg is None or avg_r > best_avg:
                            best_avg = avg_r
        if best_avg is not None:
            peaks[int(w_s)] = round(best_avg, 1)
    return peaks


def compute_stream_sustained_max_hr(stream: dict, min_duration_sec: float = 15.0) -> Optional[float]:
    """Returns highest sustained >= `min_duration_sec` rolling-average HR from a clean stream."""
    w = max(15, int(round(min_duration_sec)))
    peaks = compute_stream_peak_hrs(stream, windows_sec=(w,))
    return peaks.get(w)


def _collect_robust_365d_max_peaks(
    activities: List[SanitizedActivity],
    activity_streams: Optional[Dict[str, dict]],
    hr_curve_points: Optional[List[dict]],
    ref_date: Optional[date] = None,
) -> List[float]:
    """Returns descending list of distinct-effort sustained >= 15s peaks (bpm) within 365 days."""
    today = ref_date or (max((a.activity_date for a in (activities or [])), default=None) or date.today())
    cutoff_365 = today - timedelta(days=365)
    cadence_locked_ids = {str(a.activity_id) for a in (activities or []) if getattr(a, "cadence_lock_flagged", False)}
    act_map = {str(a.activity_id): a for a in (activities or [])}
    stream_ids = {str(k) for k in (activity_streams or {})}

    by_effort: Dict[str, float] = {}
    for act_id, stream in (activity_streams or {}).items():
        if str(act_id) in cadence_locked_ids:
            continue
        act = act_map.get(str(act_id))
        if act is not None and (
            act.sport_type not in VALID_RUN_SPORTS
            or _is_hr_unreliable_gps(act)
            or not (cutoff_365 <= act.activity_date <= today)
        ):
            continue
        pk = compute_stream_sustained_max_hr(stream, min_duration_sec=15.0)
        if pk is not None and 120.0 <= pk <= 225.0:
            key = f"act:{act_id}"
            if key not in by_effort or pk > by_effort[key]:
                by_effort[key] = pk

    for idx, pt in enumerate(hr_curve_points or []):
        try:
            dur_s = float(pt.get("duration_sec", 0.0))
            bpm_v = float(pt.get("bpm", 0.0))
        except (TypeError, ValueError):
            continue
        if not (15.0 <= dur_s <= 30.0) or not (120.0 <= bpm_v <= 225.0):
            continue
        aid = pt.get("activity_id")
        if aid:
            if str(aid) in cadence_locked_ids or str(aid) in stream_ids:
                continue
            linked = act_map.get(str(aid))
            if linked is not None and (
                linked.sport_type not in VALID_RUN_SPORTS
                or _is_hr_unreliable_gps(linked)
                or not (cutoff_365 <= linked.activity_date <= today)
            ):
                continue
            key = f"act:{aid}"
        else:
            f_str = str(pt.get("fetched_date") or "")[:10]
            if len(f_str) == 10:
                try:
                    if (today - date.fromisoformat(f_str)).days > 365:
                        continue
                except ValueError:
                    pass
            key = f"curve:{pt.get('window_days', 90)}:{int(round(dur_s))}:{idx}"
        if key not in by_effort or bpm_v > by_effort[key]:
            by_effort[key] = bpm_v

    return sorted(by_effort.values(), reverse=True)


_NONSTEADY_LT1_RE = re.compile(
    r"\b(strides?|progressive|pickups?|fartlek|hill\s+repeats?|hills|hilly\s+pro\w*)\b",
    re.IGNORECASE,
)


def _is_nonsteady_lt1_name(name: Optional[str]) -> bool:
    return bool(_NONSTEADY_LT1_RE.search(name or ""))


def extract_stream_gap_efforts(stream: dict, durations_sec: Tuple[int, ...]) -> Dict[int, float]:
    """Returns best moving-time GAP speed (m/s) per requested duration (seconds) from a stream."""
    if not stream or not stream.get("time") or not durations_sec:
        return {}
    san = stream if "dt" in stream and "is_pause" in stream else sanitize_hr_stream(stream)
    dts = san["dt"]
    vel = san["velocity_smooth"]
    grade = san["grade_smooth"]
    gap_arr = san["gap"]
    if not any(v is not None for v in vel) and not any(g is not None for g in gap_arr):
        return {}

    cum_t = [0.0]
    cum_d = [0.0]
    for i in range(len(dts)):
        d = dts[i]
        v = vel[i]
        gp = gap_arr[i]
        if d <= 0.0:
            continue
        if gp is not None and 0.5 <= gp <= 7.5:
            if v is not None and v < 0.5:
                continue
            gv = gp
        elif v is not None and 0.5 <= v <= 7.5:
            gv = v * _minetti_gap_multiplier(grade[i])
        else:
            continue
        if gv > 7.5:
            continue
        cum_t.append(cum_t[-1] + d)
        cum_d.append(cum_d[-1] + gv * d)

    total_t = cum_t[-1]
    out: Dict[int, float] = {}
    for dur_s in durations_sec:
        if total_t < dur_s:
            continue
        best_v = 0.0
        j = 0
        for i in range(1, len(cum_t)):
            while j < i and (cum_t[i] - cum_t[j]) >= dur_s:
                span = cum_t[i] - cum_t[j]
                if dur_s <= span <= dur_s + 15.0:
                    spd = (cum_d[i] - cum_d[j]) / span
                    if spd > best_v:
                        best_v = spd
                j += 1
        if best_v >= 2.0:
            out[int(dur_s)] = best_v
    return out


def compute_sustained_max_hr(
    activities: List[SanitizedActivity],
    activity_streams: Optional[Dict[str, dict]],
    hr_curve_points: Optional[List[dict]],
    cfg: EngineConfig,
    ref_date: Optional[date] = None,
) -> Tuple[int, str]:
    """
    Derives `max_hr_used` from sustained >= 15s peaks across clean cached streams and/or
    Intervals.icu 15s-30s HR Curve points within 365 days, floored by `cfg.max_hr_default`
    and capped at 225 bpm. Eliminates single-second optical HR spikes.
    """
    today = ref_date or (max((a.activity_date for a in (activities or [])), default=None) or date.today())
    cutoff_365 = today - timedelta(days=365)
    floor_max = float(cfg.max_hr_default)
    cadence_locked_ids = {str(a.activity_id) for a in (activities or []) if getattr(a, "cadence_lock_flagged", False)}
    act_map = {str(a.activity_id): a for a in (activities or [])}

    best_stream_peak: Optional[float] = None
    for act_id, stream in (activity_streams or {}).items():
        if str(act_id) in cadence_locked_ids:
            continue
        act = act_map.get(str(act_id))
        if act is not None and (
            act.sport_type not in VALID_RUN_SPORTS
            or _is_hr_unreliable_gps(act)
            or not (cutoff_365 <= act.activity_date <= today)
        ):
            continue
        pk = compute_stream_sustained_max_hr(stream, min_duration_sec=15.0)
        if pk is not None and 120.0 <= pk <= 225.0:
            if best_stream_peak is None or pk > best_stream_peak:
                best_stream_peak = pk

    stream_ids = {str(k) for k in (activity_streams or {})}
    best_curve_peak: Optional[float] = None
    for pt in (hr_curve_points or []):
        try:
            dur_s = float(pt.get("duration_sec", 0.0))
            bpm_v = float(pt.get("bpm", 0.0))
        except (TypeError, ValueError):
            continue
        if not (15.0 <= dur_s <= 30.0) or not (120.0 <= bpm_v <= 225.0):
            continue
        aid = pt.get("activity_id")
        if aid:
            if str(aid) in cadence_locked_ids or str(aid) in stream_ids:
                continue
            linked = act_map.get(str(aid))
            if linked is not None and (
                linked.sport_type not in VALID_RUN_SPORTS
                or _is_hr_unreliable_gps(linked)
                or not (cutoff_365 <= linked.activity_date <= today)
            ):
                continue
        else:
            f_str = str(pt.get("fetched_date") or "")[:10]
            if len(f_str) == 10:
                try:
                    if (today - date.fromisoformat(f_str)).days > 365:
                        continue
                except ValueError:
                    pass
        if best_curve_peak is None or bpm_v > best_curve_peak:
            best_curve_peak = bpm_v

    best_anchor_peak: Optional[float] = None
    for anc in (getattr(cfg, "hr_test_anchors", None) or []):
        try:
            mx = float(anc.get("max_hr_bpm") or 0.0)
        except (TypeError, ValueError, AttributeError):
            continue
        if 130.0 <= mx <= 225.0 and (best_anchor_peak is None or mx > best_anchor_peak):
            best_anchor_peak = mx

    candidates: List[Tuple[float, str]] = []
    if best_stream_peak is not None:
        candidates.append((best_stream_peak, "15S_STREAM_PEAK"))
    if best_curve_peak is not None:
        candidates.append((best_curve_peak, "15S_HR_CURVE"))
    if best_anchor_peak is not None:
        candidates.append((best_anchor_peak, "TEST_ANCHOR"))

    if candidates:
        top_val, top_src = max(candidates, key=lambda x: x[0])
        if top_val >= floor_max:
            return int(round(min(225.0, top_val))), top_src

    return int(round(floor_max)), "CONFIG_DEFAULT"


def compute_stream_pa_hr_decoupling(
    stream: dict,
    warmup_sec: float = 600.0,
    min_steady_sec: float = 1800.0,
    cooldown_sec: float = 180.0,
) -> Optional[dict]:
    """
    Computes internal Pa:Hr Decoupling from a cached activity stream via half-split GAP EF ratio:
      1. Collects moving samples and trims `warmup_sec` / `cooldown_sec` in moving time.
      2. Rejects steady windows containing any internal wall-clock pause > 120 s.
      3. Computes Grade-Adjusted Speed (GAP m/s) via Intervals.icu `gap` stream or Minetti grade cost.
      4. Rejects positive progression (`pace_shift_pct > 4.0%`), extreme collapse (`< -15.0%`),
         and erratic/interval sessions (60s-smoothed GAP CV > 18.0%).
      5. Reports `pa_hr_pct = (1.0 - ef_2 / ef_1) * 100.0` (`method = "EF_RATIO"`).
    """
    san = stream if "dt" in stream and "is_pause" in stream else sanitize_hr_stream(stream)
    times = san["time"]
    hrs = san["heartrate"]
    dts = san["dt"]
    vel = san["velocity_smooth"]
    grade = san["grade_smooth"]
    gap_stream = san["gap"]

    n = len(times)
    if n < 30:
        return None
    has_vel = any(v is not None for v in vel)
    has_gap = any(g is not None for g in gap_stream)
    if not has_vel and not has_gap:
        return None

    moving_samples: List[Tuple[float, float, float, float]] = []
    for i in range(n):
        if dts[i] <= 0.0:
            continue
        hr_v = hrs[i]
        if hr_v is None:
            continue
        g_ms = gap_stream[i]
        v_ms = vel[i]
        if g_ms is not None and 0.5 <= g_ms <= 8.0:
            if v_ms is not None and v_ms < 1.0:
                continue
            eff_gap = g_ms
        elif v_ms is not None and 1.0 <= v_ms <= 8.0:
            eff_gap = v_ms * _minetti_gap_multiplier(grade[i])
        else:
            continue
        moving_samples.append((eff_gap, hr_v, dts[i], float(times[i])))

    total_moving_dt = sum(s[2] for s in moving_samples)
    wu = max(0.0, float(warmup_sec))
    cd = max(0.0, float(cooldown_sec))
    trim_end = total_moving_dt - cd
    if trim_end - wu < min_steady_sec:
        return None

    steady_samples: List[Tuple[float, float, float, float]] = []
    cum_m = 0.0
    for g_ms, hr_v, seg_dt, wall_t in moving_samples:
        seg_start = cum_m
        seg_end = cum_m + seg_dt
        cum_m = seg_end
        lo = max(seg_start, wu)
        hi = min(seg_end, trim_end)
        if hi > lo + 1e-6:
            steady_samples.append((g_ms, hr_v, hi - lo, wall_t))

    total_dt = sum(s[2] for s in steady_samples)
    if total_dt < min_steady_sec or len(steady_samples) < 2:
        return None

    max_pause_sec = 0.0
    for k in range(1, len(steady_samples)):
        wall_gap = steady_samples[k][3] - steady_samples[k - 1][3]
        if wall_gap > max_pause_sec:
            max_pause_sec = wall_gap
    if max_pause_sec > 120.0:
        return None

    half_dt = total_dt / 2.0
    cum_dt = 0.0
    h1_gap = h1_hr = h1_dt = 0.0
    h2_gap = h2_hr = h2_dt = 0.0
    for g_ms, hr_v, seg_dt, _ in steady_samples:
        if cum_dt + seg_dt <= half_dt:
            h1_gap += g_ms * seg_dt
            h1_hr += hr_v * seg_dt
            h1_dt += seg_dt
        elif cum_dt >= half_dt:
            h2_gap += g_ms * seg_dt
            h2_hr += hr_v * seg_dt
            h2_dt += seg_dt
        else:
            part1 = half_dt - cum_dt
            part2 = seg_dt - part1
            h1_gap += g_ms * part1
            h1_hr += hr_v * part1
            h1_dt += part1
            h2_gap += g_ms * part2
            h2_hr += hr_v * part2
            h2_dt += part2
        cum_dt += seg_dt

    if h1_dt <= 0.0 or h2_dt <= 0.0:
        return None

    mean_gap_1 = h1_gap / h1_dt
    mean_gap_2 = h2_gap / h2_dt
    mean_hr_1 = h1_hr / h1_dt
    mean_hr_2 = h2_hr / h2_dt
    if mean_gap_1 <= 0.5 or mean_hr_1 < 60.0 or mean_hr_2 < 60.0:
        return None

    pace_shift_pct = (mean_gap_2 - mean_gap_1) / mean_gap_1 * 100.0
    if pace_shift_pct > 4.0 or pace_shift_pct < -15.0:
        return None

    m_s = len(steady_samples)
    mids: List[float] = []
    acc_t = 0.0
    for _, _, seg_dt, _ in steady_samples:
        mids.append(acc_t + seg_dt * 0.5)
        acc_t += seg_dt

    half_win_s = 30.0
    l_ptr = 0
    r_ptr = 0
    win_dt = 0.0
    win_g = 0.0
    sm_gaps: List[float] = []
    for i in range(m_s):
        tc = mids[i]
        while r_ptr < m_s and mids[r_ptr] <= tc + half_win_s:
            g_r, _, d_r, _ = steady_samples[r_ptr]
            win_dt += d_r
            win_g += g_r * d_r
            r_ptr += 1
        while l_ptr < m_s and mids[l_ptr] < tc - half_win_s:
            g_l, _, d_l, _ = steady_samples[l_ptr]
            win_dt -= d_l
            win_g -= g_l * d_l
            l_ptr += 1
        sm_gaps.append((win_g / win_dt) if win_dt > 0.0 else steady_samples[i][0])

    gap_mean = statistics.mean(sm_gaps)
    gap_cv_pct = (statistics.stdev(sm_gaps) / gap_mean * 100.0) if (len(sm_gaps) > 2 and gap_mean > 0.0) else 0.0
    if gap_cv_pct > 18.0:
        return None

    ef_1 = mean_gap_1 / mean_hr_1
    ef_2 = mean_gap_2 / mean_hr_2
    pa_hr_pct = (1.0 - ef_2 / ef_1) * 100.0
    if not (-15.0 <= pa_hr_pct <= 30.0):
        return None

    steady_avg_hr = (h1_hr + h2_hr) / total_dt
    return {
        "pa_hr_pct": round(pa_hr_pct, 2),
        "steady_avg_hr": round(steady_avg_hr, 1),
        "steady_duration_min": round(total_dt / 60.0, 1),
        "ef_1": round(ef_1, 5),
        "ef_2": round(ef_2, 5),
        "half1_hr": round(mean_hr_1, 1),
        "half2_hr": round(mean_hr_2, 1),
        "pace_shift_pct": round(pace_shift_pct, 2),
        "gap_cv_pct": round(gap_cv_pct, 1),
        "max_pause_sec": round(max_pause_sec, 1),
        "method": "EF_RATIO",
    }


def enrich_activities_with_stream_pahr(
    activities: List[ActivityIn],
    activity_streams: Optional[Dict[str, dict]],
) -> List[ActivityIn]:
    """
    Populates missing `pa_hr_decoupling` on steady >= 45m running activities using
    internally computed Minetti/GAP stream Pa:Hr Decoupling before sanitization.
    """
    if not activities or not activity_streams:
        return list(activities or [])
    out: List[ActivityIn] = []
    for a in activities:
        if (
            a.pa_hr_decoupling is None
            and a.sport_type in VALID_RUN_SPORTS
            and float(a.duration_min or 0.0) >= 45.0
            and not a.is_interval_or_race
            and str(a.activity_id) in activity_streams
        ):
            res = compute_stream_pa_hr_decoupling(activity_streams[str(a.activity_id)])
            if res is not None:
                out.append(a.model_copy(update={"pa_hr_decoupling": res["pa_hr_pct"]}))
                continue
        out.append(a)
    return out


def compute_stream_time_in_zones(stream: dict, zones: List[dict]) -> Optional[Dict[str, float]]:
    """Bins clean stream HR durations into AdaptRun's active Z1..Z5 boundaries (minutes)."""
    if not stream or not zones:
        return None
    z_map = {str(z.get("zone") or "").upper(): z for z in zones if isinstance(z, dict)}
    if not all(k in z_map for k in ("Z1", "Z2", "Z3", "Z4", "Z5")):
        return None

    z1_max = float(z_map["Z1"]["hr_max"])
    z2_max = float(z_map["Z2"]["hr_max"])
    z3_max = float(z_map["Z3"]["hr_max"])
    z4_max = float(z_map["Z4"]["hr_max"])

    san = stream if "dt" in stream and "is_pause" in stream else sanitize_hr_stream(stream)
    hrs = san["heartrate"]
    dts = san["dt"]
    pauses = san["is_pause"]

    secs = {"Z1": 0.0, "Z2": 0.0, "Z3": 0.0, "Z4": 0.0, "Z5": 0.0}
    for i in range(len(hrs)):
        if dts[i] <= 0.0 or hrs[i] is None:
            continue
        h = hrs[i]
        d = dts[i]
        if h <= z1_max + 0.5:
            secs["Z1"] += d
        elif h <= z2_max + 0.5:
            secs["Z2"] += d
        elif h <= z3_max + 0.5:
            secs["Z3"] += d
        elif h <= z4_max + 0.5:
            secs["Z4"] += d
        else:
            secs["Z5"] += d

    tot_min = sum(secs.values()) / 60.0
    if tot_min < 5.0:
        return None
    return {zk: round(sv / 60.0, 2) for zk, sv in secs.items()}


def apply_local_stream_time_in_zones(
    sanitized_activities: List[SanitizedActivity],
    activity_streams: Optional[Dict[str, dict]],
    zones_info: Optional[dict],
) -> int:
    """
    Recomputes `time_in_zones_min` locally from cached streams against AdaptRun's active zones
    so workout compliance and 80/20 TID never grade against stale Intervals.icu zones.
    """
    if not sanitized_activities or not activity_streams or not zones_info:
        return 0
    zones = zones_info.get("zones") or []
    if not zones:
        return 0
    updated = 0
    for act in sanitized_activities:
        if act.sport_type not in VALID_RUN_SPORTS or act.cadence_lock_flagged:
            continue
        stream = activity_streams.get(str(act.activity_id))
        if not stream:
            continue
        tiz = compute_stream_time_in_zones(stream, zones)
        if tiz is not None:
            act.time_in_zones_min = tiz
            updated += 1
    return updated


def _extract_lthr_30m_final20_hr(stream: dict) -> Optional[float]:
    """
    For a 30m LTHR Field Test, finds the highest sustained 30m contiguous block and
    returns the average HR of its FINAL 20 minutes (discarding the first 10 minutes
    of that 30-min effort block, per Joe Friel's 30m LTHR protocol).
    Segments holding 1750-1799s of clean HR (e.g. after a scrubbed optical spike bucket)
    are evaluated as a single whole-segment block so minor dropouts never drop the test.
    """
    san = stream if "dt" in stream and "is_pause" in stream else sanitize_hr_stream(stream)
    times = san["time"]
    hrs = san["heartrate"]
    dts = san["dt"]
    pauses = san["is_pause"]
    n = len(times)
    if n == 0:
        return None

    # Build contiguous valid HR segments
    segments: List[List[Tuple[float, float]]] = []
    cur: List[Tuple[float, float]] = []
    last_t: Optional[float] = None
    for i in range(n):
        if pauses[i]:
            if cur:
                segments.append(cur)
                cur = []
            last_t = None
        if hrs[i] is not None and dts[i] > 0.0:
            if last_t is not None and (times[i] - last_t) > 15.0:
                if cur:
                    segments.append(cur)
                    cur = []
            cur.append((hrs[i], dts[i]))
            last_t = times[i]
    if cur:
        segments.append(cur)

    best_30m_avg: Optional[float] = None
    best_final20_avg: Optional[float] = None
    for seg in segments:
        seg_total = sum(d for _, d in seg)
        if seg_total < 1750.0:
            continue
        block_sec = min(1800.0, seg_total)
        # Prefix arrays for fast 30m block + trailing 20m slice evaluation
        m = len(seg)
        pref_t = [0.0] * (m + 1)
        pref_w = [0.0] * (m + 1)
        for idx, (hv, dv) in enumerate(seg):
            pref_t[idx + 1] = pref_t[idx] + dv
            pref_w[idx + 1] = pref_w[idx] + hv * dv

        l = 0
        mid = 0
        for r in range(m):
            end_t = pref_t[r + 1]
            if end_t < block_sec - 1e-6:
                continue
            start_30_t = max(0.0, end_t - block_sec)
            start_20_t = end_t - 1200.0
            while l + 1 < r and pref_t[l + 1] <= start_30_t:
                l += 1
            while mid + 1 < r and pref_t[mid + 1] <= start_20_t:
                mid += 1
            # Exact weighted sums using fractional edge interpolation
            frac_l = max(0.0, start_30_t - pref_t[l])
            w30 = (pref_w[r + 1] - pref_w[l]) - frac_l * seg[l][0]
            avg30 = w30 / block_sec

            frac_m = max(0.0, start_20_t - pref_t[mid])
            w20 = (pref_w[r + 1] - pref_w[mid]) - frac_m * seg[mid][0]
            avg20 = w20 / 1200.0
            if best_30m_avg is None or avg30 > best_30m_avg:
                best_30m_avg = avg30
                best_final20_avg = avg20
    return round(best_final20_avg, 1) if best_final20_avg is not None else None


AET_FULL_PROTOCOL_MIN_SEC = 72 * 60.0


def _aet_test_trim_sec(stream: dict) -> Tuple[float, float]:
    """
    Warmup/cooldown trim for a 60m AeT Drift Test stream. A full AdaptRun protocol stream (>= 72m:
    15m warmup + 60m steady + 5m cooldown) trims 15m/5m; standalone ~60m tests keep a 10m warmup trim.
    """
    times = [t for t in (stream.get("time") or []) if t is not None]
    span = (float(times[-1]) - float(times[0])) if len(times) >= 2 else 0.0
    if span >= AET_FULL_PROTOCOL_MIN_SEC:
        return 900.0, 300.0
    return 600.0, 0.0


def should_clear_scheduled_calibration_test(
    sched: Optional[dict],
    activities: Optional[List],
    today: date,
) -> bool:
    """
    True when a persisted opt-in calibration test schedule is complete (a matching test run synced on or
    after its scheduled date) or expired (its scheduled date has passed).
    """
    if not isinstance(sched, dict) or not sched.get("scheduled_date"):
        return False
    s_date = str(sched["scheduled_date"])[:10]
    if s_date < today.isoformat():
        return True
    return any(
        getattr(a, "activity_date", None) is not None
        and a.activity_date.isoformat() >= s_date
        and (is_lthr_calibration_name(a.name) or is_aet_calibration_name(a.name))
        for a in (activities or [])
    )


def detect_completed_calibration_tests(
    activities: List[SanitizedActivity],
    activity_streams: Optional[Dict[str, dict]] = None,
    prescriptions: Optional[List[PrescriptionRecord]] = None,
) -> List[dict]:
    """
    Automatically recognizes completed `[AdaptRun] 30m LTHR Calibration Test` and
    `[AdaptRun] 60m AeT Drift Test` activities from title tags or locked calibration prescriptions.
    """
    rx_by_day = {p.day: p.workout_type.upper() for p in (prescriptions or [])}
    detected: List[dict] = []
    for a in (activities or []):
        if a.sport_type not in VALID_RUN_SPORTS or a.cadence_lock_flagged or _is_hr_unreliable_gps(a):
            continue
        rx_wt = rx_by_day.get(a.activity_date)
        stream = (activity_streams or {}).get(str(a.activity_id))

        is_lthr_test = is_lthr_calibration_name(a.name) or rx_wt == "CALIBRATION_LTHR_30M"
        is_aet_test = is_aet_calibration_name(a.name) or rx_wt == "CALIBRATION_AET_60M"

        if is_lthr_test and float(a.duration_min or 0.0) >= 28.0:
            lt2_hr = _extract_lthr_30m_final20_hr(stream) if stream else None
            if lt2_hr is None and a.avg_hr and 110.0 <= float(a.avg_hr) <= 215.0 and float(a.duration_min) <= 40.0:
                lt2_hr = float(a.avg_hr)
            if lt2_hr is not None and 110.0 <= lt2_hr <= 215.0:
                detected.append({
                    "id": f"auto_lthr_{a.activity_id}",
                    "test_date": a.activity_date.isoformat(),
                    "test_type": "LTHR_30M",
                    "lt1_bpm": None,
                    "lt2_bpm": int(round(lt2_hr)),
                    "max_hr_bpm": None,
                    "source": "AUTO_DETECTED",
                    "activity_id": str(a.activity_id),
                    "notes": f"Auto-detected 30m LTHR test (final 20m avg {lt2_hr:.0f} bpm) from '{a.name}'.",
                })
        elif is_aet_test and float(a.duration_min or 0.0) >= 55.0:
            pahr_res = None
            if stream:
                wu_sec, cd_sec = _aet_test_trim_sec(stream)
                pahr_res = compute_stream_pa_hr_decoupling(
                    stream, warmup_sec=wu_sec, min_steady_sec=2400.0, cooldown_sec=cd_sec,
                )
            if pahr_res is not None:
                drift = pahr_res["pa_hr_pct"]
                hr_val = pahr_res["steady_avg_hr"]
            elif a.pa_hr_decoupling is not None and a.avg_hr is not None:
                drift = float(a.pa_hr_decoupling)
                hr_val = float(a.avg_hr)
            else:
                drift = None
                hr_val = None
            if drift is not None and hr_val is not None and drift <= 5.5 and 90.0 <= hr_val <= 195.0:
                detected.append({
                    "id": f"auto_aet_{a.activity_id}",
                    "test_date": a.activity_date.isoformat(),
                    "test_type": "AET_DRIFT_60M",
                    "lt1_bpm": int(round(hr_val)),
                    "lt2_bpm": None,
                    "max_hr_bpm": None,
                    "source": "AUTO_DETECTED",
                    "activity_id": str(a.activity_id),
                    "drift_pct": round(drift, 2),
                    "is_lower_bound": bool(drift < 3.5),
                    "notes": f"Auto-detected 60m AeT Drift test ({hr_val:.0f} bpm @ {drift:.1f}% Pa:Hr) from '{a.name}'.",
                })
    return detected


def estimate_candidate_lt2(
    activities: List[SanitizedActivity],
    activity_streams: Optional[Dict[str, dict]],
    hr_curve_points: Optional[List[dict]],
    max_hr_used: int,
    rhr_base: float,
    cfg: EngineConfig,
    auto_detected_tests: Optional[List[dict]] = None,
    ref_date: Optional[date] = None,
    cs_fit: Optional[dict] = None,
) -> dict:
    """
    4-tier empirical LT2 (LTHR) hierarchy:
      1. Recent formal test (<= 90d LAB_LACTATE or 30m LTHR field test) -> HIGH
      2. 90-day maximal sustained peak max(0.95*20m, 0.98*30m, 1.00*60m) passing duration-specific
         maximality (race/test tag, GAP >= 0.97*(CS+D'/t) with SE-passing CS, or >= 0.90*HRmax) -> HIGH
      3. 365-day / sub-maximal 90-day HR Curve / stream fallback -> LOW (STALE)
      4. Cold-start Karvonen 88% HRR fallback -> LOW (COLD_START)
    """
    today = ref_date or (max((a.activity_date for a in activities), default=None) or date.today())
    cadence_locked_ids = {str(a.activity_id) for a in (activities or []) if getattr(a, "cadence_lock_flagged", False)}
    act_map = {str(a.activity_id): a for a in (activities or [])}

    # Tier 1: Recent formal test <= 90 days
    all_tests = list(getattr(cfg, "hr_test_anchors", None) or []) + list(auto_detected_tests or [])
    recent_lt2_tests = []
    for t in all_tests:
        if t.get("lt2_bpm") is None or t.get("test_type") not in ("LAB_LACTATE", "LTHR_30M"):
            continue
        try:
            td = date.fromisoformat(str(t["test_date"])[:10])
        except ValueError:
            continue
        age = (today - td).days
        if 0 <= age <= 90:
            prio = 1 if t.get("test_type") == "LAB_LACTATE" else 0
            recent_lt2_tests.append((td, prio, age, t))
    if recent_lt2_tests:
        recent_lt2_tests.sort(key=lambda x: (x[0], x[1]), reverse=True)
        td, _, age, best_t = recent_lt2_tests[0]
        lt2_val = max(110, min(215, int(round(float(best_t["lt2_bpm"])))))
        src_lbl = "LAB_TEST" if best_t["test_type"] == "LAB_LACTATE" else "FIELD_TEST"
        return {
            "lt2_bpm": lt2_val,
            "source": src_lbl,
            "status": "FORMAL_TEST",
            "confidence": "HIGH",
            "tier": 1,
            "is_stale": False,
            "is_formal_test": True,
            "anchor_date": td.isoformat(),
            "anchor_age_days": age,
            "provenance": f"{lt2_val} bpm from {best_t['test_type']} ({td.isoformat()})",
            "supporting_runs": [{
                "date": td.isoformat(),
                "name": best_t.get("notes") or best_t["test_type"],
                "window": best_t["test_type"],
                "peak_hr": lt2_val,
                "implied_lt2": lt2_val,
                "source": src_lbl,
            }],
        }

    window_mults = ((1200, 0.95, "20m"), (1800, 0.98, "30m"), (3600, 1.00, "60m"))
    cutoff_90 = today - timedelta(days=90)
    cutoff_365 = today - timedelta(days=365)

    stream_ids = {str(k) for k in (activity_streams or {})}

    def _parse_iso(val) -> Optional[date]:
        try:
            return date.fromisoformat(str(val)[:10])
        except (TypeError, ValueError):
            return None

    cs_se_ok = bool(cs_fit and cs_fit.get("se_passed"))
    cs_ms = float(cs_fit.get("cs_speed_ms") or 0.0) if cs_se_ok else 0.0
    cs_d_prime = float(cs_fit.get("d_prime_m") or 0.0) if cs_se_ok else 0.0
    max_floor_90 = 0.90 * float(max_hr_used)
    hard_floor_85 = 0.85 * float(max_hr_used)
    mod_floor_80 = 0.80 * float(max_hr_used)

    def _is_maximal_effort(peak_hr: float, dur_sec: float, act: Optional[SanitizedActivity], stream: Optional[dict] = None) -> bool:
        """Duration-specific maximality gate (M-03): race/test tag, SE-passing CS pace, or >= 90% MaxHR."""
        if peak_hr >= max_floor_90:
            return True
        if peak_hr < mod_floor_80:
            return False
        if act is not None:
            name_l = (act.name or "").lower()
            is_race_tag = (
                bool(re.search(r"\b(race|time\s*trial|parkrun|marathon|half\s*marathon|10k|5k|tt)\b", name_l))
                and not bool(
                    re.search(
                        r"\b(easy|strides|intervals?|tempo|build|workout|pace|progression|fartlek|warm\s*up|cool\s*down|warmup|cooldown)\b",
                        name_l,
                    )
                )
            )
            if peak_hr >= hard_floor_85 and (is_lthr_calibration_name(act.name) or is_race_tag):
                return True
            if cs_se_ok and cs_ms > 0.0 and 0.0 < dur_sec <= 1800.0:
                eff_ms = None
                if stream is not None:
                    eff_ms = extract_stream_gap_efforts(stream, (int(round(dur_sec)),)).get(int(round(dur_sec)))
                if eff_ms is None:
                    eff_pace = act.gap_sec_km or act.avg_pace_sec_km
                    eff_ms = (1000.0 / float(eff_pace)) if (eff_pace and float(eff_pace) > 0.0) else None
                if eff_ms is None and float(act.duration_min or 0.0) > 0.0 and float(act.distance_km or 0.0) > 0.0:
                    eff_ms = (float(act.distance_km) * 1000.0) / (float(act.duration_min) * 60.0)
                if eff_ms is not None and eff_ms >= 0.97 * (cs_ms + cs_d_prime / dur_sec):
                    return True
        return False

    # Stream-computed sustained peaks (scrubbed of optical spikes & cadence lock). Each stream inside
    # the 365-day window is scanned exactly once; 90-day candidates are a partition of the result.
    stream_cands: List[dict] = []
    for act_id, stream in (activity_streams or {}).items():
        if str(act_id) in cadence_locked_ids:
            continue
        act = act_map.get(str(act_id))
        if act is None:
            continue
        if act.sport_type not in VALID_RUN_SPORTS or _is_hr_unreliable_gps(act):
            continue
        if not (cutoff_365 <= act.activity_date <= today) or float(act.duration_min or 0.0) < 20.0:
            continue
        peaks = compute_stream_peak_hrs(stream, windows_sec=(1200, 1800, 3600))
        for sec, mult, w_lbl in window_mults:
            pk = peaks.get(sec)
            if pk is not None and 80.0 <= pk <= 225.0:
                stream_cands.append({
                    "date": act.activity_date.isoformat(),
                    "name": act.name,
                    "window": w_lbl,
                    "duration_sec": sec,
                    "peak_hr": round(pk, 1),
                    "implied_lt2": int(round(pk * mult)),
                    "source": "STREAM",
                    "activity_id": str(act_id),
                    "age_days": (today - act.activity_date).days,
                    "is_maximal": _is_maximal_effort(pk, float(sec), act, stream),
                })

    def _curve_candidates(win_days: int) -> List[dict]:
        """Intervals.icu HR Curve anchors for `win_days`, with linkage, window and staleness checks."""
        win_cutoff = cutoff_90 if win_days == 90 else cutoff_365
        max_fetch_age = 45 if win_days == 90 else 365
        items: List[dict] = []
        for pt in (hr_curve_points or []):
            try:
                if int(pt.get("window_days", 90)) != win_days:
                    continue
                dur_s = float(pt["duration_sec"])
                bpm_v = float(pt["bpm"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (80.0 <= bpm_v <= 225.0):
                continue
            aid = pt.get("activity_id")
            if aid and (str(aid) in cadence_locked_ids or str(aid) in stream_ids):
                # Locally scrubbed streams are authoritative over raw HR Curve peaks for that activity
                continue
            matched_act = act_map.get(str(aid)) if aid else None
            if matched_act is not None:
                if _is_hr_unreliable_gps(matched_act) or matched_act.sport_type not in VALID_RUN_SPORTS:
                    continue
                if not (win_cutoff <= matched_act.activity_date <= today):
                    continue
            else:
                f_date = _parse_iso(pt.get("fetched_date"))
                if f_date is not None and (today - f_date).days > max_fetch_age:
                    continue
            for sec, mult, w_lbl in window_mults:
                if abs(dur_s - sec) <= 20.0:
                    a_date = matched_act.activity_date.isoformat() if matched_act else str(pt.get("fetched_date") or today.isoformat())
                    a_name = matched_act.name if matched_act else f"Intervals.icu {win_days}d HR Curve"
                    age_d = (today - matched_act.activity_date).days if matched_act else None
                    items.append({
                        "date": a_date,
                        "name": a_name,
                        "window": w_lbl,
                        "duration_sec": sec,
                        "peak_hr": round(bpm_v, 1),
                        "implied_lt2": int(round(bpm_v * mult)),
                        "source": f"HR_CURVE_{win_days}D",
                        "activity_id": str(aid) if aid else None,
                        "age_days": age_d,
                        "is_maximal": _is_maximal_effort(bpm_v, float(sec), matched_act),
                    })
                    break
        return items

    def _rank(items: List[dict]) -> List[dict]:
        return sorted(items, key=lambda x: (-x["implied_lt2"], -x["peak_hr"], 0 if x["source"] == "STREAM" else 1))

    curve_90 = _curve_candidates(90)
    curve_365 = _curve_candidates(365)
    cands_90 = _rank([c for c in stream_cands if c["age_days"] <= 90] + curve_90)
    cands_365 = _rank(stream_cands + curve_365)

    maximal_90 = [c for c in cands_90 if c.get("is_maximal")]
    if maximal_90:
        top_90 = maximal_90[0]
        indep_keys = {
            (str(c["activity_id"]) if c.get("activity_id") else f"{c['date']}:{c['source']}:{c['duration_sec']}")
            for c in maximal_90
        }
        lt2_val = max(110, min(215, top_90["implied_lt2"]))
        return {
            "lt2_bpm": lt2_val,
            "source": "HR_CURVE_90D" if top_90["source"] != "STREAM" else "STREAM_90D",
            "status": "HIGH_90D",
            "confidence": "HIGH",
            "tier": 2,
            "is_stale": False,
            "is_formal_test": False,
            "independent_qual_count": len(indep_keys),
            "anchor_date": top_90["date"],
            "anchor_age_days": top_90.get("age_days"),
            "provenance": f"{lt2_val} bpm = {round(top_90['implied_lt2'] / max(1.0, top_90['peak_hr']) * 100)}% of {top_90['window']} peak {top_90['peak_hr']:.0f} bpm ({top_90['name']})",
            "supporting_runs": cands_90[:5],
        }

    # Tier 3: 365-day or sub-maximal 90-day fallback (STALE / LOW)
    qual_365 = [c for c in cands_365 if c.get("is_maximal") or c["peak_hr"] >= hard_floor_85]
    if not qual_365:
        qual_365 = [c for c in cands_365 if c["peak_hr"] >= mod_floor_80]
    if qual_365:
        top_365 = qual_365[0]
        lt2_val = max(110, min(215, top_365["implied_lt2"]))
        return {
            "lt2_bpm": lt2_val,
            "source": "HR_CURVE_365D",
            "status": "STALE",
            "confidence": "LOW",
            "tier": 3,
            "is_stale": True,
            "is_formal_test": False,
            "independent_qual_count": 0,
            "anchor_date": top_365["date"],
            "anchor_age_days": top_365.get("age_days") if top_365.get("age_days") is not None else 91,
            "provenance": f"{lt2_val} bpm from 365d/sub-maximal fallback ({top_365['window']} peak {top_365['peak_hr']:.0f} bpm; no verified maximal >=20m effort in 90d)",
            "supporting_runs": qual_365[:5],
        }

    # Tier 4: Cold-start fallback (88% HRR)
    lt2_cold = max(110, min(215, int(round(rhr_base + 0.88 * (float(max_hr_used) - rhr_base)))))
    return {
        "lt2_bpm": lt2_cold,
        "source": "COLD_START",
        "status": "COLD_START",
        "confidence": "LOW",
        "tier": 4,
        "is_stale": False,
        "is_formal_test": False,
        "anchor_date": None,
        "anchor_age_days": None,
        "provenance": f"{lt2_cold} bpm cold-start fallback (88% HRR; sync sustained >=20m runs or HR Curve)",
        "supporting_runs": [],
    }


def _filter_lt1_drift_outliers(stable: List[dict], drift: List[dict], diag: dict) -> List[dict]:
    """
    Drops isolated fatigued/dehydrated drift runs contradicted by a stronger cluster of verified
    `< 5%` stable runs at or above the same HR: a drift run at HR h is an outlier when
    `stable_at_or_above(h) >= max(3, 2 * drift_at_or_below(h))`. Outliers are counted in
    `diag["excluded_drift_outliers"]` rather than pulling the LT1 bracket down.
    """
    stable_hrs = [r["steady_hr"] for r in stable]
    drift_hrs = [r["steady_hr"] for r in drift]
    kept: List[dict] = []
    for r in drift:
        h = r["steady_hr"]
        stable_at_or_above = sum(1 for s in stable_hrs if s >= h)
        drift_at_or_below = sum(1 for d in drift_hrs if d <= h)
        if stable_at_or_above >= max(3, 2 * drift_at_or_below):
            diag["excluded_drift_outliers"] = diag.get("excluded_drift_outliers", 0) + 1
        else:
            kept.append(r)
    return kept


def estimate_candidate_lt1(
    activities: List[SanitizedActivity],
    activity_streams: Optional[Dict[str, dict]],
    lt2_bpm: int,
    cfg: EngineConfig,
    auto_detected_tests: Optional[List[dict]] = None,
    ref_date: Optional[date] = None,
    heat_acclimation_pct: Optional[float] = None,
) -> dict:
    """
    Estimates candidate LT1 (Z2 ceiling) via internal Pa:Hr Decoupling (< 5.0%) across
    qualifying steady >= 45m runs, or a recent formal LAB_LACTATE / AET_DRIFT_60M test:
      - Asymmetric heat gating: `< 5%` stable runs in GREEN/MODERATE/YELLOW/RED heat (< 27.8°C WBGT)
        remain valid lower-bound proof; outdoor `>= 5%` drift runs require verified WBGT < 22.3°C
        (unless acclimated; unknown weather is excluded), while indoor drift runs remain eligible.
      - Tiered fallbacks when < 3 strict 180d cool runs qualify:
        (a) Heat-acclimated YELLOW WBGT (22.3–25.7°C) drift runs at MEDIUM confidence, with acclimation
            (>= 80%) evaluated on each run's historical date unless `heat_acclimation_pct` is injected;
        (b) 365-day seasonal lookback at MEDIUM confidence.
      - Hill cap relaxes from 25 m/km to 30 m/km when a cached grade/GAP stream is present.
      - Isolated drift runs contradicted by a stronger stable cluster at/above their HR are dropped as outliers.
    `lt2_bpm` should be the active LT2 anchor (see `evaluate_hr_zones_full`). Clamped to [0.78, 0.90] * LT2.
    """
    from .physiology import compute_heat_acclimation

    today = ref_date or (max((a.activity_date for a in activities), default=None) or date.today())
    lt2_i = max(120, int(round(lt2_bpm)))
    lo_guard = int(round(0.78 * lt2_i))
    hi_guard = min(lt2_i - MIN_LT1_LT2_GAP_BPM, int(round(0.90 * lt2_i)))

    max_damp = float(getattr(cfg, "max_heat_dampening_pct", 45.0))
    ha_injected = heat_acclimation_pct is not None
    if ha_injected:
        cur_ha = round(max(0.0, min(100.0, float(heat_acclimation_pct))), 1)
    else:
        cur_ha = float(compute_heat_acclimation(activities, ref_day=today, max_dampening_pct=max_damp).get("acclimation_pct", 0.0))

    diag = {
        "window_days": 180,
        "tier_used": "PRIMARY_180D",
        "heat_acclimation_pct": cur_ha,
        "elev_cap_stream_m_per_km": 30.0,
        "elev_cap_no_stream_m_per_km": 25.0,
        "total_runs_180d": 0,
        "qualified_count": 0,
        "warm_stable_included": 0,
        "acclimated_yellow_included": 0,
        "seasonal_365d_included": 0,
        "excluded_short": 0,
        "excluded_interval_or_flag": 0,
        "excluded_hilly": 0,
        "excluded_hot_drift": 0,
        "excluded_unknown_weather_drift": 0,
        "excluded_extreme_heat": 0,
        "excluded_progressive": 0,
        "excluded_no_pahr": 0,
        "excluded_drift_outliers": 0,
    }

    # 1. Check recent formal Lab or 60m AeT Drift test (<= 180d)
    all_tests = list(getattr(cfg, "hr_test_anchors", None) or []) + list(auto_detected_tests or [])
    formal_lt1 = []
    for t in all_tests:
        if t.get("lt1_bpm") is None or t.get("test_type") not in ("LAB_LACTATE", "AET_DRIFT_60M"):
            continue
        try:
            td = date.fromisoformat(str(t["test_date"])[:10])
        except ValueError:
            continue
        age = (today - td).days
        if 0 <= age <= 180:
            prio = 1 if t.get("test_type") == "LAB_LACTATE" else 0
            formal_lt1.append((td, prio, age, t))
    if formal_lt1:
        formal_lt1.sort(key=lambda x: (x[0], x[1]), reverse=True)
        td, _, age, best_t = formal_lt1[0]
        raw_val = float(best_t["lt1_bpm"])
        if best_t["test_type"] == "LAB_LACTATE":
            lt1_val = max(int(round(0.72 * lt2_i)), min(min(lt2_i - MIN_LT1_LT2_GAP_BPM, int(round(0.92 * lt2_i))), int(round(raw_val))))
            status_lbl = "FORMAL_TEST"
            src_lbl = "LAB_TEST"
        else:
            lt1_val = max(lo_guard, min(hi_guard, int(round(raw_val))))
            status_lbl = "LOWER_BOUND" if best_t.get("is_lower_bound") else "FORMAL_TEST"
            src_lbl = "FIELD_TEST"
        conf = "HIGH" if age <= 90 else "MEDIUM"
        if status_lbl == "LOWER_BOUND" and conf == "HIGH":
            conf = "MEDIUM"
        diag["tier_used"] = "FORMAL_TEST"
        diag["qualified_count"] = 1
        return {
            "lt1_bpm": lt1_val,
            "source": src_lbl,
            "status": status_lbl,
            "confidence": conf,
            "lt1_tier": "FORMAL_TEST",
            "is_formal_test": True,
            "is_lower_bound": (status_lbl == "LOWER_BOUND"),
            "anchor_date": td.isoformat(),
            "anchor_age_days": age,
            "qualifying_run_count": 1,
            "unbracketed_span_days": age if status_lbl == "LOWER_BOUND" else 0,
            "provenance": f"{lt1_val} bpm from {best_t['test_type']} ({td.isoformat()})",
            "filter_diagnostics": diag,
            "supporting_runs": [{
                "date": td.isoformat(),
                "name": best_t.get("notes") or best_t["test_type"],
                "duration_min": 60,
                "steady_hr": int(round(raw_val)),
                "pa_hr_pct": best_t.get("drift_pct"),
                "wbgt_c": None,
                "wbgt_band": "TEST",
                "elev_per_km": 0.0,
                "inclusion_tag": "FORMAL_TEST",
                "role": status_lbl,
                "source": src_lbl,
            }],
        }

    # 2. Collect qualifying steady >= 45m runs across 365d (partitioned into 180d primary vs 181-365d seasonal)
    cutoff_90 = today - timedelta(days=90)
    cutoff_180 = today - timedelta(days=180)
    cutoff_365 = today - timedelta(days=365)
    primary_90d: List[dict] = []
    primary_180d: List[dict] = []
    acclimated_yellow_drift_180d: List[dict] = []
    seasonal_365d: List[dict] = []
    ha_day_cache: Dict[date, float] = {}

    for a in (activities or []):
        if a.sport_type not in VALID_RUN_SPORTS:
            continue
        if not (cutoff_365 <= a.activity_date <= today):
            continue
        is_180d = a.activity_date >= cutoff_180
        is_90d = a.activity_date >= cutoff_90
        if is_180d:
            diag["total_runs_180d"] += 1

        if float(a.duration_min or 0.0) < 45.0:
            if is_180d:
                diag["excluded_short"] += 1
            continue
        if (
            a.is_interval_or_race
            or a.cadence_lock_flagged
            or _is_hr_unreliable_gps(a)
            or is_lthr_calibration_name(a.name)
            or _is_nonsteady_lt1_name(a.name)
        ):
            if is_180d:
                diag["excluded_interval_or_flag"] += 1
            continue

        stream = (activity_streams or {}).get(str(a.activity_id))
        has_grade_or_gap_stream = bool(
            stream
            and (
                any(v is not None for v in (stream.get("gap") or []))
                or any(v is not None for v in (stream.get("grade_smooth") or []))
            )
        )
        elev_cap = 30.0 if has_grade_or_gap_stream else 25.0
        elev_per_km = round(float(a.elevation_gain_m or 0.0) / float(a.distance_km), 1) if float(a.distance_km or 0.0) > 0.0 else 0.0
        if elev_per_km > elev_cap:
            if is_180d:
                diag["excluded_hilly"] += 1
            continue

        name_l = (a.name or "").lower()
        is_indoor = (a.sport_type == "VirtualRun") or any(tok in name_l for tok in ("treadmill", "indoor", "zwift"))
        wbgt_c: Optional[float] = None
        wbgt_band = "INDOOR" if is_indoor else "UNKNOWN"
        if not is_indoor:
            est_wbgt = activity_ambient_wbgt_c(a)
            if est_wbgt is not None:
                wbgt_c = est_wbgt
                wbgt_band = classify_acsm_wbgt_band(wbgt_c)

        pa_hr: Optional[float] = None
        steady_hr: Optional[float] = None
        data_src = "ACTIVITY"
        if stream is not None:
            res = compute_stream_pa_hr_decoupling(stream, warmup_sec=600.0, min_steady_sec=1800.0)
            if res is None:
                if is_180d:
                    diag["excluded_progressive"] += 1
                continue
            pa_hr = res["pa_hr_pct"]
            steady_hr = res["steady_avg_hr"]
            data_src = "STREAM"
        elif a.pa_hr_decoupling is not None and a.avg_hr is not None:
            pa_hr = float(a.pa_hr_decoupling)
            steady_hr = float(a.avg_hr)
        else:
            if is_180d:
                diag["excluded_no_pahr"] += 1
            continue

        if not (80.0 <= steady_hr <= 215.0):
            if is_180d:
                diag["excluded_no_pahr"] += 1
            continue

        # Asymmetric heat gating
        if wbgt_c is not None and wbgt_c >= 27.8:
            if is_180d:
                diag["excluded_extreme_heat"] += 1
            continue

        entry = {
            "date": a.activity_date.isoformat(),
            "act_date": a.activity_date,
            "name": a.name,
            "duration_min": int(round(float(a.duration_min))),
            "steady_hr": round(steady_hr, 1),
            "pa_hr_pct": round(pa_hr, 2),
            "wbgt_c": wbgt_c,
            "wbgt_band": wbgt_band,
            "elev_per_km": elev_per_km,
            "source": data_src,
            "role": "STABLE" if pa_hr < 5.0 else "DRIFT",
            "inclusion_tag": "COOL",
        }

        if pa_hr < 5.0:
            if wbgt_c is not None and wbgt_c >= 22.3:
                entry["inclusion_tag"] = "WARM_STABLE"
            if is_180d:
                primary_180d.append(entry)
                if is_90d:
                    primary_90d.append(entry)
            else:
                seasonal_365d.append(entry)
        else:
            if is_indoor or (wbgt_c is not None and wbgt_c < 22.3):
                if is_180d:
                    primary_180d.append(entry)
                    if is_90d:
                        primary_90d.append(entry)
                else:
                    seasonal_365d.append(entry)
            elif wbgt_c is None:
                if is_180d:
                    diag["excluded_unknown_weather_drift"] += 1
            elif wbgt_c < 25.7:
                if is_180d:
                    diag["excluded_hot_drift"] += 1
                    # Heat Acclimation is judged on the run's own historical date: current mid-summer
                    # acclimation must not retroactively excuse an unacclimated spring heat-shock run.
                    # An explicit caller-injected acclimation always overrides (unit-test seam).
                    if ha_injected:
                        run_ha = cur_ha
                    else:
                        if a.activity_date not in ha_day_cache:
                            ha_day_cache[a.activity_date] = float(
                                compute_heat_acclimation(activities, ref_day=a.activity_date, max_dampening_pct=max_damp).get("acclimation_pct", 0.0)
                            )
                        run_ha = ha_day_cache[a.activity_date]
                    if run_ha >= 80.0:
                        acclimated_yellow_drift_180d.append(entry)
            else:
                if is_180d:
                    diag["excluded_hot_drift"] += 1

    if len(primary_90d) >= 5:
        qualifying = list(primary_90d)
        window_days = 90
        warm_cnt = sum(1 for r in qualifying if r["inclusion_tag"] == "WARM_STABLE")
        tier_used = "WARM_STABLE_90D" if warm_cnt > 0 else "PRIMARY_90D"
    else:
        qualifying = list(primary_180d)
        window_days = 180
        warm_cnt = sum(1 for r in qualifying if r["inclusion_tag"] == "WARM_STABLE")
        tier_used = "WARM_STABLE_180D" if warm_cnt > 0 else "PRIMARY_180D"

    # Tier 2A: Heat-acclimated YELLOW drift fallback (helps bracket warm-climate steady runs)
    if (
        (len(qualifying) < 3 and acclimated_yellow_drift_180d)
        or (len(qualifying) >= 3 and not any(r["pa_hr_pct"] >= 5.0 for r in qualifying) and len(acclimated_yellow_drift_180d) >= 2)
    ):
        promoted = []
        for r in acclimated_yellow_drift_180d:
            rc = dict(r)
            rc["inclusion_tag"] = "ACCLIMATED_YELLOW"
            promoted.append(rc)
        qualifying.extend(promoted)
        diag["acclimated_yellow_included"] = len(promoted)
        diag["excluded_hot_drift"] = max(0, diag["excluded_hot_drift"] - len(promoted))
        tier_used = "HEAT_ACCLIMATED_180D"

    # Tier 2B: Seasonal 365d fallback when 180d still has < 3 qualifying runs
    if len(qualifying) < 3 and (len(qualifying) + len(seasonal_365d)) >= 3:
        promoted_s = []
        for r in seasonal_365d:
            rc = dict(r)
            rc["inclusion_tag"] = "SEASONAL_365D"
            promoted_s.append(rc)
        qualifying.extend(promoted_s)
        diag["seasonal_365d_included"] = len(promoted_s)
        window_days = 365
        tier_used = "SEASONAL_365D"

    diag["warm_stable_included"] = sum(1 for r in qualifying if r["inclusion_tag"] == "WARM_STABLE")
    diag["window_days"] = window_days
    diag["tier_used"] = tier_used
    diag["qualified_count"] = len(qualifying)

    qualifying.sort(key=lambda r: r["date"], reverse=True)

    if len(qualifying) < 3:
        diag["tier_used"] = "COLD_START"
        cold_lt1 = max(lo_guard, min(hi_guard, int(round(0.89 * lt2_i))))
        return {
            "lt1_bpm": cold_lt1,
            "source": "COLD_START",
            "status": "COLD_START",
            "confidence": "LOW",
            "lt1_tier": "COLD_START",
            "is_formal_test": False,
            "is_lower_bound": False,
            "anchor_date": qualifying[0]["date"] if qualifying else None,
            "anchor_age_days": (today - qualifying[0]["act_date"]).days if qualifying else None,
            "qualifying_run_count": len(qualifying),
            "unbracketed_span_days": 0,
            "provenance": f"{cold_lt1} bpm cold-start Friel 89% LT2 fallback ({len(qualifying)}/3 qualifying steady >=45m runs)",
            "filter_diagnostics": diag,
            "supporting_runs": [{k: v for k, v in r.items() if k != "act_date"} for r in qualifying[:10]],
        }

    stable = [r for r in qualifying if r["pa_hr_pct"] < 5.0]
    drift = _filter_lt1_drift_outliers(
        stable, [r for r in qualifying if r["pa_hr_pct"] >= 5.0], diag
    )
    # Exclude WARM_STABLE (WBGT >= 22.3°C) from the stable edge whenever cool stable runs exist.
    cool_stable = [r for r in stable if r.get("inclusion_tag") != "WARM_STABLE"]
    has_warm_only_stable = bool(stable and not cool_stable)
    edge_stable = cool_stable if cool_stable else stable
    stable_hrs = sorted(r["steady_hr"] for r in edge_stable)

    if stable_hrs:
        med_stable = statistics.median(stable_hrs)
        upper_drift_hrs = sorted(r["steady_hr"] for r in drift if r["steady_hr"] >= med_stable)
    else:
        upper_drift_hrs = sorted(r["steady_hr"] for r in drift)

    # Cool (or climate-controlled indoor) streamed non-outlier drift runs eligible to lower active LT1
    cool_drift_hrs = sorted(
        r["steady_hr"]
        for r in drift
        if r.get("source") == "STREAM"
        and (r.get("inclusion_tag") in ("COOL", "SEASONAL_365D") or r.get("wbgt_band") == "INDOOR")
    )
    edge_stream_ok = False

    is_lower_bound = False
    if stable_hrs and upper_drift_hrs:
        drift_floor = (
            upper_drift_hrs[0]
            if len(upper_drift_hrs) == 1
            else (upper_drift_hrs[0] + upper_drift_hrs[1]) / 2.0
        )
        upper_drift_runs = sorted(
            (r for r in drift if r["steady_hr"] >= med_stable),
            key=lambda r: r["steady_hr"],
        )
        clean_below = sorted(h for h in stable_hrs if h < drift_floor)
        if clean_below:
            edge_stable_below = sorted(
                (r for r in edge_stable if r["steady_hr"] < drift_floor),
                key=lambda r: r["steady_hr"],
            )
            edge_stream_ok = (
                any(r.get("source") == "STREAM" for r in edge_stable_below[-2:])
                and any(r.get("source") == "STREAM" for r in upper_drift_runs[:2])
            )
            top_stable = (clean_below[-1] + clean_below[-2]) / 2.0 if len(clean_below) >= 2 else clean_below[-1]
            raw_lt1 = (top_stable + drift_floor) / 2.0
            status = "BRACKETED"
            conf = "HIGH" if (len(clean_below) >= 3 and len(upper_drift_hrs) >= 2) else "MEDIUM"
        else:
            raw_lt1 = drift_floor - 2.0
            status = "BRACKETED"
            conf = "MEDIUM"

        edge_pool = edge_stable + upper_drift_runs
        if len(edge_pool) >= 6:
            pool_hrs = [r["steady_hr"] for r in edge_pool]
            min_hr, max_hr = min(pool_hrs), max(pool_hrs)
            if (max_hr - min_hr) >= 6.0:
                slopes = [
                    (edge_pool[j]["pa_hr_pct"] - edge_pool[i]["pa_hr_pct"])
                    / (edge_pool[j]["steady_hr"] - edge_pool[i]["steady_hr"])
                    for i in range(len(edge_pool))
                    for j in range(i + 1, len(edge_pool))
                    if abs(edge_pool[j]["steady_hr"] - edge_pool[i]["steady_hr"]) >= 3.0
                ]
                if slopes:
                    b_ts = statistics.median(slopes)
                    if 0.15 <= b_ts <= 1.50:
                        a_ts = statistics.median([r["pa_hr_pct"] - b_ts * r["steady_hr"] for r in edge_pool])
                        ts_lt1 = (5.0 - a_ts) / b_ts
                        if (min_hr - 2.0) <= ts_lt1 <= (max_hr + 2.0):
                            raw_lt1 = ts_lt1
    elif stable_hrs:
        # LOWER_BOUND = mean of top 2 robust stable HRs (never decreases LT1 in proposal governance).
        raw_lt1 = (stable_hrs[-1] + stable_hrs[-2]) / 2.0 if len(stable_hrs) >= 2 else stable_hrs[-1]
        status = "LOWER_BOUND"
        conf = "MEDIUM"
        is_lower_bound = True
    else:
        raw_lt1 = upper_drift_hrs[0] - 3.0
        status = "UPPER_BOUND_ONLY"
        conf = "LOW"

    # Cap Intervals.icu-supplied decoupling (no stream evidence on qualifying edge runs) at MEDIUM LT1 weight.
    if not edge_stream_ok and conf == "HIGH":
        conf = "MEDIUM"
    if tier_used in ("HEAT_ACCLIMATED_180D", "SEASONAL_365D") and conf == "HIGH":
        conf = "MEDIUM"

    lt1_val = max(lo_guard, min(hi_guard, int(round(raw_lt1))))
    latest_d = qualifying[0]["act_date"]
    earliest_d = qualifying[-1]["act_date"]
    span_days = (today - earliest_d).days if is_lower_bound else 0

    tier_suffix = ""
    if tier_used in ("WARM_STABLE_90D", "WARM_STABLE_180D"):
        tier_suffix = f"; incl. {diag['warm_stable_included']} warm <5% stable"
    elif tier_used == "HEAT_ACCLIMATED_180D":
        tier_suffix = f"; incl. heat-acclimated ({cur_ha:.0f}%) YELLOW drift"
    elif tier_used == "SEASONAL_365D":
        tier_suffix = f"; extended 365d seasonal pool"

    if status == "BRACKETED":
        prov = f"{lt1_val} bpm bracketed from {len(edge_stable)} stable (<5% Pa:Hr) & {len(upper_drift_hrs)} drift (>=5%) runs{tier_suffix}"
    elif status == "LOWER_BOUND":
        prov = f"{lt1_val} bpm lower-bound verified across {len(edge_stable)} steady runs (<5% Pa:Hr; no >=5% drift runs yet{tier_suffix})"
    else:
        prov = f"{lt1_val} bpm ceiling below {len(drift)} drifting runs (>=5% Pa:Hr{tier_suffix})"

    return {
        "lt1_bpm": lt1_val,
        "source": "PA_HR_DECOUPLING",
        "status": status,
        "confidence": conf,
        "lt1_tier": tier_used,
        "is_formal_test": False,
        "is_lower_bound": is_lower_bound,
        "has_warm_only_stable": has_warm_only_stable,
        "cool_drift_hrs": cool_drift_hrs,
        "cool_drift_count": len(cool_drift_hrs),
        "anchor_date": latest_d.isoformat(),
        "anchor_age_days": (today - latest_d).days,
        "qualifying_run_count": len(qualifying),
        "unbracketed_span_days": span_days,
        "provenance": prov,
        "filter_diagnostics": diag,
        "supporting_runs": [{k: v for k, v in r.items() if k != "act_date"} for r in qualifying[:10]],
    }


_ZONE_DOMAINS = {
    "Z1": ("D1", "Moderate"),
    "Z2": ("D1", "Moderate"),
    "Z3": ("D2", "Heavy"),
    "Z4": ("D2", "Heavy"),
    "Z5": ("D3", "Severe"),
}


def _tag_zone_domains(zones: List[dict]) -> List[dict]:
    for z in zones:
        dom, dom_name = _ZONE_DOMAINS.get(str(z.get("zone") or "").upper(), ("D1", "Moderate"))
        z["domain"] = dom
        z["domain_name"] = dom_name
    return zones


def build_empirical_lt1_lt2_zones(
    lt1_bpm: int,
    lt2_bpm: int,
    max_hr_used: int,
    rhr_base: float,
) -> List[dict]:
    """
    Carves 5 contiguous HR zones around personal LT1 (Moderate/Heavy boundary) and LT2 (Heavy/Severe):
      - Z1: 0 .. round(LT1 * 0.90) (clamped >= RHR + 1, leaving >= 6 bpm Z2 width)
      - Z2: Z1_max + 1 .. LT1
      - Z3: LT1 + 1 .. LT1 + z3_width (lower half of LT1..LT2 gap, >= 2 bpm)
      - Z4: Z3_max + 1 .. LT2 (upper half up to LT2, >= 3 bpm)
      - Z5: LT2 + 1 .. max(MaxHR, LT2 + 5)
    """
    lt2_i = max(120, int(round(lt2_bpm)))
    lt1_i = min(lt2_i - MIN_LT1_LT2_GAP_BPM, max(85, int(round(lt1_bpm))))
    rhr_i = max(30, int(round(rhr_base)))

    z1_max = int(round(lt1_i * 0.90))
    z1_max = max(rhr_i + 1, min(lt1_i - 6, z1_max))
    z1_max = min(lt1_i - 6, z1_max)
    z2_min = z1_max + 1
    z2_max = lt1_i

    gap = lt2_i - lt1_i
    z3_width = min(max(2, gap // 2), max(2, gap - 3))

    z3_min = lt1_i + 1
    z3_max = lt1_i + z3_width
    z4_min = z3_max + 1
    z4_max = lt2_i
    z5_min = lt2_i + 1
    z5_max = max(int(round(max_hr_used)), lt2_i + 5)

    return _tag_zone_domains([
        {"zone": "Z1", "name": "Recovery", "hr_min": 0, "hr_max": z1_max, "hybrid_metric": "HR"},
        {"zone": "Z2", "name": "Aerobic Base", "hr_min": z2_min, "hr_max": z2_max, "hybrid_metric": "HR"},
        {"zone": "Z3", "name": "Tempo / Aerobic Power", "hr_min": z3_min, "hr_max": z3_max, "hybrid_metric": "HR"},
        {"zone": "Z4", "name": "Lactate Threshold", "hr_min": z4_min, "hr_max": z4_max, "hybrid_metric": "PACE"},
        {"zone": "Z5", "name": "VO2max / Speed", "hr_min": z5_min, "hr_max": z5_max, "hybrid_metric": "PACE"},
    ])


def build_zones_for_model(
    model: str,
    lt1_bpm: int,
    lt2_bpm: int,
    max_hr_used: int,
    rhr_base: float,
) -> Tuple[str, List[dict]]:
    """Builds the 5-zone HR table for the requested zone model."""
    m_up = str(model or "EMPIRICAL_LT1_LT2").strip().upper()
    if m_up == "KARVONEN_HRR":
        hrr = max(40.0, float(max_hr_used) - float(rhr_base))

        def khr(pct: float) -> int:
            return int(round(float(rhr_base) + pct * hrr))

        return m_up, _tag_zone_domains([
            {"zone": "Z1", "name": "Recovery", "hr_min": 0, "hr_max": khr(0.60), "hybrid_metric": "HR"},
            {"zone": "Z2", "name": "Aerobic Base", "hr_min": khr(0.60) + 1, "hr_max": khr(0.70), "hybrid_metric": "HR"},
            {"zone": "Z3", "name": "Tempo / Aerobic Power", "hr_min": khr(0.70) + 1, "hr_max": khr(0.80), "hybrid_metric": "HR"},
            {"zone": "Z4", "name": "Lactate Threshold", "hr_min": khr(0.80) + 1, "hr_max": khr(0.90), "hybrid_metric": "PACE"},
            {"zone": "Z5", "name": "VO2max / Speed", "hr_min": khr(0.90) + 1, "hr_max": int(round(max_hr_used)), "hybrid_metric": "PACE"},
        ])

    if m_up == "PCT_MAX_HR":
        def mhr(pct: float) -> int:
            return int(round(pct * float(max_hr_used)))

        return m_up, _tag_zone_domains([
            {"zone": "Z1", "name": "Recovery", "hr_min": 0, "hr_max": mhr(0.60), "hybrid_metric": "HR"},
            {"zone": "Z2", "name": "Aerobic Base", "hr_min": mhr(0.60) + 1, "hr_max": mhr(0.70), "hybrid_metric": "HR"},
            {"zone": "Z3", "name": "Tempo / Aerobic Power", "hr_min": mhr(0.70) + 1, "hr_max": mhr(0.80), "hybrid_metric": "HR"},
            {"zone": "Z4", "name": "Lactate Threshold", "hr_min": mhr(0.80) + 1, "hr_max": mhr(0.90), "hybrid_metric": "PACE"},
            {"zone": "Z5", "name": "VO2max / Speed", "hr_min": mhr(0.90) + 1, "hr_max": int(round(max_hr_used)), "hybrid_metric": "PACE"},
        ])

    if m_up == "FRIEL_LTHR":
        z1_max = int(round(lt2_bpm * 0.84))
        z2_max = max(z1_max + 2, int(round(lt2_bpm * 0.89)))
        z3_max = max(z2_max + 2, int(round(lt2_bpm * 0.94)))
        z4_max = max(z3_max + 2, int(round(lt2_bpm)) - 1)
        return m_up, _tag_zone_domains([
            {"zone": "Z1", "name": "Recovery", "hr_min": 0, "hr_max": z1_max, "hybrid_metric": "HR"},
            {"zone": "Z2", "name": "Aerobic Base", "hr_min": z1_max + 1, "hr_max": z2_max, "hybrid_metric": "HR"},
            {"zone": "Z3", "name": "Tempo / Aerobic Power", "hr_min": z2_max + 1, "hr_max": z3_max, "hybrid_metric": "HR"},
            {"zone": "Z4", "name": "Lactate Threshold", "hr_min": z3_max + 1, "hr_max": z4_max, "hybrid_metric": "PACE"},
            {"zone": "Z5", "name": "VO2max / Speed", "hr_min": z4_max + 1, "hr_max": max(int(round(max_hr_used)), z4_max + 5), "hybrid_metric": "PACE"},
        ])

    return "EMPIRICAL_LT1_LT2", build_empirical_lt1_lt2_zones(lt1_bpm, lt2_bpm, max_hr_used, rhr_base)


def evaluate_hr_zones_full(
    activities: List[SanitizedActivity],
    wellness: List[WellnessDay],
    cfg: EngineConfig,
    hr_curve_points: Optional[List[dict]] = None,
    activity_streams: Optional[Dict[str, dict]] = None,
    prescriptions: Optional[List[PrescriptionRecord]] = None,
    reference_date: Optional[date] = None,
    heat_acclimation_pct: Optional[float] = None,
    cs_fit: Optional[dict] = None,
) -> dict:
    """
    Master evaluation for EMPIRICAL_LT1_LT2 + legacy zone models:
      - Computes sustained >= 15s Max HR, candidate LT2, and candidate LT1.
      - Resolves active LT1/LT2 honoring manual overrides and propose-and-confirm confirmed baselines.
      - Builds 5 HR zones and surfaces a >= 2 bpm pending proposal when appropriate.
    """
    today = reference_date or (max((a.activity_date for a in activities), default=None) or date.today())
    rhrs = [float(w.rhr) for w in (wellness or [])[-60:] if w.rhr is not None]
    rhr_base = statistics.mean(rhrs) if rhrs else float(cfg.resting_hr_default)

    sustained_max_hr, max_hr_source = compute_sustained_max_hr(
        activities, activity_streams, hr_curve_points, cfg, ref_date=today
    )
    robust_365_peaks = _collect_robust_365d_max_peaks(activities, activity_streams, hr_curve_points, ref_date=today)
    detected_tests = detect_completed_calibration_tests(activities, activity_streams, prescriptions=prescriptions)

    cand_lt2 = estimate_candidate_lt2(
        activities=activities,
        activity_streams=activity_streams,
        hr_curve_points=hr_curve_points,
        max_hr_used=sustained_max_hr,
        rhr_base=rhr_base,
        cfg=cfg,
        auto_detected_tests=detected_tests,
        ref_date=today,
        cs_fit=cs_fit,
    )

    lt2_override = int(getattr(cfg, "lthr_override_bpm", 0) or 0)
    lt1_override = int(getattr(cfg, "lt1_override_bpm", 0) or 0)
    conf_lt2 = int(getattr(cfg, "confirmed_lt2_bpm", 0) or 0)
    conf_lt1 = int(getattr(cfg, "confirmed_lt1_bpm", 0) or 0)
    conf_max = int(getattr(cfg, "confirmed_max_hr_bpm", 0) or 0)

    # Prior baseline for unconfirmed zones (T3-12: prevent unconfirmed zones from auto-lowering >3 bpm or from LOW candidates).
    lt2_prior = max(110, min(215, int(round(rhr_base + 0.88 * (float(sustained_max_hr) - rhr_base)))))
    cand_lt2_credible = cand_lt2["confidence"] in ("HIGH", "MEDIUM") or bool(cand_lt2.get("is_formal_test", False))

    # Resolve active LT2 (override > confirmed > guarded candidate) BEFORE estimating LT1 so LT1 guardrails
    # clamp against the LT2 the athlete actually trains with, not an unused cold-start candidate.
    if lt2_override > 0:
        active_lt2 = lt2_override
        lt2_source = cfg.lthr_source if cfg.lthr_source in ("MANUAL", "LAB_TEST", "FIELD_TEST") else "MANUAL"
        lt2_locked = True
    elif conf_lt2 > 0:
        active_lt2 = conf_lt2
        lt2_source = cfg.lthr_source if cfg.lthr_source in ("CONFIRMED", "LAB_TEST", "FIELD_TEST") else "CONFIRMED"
        lt2_locked = False
    else:
        if not cand_lt2_credible and cand_lt2["lt2_bpm"] < lt2_prior:
            active_lt2 = lt2_prior
            lt2_source = "COLD_START"
        elif cand_lt2["lt2_bpm"] < lt2_prior - 3:
            active_lt2 = lt2_prior - 3
            lt2_source = cand_lt2["source"]
        else:
            active_lt2 = cand_lt2["lt2_bpm"]
            lt2_source = cand_lt2["source"]
        lt2_locked = False

    # A credible unlocked LT2 shift (which will be proposed) anchors LT1 so LT1+LT2 are proposed together;
    # otherwise (locked, or low-confidence / cold-start candidate) the active LT2 anchors LT1.
    if (not lt2_locked) and cand_lt2_credible and abs(cand_lt2["lt2_bpm"] - active_lt2) >= 2:
        lt1_anchor_lt2 = cand_lt2["lt2_bpm"]
    else:
        lt1_anchor_lt2 = active_lt2

    cand_lt1 = estimate_candidate_lt1(
        activities=activities,
        activity_streams=activity_streams,
        lt2_bpm=lt1_anchor_lt2,
        cfg=cfg,
        auto_detected_tests=detected_tests,
        ref_date=today,
        heat_acclimation_pct=heat_acclimation_pct,
    )

    lt1_prior = max(int(round(0.78 * active_lt2)), min(active_lt2 - MIN_LT1_LT2_GAP_BPM, int(round(0.89 * active_lt2))))
    if lt1_override > 0:
        active_lt1 = lt1_override
        lt1_source = cfg.lt1_source if cfg.lt1_source in ("MANUAL", "LAB_TEST", "FIELD_TEST") else "MANUAL"
        lt1_locked = True
    elif conf_lt1 > 0:
        active_lt1 = conf_lt1
        lt1_source = cfg.lt1_source if cfg.lt1_source in ("CONFIRMED", "LAB_TEST", "FIELD_TEST") else "CONFIRMED"
        lt1_locked = False
    else:
        # When LT2 is manually locked or confirmed without a confirmed LT1, ensure cold-start LT1 relates cleanly
        if cand_lt1["status"] == "COLD_START" and active_lt2 != lt1_anchor_lt2:
            active_lt1 = lt1_prior
        elif (
            cand_lt1["confidence"] == "LOW"
            or cand_lt1.get("has_warm_only_stable")
        ) and cand_lt1["lt1_bpm"] < lt1_prior:
            active_lt1 = lt1_prior
        elif cand_lt1["lt1_bpm"] < lt1_prior - 3:
            active_lt1 = lt1_prior - 3
        else:
            active_lt1 = cand_lt1["lt1_bpm"]
        lt1_source = cand_lt1["source"]
        lt1_locked = False

    active_lt1 = min(active_lt2 - MIN_LT1_LT2_GAP_BPM, active_lt1)

    # T3-14: Treat configured max_hr_default as a prior; confirmed max HR stays locked until user confirms
    # a proposal (never forced back up to max_hr_default or auto-overwritten by unconfirmed peaks).
    if (conf_lt2 > 0 or conf_lt1 > 0) and conf_max > 0:
        active_max_hr = conf_max
        active_max_src = "CONFIRMED"
    else:
        active_max_hr = sustained_max_hr
        active_max_src = max_hr_source

    model_name, active_zones = build_zones_for_model(
        getattr(cfg, "hr_zone_model", "EMPIRICAL_LT1_LT2"),
        active_lt1,
        active_lt2,
        active_max_hr,
        rhr_base,
    )
    # Keep active lt1 consistent with Z2 max on legacy models for clear display
    if model_name != "EMPIRICAL_LT1_LT2" and len(active_zones) >= 2 and not lt1_locked:
        active_lt1 = int(active_zones[1]["hr_max"])

    # Propose-and-confirm governance (>= 2 bpm shift on un-locked LT1 or LT2)
    lt2_delta = 0 if lt2_locked else (cand_lt2["lt2_bpm"] - active_lt2)
    lt1_delta = 0 if lt1_locked else (cand_lt1["lt1_bpm"] - active_lt1)

    lt2_qualifies = (
        (not lt2_locked)
        and abs(lt2_delta) >= 2
        and cand_lt2_credible
    )
    # M-03: Require >= 2 independent qualifying maximal efforts or formal test to lower active LT2.
    if lt2_qualifies and lt2_delta < 0 and not cand_lt2.get("is_formal_test", False):
        if int(cand_lt2.get("independent_qual_count", 0) or 0) < 2:
            lt2_qualifies = False

    lt1_qualifies = (
        (not lt1_locked)
        and abs(lt1_delta) >= 2
        and (cand_lt1["confidence"] in ("HIGH", "MEDIUM") or cand_lt1.get("is_formal_test", False))
    )
    max_lt1_drop_bpm = 10
    if lt1_qualifies:
        if cand_lt1.get("has_warm_only_stable") and not cand_lt1.get("is_formal_test", False):
            lt1_qualifies = False
        elif lt1_delta < 0:
            if cand_lt1.get("is_lower_bound"):
                lt1_qualifies = False
            elif not cand_lt1.get("is_formal_test", False):
                cool_drifts_below = [h for h in (cand_lt1.get("cool_drift_hrs") or []) if h <= active_lt1 - 2]
                if len(cool_drifts_below) < 2:
                    lt1_qualifies = False

    # FRIEL_LTHR zones are carved from LT2 alone, so LT2 shifts still propose (LT1 is derived from Z2)
    if model_name == "FRIEL_LTHR":
        lt1_qualifies = False
    elif model_name != "EMPIRICAL_LT1_LT2":
        lt1_qualifies = lt2_qualifies = False

    # Genuine sustained Max HR rise above active Max HR, OR T3-14 downward Max HR proposal from >= 2 robust
    # near-maximal 365d peaks below prior (never proposes lowering to submaximal easy-run HRs or below LT2 + 5).
    rejected_max = int(getattr(cfg, "rejected_max_hr_bpm", 0) or 0)
    max_up_delta = int(sustained_max_hr) - int(active_max_hr)
    max_up_qualifies = max_up_delta >= 2 and int(sustained_max_hr) > rejected_max and max_hr_source != "CONFIG_DEFAULT"
    lower_max_cand: Optional[int] = None
    max_down_floor = max(140, int(active_lt2) + 5, int(round(0.85 * float(active_max_hr))))
    robust_high_peaks = [p for p in robust_365_peaks if p >= max_down_floor]
    if len(robust_high_peaks) >= 2 and (robust_high_peaks[0] - robust_high_peaks[1]) <= 6.0:
        cand_lower = int(round(robust_high_peaks[1]))
        if cand_lower <= int(active_max_hr) - 2:
            lower_max_cand = cand_lower
    max_down_qualifies = (not max_up_qualifies) and (lower_max_cand is not None) and (active_max_src in ("CONFIG_DEFAULT", "CONFIRMED"))
    max_qualifies = max_up_qualifies or max_down_qualifies
    prop_max_target = int(sustained_max_hr) if max_up_qualifies else (int(lower_max_cand) if max_down_qualifies and lower_max_cand is not None else active_max_hr)
    max_delta = prop_max_target - int(active_max_hr)

    pending_proposal = {"has_proposal": False}
    if lt2_qualifies or lt1_qualifies or max_qualifies:
        prop_lt2 = cand_lt2["lt2_bpm"] if lt2_qualifies else active_lt2
        if lt1_qualifies:
            if lt1_delta < 0 and not cand_lt1.get("is_formal_test", False):
                prop_lt1 = max(active_lt1 - max_lt1_drop_bpm, cand_lt1["lt1_bpm"])
            else:
                prop_lt1 = cand_lt1["lt1_bpm"]
        else:
            prop_lt1 = active_lt1
        prop_lt1 = min(prop_lt2 - MIN_LT1_LT2_GAP_BPM, prop_lt1)
        prop_max = prop_max_target
        if model_name != "EMPIRICAL_LT1_LT2" and not lt1_locked:
            _, derived_zones = build_zones_for_model(model_name, prop_lt1, prop_lt2, prop_max, rhr_base)
            prop_lt1 = min(prop_lt2 - MIN_LT1_LT2_GAP_BPM, int(derived_zones[1]["hr_max"]))

        dismissed = getattr(cfg, "dismissed_zone_proposal", None)
        is_suppressed = False
        if isinstance(dismissed, dict) and dismissed.get("dismissed_at"):
            try:
                d_at = date.fromisoformat(str(dismissed["dismissed_at"])[:10])
                days_since_dismiss = (today - d_at).days
                newest_test_date = max(
                    [t["test_date"] for t in (list(getattr(cfg, "hr_test_anchors", None) or []) + detected_tests)],
                    default="",
                )
                new_test_since = bool(newest_test_date and newest_test_date > str(dismissed["dismissed_at"])[:10])
                if (
                    0 <= days_since_dismiss < 14
                    and not new_test_since
                    and int(dismissed.get("lt1_bpm", 0)) == prop_lt1
                    and int(dismissed.get("lt2_bpm", 0)) == prop_lt2
                    and int(dismissed.get("max_hr_bpm", 0) or prop_max) == prop_max
                ):
                    is_suppressed = True
            except ValueError:
                pass

        if not is_suppressed and (prop_lt1 != active_lt1 or prop_lt2 != active_lt2 or prop_max != active_max_hr):
            _, prop_zones = build_zones_for_model(model_name, prop_lt1, prop_lt2, prop_max, rhr_base)
            zone_diffs = [
                {
                    "zone": old_z["zone"],
                    "name": old_z["name"],
                    "old_min": old_z["hr_min"],
                    "old_max": old_z["hr_max"],
                    "new_min": new_z["hr_min"],
                    "new_max": new_z["hr_max"],
                }
                for old_z, new_z in zip(active_zones, prop_zones)
            ]
            reasons = []
            if lt1_qualifies:
                reasons.append(f"LT1 {active_lt1} -> {prop_lt1} bpm ({lt1_delta:+d}): {cand_lt1['provenance']}")
            if lt2_qualifies:
                reasons.append(f"LT2 {active_lt2} -> {prop_lt2} bpm ({lt2_delta:+d}): {cand_lt2['provenance']}")
            if max_qualifies:
                if max_down_qualifies:
                    reasons.append(f"Max HR {active_max_hr} -> {prop_max} bpm ({max_delta:+d}): >= 2 robust 365d peaks below prior")
                else:
                    reasons.append(f"Max HR {active_max_hr} -> {prop_max} bpm ({max_delta:+d}): sustained >= 15s peak ({max_hr_source})")
            pending_proposal = {
                "has_proposal": True,
                "current_lt1_bpm": active_lt1,
                "proposed_lt1_bpm": prop_lt1,
                "lt1_delta_bpm": prop_lt1 - active_lt1,
                "current_lt2_bpm": active_lt2,
                "proposed_lt2_bpm": prop_lt2,
                "lt2_delta_bpm": prop_lt2 - active_lt2,
                "current_max_hr_bpm": active_max_hr,
                "proposed_max_hr_bpm": prop_max,
                "max_hr_delta_bpm": prop_max - active_max_hr,
                "lt1_confidence": cand_lt1["confidence"],
                "lt2_confidence": cand_lt2["confidence"],
                "reasons": reasons,
                "zone_diffs": zone_diffs,
                "proposed_zones": prop_zones,
            }

    if lt2_locked and (lt1_locked or model_name != "EMPIRICAL_LT1_LT2"):
        top_conf = "LOCKED"
    else:
        top_conf = cand_lt2["confidence"]

    all_anchors = list(getattr(cfg, "hr_test_anchors", None) or [])
    existing_ids = {str(t.get("id")) for t in all_anchors}
    for dt in detected_tests:
        if str(dt.get("id")) not in existing_ids:
            all_anchors.append(dt)
    all_anchors.sort(key=lambda x: str(x.get("test_date") or ""), reverse=True)

    return {
        "lthr_bpm": active_lt2,
        "lt2_bpm": active_lt2,
        "lt1_bpm": active_lt1,
        "lthr_source": lt2_source,
        "lt2_source": lt2_source,
        "lt1_source": lt1_source,
        "lt1_status": "MANUAL" if lt1_locked else cand_lt1["status"],
        "lt2_status": "MANUAL" if lt2_locked else cand_lt2["status"],
        "lt1_tier": "MANUAL" if lt1_locked else cand_lt1.get("lt1_tier", "PRIMARY_180D"),
        "lt1_confidence": "LOCKED" if lt1_locked else cand_lt1["confidence"],
        "lt2_confidence": "LOCKED" if lt2_locked else cand_lt2["confidence"],
        "lt1_anchor_date": cand_lt1.get("anchor_date"),
        "lt1_anchor_age_days": cand_lt1.get("anchor_age_days"),
        "lt2_anchor_date": cand_lt2.get("anchor_date"),
        "lt2_anchor_age_days": cand_lt2.get("anchor_age_days"),
        "lt1_provenance": cand_lt1["provenance"],
        "lt2_provenance": cand_lt2["provenance"],
        "lt2_is_stale": bool(cand_lt2.get("is_stale")),
        "lt1_is_lower_bound": bool(cand_lt1.get("is_lower_bound")),
        "lt1_unbracketed_span_days": int(cand_lt1.get("unbracketed_span_days", 0) or 0),
        "candidate_lt1_bpm": cand_lt1["lt1_bpm"],
        "candidate_lt2_bpm": cand_lt2["lt2_bpm"],
        "confirmed_zones_updated_at": getattr(cfg, "confirmed_zones_updated_at", "") or None,
        "hr_zone_model": model_name,
        "max_hr_used": active_max_hr,
        "max_hr_source": active_max_src,
        "sustained_max_hr_bpm": sustained_max_hr,
        "rhr_base": round(rhr_base, 1),
        "confidence": top_conf,
        "zones": active_zones,
        "pending_proposal": pending_proposal,
        "evidence": {
            "lt2_anchors": cand_lt2.get("supporting_runs", []),
            "lt1_steady_runs": cand_lt1.get("supporting_runs", []),
            "lt1_filter_diagnostics": cand_lt1.get("filter_diagnostics", {}),
            "hr_test_anchors": all_anchors[:12],
            "qualifying_steady_count_180d": cand_lt1.get("qualifying_run_count", 0),
            "cached_streams_count": len(activity_streams or {}),
            "hr_curve_points_count": len(hr_curve_points or []),
        },
    }


def _pick_calibration_slot(
    chosen_type: str,
    ref_d: date,
    start_off: int,
    ab_dates: set,
    cfg: EngineConfig,
    calibration_slots: Optional[dict] = None,
    exclude_date: Optional[str] = None,
) -> Optional[date]:
    """Selects the next eligible day in today+start_off..today+7 for `chosen_type`."""
    candidate_date: Optional[date] = None
    fallback_date: Optional[date] = None
    min_date_iso = (ref_d + timedelta(days=start_off)).isoformat()
    max_date_iso = (ref_d + timedelta(days=7)).isoformat()

    by_type = calibration_slots.get("by_type") if isinstance(calibration_slots, dict) else None
    if isinstance(by_type, dict) and isinstance(by_type.get(chosen_type), list):
        for slot in by_type[chosen_type]:
            s_iso = str(slot.get("date") or "")[:10]
            if not s_iso or s_iso < min_date_iso or s_iso > max_date_iso:
                continue
            if exclude_date and s_iso == exclude_date:
                continue
            if not slot.get("eligible"):
                continue
            d = date.fromisoformat(s_iso)
            if any(0 <= (ab_d - d).days <= 14 for ab_d in ab_dates):
                continue
            role = str(slot.get("role") or "AUTO").upper()
            plan_kind = str(slot.get("plan_kind") or "").upper()
            if chosen_type == "LTHR_30M":
                if plan_kind == "LONG" or role == "PIN_LONG_RUN":
                    continue
                if plan_kind == "HARD" or role == "PIN_SPEEDWORK":
                    candidate_date = d
                    break
                if role == "AUTO" and plan_kind == "EASY" and fallback_date is None:
                    fallback_date = d
            else:
                if plan_kind == "HARD" or role == "PIN_SPEEDWORK":
                    continue
                if plan_kind == "LONG" or role == "PIN_LONG_RUN":
                    candidate_date = d
                    break
                if role in ("AUTO", "PIN_EASY") and plan_kind == "EASY" and fallback_date is None:
                    fallback_date = d
        return candidate_date or fallback_date

    # Standalone fallback when no daily plan/schedule slot table was supplied.
    for off in range(start_off, 8):
        d = ref_d + timedelta(days=off)
        if exclude_date and d.isoformat() == exclude_date:
            continue
        if any(0 <= (ab_d - d).days <= 14 for ab_d in ab_dates):
            continue
        dc = resolve_day_constraint(cfg, d)
        role = dc["role"]
        cap = int(dc["max_duration_min"] or 0)
        if role == "UNAVAILABLE":
            continue
        if chosen_type == "LTHR_30M":
            if cap >= 55 and role in ("PIN_SPEEDWORK", "AUTO"):
                if role == "PIN_SPEEDWORK":
                    candidate_date = d
                    break
                if fallback_date is None:
                    fallback_date = d
        else:
            if cap >= 80 and role in ("PIN_LONG_RUN", "AUTO", "PIN_EASY"):
                if role in ("PIN_LONG_RUN", "AUTO"):
                    candidate_date = d
                    break
                if fallback_date is None:
                    fallback_date = d
    return candidate_date or fallback_date


def evaluate_calibration_test_prompt(
    zones_info: dict,
    today_metrics: dict,
    adaptation: dict,
    periodization: dict,
    races: list,
    cfg: EngineConfig,
    activities: Optional[List[SanitizedActivity]] = None,
    today: Optional[date] = None,
    calibration_slots: Optional[dict] = None,
) -> dict:
    """
    Evaluates confidence-triggered opt-in calibration test prompts (Decision 9):
      - Triggers only when LT2 is stale (> 90d since last >= 20m hard effort/test) OR LT1 is
        LOWER_BOUND/unbracketed for > 90d.
      - Strictly gated to GREEN readiness (severity == 0), outside Taper/Deload/Recovery/Race Week/RTR/Post-Race.
      - Offers a 1-click swap onto the next eligible session within 7 days.
    """
    ref_d = today or date.today()
    ab_dates = {r.race_date for r in (races or []) if str(getattr(r, "priority", "")).upper() in ("A", "B")}
    status_str = str(adaptation.get("status") or "").upper()
    already_ran_today = status_str == "COMPLETED_TODAY"
    start_off = 1 if already_ran_today else 0
    state_tag = str(today_metrics.get("state_tag") or "NORMAL").upper()

    sched = getattr(cfg, "scheduled_calibration_test", None)
    if isinstance(sched, dict) and sched.get("scheduled_date"):
        s_date = str(sched["scheduled_date"])[:10]
        if s_date >= ref_d.isoformat():
            t_type = str(sched.get("test_type") or "LTHR_30M").upper()
            label = "30m LTHR Calibration Test" if t_type == "LTHR_30M" else "60m AeT Drift Test"
            booked_info = calibration_slots.get("booked") if isinstance(calibration_slots, dict) else None
            is_deferred = bool(
                isinstance(booked_info, dict)
                and booked_info.get("scheduled_date") == s_date
                and booked_info.get("deferred")
            )
            if is_deferred:
                deferred_reason = str(booked_info.get("deferred_reason") or "Protected by schedule or readiness gates.")
                can_reschedule = state_tag not in ("INJURY", "ILLNESS", "OFF_SEASON", "TRAVEL")
                alt_d = (
                    _pick_calibration_slot(
                        t_type, ref_d, start_off, ab_dates, cfg, calibration_slots, exclude_date=s_date,
                    )
                    if can_reschedule
                    else None
                )
                return {
                    "available": True,
                    "status": "SCHEDULED",
                    "deferred": True,
                    "deferred_reason": deferred_reason,
                    "test_type": t_type,
                    "workout_type": "CALIBRATION_LTHR_30M" if t_type == "LTHR_30M" else "CALIBRATION_AET_60M",
                    "title": label,
                    "scheduled_date": s_date,
                    "reason": f"Scheduled {label} on {s_date} was deferred: {deferred_reason}",
                    "reschedule_date": alt_d.isoformat() if alt_d else None,
                    "reschedule_weekday": alt_d.strftime("%a") if alt_d else None,
                }
            return {
                "available": True,
                "status": "SCHEDULED",
                "deferred": False,
                "deferred_reason": None,
                "test_type": t_type,
                "workout_type": "CALIBRATION_LTHR_30M" if t_type == "LTHR_30M" else "CALIBRATION_AET_60M",
                "title": label,
                "scheduled_date": s_date,
                "reason": f"Opt-in {label} scheduled for {s_date}.",
            }

    sev = int(adaptation.get("severity", 0) or 0)
    phase_str = str(periodization.get("active_phase") or "Build").lower()
    is_rtr = bool(today_metrics.get("rtr_gate_active", False))
    is_post_race = bool(today_metrics.get("post_race_recovery_active") or today_metrics.get("post_race_hard_hold"))

    upcoming_ab_days = [
        (r.race_date - ref_d).days
        for r in (races or [])
        if str(getattr(r, "priority", "")).upper() in ("A", "B") and 0 <= (r.race_date - ref_d).days <= 14
    ]
    blocked_phase = any(tok in phase_str for tok in ("taper", "recovery", "race week"))
    if (
        sev > 0
        or state_tag in ("INJURY", "ILLNESS", "OFF_SEASON", "TRAVEL")
        or is_rtr
        or is_post_race
        or blocked_phase
        or upcoming_ab_days
        or status_str in ("REST_OVERRIDE", "DOWNGRADED", "RETURN_TO_RUN_GATE", "POST_RACE_RECOVERY")
    ):
        return {"available": False, "status": "GATED"}

    lt2_stale = bool(zones_info.get("lt2_is_stale")) or (
        zones_info.get("lt2_anchor_age_days") is not None and int(zones_info["lt2_anchor_age_days"]) > 90
    )
    lt1_unbracketed_long = (
        bool(zones_info.get("lt1_is_lower_bound"))
        and int(zones_info.get("lt1_unbracketed_span_days", 0) or 0) > 90
    )

    dismissed_map = dict(getattr(cfg, "dismissed_calibration_prompts", None) or {})

    def _is_snoozed(t_key: str) -> bool:
        ds = dismissed_map.get(t_key)
        if not ds:
            return False
        try:
            return (ref_d - date.fromisoformat(str(ds)[:10])).days < 21
        except ValueError:
            return False

    chosen_type: Optional[str] = None
    reason_msg = ""
    if lt2_stale and not _is_snoozed("LTHR_30M"):
        chosen_type = "LTHR_30M"
        reason_msg = "No sustained >=20m hard effort or LTHR test in the last 90 days (LT2 is stale)."
    elif lt1_unbracketed_long and not _is_snoozed("AET_DRIFT_60M"):
        chosen_type = "AET_DRIFT_60M"
        reason_msg = "All steady >=45m runs over 90+ days showed <5% Pa:Hr drift (LT1 upper ceiling is unbracketed)."

    if not chosen_type:
        return {"available": False, "status": "NOT_NEEDED"}

    target_d = _pick_calibration_slot(chosen_type, ref_d, start_off, ab_dates, cfg, calibration_slots)
    if target_d is None:
        return {"available": False, "status": "NO_SLOT"}

    if chosen_type == "LTHR_30M":
        return {
            "available": True,
            "status": "PROMPT",
            "test_type": "LTHR_30M",
            "workout_type": "CALIBRATION_LTHR_30M",
            "title": "30m LTHR Calibration Test",
            "suggested_date": target_d.isoformat(),
            "suggested_weekday": target_d.strftime("%a"),
            "reason": reason_msg,
            "protocol": "15m Z1–Z2 warmup -> 30m sustained max-even effort (last 20m avg HR = LT2) -> 10m cooldown",
        }
    return {
        "available": True,
        "status": "PROMPT",
        "test_type": "AET_DRIFT_60M",
        "workout_type": "CALIBRATION_AET_60M",
        "title": "60m AeT Drift Test",
        "suggested_date": target_d.isoformat(),
        "suggested_weekday": target_d.strftime("%a"),
        "reason": reason_msg,
        "protocol": f"15m Z1 warmup -> 60m flat steady effort near {zones_info.get('lt1_bpm', 150)} bpm -> 5m cooldown",
    }
