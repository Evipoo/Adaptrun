"""Turns the daily plan's days into workouts (ADR-0012).

The plan decides kind and distance. This module picks which hard session or stride run fills the day,
applies the forecast heat, and builds the Intervals.icu workout.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from .config import EngineConfig, resolve_day_constraint
from .daily_plan import HARD_PACE_MULT, MIN_HARD_MIN, MIN_RUN_KM, MIN_SINGLE_RUN_CAP_KM
from .long_run import STEP_MULT
from .models import RaceGoal
from .physiology import is_loss_ramp_exceeded, is_vert_ramp_exceeded
from .planner import (
    HEAT_DEFERRED_ASSESSMENTS,
    append_workout_scaling_triggers,
    build_structured_workout,
    classify_intermittent_heat_scale,
    evaluate_daily_adaptation,
    evaluate_daily_gates,
    finalize_gate_dict,
    normalize_phase,
    parse_workout_steps,
)
from .post_race import LONG_RACE_KM as POST_RACE_LONG_KM, LongRace, gate_days, hard_sessions_held
from .weather import compute_heat_adjustment

EASY, LONG, REST, RACE = "EASY_AEROBIC", "LONG_RUN", "REST", "RACE_EXECUTION"
HARD_TYPES = ("THRESHOLD", "TEMPO_Z3", "HILL_REPS", "VO2MAX", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING")
TEST_TYPES = ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS", "CALIBRATION_LTHR_30M")
CALIBRATION_WORKOUTS = {"LTHR_30M": ("CALIBRATION_LTHR_30M", 55, 40), "AET_DRIFT_60M": ("CALIBRATION_AET_60M", 80, 60)}
MIN_TEST_MIN = 37
STRIDES_EVERY_DAYS = 6
STRIDES_MIN = 25
SHORTFALL_MIN = 3          # warmup/cooldown are lengthened when the session is shorter than planned by this much
MAX_WARMUP_MIN = 20
MAX_COOLDOWN_MIN = 20
ULTRA_KM = 50.0
_WARMUP = re.compile(r"(Warmup\n- )(\d+)(m )")
_COOLDOWN = re.compile(r"(Cooldown\n- )(\d+)(m )")
_SUMMARY_TOTAL = re.compile(r"\(~\d+ min\)")

# Coaching preference by phase, in points. A session also gains a point for every day since it was last done, up to 14.
MAX_RECENCY_BONUS = 14
SAME_WEEK_REPEAT_DAYS = 5
SAME_WEEK_REPEAT_PENALTY = 18.0
_PREFERENCE = {
    "BASE": {"HILL_REPS": 10, "TEMPO_Z3": 8, "THRESHOLD": 2, "VO2MAX": -8},
    "BUILD": {"THRESHOLD": 12, "VO2MAX": 8, "HILL_REPS": 6, "TEMPO_Z3": 4},
    "PEAK": {"THRESHOLD": 12, "VO2MAX": 12, "TEMPO_Z3": 6, "HILL_REPS": -4},
    "TAPER": {"THRESHOLD": 4, "TEMPO_Z3": 0, "VO2MAX": -16, "HILL_REPS": -18},
    "RECOVERY": {"TEMPO_Z3": 0, "THRESHOLD": 0, "VO2MAX": -15, "HILL_REPS": -15},
}
_LONG_RACE_CHANGES = {"BUILD": {"TEMPO_Z3": 10, "VO2MAX": 4}, "PEAK": {"VO2MAX": 4, "HILL_REPS": -6}}  # 35 km or more
LONG_RACE_KM = 35.0
_SINCE = {"THRESHOLD": "days_since_threshold", "VO2MAX": "days_since_vo2max", "HILL_REPS": "days_since_hills",
          "SUSTAINED_CLIMB": "days_since_hills", "DOWNHILL_CONDITIONING": "days_since_hills",
          "TEMPO_Z3": "days_since_tempo"}


@dataclass
class SessionContext:
    """What the workouts need besides the plan. Built once per plan."""

    today: date
    cfg: EngineConfig
    zones: dict
    metrics: Sequence[dict]
    races: Sequence[RaceGoal]
    season: dict
    race_km: float
    recency: Dict[str, int]
    nudges: Dict[str, float]           # session preferences from the athlete's limiter (progression.py)
    last_hard_failed: bool
    intensity_high: bool               # too much hard running in the last 7 days for another high-intensity session
    test_due: Optional[str]
    modality: str
    treadmill: bool
    weather: Dict[str, Optional[dict]]  # ISO date -> forecast
    acclimation_pct: float
    hard_scale: float
    progression: Optional[dict]
    easy_pace: float                   # seconds per km
    longest_30d_km: float

    def phase(self, day: date) -> str:
        monday = (day - timedelta(days=day.weekday())).isoformat()
        week = next((w for w in self.season["weeks"] if w["start_date"] == monday), self.season["weeks"][-1])
        return week["phase"]


def _climbing_choices(ctx: SessionContext, day: date, bucket: str) -> Dict[str, float]:
    """Extra preference for sessions that suit a hilly course, where recent load allows them."""
    profile, row = ctx.season["target_race_course_profile"], ctx.metrics[-1]
    if bucket not in ("BUILD", "PEAK"):
        return {}
    out = {}
    if profile in ("UPHILL", "UNDULATING"):
        out["SUSTAINED_CLIMB"] = 14.0
    next_a = min(((r.race_date - day).days for r in ctx.races if r.priority.upper() == "A" and r.race_date > day), default=999)
    if (
        profile in ("DOWNHILL", "UNDULATING") and next_a > 14 and int(row.get("soreness") or 0) < 3
        and not is_loss_ramp_exceeded(row) and float(row.get("mech_acwr") or 1.0) < 1.25
    ):
        out["DOWNHILL_CONDITIONING"] = 14.0 if profile == "DOWNHILL" else 8.0
    return out


def choose_hard_session(ctx: SessionContext, day: date, minutes: int, recency: Dict[str, int]) -> Tuple[str, str]:
    """(workout type, why) for a hard day."""
    bucket = normalize_phase(ctx.phase(day))
    race_near = any(r.priority.upper() in ("A", "B") and 0 <= (r.race_date - day).days <= 14 for r in ctx.races)
    min_test = 33 if ctx.test_due == "ASSESSMENT_6M_MAS" else MIN_TEST_MIN
    if ctx.test_due and minutes >= min_test and bucket not in ("TAPER", "RECOVERY") and not race_near:
        return ctx.test_due, "A short test is due to keep your paces accurate."
    points = dict(_PREFERENCE[bucket])
    if ctx.race_km >= LONG_RACE_KM:
        points.update(_LONG_RACE_CHANGES.get(bucket, {}))
    points.update(_climbing_choices(ctx, day, bucket))
    if is_vert_ramp_exceeded(ctx.metrics[-1]):
        points.pop("HILL_REPS", None)
        points.pop("SUSTAINED_CLIMB", None)
    for kind in points:
        days = int(recency[_SINCE[kind]])
        points[kind] += min(MAX_RECENCY_BONUS, days) + float(ctx.nudges.get(kind, 0.0))
        if days <= SAME_WEEK_REPEAT_DAYS:
            points[kind] -= SAME_WEEK_REPEAT_PENALTY
    why = "Chosen for this phase and what you have done least recently."
    if ctx.last_hard_failed and day == ctx.today:
        points["VO2MAX"] -= 30
        points["THRESHOLD"] -= 20
        points["TEMPO_Z3"] += 8
        why = "A controlled session, because the last hard one went badly."
    elif ctx.intensity_high and day == ctx.today:
        points = {"TEMPO_Z3": 0.0}
        why = "Tempo rather than intervals: the last 7 days already held enough high intensity."
    return max(points, key=lambda k: (points[k], -HARD_TYPES.index(k))), why


def advance_recency(recency: Dict[str, int], done: str) -> Dict[str, int]:
    """Days since each kind of session, one day later, after `done`."""
    out = {k: min(30, int(v) + 1) if k.startswith("days_since") else v for k, v in recency.items()}
    reset = {
        "THRESHOLD": ("threshold",), "CALIBRATION_LTHR_30M": ("threshold",), "ASSESSMENT_3K_CS": ("threshold",),
        "VO2MAX": ("vo2max",), "ASSESSMENT_6M_MAS": ("vo2max",), "TEMPO_Z3": ("tempo",),
        "HILL_REPS": ("hills",), "SUSTAINED_CLIMB": ("hills",), "DOWNHILL_CONDITIONING": ("hills",),
        "EASY_STRIDES": ("strides",), LONG: ("long_run",), "CALIBRATION_AET_60M": ("long_run",),
        RACE: ("long_run", "high_intensity"),
    }.get(done, ())
    if done in HARD_TYPES + TEST_TYPES:
        reset += ("high_intensity",)
    for name in reset:
        out[f"days_since_{name}"] = 1
    out["days_since_hard_or_long"] = min(out["days_since_long_run"], out["days_since_high_intensity"])
    return out


def _in_post_race_hold(ctx: SessionContext, day: date) -> bool:
    row = ctx.metrics[-1] if ctx.metrics else {}
    if hard_sessions_held(LongRace.from_metrics(row, ctx.today), day):
        return True
    for r in ctx.races:
        if float(r.distance_km) >= POST_RACE_LONG_KM and hard_sessions_held(
            LongRace(r.race_date, gate_days(float(r.distance_km))), day
        ):
            return True
    return False


def _in_rtr_gate(ctx: SessionContext, day: date) -> bool:
    row = ctx.metrics[-1] if ctx.metrics else {}
    if not row.get("rtr_gate_active"):
        return False
    rtr_day = int(row.get("rtr_day") or 0)
    rtr_total = int(row.get("rtr_total_days") or 0)
    if rtr_total <= 0:
        return day == ctx.today
    offset = (day - ctx.today).days
    return 0 <= offset <= (rtr_total - rtr_day)


def calibration_slot_block_reason(
    ctx: SessionContext,
    day: date,
    item: dict,
    test_type: str,
    include_heat: bool = True,
    recent_metrics: Optional[Sequence[dict]] = None,
) -> Optional[str]:
    """Why `test_type` cannot run on `day`, or None when the slot is eligible."""
    t_type = str(test_type or "").upper()
    workout, full_min, _ = CALIBRATION_WORKOUTS.get(t_type, (None, 0, 0))
    if workout is None:
        return "Unsupported calibration test type."
    rule = resolve_day_constraint(ctx.cfg, day)
    if rule["role"] == "UNAVAILABLE":
        return "Unavailable day in weekly schedule."
    kind = item.get("kind")
    if kind == "RACE":
        return "Race day."
    if kind == "DONE":
        return "Already ran today."
    if kind == "REST":
        return item.get("reason") or "Planned rest day."
    code = item.get("code")
    if code not in ("NORMAL", "ALLOWANCE", "DAY_LIMIT"):
        return item.get("reason") or f"Protected day ({code})."
    if _in_post_race_hold(ctx, day):
        return "Post-race recovery hold is active."
    if _in_rtr_gate(ctx, day):
        return "Return-to-run ramp is active."
    phase_name = ctx.phase(day)
    if normalize_phase(phase_name) in ("TAPER", "RECOVERY"):
        return f"{phase_name} phase protects against calibration tests."
    day_cap = int(rule["max_duration_min"])
    limit_km = item.get("limit_km")
    pace = ctx.easy_pace * (HARD_PACE_MULT if workout == "CALIBRATION_LTHR_30M" else 1.0)
    limit_min = int(float(limit_km) * pace / 60.0) if (limit_km is not None and pace > 0) else full_min
    effective_cap_min = min(day_cap, limit_min)
    if day_cap < full_min:
        return f"Day duration cap ({day_cap}m) is below the {full_min}m test minimum."
    if limit_min < full_min:
        return f"Daily distance limit ({float(limit_km):.1f} km, ~{limit_min}m) is below the {full_min}m test minimum."
    if include_heat and _is_heat_deferred(ctx, day, workout):
        return "Heat guard: forecast exceeds 18.3°C WBGT or 1% heat penalty."
    if day == ctx.today and recent_metrics is not None and ctx.metrics:
        gate = evaluate_daily_gates(
            ctx.metrics[-1],
            list(recent_metrics),
            workout,
            ctx.cfg,
            target_race_distance_km=ctx.race_km,
            weather_info=ctx.weather.get(day.isoformat()),
            modality_override=ctx.modality,
            max_duration_cap_min=effective_cap_min,
            indoor_treadmill=ctx.treadmill,
            heat_acclimation_pct=ctx.acclimation_pct,
        )
        if gate["adapted_type"] != workout:
            reasons = [t for t in gate.get("triggers", []) if not t.startswith("All biometric")]
            return reasons[0] if reasons else "Today's readiness or safety gates downgraded this test."
    return None


def _calibration_on(ctx: SessionContext, day: date, item: dict) -> Optional[str]:
    """The test the athlete booked for this day, unless the day is protected."""
    booked = ctx.cfg.scheduled_calibration_test
    if not isinstance(booked, dict) or booked.get("scheduled_date") != day.isoformat():
        return None
    t_type = str(booked.get("test_type") or "").upper()
    if calibration_slot_block_reason(ctx, day, item, t_type, include_heat=False) is not None:
        return None
    return CALIBRATION_WORKOUTS[t_type][0]


def _day_type(ctx: SessionContext, item: dict, recency: Dict[str, int]) -> Tuple[str, str]:
    """(workout type, extra explanation) for one plan day."""
    day, kind, minutes = date.fromisoformat(item["date"]), item["kind"], int(item["minutes"])
    booked = _calibration_on(ctx, day, item)
    if booked:
        if _is_heat_deferred(ctx, day, booked):
            return EASY, "Heat guard: deferred calibration test to easy running to preserve validity."
        return booked, "The test you booked for this day."
    if kind in ("REST", "RACE", "LONG"):
        return {"REST": REST, "RACE": RACE, "LONG": LONG}[kind], ""
    if kind == "HARD":
        if recency["days_since_high_intensity"] < 2:
            return EASY, "Easy instead of hard: you ran hard yesterday."
        if minutes < MIN_HARD_MIN:
            return ("EASY_STRIDES", "Too short for a hard session, so strides keep some speed.") if minutes >= 20 else (EASY, "")
        hard_kind, why = choose_hard_session(ctx, day, minutes, recency)
        if _is_heat_deferred(ctx, day, hard_kind):
            return EASY, "Heat guard: deferred assessment to easy running to preserve validity."
        return hard_kind, why
    if item["code"] == "NORMAL" and minutes >= STRIDES_MIN and recency["days_since_strides"] >= STRIDES_EVERY_DAYS:
        return "EASY_STRIDES", "Short strides at the end keep your legs quick."
    return EASY, ""


def _heat_raw(ctx: SessionContext, day: date) -> Optional[dict]:
    weather = None if ctx.treadmill else ctx.weather.get(day.isoformat())
    if not weather or weather.get("temp_c") is None or weather.get("dew_point_c") is None:
        return None
    wind_ms = weather.get("wind_speed_ms")
    if wind_ms is None and weather.get("wind_kph") is not None:
        wind_ms = float(weather["wind_kph"]) / 3.6
    return compute_heat_adjustment(
        weather["temp_c"],
        weather["dew_point_c"],
        hr_fallback_threshold_c=ctx.cfg.heat_hr_fallback_threshold_c,
        heat_acclimation_pct=ctx.acclimation_pct,
        max_dampening_pct=ctx.cfg.max_heat_dampening_pct,
        hr_fallback_wbgt_c=ctx.cfg.heat_hr_fallback_wbgt_c,
        shortwave_radiation_wm2=weather.get("shortwave_radiation_wm2"),
        wind_speed_ms=wind_ms,
        indoor=False,
    )


def _is_heat_deferred(ctx: SessionContext, day: date, kind: str) -> bool:
    if kind not in HEAT_DEFERRED_ASSESSMENTS:
        return False
    found = _heat_raw(ctx, day)
    return bool(
        found
        and (
            float(found.get("wbgt_c") or 0.0) >= 18.3
            or float(found.get("pace_penalty_pct") or 0.0) > 1.0
        )
    )


def _heat(ctx: SessionContext, day: date, kind: str) -> Tuple[float, bool]:
    """(pace penalty %, run by heart rate instead of pace) from the forecast."""
    found = _heat_raw(ctx, day)
    if not found:
        return 0.0, False
    return float(found["pace_penalty_pct"]) * classify_intermittent_heat_scale(kind), bool(found["force_hr_fallback"])


def _trimmed_km(item: dict, workout: dict) -> float:
    """The day's distance after its hard part was cut because the last hard session went badly."""
    return float(item["km"]) * min(1.0, int(workout["duration_min"]) / max(1, int(item["minutes"])))


def build_workout(
    ctx: SessionContext,
    item: dict,
    kind: str,
    heat_override: Optional[Tuple[float, bool]] = None,
) -> dict:
    """The structured workout for a plan day, at the plan's distance."""
    day, km, minutes = date.fromisoformat(item["date"]), float(item["km"]), int(item["minutes"])
    target = minutes or None
    heat_pct, by_hr = heat_override if heat_override is not None else _heat(ctx, day, kind)
    phase, race_km, extra = ctx.phase(day), ctx.race_km, {}
    if kind == LONG:
        phase = "Base"  # steady: the plan does not pay for the faster finish the builder adds in later phases
        race_km = max(ULTRA_KM, race_km)  # the plan has set the length: lift the builder's shorter-race ceiling
    elif kind == RACE:
        race = next(r for r in ctx.races if r.race_date == day)
        race_km, minutes, target = float(race.distance_km), 360, None
        extra = {"race_name": race.name, "race_priority": race.priority,
                 "race_elevation_gain_m": float(race.elevation_gain_m or 0.0)}
    elif kind.startswith("CALIBRATION"):
        full_min = next(m for w, m, _ in CALIBRATION_WORKOUTS.values() if w == kind)
        day_cap = int(resolve_day_constraint(ctx.cfg, day)["max_duration_min"]) or full_min
        limit_km = item.get("limit_km")
        pace = ctx.easy_pace * (HARD_PACE_MULT if kind == "CALIBRATION_LTHR_30M" else 1.0)
        limit_min = int(float(limit_km) * pace / 60.0) if (limit_km is not None and pace > 0) else full_min
        minutes, target = min(full_min, day_cap, limit_min), None
    row = ctx.metrics[-1]
    out = build_structured_workout(
        kind, ctx.zones, modality="HR_ONLY" if by_hr else ctx.modality,
        current_ctl=float(row.get("run_ctl") or row.get("ctl") or 50.0),
        target_race_distance_km=race_km, macrocycle_phase=phase, heat_pace_penalty_pct=round(heat_pct, 2),
        max_duration_cap_min=max(20, minutes), target_minutes=target, indoor_treadmill=ctx.treadmill,
        enable_fueling_cues=ctx.cfg.enable_fueling_cues, course_profile=ctx.season["target_race_course_profile"],
        target_race_terrain=ctx.season["target_race_terrain"], progression_memory=ctx.progression,
        quality_tss_scale=ctx.hard_scale if day == ctx.today and kind in HARD_TYPES else 1.0, **extra,
    )
    if kind in (REST, RACE) or kind.startswith("CALIBRATION"):
        return out
    if kind == EASY and 0 < minutes < int(out["duration_min"]):
        wu = min(5, max(1, minutes // 4))
        main = max(1, minutes - wu)
        title = f"Easy run {round(km, 1):g} km"
        target_part = out["summary"].split("@ ", 1)[1] if "@ " in out["summary"] else "Z2"
        syntax = f"{title}\n- {wu}m Z1 HR\n- {main}m Z2 HR" if main else f"{title}\n- {minutes}m Z2 HR"
        out.update(
            title=title, duration_min=minutes, summary=f"{minutes} min steady @ {target_part}",
            intervals_icu_syntax=syntax, steps=parse_workout_steps(syntax, minutes),
        )
        return out
    if out["scaling"].get("quality_tss_applied"):
        km = _trimmed_km(item, out)
    short = minutes - int(out["duration_min"])
    if kind in HARD_TYPES and short >= SHORTFALL_MIN and not out["scaling"].get("quality_tss_applied"):
        syntax = out["intervals_icu_syntax"]
        summary = out["summary"]
        wu_match = _WARMUP.search(syntax)
        cd_match = _COOLDOWN.search(syntax)
        if wu_match:
            cur_wu = int(wu_match.group(2))
            cur_cd = int(cd_match.group(2)) if cd_match else 0
            add_wu = min(short, max(0, MAX_WARMUP_MIN - cur_wu))
            if cd_match:
                add_cd = min(short - add_wu, max(0, MAX_COOLDOWN_MIN - cur_cd))
            else:
                add_cd = 0
            extra = short - add_wu - add_cd
            if add_wu > 0:
                syntax = _WARMUP.sub(lambda m: f"{m[1]}{int(m[2]) + add_wu}{m[3]}", syntax, count=1)
                summary = re.sub(r"^(\d+)m WU", lambda m: f"{int(m[1]) + add_wu}m WU", summary)
            if add_cd > 0 and cd_match:
                syntax = _COOLDOWN.sub(lambda m: f"{m[1]}{int(m[2]) + add_cd}{m[3]}", syntax, count=1)
                summary = re.sub(r"(\d+)m CD", lambda m: f"{int(m[1]) + add_cd}m CD", summary)
            if extra > 0 and cd_match:
                syntax = re.sub(
                    r"\n\nCooldown\n- ",
                    f"\n\nAerobic Extension\n- {extra}m Z2 HR\n\nCooldown\n- ",
                    syntax,
                    count=1,
                )
                summary = re.sub(
                    r"\| (\d+m CD)",
                    lambda m: f"| {extra}m Z2 cruise | {m.group(1)}",
                    summary,
                    count=1,
                )
            elif extra > 0:
                syntax = f"{syntax}\n\nAerobic Extension\n- {extra}m Z2 HR"
                summary = f"{summary} | {extra}m Z2 cruise"
            if _SUMMARY_TOTAL.search(summary):
                summary = _SUMMARY_TOTAL.sub(f"(~{minutes} min)", summary)
            else:
                summary = f"{summary} (~{minutes} min)"
            out.update(intervals_icu_syntax=syntax, summary=summary, duration_min=minutes,
                       steps=parse_workout_steps(syntax, minutes))
    name = {EASY: "Easy run", LONG: "Long run", "EASY_STRIDES": "Easy run + strides"}.get(kind, out["title"])
    out["title"] = f"{name} {round(km, 1):g} km"
    return out


def today_adaptation(ctx: SessionContext, item: dict, recent: List[dict], chosen: Optional[str] = None) -> dict:
    """Today's prescription with its readiness, weather and gate details.

    `chosen` is a session the athlete picked by hand. It is checked against today's gates but not resized.
    """
    day = ctx.today
    race = next((r for r in ctx.races if r.race_date == day), None)
    kind, why = (chosen, "") if chosen else _day_type(ctx, item, ctx.recency)
    limit = int(resolve_day_constraint(ctx.cfg, day)["max_duration_min"]) or 180
    if not chosen and kind.startswith("CALIBRATION") and item.get("limit_km") is not None:
        pace_cal = ctx.easy_pace * (HARD_PACE_MULT if kind == "CALIBRATION_LTHR_30M" else 1.0)
        if pace_cal > 0:
            limit = min(limit, int(float(item["limit_km"]) * pace_cal / 60.0))
    race_args = {}
    if kind == RACE and race is not None:
        limit = 360
        race_args = {"race_name": race.name, "race_priority": race.priority,
                     "race_elevation_gain_m": float(race.elevation_gain_m or 0.0)}
    reason = "You chose this session yourself." if chosen else item["reason"]
    sized_by_plan = not chosen and kind != RACE and not kind.startswith("CALIBRATION")
    if sized_by_plan:
        gate = evaluate_daily_gates(
            ctx.metrics[-1], recent, kind, ctx.cfg,
            target_race_distance_km=ctx.race_km,
            weather_info=ctx.weather.get(day.isoformat()),
            modality_override=ctx.modality,
            max_duration_cap_min=limit,
            indoor_treadmill=ctx.treadmill,
            heat_acclimation_pct=ctx.acclimation_pct,
        )
        final = gate["adapted_type"]
        gate_row = ctx.metrics[-1] if ctx.metrics else {}
        protected_easy = bool(gate_row.get("post_race_recovery_active") or gate_row.get("rtr_gate_active"))
        if kind == LONG and final == EASY and not protected_easy:
            # The plan already keeps a long run inside the risk limits, so caution does not remove it.
            final, gate["status"] = LONG, "AS_PLANNED"
        elif kind.startswith("EASY") and final == EASY:
            final = kind
        if final != kind:
            why = ""
        size = item if final != REST else {**item, "km": 0.0, "minutes": 0}
        heat_adj = gate["weather_adjustment"]
        interval_heat_scale = classify_intermittent_heat_scale(final)
        effective_heat_penalty = (
            round(float(heat_adj["pace_penalty_pct"]) * interval_heat_scale, 2)
            if (not ctx.treadmill and heat_adj is not None)
            else 0.0
        )
        by_hr = bool(heat_adj["force_hr_fallback"]) if (not ctx.treadmill and heat_adj is not None) else False
        workout = build_workout(ctx, size, final, heat_override=(effective_heat_penalty, by_hr))
        triggers = list(gate["triggers"])
        append_workout_scaling_triggers(
            triggers, final, workout, heat_adj,
            gate["modality"], effective_heat_penalty, interval_heat_scale, ctx.treadmill,
        )
        km = _trimmed_km(size, workout) if workout["scaling"].get("quality_tss_applied") else float(size["km"])
        out = finalize_gate_dict(gate)
        out.update(adapted_type=final, workout=workout, distance_km=round(km, 1), triggers=triggers)
    else:
        out = evaluate_daily_adaptation(
            ctx.metrics[-1], recent, kind, ctx.zones, ctx.cfg,
            target_race_distance_km=float(race.distance_km) if race_args else ctx.race_km,
            macrocycle_phase=ctx.phase(day), weather_info=ctx.weather.get(day.isoformat()), modality_override=ctx.modality,
            max_duration_cap_min=limit, target_race_terrain=ctx.season["target_race_terrain"],
            course_profile=ctx.season["target_race_course_profile"], indoor_treadmill=ctx.treadmill,
            heat_acclimation_pct=ctx.acclimation_pct, quality_tss_scale=ctx.hard_scale if kind in HARD_TYPES else 1.0,
            progression_memory=ctx.progression,
            max_single_session_km=(
                round(max(MIN_RUN_KM, ctx.longest_30d_km * STEP_MULT), 2)
                if ctx.longest_30d_km > 0.0
                else MIN_SINGLE_RUN_CAP_KM
            ) if chosen else None,
            max_run_30d_km=ctx.longest_30d_km if chosen else None, **race_args,
        )
        out["distance_km"] = _distance(ctx, day, out["adapted_type"], out["workout"])
    out["triggers"] = [t for t in (reason, why) if t] + [
        t for t in out["triggers"] if not t.startswith("All biometric")]
    out["selection_rationale"] = {
        "selected_type": out["adapted_type"], "summary": reason, "why_this_session": why,
        "day_role": resolve_day_constraint(ctx.cfg, day)["role"], "max_duration_min": limit,
        "stimulus_recency": ctx.recency,
    }
    return out


def _distance(ctx: SessionContext, day: date, kind: str, workout: dict) -> float:
    """Distance of a session the plan did not size, using blended Z2/Z4 pace for hard workouts."""
    if kind == RACE:
        return round(next(float(r.distance_km) for r in ctx.races if r.race_date == day), 1)
    pace = ctx.easy_pace * (HARD_PACE_MULT if kind in HARD_TYPES or kind == "CALIBRATION_LTHR_30M" else 1.0)
    return 0.0 if kind == REST else round(int(workout["duration_min"]) * 60.0 / pace, 1)


def plan_schedule(ctx: SessionContext, plan: dict, today_item: dict) -> List[dict]:
    """The 14 days with their workouts. `today_item` is today's adaptation, already built."""
    out, recency = [], dict(ctx.recency)
    for i, item in enumerate(plan["days"]):
        day = date.fromisoformat(item["date"])
        rule = resolve_day_constraint(ctx.cfg, day)
        if i == 0:
            kind, workout, km = today_item["adapted_type"], today_item["workout"], today_item["distance_km"]
            note = item["reason"] if kind == "COMPLETED_RUN" else today_item["selection_rationale"]["summary"]
        else:
            kind, why = _day_type(ctx, item, recency)
            workout = build_workout(ctx, item, kind)
            km = _distance(ctx, day, kind, workout) if kind.startswith("CALIBRATION") else item["km"]
            note = " ".join(t for t in (item["reason"], why) if t)
        minutes = int(workout.get("duration_min") or 0)
        downgraded_from_hard = item["kind"] == "HARD" and kind not in HARD_TYPES + TEST_TYPES
        if downgraded_from_hard:
            load = round(km * plan["allowance"]["load_per_km"])
        else:
            load = round(item["load"] * km / item["km"]) if item["km"] else round(km * plan["allowance"]["load_per_km"])
        out.append({
            "day_offset": i, "date": item["date"], "weekday": day.strftime("%a"),
            "day_role": rule["role"], "is_date_override": bool(rule.get("is_override")),
            "macrocycle_phase": ctx.phase(day), "workout_type": kind, "title": workout["title"],
            "distance_km": round(km, 1), "duration_min": minutes,
            "load": load,
            "summary": workout["summary"], "intervals_icu_syntax": workout["intervals_icu_syntax"],
            "steps": workout.get("steps", []), "code": item["code"], "note": note, "risk_pct": item["risk_pct"],
        })
        recency = advance_recency(recency, kind)
        if kind in TEST_TYPES:
            ctx = replace(ctx, test_due=None)
    return out


def evaluate_calibration_slots(
    ctx: SessionContext,
    plan: dict,
    schedule: Sequence[dict],
    recent_metrics: Sequence[dict],
) -> dict:
    """Single-source calibration slot eligibility (Days 0..7) and booked-test verification."""
    days = plan.get("days") or []
    by_type: Dict[str, List[dict]] = {}
    for t_type in CALIBRATION_WORKOUTS:
        slots = []
        for item in days[:8]:
            day = date.fromisoformat(item["date"])
            rule = resolve_day_constraint(ctx.cfg, day)
            reason = calibration_slot_block_reason(
                ctx, day, item, t_type, include_heat=True, recent_metrics=recent_metrics,
            )
            slots.append({
                "date": item["date"],
                "weekday": day.strftime("%a"),
                "role": rule["role"],
                "plan_kind": item["kind"],
                "plan_code": item["code"],
                "eligible": reason is None,
                "block_reason": reason,
            })
        by_type[t_type] = slots

    booked_status = None
    booked = ctx.cfg.scheduled_calibration_test
    if isinstance(booked, dict) and booked.get("scheduled_date"):
        s_date = str(booked["scheduled_date"])[:10]
        t_type = str(booked.get("test_type") or "LTHR_30M").upper()
        expected = CALIBRATION_WORKOUTS.get(t_type, (None,))[0]
        plan_entry = next((d for d in days if d["date"] == s_date), None)
        sched_entry = next((s for s in schedule if s["date"] == s_date), None)
        if sched_entry is not None and expected is not None:
            active = sched_entry.get("workout_type") == expected
            deferred_reason = None
            if not active:
                if plan_entry is not None:
                    deferred_reason = calibration_slot_block_reason(
                        ctx, date.fromisoformat(s_date), plan_entry, t_type,
                        include_heat=True, recent_metrics=recent_metrics,
                    )
                if not deferred_reason:
                    deferred_reason = sched_entry.get("note") or "Deferred by schedule or readiness gates."
            booked_status = {
                "scheduled_date": s_date,
                "test_type": t_type,
                "active": active,
                "deferred": not active,
                "deferred_reason": deferred_reason,
            }
        else:
            booked_status = {
                "scheduled_date": s_date,
                "test_type": t_type,
                "active": True,
                "deferred": False,
                "deferred_reason": None,
            }
    return {"by_type": by_type, "booked": booked_status}
