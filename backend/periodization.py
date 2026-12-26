"""Race and volume helpers shared by the plan: course profile, volume anchors,
race pacing and the race-day projection. The plan itself is built in `season.py` and `daily_plan.py`.
"""

import math
import statistics
from datetime import date, timedelta
from typing import Dict, List, Optional
from .config import EngineConfig, normalize_day_constraints
from .models import RaceGoal

# Emig & Peltonen (2020) endurance-decay calibration scalars (formerly busso_emig_priors.json).
_EMIG_GAMMA_L_MEDIAN = 0.07513
_EMIG_GAMMA_L_MIN = 0.04
_EMIG_GAMMA_L_MAX = 0.16
_EMIG_REF_WEEKLY_KM = 15.0
_EMIG_VOL_SLOPE_PER_10KM = -0.0015
_EMIG_PAHR_PENALTY_PER_PCT = 0.0022


def compute_emig_endurance_factor(
    weekly_km: float,
    median_pahr_90d: Optional[float] = None,
    ctl: Optional[float] = None,
    taper_tsb: Optional[float] = None,
) -> dict:
    """Compute Emig & Peltonen (2020) endurance factor E_l = exp(0.1 / gamma_l).

    Higher sustained weekly volume and lower Pa:Hr cardiac drift reduce decay gamma_l
    and monotonically increase endurance factor E_l.
    """
    km = max(0.0, float(weekly_km or 0.0))
    gamma = _EMIG_GAMMA_L_MEDIAN + _EMIG_VOL_SLOPE_PER_10KM * ((km - _EMIG_REF_WEEKLY_KM) / 10.0)

    if median_pahr_90d is not None and math.isfinite(float(median_pahr_90d)):
        # Pa:Hr <= 5% neutral/mild bonus; > 5% raises decay gamma_l (lowers E_l)
        gamma += _EMIG_PAHR_PENALTY_PER_PCT * (float(median_pahr_90d) - 5.0)

    if ctl is not None and math.isfinite(float(ctl)):
        # Gentle aerobic-depth refinement centered around CTL 45
        gamma += -0.00012 * (float(ctl) - 45.0)

    if taper_tsb is not None and math.isfinite(float(taper_tsb)):
        # Optimal taper freshness (+10..+25) yields minor endurance readiness polish
        if 10.0 <= float(taper_tsb) <= 25.0:
            gamma -= 0.0020
        elif float(taper_tsb) < 0.0:
            gamma += min(0.0060, abs(float(taper_tsb)) * 0.00025)

    gamma_c = max(_EMIG_GAMMA_L_MIN, min(_EMIG_GAMMA_L_MAX, gamma))
    e_l = math.exp(0.1 / gamma_c)
    return {
        "gamma_l": round(gamma_c, 5),
        "emig_endurance_el": round(e_l, 3),
    }


def get_primary_upcoming_race(races: List[RaceGoal], today: Optional[date] = None) -> Optional[RaceGoal]:
    ref_day = today or date.today()
    future = sorted([r for r in races if r.race_date >= ref_day], key=lambda r: r.race_date)
    for prio in ("A", "B", "C"):
        matches = [r for r in future if r.priority.upper() == prio]
        if matches:
            return matches[0]
    return None

def compute_weekly_time_budget_km(
    engine_cfg: EngineConfig,
    zones_info: Optional[dict],
    heat_pace_penalty_pct: float = 0.0,
) -> Optional[float]:
    """Computes weekly distance budget ceiling (km) from configured runnable day duration caps
    and optional standalone weekly time-on-feet ceiling (`max_weekly_run_hours`)."""
    constraints = normalize_day_constraints(engine_cfg.day_constraints)
    total_min = sum(
        int(dc.get("max_duration_min", 0) or 0)
        for dc in constraints.values()
        if dc.get("role") != "UNAVAILABLE"
    )
    if total_min <= 0:
        return None
    effective_min = float(total_min)
    max_hrs = getattr(engine_cfg, "max_weekly_run_hours", None)
    if max_hrs is not None and float(max_hrs) > 0.0:
        effective_min = min(effective_min, float(max_hrs) * 60.0)
    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    z2_s = (
        (float(z_map["Z2"]["pace_fast_sec"]) + float(z_map["Z2"]["pace_slow_sec"])) / 2.0
        if "Z2" in z_map
        else 330.0
    )
    heat_pen = max(0.0, min(25.0, float(heat_pace_penalty_pct or 0.0)))
    effective_z2_s = max(180.0, z2_s) * (1.0 + heat_pen / 100.0)
    # Allow 10% headroom above pure Z2 pace since tempo/threshold/race-pace sessions run faster than Z2
    return round(((effective_min * 60.0) / effective_z2_s) * 1.10, 1)

def _fmt_duration(sec: float) -> str:
    s_int = max(1, int(round(sec)))
    h = s_int // 3600
    m = (s_int % 3600) // 60
    s = s_int % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"

def compute_durability_profile(daily_metrics: Optional[List[dict]]) -> dict:
    """
    Extracts 90-day median valid steady-state Pa:Hr decoupling (%) and 28-day weekly running volume (km/wk)
    to individualize Half Marathon and Marathon fatigue exponents.
    """
    if not daily_metrics:
        return {"median_pahr_90d": None, "weekly_km_28d": None}
    valid_pahr = [
        float(m["pa_hr_valid_pct"])
        for m in daily_metrics[-90:]
        if m.get("pa_hr_valid_pct") is not None
    ]
    med_pahr = round(statistics.median(valid_pahr), 2) if valid_pahr else None
    recent_28 = daily_metrics[-28:]
    span_wks = max(1.0, len(recent_28) / 7.0)
    wk_km_28d = round(sum(float(m.get("run_km", 0.0) or 0.0) for m in recent_28) / span_wks, 1)
    return {
        "median_pahr_90d": med_pahr,
        "weekly_km_28d": wk_km_28d if wk_km_28d > 0 else None,
    }


RACE_LABELS = {"A": "A-Race", "B": "B-Race", "C": "Casual"}
FORECAST_DAYS = 7


def predict_race_times(
    cs_pace_sec_km: float,
    d_prime_m: float = 180.0,
    ctl: float = 50.0,
    median_pahr_90d: Optional[float] = None,
    weekly_km_28d: Optional[float] = None,
    upcoming_a_race: Optional[RaceGoal] = None,
    gpx_course: Optional[dict] = None,
) -> List[dict]:
    """
    Course- & Volume-Adjusted Race-Time Predictor (v6.0):
    - 5 km & 10 km: 2-parameter hyperbolic CS/D' model: t(D) = (D - D') / CS.
    - Half Marathon (21.1 km): standard Riegel 1.06 scaling from 10 km.
    - Marathon (42.2 km): Vickers & Vertosick (2016, 10.1186/s13102-016-0052-y, Additional File 1)
      1-race + weekly mileage velocity equation.
    - Upcoming race (any priority or distance): uses Minetti et al. (2002) integrated GPX equivalent distance when a GPX course
      is supplied, or Scarf (2007) 0.8 km/100m equivalence otherwise, plus coaching heuristics for
      asymmetric road descents, trail penalty, and ultra exponent scaling.
    """
    cs_s = max(180.0, min(480.0, float(cs_pace_sec_km or 255.0)))
    cs_ms = 1000.0 / cs_s
    d_prime = max(30.0, min(500.0, float(d_prime_m or 180.0)))

    # 2-parameter hyperbolic anchor for <= 10 km: t(D) = (D - D') / CS
    def _hyperbolic_pace_s(dist_km_val: float) -> float:
        d_m = max(1000.0, float(dist_km_val) * 1000.0)
        t_hyp = max(1.0, (d_m - d_prime) / cs_ms)
        pace_out = t_hyp / (d_m / 1000.0)
        if dist_km_val <= 5.5:
            pace_out = min(pace_out, cs_s * 0.992)
        return pace_out

    t_5k = _hyperbolic_pace_s(5.0) * 5.0
    t_10k = _hyperbolic_pace_s(10.0) * 10.0
    t_hm = t_10k * ((21.0975 / 10.0) ** 1.06)

    # Vickers & Vertosick (2016, Additional File 1) 1-race + weekly mileage marathon velocity equation
    t_riegel_m = t_10k * ((42.195 / 10.0) ** 1.07)
    v_riegel_m = 42195.0 / t_riegel_m
    weekly_miles = (float(weekly_km_28d) / 1.609344) if (weekly_km_28d is not None and float(weekly_km_28d) > 0) else 30.0
    v_vv = max(1.0, 0.16018617 + 0.83076202 * v_riegel_m + 0.06423826 * (weekly_miles / 10.0))
    t_vv_m = 42195.0 / v_vv
    k_vv = max(1.04, min(1.22, math.log(t_vv_m / t_10k) / math.log(42.195 / 10.0)))

    std_specs = [
        ("5 km", 5.0, t_5k, 0.0, 0.0),
        ("10 km", 10.0, t_10k, 0.0, 0.0),
        ("21.1 km (Half)", 21.0975, t_hm, 0.0, 0.0),
        ("42.2 km (Marathon)", 42.195, t_vv_m, round(k_vv - 1.06, 4), 0.0),
    ]

    preds = []
    prev_pace = 0.0
    for label, dist_km, total_sec, dur_exp, elev_m in std_specs:
        pace_s = total_sec / dist_km
        if prev_pace > 0 and pace_s <= prev_pace:
            pace_s = prev_pace + 0.5
            total_sec = pace_s * dist_km
        prev_pace = pace_s
        preds.append({
            "event": label,
            "distance_km": round(dist_km, 2),
            "elevation_gain_m": round(elev_m, 0),
            "total_sec": total_sec,
            "predicted_time": _fmt_duration(total_sec),
            "predicted_pace": f"{_fmt_duration(pace_s)}/km",
            "pace_sec_km": round(pace_s, 1),
            "durability_adj_exp": dur_exp,
            "is_target_race": False,
        })

    if upcoming_a_race is not None and float(upcoming_a_race.distance_km) > 0:
        d_km = float(upcoming_a_race.distance_km)
        elev_m = max(0.0, float(getattr(upcoming_a_race, "elevation_gain_m", 0.0) or 0.0))
        raw_loss = getattr(upcoming_a_race, "elevation_loss_m", None)
        loss_m = max(0.0, float(raw_loss)) if raw_loss is not None else elev_m
        terrain = str(getattr(upcoming_a_race, "terrain", "ROAD") or "ROAD").upper()
        course_prof = classify_course_profile(d_km, elev_m, loss_m, terrain)
        use_gpx_minetti = False
        if gpx_course is not None:
            from .gpx_pacing import compute_gpx_course_difficulty
            gpx_diff = compute_gpx_course_difficulty(gpx_course)
            if gpx_diff.get("minetti_equiv_km", 0.0) > 0:
                use_gpx_minetti = True
                gpx_dist = float(gpx_course.get("distance_km") or d_km)
                minetti_scaled = float(gpx_diff["minetti_equiv_km"]) * (d_km / max(0.5, gpx_dist))
                # Unvalidated coaching heuristic: eccentric quad-fade penalty (0.35 km/100m > 600m loss) for long road descents
                eccentric_km = ((loss_m - 600.0) / 100.0) * 0.35 if (terrain == "ROAD" and d_km >= 45.0 and loss_m >= 800.0) else 0.0
                d_eff = max(d_km * 0.96, minetti_scaled + eccentric_km)
        if not use_gpx_minetti:
            if terrain == "ROAD" and (abs(loss_m - elev_m) >= 50.0 or (d_km >= 45.0 and loss_m >= 800.0)):
                # Scarf (2007) 0.8 km/100m uphill equivalence + unvalidated coaching heuristics for
                # net-downhill credit (0.25 km/100m) and eccentric quad-fade penalty (0.35 km/100m > 600m loss)
                net_excess_down = max(0.0, loss_m - elev_m)
                down_credit_km = (net_excess_down / 100.0) * 0.25
                eccentric_km = ((loss_m - 600.0) / 100.0) * 0.35 if (d_km >= 45.0 and loss_m >= 800.0) else 0.0
                d_eff = max(d_km * 0.96, d_km + (elev_m / 100.0) * 0.8 - down_credit_km + eccentric_km)
            else:
                # Scarf (2007) uphill equivalence (0.8 km per 100 m gain)
                d_eff = d_km + (elev_m / 100.0) * 0.8

        # Unvalidated coaching heuristic: flat 1.04x trail surface/technicality multiplier
        terrain_pen = 1.04 if terrain == "TRAIL" else 1.0
        if d_eff <= 10.0:
            total_sec = _hyperbolic_pace_s(d_eff) * d_eff * terrain_pen
        elif d_eff <= 21.0975:
            total_sec = t_10k * ((d_eff / 10.0) ** 1.06) * terrain_pen
        elif d_eff <= 42.195:
            frac = (d_eff - 21.0975) / (42.195 - 21.0975)
            exp_i = 1.06 + frac * (k_vv - 1.06)
            total_sec = t_10k * ((d_eff / 10.0) ** exp_i) * terrain_pen
        else:
            # Unvalidated coaching heuristic: progressive ultra exponent beyond marathon distance
            ultra_exp = max(k_vv, 1.12) + min(0.075, ((d_eff - 42.195) / 50.0) * 0.045)
            total_sec = t_vv_m * ((d_eff / 42.195) ** ultra_exp) * terrain_pen

        actual_pace_s = total_sec / d_km
        vert_lbl = f", +{int(round(elev_m))}m/-{int(round(loss_m))}m" if (abs(loss_m - elev_m) >= 50.0 and (elev_m > 0 or loss_m > 0)) else (f", +{int(round(elev_m))}m" if elev_m > 0 else "")
        preds.append({
            "event": f"{RACE_LABELS.get(upcoming_a_race.priority.upper(), 'Race')}: {upcoming_a_race.name} ({d_km:g} km{vert_lbl})",
            "distance_km": round(d_km, 2),
            "effective_gap_km": round(d_eff, 2),
            "elevation_gain_m": round(elev_m, 0),
            "elevation_loss_m": round(loss_m, 0),
            "course_profile": course_prof,
            "terrain": terrain,
            "total_sec": total_sec,
            "predicted_time": _fmt_duration(total_sec),
            "predicted_pace": f"{_fmt_duration(actual_pace_s)}/km",
            "pace_sec_km": round(actual_pace_s, 1),
            "durability_adj_exp": round(k_vv - 1.06, 4) if d_eff > 25.0 else 0.0,
            "is_target_race": True,
        })

    return preds

def build_race_pacing_plan(
    race: Optional[RaceGoal],
    prediction: Optional[dict],
    zones_info: Optional[dict],
    durability_profile: Optional[dict] = None,
    weather_info: Optional[dict] = None,
    gpx_course: Optional[dict] = None,
    heat_acclimation: Optional[dict] = None,
    today: Optional[date] = None,
) -> Optional[dict]:
    """
    Asymmetric Road-Ultra Race-Day Pacing & Medal-Band Planner (v5.6.0).
    Produces course-profile-specific first/second-half pace & HR ceiling guidance,
    metric climb/descent execution cues, and Marathon/Two Oceans/Comrades medal & seeding bands.
    """
    if race is None or float(race.distance_km or 0.0) < 21.0:
        return None

    d_km = float(race.distance_km)
    elev_gain = max(0.0, float(getattr(race, "elevation_gain_m", 0.0) or 0.0))
    elev_loss = float(race.effective_elevation_loss_m()) if hasattr(race, "effective_elevation_loss_m") else elev_gain
    terrain = str(getattr(race, "terrain", "ROAD") or "ROAD").upper()
    course_profile = classify_course_profile(d_km, elev_gain, elev_loss, terrain)

    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    lthr = int(round(float((zones_info or {}).get("lthr_bpm") or 170)))
    z2_max = int(round(float(z_map["Z2"]["hr_max"]))) if "Z2" in z_map else int(round(lthr * 0.89))
    z3_min = int(round(float(z_map["Z3"]["hr_min"]))) if "Z3" in z_map else (z2_max + 1)
    z3_max = int(round(float(z_map["Z3"]["hr_max"]))) if "Z3" in z_map else int(round(lthr * 0.94))
    z4_min = int(round(float(z_map["Z4"]["hr_min"]))) if "Z4" in z_map else (z3_max + 1)

    cs_s = float((zones_info or {}).get("cs_pace_sec_km") or 255.0)
    if prediction and prediction.get("total_sec"):
        avg_pace_s = float(prediction["total_sec"]) / d_km  # unrounded, so the finish matches the prediction
    elif prediction and prediction.get("pace_sec_km"):
        avg_pace_s = float(prediction["pace_sec_km"])
    else:
        mult = 1.07 if d_km < 30.0 else (1.14 if d_km <= 45.0 else (1.24 if d_km <= 65.0 else 1.34))
        avg_pace_s = cs_s * mult
    total_sec = avg_pace_s * d_km

    # Unvalidated coaching heuristic: base HR ceilings and half-split pace/HR offsets by race distance & profile
    if d_km >= 66.0:
        base_hr = z2_max
    elif d_km >= 48.0:
        base_hr = min(z3_min + 2, z3_max - 2)
    elif d_km >= 35.0:
        base_hr = z3_max
    else:
        base_hr = z4_min

    gain_per_km = round(elev_gain / d_km, 1)
    loss_per_km = round(elev_loss / d_km, 1)
    med_pahr = (durability_profile or {}).get("median_pahr_90d")
    drift_guard = " (tighten early HR cap by 2–3 bpm due to >5% Pa:Hr drift)" if (med_pahr is not None and float(med_pahr) > 5.0) else ""

    if course_profile == "UPHILL":
        h1_pace_s = round(avg_pace_s * 1.022, 1)
        h2_pace_s = round(avg_pace_s * 0.978, 1)
        h1_hr_cap = max(120, base_hr - 2)
        h2_hr_cap = min(lthr, base_hr + 4)
        strategy_label = "Conservative Climb Cap -> Strong Upper-Hills Finish"
        cues = [
            f"First half: hold climbing HR <= {h1_hr_cap} bpm and stay ~2% conservative to protect glycogen for the upper climbs (+{int(round(elev_gain))}m total, {gain_per_km} m/km){drift_guard}.",
            "Power-walk steep grades > 7–8% early rather than redlining HR; shorten stride and maintain quick turnover on sustained 4–6% road climbs.",
            f"Second half: release gradually toward {_fmt_duration(h2_pace_s)}/km once the major ascent passes while keeping HR <= {h2_hr_cap} bpm.",
        ]
    elif course_profile == "DOWNHILL":
        h1_pace_s = round(avg_pace_s * 0.975, 1)
        h2_pace_s = round(avg_pace_s * 1.025, 1)
        h1_hr_cap = max(120, min(z2_max, base_hr - 3))
        h2_hr_cap = min(lthr, base_hr + 3)
        strategy_label = "Quad-Protective Early Cap + Planned Late Eccentric Fade"
        cues = [
            f"First half: do NOT bank reckless time on early descents (-{int(round(elev_loss))}m total, {loss_per_km} m/km); cap early pace near {_fmt_duration(h1_pace_s)}/km and HR <= {h1_hr_cap} bpm{drift_guard}.",
            "On -3% to -6% paved descents, raise cadence (+5–8 spm), lean slightly from the ankles, and avoid heel-striking braking forces that destroy quads.",
            f"Second half: budget a controlled ~5% eccentric fade toward {_fmt_duration(h2_pace_s)}/km (HR <= {h2_hr_cap} bpm) so late downhills stay runnable.",
        ]
    elif course_profile == "UNDULATING":
        h1_pace_s = round(avg_pace_s * 0.995, 1)
        h2_pace_s = round(avg_pace_s * 1.005, 1)
        h1_hr_cap = max(120, base_hr - 1)
        h2_hr_cap = min(lthr, base_hr + 4)
        strategy_label = "Even GAP Effort Across Rollers + Late HR Cap"
        cues = [
            f"Pace by Grade-Adjusted Effort (~{_fmt_duration(avg_pace_s)}/km avg) across +{int(round(elev_gain))}m / -{int(round(elev_loss))}m rather than forcing flat splits on climbs{drift_guard}.",
            f"Keep first-half HR <= {h1_hr_cap} bpm on major mid-course climbs; relax shoulders and spin light feet on descents without overstriding.",
            f"Final third: cap cardiac drift at <= {h2_hr_cap} bpm and hold steady rhythm through the final rollers.",
        ]
    else:  # FLAT
        h1_pace_s = round(avg_pace_s * 1.01, 1)
        h2_pace_s = round(avg_pace_s * 0.99, 1)
        h1_hr_cap = max(120, base_hr - 2)
        h2_hr_cap = min(lthr, base_hr + 3)
        strategy_label = "Controlled Even / Slight Negative Split"
        cues = [
            f"First half: settle ~1% below goal effort ({_fmt_duration(h1_pace_s)}/km, HR <= {h1_hr_cap} bpm) through halfway{drift_guard}.",
            "Keep cadence smooth and avoid surging in the opening 5 km; lock into rhythm on flat stretches.",
            f"Second half: build smoothly toward {_fmt_duration(h2_pace_s)}/km after 65% distance while respecting HR ceiling <= {h2_hr_cap} bpm.",
        ]

    # Unvalidated coaching heuristic: GPX half-by-half climb asymmetry shift (+/-1.5% split adjustment)
    if gpx_course is not None:
        from .gpx_pacing import compute_gpx_course_difficulty
        gpx_diff = compute_gpx_course_difficulty(gpx_course)
        h1_share = float(gpx_diff.get("h1_gain_share", 0.5))
        if h1_share >= 0.65:
            h1_pace_s = round(h1_pace_s * 1.015, 1)
            h2_pace_s = round(h2_pace_s * 0.985, 1)
            cues.append(f"GPX profile note: {int(round(h1_share * 100))}% of climbing is in the first half — expect a slower H1 split and faster H2 return.")
        elif h1_share <= 0.35:
            h1_pace_s = round(h1_pace_s * 0.985, 1)
            h2_pace_s = round(h2_pace_s * 1.015, 1)
            cues.append(f"GPX profile note: {int(round((1.0 - h1_share) * 100))}% of climbing is in the second half — bank patience early and expect slower H2 climbs.")

    # Race-specific medal / seeding band classification
    medal_context = None
    if 80.0 <= d_km <= 95.0:
        bands = [
            ("Silver", 7.5 * 3600),
            ("Bill Rowan", 9.0 * 3600),
            ("Robert Mtshali", 10.0 * 3600),
            ("Bronze", 11.0 * 3600),
            ("Vic Clapham", 12.0 * 3600),
        ]
        proj_band = "Over 12:00 Cut-off"
        next_band = None
        for idx_b, (bname, bsec) in enumerate(bands):
            if total_sec < bsec:
                proj_band = bname
                if idx_b > 0:
                    nb_name, nb_sec = bands[idx_b - 1]
                    next_band = {"name": nb_name, "cutoff": _fmt_duration(nb_sec), "gap_sec": int(round(total_sec - nb_sec))}
                break
        else:
            next_band = {"name": "Vic Clapham", "cutoff": "12:00:00", "gap_sec": int(round(total_sec - 12.0 * 3600))}
        medal_context = {
            "category": "Comrades Medal Band",
            "projected_band": proj_band,
            "seeding_batch": None,
            "next_faster_band": next_band,
            "bands": [{"name": n, "cutoff": _fmt_duration(s)} for n, s in bands],
        }
    elif 50.0 <= d_km <= 60.0:
        bands = [
            ("Silver", 4.0 * 3600),
            ("Sainsbury", 5.0 * 3600),
            ("Bronze", 6.0 * 3600),
            ("Blue", 7.0 * 3600),
        ]
        proj_band = "Over 7:00 Cut-off"
        next_band = None
        for idx_b, (bname, bsec) in enumerate(bands):
            if total_sec < bsec:
                proj_band = bname
                if idx_b > 0:
                    nb_name, nb_sec = bands[idx_b - 1]
                    next_band = {"name": nb_name, "cutoff": _fmt_duration(nb_sec), "gap_sec": int(round(total_sec - nb_sec))}
                break
        else:
            next_band = {"name": "Blue", "cutoff": "7:00:00", "gap_sec": int(round(total_sec - 7.0 * 3600))}
        medal_context = {
            "category": "Two Oceans Medal Band",
            "projected_band": proj_band,
            "seeding_batch": None,
            "next_faster_band": next_band,
            "bands": [{"name": n, "cutoff": _fmt_duration(s)} for n, s in bands],
        }
    elif 40.0 <= d_km <= 45.0:
        time_bands = [
            ("Sub-2:50", 170 * 60),
            ("Sub-3:00", 180 * 60),
            ("Sub-3:20", 200 * 60),
            ("Sub-3:40", 220 * 60),
            ("Sub-4:00", 240 * 60),
            ("Sub-4:20", 260 * 60),
            ("Sub-4:50", 290 * 60),
        ]
        seeding_batches = [
            ("A", 170 * 60),
            ("B", 180 * 60),
            ("C", 200 * 60),
            ("D", 220 * 60),
            ("F", 240 * 60),
            ("G", 260 * 60),
            ("H", 290 * 60),
        ]
        proj_band = "4:50+ Finisher"
        for bname, bsec in time_bands:
            if total_sec < bsec:
                proj_band = bname
                break
        batch = "Unseeded (>4:50)"
        next_band = None
        for idx_s, (bcode, bsec) in enumerate(seeding_batches):
            if total_sec < bsec:
                batch = f"Batch {bcode}"
                if idx_s > 0:
                    nb_code, nb_sec = seeding_batches[idx_s - 1]
                    next_band = {"name": f"Batch {nb_code}", "cutoff": _fmt_duration(nb_sec), "gap_sec": int(round(total_sec - nb_sec))}
                break
        else:
            next_band = {"name": "Batch H", "cutoff": "4:50:00", "gap_sec": int(round(total_sec - 290 * 60))}
        medal_context = {
            "category": "Marathon & Comrades Seeding",
            "projected_band": proj_band,
            "seeding_batch": batch,
            "next_faster_band": next_band,
            "bands": [{"name": f"Batch {c}", "cutoff": _fmt_duration(s)} for c, s in seeding_batches],
        }
    else:
        medal_context = {
            "category": "Distance Target",
            "projected_band": _fmt_duration(total_sec),
            "seeding_batch": None,
            "next_faster_band": None,
            "bands": [],
        }

    # Race-day fueling & hydration calculator (carbs/hr, gels, fluids/hr, sodium/hr, heat-adjusted)
    est_hours = max(0.5, total_sec / 3600.0)
    if d_km >= 50.0 or est_hours >= 4.5:
        carbs_lo, carbs_hi = 70, 90
    elif d_km >= 35.0 or est_hours >= 2.5:
        carbs_lo, carbs_hi = 60, 80
    else:
        carbs_lo, carbs_hi = 45, 60
    mid_carbs = (carbs_lo + carbs_hi) / 2.0
    total_carbs_g = int(round(mid_carbs * est_hours))
    est_gels = max(1, int(round(total_carbs_g / 25.0)))

    # Prefer exact race-day entry from forecast_7d (or legacy forecast_5d) when race falls inside forecast window
    race_iso = race.race_date.isoformat()
    forecast_matched_race_day = False
    w_temp = None
    w_dew = None
    if isinstance(weather_info, dict):
        f_list = weather_info.get("forecast_7d") or weather_info.get("forecast_5d")
        if isinstance(f_list, list):
            for fday in f_list:
                if isinstance(fday, dict) and str(fday.get("date") or "")[:10] == race_iso:
                    if fday.get("temp_c") is not None and fday.get("dew_point_c") is not None:
                        w_temp = fday.get("temp_c")
                        w_dew = fday.get("dew_point_c")
                        forecast_matched_race_day = True
                    break
        if not forecast_matched_race_day:
            w_temp = weather_info.get("temp_c")
            w_dew = weather_info.get("dew_point_c")
    heat_sum = (float(w_temp) + float(w_dew)) if (w_temp is not None and w_dew is not None) else None
    is_warm = (w_temp is not None and float(w_temp) >= 24.0) or (heat_sum is not None and heat_sum >= 38.0)
    is_hot = (w_temp is not None and float(w_temp) >= 29.0) or (heat_sum is not None and heat_sum >= 46.0)

    if is_hot:
        fluid_lo, fluid_hi = 750, 950
        sodium_lo, sodium_hi = 700, 1000
    elif is_warm:
        fluid_lo, fluid_hi = 650, 800
        sodium_lo, sodium_hi = 550, 800
    else:
        fluid_lo, fluid_hi = 500, 650
        sodium_lo, sodium_hi = 400, 600
    total_fluid_l = round(((fluid_lo + fluid_hi) / 2.0) * est_hours / 1000.0, 2)
    fueling_cues = [
        f"Start fueling at 25–30 min and hit {carbs_lo}–{carbs_hi}g carbs/hr (~1×25g gel every {max(15, int(round(60.0 / (mid_carbs / 25.0))))} min, or split gels + carb drink).",
        f"Target {fluid_lo}–{fluid_hi} ml/hr fluids (~{total_fluid_l:.1f} L total) and {sodium_lo}–{sodium_hi} mg/hr sodium across aid stations.",
    ]
    if is_warm or is_hot:
        t_str = f"{float(w_temp):.1f}°C" if w_temp is not None else "N/A"
        d_str = f"{float(w_dew):.1f}°C" if w_dew is not None else "N/A"
        fueling_cues.append(
            f"Warm/humid adjustment applied ({t_str} / Dew {d_str}): pre-load 500 ml electrolyte drink 90 min pre-start and use ice/sponges early."
        )
    heat_acclimation_warning = None
    ref_day = today or date.today()
    days_to_race = (race.race_date - ref_day).days
    if (
        0 <= days_to_race <= 21
        and (is_warm or is_hot)
        and isinstance(heat_acclimation, dict)
        and float(heat_acclimation.get("acclimation_pct", 100.0)) < 50.0
    ):
        ha_pct = float(heat_acclimation.get("acclimation_pct", 0.0))
        heat_acclimation_warning = (
            f"Low Heat Acclimation ({ha_pct:.0f}% < 50% with warm/hot race forecast in {days_to_race}d): "
            f"target 2–4 warm 45–60m runs (or post-run hot-bath/sauna sessions) before final taper and start conservatively."
        )
        cues.append(heat_acclimation_warning)
    if d_km >= 50.0:
        fueling_cues.append("Ultra gut-protection cue: mix glucose+fructose gels with a small savory/real-food bite after hour 3 to avoid palate fatigue.")

    fueling_plan = {
        "est_duration_hr": round(est_hours, 2),
        "carbs_g_per_hr": f"{carbs_lo}–{carbs_hi}",
        "total_carbs_g": total_carbs_g,
        "est_gels_25g": est_gels,
        "fluid_ml_per_hr": f"{fluid_lo}–{fluid_hi}",
        "total_fluid_l": total_fluid_l,
        "sodium_mg_per_hr": f"{sodium_lo}–{sodium_hi}",
        "heat_adjusted": bool(is_warm or is_hot),
        "forecast_matched_race_day": forecast_matched_race_day,
        "weather_temp_c": round(float(w_temp), 1) if w_temp is not None else None,
        "weather_dew_c": round(float(w_dew), 1) if w_dew is not None else None,
        "cues": fueling_cues,
    }

    return {
        "race_id": race.race_id,
        "race_name": race.name,
        "race_date": race.race_date.isoformat(),
        "distance_km": round(d_km, 2),
        "elevation_gain_m": int(round(elev_gain)),
        "elevation_loss_m": int(round(elev_loss)),
        "terrain": terrain,
        "course_profile": course_profile,
        "strategy_label": strategy_label,
        "predicted_time": _fmt_duration(total_sec),
        "avg_pace_sec_km": round(avg_pace_s, 1),
        "avg_pace_fmt": f"{_fmt_duration(avg_pace_s)}/km",
        "first_half": {
            "target_pace_sec_km": h1_pace_s,
            "target_pace_fmt": f"{_fmt_duration(h1_pace_s)}/km",
            "hr_ceiling_bpm": h1_hr_cap,
        },
        "second_half": {
            "target_pace_sec_km": h2_pace_s,
            "target_pace_fmt": f"{_fmt_duration(h2_pace_s)}/km",
            "hr_ceiling_bpm": h2_hr_cap,
        },
        "execution_cues": cues,
        "medal_context": medal_context,
        "fueling_plan": fueling_plan,
        "heat_acclimation_warning": heat_acclimation_warning,
    }


def build_race_week_countdown(
    upcoming_a_race: Optional[RaceGoal],
    pacing_plan: Optional[dict] = None,
    today: Optional[date] = None,
    body_weight_kg: float = 70.0,
) -> Optional[dict]:
    """
    Auto-activates during the final 14 days before an upcoming A-race (0 <= days_to_race <= 14).
    Produces a day-by-day taper, 48-72h carb-load (g/day scaled to body weight), electrolyte
    pre-load, gear lock, and race-morning breakfast timeline (v5.8.0).
    """
    if upcoming_a_race is None:
        return None
    ref_day = today or date.today()
    days_out = (upcoming_a_race.race_date - ref_day).days
    if days_out < 0 or days_out > 14:
        return None

    wt_kg = max(40.0, min(130.0, float(body_weight_kg or 70.0)))
    d_km = float(upcoming_a_race.distance_km or 21.1)
    is_long_race = d_km >= 30.0
    carb_lo_g = int(round(wt_kg * (8.0 if is_long_race else 6.5)))
    carb_hi_g = int(round(wt_kg * (10.0 if is_long_race else 8.0)))
    carb_days = 3 if d_km >= 50.0 else (2 if is_long_race else 1)

    milestones = [
        {
            "days_out": 14,
            "label": "T-14d • Final Race-Shoe & Kit Check",
            "detail": "Confirm race-day shoes have 50–250 km broken in; test race vest/gels/anti-chafe on your last moderate long run.",
            "done": days_out < 14,
            "is_today": days_out == 14,
        },
        {
            "days_out": 10,
            "label": "T-10d • Taper Discipline Begins",
            "detail": "Cut mileage 25–35% while keeping short rhythm strides. Stop heavy lower-body strength; bank extra sleep.",
            "done": days_out < 10,
            "is_today": 7 < days_out <= 10,
        },
        {
            "days_out": 4,
            "label": "T-4d • Final Brief Touchpoint + Sleep Bank",
            "detail": "Last short threshold/race-pace touchpoint (2–3 × 5m) and prioritize 8h+ sleep (sleep 2 nights before race matters most).",
            "done": days_out < 4,
            "is_today": days_out in (4, 5, 6, 7),
        },
        {
            "days_out": carb_days,
            "label": f"T-{carb_days}d to T-1d • Carb-Load ({carb_lo_g}–{carb_hi_g}g carbs/day)",
            "detail": f"Target {carb_lo_g}–{carb_hi_g}g easy-to-digest carbs/day ({'8–10' if is_long_race else '6.5–8'} g/kg @ {wt_kg:g} kg): rice, oats, pasta, bananas, sports drink. Trim heavy fiber/fat.",
            "done": days_out < 1,
            "is_today": 1 <= days_out <= carb_days,
        },
        {
            "days_out": 1,
            "label": "T-1d • Rest, Electrolytes & Flat-Lay Kit",
            "detail": "Complete rest or 15m walk. Drink 500–750 ml electrolyte mix across the afternoon. Charge watch, pin bib, pack gels & pace band.",
            "done": days_out == 0,
            "is_today": days_out == 1,
        },
        {
            "days_out": 0,
            "label": "Race Morning • Breakfast & Controlled Start",
            "detail": f"Eat {int(round(wt_kg * 1.5))}–{int(round(wt_kg * 2.0))}g familiar carbs 2.5–3h pre-start + 500 ml fluids. Honor your 1st-half HR ceiling and start fueling at 25–30 min.",
            "done": False,
            "is_today": days_out == 0,
        },
    ]

    if days_out == 0:
        today_headline = f"RACE DAY: {upcoming_a_race.name} ({d_km:g} km) — Trust your taper and execute your pacing plan!"
    elif days_out <= carb_days:
        today_headline = f"T-{days_out}d • Carb-Load Active: aim for {carb_lo_g}–{carb_hi_g}g carbs + steady electrolytes today."
    else:
        today_headline = f"T-{days_out}d to {upcoming_a_race.name}: stay fresh, protect sleep, and avoid extra junk miles."

    return {
        "active": True,
        "race_id": upcoming_a_race.race_id,
        "race_name": upcoming_a_race.name,
        "race_date": upcoming_a_race.race_date.isoformat(),
        "distance_km": round(d_km, 1),
        "days_to_race": days_out,
        "body_weight_kg": round(wt_kg, 1),
        "carb_load_days": carb_days,
        "carb_load_g_per_day": f"{carb_lo_g}–{carb_hi_g}",
        "today_headline": today_headline,
        "milestones": milestones,
    }

def _fmt_signed_delta(delta_sec: float) -> str:
    s_int = int(round(delta_sec))
    if s_int == 0:
        return "0:00"
    sign = "-" if s_int < 0 else "+"
    a = abs(s_int)
    h = a // 3600
    m = (a % 3600) // 60
    s = a % 60
    if h > 0:
        return f"{sign}{h}:{m:02d}:{s:02d}"
    return f"{sign}{m}:{s:02d}"

def project_race_day_fitness_and_times(
    upcoming_a_race: Optional[RaceGoal],
    periodization: Optional[dict],
    daily_metrics: List[dict],
    zones_info: dict,
    cfg: EngineConfig,
    durability_profile: Optional[dict] = None,
    current_predictions: Optional[List[dict]] = None,
    gpx_course: Optional[dict] = None,
    today: Optional[date] = None,
) -> Optional[dict]:
    """
    Forward-simulates daily Coggan PMC EWMA (CTL/ATL/TSB) to the morning of one upcoming race of any priority
    and projects Race-Day finish times under both 100% Compliance (Upper-Bound Ceiling) and
    85% Realistic Compliance scenarios (v5.6.2).
    - Carries forward 28-day average daily cross-training TSS (scaled 50% in Taper, 25% in Race Week).
    - Follows the daily plan's own loads, including races on the way (run in full in both scenarios).
    - Uses pre-taper Peak CTL and Peak 4-week rolling running volume so tapering sheds fatigue without
      falsely penalizing endurance durability.
    - Holds Critical Speed and Pa:Hr at current baseline (no speculative CTL -> CS/Pa:Hr gain projections).
    """
    if upcoming_a_race is None or not daily_metrics or not periodization or not periodization.get("weeks"):
        return None

    ref_day = today or date.today()
    days_to_race = (upcoming_a_race.race_date - ref_day).days
    if days_to_race < 0:
        return None

    latest = daily_metrics[-1]
    cur_ctl = float(latest.get("ctl", 0.0) or 0.0)
    cur_atl = float(latest.get("atl", cur_ctl) or 0.0)
    cur_tsb = round(cur_ctl - cur_atl, 1)

    # Carry forward 28-day average daily cross-training TSS
    recent_28 = daily_metrics[-28:]
    avg_xt_tss = (
        sum(float(m.get("cross_train_tss", 0.0) or 0.0) for m in recent_28) / max(1, len(recent_28))
    )

    cs_s = float((zones_info or {}).get("cs_pace_sec_km") or 255.0)
    d_prime = float((zones_info or {}).get("d_prime_m") or 180.0)
    dur_prof = durability_profile or compute_durability_profile(daily_metrics)
    cur_pahr = dur_prof.get("median_pahr_90d")
    cur_wk_km = float(dur_prof.get("weekly_km_28d") or periodization.get("current_weekly_km") or 30.0)

    base_preds = current_predictions or predict_race_times(
        cs_pace_sec_km=cs_s,
        d_prime_m=d_prime,
        ctl=cur_ctl,
        median_pahr_90d=cur_pahr,
        weekly_km_28d=cur_wk_km,
        upcoming_a_race=upcoming_a_race,
        gpx_course=gpx_course,
    )

    # Index periodization weeks by date span
    parsed_weeks = []
    for wk in periodization.get("weeks", []):
        try:
            ws = date.fromisoformat(str(wk["start_date"])[:10])
        except (KeyError, ValueError, TypeError):
            continue
        parsed_weeks.append((ws, ws + timedelta(days=7), wk))
    if not parsed_weeks:
        return None

    def _week_for_day(d: date) -> dict:
        for ws, we, wk in parsed_weeks:
            if ws <= d < we:
                return wk
        return parsed_weeks[-1][2]

    day_loads = periodization.get("day_loads") or {}
    race_days = {str(r.get("date")) for _, _, wk in parsed_weeks for r in wk.get("races") or []}
    # This race's own taper and race week. An earlier race's taper is part of the build.
    own_block_start = upcoming_a_race.race_date - timedelta(days=upcoming_a_race.race_date.weekday())
    while "taper" in str(_week_for_day(own_block_start - timedelta(days=7)).get("phase") or "").lower() and own_block_start > ref_day:
        own_block_start -= timedelta(days=7)

    alpha_ctl = 1.0 - math.exp(-1.0 / max(10.0, float(cfg.tau1_fitness)))
    alpha_atl = 1.0 - math.exp(-1.0 / max(2.0, float(cfg.tau2_fatigue)))
    cur_emig = compute_emig_endurance_factor(
        weekly_km=cur_wk_km,
        median_pahr_90d=cur_pahr,
        ctl=cur_ctl,
        taper_tsb=cur_tsb,
    )
    cur_emig_el = float(cur_emig["emig_endurance_el"])

    def _simulate_scenario(compliance_ratio: float, label: str) -> dict:
        sim_ctl = cur_ctl
        sim_atl = cur_atl
        peak_ctl = cur_ctl
        pre_taper_week_kms: List[float] = []
        seen_pre_taper_wks = set()

        for step in range(1, days_to_race):
            d = ref_day + timedelta(days=step)
            wk = _week_for_day(d)
            phase = str(wk.get("phase") or "Build").lower()
            planned = day_loads.get(d.isoformat())
            run_tss = float(planned) if planned is not None else float(wk.get("target_tss") or 0.0) / 7.0
            if d.isoformat() not in race_days:
                run_tss *= compliance_ratio
            if d == upcoming_a_race.race_date - timedelta(days=1):
                xt_share = 0.0
            else:
                xt_share = 0.25 if "race week" in phase else 0.50 if "taper" in phase else 1.0
            day_tss = run_tss + avg_xt_tss * xt_share * compliance_ratio

            wk_num = int(wk.get("week_num", 0))
            if d < own_block_start and wk_num not in seen_pre_taper_wks:
                seen_pre_taper_wks.add(wk_num)
                wk_km, wk_low = float(wk.get("target_km") or 0.0), wk.get("low_km")
                pre_taper_week_kms.append(
                    0.5 * (float(wk_low) + wk_km)
                    if compliance_ratio < 0.99 and wk_low is not None
                    else wk_km * compliance_ratio
                )

            sim_ctl = sim_ctl + alpha_ctl * (day_tss - sim_ctl)
            sim_atl = sim_atl + alpha_atl * (day_tss - sim_atl)
            if d < own_block_start:
                peak_ctl = max(peak_ctl, sim_ctl)

        race_ctl = round(sim_ctl, 1)
        race_atl = round(sim_atl, 1)
        race_tsb = round(sim_ctl - sim_atl, 1)
        peak_ctl_r = round(max(peak_ctl, race_ctl), 1)
        ctl_delta = round(peak_ctl_r - cur_ctl, 1)

        # Peak 4-week rolling running volume before Taper (falls back to current 28d volume if already tapering)
        if pre_taper_week_kms:
            if len(pre_taper_week_kms) >= 4:
                peak_4wk_km = max(
                    sum(pre_taper_week_kms[j:j + 4]) / 4.0
                    for j in range(len(pre_taper_week_kms) - 3)
                )
            else:
                peak_4wk_km = sum(pre_taper_week_kms) / len(pre_taper_week_kms)
            eff_peak_wk_km = max(cur_wk_km, round(peak_4wk_km, 1))
        else:
            eff_peak_wk_km = cur_wk_km

        # Hold Critical Speed and Pa:Hr at current baseline (no speculative CTL -> CS/Pa:Hr gain projections)
        cs_gain_pct = 0.0
        proj_cs_s = cs_s
        proj_pahr = round(float(cur_pahr), 2) if cur_pahr is not None else None

        if 10.0 <= race_tsb <= 25.0:
            taper_status = "OPTIMAL_FRESH"
        elif race_tsb > 25.0:
            taper_status = "VERY_FRESH"
        elif race_tsb >= 0.0:
            taper_status = "MILDLY_FRESH"
        else:
            taper_status = "FATIGUED"

        preds = predict_race_times(
            cs_pace_sec_km=proj_cs_s,
            d_prime_m=d_prime,
            ctl=peak_ctl_r,
            median_pahr_90d=proj_pahr,
            weekly_km_28d=eff_peak_wk_km,
            upcoming_a_race=upcoming_a_race,
            gpx_course=gpx_course,
        )
        emig_scen = compute_emig_endurance_factor(
            weekly_km=eff_peak_wk_km,
            median_pahr_90d=proj_pahr,
            ctl=peak_ctl_r,
            taper_tsb=race_tsb,
        )
        return {
            "label": label,
            "compliance_pct": int(round(compliance_ratio * 100)),
            "peak_ctl": peak_ctl_r,
            "ctl_build_delta": ctl_delta,
            "race_day_ctl": race_ctl,
            "race_day_atl": race_atl,
            "race_day_tsb": race_tsb,
            "taper_status": taper_status,
            "peak_4wk_km": round(eff_peak_wk_km, 1),
            "projected_cs_pace_sec_km": round(proj_cs_s, 1),
            "projected_cs_pace_fmt": f"{_fmt_duration(proj_cs_s)}/km",
            "cs_gain_pct": cs_gain_pct,
            "projected_pahr_pct": proj_pahr,
            "emig_endurance_el": emig_scen["emig_endurance_el"],
            "predictions": preds,
        }

    scen_100 = _simulate_scenario(1.00, "100% Compliance (Upper-Bound Ceiling)")
    scen_85 = _simulate_scenario(0.85, "85% Compliance (Realistic Target)")

    # Align Current vs 85% Realistic vs 100% Ceiling rows
    comparison_rows = []
    for idx_r, cur_p in enumerate(base_preds):
        p85 = scen_85["predictions"][idx_r] if idx_r < len(scen_85["predictions"]) else cur_p
        p100 = scen_100["predictions"][idx_r] if idx_r < len(scen_100["predictions"]) else cur_p
        d85 = round(p85["total_sec"] - cur_p["total_sec"])
        d100 = round(p100["total_sec"] - cur_p["total_sec"])
        comparison_rows.append({
            "event": cur_p["event"],
            "distance_km": cur_p["distance_km"],
            "is_target_race": bool(cur_p.get("is_target_race", False)),
            "current_time": cur_p["predicted_time"],
            "current_pace": cur_p["predicted_pace"],
            "realistic_85_time": p85["predicted_time"],
            "realistic_85_pace": p85["predicted_pace"],
            "realistic_85_pace_sec_km": p85["pace_sec_km"],
            "realistic_85_delta_sec": d85,
            "realistic_85_delta_fmt": _fmt_signed_delta(d85),
            "ceiling_100_time": p100["predicted_time"],
            "ceiling_100_pace": p100["predicted_pace"],
            "ceiling_100_pace_sec_km": p100["pace_sec_km"],
            "ceiling_100_delta_sec": d100,
            "ceiling_100_delta_fmt": _fmt_signed_delta(d100),
        })

    return {
        "race_id": upcoming_a_race.race_id,
        "race_name": upcoming_a_race.name,
        "race_date": upcoming_a_race.race_date.isoformat(),
        "distance_km": round(float(upcoming_a_race.distance_km), 2),
        "days_to_race": days_to_race,
        "weeks_to_race": round(days_to_race / 7.0, 1),
        "current_ctl": round(cur_ctl, 1),
        "current_atl": round(cur_atl, 1),
        "current_tsb": cur_tsb,
        "carried_daily_cross_train_tss": round(avg_xt_tss, 1),
        "current_emig_endurance_el": round(cur_emig_el, 3),
        "cs_gain_cap_pct": 0.0,
        "realistic_85": scen_85,
        "ceiling_100": scen_100,
        "comparison_rows": comparison_rows,
    }

def build_race_outlooks(
    races: List[RaceGoal],
    courses: Dict[str, Optional[dict]],
    periodization: Optional[dict],
    daily_metrics: List[dict],
    zones_info: dict,
    cfg: EngineConfig,
    durability_profile: Optional[dict] = None,
    weather_info: Optional[dict] = None,
    heat_acclimation: Optional[dict] = None,
    today: Optional[date] = None,
) -> List[dict]:
    """One entry per upcoming race, soonest first: its course, race-day projection, pacing plan and splits.

    Pacing uses the 85% projection for that race's date. An uploaded GPX replaces the race's typed climb and descent.
    """
    from .gpx_pacing import build_race_split_band
    ref_day = today or date.today()
    out = []
    for race in sorted((r for r in races if r.race_date >= ref_day), key=lambda r: r.race_date):
        gpx = courses.get(race.race_id)
        gain, loss, source = float(race.elevation_gain_m or 0.0), race.effective_elevation_loss_m(), "RACE"
        if gpx and gpx.get("km_segments"):
            source = "GPX"
            scale = float(race.distance_km) / max(0.5, float(gpx.get("distance_km") or race.distance_km))
            gain = scale * sum(float(s.get("gain_m") or 0.0) for s in gpx["km_segments"])
            loss = scale * sum(float(s.get("loss_m") or 0.0) for s in gpx["km_segments"])
            race = race.model_copy(update={"elevation_gain_m": gain, "elevation_loss_m": loss})
        elif gain <= 0.0 and loss <= 0.0:
            source = "NONE"
        projection = project_race_day_fitness_and_times(
            race, periodization, daily_metrics, zones_info, cfg,
            durability_profile=durability_profile, gpx_course=gpx, today=ref_day,
        )
        target = next((p for p in projection["realistic_85"]["predictions"] if p["is_target_race"]), None) if projection else None
        pacing = build_race_pacing_plan(
            race, target, zones_info, durability_profile,
            # Today's weather says nothing about a race beyond the forecast.
            weather_info=weather_info if (race.race_date - ref_day).days <= FORECAST_DAYS else None,
            gpx_course=gpx, heat_acclimation=heat_acclimation, today=ref_day,
        )
        out.append({
            "race_id": race.race_id, "race_name": race.name, "race_date": race.race_date.isoformat(),
            "priority": race.priority.upper(), "distance_km": round(float(race.distance_km), 2),
            "days_to_race": (race.race_date - ref_day).days,
            "course": {
                "source": source, "gain_m": round(gain), "loss_m": round(loss), "terrain": race.terrain,
                "profile": classify_course_profile(float(race.distance_km), gain, loss, race.terrain),
                "gpx_filename": gpx.get("filename") if source == "GPX" else None,
            },
            "projection": projection,
            "pacing_plan": pacing,
            "split_band": build_race_split_band(pacing, gpx_course=gpx),
        })
    return out

def estimate_current_weekly_km(daily_metrics: Optional[List[dict]], fallback_km: float = 25.0) -> float:
    """
    Computes recency-weighted & disruption-resilient Week 1 starting volume (km/wk) (v5.6.1):
    - True layoff / detraining (>= 28 days of history and avg_28d < 5.0 km/wk) -> 15.0 km safe ramp-in.
    - Recency boost: when the athlete is actively building (last 14d avg > 28d avg), lifts anchor
      toward last 14d average, capped at max(1.20 * avg_28d, 0.75 * proven_365d_peak) so recent ramp-ups
      are not dragged down by older low-mileage weeks.
    - Disruption resilience: when recent 28d contains INJURY/ILLNESS/TRAVEL/RTR/Post-Race recovery days,
      blends toward prior 90d healthy volume (capped at max(1.25 * avg_wk, 0.75 * proven_365d_peak)).
    - Active low-volume runners (< 20.0 km/wk) -> floored at 20.0 km/wk.
    """
    floor_km = 20.0
    if not daily_metrics:
        return round(max(floor_km, float(fallback_km)), 1)
    recent = daily_metrics[-28:]
    span_weeks = max(1.0, len(recent) / 7.0)
    total_km = sum(float(m.get("run_km", 0.0) or 0.0) for m in recent)
    avg_28d = total_km / span_weeks
    if avg_28d < 5.0:
        if len(daily_metrics) >= 28:
            return 15.0
        return round(max(floor_km, float(fallback_km)), 1)

    hist_peak_km = estimate_historical_peak_weekly_km(daily_metrics)
    avg_wk = avg_28d

    # Recency-weighted anchor when athlete is actively ramping up over the last 14 days
    if len(recent) >= 14:
        recent_14 = recent[-14:]
        avg_14d = sum(float(m.get("run_km", 0.0) or 0.0) for m in recent_14) / 2.0
        if avg_14d > avg_28d:
            recency_cap = max(avg_28d * 1.20, hist_peak_km * 0.75) if hist_peak_km > 0 else (avg_28d * 1.20)
            avg_wk = min(avg_14d, recency_cap)

    # Disruption resilience for illness, injury, travel, RTR gate, or post-race recovery down weeks
    has_recent_disruption = any(
        (m.get("state_tag") in ("INJURY", "ILLNESS", "TRAVEL"))
        or bool(m.get("rtr_gate_active"))
        or bool(m.get("post_race_recovery_active"))
        for m in recent
    )
    if has_recent_disruption:
        healthy_90 = [
            float(m.get("run_km", 0.0) or 0.0)
            for m in daily_metrics[-90:]
            if m.get("state_tag") not in ("INJURY", "ILLNESS", "TRAVEL", "SYNC_GAP", "OFF_SEASON")
            and not bool(m.get("rtr_gate_active"))
            and not bool(m.get("post_race_recovery_active"))
        ]
        if len(healthy_90) >= 14:
            healthy_wk = (sum(healthy_90) / len(healthy_90)) * 7.0
            if healthy_wk > avg_wk:
                disrupt_cap = max(avg_wk * 1.25, hist_peak_km * 0.75) if hist_peak_km > 0 else (avg_wk * 1.25)
                avg_wk = min(healthy_wk, disrupt_cap)

    return round(max(floor_km, min(140.0, avg_wk)), 1)


def estimate_historical_peak_weekly_km(daily_metrics: Optional[List[dict]]) -> float:
    """
    Finds the athlete's highest sustained 28-day rolling weekly running volume (km/wk)
    over the last 365 days so peak projections reflect proven capacity rather than a temporary dip.
    """
    if not daily_metrics:
        return 0.0
    window = daily_metrics[-365:]
    if len(window) < 14:
        return 0.0
    kms = [float(m.get("run_km", 0.0) or 0.0) for m in window]
    best_wk = 0.0
    span = min(28, len(kms))
    cur_sum = sum(kms[:span])
    best_wk = max(best_wk, (cur_sum / span) * 7.0)
    for i in range(span, len(kms)):
        cur_sum += kms[i] - kms[i - span]
        best_wk = max(best_wk, (cur_sum / span) * 7.0)
    return round(min(150.0, best_wk), 1)


def estimate_tss_per_km(daily_metrics: Optional[List[dict]], fallback_ratio: float = 6.8) -> float:
    """
    Computes the athlete's personal 60-day median `run_tss / run_km` ratio (clamped to 4.5..11.0).
    Falls back to `6.8` when fewer than 5 valid running days exist in the 60-day window.
    """
    if not daily_metrics:
        return round(float(fallback_ratio), 2)
    ratios: List[float] = []
    for m in daily_metrics[-60:]:
        r_km = float(m.get("run_km", 0.0) or 0.0)
        r_tss = float(m.get("run_tss", 0.0) or 0.0)
        if r_km >= 3.0 and r_tss > 0.0:
            ratio = r_tss / r_km
            if 3.0 <= ratio <= 15.0:
                ratios.append(ratio)
    if len(ratios) < 5:
        return round(float(fallback_ratio), 2)
    med = statistics.median(ratios)
    return round(max(4.5, min(11.0, med)), 2)


def classify_course_profile(
    distance_km: float,
    elevation_gain_m: float = 0.0,
    elevation_loss_m: Optional[float] = None,
    terrain: str = "ROAD",
) -> str:
    """
    Classifies a race course into FLAT | UPHILL | DOWNHILL | UNDULATING.
    Triggers hilly road specificity at >= 10 m/km gain OR >= 12 m/km loss (covering
    hilly marathons, Two Oceans 56 km, and Comrades Up/Down ~89 km).
    """
    d = max(1.0, float(distance_km or 21.1))
    gain = max(0.0, float(elevation_gain_m or 0.0))
    loss = max(0.0, float(elevation_loss_m)) if elevation_loss_m is not None else gain
    gain_ratio = gain / d
    loss_ratio = loss / d
    is_hilly = (str(terrain or "ROAD").upper() == "TRAIL") or (gain_ratio >= 10.0) or (loss_ratio >= 12.0)
    if not is_hilly:
        return "FLAT"
    if loss_ratio >= 12.0 and loss_ratio >= gain_ratio * 1.25:
        return "DOWNHILL"
    if gain_ratio >= 10.0 and gain_ratio >= loss_ratio * 1.25:
        return "UPHILL"
    return "UNDULATING"
