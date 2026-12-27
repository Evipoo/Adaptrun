"""The training plan as the app uses it: today's prescription, the next 14 days and the calendar (ADR-0012).

`assemble_adaptation_bundle()` runs the engine once: race calendar (`season.py`), distances (`daily_plan.py`),
workouts (`sessions.py`). Today, the schedule, the calendar and the watch all read its `schedule`.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List, Optional, Set

from .config import EngineConfig, RISK_TOLERANCE_PRESETS, normalize_day_constraints, resolve_day_constraint
from .daily_plan import build_daily_plan
from .injury_risk import evaluate_injury_risk
from .models import RaceGoal, SanitizedActivity, VALID_RUN_SPORTS
from .periodization import compute_durability_profile, get_primary_upcoming_race
from .physiology import (
    compute_aerobic_efficiency_trend, compute_heat_acclimation, compute_rep_split_debrief, get_active_quality_tss_modifier,
)
from .planner import normalize_phase, validate_planned_type
from .progression import compute_assessment_readiness, compute_bottleneck_profile, compute_progression_memory
from .season import add_volumes, build_season
from .selector import compute_athlete_state_vector
from .sessions import SessionContext, evaluate_calibration_slots, plan_schedule, today_adaptation
from .weather import compute_heat_adjustment, evaluate_condition_advisory

MAX_CALENDAR_WEEKS = 12
HIGH_INTENSITY_LIMIT_PCT = 18.0    # share of the last 7 days' running time; matches the injury model's reference
MIN_MINUTES_FOR_SHARE = 60.0
OUTLINE_TITLES = {"EASY": "Easy run", "LONG": "Long run", "HARD": "Hard session", "REST": "Rest", "RACE": "Race"}
OUTLINE_TYPES = {"EASY": "EASY_AEROBIC", "LONG": "LONG_RUN", "HARD": "THRESHOLD", "REST": "REST", "RACE": "RACE_EXECUTION"}


def _fmt_hours_min(total_min: float) -> str:
    mins = max(0, int(round(float(total_min or 0.0))))
    h = mins // 60
    m = mins % 60
    if h > 0:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def weather_for_day(
    weather_info: Optional[dict],
    day: date,
    fallback_top_level: bool = False,
) -> Optional[dict]:
    """Extracts a day-specific forecast dict from Open-Meteo `forecast_7d` / `forecast_5d` preserving WBGT & condition flags."""
    if not isinstance(weather_info, dict):
        return None
    f_list = weather_info.get("forecast_7d") or weather_info.get("forecast_5d")
    by_day = (
        {
            str(d.get("date") or "")[:10]: d
            for d in f_list
            if isinstance(d, dict) and d.get("date")
        }
        if isinstance(f_list, list)
        else {}
    )
    cur = by_day.get(day.isoformat())
    if (not cur or cur.get("temp_c") is None or cur.get("dew_point_c") is None) and fallback_top_level:
        if weather_info.get("temp_c") is not None and weather_info.get("dew_point_c") is not None:
            cur = weather_info
    if not cur or cur.get("temp_c") is None or cur.get("dew_point_c") is None:
        return None

    temp_c = float(cur["temp_c"])
    dew_c = float(cur["dew_point_c"])
    cur_sum = float(cur.get("heat_sum_c") if cur.get("heat_sum_c") is not None else (temp_c + dew_c))

    cur_rad = cur.get("shortwave_radiation_wm2")
    cur_wind_ms = cur.get("wind_speed_ms")
    if cur_wind_ms is None and cur.get("wind_kph") is not None:
        cur_wind_ms = float(cur["wind_kph"]) / 3.6

    if cur.get("wbgt_c") is not None and cur.get("wbgt_band"):
        wbgt_c = float(cur["wbgt_c"])
        wbgt_band = str(cur["wbgt_band"]).upper()
        pace_pen = float(cur.get("pace_penalty_pct") or 0.0)
        force_hr = bool(cur.get("force_hr_fallback", False))
    else:
        adj = compute_heat_adjustment(
            temp_c,
            dew_c,
            shortwave_radiation_wm2=cur_rad,
            wind_speed_ms=cur_wind_ms,
            indoor=False,
        )
        wbgt_c = float(adj.get("wbgt_c") or 0.0)
        wbgt_band = str(adj.get("wbgt_band") or adj.get("level") or "GREEN").upper()
        pace_pen = float(adj.get("pace_penalty_pct") or 0.0)
        force_hr = bool(cur.get("force_hr_fallback", adj.get("force_hr_fallback", False)))

    raw_lvl = str(cur.get("level") or "").upper()
    if raw_lvl in ("HOT", "EXTREME", "WARM", "COOL"):
        level_out = raw_lvl
    else:
        level_out = wbgt_band

    nxt = by_day.get((day + timedelta(days=1)).isoformat())
    cooler_ahead = False
    if nxt and nxt.get("temp_c") is not None and nxt.get("dew_point_c") is not None:
        nxt_temp = float(nxt["temp_c"])
        nxt_dew = float(nxt["dew_point_c"])
        nxt_sum = float(nxt.get("heat_sum_c") if nxt.get("heat_sum_c") is not None else (nxt_temp + nxt_dew))
        if nxt.get("wbgt_c") is not None and nxt.get("wbgt_band"):
            nxt_wbgt = float(nxt["wbgt_c"])
            nxt_band = str(nxt["wbgt_band"]).upper()
        else:
            nxt_rad = nxt.get("shortwave_radiation_wm2")
            nxt_wind_ms = nxt.get("wind_speed_ms")
            if nxt_wind_ms is None and nxt.get("wind_kph") is not None:
                nxt_wind_ms = float(nxt["wind_kph"]) / 3.6
            nxt_adj = compute_heat_adjustment(
                nxt_temp,
                nxt_dew,
                shortwave_radiation_wm2=nxt_rad,
                wind_speed_ms=nxt_wind_ms,
                indoor=False,
            )
            nxt_wbgt = float(nxt_adj.get("wbgt_c") or 0.0)
            nxt_band = str(nxt_adj.get("wbgt_band") or nxt_adj.get("level") or "GREEN").upper()
        cur_lvl_u = raw_lvl or wbgt_band
        nxt_lvl_u = str(nxt.get("level") or nxt_band).upper()
        if (
            (wbgt_c - nxt_wbgt) >= 2.5
            or (wbgt_band in ("RED", "BLACK") and nxt_band in ("GREEN", "MODERATE"))
            or (cur_sum - nxt_sum) >= 4.0
            or (cur_lvl_u in ("HOT", "EXTREME") and nxt_lvl_u in ("COOL", "WARM"))
        ):
            cooler_ahead = True

    c_adv_src = cur.get("condition_advisory") if isinstance(cur.get("condition_advisory"), dict) else cur
    c_adv = evaluate_condition_advisory(
        precip_mm=c_adv_src.get("precip_mm", 0.0),
        precip_prob=c_adv_src.get("precip_prob", 0.0),
        wind_kph=c_adv_src.get("wind_kph", 0.0),
        wind_gust_kph=c_adv_src.get("wind_gust_kph", 0.0),
        weather_code=c_adv_src.get("weather_code", 0),
    )
    is_rainy = bool(cur.get("is_rainy", c_adv["is_rainy"]))
    is_storm = bool(cur.get("is_heavy_rain_or_storm", c_adv["is_heavy_rain_or_storm"]))
    is_wind = bool(cur.get("is_strong_wind", c_adv["is_strong_wind"]))
    return {
        "date": day.isoformat(),
        "temp_c": temp_c,
        "dew_point_c": dew_c,
        "heat_sum_c": round(cur_sum, 1),
        "wbgt_c": round(wbgt_c, 1),
        "wbgt_band": wbgt_band,
        "pace_penalty_pct": round(pace_pen, 2),
        "force_hr_fallback": force_hr,
        "level": level_out,
        "cooler_day_ahead": cooler_ahead,
        "condition_advisory": c_adv,
        "precip_mm": float(c_adv["precip_mm"]),
        "precip_prob": float(c_adv["precip_prob"]),
        "wind_kph": float(c_adv["wind_kph"]),
        "wind_speed_ms": float(cur_wind_ms) if cur_wind_ms is not None else round(float(c_adv["wind_kph"]) / 3.6, 2),
        "shortwave_radiation_wm2": float(cur_rad) if cur_rad is not None else None,
        "wind_gust_kph": float(c_adv["wind_gust_kph"]),
        "weather_code": int(c_adv["weather_code"]),
        "is_rainy": is_rainy,
        "is_heavy_rain_or_storm": is_storm,
        "is_strong_wind": is_wind,
    }


def _build_completed_today_adaptation(
    today: date,
    today_runs: List[SanitizedActivity],
    today_metrics: dict,
    state_vec: dict,
    cfg_snap: EngineConfig,
    req_mod: str,
    target_dist: float,
    active_phase: str,
    prescriptions: Optional[list] = None,
) -> dict:
    """Builds a COMPLETED_TODAY adaptation payload when the athlete has already logged a run today."""
    constraints = normalize_day_constraints(cfg_snap.day_constraints)
    day_cfg = constraints[str(today.weekday())]
    total_km = round(sum(float(a.distance_km or 0.0) for a in today_runs), 1)
    total_min = int(round(sum(float(a.duration_min or 0.0) for a in today_runs)))
    total_tss = round(sum(float(a.sanitized_tss or 0.0) for a in today_runs), 1)
    total_gain = int(round(sum(float(a.elevation_gain_m or 0.0) for a in today_runs)))
    total_loss = int(round(sum(float(a.elevation_loss_m or 0.0) for a in today_runs)))
    primary_run = max(today_runs, key=lambda a: a.duration_min)
    run_label = primary_run.name if len(today_runs) == 1 else f"{primary_run.name} (+{len(today_runs) - 1} more)"

    today_rx = next((p for p in (prescriptions or []) if p.day == today), None)
    comp_score = today_metrics.get("compliance_score")
    comp_status = today_metrics.get("compliance_status")
    comp_reasons = today_metrics.get("compliance_reasons") or []

    # Build inclusive weekly progress for display (keeping state_vec["week_progress"] strictly prior for simulation)
    base_wp = dict(state_vec.get("week_progress") or {})
    if base_wp:
        inc_km = round(float(base_wp.get("completed_km", 0.0)) + total_km, 1)
        inc_vert = int(base_wp.get("completed_vert_m", 0)) + total_gain
        inc_loss = int(base_wp.get("completed_loss_m", 0)) + total_loss
        tgt_km = base_wp.get("target_km")
        rem_km = round(max(0.0, float(tgt_km) - inc_km), 1) if tgt_km else None
        pct = round(min(200.0, (inc_km / float(tgt_km)) * 100.0), 1) if (tgt_km and float(tgt_km) > 0) else 0.0
        rem_days = max(0, int(base_wp.get("remaining_run_days", 1)) - 1)
        display_wp = {
            **base_wp,
            "completed_km": inc_km,
            "remaining_km": rem_km,
            "completed_vert_m": inc_vert,
            "completed_loss_m": inc_loss,
            "remaining_run_days": rem_days,
            "pct_complete": pct,
        }
    else:
        display_wp = None

    triggers = [
        f"Completed {len(today_runs)} run{'' if len(today_runs) == 1 else 's'} today: {total_km:.1f} km in {_fmt_hours_min(total_min)} ({int(round(total_tss))} rTSS)."
    ]
    if today_rx is not None:
        rx_note = f"Morning prescription: {today_rx.title} ({int(round(today_rx.target_duration_min))}m)."
        if comp_score is not None:
            rx_note += f" Compliance: {comp_score}% ({comp_status})."
        triggers.append(rx_note)
    triggers.append("Tomorrow's workout will adapt automatically from today's completed load and overnight biometrics.")

    elev_str = f" • +{total_gain}m / -{total_loss}m" if (total_gain or total_loss) else ""
    phase_bucket = normalize_phase(active_phase)
    return {
        "date": today.isoformat(),
        "planned_type": today_rx.workout_type if today_rx else "COMPLETED_RUN",
        "adapted_type": "COMPLETED_RUN",
        "status": "COMPLETED_TODAY",
        "severity": 0,
        "injury_risk": {
            "risk_pct": 0.0,
            "prob_7d": 0.0,
            "band": "LOW",
            "severity": 0,
            "hard_override": False,
            "hard_override_reason": None,
            "risk_tolerance": "NORMAL",
            "risk_tolerance_label": RISK_TOLERANCE_PRESETS["NORMAL"]["label"],
            "caution_threshold_pct": float(RISK_TOLERANCE_PRESETS["NORMAL"]["caution_pct"]),
            "rest_threshold_pct": float(RISK_TOLERANCE_PRESETS["NORMAL"]["rest_pct"]),
            "limited_biometrics": False,
            "drivers": [],
            "triggers": [],
            "notes": [],
        },
        "completed_today": True,
        "logged_activities": [
            {
                "activity_id": a.activity_id,
                "name": a.name,
                "sport_type": a.sport_type,
                "distance_km": round(float(a.distance_km or 0.0), 2),
                "duration_min": round(float(a.duration_min or 0.0), 1),
                "sanitized_tss": round(float(a.sanitized_tss or 0.0), 1),
                "elevation_gain_m": int(round(float(a.elevation_gain_m or 0.0))),
                "elevation_loss_m": int(round(float(a.elevation_loss_m or 0.0))),
                "avg_hr": a.avg_hr,
            }
            for a in today_runs
        ],
        "locked_prescription": today_rx.model_dump() if today_rx is not None else None,
        "compliance": {
            "score": comp_score,
            "status": comp_status,
            "reasons": comp_reasons,
        } if comp_score is not None else None,
        "heavy_strength_yesterday": bool(today_metrics.get("heavy_strength_yesterday", False)),
        "rtr_gate": {
            "active": bool(today_metrics.get("rtr_gate_active", False)),
            "day": int(today_metrics.get("rtr_day", 0)),
            "total_days": int(today_metrics.get("rtr_total_days", 0)),
            "volume_cap_pct": float(today_metrics.get("rtr_volume_cap_pct", 1.0)),
            "break_type": today_metrics.get("rtr_break_type"),
        },
        "post_race_gate": {
            "active": bool(today_metrics.get("post_race_recovery_active", False)),
            "day": int(today_metrics.get("post_race_day", 0)),
            "total_days": int(today_metrics.get("post_race_total_days", 0)),
            "volume_cap_pct": float(today_metrics.get("post_race_volume_cap_pct", 1.0)),
        },
        "weather_adjustment": None,
        "triggers": triggers,
        "modality": req_mod,
        "requested_modality": req_mod,
        "tid_7d": state_vec.get("tid_7d"),
        "week_progress": display_wp,
        "workout": {
            "title": f"Completed: {run_label}",
            "duration_min": total_min,
            "summary": f"{total_km:.1f} km • {_fmt_hours_min(total_min)} • {int(round(total_tss))} TSS{elev_str}",
            "intervals_icu_syntax": "",
            "scaling": {
                "current_ctl": round(float(today_metrics.get("ctl", 50.0)), 1),
                "target_race_distance_km": round(target_dist, 1),
                "macrocycle_phase": active_phase,
                "phase_bucket": phase_bucket,
            },
        },
        "selection_rationale": {
            "selected_type": "COMPLETED_RUN",
            "day_role": day_cfg["role"],
            "max_duration_min": int(day_cfg["max_duration_min"]),
            "summary": f"Already ran today ({total_km:.1f} km, {_fmt_hours_min(total_min)}). Use Session Options override only if planning an extra double.",
            "tid_7d": state_vec.get("tid_7d"),
            "stimulus_recency": state_vec.get("stimulus_recency"),
        },
    }


def logged_runs(activities: List[SanitizedActivity], day: date) -> List[SanitizedActivity]:
    """Runs recorded on `day`, without rows that only hold an effort rating."""
    return [
        a for a in activities
        if a.activity_date == day and a.sport_type in VALID_RUN_SPORTS and float(a.duration_min or 0.0) > 0
        and not str(a.activity_id or "").startswith("rpe_")
    ]


def assemble_adaptation_bundle(
    today: date,
    sanitized: List[SanitizedActivity],
    metrics: List[dict],
    zones: dict,
    races: List[RaceGoal],
    adherence: dict,
    cfg_snap: EngineConfig,
    weather_info: Optional[dict] = None,
    planned_type: str = "AUTO",
    modality: Optional[str] = None,
    horizon_weeks: int = 52,
    prescriptions: Optional[list] = None,
    indoor_treadmill: bool = False,
    previous_plan: Optional[dict] = None,
    phase_override: Optional[str] = None,
    race_km_override: Optional[float] = None,
    planned_rest_days: Optional[Set[date]] = None,
) -> dict:
    """Runs the engine once. `previous_plan` is the last stored plan, which keeps days shown as fixed."""
    modality = (modality or cfg_snap.training_modality or "HYBRID").upper()
    metrics = [m for m in metrics if str(m["date"])[:10] <= today.isoformat()] or metrics
    row = metrics[-1]
    runs_today = logged_runs(sanitized, today)
    chosen_norm = validate_planned_type(planned_type)
    chosen = None if chosen_norm == "AUTO" else chosen_norm

    season = build_season(races, today, metrics, cfg_snap, zones, horizon_weeks)
    if phase_override:
        season["weeks"][0]["phase"] = season["active_phase"] = phase_override
    plan = build_daily_plan(today, metrics, zones, cfg_snap, races, season["weeks"], previous=previous_plan,
                            ran_today=bool(runs_today), planned_rest_days=planned_rest_days)
    add_volumes(season, plan, races, today=today)
    phase = season["active_phase"]
    primary = get_primary_upcoming_race(races, today=today)
    race_km = float(race_km_override or (primary.distance_km if primary else 21.1))

    state = compute_athlete_state_vector(
        today, metrics, sanitized, zones, cfg_snap,
        week_target_km=season["active_week_target_km"], week_target_vert_m=season["active_week_target_vert_m"],
        week_target_loss_m=season["active_week_target_loss_m"],
    )
    progression = compute_progression_memory(today, sanitized, prescriptions or [], zones)
    limiter = compute_bottleneck_profile(
        compute_aerobic_efficiency_trend(metrics, sanitized, zones, lookback_days=90),
        compute_durability_profile(metrics), zones, target_race_distance_km=race_km,
    )
    tests = compute_assessment_readiness(
        today=today, sanitized_activities=sanitized, zones_info=zones, cfg=cfg_snap, races=races, macrocycle_phase=phase,
        readiness_sev=int(evaluate_injury_risk(row, metrics[-7:], cfg_snap)["severity"]),
        rtr_active=bool(row.get("rtr_gate_active")),
        post_race_active=bool(row.get("post_race_recovery_active") or row.get("post_race_hard_hold")),
        current_ctl=float(row.get("ctl") or 50.0),
    )
    state.update(progression_memory=progression, bottleneck_profile=limiter, assessment_readiness=tests)
    heat = compute_heat_acclimation(sanitized, ref_day=today, max_dampening_pct=cfg_snap.max_heat_dampening_pct)
    debrief = get_active_quality_tss_modifier(cfg_snap, today, sanitized, zones)
    ahead = [today + timedelta(days=i) for i in range(len(plan["days"]))]
    share = state["tid_7d"]
    ctx = SessionContext(
        today=today, cfg=cfg_snap, zones=zones, metrics=metrics, races=races, season=season, race_km=race_km,
        recency=state["stimulus_recency"], nudges=limiter.get("nudges") or {},
        last_hard_failed=bool(state["fatigue_context"].get("last_quality_failed")),
        intensity_high=share["total_run_min"] >= MIN_MINUTES_FOR_SHARE and share["high_pct"] >= HIGH_INTENSITY_LIMIT_PCT,
        test_due=tests["recommended_type"] if tests["due"] else None, modality=modality, treadmill=indoor_treadmill,
        weather={d.isoformat(): weather_for_day(weather_info, d, fallback_top_level=d == today) for d in ahead},
        acclimation_pct=float((heat or {}).get("acclimation_pct") or 0.0),
        hard_scale=float(debrief["scale"]) if debrief else 1.0, progression=progression, easy_pace=plan["easy_pace"],
        longest_30d_km=float(plan.get("longest_recent_km", state["max_run_30d_km"])),
    )
    if runs_today and chosen is None:
        adaptation = _build_completed_today_adaptation(
            today=today, today_runs=runs_today, today_metrics=row, state_vec=state, cfg_snap=cfg_snap,
            req_mod=modality, target_dist=race_km, active_phase=phase, prescriptions=prescriptions,
        )
        adaptation["distance_km"] = round(sum(float(a.distance_km or 0.0) for a in runs_today), 1)
    else:
        adaptation = today_adaptation(ctx, plan["days"][0], metrics[-7:], chosen)
        adapt_risk = (adaptation.get("injury_risk") or {}).get("risk_pct")
        if adapt_risk is not None:
            plan["days"][0]["risk_pct"] = round(float(adapt_risk), 1)
        if chosen is None:
            day0 = plan["days"][0]
            old_km, old_load, old_kind = float(day0["km"]), float(day0["load"]), day0["kind"]
            adapted_type = adaptation["adapted_type"]
            if adapted_type == "REST" and old_kind != "REST":
                day0.update(kind="REST", km=0.0, minutes=0, load=0.0, code="REST_SAFETY")
            elif adapted_type in ("EASY_AEROBIC", "EASY_STRIDES") and old_kind in ("HARD", "LONG"):
                new_km = float(adaptation.get("distance_km") if adaptation.get("distance_km") is not None else old_km)
                new_min = int((adaptation.get("workout") or {}).get("duration_min") or day0["minutes"])
                new_load = round(new_km * float(plan["allowance"]["load_per_km"]), 1)
                new_code = "RACE_RECOVERY" if adaptation.get("status") == "POST_RACE_RECOVERY" else day0["code"]
                day0.update(kind="EASY", km=round(new_km, 2), minutes=new_min, load=new_load, code=new_code)
            elif (
                not adapted_type.startswith("CALIBRATION")
                and adapted_type != "RACE_EXECUTION"
                and adaptation.get("distance_km") is not None
                and abs(float(adaptation["distance_km"]) - old_km) > 0.15
            ):
                new_km = float(adaptation["distance_km"])
                new_min = int((adaptation.get("workout") or {}).get("duration_min") or day0["minutes"])
                new_load = (
                    round(old_load * new_km / old_km, 1)
                    if old_km > 0
                    else round(new_km * float(plan["allowance"]["load_per_km"]), 1)
                )
                day0.update(km=round(new_km, 2), minutes=new_min, load=new_load)
            if (float(day0["km"]) != old_km or float(day0["load"]) != old_load or day0["kind"] != old_kind) and plan.get("forecast"):
                dkm = float(day0["km"]) - old_km
                dload = float(day0["load"]) - old_load
                wk0 = plan["forecast"][0]
                wk0["high_km"] = round(max(0.0, float(wk0["high_km"]) + dkm))
                if wk0.get("low_km") is not None:
                    wk0["low_km"] = min(wk0["high_km"], wk0["low_km"])
                wk0["load"] = round(max(0.0, float(wk0["load"]) + dload))
                if old_kind == "LONG" and day0["kind"] != "LONG":
                    monday = today - timedelta(days=today.weekday())
                    wk_long = max(
                        (d["km"] for d in plan["days"]
                         if d["kind"] == "LONG" and monday <= date.fromisoformat(d["date"]) <= monday + timedelta(days=6)),
                        default=0.0,
                    )
                    wk0["long_km"] = round(wk_long, 1) or None
                add_volumes(season, plan, races, today=today)
        adaptation.update(week_progress=state["week_progress"], tid_7d=share)
        adaptation["selection_rationale"]["bottleneck_profile"] = limiter
        if adherence.get("coaching_cue"):
            adaptation["triggers"].append(adherence["coaching_cue"])
    schedule = plan_schedule(ctx, plan, adaptation)
    calibration_slots = evaluate_calibration_slots(ctx, plan, schedule, metrics[-7:])
    return {
        "today": today, "cfg": cfg_snap, "sanitized": sanitized, "metrics": metrics, "zones": zones, "races": races,
        "prescriptions": prescriptions or [], "weather_info": weather_info,
        "periodization": season, "daily_plan": plan, "adaptation": adaptation,
        "schedule": schedule, "calibration_slots": calibration_slots,
        "target_dist": race_km, "active_phase": phase, "state_vec": state,
        "heat_acclimation": heat, "active_quality_tss_modifier": debrief,
        "progression_memory": progression, "bottleneck_profile": limiter, "assessment_readiness": tests,
    }


def workouts_to_push(bundle: dict, days: int) -> List[dict]:
    """Calendar entries for the watch: the next `days` days, without a day already run."""
    done = bundle["adaptation"]["status"] == "COMPLETED_TODAY"
    start = 1 if done else 0
    return bundle["schedule"][start:start + days]


# --- Calendar ----------------------------------------------------------------------------------------------

def _planned_card(item: dict) -> dict:
    return {
        **{k: item[k] for k in ("date", "weekday", "day_role", "is_date_override", "macrocycle_phase", "workout_type",
                                "title", "summary", "intervals_icu_syntax", "steps", "note")},
        "duration_min": item["duration_min"], "duration_fmt": _fmt_hours_min(item["duration_min"]),
        "estimated_km": item["distance_km"], "estimated_tss": int(item["load"]), "is_exact": True,
    }


def _outline_card(day: date, kind: str, cfg: EngineConfig, phase: str) -> dict:
    """A day beyond the 14 planned ones: its likely kind, without a distance."""
    rule = resolve_day_constraint(cfg, day)
    return {
        "date": day.isoformat(), "weekday": day.strftime("%a"), "day_role": rule["role"],
        "is_date_override": bool(rule.get("is_override")), "macrocycle_phase": phase,
        "workout_type": OUTLINE_TYPES[kind], "title": OUTLINE_TITLES[kind], "intervals_icu_syntax": "", "steps": [],
        "summary": "" if kind == "REST" else "Distance is set within 14 days.",
        "note": "Likely shape of the week. It changes as you train.",
        "duration_min": 0, "duration_fmt": "", "estimated_km": None, "estimated_tss": None, "is_exact": False,
    }


def _past_card(day: date, activities: List[SanitizedActivity], row: dict, cfg: EngineConfig, zones: dict, prescription) -> dict:
    rule = resolve_day_constraint(cfg, day)
    score = row.get("compliance_score")
    card = {
        "date": day.isoformat(), "weekday": day.strftime("%a"), "day_role": rule["role"], "macrocycle_phase": "Completed",
        "intervals_icu_syntax": "", "compliance_score": score, "is_exact": True,
    }
    done = [a for a in activities if not str(a.activity_id or "").startswith("rpe_") and float(a.duration_min or 0.0) > 0.0]
    if not done:
        tag = row.get("state_tag", "NORMAL")
        return {**card, "workout_type": "REST", "duration_min": 0, "duration_fmt": "0m", "estimated_km": 0.0, "estimated_tss": 0,
                "title": "Rest Day" if tag in ("NORMAL", "SYNC_GAP") else f"Rest ({tag})",
                "summary": "No activity logged.", "note": "Completed rest"}
    runs = [a for a in done if a.sport_type in VALID_RUN_SPORTS]
    main = max(done, key=lambda a: a.duration_min)
    minutes = int(round(sum(a.duration_min for a in done)))
    km, tss = round(sum(a.distance_km for a in runs), 1), int(round(sum(a.sanitized_tss for a in done)))
    size = f"{_fmt_hours_min(minutes)} • {tss} TSS"
    return {
        **card, "workout_type": "COMPLETED_RUN" if runs else "CROSS_TRAIN",
        "title": main.name if len(done) == 1 else f"{main.name} (+{len(done) - 1})",
        "duration_min": minutes, "duration_fmt": _fmt_hours_min(minutes), "estimated_km": km, "estimated_tss": tss,
        "summary": f"{km:.1f} km • {size}" if runs else f"{main.sport_type} • {size}",
        "note": f"Logged ({main.sport_type})" + (f" • Compliance {score}%" if score is not None else ""),
        "rep_debrief": _debrief(runs, prescription, zones),
    }


def _debrief(runs: List[SanitizedActivity], prescription, zones: dict) -> Optional[dict]:
    found = (compute_rep_split_debrief(a, prescription, zones) for a in runs if getattr(a, "work_reps", None))
    return next((d for d in found if d), None)


def _today_card(item: dict, runs: List[SanitizedActivity], row: dict, prescription, zones: dict) -> dict:
    card = _planned_card(item)
    if not runs:
        return card
    km = round(sum(float(a.distance_km or 0.0) for a in runs), 1)
    minutes = int(round(sum(float(a.duration_min or 0.0) for a in runs)))
    tss = int(round(sum(float(a.sanitized_tss or 0.0) for a in runs)))
    score = row.get("compliance_score")
    card.update(
        is_completed=True, logged_today_km=km, logged_today_min=minutes, estimated_km=km, duration_min=minutes,
        duration_fmt=_fmt_hours_min(minutes), estimated_tss=tss, compliance_score=score,
    )
    if card["workout_type"] == "COMPLETED_RUN":
        main = max(runs, key=lambda a: a.duration_min)
        card.update(
            title=main.name if len(runs) == 1 else f"{main.name} (+{len(runs) - 1})",
            summary=f"{km:.1f} km • {_fmt_hours_min(minutes)} • {tss} TSS",
            note=f"Logged today ({main.sport_type})" + (f" • Compliance {score}%" if score is not None else ""),
            rep_debrief=_debrief(runs, prescription, zones),
        )
    return card


def build_training_calendar(bundle: dict, weeks: int = 4, past_weeks: int = 1) -> dict:
    """Monday-Sunday weeks: logged days, the 14 planned days, then the likely shape of each later day."""
    today, cfg, season, zones = bundle["today"], bundle["cfg"], bundle["periodization"], bundle["zones"]
    n_weeks, n_past = max(1, min(MAX_CALENDAR_WEEKS, int(weeks))), max(0, min(4, int(past_weeks)))
    this_monday = today - timedelta(days=today.weekday())
    first = this_monday - timedelta(weeks=n_past)
    planned = {s["date"]: s for s in bundle["schedule"]}
    outline = {d["date"]: d["kind"] for d in bundle["daily_plan"]["outline"]}
    ranges = {w["start_date"]: w for w in season["weeks"]}
    rows = {str(m["date"])[:10]: m for m in bundle["metrics"]}
    prescriptions = {p.day.isoformat(): p for p in bundle["prescriptions"]}
    by_day: Dict[date, List[SanitizedActivity]] = {}
    for a in bundle["sanitized"]:
        by_day.setdefault(a.activity_date, []).append(a)

    out = []
    for i in range(n_past + n_weeks):
        monday = first + timedelta(weeks=i)
        past, current = monday < this_monday, monday == this_monday
        week = ranges.get(monday.isoformat())
        cards = []
        for d in (monday + timedelta(days=k) for k in range(7)):
            iso, activities, row = d.isoformat(), by_day.get(d, []), rows.get(d.isoformat(), {})
            if d < today:
                card = _past_card(d, activities, row, cfg, zones, prescriptions.get(iso))
            elif d == today:
                card = _today_card(planned[iso], logged_runs(activities, d), row, prescriptions.get(iso), zones)
            elif iso in planned:
                card = _planned_card(planned[iso])
            else:
                card = _outline_card(d, outline[iso], cfg, week["phase"])
            cards.append({
                "is_today": d == today, "is_past": d < today, "is_completed": d < today, "compliance_score": None, **card,
                "races": [{"name": r.name, "priority": r.priority, "distance_km": r.distance_km}
                          for r in bundle["races"] if r.race_date == d],
            })
        exact = all(c["is_exact"] for c in cards)
        km = round(sum(c["estimated_km"] or 0.0 for c in cards), 1) if exact else week["target_km"]
        minutes = sum(c["duration_min"] for c in cards) if exact else int(round(km * bundle["daily_plan"]["easy_pace"] / 60.0))
        done = [c for c in cards if c["is_completed"] and c["workout_type"] != "CROSS_TRAIN"]
        out.append({
            "week_index": i - n_past, "start_date": monday.isoformat(), "end_date": (monday + timedelta(days=6)).isoformat(),
            "is_current_week": current, "is_past_week": past, "is_exact": exact,
            "phase": "Completed" if past else week["phase"],
            "target_km": None if past else week["target_km"], "low_km": None if past or exact else week["low_km"],
            "target_vert_m": 0 if past else week["target_vert_m"],
            "estimated_total_km": km, "estimated_total_min": minutes, "estimated_time_fmt": _fmt_hours_min(minutes),
            "estimated_total_tss": sum(c["estimated_tss"] for c in cards) if exact else week["target_tss"],
            "completed_km": round(sum(c["estimated_km"] for c in done), 1),
            "completed_min": sum(c["duration_min"] for c in done),
            "run_days_count": sum(c["workout_type"] not in ("REST", "CROSS_TRAIN") for c in cards),
            "days": cards,
        })
    ahead = [w for w in out if not w["is_past_week"]]
    total_km, total_min = round(sum(w["estimated_total_km"] for w in ahead), 1), sum(w["estimated_total_min"] for w in ahead)
    return {
        "start_date": first.isoformat(), "end_date": out[-1]["end_date"], "weeks_requested": n_weeks, "past_weeks": n_past,
        "summary": {
            "projected_weeks": len(ahead), "total_projected_km": total_km, "total_projected_min": total_min,
            "total_projected_time_fmt": _fmt_hours_min(total_min), "avg_weekly_km": round(total_km / len(ahead), 1),
            "avg_weekly_min": round(total_min / len(ahead)), "avg_weekly_time_fmt": _fmt_hours_min(total_min / len(ahead)),
        },
        "weeks": out,
    }
