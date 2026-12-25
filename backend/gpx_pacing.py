"""
GPX Course Profile Parser & Elevation-Adjusted Race Split Band Generator (v5.8.0).

Pure Python stdlib (xml.etree.ElementTree + math) — zero external dependencies.
- Parses standard GPX 1.0 / 1.1 `<trkpt>` or `<rtept>` tracks with Haversine distance
  and 5-point moving-average elevation smoothing to suppress barometric/GPS noise.
- Computes 1 km elevation segments and identifies top climbs/descents.
- Builds printable 5 km (or 2 km for Half Marathon) elevation-adjusted GAP split tables
  with cumulative race time, target segment pace, HR ceiling, and mapped gel/fueling checkpoints.
"""
import math
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _fmt_time(sec: float) -> str:
    s_int = max(0, int(round(sec)))
    h = s_int // 3600
    m = (s_int % 3600) // 60
    s = s_int % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _minetti_cost_ratio(grade_frac: float) -> float:
    """
    Exact Minetti et al. (2002, J Appl Physiol 93:1039-1046) energy cost of running
    polynomial C_r(i) / C_r(0), where C_r(0) = 3.6 J/(kg*m).
    """
    g = max(-0.25, min(0.30, float(grade_frac)))
    cr = 155.4 * (g ** 5) - 30.4 * (g ** 4) - 43.3 * (g ** 3) + 46.3 * (g ** 2) + 19.5 * g + 3.6
    return cr / 3.6


def grade_pace_multiplier(grade_frac: float, downhill_braking: bool = True) -> float:
    """
    Unified Minetti et al. (2002) grade-adjusted pace multiplier:
    - Uphills (g >= 0): exact Minetti metabolic cost ratio C_r(i) / C_r(0).
    - Downhills (g < 0) with downhill_braking=True (race split pacing):
      gentle descents (-8% <= g < 0) quad-protection ramp reaching 0.92x at -8%;
      steep descents (g < -8%) eccentric braking penalty up to 1.08x.
    - Downhills (g < 0) with downhill_braking=False (physiological GAP for HR/stream analysis):
      exact Minetti metabolic cost ratio floored at 0.85x.
    """
    g = max(-0.25, min(0.30, float(grade_frac)))
    if g >= 0.0:
        return _minetti_cost_ratio(g)
    if not downhill_braking:
        return max(0.85, _minetti_cost_ratio(g))
    if g >= -0.08:
        return max(0.92, 1.0 + g * 1.0)
    # Steep braking pacing heuristic below -8%
    return min(1.08, 0.92 + (-0.08 - g) * 1.4)


def _grade_pace_multiplier(grade_frac: float) -> float:
    """Backwards-compatible race split pace multiplier alias (with downhill braking)."""
    return grade_pace_multiplier(grade_frac, downhill_braking=True)


GPX_RESAMPLE_STEP_M = 15.0
GPX_SMOOTH_WINDOW_M = 150.0
GPX_HYSTERESIS_M = 3.0


def _classify_terrain_profile(gain_m: float, distance_km: float) -> str:
    gain_per_km = gain_m / max(0.5, distance_km)
    if gain_per_km < 5.0:
        return "FLAT"
    if gain_per_km < 15.0:
        return "ROLLING"
    if gain_per_km < 30.0:
        return "HILLY"
    return "MOUNTAINOUS"


def parse_gpx_course(gpx_xml: str, filename: str = "course.gpx") -> dict:
    """
    Parses a GPX string into uniformly resampled (15 m), distance-smoothed (150 m),
    hysteresis-filtered (3 m) distance, elevation gain/loss, noise score, and 1 km segments.
    """
    if not gpx_xml or not gpx_xml.strip():
        raise ValueError("Empty GPX file.")
    try:
        root = ET.fromstring(gpx_xml.strip())
    except ET.ParseError as exc:
        raise ValueError(f"Invalid GPX XML: {exc}")

    # Namespace-agnostic lookup for trkpt or rtept
    pts: List[Tuple[float, float, Optional[float]]] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag in ("trkpt", "rtept"):
            try:
                lat = float(elem.attrib["lat"])
                lon = float(elem.attrib["lon"])
            except (KeyError, ValueError, TypeError):
                continue
            ele_val = None
            for child in elem:
                if child.tag.split("}")[-1].lower() == "ele" and child.text:
                    try:
                        ele_val = float(child.text.strip())
                    except ValueError:
                        pass
                    break
            pts.append((lat, lon, ele_val))

    if len(pts) < 2:
        raise ValueError("GPX contains fewer than 2 valid track/route points.")

    # Fill missing elevations by nearest valid value or 0.0
    raw_eles = [p[2] for p in pts]
    last_e = next((e for e in raw_eles if e is not None), 0.0)
    filled_eles: List[float] = []
    for e in raw_eles:
        if e is not None:
            last_e = e
        filled_eles.append(float(last_e))

    # Build cumulative distance track and compute unsmoothed raw gain/loss
    raw_dists: List[float] = [0.0]
    raw_track_eles: List[float] = [filled_eles[0]]
    raw_gain = 0.0
    raw_loss = 0.0
    cum_raw = 0.0
    for i in range(1, len(pts)):
        seg_d = _haversine_m(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1])
        if seg_d <= 0.1 or seg_d > 5000.0:
            continue
        de_raw = filled_eles[i] - raw_track_eles[-1]
        if de_raw > 0:
            raw_gain += de_raw
        else:
            raw_loss += abs(de_raw)
        cum_raw += seg_d
        raw_dists.append(cum_raw)
        raw_track_eles.append(filled_eles[i])

    total_dist_m = raw_dists[-1]
    total_km = round(total_dist_m / 1000.0, 2)
    if total_km < 0.5:
        raise ValueError("GPX track distance is under 0.5 km.")

    # Resample to uniform 15 m spacing via linear interpolation
    step_m = GPX_RESAMPLE_STEP_M
    res_dists: List[float] = []
    res_eles: List[float] = []
    r_idx = 0
    d_cur = 0.0
    n_raw = len(raw_dists)
    while d_cur < total_dist_m:
        while r_idx + 1 < n_raw - 1 and raw_dists[r_idx + 1] < d_cur:
            r_idx += 1
        d0, d1 = raw_dists[r_idx], raw_dists[r_idx + 1]
        frac = (d_cur - d0) / max(1e-6, d1 - d0)
        frac = max(0.0, min(1.0, frac))
        res_dists.append(d_cur)
        res_eles.append(raw_track_eles[r_idx] + (raw_track_eles[r_idx + 1] - raw_track_eles[r_idx]) * frac)
        d_cur += step_m
    res_dists.append(total_dist_m)
    res_eles.append(raw_track_eles[-1])

    # Smooth over 150 m distance window (centered moving average)
    half_win = max(1, int(round((GPX_SMOOTH_WINDOW_M / 2.0) / step_m)))
    n_res = len(res_eles)
    smooth_eles: List[float] = []
    prefix_ele = [0.0] * (n_res + 1)
    for i, e in enumerate(res_eles):
        prefix_ele[i + 1] = prefix_ele[i] + e
    for i in range(n_res):
        lo = max(0, i - half_win)
        hi = min(n_res, i + half_win + 1)
        smooth_eles.append((prefix_ele[hi] - prefix_ele[lo]) / (hi - lo))

    # Accumulate hysteresis-filtered elevation gain/loss, Minetti equivalent distance, and 1 km segments
    minetti_equiv_m = 0.0
    total_gain = 0.0
    total_loss = 0.0
    km_buckets: List[dict] = []
    cur_km = 1
    bucket_gain = 0.0
    bucket_loss = 0.0
    bucket_equiv_m = 0.0
    bucket_start_dist = 0.0
    bucket_start_ele = smooth_eles[0]

    # Hysteresis state machine (3 m deadband eliminates residual barometric/GPS ripple)
    hyst_dir = 0  # 0=undecided, +1=climbing, -1=descending
    hyst_extreme = smooth_eles[0]

    def _apply_hyst(ele: float) -> Tuple[float, float]:
        nonlocal hyst_dir, hyst_extreme
        g_add = 0.0
        l_add = 0.0
        if hyst_dir == 0:
            if ele - hyst_extreme >= GPX_HYSTERESIS_M:
                g_add = ele - hyst_extreme
                hyst_dir = 1
                hyst_extreme = ele
            elif hyst_extreme - ele >= GPX_HYSTERESIS_M:
                l_add = hyst_extreme - ele
                hyst_dir = -1
                hyst_extreme = ele
        elif hyst_dir == 1:
            if ele > hyst_extreme:
                g_add = ele - hyst_extreme
                hyst_extreme = ele
            elif hyst_extreme - ele >= GPX_HYSTERESIS_M:
                l_add = hyst_extreme - ele
                hyst_dir = -1
                hyst_extreme = ele
        else:
            if ele < hyst_extreme:
                l_add = hyst_extreme - ele
                hyst_extreme = ele
            elif ele - hyst_extreme >= GPX_HYSTERESIS_M:
                g_add = ele - hyst_extreme
                hyst_dir = 1
                hyst_extreme = ele
        return g_add, l_add

    for i in range(1, n_res):
        prev_dist_m = res_dists[i - 1]
        cur_dist_m = res_dists[i]
        seg_d = cur_dist_m - prev_dist_m
        if seg_d <= 1e-3:
            continue
        prev_ele = smooth_eles[i - 1]
        cur_ele = smooth_eles[i]
        de = cur_ele - prev_ele
        seg_grade = max(-0.25, min(0.25, de / seg_d))
        seg_mult = grade_pace_multiplier(seg_grade, downhill_braking=True)
        minetti_equiv_m += seg_d * seg_mult

        g_add, l_add = _apply_hyst(cur_ele)
        total_gain += g_add
        total_loss += l_add

        cursor_dist = prev_dist_m
        cursor_ele = prev_ele
        rem_g = g_add
        rem_l = l_add
        while cur_dist_m >= cur_km * 1000.0:
            boundary_m = cur_km * 1000.0
            part_d = boundary_m - cursor_dist
            frac = max(0.0, min(1.0, part_d / max(1e-6, cur_dist_m - cursor_dist)))
            boundary_ele = cursor_ele + (cur_ele - cursor_ele) * frac
            bucket_equiv_m += part_d * seg_mult
            part_g = rem_g * frac
            part_l = rem_l * frac
            bucket_gain += part_g
            bucket_loss += part_l
            rem_g -= part_g
            rem_l -= part_l

            seg_len_m = max(100.0, boundary_m - bucket_start_dist)
            net_e = boundary_ele - bucket_start_ele
            km_buckets.append({
                "km": cur_km,
                "dist_km": round(seg_len_m / 1000.0, 2),
                "gain_m": round(bucket_gain, 1),
                "loss_m": round(bucket_loss, 1),
                "net_m": round(net_e, 1),
                "avg_grade_pct": round((net_e / seg_len_m) * 100.0, 2),
                "grade_weight": round(bucket_equiv_m / seg_len_m, 4),
                "end_ele_m": round(boundary_ele, 1),
            })
            cur_km += 1
            bucket_start_dist = boundary_m
            bucket_start_ele = boundary_ele
            bucket_gain = 0.0
            bucket_loss = 0.0
            bucket_equiv_m = 0.0
            cursor_dist = boundary_m
            cursor_ele = boundary_ele

        tail_d = cur_dist_m - cursor_dist
        bucket_equiv_m += tail_d * seg_mult
        bucket_gain += rem_g
        bucket_loss += rem_l

    rem_m = total_dist_m - bucket_start_dist
    if rem_m >= 100.0:
        net_e = smooth_eles[-1] - bucket_start_ele
        km_buckets.append({
            "km": cur_km,
            "dist_km": round(rem_m / 1000.0, 2),
            "gain_m": round(bucket_gain, 1),
            "loss_m": round(bucket_loss, 1),
            "net_m": round(net_e, 1),
            "avg_grade_pct": round((net_e / rem_m) * 100.0, 2),
            "grade_weight": round(bucket_equiv_m / rem_m, 4),
            "end_ele_m": round(smooth_eles[-1], 1),
        })

    noise_score = round(max(0.0, min(1.0, 1.0 - (total_gain / raw_gain))), 3) if raw_gain > 0.0 else 0.0
    noise_ratio = round(raw_gain / max(1.0, total_gain), 2) if raw_gain > 0.0 else 1.0
    terrain_profile = _classify_terrain_profile(total_gain, total_km)

    top_climbs = sorted([k for k in km_buckets if k["gain_m"] >= 20.0], key=lambda x: -x["gain_m"])[:3]
    top_descents = sorted([k for k in km_buckets if k["loss_m"] >= 20.0], key=lambda x: -x["loss_m"])[:3]

    return {
        "filename": str(filename or "course.gpx"),
        "point_count": len(pts),
        "distance_km": total_km,
        "minetti_equiv_km": round(minetti_equiv_m / 1000.0, 2),
        "elevation_gain_m": int(round(total_gain)),
        "elevation_loss_m": int(round(total_loss)),
        "raw_elevation_gain_m": int(round(raw_gain)),
        "raw_elevation_loss_m": int(round(raw_loss)),
        "noise_score": noise_score,
        "noise_ratio": noise_ratio,
        "terrain_profile": terrain_profile,
        "resample_step_m": GPX_RESAMPLE_STEP_M,
        "smooth_window_m": GPX_SMOOTH_WINDOW_M,
        "hysteresis_m": GPX_HYSTERESIS_M,
        "min_ele_m": int(round(min(smooth_eles))),
        "max_ele_m": int(round(max(smooth_eles))),
        "km_segments": km_buckets,
        "top_climbs": [{"km": c["km"], "gain_m": int(round(c["gain_m"])), "grade_pct": c["avg_grade_pct"]} for c in top_climbs],
        "top_descents": [{"km": d["km"], "loss_m": int(round(d["loss_m"])), "grade_pct": d["avg_grade_pct"]} for d in top_descents],
    }


def compute_gpx_course_difficulty(gpx_course: Optional[dict]) -> dict:
    """
    Analyzes per-km GPX segments to quantify:
    - `minetti_equiv_km` / `minetti_extra_km`: Minetti-integrated equivalent distance
      (from trackpoint-level `minetti_equiv_km` when available, or integrated over `km_segments`).
    - `steep_climb_extra_km`: retained at 0.0 for schema compatibility (arbitrary stacked 0.35 km/100m
      penalty removed in favor of direct Minetti grade integration).
    - `h1_gain_share` / `h1_loss_share`: first-half vs second-half climb/descent asymmetry (0.0..1.0).
    """
    empty = {
        "minetti_equiv_km": 0.0,
        "minetti_extra_km": 0.0,
        "steep_climb_extra_km": 0.0,
        "h1_gain_share": 0.5,
        "h1_loss_share": 0.5,
        "steep_km_count": 0,
    }
    if not isinstance(gpx_course, dict):
        return dict(empty)
    segs = gpx_course.get("km_segments") or []
    if not isinstance(segs, list) or not segs:
        return dict(empty)

    total_dist = sum(max(0.05, float(s.get("dist_km") or 1.0)) for s in segs)
    mid_dist = total_dist / 2.0
    cum_d = 0.0
    h1_gain = h2_gain = 0.0
    h1_loss = h2_loss = 0.0
    steep_km_count = 0
    integrated_equiv_km = 0.0

    for s in segs:
        d_seg = max(0.05, float(s.get("dist_km") or 1.0))
        g_m = max(0.0, float(s.get("gain_m") or 0.0))
        l_m = max(0.0, float(s.get("loss_m") or 0.0))
        grade_pct = float(s.get("avg_grade_pct") or 0.0)
        if grade_pct >= 6.0 or (g_m / d_seg) >= 60.0:
            steep_km_count += 1
        integrated_equiv_km += d_seg * _grade_pace_multiplier(grade_pct / 100.0)
        seg_mid = cum_d + d_seg * 0.5
        if seg_mid <= mid_dist:
            h1_gain += g_m
            h1_loss += l_m
        else:
            h2_gain += g_m
            h2_loss += l_m
        cum_d += d_seg

    raw_minetti = gpx_course.get("minetti_equiv_km")
    if raw_minetti is not None and float(raw_minetti) > 0:
        minetti_equiv_km = float(raw_minetti)
    else:
        minetti_equiv_km = integrated_equiv_km

    minetti_extra_km = round(max(0.0, minetti_equiv_km - total_dist), 2)
    tot_g = h1_gain + h2_gain
    tot_l = h1_loss + h2_loss
    return {
        "minetti_equiv_km": round(minetti_equiv_km, 2),
        "minetti_extra_km": minetti_extra_km,
        "steep_climb_extra_km": 0.0,
        "h1_gain_share": round(h1_gain / tot_g, 3) if tot_g > 20.0 else 0.5,
        "h1_loss_share": round(h1_loss / tot_l, 3) if tot_l > 20.0 else 0.5,
        "steep_km_count": steep_km_count,
    }


def build_race_split_band(
    pacing_plan: Optional[dict],
    gpx_course: Optional[dict] = None,
) -> Optional[dict]:
    """
    Builds a 5 km (or 2 km for Half Marathon) pace & fueling split table from `pacing_plan`,
    optionally refined kilometer-by-kilometer by an uploaded GPX course profile.
    """
    if not pacing_plan:
        return None
    d_km = float(pacing_plan.get("distance_km") or 0.0)
    avg_pace_s = float(pacing_plan.get("avg_pace_sec_km") or 0.0)
    if d_km < 10.0 or avg_pace_s <= 0.0:
        return None

    total_target_sec = d_km * avg_pace_s
    step_km = 2.0 if d_km <= 22.0 else (5.0 if d_km <= 65.0 else 10.0)
    h1_hr = int(pacing_plan.get("first_half", {}).get("hr_ceiling_bpm") or 155)
    h2_hr = int(pacing_plan.get("second_half", {}).get("hr_ceiling_bpm") or 162)
    h1_p = float(pacing_plan.get("first_half", {}).get("target_pace_sec_km") or avg_pace_s)
    h2_p = float(pacing_plan.get("second_half", {}).get("target_pace_sec_km") or avg_pace_s)

    # Fueling gel interval in minutes
    fp = pacing_plan.get("fueling_plan") or {}
    est_gels = int(fp.get("est_gels_25g") or 0)
    gel_interval_sec = (total_target_sec / max(1, est_gels + 1)) if est_gels > 0 else 1800.0
    gel_interval_sec = max(1200.0, min(2400.0, gel_interval_sec))

    # Build raw split chunks with relative pace weights
    chunks: List[dict] = []
    if gpx_course and gpx_course.get("km_segments"):
        km_segs = gpx_course["km_segments"]
        gpx_dist = float(gpx_course.get("distance_km") or d_km)
        scale_d = d_km / max(1.0, gpx_dist)
        acc_dist = 0.0
        cur_start = 0.0
        cur_gain = 0.0
        cur_loss = 0.0
        cur_weight_time = 0.0
        for seg in km_segs:
            sd = float(seg["dist_km"]) * scale_d
            grade = float(seg.get("avg_grade_pct", 0.0)) / 100.0
            cur_gain += float(seg.get("gain_m", 0.0))
            cur_loss += float(seg.get("loss_m", 0.0))
            frac = min(1.0, max(0.0, (acc_dist + sd * 0.5) / max(1.0, d_km)))
            base_p_ratio = (h1_p + (h2_p - h1_p) * frac) / max(1.0, avg_pace_s)
            terrain_mult = float(seg.get("grade_weight") or grade_pace_multiplier(grade, downhill_braking=True))
            cur_weight_time += sd * terrain_mult * base_p_ratio
            acc_dist += sd
            if (acc_dist - cur_start) >= (step_km - 0.15):
                seg_d = acc_dist - cur_start
                chunks.append({
                    "start_km": round(cur_start, 1),
                    "end_km": round(acc_dist, 1),
                    "seg_km": seg_d,
                    "gain_m": int(round(cur_gain)),
                    "loss_m": int(round(cur_loss)),
                    "raw_w": cur_weight_time,
                })
                cur_start = acc_dist
                cur_gain = cur_loss = cur_weight_time = 0.0
        if (acc_dist - cur_start) >= 0.3:
            chunks.append({
                "start_km": round(cur_start, 1),
                "end_km": round(d_km, 1),
                "seg_km": acc_dist - cur_start,
                "gain_m": int(round(cur_gain)),
                "loss_m": int(round(cur_loss)),
                "raw_w": cur_weight_time,
            })
        elif (acc_dist - cur_start) > 0.0 and chunks:
            chunks[-1]["seg_km"] = chunks[-1]["seg_km"] + (acc_dist - cur_start)
            chunks[-1]["gain_m"] = int(chunks[-1]["gain_m"] + round(cur_gain))
            chunks[-1]["loss_m"] = int(chunks[-1]["loss_m"] + round(cur_loss))
            chunks[-1]["raw_w"] = chunks[-1]["raw_w"] + cur_weight_time
        if chunks:
            chunks[-1]["end_km"] = round(d_km, 1)
    else:
        pos = 0.0
        half_km = d_km / 2.0
        tot_gain = float(pacing_plan.get("elevation_gain_m") or 0.0)
        tot_loss = float(pacing_plan.get("elevation_loss_m") or 0.0)
        while pos < d_km - 0.05:
            nxt = min(d_km, pos + step_km)
            seg_d = nxt - pos
            mid = (pos + nxt) / 2.0
            frac = mid / d_km
            base_p = h1_p + (h2_p - h1_p) * frac
            chunks.append({
                "start_km": round(pos, 1),
                "end_km": round(nxt, 1),
                "seg_km": seg_d,
                "gain_m": int(round(tot_gain * (seg_d / d_km))),
                "loss_m": int(round(tot_loss * (seg_d / d_km))),
                "raw_w": seg_d * (base_p / max(1.0, avg_pace_s)),
            })
            pos = nxt

    if not chunks:
        return None

    sum_w = sum(c["raw_w"] for c in chunks)
    scale_t = total_target_sec / max(1e-6, sum_w)
    cum_sec = 0.0
    next_gel_sec = max(1500.0, gel_interval_sec)
    gel_num = 0
    splits = []
    for c in chunks:
        seg_sec = c["raw_w"] * scale_t
        seg_pace = seg_sec / max(0.1, c["seg_km"])
        cum_sec += seg_sec
        is_h2 = c["end_km"] > (d_km * 0.52)
        hr_cap = h2_hr if is_h2 else h1_hr
        net_m = c["gain_m"] - c["loss_m"]
        if c["gain_m"] >= c["seg_km"] * 18:
            terrain_tag = f"Climb +{c['gain_m']}m"
        elif c["loss_m"] >= c["seg_km"] * 18:
            terrain_tag = f"Descent -{c['loss_m']}m"
        elif c["gain_m"] > 0 or c["loss_m"] > 0:
            terrain_tag = f"+{c['gain_m']}m / -{c['loss_m']}m"
        else:
            terrain_tag = "Flat"

        fuel_cues = []
        if est_gels > 0:
            while cum_sec >= next_gel_sec and c["end_km"] < (d_km - 1.5):
                gel_num += 1
                fuel_cues.append(f"Gel #{gel_num} + fluids")
                next_gel_sec += gel_interval_sec

        splits.append({
            "label": f"{c['start_km']:g}–{c['end_km']:g} km",
            "end_km": c["end_km"],
            "seg_km": round(c["seg_km"], 2),
            "target_pace_sec_km": round(seg_pace, 1),
            "target_pace_fmt": f"{_fmt_time(seg_pace)}/km",
            "split_time_fmt": _fmt_time(seg_sec),
            "cumulative_time_fmt": _fmt_time(cum_sec),
            "hr_ceiling_bpm": hr_cap,
            "gain_m": c["gain_m"],
            "loss_m": c["loss_m"],
            "net_m": net_m,
            "terrain_tag": terrain_tag,
            "fuel_cue": ", ".join(fuel_cues) if fuel_cues else ("Finish strong!" if c["end_km"] >= d_km - 0.1 else "Sip fluids"),
        })

    return {
        "race_id": pacing_plan.get("race_id"),
        "race_name": pacing_plan.get("race_name"),
        "race_date": pacing_plan.get("race_date"),
        "distance_km": d_km,
        "predicted_time": pacing_plan.get("predicted_time"),
        "source": "GPX_COURSE" if (gpx_course and gpx_course.get("km_segments")) else "COURSE_PROFILE",
        "gpx_filename": gpx_course.get("filename") if gpx_course else None,
        "gpx_summary": {
            "distance_km": gpx_course.get("distance_km"),
            "elevation_gain_m": gpx_course.get("elevation_gain_m"),
            "elevation_loss_m": gpx_course.get("elevation_loss_m"),
            "top_climbs": gpx_course.get("top_climbs", []),
            "top_descents": gpx_course.get("top_descents", []),
        } if gpx_course else None,
        "step_km": step_km,
        "splits": splits,
    }
