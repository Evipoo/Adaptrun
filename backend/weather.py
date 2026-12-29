import json
import math
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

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

_IDEAL_TEMP_MIN_C = 6.0
_WBGT_PENALTY_SEGMENTS: Tuple[Tuple[float, float, float], ...] = (
    (15.0, 18.3, 2.4),
    (18.3, 22.3, 3.5),
    (22.3, 25.5, 5.0),
    (25.5, math.inf, 5.8),
)
_SUN_LABEL_RULES: Tuple[Tuple[str, Callable[[float, float], bool]], ...] = (
    ("INTENSE", lambda rad, uv: rad >= 750.0 or uv >= 8.0),
    ("HIGH", lambda rad, uv: rad >= 450.0 or uv >= 5.0),
    ("MODERATE", lambda rad, _uv: rad >= 180.0),
    ("LOW", lambda rad, _uv: rad > 15.0),
)
_PENALTY_CAPS: Dict[str, int] = {
    "wbgt": 55,
    "sun": 15,
    "wind": 32,
    "rain": 45,
}
_EXTREME_FLAG_ORDER: Tuple[str, ...] = (
    "STORM",
    "EXTREME RAIN",
    "EXTREME WIND",
    "EXTREME HEAT",
    "EXTREME COLD",
)
_GRADE_TIERS: Tuple[Tuple[int, str], ...] = (
    (80, "GREAT"),
    (62, "GOOD"),
    (42, "TOUGH"),
    (0, "EXTREME"),
)
_EXTREME_WIND_KPH = 38.0
_EXTREME_GUST_KPH = 55.0
_EXTREME_HEAT_WBGT_C = 27.5
_EXTREME_COLD_TEMP_C = -10.0


def _opt_float(value) -> Optional[float]:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _num_or_zero(value) -> float:
    parsed = _opt_float(value)
    return parsed if parsed is not None else 0.0


def _int_or_zero(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def grade_weather_slot(slot: dict) -> dict:
    """
    Pure, deterministic runability grade for a normalized weather slot.
    Deducts additive penalties for WBGT/cold, sun exposure, wind, and rain from 100,
    caps score on single/multi extreme hazards, and returns factor subscores plus summary.
    Subscores normalize each factor penalty against its cap (0 penalty -> 100, cap -> 0).
    """
    temp_c = _num_or_zero(slot.get("temp_c"))
    wbgt_c = _num_or_zero(slot.get("wbgt_c"))
    rad_wm2 = max(0.0, _num_or_zero(slot.get("shortwave_radiation_wm2")))
    uv_val = max(0.0, _num_or_zero(slot.get("uv_index")))
    w_kph = max(0.0, _num_or_zero(slot.get("wind_kph")))
    wg_kph = max(0.0, _num_or_zero(slot.get("wind_gust_kph")))
    p_mm = max(0.0, _num_or_zero(slot.get("precip_mm")))
    p_prob = max(0.0, min(100.0, _num_or_zero(slot.get("precip_prob"))))
    wmo = _int_or_zero(slot.get("weather_code"))

    if wbgt_c > 15.0:
        raw_wbgt = sum(
            max(0.0, min(wbgt_c, hi) - lo) * slope
            for lo, hi, slope in _WBGT_PENALTY_SEGMENTS
        )
        pen_wbgt = min(_PENALTY_CAPS["wbgt"], int(round(raw_wbgt)))
    elif temp_c < _IDEAL_TEMP_MIN_C:
        pen_wbgt = min(22, int(round((_IDEAL_TEMP_MIN_C - temp_c) * 1.8)))
    else:
        pen_wbgt = 0

    if rad_wm2 >= 250.0 or uv_val >= 4.0:
        raw_sun = max(0.0, (rad_wm2 - 220.0) / 55.0) + max(0.0, (uv_val - 4.0) * 0.9)
        pen_sun = min(_PENALTY_CAPS["sun"], int(round(raw_sun)))
    else:
        pen_sun = 0

    sun_label = next(
        (label for label, matches in _SUN_LABEL_RULES if matches(rad_wm2, uv_val)),
        "DARK",
    )

    eff_wind = max(w_kph, wg_kph * 0.68)
    pen_wind = (
        min(_PENALTY_CAPS["wind"], int(round((eff_wind - 14.0) * 0.95)))
        if eff_wind > 14.0
        else 0
    )
    is_extreme_wind = (w_kph >= _EXTREME_WIND_KPH) or (wg_kph >= _EXTREME_GUST_KPH)

    # Reuse the single rain/storm threshold definition from evaluate_condition_advisory.
    adv = evaluate_condition_advisory(
        precip_mm=p_mm,
        precip_prob=p_prob,
        wind_kph=w_kph,
        wind_gust_kph=wg_kph,
        weather_code=wmo,
    )
    is_rainy = adv["is_rainy"]
    is_extreme_rain = adv["is_heavy_rain_or_storm"]

    if is_extreme_rain:
        pen_rain = min(
            _PENALTY_CAPS["rain"],
            int(round(28.0 + p_mm * 3.0 + (8.0 if wmo >= 95 else 0.0))),
        )
    elif is_rainy:
        pen_rain = min(
            22,
            int(round(7.0 + p_mm * 7.5 + max(0.0, p_prob - 50.0) * 0.12)),
        )
    elif p_prob >= 35.0 or p_mm >= 0.2:
        pen_rain = int(round(2.0 + p_mm * 5.0 + max(0.0, p_prob - 30.0) * 0.08))
    else:
        pen_rain = 0

    is_extreme_heat = wbgt_c >= _EXTREME_HEAT_WBGT_C
    is_extreme_cold = temp_c <= _EXTREME_COLD_TEMP_C

    extreme_flags: List[str] = []
    if is_extreme_rain:
        extreme_flags.append("STORM" if wmo >= 95 else "EXTREME RAIN")
    if is_extreme_wind:
        extreme_flags.append("EXTREME WIND")
    if is_extreme_heat:
        extreme_flags.append("EXTREME HEAT")
    if is_extreme_cold:
        extreme_flags.append("EXTREME COLD")

    score = max(5, min(100, 100 - pen_wbgt - pen_sun - pen_wind - pen_rain))
    if len(extreme_flags) >= 2:
        score = min(score, 26)
    elif len(extreme_flags) == 1:
        score = min(score, 41)

    tier = next(name for floor, name in _GRADE_TIERS if score >= floor)

    penalties = {
        "wbgt": pen_wbgt,
        "sun": pen_sun,
        "wind": pen_wind,
        "rain": pen_rain,
    }
    subscores = {
        key: max(0, min(100, int(round(100.0 * (1.0 - penalties[key] / cap)))))
        for key, cap in _PENALTY_CAPS.items()
    }

    summary_parts: List[str] = []
    if is_extreme_rain and wmo >= 95:
        summary_parts.append("Thunderstorm")
    elif is_extreme_rain:
        summary_parts.append("Heavy downpour")
    elif is_rainy:
        summary_parts.append("Rain")
    elif pen_rain > 0:
        summary_parts.append("Light drizzle risk")

    if is_extreme_wind:
        summary_parts.append(
            "Extreme gusts"
            if wg_kph >= _EXTREME_GUST_KPH and w_kph < _EXTREME_WIND_KPH
            else "Extreme wind"
        )
    elif adv["is_strong_wind"]:
        summary_parts.append("Strong wind")
    elif pen_wind >= 6:
        summary_parts.append("Breezy")

    if is_extreme_heat:
        summary_parts.append("Extreme heat")
    elif wbgt_c >= 22.3:
        summary_parts.append("Hot")
    elif wbgt_c >= 18.3:
        summary_parts.append("Warm")
    elif wbgt_c > 15.0:
        summary_parts.append("Mild warmth")
    elif is_extreme_cold:
        summary_parts.append("Extreme cold")
    elif temp_c < _IDEAL_TEMP_MIN_C:
        summary_parts.append("Cold")
    else:
        summary_parts.append("Cool")

    if sun_label == "INTENSE":
        summary_parts.append("Intense sun")
    elif sun_label == "HIGH":
        summary_parts.append("Strong sun")

    return {
        "score": score,
        "tier": tier,
        "penalties": penalties,
        "subscores": subscores,
        "sun_label": sun_label,
        "is_extreme_wind": is_extreme_wind,
        "is_extreme_rain": is_extreme_rain,
        "is_extreme_heat": is_extreme_heat,
        "is_extreme_cold": is_extreme_cold,
        "is_extreme": bool(extreme_flags),
        "extreme_flags": extreme_flags,
        "summary_text": " · ".join(summary_parts),
    }


def _end_hour_disp(end_hour: int) -> str:
    return "24:00" if end_hour >= 23 else f"{end_hour + 1:02d}:00"


def _span_fmt(start_hour: int, end_hour: int) -> str:
    return f"{start_hour:02d}:00–{_end_hour_disp(end_hour)}"


def _group_contiguous_slots(
    slots: List[dict],
    predicate: Callable[[dict], bool],
) -> List[List[dict]]:
    groups: List[List[dict]] = []
    for slot in slots:
        if not predicate(slot):
            continue
        hr = int(slot.get("hour", 0))
        if groups and hr == int(groups[-1][-1].get("hour", 0)) + 1:
            groups[-1].append(slot)
        else:
            groups.append([slot])
    return groups


def _enrich_graded_slot(slot: dict) -> dict:
    grade = grade_weather_slot(slot)
    uv_parsed = _opt_float(slot.get("uv_index"))
    uv_val = round(max(0.0, uv_parsed), 1) if uv_parsed is not None else None
    hr = max(0, min(23, _int_or_zero(slot.get("hour"))))
    enriched = {
        **slot,
        "hour": hr,
        "hour_fmt": slot.get("hour_fmt") or f"{hr:02d}:00",
        "uv_index": uv_val,
        "grade": grade,
        "score": grade["score"],
        "tier": grade["tier"],
        "is_extreme_wind": grade["is_extreme_wind"],
        "is_extreme_rain": grade["is_extreme_rain"],
        "is_extreme": grade["is_extreme"],
        "extreme_flags": list(grade["extreme_flags"]),
        "sun_label": grade["sun_label"],
    }
    if "is_rainy" not in enriched:
        adv = evaluate_condition_advisory(
            precip_mm=slot.get("precip_mm", 0.0),
            precip_prob=slot.get("precip_prob", 0.0),
            wind_kph=slot.get("wind_kph", 0.0),
            wind_gust_kph=slot.get("wind_gust_kph", 0.0),
            weather_code=slot.get("weather_code", 0),
        )
        enriched["is_rainy"] = adv["is_rainy"]
        enriched["is_heavy_rain_or_storm"] = adv["is_heavy_rain_or_storm"]
    return enriched


def _build_rain_now_note(
    current: dict,
    now_hour: int,
    rain_periods: List[dict],
) -> str:
    active = next(
        (p for p in rain_periods if p["start_hour"] <= now_hour <= p["end_hour"]),
        None,
    )
    if active is not None:
        end_disp = _end_hour_disp(active["end_hour"])
        if active["is_extreme"] or current.get("is_extreme_rain"):
            return f"Heavy rain / storm now until ~{end_disp}"
        cur_mm = round(max(0.0, _num_or_zero(current.get("precip_mm")) or active["peak_mm"]), 1)
        return f"Raining now ({cur_mm:.1f} mm/h) until ~{end_disp}"

    if current.get("is_rainy") or current.get("is_extreme_rain"):
        if current.get("is_extreme_rain"):
            return "Heavy rain / storm right now"
        cur_mm = round(max(0.0, _num_or_zero(current.get("precip_mm"))), 1)
        return f"Raining now ({cur_mm:.1f} mm/h)"

    upcoming = next((p for p in rain_periods if p["start_hour"] > now_hour), None)
    if upcoming is not None:
        delta_h = upcoming["start_hour"] - now_hour
        if upcoming["severity"] == "STORM":
            label = "Storm"
        elif upcoming["severity"] == "EXTREME":
            label = "Heavy rain"
        else:
            label = "Rain"
        return f"{label} starts at {upcoming['start_hour']:02d}:00 (in ~{delta_h}h)"

    return "Dry for the rest of today"


def build_day_weather_curve(
    slots_24h: List[dict],
    current_slot: Optional[dict] = None,
    now_hour: Optional[int] = None,
    now_time_fmt: Optional[str] = None,
    sunrise_hour: Optional[int] = None,
    sunset_hour: Optional[int] = None,
    date_str: Optional[str] = None,
) -> dict:
    """
    Aggregates a sorted 24-hour slot series into a runability curve with per-slot grades,
    contiguous rain and extreme hazard periods, AM/PM/overall best picks, and a live snapshot.
    """
    slots = sorted(
        (_enrich_graded_slot(s) for s in (slots_24h or [])),
        key=lambda x: x["hour"],
    )

    rain_periods: List[dict] = []
    for run in _group_contiguous_slots(slots, lambda s: bool(s.get("is_rainy"))):
        has_storm = any(
            s["is_extreme_rain"] and _int_or_zero(s.get("weather_code")) >= 95
            for s in run
        )
        has_extreme = any(s["is_extreme_rain"] for s in run)
        severity = "STORM" if has_storm else ("EXTREME" if has_extreme else "RAIN")
        start_hr = run[0]["hour"]
        end_hr = run[-1]["hour"]
        rain_periods.append({
            "start_hour": start_hr,
            "end_hour": end_hr,
            "span_fmt": _span_fmt(start_hr, end_hr),
            "peak_mm": round(max(_num_or_zero(s.get("precip_mm")) for s in run), 1),
            "max_prob": int(round(max(_num_or_zero(s.get("precip_prob")) for s in run))),
            "is_extreme": severity != "RAIN",
            "severity": severity,
        })

    extreme_periods: List[dict] = []
    for run in _group_contiguous_slots(slots, lambda s: bool(s.get("is_extreme"))):
        present_flags = {flag for s in run for flag in s["extreme_flags"]}
        ordered_flags = [flag for flag in _EXTREME_FLAG_ORDER if flag in present_flags]
        start_hr = run[0]["hour"]
        end_hr = run[-1]["hour"]
        extreme_periods.append({
            "start_hour": start_hr,
            "end_hour": end_hr,
            "span_fmt": _span_fmt(start_hr, end_hr),
            "flags": ordered_flags,
            "min_score": min(s["score"] for s in run),
        })

    def _best_key(s: dict) -> Tuple[int, float, float, int]:
        return (
            -s["score"],
            _num_or_zero(s.get("pace_penalty_pct")),
            _num_or_zero(s.get("wbgt_c")),
            s["hour"],
        )

    runnable_slots = [s for s in slots if 5 <= s["hour"] <= 21]
    am_slots = [s for s in slots if 5 <= s["hour"] <= 10]
    pm_slots = [s for s in slots if 16 <= s["hour"] <= 21]

    best_slot = min(runnable_slots or slots, key=_best_key) if slots else {}
    best_am = min(am_slots, key=_best_key) if am_slots else best_slot
    best_pm = min(pm_slots, key=_best_key) if pm_slots else best_slot
    worst_slot = (
        min(
            slots,
            key=lambda s: (
                s["score"],
                -_num_or_zero(s.get("wbgt_c")),
                -_num_or_zero(s.get("precip_mm")),
                s["hour"],
            ),
        )
        if slots
        else {}
    )

    if current_slot is not None:
        cur_enriched = _enrich_graded_slot(current_slot)
        resolved_now_hr = (
            max(0, min(23, _int_or_zero(now_hour)))
            if now_hour is not None
            else cur_enriched["hour"]
        )
        resolved_now_fmt = (
            now_time_fmt
            or cur_enriched.get("time_fmt")
            or f"{resolved_now_hr:02d}:00"
        )
        cur_enriched["hour"] = resolved_now_hr
        cur_enriched["time_fmt"] = resolved_now_fmt
    else:
        resolved_now_hr = (
            max(0, min(23, _int_or_zero(now_hour)))
            if now_hour is not None
            else best_slot.get("hour", 0)
        )
        resolved_now_fmt = now_time_fmt or f"{resolved_now_hr:02d}:00"
        matched = next((s for s in slots if s["hour"] == resolved_now_hr), best_slot)
        cur_enriched = {**matched, "time_fmt": resolved_now_fmt} if matched else {"hour": resolved_now_hr, "time_fmt": resolved_now_fmt}

    lit_hours = [s["hour"] for s in slots if _num_or_zero(s.get("shortwave_radiation_wm2")) > 10.0]
    resolved_sunrise = (
        max(0, min(23, _int_or_zero(sunrise_hour)))
        if sunrise_hour is not None
        else (lit_hours[0] if lit_hours else 6)
    )
    resolved_sunset = (
        max(0, min(23, _int_or_zero(sunset_hour)))
        if sunset_hour is not None
        else (lit_hours[-1] if lit_hours else 19)
    )

    rain_now_note = _build_rain_now_note(cur_enriched, resolved_now_hr, rain_periods)

    return {
        "date": date_str or date.today().isoformat(),
        "now_hour": resolved_now_hr,
        "now_time_fmt": resolved_now_fmt,
        "sunrise_hour": resolved_sunrise,
        "sunset_hour": resolved_sunset,
        "current": cur_enriched,
        "slots": slots,
        "rain_periods": rain_periods,
        "extreme_periods": extreme_periods,
        "rain_now_note": rain_now_note,
        "best_slot": best_slot,
        "best_am": best_am,
        "best_pm": best_pm,
        "worst_slot": worst_slot,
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
                if isinstance(out.get("day_curve"), dict) and isinstance(out["day_curve"].get("slots"), list):
                    dc_orig = out["day_curve"]
                    refreshed_slots = [
                        _refresh_slot_for_config(s, wbgt_thr, ha_pct, max_damp_pct)
                        for s in dc_orig["slots"]
                    ]
                    orig_cur = dc_orig.get("current")
                    refreshed_cur = (
                        _refresh_slot_for_config(orig_cur, wbgt_thr, ha_pct, max_damp_pct)
                        if isinstance(orig_cur, dict) and orig_cur.get("wbgt_c") is not None
                        else None
                    )
                    dc_rebuilt = build_day_weather_curve(
                        refreshed_slots,
                        current_slot=refreshed_cur,
                        now_hour=dc_orig.get("now_hour"),
                        now_time_fmt=dc_orig.get("now_time_fmt"),
                        sunrise_hour=dc_orig.get("sunrise_hour"),
                        sunset_hour=dc_orig.get("sunset_hour"),
                        date_str=dc_orig.get("date"),
                    )
                    out["day_curve"] = dc_rebuilt
                    out["current"] = dc_rebuilt["current"]
                return out

    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat_r}&longitude={lon_r}"
        f"&hourly=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,precipitation_probability,wind_speed_10m,wind_gusts_10m,weather_code,shortwave_radiation,uv_index"
        f"&current=temperature_2m,dew_point_2m,relative_humidity_2m,precipitation,wind_speed_10m,wind_gusts_10m,weather_code,shortwave_radiation,uv_index"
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
        h_uv = hourly.get("uv_index") or []

        def _at(arr, i, default=0.0):
            if i is not None and i < len(arr) and arr[i] is not None:
                return arr[i]
            return default

        def _at_opt_float(arr, i) -> Optional[float]:
            if i is not None and i < len(arr):
                return _opt_float(arr[i])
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

        # Build Full-Day Heat & Condition Window Advisor (05:00-21:00 today, plus preferred_run_hour),
        # 24-hour Runability Curve (00:00-23:00 today), & 7-Day Run-Hour Forecast Strip
        today_day_slots = []
        today_all_slots = []
        today_pprob_by_hour: Dict[int, float] = {}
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
            slot_uv = _at_opt_float(h_uv, idx)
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
            if d_part == today_prefix and 0 <= hr_int <= 23:
                today_pprob_by_hour[hr_int] = adv["precip_prob"]
                base_slot = {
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
                }
                today_all_slots.append({**base_slot, "uv_index": round(max(0.0, slot_uv), 1) if slot_uv is not None else None})
                if (5 <= hr_int <= 21) or hr_int == run_hr:
                    today_day_slots.append(base_slot)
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

        cur = payload.get("current") or {}
        cur_now_hour: Optional[int] = None
        cur_now_time_fmt: Optional[str] = None
        if len(cur_time_raw) >= 13:
            try:
                parsed_hr = int(cur_time_raw[11:13])
                if 0 <= parsed_hr <= 23:
                    cur_now_hour = parsed_hr
            except ValueError:
                cur_now_hour = None
        if len(cur_time_raw) >= 16 and cur_time_raw[13] == ":":
            cur_now_time_fmt = cur_time_raw[11:16]
        elif cur_now_hour is not None:
            cur_now_time_fmt = f"{cur_now_hour:02d}:00"

        current_slot: Optional[dict] = None
        if cur.get("temperature_2m") is not None and cur.get("dew_point_2m") is not None:
            cur_temp = float(cur["temperature_2m"])
            cur_dew = float(cur["dew_point_2m"])
            cur_hum = float(cur.get("relative_humidity_2m", 0.0) or 0.0)
            cur_rad = _opt_float(cur.get("shortwave_radiation"))
            cur_uv = _opt_float(cur.get("uv_index"))
            cur_wk = _opt_float(cur.get("wind_speed_10m"))
            cur_wind_ms = round(cur_wk / 3.6, 2) if cur_wk is not None else None
            cur_pprob_raw = _opt_float(cur.get("precipitation_probability"))
            cur_pprob = (
                cur_pprob_raw
                if cur_pprob_raw is not None
                else today_pprob_by_hour.get(cur_now_hour, 0.0) if cur_now_hour is not None else 0.0
            )
            cur_adv = evaluate_condition_advisory(
                precip_mm=cur.get("precipitation", 0.0),
                precip_prob=cur_pprob,
                wind_kph=cur.get("wind_speed_10m", 0.0),
                wind_gust_kph=cur.get("wind_gusts_10m", 0.0),
                weather_code=cur.get("weather_code", 0),
            )
            cur_adj = compute_heat_adjustment(
                cur_temp,
                cur_dew,
                hr_fallback_threshold_c=hr_thr_r,
                heat_acclimation_pct=ha_pct,
                max_dampening_pct=max_damp_pct,
                hr_fallback_wbgt_c=wbgt_thr,
                shortwave_radiation_wm2=cur_rad,
                wind_speed_ms=cur_wind_ms,
            )
            cur_hr_resolved = cur_now_hour if cur_now_hour is not None else run_hr
            current_slot = {
                "hour": cur_hr_resolved,
                "hour_fmt": f"{cur_hr_resolved:02d}:00",
                "time_fmt": cur_now_time_fmt or f"{cur_hr_resolved:02d}:00",
                "temp_c": cur_adj["temp_c"],
                "dew_point_c": cur_adj["dew_point_c"],
                "humidity_pct": round(cur_hum, 1),
                "heat_sum_c": cur_adj["heat_sum_c"],
                "wbgt_c": cur_adj["wbgt_c"],
                "wbgt_band": cur_adj["wbgt_band"],
                "wbgt_variant": cur_adj["wbgt_variant"],
                "shortwave_radiation_wm2": cur_adj["shortwave_radiation_wm2"],
                "uv_index": round(max(0.0, cur_uv), 1) if cur_uv is not None else None,
                "wind_speed_ms": cur_adj["wind_speed_ms"],
                "raw_pace_penalty_pct": cur_adj["raw_pace_penalty_pct"],
                "pace_penalty_pct": cur_adj["pace_penalty_pct"],
                "acclimation_dampening_pct": cur_adj["acclimation_dampening_pct"],
                "force_hr_fallback": cur_adj["force_hr_fallback"],
                "level": cur_adj["level"],
                "precip_mm": cur_adv["precip_mm"],
                "precip_prob": cur_adv["precip_prob"],
                "wind_kph": cur_adv["wind_kph"],
                "wind_gust_kph": cur_adv["wind_gust_kph"],
                "weather_code": cur_adv["weather_code"],
                "is_rainy": cur_adv["is_rainy"],
                "is_heavy_rain_or_storm": cur_adv["is_heavy_rain_or_storm"],
                "is_strong_wind": cur_adv["is_strong_wind"],
                "condition_advisory": cur_adv,
            }

            if temp_val is None or dew_val is None:
                temp_val = cur_temp
                dew_val = cur_dew
                hum_val = cur_hum
                rad_pref = cur_rad
                wind_ms_pref = cur_wind_ms
                pref_adv = cur_adv
                used_source = "open-meteo-current"

        day_curve = None
        if today_all_slots or current_slot is not None:
            day_curve = build_day_weather_curve(
                today_all_slots,
                current_slot=current_slot,
                now_hour=cur_now_hour if cur_now_hour is not None else run_hr,
                now_time_fmt=cur_now_time_fmt,
                date_str=today_prefix,
            )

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
        if day_curve is not None:
            result["day_curve"] = day_curve
            result["current"] = day_curve["current"]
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
