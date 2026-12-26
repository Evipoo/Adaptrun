import json
import math
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta
from typing import Dict, Optional, Tuple

_WEATHER_LOCK = threading.RLock()
_WEATHER_CACHE: Dict[Tuple[float, float, int, str], Tuple[float, Optional[dict], bool]] = {}
CACHE_TTL_SEC = 1800          # 30 minutes for valid forecasts
FAILURE_CACHE_TTL_SEC = 300   # 5 minutes for upstream network/HTTP failures

def evaluate_condition_advisory(
    precip_mm: float = 0.0,
    precip_prob: float = 0.0,
    wind_kph: float = 0.0,
    wind_gust_kph: float = 0.0,
    weather_code: int = 0,
) -> dict:
    """
    Evaluates non-destructive Wind & Rain Condition Advisories for an outdoor run slot:
      - Rainy: precipitation >= 0.5 mm/h OR probability >= 60% (operational heuristic)
      - Heavy Rain / Storm: precipitation >= 2.5 mm/h OR (probability >= 80% and >= 1.0 mm/h)
        [operational heuristics] OR WMO weather code >= 95 (standard WMO thunderstorm classification)
      - Strong Wind: sustained wind >= 28 km/h OR gusts >= 40 km/h (operational heuristic;
        triggers HR/effort cue on quality reps)
    Never downgrades workout archetypes or applies arbitrary fixed headwind slowdowns.
    """
    try:
        p_mm = max(0.0, float(precip_mm or 0.0))
    except (TypeError, ValueError):
        p_mm = 0.0
    try:
        p_prob = max(0.0, min(100.0, float(precip_prob or 0.0)))
    except (TypeError, ValueError):
        p_prob = 0.0
    try:
        w_kph = max(0.0, float(wind_kph or 0.0))
    except (TypeError, ValueError):
        w_kph = 0.0
    try:
        wg_kph = max(0.0, float(wind_gust_kph or 0.0))
    except (TypeError, ValueError):
        wg_kph = 0.0
    try:
        wmo = int(weather_code or 0)
    except (TypeError, ValueError):
        wmo = 0

    is_rainy = (p_mm >= 0.5) or (p_prob >= 60.0)
    is_heavy_rain_or_storm = (p_mm >= 2.5) or (p_prob >= 80.0 and p_mm >= 1.0) or (wmo >= 95)
    is_strong_wind = (w_kph >= 28.0) or (wg_kph >= 40.0)

    tags = []
    if is_heavy_rain_or_storm:
        tags.append(f"Storm/Heavy Rain ({p_mm:.1f}mm, {int(round(p_prob))}%)")
    elif is_rainy:
        tags.append(f"Rain ({p_mm:.1f}mm, {int(round(p_prob))}%)")
    if is_strong_wind:
        gust_note = f", gusts {int(round(wg_kph))} km/h" if wg_kph >= 40.0 else ""
        tags.append(f"Strong Wind ({int(round(w_kph))} km/h{gust_note})")

    advisory_note = " • ".join(tags) if tags else ""
    return {
        "precip_mm": round(p_mm, 1),
        "precip_prob": int(round(p_prob)),
        "wind_kph": round(w_kph, 1),
        "wind_gust_kph": round(wg_kph, 1),
        "weather_code": wmo,
        "is_rainy": is_rainy,
        "is_heavy_rain_or_storm": is_heavy_rain_or_storm,
        "is_strong_wind": is_strong_wind,
        "suggest_treadmill": is_heavy_rain_or_storm,
        "suggest_wind_hr_cue": is_strong_wind,
        "summary_tags": tags,
        "advisory_note": advisory_note,
    }


def _compute_rh_and_tw(temp_c: float, dew_point_c: float) -> Tuple[float, float]:
    """
    Computes relative humidity (%) via August-Roche-Magnus (Alduchov & Eskridge 1996)
    and psychrometric wet-bulb temperature Tw (°C) via Stull (2011).
    """
    t = float(temp_c)
    dp = float(dew_point_c)
    rh = max(
        1.0,
        min(
            100.0,
            100.0 * math.exp((17.625 * dp) / (243.04 + dp) - (17.625 * t) / (243.04 + t)),
        ),
    )
    tw = (
        t * math.atan(0.151977 * math.sqrt(rh + 8.313659))
        + math.atan(t + rh)
        - math.atan(rh - 1.676331)
        + 0.00391838 * (rh ** 1.5) * math.atan(0.023101 * rh)
        - 4.686035
    )
    return rh, tw


def compute_wbgt_shade_c(temp_c: float, dew_point_c: float) -> float:
    """
    Estimates shade Wet-Bulb Globe Temperature (WBGT, °C) from ambient air temperature
    and dew point:
      1. Relative humidity (%) via August-Roche-Magnus (Alduchov & Eskridge 1996 coefficients).
      2. Psychrometric wet-bulb temperature Tw (°C) via Stull (2011).
      3. Shade WBGT = 0.7 * Tw + 0.3 * Ta (Lemke & Kjellstrom 2012).
    """
    t = float(temp_c)
    _rh, tw = _compute_rh_and_tw(t, float(dew_point_c))
    return round(0.7 * tw + 0.3 * t, 1)


def activity_ambient_wbgt_c(act) -> Optional[float]:
    """Returns stored solar/shade WBGT for an activity, falling back to shade WBGT from temp/dew point."""
    stored = getattr(act, "wbgt_c", None)
    if stored is not None:
        try:
            val = float(stored)
            if math.isfinite(val):
                return round(val, 1)
        except (TypeError, ValueError):
            pass
    t = getattr(act, "temp_c", None)
    dp = getattr(act, "dew_point_c", None)
    if t is not None and dp is not None:
        return compute_wbgt_shade_c(float(t), float(dp))
    return None


def compute_wbgt_outdoor_c(
    temp_c: float,
    dew_point_c: float,
    shortwave_radiation_wm2: Optional[float],
    wind_speed_ms: Optional[float] = None,
) -> float:
    """
    Estimates outdoor solar Wet-Bulb Globe Temperature (WBGT, °C) in pure stdlib math
    using a Dimiceli/Liljegren-style 150 mm black-globe energy balance paired with
    Stull/Magnus wet-bulb temperature:
      WBGT_outdoor = 0.7 * Tnwb + 0.2 * Tg + 0.1 * Ta
    Falls back to `compute_wbgt_shade_c()` when shortwave radiation is missing or <= 0
    (pre-dawn, night, overcast-null).
    """
    shade = compute_wbgt_shade_c(temp_c, dew_point_c)
    if shortwave_radiation_wm2 is None:
        return shade
    try:
        s_raw = float(shortwave_radiation_wm2)
    except (TypeError, ValueError):
        return shade
    if not math.isfinite(s_raw) or s_raw <= 0.0:
        return shade

    s_rad = min(1400.0, s_raw)
    try:
        u = max(0.5, float(wind_speed_ms)) if wind_speed_ms is not None else 1.5
        if not math.isfinite(u):
            u = 1.5
    except (TypeError, ValueError):
        u = 1.5

    t = float(temp_c)
    _rh, tw = _compute_rh_and_tw(t, float(dew_point_c))

    # 150 mm matte-black globe steady-state radiative + convective heat balance
    sigma = 5.670374419e-8
    eps_g = 0.95
    diam_m = 0.15
    abs_sw = 0.35 * s_rad
    ta_k = t + 273.15
    h_forced = 6.32 * (diam_m ** -0.4) * (u ** 0.6)

    tg = t + 2.0
    for _ in range(6):
        h_nat = 1.4 * ((max(0.1, abs(tg - t)) / diam_m) ** 0.25)
        h_c = max(h_nat, h_forced)
        tg_k = tg + 273.15
        f_val = eps_g * sigma * (tg_k ** 4 - ta_k ** 4) + h_c * (tg - t) - abs_sw
        df_val = 4.0 * eps_g * sigma * (tg_k ** 3) + h_c
        step = f_val / df_val
        tg -= max(-15.0, min(15.0, step))
        if abs(step) < 1e-3:
            break

    # Natural wet-bulb solar radiative increment, attenuated by convective airflow
    tnwb = tw + min(3.0, 0.0015 * s_rad / math.sqrt(u))
    wbgt_out = round(0.7 * tnwb + 0.2 * tg + 0.1 * t, 1)
    return max(shade, wbgt_out)


def compute_wbgt_pace_penalty_pct(wbgt_c: float) -> float:
    """
    Unified piecewise-linear WBGT pace-slowdown curve (Ely 2007 / Mantzios 2022):
      <= 15.0°C   : 0.0%
      15.0–20.0°C : +0.25% / °C (0.0% -> 1.25%)
      20.0–25.0°C : +0.45% / °C (1.25% -> 3.50%)
      > 25.0°C    : +0.70% / °C (capped at 10.0%)
    """
    w = float(wbgt_c)
    if w <= 15.0:
        return 0.0
    if w <= 20.0:
        return (w - 15.0) * 0.25
    if w <= 25.0:
        return 1.25 + (w - 20.0) * 0.45
    return min(10.0, 3.5 + (w - 25.0) * 0.70)


def _dampen_heat_penalty(
    raw_penalty_pct: float,
    heat_acclimation_pct: float = 0.0,
    max_dampening_pct: float = 45.0,
) -> Tuple[float, float, float]:
    """Returns (effective_penalty_pct, ha_clamped_pct, applied_dampening_pct)."""
    ha_clamped = max(0.0, min(100.0, float(heat_acclimation_pct or 0.0)))
    max_damp_pct_val = float(45.0 if max_dampening_pct is None else max_dampening_pct)
    max_damp = max(0.0, min(0.75, max_damp_pct_val / 100.0))
    dampening_ratio = max_damp * (ha_clamped / 100.0)
    eff_penalty_pct = max(0.0, float(raw_penalty_pct)) * (1.0 - dampening_ratio)
    return eff_penalty_pct, ha_clamped, dampening_ratio * 100.0


def classify_acsm_wbgt_band(wbgt_c: float) -> str:
    """
    Classifies WBGT (°C) into ACSM exertional heat-stress risk bands
    (Armstrong et al. 2007; Roberts et al. 2023):
      < 18.3°C  -> GREEN
      18.3–22.3 -> MODERATE
      22.3–25.7 -> YELLOW
      25.7–27.8 -> RED
      >= 27.8°C -> BLACK
    """
    w = float(wbgt_c)
    if w < 18.3:
        return "GREEN"
    if w < 22.3:
        return "MODERATE"
    if w < 25.7:
        return "YELLOW"
    if w < 27.8:
        return "RED"
    return "BLACK"


def compute_heat_adjustment(
    temp_c: float,
    dew_point_c: float,
    hr_fallback_threshold_c: float = 45.0,
    heat_acclimation_pct: float = 0.0,
    max_dampening_pct: float = 45.0,
    hr_fallback_wbgt_c: float = 22.3,
    shortwave_radiation_wm2: Optional[float] = None,
    wind_speed_ms: Optional[float] = None,
    indoor: bool = False,
) -> dict:
    """
    Unified WBGT-based heat & humidity pace adjustment and ACSM risk classification.
    Uses solar outdoor WBGT (`0.7*Tnwb + 0.2*Tg + 0.1*Ta`, labeled `wbgt_variant='solar'`)
    for daytime outdoor slots when `shortwave_radiation_wm2 > 0`, falling back to shade
    WBGT (`wbgt_variant='shade'`) for pre-dawn/night/indoor/missing-radiation slots.

    Pace slowdown follows the Ely (2007) / Mantzios (2022) piecewise-linear WBGT curve:
      <= 15°C: 0.0% | 15–20°C: +0.25%/°C | 20–25°C: +0.45%/°C | >25°C: +0.70%/°C (cap 10.0%),
    linearly dampened up to `max_dampening_pct` (default 45%, clamped [0%, 75%]) by Heat Acclimation.

    `force_hr_fallback` triggers strictly when `wbgt_c >= hr_fallback_wbgt_c` (default 22.3°C,
    ACSM YELLOW floor); the legacy Hadley `T+DP > 45` OR-rule is retired.
    """
    t = float(temp_c)
    dp = float(dew_point_c)
    heat_sum = round(t + dp, 1)

    rad_val: Optional[float] = None
    if shortwave_radiation_wm2 is not None:
        try:
            rf = float(shortwave_radiation_wm2)
            if math.isfinite(rf):
                rad_val = max(0.0, rf)
        except (TypeError, ValueError):
            rad_val = None

    wind_val: Optional[float] = None
    if wind_speed_ms is not None:
        try:
            wf = float(wind_speed_ms)
            if math.isfinite(wf):
                wind_val = max(0.0, wf)
        except (TypeError, ValueError):
            wind_val = None

    if (not indoor) and (rad_val is not None) and (rad_val > 0.0):
        wbgt_c = compute_wbgt_outdoor_c(t, dp, rad_val, wind_val)
        wbgt_variant = "solar"
    else:
        wbgt_c = compute_wbgt_shade_c(t, dp)
        wbgt_variant = "shade"

    raw_penalty_pct = compute_wbgt_pace_penalty_pct(wbgt_c)
    eff_penalty_pct, ha_clamped, damp_pct = _dampen_heat_penalty(
        raw_penalty_pct,
        heat_acclimation_pct=heat_acclimation_pct,
        max_dampening_pct=max_dampening_pct,
    )

    wbgt_band = classify_acsm_wbgt_band(wbgt_c)
    level = wbgt_band
    wbgt_thr = float(22.3 if hr_fallback_wbgt_c is None else hr_fallback_wbgt_c)
    force_hr = wbgt_c >= wbgt_thr
    return {
        "temp_c": round(t, 1),
        "dew_point_c": round(dp, 1),
        "heat_sum_c": heat_sum,
        "wbgt_c": wbgt_c,
        "wbgt_band": wbgt_band,
        "wbgt_variant": wbgt_variant,
        "shortwave_radiation_wm2": round(rad_val, 1) if rad_val is not None else None,
        "wind_speed_ms": round(wind_val, 2) if wind_val is not None else None,
        "raw_pace_penalty_pct": round(raw_penalty_pct, 2),
        "acclimation_pct": round(ha_clamped, 1),
        "acclimation_dampening_pct": round(damp_pct, 1),
        "pace_penalty_pct": round(eff_penalty_pct, 2),
        "force_hr_fallback": force_hr,
        "threshold_c": round(float(hr_fallback_threshold_c), 1),
        "hr_fallback_wbgt_c": round(wbgt_thr, 1),
        "level": level,
    }

def clear_weather_cache() -> None:
    with _WEATHER_LOCK:
        _WEATHER_CACHE.clear()

def _refresh_slot_for_config(
    slot: dict,
    wbgt_thr: float,
    heat_acclimation_pct: float,
    max_heat_dampening_pct: float,
) -> dict:
    wbgt_val = float(slot.get("wbgt_c", 0.0))
    raw_pen = float(
        slot["raw_pace_penalty_pct"]
        if slot.get("raw_pace_penalty_pct") is not None
        else compute_wbgt_pace_penalty_pct(wbgt_val)
    )
    eff_pen, _ha, damp_pct = _dampen_heat_penalty(
        raw_pen,
        heat_acclimation_pct=heat_acclimation_pct,
        max_dampening_pct=max_heat_dampening_pct,
    )
    return {
        **slot,
        "raw_pace_penalty_pct": round(raw_pen, 2),
        "pace_penalty_pct": round(eff_pen, 2),
        "acclimation_dampening_pct": round(damp_pct, 1),
        "force_hr_fallback": wbgt_val >= wbgt_thr,
    }


def fetch_open_meteo_weather(
    lat: float,
    lon: float,
    preferred_run_hour: int = 6,
    timeout: int = 8,
    hr_fallback_threshold_c: float = 45.0,
    hr_fallback_wbgt_c: float = 22.3,
    heat_acclimation_pct: float = 0.0,
    max_heat_dampening_pct: float = 45.0,
) -> Optional[dict]:
    """
    Fetches hourly run-time forecast temperature (°C), dew point (°C), relative humidity (%),
    wind speed (km/h), and shortwave radiation (W/m²) for `preferred_run_hour` (0-23) from
    Open-Meteo, falling back to `current` if unavailable.
    Caches valid forecasts for 30 minutes and network/HTTP failures for 5 minutes (thread-safe).
    """
    run_hr = max(0, min(23, int(preferred_run_hour)))
    lat_r = round(float(lat), 3)
    lon_r = round(float(lon), 3)
    hr_thr_r = round(float(hr_fallback_threshold_c), 1)
    wbgt_thr = float(22.3 if hr_fallback_wbgt_c is None else hr_fallback_wbgt_c)
    ha_pct = max(0.0, min(100.0, float(heat_acclimation_pct or 0.0)))
    max_damp_pct = float(45.0 if max_heat_dampening_pct is None else max_heat_dampening_pct)
    day_key = date.today().isoformat()
    key = (lat_r, lon_r, run_hr, day_key)
    now = time.time()

    with _WEATHER_LOCK:
        cached = _WEATHER_CACHE.get(key)
        if cached:
            ts, payload_val, is_ok = cached
            ttl = CACHE_TTL_SEC if is_ok else FAILURE_CACHE_TTL_SEC
            if (now - ts) < ttl:
                if payload_val is None:
                    return None
                out = dict(payload_val)
                if out.get("wbgt_c") is not None:
                    out = _refresh_slot_for_config(out, wbgt_thr, ha_pct, max_damp_pct)
                if isinstance(out.get("forecast_7d"), list):
                    out["forecast_7d"] = [
                        _refresh_slot_for_config(d, wbgt_thr, ha_pct, max_damp_pct)
                        for d in out["forecast_7d"]
                    ]
                    out["forecast_5d"] = out["forecast_7d"][:5]
                elif isinstance(out.get("forecast_5d"), list):
                    out["forecast_5d"] = [
                        _refresh_slot_for_config(d, wbgt_thr, ha_pct, max_damp_pct)
                        for d in out["forecast_5d"]
                    ]
                if isinstance(out.get("heat_window"), dict) and isinstance(out["heat_window"].get("slots"), list):
                    hw_copy = dict(out["heat_window"])
                    hw_copy["slots"] = [
                        _refresh_slot_for_config(s, wbgt_thr, ha_pct, max_damp_pct)
                        for s in hw_copy["slots"]
                    ]
                    out["heat_window"] = hw_copy
                    out["morning_window"] = hw_copy
                return out

    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat_r}&longitude={lon_r}"
        f"&hourly=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,precipitation_probability,wind_speed_10m,wind_gusts_10m,weather_code,shortwave_radiation"
        f"&current=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,wind_speed_10m,wind_gusts_10m,weather_code,shortwave_radiation"
        f"&forecast_days=7&timezone=auto"
    )
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "AdaptRun/5.13.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        temp_val = None
        dew_val = None
        hum_val = 0.0
        rad_pref: Optional[float] = None
        wind_ms_pref: Optional[float] = None
        pref_adv = evaluate_condition_advisory()
        used_source = "open-meteo-hourly"

        hourly = payload.get("hourly") or {}
        h_times = hourly.get("time") or []
        h_temps = hourly.get("temperature_2m") or []
        h_dews = hourly.get("dew_point_2m") or []
        h_hums = hourly.get("relative_humidity_2m") or []
        h_precip = hourly.get("precipitation") or []
        h_pprob = hourly.get("precipitation_probability") or []
        h_wind = hourly.get("wind_speed_10m") or []
        h_gust = hourly.get("wind_gusts_10m") or []
        h_wmo = hourly.get("weather_code") or []
        h_rad = hourly.get("shortwave_radiation") or []

        def _at(arr, i, default=0.0):
            if i is not None and i < len(arr) and arr[i] is not None:
                return arr[i]
            return default

        def _at_opt_float(arr, i) -> Optional[float]:
            if i is not None and i < len(arr) and arr[i] is not None:
                try:
                    return float(arr[i])
                except (TypeError, ValueError):
                    return None
            return None

        cur_time_raw = str((payload.get("current") or {}).get("time") or "")
        coord_day = cur_time_raw[:10] if len(cur_time_raw) >= 10 else (str(h_times[0])[:10] if h_times else day_key)

        target_suffix = f"T{run_hr:02d}:00"
        match_idx = None
        for idx, t_str in enumerate(h_times):
            if str(t_str).startswith(coord_day) and str(t_str).endswith(target_suffix):
                match_idx = idx
                break
        if match_idx is None:
            for idx, t_str in enumerate(h_times):
                if str(t_str).endswith(target_suffix):
                    match_idx = idx
                    break
        if match_idx is None and len(h_temps) > run_hr and len(h_dews) > run_hr:
            match_idx = run_hr

        if match_idx is not None and match_idx < len(h_temps) and match_idx < len(h_dews):
            if h_temps[match_idx] is not None and h_dews[match_idx] is not None:
                temp_val = float(h_temps[match_idx])
                dew_val = float(h_dews[match_idx])
                hum_val = float(_at(h_hums, match_idx, 0.0))
                rad_pref = _at_opt_float(h_rad, match_idx)
                wk_pref = _at_opt_float(h_wind, match_idx)
                wind_ms_pref = round(wk_pref / 3.6, 2) if wk_pref is not None else None
                pref_adv = evaluate_condition_advisory(
                    precip_mm=_at(h_precip, match_idx, 0.0),
                    precip_prob=_at(h_pprob, match_idx, 0.0),
                    wind_kph=_at(h_wind, match_idx, 0.0),
                    wind_gust_kph=_at(h_gust, match_idx, 0.0),
                    weather_code=_at(h_wmo, match_idx, 0),
                )

        # Build Full-Day Heat & Condition Window Advisor (05:00-21:00 today, plus preferred_run_hour)
        # & 7-Day Run-Hour Forecast Strip
        today_day_slots = []
        daily_run_hour = {}
        first_day_prefix = str(h_times[0])[:10] if h_times else coord_day
        today_prefix = coord_day if any(str(t).startswith(coord_day) for t in h_times) else first_day_prefix
        for idx, t_str in enumerate(h_times):
            if idx >= len(h_temps) or idx >= len(h_dews):
                continue
            tv, dv = h_temps[idx], h_dews[idx]
            if tv is None or dv is None:
                continue
            ts_s = str(t_str)
            d_part = ts_s[:10]
            try:
                hr_int = int(ts_s[11:13])
            except (ValueError, IndexError):
                continue
            slot_rad = _at_opt_float(h_rad, idx)
            slot_wk = _at_opt_float(h_wind, idx)
            slot_wind_ms = round(slot_wk / 3.6, 2) if slot_wk is not None else None
            adj = compute_heat_adjustment(
                float(tv),
                float(dv),
                hr_fallback_threshold_c=hr_thr_r,
                heat_acclimation_pct=ha_pct,
                max_dampening_pct=max_damp_pct,
                hr_fallback_wbgt_c=wbgt_thr,
                shortwave_radiation_wm2=slot_rad,
                wind_speed_ms=slot_wind_ms,
            )
            adv = evaluate_condition_advisory(
                precip_mm=_at(h_precip, idx, 0.0),
                precip_prob=_at(h_pprob, idx, 0.0),
                wind_kph=_at(h_wind, idx, 0.0),
                wind_gust_kph=_at(h_gust, idx, 0.0),
                weather_code=_at(h_wmo, idx, 0),
            )
            slot_meta = {
                "precip_mm": adv["precip_mm"],
                "precip_prob": adv["precip_prob"],
                "wind_kph": adv["wind_kph"],
                "wind_gust_kph": adv["wind_gust_kph"],
                "weather_code": adv["weather_code"],
                "is_rainy": adv["is_rainy"],
                "is_heavy_rain_or_storm": adv["is_heavy_rain_or_storm"],
                "is_strong_wind": adv["is_strong_wind"],
                "shortwave_radiation_wm2": adj["shortwave_radiation_wm2"],
                "wind_speed_ms": adj["wind_speed_ms"],
                "wbgt_variant": adj["wbgt_variant"],
                "raw_pace_penalty_pct": adj["raw_pace_penalty_pct"],
                "acclimation_dampening_pct": adj["acclimation_dampening_pct"],
            }
            if d_part == today_prefix and ((5 <= hr_int <= 21) or hr_int == run_hr):
                today_day_slots.append({
                    "hour": hr_int,
                    "hour_fmt": f"{hr_int:02d}:00",
                    "temp_c": adj["temp_c"],
                    "dew_point_c": adj["dew_point_c"],
                    "heat_sum_c": adj["heat_sum_c"],
                    "wbgt_c": adj["wbgt_c"],
                    "wbgt_band": adj["wbgt_band"],
                    "pace_penalty_pct": adj["pace_penalty_pct"],
                    "force_hr_fallback": adj["force_hr_fallback"],
                    "level": adj["level"],
                    **slot_meta,
                })
            if hr_int == run_hr and d_part not in daily_run_hour:
                try:
                    wd = date.fromisoformat(d_part).strftime("%a")
                except ValueError:
                    wd = d_part[5:]
                daily_run_hour[d_part] = {
                    "date": d_part,
                    "weekday": wd,
                    "hour": run_hr,
                    "temp_c": adj["temp_c"],
                    "dew_point_c": adj["dew_point_c"],
                    "heat_sum_c": adj["heat_sum_c"],
                    "wbgt_c": adj["wbgt_c"],
                    "wbgt_band": adj["wbgt_band"],
                    "pace_penalty_pct": adj["pace_penalty_pct"],
                    "force_hr_fallback": adj["force_hr_fallback"],
                    "level": adj["level"],
                    **slot_meta,
                }

        heat_window = None
        if today_day_slots:
            today_day_slots.sort(key=lambda x: x["hour"])
            am_slots = [s for s in today_day_slots if 5 <= s["hour"] <= 10]
            pm_slots = [s for s in today_day_slots if 15 <= s["hour"] <= 21]

            def _pick_best_slot(pool, prefer_later=False):
                dry_safe = [s for s in pool if not s.get("is_rainy") and s.get("level") not in ("RED", "BLACK")]
                candidates = dry_safe if dry_safe else [s for s in pool if not s.get("is_heavy_rain_or_storm")] or pool
                return min(
                    candidates,
                    key=lambda x: (
                        1 if x.get("is_heavy_rain_or_storm") else 0,
                        1 if x.get("is_rainy") else 0,
                        x["pace_penalty_pct"],
                        x["wbgt_c"],
                        x.get("precip_mm", 0.0),
                        x.get("wind_kph", 0.0),
                        -x["hour"] if prefer_later else x["hour"],
                    ),
                )

            coolest = _pick_best_slot(today_day_slots, prefer_later=False)
            warmest = max(today_day_slots, key=lambda x: (x["wbgt_c"], x["pace_penalty_pct"], x["hour"]))
            best_am = _pick_best_slot(am_slots, prefer_later=False) if am_slots else coolest
            best_pm = _pick_best_slot(pm_slots, prefer_later=True) if pm_slots else coolest
            pref_slot = next((x for x in today_day_slots if x["hour"] == run_hr), coolest)
            delta_pen = round(warmest["pace_penalty_pct"] - coolest["pace_penalty_pct"], 1)

            def _cond_tag(s):
                bits = []
                if s.get("is_rainy"):
                    bits.append(f"rain {s['precip_mm']}mm")
                if s.get("is_strong_wind"):
                    bits.append(f"wind {int(round(s['wind_kph']))} km/h")
                return f" [{', '.join(bits)}]" if bits else ""

            is_pm_runner = run_hr >= 14
            rain_avoided_note = ""
            if any(s.get("is_rainy") for s in today_day_slots) and not coolest.get("is_rainy"):
                rain_avoided_note = " (dry window preferred)"

            if warmest["pace_penalty_pct"] >= 1.0:
                if is_pm_runner and best_pm:
                    pref_note = (
                        f" vs your {pref_slot['hour_fmt']} slot ({pref_slot['temp_c']}°C, WBGT {pref_slot['wbgt_c']}°C, +{pref_slot['pace_penalty_pct']}%{_cond_tag(pref_slot)})"
                        if pref_slot["hour"] != best_pm["hour"] and (pref_slot["pace_penalty_pct"] > best_pm["pace_penalty_pct"] or pref_slot.get("is_rainy"))
                        else ""
                    )
                    advice = (
                        f"Best PM window: {best_pm['hour_fmt']} ({best_pm['temp_c']}°C / WBGT {best_pm['wbgt_c']}°C {best_pm['wbgt_variant']}, {best_pm['level']}{_cond_tag(best_pm)}){pref_note}{rain_avoided_note} • "
                        f"Best AM: {best_am['hour_fmt']} ({best_am['temp_c']}°C / WBGT {best_am['wbgt_c']}°C{_cond_tag(best_am)}) • "
                        f"Peak heat: {warmest['hour_fmt']} ({warmest['temp_c']}°C / WBGT {warmest['wbgt_c']}°C, +{warmest['pace_penalty_pct']}% pace penalty)."
                    )
                else:
                    advice = (
                        f"Best AM window: {best_am['hour_fmt']} ({best_am['temp_c']}°C / WBGT {best_am['wbgt_c']}°C {best_am['wbgt_variant']}, {best_am['level']}{_cond_tag(best_am)}){rain_avoided_note} • "
                        f"Best PM: {best_pm['hour_fmt']} ({best_pm['temp_c']}°C / WBGT {best_pm['wbgt_c']}°C, {best_pm['level']}{_cond_tag(best_pm)}) • "
                        f"Peak heat: {warmest['hour_fmt']} ({warmest['temp_c']}°C / WBGT {warmest['wbgt_c']}°C, +{warmest['pace_penalty_pct']}% pace penalty)."
                    )
            else:
                extra_cond = f" • {pref_adv['advisory_note']}" if pref_adv.get("advisory_note") else ""
                advice = (
                    f"Comfortable thermal conditions ({coolest['temp_c']}°C–{warmest['temp_c']}°C across 05:00–21:00; "
                    f"best AM {best_am['hour_fmt']} {best_am['temp_c']}°C{_cond_tag(best_am)}, best PM {best_pm['hour_fmt']} {best_pm['temp_c']}°C{_cond_tag(best_pm)}){rain_avoided_note}{extra_cond}."
                )

            heat_window = {
                "scan_range": "05:00–21:00",
                "best_hour": coolest["hour"],
                "best_hour_fmt": coolest["hour_fmt"],
                "best_temp_c": coolest["temp_c"],
                "best_wbgt_c": coolest["wbgt_c"],
                "best_level": coolest["level"],
                "best_morning": best_am,
                "best_evening": best_pm,
                "preferred_hour": pref_slot["hour"],
                "preferred_hour_fmt": pref_slot["hour_fmt"],
                "preferred_temp_c": pref_slot["temp_c"],
                "preferred_wbgt_c": pref_slot["wbgt_c"],
                "preferred_penalty_pct": pref_slot["pace_penalty_pct"],
                "preferred_raw_penalty_pct": pref_slot["raw_pace_penalty_pct"],
                "preferred_level": pref_slot["level"],
                "warmest_hour": warmest["hour"],
                "warmest_hour_fmt": warmest["hour_fmt"],
                "warmest_temp_c": warmest["temp_c"],
                "warmest_wbgt_c": warmest["wbgt_c"],
                "warmest_penalty_pct": warmest["pace_penalty_pct"],
                "warmest_raw_penalty_pct": warmest["raw_pace_penalty_pct"],
                "penalty_spread_pct": delta_pen,
                "advice": advice,
                "slots": today_day_slots,
            }

        forecast_7d = [daily_run_hour[k] for k in sorted(daily_run_hour.keys())[:7]]
        forecast_5d = forecast_7d[:5]

        if temp_val is None or dew_val is None:
            cur = payload.get("current") or {}
            if "temperature_2m" in cur and "dew_point_2m" in cur:
                temp_val = float(cur["temperature_2m"])
                dew_val = float(cur["dew_point_2m"])
                hum_val = float(cur.get("relative_humidity_2m", 0.0) or 0.0)
                if cur.get("shortwave_radiation") is not None:
                    try:
                        rad_pref = float(cur["shortwave_radiation"])
                    except (TypeError, ValueError):
                        rad_pref = None
                if cur.get("wind_speed_10m") is not None:
                    try:
                        wind_ms_pref = round(float(cur["wind_speed_10m"]) / 3.6, 2)
                    except (TypeError, ValueError):
                        wind_ms_pref = None
                pref_adv = evaluate_condition_advisory(
                    precip_mm=cur.get("precipitation", 0.0),
                    precip_prob=0.0,
                    wind_kph=cur.get("wind_speed_10m", 0.0),
                    wind_gust_kph=cur.get("wind_gusts_10m", 0.0),
                    weather_code=cur.get("weather_code", 0),
                )
                used_source = "open-meteo-current"

        if temp_val is None or dew_val is None:
            with _WEATHER_LOCK:
                _WEATHER_CACHE[key] = (now, None, False)
            return None

        pref_adj = compute_heat_adjustment(
            temp_val,
            dew_val,
            hr_fallback_threshold_c=hr_thr_r,
            heat_acclimation_pct=ha_pct,
            max_dampening_pct=max_damp_pct,
            hr_fallback_wbgt_c=wbgt_thr,
            shortwave_radiation_wm2=rad_pref,
            wind_speed_ms=wind_ms_pref,
        )

        result = {
            "temp_c": temp_val,
            "dew_point_c": dew_val,
            "humidity_pct": hum_val,
            "shortwave_radiation_wm2": pref_adj["shortwave_radiation_wm2"],
            "wind_speed_ms": pref_adj["wind_speed_ms"],
            "wbgt_c": pref_adj["wbgt_c"],
            "wbgt_band": pref_adj["wbgt_band"],
            "wbgt_variant": pref_adj["wbgt_variant"],
            "raw_pace_penalty_pct": pref_adj["raw_pace_penalty_pct"],
            "pace_penalty_pct": pref_adj["pace_penalty_pct"],
            "acclimation_dampening_pct": pref_adj["acclimation_dampening_pct"],
            "force_hr_fallback": pref_adj["force_hr_fallback"],
            "precip_mm": pref_adv["precip_mm"],
            "precip_prob": pref_adv["precip_prob"],
            "wind_kph": pref_adv["wind_kph"],
            "wind_gust_kph": pref_adv["wind_gust_kph"],
            "weather_code": pref_adv["weather_code"],
            "condition_advisory": pref_adv,
            "forecast_hour": run_hr,
            "source": used_source,
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "heat_window": heat_window,
            "morning_window": heat_window,
            "forecast_5d": forecast_5d,
            "forecast_7d": forecast_7d,
        }
        with _WEATHER_LOCK:
            _WEATHER_CACHE[key] = (now, result, True)
        return dict(result)
    except Exception:
        with _WEATHER_LOCK:
            _WEATHER_CACHE[key] = (now, None, False)
        return None


def _parse_hourly_weather_lookup(
    payload: dict,
) -> Dict[Tuple[str, int], Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]]:
    hourly = (payload or {}).get("hourly") or {}
    h_times = hourly.get("time") or []
    h_temps = hourly.get("temperature_2m") or []
    h_dews = hourly.get("dew_point_2m") or []
    h_rad = hourly.get("shortwave_radiation") or []
    h_wind = hourly.get("wind_speed_10m") or []

    lookup: Dict[Tuple[str, int], Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]] = {}
    for idx, t_str in enumerate(h_times):
        ts_s = str(t_str)
        if len(ts_s) < 13:
            continue
        d_part = ts_s[:10]
        try:
            hr_int = int(ts_s[11:13])
        except (ValueError, IndexError):
            continue
        raw_t = h_temps[idx] if idx < len(h_temps) else None
        raw_dp = h_dews[idx] if idx < len(h_dews) else None
        raw_rad = h_rad[idx] if idx < len(h_rad) else None
        raw_wind = h_wind[idx] if idx < len(h_wind) else None
        try:
            t_val = round(float(raw_t), 1) if raw_t is not None else None
            if t_val is not None and not (-30.0 <= t_val <= 55.0):
                t_val = None
        except (TypeError, ValueError):
            t_val = None
        try:
            dp_val = round(float(raw_dp), 1) if raw_dp is not None else None
            if dp_val is not None and not (-30.0 <= dp_val <= 35.0):
                dp_val = None
        except (TypeError, ValueError):
            dp_val = None
        try:
            rad_val = round(max(0.0, float(raw_rad)), 1) if raw_rad is not None else None
            if rad_val is not None and not math.isfinite(rad_val):
                rad_val = None
        except (TypeError, ValueError):
            rad_val = None
        try:
            wind_ms_val = round(max(0.0, float(raw_wind)) / 3.6, 2) if raw_wind is not None else None
            if wind_ms_val is not None and not math.isfinite(wind_ms_val):
                wind_ms_val = None
        except (TypeError, ValueError):
            wind_ms_val = None
        lookup[(d_part, hr_int)] = (t_val, dp_val, rad_val, wind_ms_val)
    return lookup


def compute_window_wbgt_stats(
    lookup: Dict[Tuple[str, int], Tuple],
    act_date: date,
    start_hour: int,
    duration_min: float = 60.0,
) -> Optional[dict]:
    """
    Computes duration-weighted mean temperature, dew point, WBGT (solar when daytime radiation > 0,
    shade otherwise), max WBGT, and `wbgt_variant` across `[start_hour, start_hour + duration_min]`.
    """
    hr0 = max(0, min(23, int(start_hour)))
    try:
        dur = float(duration_min or 0.0)
    except (TypeError, ValueError):
        dur = 0.0
    if dur <= 0.0:
        dur = 60.0

    start_dt = datetime(act_date.year, act_date.month, act_date.day, hr0, 0)
    rem = dur
    cur_dt = start_dt

    t_wsum = t_wtot = 0.0
    dp_wsum = dp_wtot = 0.0
    wbgt_wsum = wbgt_wtot = 0.0
    wbgt_max: Optional[float] = None
    rad_wsum = rad_wtot = 0.0
    wind_wsum = wind_wtot = 0.0
    any_solar = False

    while rem > 1e-6:
        slot_min = min(60.0, rem)
        entry = lookup.get((cur_dt.date().isoformat(), cur_dt.hour))
        if entry:
            t_val = entry[0]
            dp_val = entry[1]
            rad_val = entry[2] if len(entry) > 2 else None
            wind_ms_val = entry[3] if len(entry) > 3 else None
            if t_val is not None:
                t_wsum += float(t_val) * slot_min
                t_wtot += slot_min
            if dp_val is not None:
                dp_wsum += float(dp_val) * slot_min
                dp_wtot += slot_min
            if rad_val is not None:
                rad_wsum += float(rad_val) * slot_min
                rad_wtot += slot_min
            if wind_ms_val is not None:
                wind_wsum += float(wind_ms_val) * slot_min
                wind_wtot += slot_min
            if t_val is not None and dp_val is not None:
                if rad_val is not None and float(rad_val) > 0.0:
                    slot_wbgt = compute_wbgt_outdoor_c(t_val, dp_val, rad_val, wind_ms_val)
                    any_solar = True
                else:
                    slot_wbgt = compute_wbgt_shade_c(t_val, dp_val)
                wbgt_wsum += slot_wbgt * slot_min
                wbgt_wtot += slot_min
                wbgt_max = slot_wbgt if wbgt_max is None else max(wbgt_max, slot_wbgt)
        rem -= slot_min
        cur_dt += timedelta(hours=1)

    if t_wtot <= 0.0 and dp_wtot <= 0.0:
        return None
    return {
        "temp_c": round(t_wsum / t_wtot, 1) if t_wtot > 0.0 else None,
        "dew_point_c": round(dp_wsum / dp_wtot, 1) if dp_wtot > 0.0 else None,
        "wbgt_c": round(wbgt_wsum / wbgt_wtot, 1) if wbgt_wtot > 0.0 else None,
        "wbgt_max_c": round(wbgt_max, 1) if wbgt_max is not None else None,
        "wbgt_variant": "solar" if any_solar else "shade",
        "shortwave_radiation_wm2": round(rad_wsum / rad_wtot, 1) if rad_wtot > 0.0 else None,
        "wind_speed_ms": round(wind_wsum / wind_wtot, 2) if wind_wtot > 0.0 else None,
    }


def _can_set_attr(obj, field_name: str) -> bool:
    fields = getattr(type(obj), "model_fields", None)
    if isinstance(fields, dict):
        return field_name in fields
    return hasattr(obj, field_name) or (isinstance(getattr(obj, "__dict__", None), dict))


def _resolve_activity_coords(act, default_lat: float, default_lon: float) -> Tuple[float, float]:
    act_lat = getattr(act, "start_lat", None)
    act_lon = getattr(act, "start_lon", None)
    if act_lat is not None and act_lon is not None:
        try:
            al, ao = float(act_lat), float(act_lon)
            if -90.0 <= al <= 90.0 and -180.0 <= ao <= 180.0 and (al != 0.0 or ao != 0.0):
                return round(al, 4), round(ao, 4)
        except (TypeError, ValueError):
            pass
    return round(default_lat, 4), round(default_lon, 4)


def backfill_activities_ambient_weather(
    activities,
    lat: float,
    lon: float,
    default_hour: int = 6,
    timeout: int = 10,
    lookback_days: int = 90,
) -> int:
    """
    Backfills missing `temp_c` / `dew_point_c` (plus optional duration-weighted solar/shade
    `wbgt_c` / `wbgt_max_c` / `wbgt_variant`) on outdoor running activities within the last
    `lookback_days` (default 90; 180 when backfilling LT1 WBGT gates, up to 365 for seasonal
    manual syncs).

    - Fetches `temperature_2m,dew_point_2m,shortwave_radiation,wind_speed_10m`.
    - Uses `/v1/forecast?past_days=7` for activities within the last 5 days to bypass ERA5 lag.
    - Uses per-activity `start_lat`/`start_lon` when present, falling back to `(lat, lon)`.
    - Computes duration-weighted mean/max WBGT over `[start_hour, start_hour + duration_min]`.
    Returns the number of activities updated; swallows network/HTTP failures gracefully.
    """
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return 0
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0) or (lat_f == 0.0 and lon_f == 0.0):
        return 0

    today = date.today()
    cutoff = today - timedelta(days=max(1, int(lookback_days)))
    solar_cutoff = today - timedelta(days=90)
    recent_cutoff = today - timedelta(days=5)
    candidates = []
    for act in activities or []:
        if getattr(act, "sport_type", None) not in ("Run", "TrailRun"):
            continue
        name_l = (getattr(act, "name", None) or "").lower()
        if any(tok in name_l for tok in ("treadmill", "indoor", "zwift")):
            continue
        act_date = getattr(act, "activity_date", None)
        if not isinstance(act_date, date) or act_date < cutoff or act_date > today:
            continue
        missing_td = getattr(act, "temp_c", None) is None or getattr(act, "dew_point_c", None) is None
        recent_missing_wbgt = act_date >= solar_cutoff and getattr(act, "wbgt_c", None) is None
        if missing_td or recent_missing_wbgt:
            candidates.append(act)

    if not candidates:
        return 0

    fallback_hr = max(0, min(23, int(default_hour)))

    groups: Dict[Tuple[float, float], list] = {}
    for act in candidates:
        coord_key = _resolve_activity_coords(act, lat_f, lon_f)
        groups.setdefault(coord_key, []).append(act)

    def _fetch_lookup(url: str) -> Optional[Dict[Tuple[str, int], Tuple]]:
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "AdaptRun/5.13.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            return _parse_hourly_weather_lookup(payload)
        except Exception:
            return None

    updated = 0
    for (lat_r, lon_r), grp_acts in groups.items():
        recent_acts = [a for a in grp_acts if a.activity_date >= recent_cutoff]
        archive_acts = [a for a in grp_acts if a.activity_date < recent_cutoff]
        lookup: Dict[Tuple[str, int], Tuple] = {}

        if archive_acts:
            start_d = min(a.activity_date for a in archive_acts)
            end_d = max(a.activity_date for a in archive_acts)
            arch_url = (
                f"https://archive-api.open-meteo.com/v1/archive"
                f"?latitude={lat_r}&longitude={lon_r}"
                f"&start_date={start_d.isoformat()}&end_date={end_d.isoformat()}"
                f"&hourly=temperature_2m,dew_point_2m,shortwave_radiation,wind_speed_10m&timezone=auto"
            )
            arch_data = _fetch_lookup(arch_url)
            if arch_data:
                lookup.update(arch_data)

        if recent_acts:
            fc_url = (
                f"https://api.open-meteo.com/v1/forecast"
                f"?latitude={lat_r}&longitude={lon_r}"
                f"&hourly=temperature_2m,dew_point_2m,shortwave_radiation,wind_speed_10m"
                f"&past_days=7&forecast_days=1&timezone=auto"
            )
            fc_data = _fetch_lookup(fc_url)
            if fc_data:
                lookup.update(fc_data)

        if not lookup:
            continue

        for act in grp_acts:
            run_hr = fallback_hr
            act_hr = getattr(act, "start_hour", None)
            if isinstance(act_hr, int) and 0 <= act_hr <= 23:
                run_hr = act_hr
            stats = compute_window_wbgt_stats(
                lookup,
                act.activity_date,
                run_hr,
                getattr(act, "duration_min", 60.0),
            )
            if not stats:
                continue
            changed = False
            if getattr(act, "temp_c", None) is None and stats["temp_c"] is not None:
                act.temp_c = stats["temp_c"]
                changed = True
            if getattr(act, "dew_point_c", None) is None and stats["dew_point_c"] is not None:
                act.dew_point_c = stats["dew_point_c"]
                changed = True
            if stats["wbgt_c"] is not None and _can_set_attr(act, "wbgt_c"):
                if getattr(act, "wbgt_c", None) is None:
                    changed = True
                setattr(act, "wbgt_c", stats["wbgt_c"])
            if stats["wbgt_max_c"] is not None and _can_set_attr(act, "wbgt_max_c"):
                setattr(act, "wbgt_max_c", stats["wbgt_max_c"])
            if _can_set_attr(act, "wbgt_variant"):
                setattr(act, "wbgt_variant", stats["wbgt_variant"])
            if changed:
                updated += 1
    return updated


def fetch_weather_for_config(cfg_snap) -> Optional[dict]:
    """Fetches current run-hour forecast using weather coordinates and thresholds from `cfg_snap`."""
    if not getattr(cfg_snap, "weather_enabled", False):
        return None
    return fetch_open_meteo_weather(
        cfg_snap.weather_lat,
        cfg_snap.weather_lon,
        preferred_run_hour=cfg_snap.preferred_run_hour,
        hr_fallback_threshold_c=cfg_snap.heat_hr_fallback_threshold_c,
        hr_fallback_wbgt_c=cfg_snap.heat_hr_fallback_wbgt_c,
        max_heat_dampening_pct=float(getattr(cfg_snap, "max_heat_dampening_pct", 45.0)),
    )


def maybe_backfill_activities_weather(activities: list, cfg_snap, lookback_days: int = 180) -> int:
    """Safely backfills ambient temp/dew point on imported activities when weather coordinates are configured."""
    if not (
        getattr(cfg_snap, "weather_enabled", False)
        and (float(getattr(cfg_snap, "weather_lat", 0.0) or 0.0) != 0.0 or float(getattr(cfg_snap, "weather_lon", 0.0) or 0.0) != 0.0)
        and activities
    ):
        return 0
    try:
        return backfill_activities_ambient_weather(
            activities,
            cfg_snap.weather_lat,
            cfg_snap.weather_lon,
            default_hour=cfg_snap.preferred_run_hour,
            lookback_days=lookback_days,
        )
    except Exception:
        return 0
