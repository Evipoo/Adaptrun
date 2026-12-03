import json
import threading
import time
import urllib.request
from datetime import date, datetime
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
      - Rainy: precipitation >= 0.5 mm/h OR probability >= 60%
      - Heavy Rain / Storm: precipitation >= 2.5 mm/h OR (probability >= 80% and >= 1.0 mm/h) OR WMO thunderstorm >= 95
      - Strong Wind: sustained wind >= 28 km/h OR gusts >= 40 km/h (triggers HR/effort cue on quality reps)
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


def compute_heat_adjustment(
    temp_c: float,
    dew_point_c: float,
    hr_fallback_threshold_c: float = 45.0,
    heat_acclimation_pct: float = 0.0,
) -> dict:
    """
    Evidence-based heat & humidity adjustment for endurance running (metric °C),
    calibrated to the Mark Hadley / Maximum Performance Running Temp+Dew table
    (converted accurately via T_C + DP_C = (Sum_F - 64) / 1.8 for warm-climate runners):
      <= 32°C (<= 122°F sum): 0.0% pace slowdown (COOL)
      32-39°C (122-134°F)   : linear 0.0% -> 1.5% (WARM)
      39-47°C (134-149°F)   : linear 1.5% -> 4.0% (HOT)
      > 47°C  (> 149°F)     : 4.0% + 0.5% per °C above 47°C, capped at 9.0% (EXTREME)
    Heat Acclimation (0-100%) dampens pace_penalty_pct up to 45% (linear) while leaving
    force_hr_fallback threshold untouched.
    """
    t = float(temp_c)
    dp = float(dew_point_c)
    heat_sum = round(t + dp, 1)

    if heat_sum <= 32.0:
        raw_penalty_pct = 0.0
        level = "COOL"
    elif heat_sum <= 39.0:
        raw_penalty_pct = ((heat_sum - 32.0) / 7.0) * 1.5
        level = "WARM"
    elif heat_sum <= 47.0:
        raw_penalty_pct = 1.5 + ((heat_sum - 39.0) / 8.0) * 2.5
        level = "HOT"
    else:
        raw_penalty_pct = min(9.0, 4.0 + (heat_sum - 47.0) * 0.5)
        level = "EXTREME"

    ha_clamped = max(0.0, min(100.0, float(heat_acclimation_pct or 0.0)))
    dampening_ratio = 0.45 * (ha_clamped / 100.0)
    eff_penalty_pct = raw_penalty_pct * (1.0 - dampening_ratio)

    force_hr = heat_sum > float(hr_fallback_threshold_c)
    return {
        "temp_c": round(t, 1),
        "dew_point_c": round(dp, 1),
        "heat_sum_c": heat_sum,
        "raw_pace_penalty_pct": round(raw_penalty_pct, 2),
        "acclimation_pct": round(ha_clamped, 1),
        "acclimation_dampening_pct": round(dampening_ratio * 100.0, 1),
        "pace_penalty_pct": round(eff_penalty_pct, 2),
        "force_hr_fallback": force_hr,
        "threshold_c": round(float(hr_fallback_threshold_c), 1),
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
                if isinstance(out.get("forecast_5d"), list):
                    out["forecast_5d"] = [
                        {**d, "force_hr_fallback": float(d.get("heat_sum_c", 0.0)) > hr_thr_r}
                        for d in out["forecast_5d"]
                    ]
                return out

    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat_r}&longitude={lon_r}"
        f"&hourly=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,precipitation_probability,wind_speed_10m,wind_gusts_10m,weather_code"
        f"&current=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,wind_speed_10m,wind_gusts_10m,weather_code"
        f"&forecast_days=5&timezone=auto"
    )
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "AdaptRun/5.10.0"})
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
            adj = compute_heat_adjustment(float(tv), float(dv), hr_fallback_threshold_c=hr_thr_r)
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
                dry_safe = [s for s in pool if not s.get("is_rainy") and s.get("level") != "EXTREME"]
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

        forecast_5d = [daily_run_hour[k] for k in sorted(daily_run_hour.keys())[:5]]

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
        }
        with _WEATHER_LOCK:
            _WEATHER_CACHE[key] = (now, result, True)
        return dict(result)
    except Exception:
        with _WEATHER_LOCK:
            _WEATHER_CACHE[key] = (now, None, False)
        return None
