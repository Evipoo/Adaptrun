import inspect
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


def compute_wbgt_shade_c(temp_c: float, dew_point_c: float) -> float:
    """
    Estimates shade Wet-Bulb Globe Temperature (WBGT, °C) from ambient air temperature
    and dew point:
      1. Relative humidity (%) via August-Roche-Magnus (Alduchov & Eskridge 1996 coefficients).
      2. Psychrometric wet-bulb temperature Tw (°C) via Stull (2011).
      3. Shade WBGT = 0.7 * Tw + 0.3 * Ta (Lemke & Kjellstrom 2012).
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
    return round(0.7 * tw + 0.3 * t, 1)


def classify_acsm_wbgt_band(wbgt_c: float) -> str:
    """
    Classifies shade WBGT (°C) into ACSM exertional heat-stress risk bands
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
    hr_fallback_wbgt_c: float = 25.6,
) -> dict:
    """
    Evidence-based heat & humidity pace adjustment and WBGT risk classification.
    Uses the true unshifted Mark Hadley / Maximum Performance Running Temp+Dew (°F)
    piecewise linear pace-slowdown curve (`sum_f = 1.8 * (temp_c + dew_point_c) + 64.0`):
      <= 100°F sum : 0.0%
      100–110°F    : 0.0% -> 0.5%
      110–120°F    : 0.5% -> 1.0%
      120–130°F    : 1.0% -> 2.0%
      130–140°F    : 2.0% -> 3.0%
      140–150°F    : 3.0% -> 4.5%
      150–160°F    : 4.5% -> 6.0%
      160–170°F    : 6.0% -> 8.0%
      > 170°F      : 8.0% + 0.2% per °F, capped at 10.0%

    Heat Acclimation (0–100%) linearly dampens `pace_penalty_pct` up to `max_dampening_pct`
    (clamped to [0%, 75%]); note that `max_dampening_pct` is a configurable operational
    heuristic (not derived from Daanen et al. 2018 or Tyler et al. 2016).
    Thermal safety classification uses shade WBGT (Stull 2011; Lemke & Kjellstrom 2012)
    and ACSM risk bands (`GREEN`/`MODERATE`/`YELLOW`/`RED`/`BLACK`). `force_hr_fallback`
    triggers when `wbgt_c >= hr_fallback_wbgt_c` OR `heat_sum_c > hr_fallback_threshold_c`.
    """
    t = float(temp_c)
    dp = float(dew_point_c)
    heat_sum = round(t + dp, 1)
    sum_f = 1.8 * (t + dp) + 64.0

    if sum_f <= 100.0:
        raw_penalty_pct = 0.0
    elif sum_f <= 110.0:
        raw_penalty_pct = ((sum_f - 100.0) / 10.0) * 0.5
    elif sum_f <= 120.0:
        raw_penalty_pct = 0.5 + ((sum_f - 110.0) / 10.0) * 0.5
    elif sum_f <= 130.0:
        raw_penalty_pct = 1.0 + ((sum_f - 120.0) / 10.0) * 1.0
    elif sum_f <= 140.0:
        raw_penalty_pct = 2.0 + ((sum_f - 130.0) / 10.0) * 1.0
    elif sum_f <= 150.0:
        raw_penalty_pct = 3.0 + ((sum_f - 140.0) / 10.0) * 1.5
    elif sum_f <= 160.0:
        raw_penalty_pct = 4.5 + ((sum_f - 150.0) / 10.0) * 1.5
    elif sum_f <= 170.0:
        raw_penalty_pct = 6.0 + ((sum_f - 160.0) / 10.0) * 2.0
    else:
        raw_penalty_pct = min(10.0, 8.0 + (sum_f - 170.0) * 0.2)

    ha_clamped = max(0.0, min(100.0, float(heat_acclimation_pct or 0.0)))
    max_damp_pct_val = float(45.0 if max_dampening_pct is None else max_dampening_pct)
    max_damp = max(0.0, min(0.75, max_damp_pct_val / 100.0))
    dampening_ratio = max_damp * (ha_clamped / 100.0)
    eff_penalty_pct = raw_penalty_pct * (1.0 - dampening_ratio)

    wbgt_c = compute_wbgt_shade_c(t, dp)
    wbgt_band = classify_acsm_wbgt_band(wbgt_c)
    level = wbgt_band
    wbgt_thr = float(25.6 if hr_fallback_wbgt_c is None else hr_fallback_wbgt_c)
    force_hr = (wbgt_c >= wbgt_thr) or (heat_sum > float(hr_fallback_threshold_c))
    return {
        "temp_c": round(t, 1),
        "dew_point_c": round(dp, 1),
        "heat_sum_c": heat_sum,
        "wbgt_c": wbgt_c,
        "wbgt_band": wbgt_band,
        "raw_pace_penalty_pct": round(raw_penalty_pct, 2),
        "acclimation_pct": round(ha_clamped, 1),
        "acclimation_dampening_pct": round(dampening_ratio * 100.0, 1),
        "pace_penalty_pct": round(eff_penalty_pct, 2),
        "force_hr_fallback": force_hr,
        "threshold_c": round(float(hr_fallback_threshold_c), 1),
        "hr_fallback_wbgt_c": round(wbgt_thr, 1),
        "level": level,
    }

def clear_weather_cache() -> None:
    with _WEATHER_LOCK:
        _WEATHER_CACHE.clear()

def fetch_open_meteo_weather(
    lat: float,
    lon: float,
    preferred_run_hour: int = 6,
    timeout: int = 8,
    hr_fallback_threshold_c: float = 45.0,
    hr_fallback_wbgt_c: float = 25.6,
) -> Optional[dict]:
    """
    Fetches hourly run-time forecast temperature (°C), dew point (°C), and relative humidity (%)
    for `preferred_run_hour` (0-23) from Open-Meteo, falling back to `current` if unavailable.
    Caches valid forecasts for 30 minutes and network/HTTP failures for 5 minutes (thread-safe).
    """
    run_hr = max(0, min(23, int(preferred_run_hour)))
    lat_r = round(float(lat), 3)
    lon_r = round(float(lon), 3)
    hr_thr_r = round(float(hr_fallback_threshold_c), 1)
    wbgt_thr = float(25.6 if hr_fallback_wbgt_c is None else hr_fallback_wbgt_c)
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
                if isinstance(out.get("forecast_7d"), list):
                    out["forecast_7d"] = [
                        {
                            **d,
                            "force_hr_fallback": (
                                (float(d.get("wbgt_c", 0.0)) >= wbgt_thr)
                                or (float(d.get("heat_sum_c", 0.0)) > hr_thr_r)
                            ),
                        }
                        for d in out["forecast_7d"]
                    ]
                    out["forecast_5d"] = out["forecast_7d"][:5]
                elif isinstance(out.get("forecast_5d"), list):
                    out["forecast_5d"] = [
                        {
                            **d,
                            "force_hr_fallback": (
                                (float(d.get("wbgt_c", 0.0)) >= wbgt_thr)
                                or (float(d.get("heat_sum_c", 0.0)) > hr_thr_r)
                            ),
                        }
                        for d in out["forecast_5d"]
                    ]
                return out

    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat_r}&longitude={lon_r}"
        f"&hourly=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,precipitation_probability,wind_speed_10m,wind_gusts_10m,weather_code"
        f"&current=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,wind_speed_10m,wind_gusts_10m,weather_code"
        f"&forecast_days=7&timezone=auto"
    )
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "AdaptRun/5.11.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        temp_val = None
        dew_val = None
        hum_val = 0.0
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

        def _at(arr, i, default=0.0):
            if i is not None and i < len(arr) and arr[i] is not None:
                return arr[i]
            return default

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
                pref_adv = evaluate_condition_advisory(
                    precip_mm=_at(h_precip, match_idx, 0.0),
                    precip_prob=_at(h_pprob, match_idx, 0.0),
                    wind_kph=_at(h_wind, match_idx, 0.0),
                    wind_gust_kph=_at(h_gust, match_idx, 0.0),
                    weather_code=_at(h_wmo, match_idx, 0),
                )

        # Build Full-Day Heat & Condition Window Advisor (05:00-21:00 today, plus preferred_run_hour)
        # & 5-Day Run-Hour Forecast Strip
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
            adj = compute_heat_adjustment(
                float(tv),
                float(dv),
                hr_fallback_threshold_c=hr_thr_r,
                hr_fallback_wbgt_c=wbgt_thr,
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
                        x["heat_sum_c"],
                        x.get("precip_mm", 0.0),
                        x.get("wind_kph", 0.0),
                        -x["hour"] if prefer_later else x["hour"],
                    ),
                )

            coolest = _pick_best_slot(today_day_slots, prefer_later=False)
            warmest = max(today_day_slots, key=lambda x: (x["heat_sum_c"], x["hour"]))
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
                        f" vs your {pref_slot['hour_fmt']} slot ({pref_slot['temp_c']}°C, +{pref_slot['pace_penalty_pct']}%{_cond_tag(pref_slot)})"
                        if pref_slot["hour"] != best_pm["hour"] and (pref_slot["pace_penalty_pct"] > best_pm["pace_penalty_pct"] or pref_slot.get("is_rainy"))
                        else ""
                    )
                    advice = (
                        f"Best PM window: {best_pm['hour_fmt']} ({best_pm['temp_c']}°C / Dew {best_pm['dew_point_c']}°C, {best_pm['level']}{_cond_tag(best_pm)}){pref_note}{rain_avoided_note} • "
                        f"Best AM: {best_am['hour_fmt']} ({best_am['temp_c']}°C{_cond_tag(best_am)}) • "
                        f"Peak heat: {warmest['hour_fmt']} ({warmest['temp_c']}°C, +{warmest['pace_penalty_pct']}% pace penalty)."
                    )
                else:
                    advice = (
                        f"Best AM window: {best_am['hour_fmt']} ({best_am['temp_c']}°C / Dew {best_am['dew_point_c']}°C, {best_am['level']}{_cond_tag(best_am)}){rain_avoided_note} • "
                        f"Best PM: {best_pm['hour_fmt']} ({best_pm['temp_c']}°C, {best_pm['level']}{_cond_tag(best_pm)}) • "
                        f"Peak heat: {warmest['hour_fmt']} ({warmest['temp_c']}°C, +{warmest['pace_penalty_pct']}% pace penalty)."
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
                "best_level": coolest["level"],
                "best_morning": best_am,
                "best_evening": best_pm,
                "preferred_hour": pref_slot["hour"],
                "preferred_hour_fmt": pref_slot["hour_fmt"],
                "preferred_temp_c": pref_slot["temp_c"],
                "preferred_penalty_pct": pref_slot["pace_penalty_pct"],
                "preferred_level": pref_slot["level"],
                "warmest_hour": warmest["hour"],
                "warmest_hour_fmt": warmest["warmest_hour"] if False else warmest["hour_fmt"],
                "warmest_temp_c": warmest["temp_c"],
                "warmest_penalty_pct": warmest["pace_penalty_pct"],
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

        result = {
            "temp_c": temp_val,
            "dew_point_c": dew_val,
            "humidity_pct": hum_val,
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


def backfill_activities_ambient_weather(
    activities,
    lat: float,
    lon: float,
    default_hour: int = 6,
    timeout: int = 10,
    lookback_days: int = 90,
) -> int:
    """
    Backfills missing `temp_c` / `dew_point_c` on outdoor running activities within the last
    `lookback_days` (default 90; 180 when backfilling LT1 WBGT gates, up to 365 for seasonal manual syncs) using Open-Meteo's Historical Weather Archive API
    at each activity's local `start_hour` (falling back to `default_hour` for rows lacking it).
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
        if getattr(act, "temp_c", None) is None or getattr(act, "dew_point_c", None) is None:
            candidates.append(act)

    if not candidates:
        return 0

    start_d = min(a.activity_date for a in candidates)
    end_d = max(a.activity_date for a in candidates)
    fallback_hr = max(0, min(23, int(default_hour)))
    lat_r = round(lat_f, 4)
    lon_r = round(lon_f, 4)

    url = (
        f"https://archive-api.open-meteo.com/v1/archive"
        f"?latitude={lat_r}&longitude={lon_r}"
        f"&start_date={start_d.isoformat()}&end_date={end_d.isoformat()}"
        f"&hourly=temperature_2m,dew_point_2m&timezone=auto"
    )
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "AdaptRun/5.11.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return 0

    hourly = (payload or {}).get("hourly") or {}
    h_times = hourly.get("time") or []
    h_temps = hourly.get("temperature_2m") or []
    h_dews = hourly.get("dew_point_2m") or []

    lookup: Dict[Tuple[str, int], Tuple[Optional[float], Optional[float]]] = {}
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
        lookup[(d_part, hr_int)] = (t_val, dp_val)

    updated = 0
    for act in candidates:
        run_hr = fallback_hr
        act_hr = getattr(act, "start_hour", None)
        if isinstance(act_hr, int) and 0 <= act_hr <= 23:
            run_hr = act_hr
        vals = lookup.get((act.activity_date.isoformat(), run_hr))
        if not vals:
            continue
        t_val, dp_val = vals
        changed = False
        if getattr(act, "temp_c", None) is None and t_val is not None:
            act.temp_c = t_val
            changed = True
        if getattr(act, "dew_point_c", None) is None and dp_val is not None:
            act.dew_point_c = dp_val
            changed = True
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
        params = inspect.signature(backfill_activities_ambient_weather).parameters
        kwargs = {"default_hour": cfg_snap.preferred_run_hour}
        if "lookback_days" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            kwargs["lookback_days"] = lookback_days
        return backfill_activities_ambient_weather(
            activities,
            cfg_snap.weather_lat,
            cfg_snap.weather_lon,
            **kwargs,
        )
    except Exception:
        return 0
