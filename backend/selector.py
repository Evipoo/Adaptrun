import statistics
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple
from .config import EngineConfig, normalize_day_constraints, resolve_day_constraint
from .models import SanitizedActivity, VALID_RUN_SPORTS, name_has, EASY_NAME_TOKENS, STRICT_EASY_NAME_TOKENS, strip_phase_tag
from .injury_risk import evaluate_injury_risk, risk_tolerance_volume_params
from .long_run import WEEK_OVERSHOOT
from .planner import evaluate_daily_adaptation, normalize_phase
from .recovery import SUGGESTED_MULT

ALL_CANDIDATES = (
    "REST",
    "EASY_AEROBIC",
    "EASY_STRIDES",
    "MEDIUM_LONG_RUN",
    "TEMPO_Z3",
    "HILL_REPS",
    "SUSTAINED_CLIMB",
    "DOWNHILL_CONDITIONING",
    "THRESHOLD",
    "VO2MAX",
    "LONG_RUN",
    "RACE_PACE_LONG",
    "B2B_FATIGUE_RUN",
)

# Word-bounded keywords that mark a run as quality work when no time-in-zone data exists.
QUALITY_NAME_TOKENS = (
    "threshold",
    "vo2",
    "vo2max",
    "vo2 max",
    "interval",
    "hill",
    "fartlek",
    "speed",
    "speedwork",
    "race",
    "time trial",
    "sustained climb",
    "sustained road climb",
    "road climb",
    "downhill conditioning",
    "downhill eccentric",
)

SPEEDWORK_TYPES = {"THRESHOLD", "VO2MAX", "HILL_REPS", "TEMPO_Z3", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING"}
LONG_TYPES = {"LONG_RUN", "RACE_PACE_LONG"}
MIN_LONG_RUN_MIN = 45  # shortest Long Run the planner writes when a day target is set
# Shortest useful sessions, used to check that a week still has room for its Long Run (planning heuristics).
MIN_EASY_KM = 3.5
MIN_QUALITY_KM = 6.0
HARD_OR_LONG_TYPES = SPEEDWORK_TYPES | LONG_TYPES
HIGH_INTENSITY_TYPES = {"THRESHOLD", "VO2MAX", "HILL_REPS", "SUSTAINED_CLIMB"}
EASY_TYPES = {"EASY_AEROBIC", "EASY_STRIDES"}


def _classify_activity_zones_min(act: SanitizedActivity, zones_info: Optional[dict] = None) -> Tuple[float, float, float]:
    """
    Returns (low_min [Z1-Z2], mod_min [Z3], high_min [Z4-Z5]) for a running activity.
    Uses exact Intervals.icu time_in_zones_min when present; otherwise estimates from
    activity flags, HR, GAP, and name keywords.
    """
    if act.sport_type not in VALID_RUN_SPORTS or act.duration_min <= 0:
        return 0.0, 0.0, 0.0

    tiz = act.time_in_zones_min or {}
    tiz_total = sum(float(v or 0.0) for v in tiz.values()) if tiz else 0.0
    if tiz and not act.cadence_lock_flagged and tiz_total >= max(5.0, float(act.duration_min) * 0.50):
        low_m = float(tiz.get("Z1", 0.0) or 0.0) + float(tiz.get("Z2", 0.0) or 0.0)
        mod_m = float(tiz.get("Z3", 0.0) or 0.0)
        high_m = sum(
            float(tiz.get(zk, 0.0) or 0.0)
            for zk in ("Z4", "Z5", "Z5a", "Z5b", "Z5c", "Z6", "Z7")
        )
        return round(low_m, 2), round(mod_m, 2), round(high_m, 2)

    dur = float(act.duration_min)
    name_clean = strip_phase_tag(act.name).lower()
    cs_pace = float((zones_info or {}).get("cs_pace_sec_km") or 255.0)
    z_map = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    pace = act.gap_sec_km or act.avg_pace_sec_km

    easy_named = name_has(name_clean, *STRICT_EASY_NAME_TOKENS)
    if act.is_interval_or_race or (not easy_named and name_has(name_clean, *QUALITY_NAME_TOKENS)):
        return round(dur * 0.55, 2), round(dur * 0.10, 2), round(dur * 0.35, 2)
    if not easy_named and name_has(name_clean, "tempo", "marathon pace", "progressive"):
        return round(dur * 0.55, 2), round(dur * 0.35, 2), round(dur * 0.10, 2)
    if name_has(name_clean, "stride"):
        return round(dur * 0.90, 2), round(dur * 0.05, 2), round(dur * 0.05, 2)

    # Fallback to HR or GAP vs CS
    if act.avg_hr and not act.cadence_lock_flagged and "Z4" in z_map and "Z3" in z_map:
        if act.avg_hr >= z_map["Z4"]["hr_min"]:
            return round(dur * 0.45, 2), round(dur * 0.15, 2), round(dur * 0.40, 2)
        if act.avg_hr >= z_map["Z3"]["hr_min"]:
            return round(dur * 0.55, 2), round(dur * 0.35, 2), round(dur * 0.10, 2)
    elif pace and pace > 0:
        if pace <= cs_pace * 1.05:
            return round(dur * 0.45, 2), round(dur * 0.15, 2), round(dur * 0.40, 2)
        if pace <= cs_pace * 1.14:
            return round(dur * 0.55, 2), round(dur * 0.35, 2), round(dur * 0.10, 2)

    return round(dur * 0.95, 2), round(dur * 0.05, 2), 0.0


def _is_high_intensity_activity(act: SanitizedActivity, zones_info: Optional[dict] = None) -> bool:
    if act.sport_type not in VALID_RUN_SPORTS or act.duration_min < 12.0:
        return False
    _, _, high_m = _classify_activity_zones_min(act, zones_info)
    if high_m >= 8.0:
        return True
    name_clean = strip_phase_tag(act.name).lower()
    if act.is_interval_or_race or (not name_has(name_clean, *STRICT_EASY_NAME_TOKENS) and name_has(name_clean, *QUALITY_NAME_TOKENS)):
        return True
    return False


def compute_dynamic_long_run_threshold(
    prior_runs: List[SanitizedActivity],
    target_day: date,
    fallback_min: float = 75.0,
) -> float:
    """
    Computes an athlete-relative 90-day Long Run duration threshold (v4.3):
    max(65.0, min(120.0, 1.35 * median_90d_run_duration_min)).
    Falls back to 75.0 min when fewer than 5 runs (>= 15 min) exist in the 90-day window.
    """
    cutoff = target_day - timedelta(days=90)
    durs = [
        float(a.duration_min)
        for a in prior_runs
        if a.sport_type in VALID_RUN_SPORTS
        and cutoff <= a.activity_date < target_day
        and a.duration_min >= 15.0
    ]
    if len(durs) < 5:
        return round(float(fallback_min), 1)
    return round(max(65.0, min(120.0, 1.35 * statistics.median(durs))), 1)


def _is_long_run_activity(act: SanitizedActivity, min_duration_min: float = 75.0) -> bool:
    if act.sport_type not in VALID_RUN_SPORTS:
        return False
    name_clean = strip_phase_tag(act.name).lower()
    if name_has(name_clean, "medium-long", "medium long", "mlr") and act.duration_min < 85.0:
        return False
    is_explicit_long = name_has(name_clean, "long", "b2b", "back-to-back", "marathon", "ultra")
    is_midweek_quality = (
        not is_explicit_long
        and (
            act.is_interval_or_race
            or name_has(
                name_clean,
                "threshold", "vo2", "vo2max", "vo2 max", "interval",
                "hill", "climb", "climbing", "tempo", "downhill", "speedwork", "fartlek",
            )
        )
    )
    if is_midweek_quality:
        return act.duration_min >= max(95.0, float(min_duration_min) * 1.35)
    km_thresh = round(max(12.0, (float(min_duration_min) / 75.0) * 14.0), 1)
    return act.duration_min >= float(min_duration_min) or act.distance_km >= km_thresh


def _is_mlr_activity(
    act: SanitizedActivity,
    long_run_threshold_min: float = 75.0,
    zones_info: Optional[dict] = None,
) -> bool:
    """Identifies a midweek Medium-Long Run (60-80m steady aerobic Z2 or explicitly named MLR)."""
    if act.sport_type not in VALID_RUN_SPORTS or act.duration_min < 55.0:
        return False
    name_clean = strip_phase_tag(act.name).lower()
    if name_has(name_clean, "medium-long", "medium long", "mlr"):
        return True
    if 60.0 <= float(act.duration_min) <= 82.0:
        if _is_long_run_activity(act, min_duration_min=long_run_threshold_min):
            return False
        if _is_high_intensity_activity(act, zones_info):
            return False
        if not name_has(name_clean, *STRICT_EASY_NAME_TOKENS) and name_has(name_clean, "tempo"):
            return False
        return True
    return False


def _compute_tid_window(
    activities: List[SanitizedActivity],
    ref_day: date,
    window_days: int,
    zones_info: Optional[dict] = None,
) -> dict:
    cutoff = ref_day - timedelta(days=window_days)
    low_m = mod_m = high_m = 0.0
    for a in activities:
        if cutoff <= a.activity_date < ref_day and a.sport_type in VALID_RUN_SPORTS:
            l_m, m_m, h_m = _classify_activity_zones_min(a, zones_info)
            low_m += l_m
            mod_m += m_m
            high_m += h_m
    total = low_m + mod_m + high_m
    if total <= 0.0:
        return {"low_pct": 100.0, "mod_pct": 0.0, "high_pct": 0.0, "total_run_min": 0.0}
    return {
        "low_pct": round((low_m / total) * 100.0, 1),
        "mod_pct": round((mod_m / total) * 100.0, 1),
        "high_pct": round((high_m / total) * 100.0, 1),
        "total_run_min": round(total, 1),
    }


def _is_week_b2b_eligible(
    cfg: EngineConfig,
    week_target_km: Optional[float],
    target_race_distance_km: Optional[float] = None,
    macrocycle_phase: Optional[str] = None,
    prev_week_phase: Optional[str] = None,
) -> bool:
    """Returns True when the week satisfies race-distance, phase, Build-W1, and minimum-volume gates for B2B_FATIGUE_RUN."""
    b2b_min_wk_km = float(getattr(cfg, "b2b_min_weekly_km", 60.0))
    if week_target_km is None or float(week_target_km) < b2b_min_wk_km:
        return False
    if target_race_distance_km is None or float(target_race_distance_km) < 55.0:
        return False
    if macrocycle_phase is not None:
        phase_bucket, is_deload = normalize_phase(macrocycle_phase)
        if phase_bucket not in ("BUILD", "PEAK") or is_deload:
            return False
        if phase_bucket == "BUILD" and prev_week_phase:
            prev_bucket, _ = normalize_phase(prev_week_phase)
            if prev_bucket == "BASE":
                return False
    return True


def compute_week_progress(
    target_day: date,
    sanitized_activities: List[SanitizedActivity],
    cfg: EngineConfig,
    week_target_km: Optional[float] = None,
    completed_km_override: Optional[float] = None,
    week_target_vert_m: Optional[float] = None,
    week_target_loss_m: Optional[float] = None,
    target_race_distance_km: Optional[float] = None,
    macrocycle_phase: Optional[str] = None,
    prev_week_phase: Optional[str] = None,
) -> dict:
    """Computes Monday-Sunday intra-week running volume & vertical budget and remaining runnable days."""
    week_monday = target_day - timedelta(days=target_day.weekday())
    week_runs = [
        a for a in sanitized_activities
        if a.sport_type in VALID_RUN_SPORTS and week_monday <= a.activity_date < target_day
    ]
    if completed_km_override is not None:
        completed_km = max(0.0, float(completed_km_override))
    else:
        completed_km = sum(float(a.distance_km or 0.0) for a in week_runs)
    completed_vert_m = round(sum(float(a.elevation_gain_m or 0.0) for a in week_runs), 0)
    completed_loss_m = round(sum(float(a.elevation_loss_m or 0.0) for a in week_runs), 0)

    tgt = float(week_target_km) if (week_target_km is not None and float(week_target_km) > 0) else None
    b2b_week_eligible = _is_week_b2b_eligible(
        cfg,
        week_target_km=tgt,
        target_race_distance_km=target_race_distance_km,
        macrocycle_phase=macrocycle_phase,
        prev_week_phase=prev_week_phase,
    )

    remaining_roles: List[str] = []
    remaining_slot_caps: List[dict] = []
    for dow_i in range(target_day.weekday(), 7):
        day_d = week_monday + timedelta(days=dow_i)
        dc = resolve_day_constraint(cfg, day_d)
        if dc["role"] != "UNAVAILABLE" and int(dc["max_duration_min"]) > 0:
            role_tag = dc["role"]
            if b2b_week_eligible and role_tag in ("AUTO", "PIN_LONG_RUN") and int(dc["max_duration_min"]) >= 70:
                prev_dc = resolve_day_constraint(cfg, day_d - timedelta(days=1))
                next_dc = resolve_day_constraint(cfg, day_d + timedelta(days=1))
                if (
                    prev_dc["role"] == "PIN_LONG_RUN"
                    and int(prev_dc["max_duration_min"]) >= 60
                    and next_dc["role"] != "PIN_SPEEDWORK"
                ):
                    role_tag = "B2B_SLOT"
            remaining_roles.append(role_tag)
            remaining_slot_caps.append({"role": role_tag, "max_duration_min": int(dc["max_duration_min"])})

    completed_tss_by_day: Dict[date, float] = {}
    for a in week_runs:
        completed_tss_by_day[a.activity_date] = completed_tss_by_day.get(a.activity_date, 0.0) + float(a.sanitized_tss or 0.0)
    completed_tss_days = [
        round(completed_tss_by_day.get(week_monday + timedelta(days=dow_i), 0.0), 1)
        for dow_i in range(target_day.weekday())
    ]

    rem_km = max(0.0, tgt - completed_km) if tgt is not None else None
    pct = round(min(200.0, (completed_km / tgt) * 100.0), 1) if (tgt is not None and tgt > 0) else 0.0
    tgt_v = int(round(float(week_target_vert_m))) if (week_target_vert_m is not None and float(week_target_vert_m) > 0) else 0
    tgt_l = int(round(float(week_target_loss_m))) if (week_target_loss_m is not None and float(week_target_loss_m) > 0) else 0
    return {
        "week_start": week_monday.isoformat(),
        "completed_km": round(completed_km, 1),
        "target_km": round(tgt, 1) if tgt is not None else None,
        "remaining_km": round(rem_km, 1) if rem_km is not None else None,
        "completed_vert_m": int(completed_vert_m),
        "target_vert_m": tgt_v,
        "completed_loss_m": int(completed_loss_m),
        "target_loss_m": tgt_l,
        "remaining_run_days": len(remaining_roles),
        "remaining_roles": remaining_roles,
        "remaining_slot_caps": remaining_slot_caps,
        "completed_tss_days": completed_tss_days,
        "b2b_week_eligible": bool(b2b_week_eligible),
        "b2b_reserved": bool("B2B_SLOT" in remaining_roles),
        "pct_complete": pct,
    }


def effective_single_session_cap_km(max_run_30d_km: float, cfg: EngineConfig) -> float:
    """Compute Frandsen (2025) 30d single-session cap coupled to active risk_tolerance."""
    spike_pct = float(getattr(cfg, "single_session_spike_pct", 0.15))
    spike_min_km = float(getattr(cfg, "single_session_spike_min_km", 10.0))
    rt_ratio = float(risk_tolerance_volume_params(getattr(cfg, "risk_tolerance", "NORMAL"))["frandsen_max_ratio"])
    cfg_ratio = 1.0 + spike_pct
    if rt_ratio < 1.15:
        eff_ratio = min(cfg_ratio, rt_ratio)
    elif rt_ratio > 1.15 and abs(spike_pct - 0.15) < 1e-6:
        eff_ratio = rt_ratio
    else:
        eff_ratio = cfg_ratio
    return round(max(spike_min_km, max(0.0, float(max_run_30d_km)) * eff_ratio), 2)


def _slot_archetype_weight_and_share(role_or_type: str) -> Tuple[float, float, str]:
    rt = str(role_or_type or "AUTO").upper()
    if rt in LONG_TYPES or rt == "PIN_LONG_RUN":
        return 0.32, 0.38, "LONG"
    if rt in ("B2B_FATIGUE_RUN", "B2B_SLOT"):
        return 0.24, 0.28, "B2B"
    if rt == "MEDIUM_LONG_RUN":
        return 0.22, 0.28, "MLR"
    if rt in SPEEDWORK_TYPES or rt == "PIN_SPEEDWORK":
        return 0.20, 0.26, "SPEED"
    if rt == "AUTO":
        return 0.16, 0.26, "EASY"
    return 0.14, 0.26, "EASY"


def _projected_monotony_7d(tss_days: List[float]) -> float:
    padded = (list(tss_days) + [0.0] * 7)[:7]
    if sum(1 for x in padded if x > 0.0) < 3:
        return 0.0
    sd = statistics.stdev(padded)
    return min(10.0, statistics.mean(padded) / max(sd, 1.0))


def allocate_week_volume_plan(
    week_target_km: float,
    remaining_slots: List[dict],
    *,
    completed_km: float = 0.0,
    completed_tss_days: Tuple[float, ...] = (),
    max_run_30d_km: Optional[float] = None,
    cfg: Optional[EngineConfig] = None,
    z2_pace_sec_km: float = 330.0,
    today_type: Optional[str] = None,
) -> dict:
    """Distribute remaining weekly km within time/Frandsen caps and Foster Monotony <= 1.48."""
    eff_cfg = cfg if cfg is not None else EngineConfig()
    tgt = max(0.0, float(week_target_km))
    rem_km = max(0.0, tgt - max(0.0, float(completed_km)))
    pace_sec = max(180.0, float(z2_pace_sec_km or 330.0))

    if not remaining_slots or rem_km <= 0.0:
        return {
            "day_km_list": [0.0 for _ in (remaining_slots or [])],
            "projected_monotony_7d": round(_projected_monotony_7d(list(completed_tss_days)), 2),
            "frandsen_cap_km": None,
            "redistributed_km": 0.0,
            "monotony_adjusted": False,
        }

    frandsen_cap_km: Optional[float] = None
    has_prior_max = max_run_30d_km is not None and float(max_run_30d_km) > 0.0
    if has_prior_max:
        frandsen_cap_km = effective_single_session_cap_km(float(max_run_30d_km), eff_cfg)

    weights: List[float] = []
    caps: List[float] = []
    kinds: List[str] = []
    for i, slot in enumerate(remaining_slots):
        label = today_type if (i == 0 and today_type) else slot.get("role", "AUTO")
        w, max_share, kind = _slot_archetype_weight_and_share(label)
        dur_min = max(0.0, float(slot.get("max_duration_min", 60.0)))
        max_dur_km = (dur_min * 60.0) / pace_sec
        cap = min(tgt * max_share, max_dur_km)
        if frandsen_cap_km is not None:
            if kind in ("LONG", "B2B"):
                cap = min(cap, frandsen_cap_km)
            elif float(max_run_30d_km) >= 10.0:
                sub_cap = max(min(max_dur_km, 6.0), 0.95 * float(max_run_30d_km))
                cap = min(cap, sub_cap)
        weights.append(w)
        caps.append(max(0.0, cap))
        kinds.append(kind)

    total_w = sum(weights)
    if total_w <= 0.0:
        return {
            "day_km_list": [0.0 for _ in remaining_slots],
            "projected_monotony_7d": round(_projected_monotony_7d(list(completed_tss_days)), 2),
            "frandsen_cap_km": frandsen_cap_km,
            "redistributed_km": 0.0,
            "monotony_adjusted": False,
        }

    allocs = [min(caps[i], rem_km * (weights[i] / total_w)) for i in range(len(remaining_slots))]

    # Overflow redistribution: push Long Run / capped excess onto non-long slots with headroom first
    shortfall = rem_km - sum(allocs)
    redistributed_km = 0.0
    if shortfall > 0.05:
        for group_filter in (lambda k: k not in ("LONG", "B2B"), lambda k: True):
            for _ in range(4):
                shortfall = rem_km - sum(allocs)
                if shortfall <= 0.05:
                    break
                eligible = [i for i in range(len(allocs)) if group_filter(kinds[i]) and (caps[i] - allocs[i]) > 0.05]
                if not eligible:
                    break
                total_headroom = sum(caps[i] - allocs[i] for i in eligible)
                add_pool = min(shortfall, total_headroom)
                for i in eligible:
                    share = (caps[i] - allocs[i]) / max(total_headroom, 1e-9)
                    delta = min(caps[i] - allocs[i], add_pool * share)
                    allocs[i] += delta
                    redistributed_km += delta

    # Foster Monotony <= 1.48 undulation shaping (maximize variance safely within caps)
    def _est_tss_vec(vals: List[float]) -> List[float]:
        pace_min = pace_sec / 60.0
        planned = [
            vals[i] * pace_min * (1.15 if kinds[i] == "SPEED" else 0.85)
            for i in range(len(vals))
        ]
        return list(completed_tss_days) + planned

    mon = _projected_monotony_7d(_est_tss_vec(allocs))
    monotony_adjusted = False
    # The plan is rebuilt daily. Trimming today would defer volume to the weekend every day, and topping
    # it up would starve the long run, so shaping only moves volume between later days.
    fixed = {0} if today_type else set()
    if mon > 1.48 and len(allocs) >= 2:
        for _ in range(16):
            if mon <= 1.48:
                break
            donors = [
                i for i in range(len(allocs))
                if kinds[i] not in ("LONG", "B2B") and allocs[i] > 4.0
                and i not in fixed
            ]
            if not donors:
                break
            donors.sort(key=lambda i: (allocs[i], i))
            d_idx = donors[0]
            receivers = [
                i for i in range(len(allocs))
                if i != d_idx and (caps[i] - allocs[i]) > 0.25
                # Lower monotony must not be bought with a bigger long run.
                and kinds[i] not in ("LONG", "B2B") and i not in fixed
            ]
            if not receivers:
                break
            receivers.sort(key=lambda i: (-allocs[i], 0 if kinds[i] == "MLR" else 1, i))
            r_idx = receivers[0]
            shift = min(1.5, allocs[d_idx] - 3.5, caps[r_idx] - allocs[r_idx])
            if shift <= 0.1:
                break
            allocs[d_idx] -= shift
            allocs[r_idx] += shift
            monotony_adjusted = True
            mon = _projected_monotony_7d(_est_tss_vec(allocs))

    return {
        "day_km_list": [round(x, 1) for x in allocs],
        "projected_monotony_7d": round(mon, 2),
        "frandsen_cap_km": frandsen_cap_km,
        "redistributed_km": round(redistributed_km, 1),
        "monotony_adjusted": monotony_adjusted,
    }


def max_session_week_share(wtype: str) -> float:
    """Largest share of the weekly target one session may take."""
    if wtype in LONG_TYPES:
        return 0.38
    return 0.28 if wtype == "B2B_FATIGUE_RUN" else 0.26


def allocate_day_target_km(
    chosen_type: str,
    week_progress: Optional[dict],
    *,
    max_run_30d_km: Optional[float] = None,
    cfg: Optional[EngineConfig] = None,
    z2_pace_sec_km: float = 330.0,
) -> Optional[float]:
    """
    Allocates today's target running distance (km) from the remaining Monday-Sunday weekly budget.
    Preserves ADR-0009 planned `long_run_km` verbatim when set; delegates to the monotony-aware,
    Frandsen-efficient 7-day allocator (`allocate_week_volume_plan`) when `remaining_slot_caps`
    is present on `week_progress`.
    """
    wt = (chosen_type or "REST").upper()
    if wt in ("REST", "RACE_EXECUTION") or not week_progress or not week_progress.get("target_km"):
        return None
    week_tgt = float(week_progress["target_km"])
    rem_km = max(0.0, float(week_progress.get("remaining_km") or 0.0))
    rem_roles = list(week_progress.get("remaining_roles") or [])
    planned_long_km = float(week_progress.get("long_run_km") or 0.0)
    if wt in LONG_TYPES and planned_long_km > 0.0:
        return round(planned_long_km, 1)

    future_roles = rem_roles[1:]
    slot_caps = list(week_progress.get("remaining_slot_caps") or [])
    if week_progress.get("long_run_pending"):
        rem_km = max(0.0, rem_km - planned_long_km)
        reserved = next((r for r in ("PIN_LONG_RUN", "AUTO") if r in future_roles), None)
        if reserved:
            future_roles.remove(reserved)
            if slot_caps:
                for idx_c in range(1, len(slot_caps)):
                    if slot_caps[idx_c].get("role") == reserved:
                        slot_caps.pop(idx_c)
                        break

    if wt in LONG_TYPES:
        my_w = 0.32
        max_share = 0.38
    elif wt == "B2B_FATIGUE_RUN":
        my_w = 0.24
        max_share = 0.28
    elif wt == "MEDIUM_LONG_RUN":
        my_w = 0.22
        max_share = 0.26
    elif wt in SPEEDWORK_TYPES:
        my_w = 0.20
        max_share = 0.22
    else:
        my_w = 0.14
        max_share = 0.22

    max_safe_km = week_tgt * max_share
    min_floor_km = 6.0 if (wt in LONG_TYPES or wt in ("B2B_FATIGUE_RUN", "MEDIUM_LONG_RUN")) else 3.5
    if rem_km <= min_floor_km:
        return round(max(3.0, rem_km) if rem_km > 0 else 3.0, 1)

    if slot_caps:
        eff_completed_km = max(0.0, week_tgt - rem_km)
        plan = allocate_week_volume_plan(
            week_target_km=week_tgt,
            remaining_slots=slot_caps,
            completed_km=eff_completed_km,
            completed_tss_days=tuple(week_progress.get("completed_tss_days") or ()),
            max_run_30d_km=max_run_30d_km,
            cfg=cfg,
            z2_pace_sec_km=z2_pace_sec_km,
            today_type=wt,
        )
        if plan["day_km_list"]:
            raw_alloc = float(plan["day_km_list"][0])
            eff_max_safe = week_tgt * max_session_week_share(wt)
            return round(max(min_floor_km, min(eff_max_safe, raw_alloc)), 1)

    role_weight_map = {
        "PIN_LONG_RUN": 0.32,
        "B2B_SLOT": 0.24,
        "PIN_SPEEDWORK": 0.20,
        "AUTO": 0.16,
        "PIN_EASY": 0.14,
    }
    future_weights = [role_weight_map.get(r, 0.15) for r in future_roles]
    total_w = my_w + sum(future_weights)
    if total_w <= 0:
        return None

    raw_km = rem_km * (my_w / total_w)
    alloc = max(min_floor_km, min(max_safe_km, raw_km))
    return round(alloc, 1)


def crowds_out_long_run(extra_km: float, week_progress: dict) -> bool:
    """True when adding `extra_km` today, on top of the reserved long run and the shortest version of the
    remaining sessions, would take the week past 105% of its target (ADR-0009 section 3)."""
    target = week_progress.get("target_km")
    if not target or not week_progress.get("long_run_pending"):
        return False
    future = [r for r in (week_progress.get("remaining_roles") or [])[1:] if r not in ("UNAVAILABLE", "PIN_LONG_RUN")]
    shortest = sum(MIN_QUALITY_KM if r == "PIN_SPEEDWORK" else MIN_EASY_KM for r in future)
    total = float(week_progress.get("completed_km") or 0.0) + extra_km + float(week_progress["long_run_km"]) + shortest
    return total > WEEK_OVERSHOOT * float(target)


def cap_recovery_long_run_km(
    wtype: str, day_target_km: Optional[float], recovery_cap_km: Optional[float]
) -> Optional[float]:
    """Shortens a Long Run scheduled inside a planned recovery period."""
    if wtype != "LONG_RUN" or recovery_cap_km is None:
        return day_target_km
    return recovery_cap_km if day_target_km is None else min(day_target_km, recovery_cap_km)


def compute_athlete_state_vector(
    target_day: date,
    daily_metrics: List[dict],
    sanitized_activities: List[SanitizedActivity],
    zones_info: Optional[dict],
    cfg: EngineConfig,
    adaptive_deload: Optional[dict] = None,
    week_target_km: Optional[float] = None,
    week_target_vert_m: Optional[float] = None,
    week_target_loss_m: Optional[float] = None,
    target_race_distance_km: Optional[float] = None,
    macrocycle_phase: Optional[str] = None,
    prev_week_phase: Optional[str] = None,
) -> dict:
    """
    Computes the full stimulus-history, rolling TID (7d/14d), fatigue, and compliance
    state vector strictly prior to `target_day` to drive autonomous workout selection.
    """
    prior_runs = [
        a for a in sanitized_activities
        if a.sport_type in VALID_RUN_SPORTS and a.activity_date < target_day and a.duration_min > 0
    ]

    def days_since(predicate) -> int:
        dates = [a.activity_date for a in prior_runs if predicate(a)]
        if not dates:
            return 30
        return min(30, max(1, (target_day - max(dates)).days))

    long_run_thresh_min = compute_dynamic_long_run_threshold(prior_runs, target_day)
    d_long = days_since(lambda a: _is_long_run_activity(a, min_duration_min=long_run_thresh_min))
    d_mlr = days_since(lambda a: _is_mlr_activity(a, long_run_threshold_min=long_run_thresh_min, zones_info=zones_info))
    d_thr = days_since(lambda a: name_has(a.name, "threshold") or (a.is_interval_or_race and not name_has(a.name, "vo2", "vo2max", "vo2 max", "hill")))
    d_vo2 = days_since(lambda a: name_has(a.name, "vo2", "vo2max", "vo2 max") or (not a.cadence_lock_flagged and (a.time_in_zones_min or {}).get("Z5", 0.0) >= 6.0))
    d_hills = days_since(lambda a: name_has(a.name, "hill", "climb", "climbing", "descent", "downhill"))
    d_tempo = days_since(
        lambda a: (
            (not name_has(strip_phase_tag(a.name).lower(), *STRICT_EASY_NAME_TOKENS) and name_has(strip_phase_tag(a.name).lower(), "tempo"))
            or (not a.cadence_lock_flagged and (a.time_in_zones_min or {}).get("Z3", 0.0) >= 15.0)
        )
    )
    d_high = min(days_since(lambda a: _is_high_intensity_activity(a, zones_info)), d_tempo)
    d_strides = days_since(lambda a: name_has(a.name, "stride"))

    run_dates = {a.activity_date for a in prior_runs}
    d_rest = 30
    for back in range(1, 31):
        if (target_day - timedelta(days=back)) not in run_dates:
            d_rest = back
            break

    tid_7d = _compute_tid_window(prior_runs, target_day, 7, zones_info)
    tid_14d = _compute_tid_window(prior_runs, target_day, 14, zones_info)

    # Check if the most recent quality session (within last 10 days) failed compliance or had RPE excess >= 2
    last_quality_failed = False
    recent_q_dates = sorted(
        {a.activity_date for a in prior_runs if _is_high_intensity_activity(a, zones_info) and (target_day - a.activity_date).days <= 10},
        reverse=True,
    )
    if recent_q_dates:
        latest_q_date = recent_q_dates[0]
        latest_q_acts = [a for a in prior_runs if a.activity_date == latest_q_date]
        if any(a.failed_workout or (a.rpe is not None and a.expected_rpe is not None and (a.rpe - a.expected_rpe) >= 2.0) for a in latest_q_acts):
            last_quality_failed = True
        else:
            q_iso = latest_q_date.isoformat()
            for m in reversed(daily_metrics[-14:]):
                if m.get("date") == q_iso and (m.get("auto_failed_workout") or m.get("negative_outcome")):
                    last_quality_failed = True
                    break

    max_run_30d_km = round(
        max(
            (
                float(a.distance_km or 0.0)
                for a in sanitized_activities
                if a.sport_type in VALID_RUN_SPORTS
                and a.activity_date < target_day
                and 1 <= (target_day - a.activity_date).days <= 30
            ),
            default=0.0,
        ),
        2,
    )

    yesterday_date = target_day - timedelta(days=1)
    yesterday_run_km = round(
        sum(
            float(a.distance_km or 0.0)
            for a in sanitized_activities
            if a.sport_type in VALID_RUN_SPORTS and a.activity_date == yesterday_date
        ),
        2,
    )

    week_prog = compute_week_progress(
        target_day, sanitized_activities, cfg,
        week_target_km=week_target_km,
        week_target_vert_m=week_target_vert_m,
        week_target_loss_m=week_target_loss_m,
        target_race_distance_km=target_race_distance_km,
        macrocycle_phase=macrocycle_phase,
        prev_week_phase=prev_week_phase,
    )
    tgt_iso = target_day.isoformat()
    upto_m = [m for m in (daily_metrics or []) if str(m.get("date") or "")[:10] <= tgt_iso]
    latest_m = upto_m[-1] if upto_m else (daily_metrics[-1] if daily_metrics else {})
    return {
        "target_day": target_day.isoformat(),
        "max_run_30d_km": max_run_30d_km,
        "yesterday_run_km": yesterday_run_km,
        "prev_week_phase": prev_week_phase,
        "week_progress": week_prog,
        "stimulus_recency": {
            "days_since_long_run": d_long,
            "days_since_mlr": d_mlr,
            "long_run_threshold_min": long_run_thresh_min,
            "days_since_high_intensity": d_high,
            "days_since_threshold": d_thr,
            "days_since_vo2max": d_vo2,
            "days_since_hills": d_hills,
            "days_since_tempo": d_tempo,
            "days_since_strides": d_strides,
            "days_since_hard_or_long": min(d_long, d_high),
            "days_since_rest": d_rest,
        },
        "tid_7d": tid_7d,
        "tid_14d": tid_14d,
        "fatigue_context": {
            "hrv_z": latest_m.get("hrv_z", 0.0),
            "hrv_cv": latest_m.get("hrv_cv", 0.0),
            "rhr_z": latest_m.get("rhr_z", 0.0),
            "sleep_hours": latest_m.get("sleep_hours"),
            "sys_acwr": latest_m.get("sys_acwr", 1.0),
            "mech_acwr": latest_m.get("mech_acwr", 1.0),
            "ctl": latest_m.get("ctl", 50.0),
            "heavy_strength_yesterday": bool(latest_m.get("heavy_strength_yesterday", False)),
            "pa_hr_valid_pct": latest_m.get("pa_hr_valid_pct"),
            "rtr_gate_active": bool(latest_m.get("rtr_gate_active", False)),
            "state_tag": latest_m.get("state_tag", "NORMAL"),
            "adaptive_deload_recommended": bool((adaptive_deload or {}).get("recommended", False)),
            "last_quality_failed": last_quality_failed,
        },
    }


def _evaluate_readiness_level(today_metrics: dict, recent_metrics: List[dict], cfg: EngineConfig) -> Tuple[int, float, List[str]]:
    """
    Lightweight readiness pre-check sharing `evaluate_injury_risk` with planner.py
    so the candidate scorer knows whether today is Green (0), Caution (1), or Red (2)
    along with the continuous 7-day injury risk percentage.
    """
    risk_eval = evaluate_injury_risk(today_metrics, recent_metrics, cfg)
    return int(risk_eval["severity"]), float(risk_eval["risk_pct"]), list(risk_eval["notes"])


def _has_autonomic_or_medical_strain(today_metrics: dict, recent_metrics: List[dict], cfg: EngineConfig) -> bool:
    """
    Returns True if any autonomic, sleep, subjective distress, Pa:Hr drift, or medical tag
    trigger is active — distinguishing true systemic/autonomic fatigue from expected
    post-long-run acute load spikes on Back-to-Back Day 2.
    """
    if today_metrics.get("state_tag", "NORMAL") in ("INJURY", "ILLNESS"):
        return True
    hrv_z = float(today_metrics.get("hrv_z", 0.0))
    hrv_cv = float(today_metrics.get("hrv_cv", 0.0))
    rhr_z = float(today_metrics.get("rhr_z", 0.0))
    if hrv_z <= cfg.hrv_z_downgrade:
        return True
    if hrv_cv >= cfg.hrv_cv_alert and hrv_z < 0:
        return True
    if rhr_z >= cfg.rhr_z_alert:
        return True
    sleep_h = today_metrics.get("sleep_hours")
    if sleep_h is not None and sleep_h < cfg.sleep_downgrade_hours:
        return True
    recent_pahr = [m["pa_hr_valid_pct"] for m in recent_metrics[-3:] if m.get("pa_hr_valid_pct") is not None]
    if recent_pahr and max(recent_pahr) > cfg.pa_hr_decoupling_alert:
        return True
    if not recent_pahr and today_metrics.get("cardiac_cost_elevated"):
        return True
    for k in ("soreness", "fatigue", "feel", "mood"):
        if today_metrics.get(k) is not None and int(today_metrics[k]) >= 4:
            return True
    sq_val = today_metrics.get("sleep_quality")
    if sq_val is not None and int(sq_val) >= 4:
        return True
    return False


def evaluate_day_candidates(
    target_day: date,
    state_vector: dict,
    today_metrics: dict,
    recent_metrics: List[dict],
    zones_info: dict,
    cfg: EngineConfig,
    target_race_distance_km: float = 21.1,
    macrocycle_phase: str = "Build",
    weather_info: Optional[dict] = None,
    planned_override: Optional[str] = None,
    week_target_km: Optional[float] = None,
    races: Optional[list] = None,
    target_vert_m: Optional[float] = None,
    course_profile: str = "FLAT",
    indoor_treadmill: bool = False,
    prev_week_phase: Optional[str] = None,
    use_horizon_lookahead: bool = False,
    allow_lr_week_shift: bool = False,
    assessment_candidate: Optional[str] = None,
) -> dict:
    """
    Pure candidate evaluator shared by standalone `select_optimal_workout()` and the
    multi-day beam-search MPC (`backend/horizon_optimizer.py`).

    Returns locked-day metadata, hard-gate `blocked` reasons, and scored candidates
    (each with `score`, `base_no_pin_score`, `pin_bonus`, and `reasons`).
    """
    day_cfg = resolve_day_constraint(cfg, target_day)
    day_role = day_cfg["role"]
    max_dur_min = int(day_cfg["max_duration_min"])
    is_date_override = bool(day_cfg.get("is_override", False))

    rec = state_vector["stimulus_recency"]
    tid_7d = state_vector["tid_7d"]
    fat = state_vector["fatigue_context"]
    phase_bucket, is_deload = normalize_phase(macrocycle_phase)
    dist_km = float(target_race_distance_km or 21.1)

    readiness_sev, _, readiness_notes = _evaluate_readiness_level(today_metrics, recent_metrics, cfg)
    rtr_active = bool(today_metrics.get("rtr_gate_active", False))
    deload_rec = bool(fat.get("adaptive_deload_recommended", False)) or is_deload or (phase_bucket == "RECOVERY")
    heavy_str_yest = bool(today_metrics.get("heavy_strength_yesterday", False)) and bool(getattr(cfg, "enable_heavy_strength_guard", True))
    last_q_failed = bool(fat.get("last_quality_failed", False))

    # Proactive Frandsen (2025) 30-day single-session distance cap
    spike_pct = float(getattr(cfg, "single_session_spike_pct", 0.15))
    spike_min_km = float(getattr(cfg, "single_session_spike_min_km", 10.0))
    raw_max_30d = state_vector.get("max_run_30d_km")
    if raw_max_30d is None and today_metrics.get("prior_30d_max_run_km") is not None:
        raw_max_30d = today_metrics.get("prior_30d_max_run_km")
    if raw_max_30d is not None:
        max_run_30d_km_val: Optional[float] = round(max(0.0, float(raw_max_30d)), 2)
        max_single_session_km: Optional[float] = effective_single_session_cap_km(max_run_30d_km_val, cfg)
    else:
        max_run_30d_km_val = None
        max_single_session_km = None

    base_out = {
        "day_role": day_role,
        "max_dur_min": max_dur_min,
        "is_date_override": is_date_override,
        "phase_bucket": phase_bucket,
        "is_deload": is_deload,
        "dist_km": dist_km,
        "readiness_sev": readiness_sev,
        "readiness_notes": readiness_notes,
        "rtr_active": rtr_active,
        "deload_rec": deload_rec,
        "max_run_30d_km_val": max_run_30d_km_val,
        "max_single_session_km": max_single_session_km,
        "recovery_long_run_cap_km": None,
        "locked_kind": None,
        "locked_type": None,
        "locked_cap_min": None,
        "locked_race": None,
        "locked_days_out": None,
        "locked_cal_type": None,
        "deferred_cal_note": None,
        "blocked": {},
        "pin_override_reason": None,
        "tid_guard_active": False,
        "b2b_weekend_cap_km": None,
        "b2b_weekend_cap_min": None,
        "scored": [],
    }

    # Scheduled A/B Race Day lock & 48h pre-race shakeout (v4.2)
    ab_races = [r for r in (races or []) if str(getattr(r, "priority", "")).upper() in ("A", "B")]
    race_today = next((r for r in ab_races if r.race_date == target_day), None)
    if race_today is not None and (not planned_override or planned_override.strip().upper() in ("", "AUTO")):
        base_out.update({
            "locked_kind": "RACE_EXECUTION",
            "locked_type": "RACE_EXECUTION",
            "locked_cap_min": 360,
            "locked_race": race_today,
        })
        return base_out

    upcoming_ab = [
        ((r.race_date - target_day).days, r)
        for r in ab_races
        if 1 <= (r.race_date - target_day).days <= 2
    ]
    if upcoming_ab and (not planned_override or planned_override.strip().upper() in ("", "AUTO")):
        days_out, next_race = min(upcoming_ab, key=lambda x: x[0])
        if day_role == "UNAVAILABLE" or max_dur_min <= 0 or readiness_sev == 2:
            shakeout_type = "REST"
            shakeout_cap = 0
        elif days_out == 2:
            shakeout_type = "EASY_STRIDES"
            shakeout_cap = min(30, max_dur_min) if max_dur_min > 0 else 30
        else:
            shakeout_type = "REST"
            shakeout_cap = 0
        base_out.update({
            "locked_kind": "PRE_RACE_SHAKEOUT",
            "locked_type": shakeout_type,
            "locked_cap_min": shakeout_cap,
            "locked_race": next_race,
            "locked_days_out": days_out,
        })
        return base_out

    # Manual one-off session override from topbar
    if planned_override and planned_override.strip().upper() not in ("", "AUTO"):
        chosen = planned_override.strip().upper()
        base_out.update({
            "locked_kind": "PLANNED_OVERRIDE",
            "locked_type": chosen,
            "locked_cap_min": max_dur_min if max_dur_min > 0 else 180,
        })
        return base_out

    # Opt-in scheduled HR/AeT calibration test swap (strictly gated to GREEN readiness outside Taper/Deload/Recovery)
    sched_cal = getattr(cfg, "scheduled_calibration_test", None)
    deferred_cal_note = None
    if isinstance(sched_cal, dict) and sched_cal.get("scheduled_date") == target_day.isoformat():
        t_type = str(sched_cal.get("test_type") or "").upper()
        cal_wt = "CALIBRATION_LTHR_30M" if t_type == "LTHR_30M" else ("CALIBRATION_AET_60M" if t_type == "AET_DRIFT_60M" else None)
        post_race_on = bool(today_metrics.get("post_race_recovery_active") or today_metrics.get("post_race_hard_hold"))
        blocked_cal_phase = phase_bucket in ("TAPER", "RECOVERY") or is_deload
        if cal_wt:
            if readiness_sev == 0 and day_role != "UNAVAILABLE" and max_dur_min >= 40 and not rtr_active and not post_race_on and not blocked_cal_phase:
                base_out.update({
                    "locked_kind": "CALIBRATION_TEST",
                    "locked_type": cal_wt,
                    "locked_cap_min": max(max_dur_min, 80 if cal_wt == "CALIBRATION_AET_60M" else 55),
                    "locked_cal_type": t_type,
                })
                return base_out
            deferred_cal_note = f"Scheduled calibration test ({t_type}) deferred due to readiness/phase safety gate."

    # Hard gates per candidate
    blocked: Dict[str, str] = {}
    pin_override_reason: Optional[str] = None
    b2b_weekend_cap_km: Optional[float] = None
    b2b_weekend_cap_min: Optional[int] = None

    if day_role == "UNAVAILABLE" or max_dur_min <= 0:
        for wt in ALL_CANDIDATES:
            if wt != "REST":
                blocked[wt] = "Day marked UNAVAILABLE"
    elif bool(today_metrics.get("post_race_recovery_active", False)) and not _has_autonomic_or_medical_strain(today_metrics, recent_metrics, cfg):
        pr_cap = float(today_metrics.get("post_race_volume_cap_pct", 0.5))
        allowed_pr = ("REST",) if pr_cap <= 0.0 else ("REST", "EASY_AEROBIC")
        for wt in ALL_CANDIDATES:
            if wt not in allowed_pr:
                blocked[wt] = "Post-race musculoskeletal recovery gate active"
    elif readiness_sev == 2:
        reason_str = ", ".join(readiness_notes) or "critical readiness/load"
        for wt in ALL_CANDIDATES:
            if wt != "REST":
                blocked[wt] = f"Red readiness override ({reason_str})"
    elif rtr_active:
        for wt in ALL_CANDIDATES:
            if wt not in ("REST", "EASY_AEROBIC"):
                blocked[wt] = "Return-to-Run Gate active"
    else:
        # Caution or Deload blocks hard/long sessions and MLR
        if readiness_sev == 1:
            reason_str = ", ".join(readiness_notes) or "elevated strain"
            for wt in HARD_OR_LONG_TYPES | {"MEDIUM_LONG_RUN"}:
                blocked[wt] = f"Caution readiness ({reason_str})"
        elif deload_rec:
            for wt in HARD_OR_LONG_TYPES | {"MEDIUM_LONG_RUN"}:
                blocked[wt] = "Adaptive deload / recovery phase"
            # Planned recovery shortens the Long Run instead of removing it (ADR-0008 section 8).
            # Observed strain and post-race recovery still remove it.
            strained = bool(fat.get("adaptive_deload_recommended", False))
            if is_deload and phase_bucket in ("BASE", "BUILD", "PEAK") and not strained and max_run_30d_km_val:
                cap_km = round(SUGGESTED_MULT * max_run_30d_km_val, 1)
                z2 = next((z for z in zones_info["zones"] if z["zone"] == "Z2"), None)
                z2_sec = (float(z2["pace_fast_sec"]) + float(z2["pace_slow_sec"])) / 2.0 if z2 else 330.0
                if cap_km * z2_sec >= MIN_LONG_RUN_MIN * 60.0:
                    del blocked["LONG_RUN"]
                    base_out["recovery_long_run_cap_km"] = cap_km

        # 48-hour spacing gate between hard or long sessions
        if rec["days_since_hard_or_long"] < 2:
            for wt in HARD_OR_LONG_TYPES:
                blocked.setdefault(wt, "48h spacing after yesterday's hard/long run")

        # 1-day lookahead pin protection: standalone single-day selector pre-blocks today when
        # tomorrow is pinned; the beam-search MPC discovers spacing & soft-pin trade-offs jointly.
        tomorrow_cfg = resolve_day_constraint(cfg, target_day + timedelta(days=1))
        tomorrow_role = tomorrow_cfg["role"]
        if (not use_horizon_lookahead) and tomorrow_role in ("PIN_LONG_RUN", "PIN_SPEEDWORK"):
            for wt in HARD_OR_LONG_TYPES:
                blocked.setdefault(wt, f"1-day lookahead protecting tomorrow's {tomorrow_role}")

        # Heavy lower-body strength yesterday blocks quality running
        if heavy_str_yest:
            for wt in SPEEDWORK_TYPES | {"RACE_PACE_LONG"}:
                blocked.setdefault(wt, "Heavy lower-body strength yesterday")

        # Per-day duration cap gate
        if max_dur_min < 60:
            for wt in LONG_TYPES:
                blocked.setdefault(wt, f"Day cap {max_dur_min}m < 60m minimum for Long Run")
        if max_dur_min < 35:
            for wt in SPEEDWORK_TYPES:
                blocked.setdefault(wt, f"Day cap {max_dur_min}m < 35m minimum for speedwork")

        # Post-Marathon / Post-Ultra musculoskeletal recovery gate
        if bool(today_metrics.get("post_race_recovery_active", False)):
            for wt in HARD_OR_LONG_TYPES | {"B2B_FATIGUE_RUN", "MEDIUM_LONG_RUN"}:
                blocked.setdefault(wt, "Post-race musculoskeletal recovery gate active")
        elif today_metrics.get("post_race_hard_hold"):
            for wt in SPEEDWORK_TYPES | {"RACE_PACE_LONG", "B2B_FATIGUE_RUN"}:
                blocked.setdefault(wt, f"No hard sessions until after {today_metrics.get('post_race_hard_hold_until')} (recent long race)")

        # PIN_EASY restricts to easy/strides/rest
        if day_role == "PIN_EASY":
            for wt in HARD_OR_LONG_TYPES | {"B2B_FATIGUE_RUN"}:
                blocked.setdefault(wt, "Day pinned to Easy / Recovery")

        # Reserve Long Runs exclusively for PIN_LONG_RUN day(s) whenever at least one day this week is pinned,
        # unless the multi-day horizon optimizer explicitly unlocked soft-pin shifting for severe weather/risk.
        wk_mon = target_day - timedelta(days=target_day.weekday())
        has_pinned_long_run = any(
            (dc := resolve_day_constraint(cfg, wk_mon + timedelta(days=d_i))).get("role") == "PIN_LONG_RUN"
            and int(dc.get("max_duration_min", 0) or 0) >= 60
            for d_i in range(7)
        )
        if has_pinned_long_run and day_role != "PIN_LONG_RUN" and not allow_lr_week_shift:
            for wt in LONG_TYPES:
                blocked.setdefault(wt, "Long Run reserved for pinned Long Run day")

        # Road-ultra hill/downhill specificity & safety gates
        c_prof = str(course_profile or "FLAT").upper()
        vert_acwr_val = float(today_metrics.get("vert_acwr", 1.0) or 1.0)
        loss_acwr_val = float(today_metrics.get("loss_acwr", 1.0) or 1.0)
        vert_block = float(getattr(cfg, "vert_acwr_block", 1.45))
        loss_block = float(getattr(cfg, "loss_acwr_block", 1.35))
        if vert_acwr_val >= vert_block:
            blocked.setdefault("SUSTAINED_CLIMB", f"Vertical ACWR {vert_acwr_val} >= {vert_block:.2f} (climbing load guard)")
            blocked.setdefault("HILL_REPS", f"Vertical ACWR {vert_acwr_val} >= {vert_block:.2f} (climbing load guard)")
        if c_prof not in ("UPHILL", "UNDULATING") and not (target_vert_m and float(target_vert_m) >= 150.0):
            blocked.setdefault("SUSTAINED_CLIMB", "Flat course target; sustained climbs not required")

        days_to_next_a = min(
            ((r.race_date - target_day).days for r in ab_races if r.priority.upper() == "A" and r.race_date > target_day),
            default=999,
        )
        if c_prof not in ("DOWNHILL", "UNDULATING") or phase_bucket not in ("BUILD", "PEAK"):
            blocked.setdefault("DOWNHILL_CONDITIONING", "Requires Build/Peak phase on downhill/undulating course")
        elif loss_acwr_val >= loss_block:
            blocked.setdefault("DOWNHILL_CONDITIONING", f"Downhill loss ACWR {loss_acwr_val} >= {loss_block:.2f} (eccentric guard)")
        elif float(today_metrics.get("mech_acwr", 1.0)) >= 1.25:
            blocked.setdefault("DOWNHILL_CONDITIONING", f"Mechanical ACWR {today_metrics.get('mech_acwr')} >= 1.25 (eccentric guard)")
        elif today_metrics.get("soreness") is not None and int(today_metrics["soreness"]) >= 3:
            blocked.setdefault("DOWNHILL_CONDITIONING", f"Elevated soreness ({today_metrics['soreness']}/4) blocks eccentric downhill work")
        elif days_to_next_a <= 14:
            blocked.setdefault("DOWNHILL_CONDITIONING", "Within 14 days of A-race (protect quads from DOMS)")

        # Smart Back-to-Back Fatigue Run gate
        autonomic_strained = _has_autonomic_or_medical_strain(today_metrics, recent_metrics, cfg)
        b2b_min_wk_km = float(getattr(cfg, "b2b_min_weekly_km", 60.0))
        b2b_max_wknd_share = float(getattr(cfg, "b2b_max_weekend_share", 0.50))
        wp_raw = state_vector.get("week_progress") or {}
        eff_week_target_km: Optional[float] = (
            float(week_target_km)
            if (week_target_km is not None and float(week_target_km) > 0)
            else (float(wp_raw["target_km"]) if (wp_raw.get("target_km") is not None and float(wp_raw["target_km"]) > 0) else None)
        )
        eff_prev_week_phase = prev_week_phase if prev_week_phase is not None else state_vector.get("prev_week_phase")
        prev_phase_bucket = normalize_phase(eff_prev_week_phase)[0] if eff_prev_week_phase else None
        is_build_w1_from_base = (
            phase_bucket == "BUILD"
            and not is_deload
            and prev_phase_bucket == "BASE"
        )
        z_map_sel = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
        z2_sec_km_sel = (
            (float(z_map_sel["Z2"]["pace_fast_sec"]) + float(z_map_sel["Z2"]["pace_slow_sec"])) / 2.0
            if "Z2" in z_map_sel
            else 330.0
        )
        yesterday_run_km = max(0.0, float(state_vector.get("yesterday_run_km") or 0.0))
        if eff_week_target_km is not None and eff_week_target_km > 0:
            max_weekend_km = b2b_max_wknd_share * eff_week_target_km
            b2b_weekend_cap_km = round(max(0.0, max_weekend_km - yesterday_run_km), 2)
            raw_cap_min = (b2b_weekend_cap_km * max(180.0, z2_sec_km_sel)) / 60.0
            cap_min_5 = int(raw_cap_min // 5) * 5
            while (
                cap_min_5 >= 70
                and round((cap_min_5 * 60.0) / max(180.0, z2_sec_km_sel), 1) + yesterday_run_km > (max_weekend_km + 1e-6)
            ):
                cap_min_5 -= 5
            b2b_weekend_cap_min = cap_min_5

        b2b_structural_ok = (
            dist_km >= 55.0
            and phase_bucket in ("BUILD", "PEAK")
            and not is_deload
            and rec["days_since_long_run"] == 1
            and max_dur_min >= 70
            and day_role in ("AUTO", "PIN_LONG_RUN")
            and tomorrow_role != "PIN_SPEEDWORK"
            and not autonomic_strained
            and readiness_sev <= 1
        )
        if not b2b_structural_ok:
            blocked.setdefault("B2B_FATIGUE_RUN", "Requires >=55 km Build/Peak Day 2 after Long Run with green autonomic biometrics")
        elif is_build_w1_from_base:
            blocked.setdefault("B2B_FATIGUE_RUN", "Deferred out of Build Week 1 when transitioning directly from Base")
        elif eff_week_target_km is None or eff_week_target_km < b2b_min_wk_km:
            if eff_week_target_km is not None:
                blocked.setdefault(
                    "B2B_FATIGUE_RUN",
                    f"Weekly target {eff_week_target_km:.1f} km < {b2b_min_wk_km:.0f} km minimum for Back-to-Back Fatigue Run",
                )
            else:
                blocked.setdefault(
                    "B2B_FATIGUE_RUN",
                    f"Requires weekly target >= {b2b_min_wk_km:.0f} km for Back-to-Back Fatigue Run",
                )
        elif b2b_weekend_cap_min is not None and b2b_weekend_cap_min < 70:
            blocked.setdefault(
                "B2B_FATIGUE_RUN",
                f"48h weekend share cap: yesterday {yesterday_run_km:.1f} km + 70m B2B exceeds {b2b_max_wknd_share * 100:.0f}% of {eff_week_target_km:.1f} km weekly target",
            )
        else:
            min_b2b_70m_km = (70.0 * 60.0) / max(180.0, z2_sec_km_sel)
            comp_wk_km = float(wp_raw.get("completed_km") or 0.0)
            if eff_week_target_km is not None and comp_wk_km > 0 and (comp_wk_km + min_b2b_70m_km) > (eff_week_target_km * 1.05):
                blocked.setdefault(
                    "B2B_FATIGUE_RUN",
                    f"Weekly budget cap: {comp_wk_km:.1f} km completed + 70m B2B ({min_b2b_70m_km:.1f} km) exceeds {eff_week_target_km:.1f} km weekly target",
                )

        # Midweek Medium-Long Run (MLR) eligibility gates
        d_mlr_rec = int(rec.get("days_since_mlr", 30))
        if dist_km < 21.1:
            blocked.setdefault("MEDIUM_LONG_RUN", f"Requires >= 21.1 km race target (current {dist_km:g} km)")
        elif phase_bucket not in ("BASE", "BUILD", "PEAK") or is_deload:
            blocked.setdefault("MEDIUM_LONG_RUN", f"Requires Base/Build/Peak non-deload phase (current {phase_bucket})")
        elif day_role not in ("AUTO", "PIN_EASY"):
            blocked.setdefault("MEDIUM_LONG_RUN", f"Requires AUTO or PIN_EASY day (current {day_role})")
        elif max_dur_min < 60:
            blocked.setdefault("MEDIUM_LONG_RUN", f"Day cap {max_dur_min}m < 60m minimum for Medium-Long Run")
        elif rec["days_since_long_run"] < 2:
            blocked.setdefault("MEDIUM_LONG_RUN", "48h spacing after yesterday's Long Run")
        elif d_mlr_rec < 6:
            blocked.setdefault("MEDIUM_LONG_RUN", f"MLR weekly limit ({d_mlr_rec}d since last MLR < 6d)")
        elif tomorrow_role in ("PIN_LONG_RUN", "PIN_SPEEDWORK"):
            blocked.setdefault("MEDIUM_LONG_RUN", f"1-day lookahead protecting tomorrow's {tomorrow_role}")
        else:
            min_mlr_60m_km = (60.0 * 60.0) / max(180.0, z2_sec_km_sel)
            comp_wk_km = float(wp_raw.get("completed_km") or 0.0)
            if eff_week_target_km is not None and comp_wk_km > 0 and (comp_wk_km + min_mlr_60m_km) > (eff_week_target_km * 1.05):
                blocked.setdefault(
                    "MEDIUM_LONG_RUN",
                    f"Weekly budget cap: {comp_wk_km:.1f} km completed + 60m MLR ({min_mlr_60m_km:.1f} km) exceeds {eff_week_target_km:.1f} km weekly target",
                )
            elif crowds_out_long_run(min_mlr_60m_km, wp_raw):
                blocked.setdefault("MEDIUM_LONG_RUN", "Leaves too little of the week for the planned Long Run")

        # Long-run-first weeks (ADR-0009): the second quality session is the next to give way.
        if int(rec["days_since_high_intensity"]) <= target_day.weekday() and crowds_out_long_run(MIN_QUALITY_KM, wp_raw):
            for wt in SPEEDWORK_TYPES:
                blocked.setdefault(wt, "Second quality session gives way to the planned Long Run")
        if wp_raw.get("long_run_km") == 0.0:
            for wt in LONG_TYPES:
                blocked.setdefault(wt, "No Long Run planned this week")

    # Check if user's soft pin was overridden by a hard gate
    if day_role == "PIN_LONG_RUN" and all(wt in blocked for wt in LONG_TYPES):
        pin_override_reason = f"Long Run pin overridden: {blocked.get('LONG_RUN', 'safety gate')}"
    elif day_role == "PIN_SPEEDWORK" and all(wt in blocked for wt in SPEEDWORK_TYPES):
        pin_override_reason = f"Speedwork pin overridden: {blocked.get('THRESHOLD', 'safety gate')}"

    # Score all eligible candidates transparently (aligned with high_intensity_share_7d.center = 0.18)
    tid_high_cap = 20.0 if (phase_bucket == "PEAK" and dist_km >= 35.0) else 18.0
    tid_guard_active = (tid_7d["total_run_min"] >= 60.0 and tid_7d["high_pct"] >= tid_high_cap)

    scored: List[dict] = []
    for wt in ALL_CANDIDATES:
        if wt in blocked:
            continue

        score = 40.0
        pin_bonus = 0.0
        reasons: List[str] = []

        # 1. Soft user pinning preference
        if day_role == "PIN_LONG_RUN" and wt in LONG_TYPES:
            pin_bonus = 42.0
            score += pin_bonus
            reasons.append("+42 Pinned Long Run day")
        elif day_role == "PIN_SPEEDWORK" and wt in SPEEDWORK_TYPES:
            pin_bonus = 40.0
            score += pin_bonus
            reasons.append("+40 Pinned Speedwork day")
        elif day_role == "PIN_EASY" and wt in (EASY_TYPES | {"MEDIUM_LONG_RUN"}):
            pin_bonus = 22.0
            score += pin_bonus
            reasons.append("+22 Pinned Easy day")

        # 2. Stimulus deficit / recency
        if wt in LONG_TYPES:
            if base_out["recovery_long_run_cap_km"] is not None:
                reasons.append(f"Recovery period: Long Run shortened to {base_out['recovery_long_run_cap_km']:g} km or less")
            if rec["days_since_long_run"] >= 7:
                score += 34.0
                reasons.append(f"+34 Long Run overdue ({rec['days_since_long_run']}d)")
            elif rec["days_since_long_run"] == 6:
                score += 24.0
                reasons.append("+24 Long Run due (6d)")
            elif rec["days_since_long_run"] <= 4:
                pen = -42.0 if (day_role != "PIN_LONG_RUN" or rec["days_since_long_run"] <= 2) else -12.0
                score += pen
                reasons.append(f"{pen:+.0f} Recent Long Run ({rec['days_since_long_run']}d ago)")

        elif wt in SPEEDWORK_TYPES:
            if rec["days_since_high_intensity"] >= 5:
                score += 30.0
                reasons.append(f"+30 Quality overdue ({rec['days_since_high_intensity']}d)")
            elif rec["days_since_high_intensity"] >= 3:
                score += 20.0
                reasons.append(f"+20 Quality due ({rec['days_since_high_intensity']}d)")
            elif rec["days_since_high_intensity"] == 2:
                score += 6.0
                reasons.append("+6 Quality spacing clear (2d)")

            # Standalone single-day heat-aware AUTO day nudge (MPC uses continuous WBGT penalties directly)
            if (
                not use_horizon_lookahead
                and day_role == "AUTO"
                and not indoor_treadmill
                and isinstance(weather_info, dict)
                and weather_info.get("cooler_day_ahead")
                and str(weather_info.get("level") or "").upper() in ("HOT", "EXTREME", "RED", "BLACK")
            ):
                score -= 12.0
                reasons.append("-12 Hot forecast with cooler day tomorrow")

            # Subtype rotation tie-breaker
            subtype_days = {
                "THRESHOLD": rec["days_since_threshold"],
                "VO2MAX": rec["days_since_vo2max"],
                "HILL_REPS": rec["days_since_hills"],
                "SUSTAINED_CLIMB": rec["days_since_hills"],
                "DOWNHILL_CONDITIONING": rec["days_since_hills"],
                "TEMPO_Z3": rec["days_since_tempo"],
            }[wt]
            rot_bonus = min(10.0, subtype_days * 1.0)
            score += rot_bonus
            if rot_bonus >= 6.0:
                reasons.append(f"+{rot_bonus:.0f} Rotation variety ({subtype_days}d since {wt})")

        elif wt == "EASY_STRIDES":
            score += 14.0
            if rec["days_since_strides"] < 3:
                score -= 25.0
                reasons.append(f"-25 Strides recency guard ({rec['days_since_strides']}d ago < 3d)")
            elif rec["days_since_strides"] >= 4 and readiness_sev == 0:
                score += 10.0
                reasons.append(f"+10 Strides overdue ({rec['days_since_strides']}d)")
            else:
                reasons.append("+14 Aerobic base + neuromuscular touch")

        elif wt == "MEDIUM_LONG_RUN":
            d_mlr_s = int(rec.get("days_since_mlr", 30))
            if d_mlr_s >= 7:
                score += 26.0
                reasons.append(f"+26 Midweek aerobic durability due ({d_mlr_s}d since MLR)")
            else:
                score += 22.0
                reasons.append(f"+22 Midweek aerobic durability eligible ({d_mlr_s}d since MLR)")

        elif wt == "B2B_FATIGUE_RUN":
            score += 56.0
            reasons.append(f"+56 Road-Ultra Back-to-Back Day 2 ({dist_km:g} km {phase_bucket}; autonomic green)")

        elif wt == "EASY_AEROBIC":
            score += 16.0
            auton_ok = not _has_autonomic_or_medical_strain(today_metrics, recent_metrics, cfg)
            if 50.0 <= dist_km < 55.0 and phase_bucket == "PEAK" and not is_deload and rec["days_since_long_run"] == 1 and auton_ok and readiness_sev <= 1 and max_dur_min >= 60:
                score += 28.0
                reasons.append("+28 Ultra Peak back-to-back aerobic follow-up (60-90m)")
            elif readiness_sev == 1 or rtr_active or deload_rec:
                score += 18.0
                reasons.append("+18 Optimal recovery/aerobic load")
            else:
                reasons.append("+16 Aerobic base foundation")

        elif wt == "REST":
            wp_cur = state_vector.get("week_progress") or {}
            taper_budget_met = (
                phase_bucket == "TAPER"
                and day_role == "AUTO"
                and wp_cur.get("target_km") is not None
                and wp_cur.get("remaining_km") is not None
                and float(wp_cur["remaining_km"]) <= 2.5
            )
            if day_role == "UNAVAILABLE" or readiness_sev == 2:
                score += 60.0
                reasons.append("+60 Mandatory rest gate")
            elif taper_budget_met:
                score += 45.0
                reasons.append("+45 Taper weekly mileage target reached (rest to preserve freshness)")
            elif rec["days_since_rest"] >= 7:
                score += 24.0
                reasons.append(f"+24 Proactive rest ({rec['days_since_rest']}d streak)")
            else:
                score -= 20.0
                reasons.append("-20 Rest not needed yet")

        # 3. Macrocycle phase & race distance alignment
        if phase_bucket == "BASE":
            phase_adj = {
                "EASY_STRIDES": 10.0, "HILL_REPS": 10.0, "TEMPO_Z3": 8.0, "LONG_RUN": 6.0,
                "MEDIUM_LONG_RUN": 10.0, "THRESHOLD": 2.0, "VO2MAX": -8.0, "RACE_PACE_LONG": -10.0,
            }.get(wt, 0.0)
        elif phase_bucket == "BUILD":
            if dist_km >= 35.0:
                phase_adj = {
                    "THRESHOLD": 12.0, "TEMPO_Z3": 10.0, "MEDIUM_LONG_RUN": 10.0,
                    "LONG_RUN": 8.0, "HILL_REPS": 6.0, "RACE_PACE_LONG": 2.0,
                    "VO2MAX": 2.0,
                }.get(wt, 0.0)
            else:
                phase_adj = {
                    "THRESHOLD": 12.0, "VO2MAX": 8.0, "HILL_REPS": 6.0, "LONG_RUN": 8.0,
                    "TEMPO_Z3": 4.0, "MEDIUM_LONG_RUN": 6.0 if dist_km >= 21.1 else 0.0,
                    "RACE_PACE_LONG": 2.0 if dist_km >= 21.1 else -6.0,
                }.get(wt, 0.0)
        elif phase_bucket == "PEAK":
            if dist_km >= 35.0:
                phase_adj = {
                    "RACE_PACE_LONG": 14.0, "THRESHOLD": 12.0, "MEDIUM_LONG_RUN": 8.0,
                    "TEMPO_Z3": 6.0, "LONG_RUN": 4.0, "VO2MAX": 0.0, "HILL_REPS": -6.0,
                }.get(wt, 0.0)
            else:
                phase_adj = {
                    "THRESHOLD": 12.0, "VO2MAX": 12.0, "RACE_PACE_LONG": 8.0,
                    "LONG_RUN": 4.0, "MEDIUM_LONG_RUN": 4.0 if dist_km >= 21.1 else 0.0,
                    "HILL_REPS": -4.0,
                }.get(wt, 0.0)
        elif phase_bucket == "TAPER":
            phase_adj = {
                "EASY_STRIDES": 12.0, "EASY_AEROBIC": 10.0, "THRESHOLD": 4.0,
                "VO2MAX": -16.0, "HILL_REPS": -18.0, "LONG_RUN": -14.0, "RACE_PACE_LONG": -18.0,
            }.get(wt, 0.0)
        else:  # RECOVERY
            phase_adj = {"EASY_AEROBIC": 14.0, "REST": 10.0}.get(wt, -15.0)

        c_prof_s = str(course_profile or "FLAT").upper()
        if wt == "SUSTAINED_CLIMB" and phase_bucket in ("BUILD", "PEAK") and c_prof_s in ("UPHILL", "UNDULATING"):
            phase_adj += 14.0
        elif wt == "DOWNHILL_CONDITIONING" and phase_bucket in ("BUILD", "PEAK") and c_prof_s in ("DOWNHILL", "UNDULATING"):
            phase_adj += 14.0 if c_prof_s == "DOWNHILL" else 8.0

        if phase_adj != 0.0:
            score += phase_adj
            reasons.append(f"{phase_adj:+.0f} {phase_bucket} ({dist_km:g}km) fit")

        # 4. 80/20 TID polarization guard
        if tid_guard_active and wt in HIGH_INTENSITY_TYPES:
            score -= 52.0
            reasons.append(f"-52 80/20 TID guard (7d high-intensity {tid_7d['high_pct']}% >= {tid_high_cap:.0f}%)")
            if day_role == "PIN_SPEEDWORK" and pin_override_reason is None:
                pin_override_reason = f"80/20 TID guard active (7d high-intensity {tid_7d['high_pct']}% >= {tid_high_cap:.0f}%)"

        # 5. Recent quality failure / RPE excess step-down
        if last_q_failed:
            if wt == "VO2MAX":
                score -= 30.0
                reasons.append("-30 Step-down after recent quality failure/high RPE")
            elif wt == "THRESHOLD":
                score -= 20.0
                reasons.append("-20 Step-down after recent quality failure/high RPE")
            elif wt in ("TEMPO_Z3", "EASY_STRIDES", "EASY_AEROBIC"):
                score += 8.0
                reasons.append("+8 Controlled step-down after recent quality struggle")

        # 6. Phase 3 v_m vs. E_l bottleneck profile nudges (0 when BALANCED / INSUFFICIENT_DATA)
        bp = state_vector.get("bottleneck_profile")
        if isinstance(bp, dict):
            bp_nudges = bp.get("nudges") or {}
            if wt in bp_nudges:
                b_nudge = float(bp_nudges[wt])
                if b_nudge != 0.0:
                    score += b_nudge
                    b_lbl = str(bp.get("label") or bp.get("bottleneck") or "Bottleneck")
                    reasons.append(f"{b_nudge:+.0f} {b_lbl} focus")

        scored.append({
            "workout_type": wt,
            "score": round(score, 1),
            "base_no_pin_score": round(score - pin_bonus, 1),
            "pin_bonus": round(pin_bonus, 1),
            "reasons": reasons,
        })

    # Optional Phase 3 automated assessment candidate (only injected when due & GREEN)
    if assessment_candidate in ("ASSESSMENT_6M_MAS", "ASSESSMENT_3K_CS"):
        if (
            day_role in ("AUTO", "PIN_SPEEDWORK")
            and readiness_sev == 0
            and max_dur_min >= 45
            and not rtr_active
            and not deload_rec
            and not (today_metrics.get("post_race_recovery_active") or today_metrics.get("post_race_hard_hold"))
            and phase_bucket not in ("TAPER", "RECOVERY")
            and rec["days_since_hard_or_long"] >= 2
            and not heavy_str_yest
        ):
            a_pin = 36.0 if day_role == "PIN_SPEEDWORK" else 0.0
            scored.append({
                "workout_type": assessment_candidate,
                "score": round(92.0 + a_pin, 1),
                "base_no_pin_score": 92.0,
                "pin_bonus": a_pin,
                "reasons": [f"+92 Stale model anchor calibration ({assessment_candidate})"],
            })

    scored.sort(key=lambda x: (-x["score"], x["workout_type"]))
    base_out.update({
        "deferred_cal_note": deferred_cal_note,
        "blocked": blocked,
        "pin_override_reason": pin_override_reason,
        "tid_guard_active": tid_guard_active,
        "b2b_weekend_cap_km": b2b_weekend_cap_km,
        "b2b_weekend_cap_min": b2b_weekend_cap_min,
        "scored": scored,
    })
    return base_out


def select_optimal_workout(
    target_day: date,
    state_vector: dict,
    today_metrics: dict,
    recent_metrics: List[dict],
    zones_info: dict,
    cfg: EngineConfig,
    target_race_distance_km: float = 21.1,
    macrocycle_phase: str = "Build",
    weather_info: Optional[dict] = None,
    modality_override: Optional[str] = None,
    planned_override: Optional[str] = None,
    week_target_km: Optional[float] = None,
    races: Optional[list] = None,
    target_vert_m: Optional[float] = None,
    target_race_terrain: str = "ROAD",
    adherence_profile: Optional[dict] = None,
    course_profile: str = "FLAT",
    indoor_treadmill: bool = False,
    heat_acclimation_pct: float = 0.0,
    quality_tss_scale: float = 1.0,
    prev_week_phase: Optional[str] = None,
    forced_workout_type: Optional[str] = None,
    horizon_meta: Optional[dict] = None,
    use_horizon_lookahead: bool = False,
    allow_lr_week_shift: bool = False,
    assessment_candidate: Optional[str] = None,
    forced_day_target_km: Optional[float] = None,
) -> dict:
    """
    v4.0 Constraint-Aware Autonomous Workout Selector.
    Delegates hard-gate & candidate evaluation to `evaluate_day_candidates()` so standalone
    calls and the chained 7-day beam-search MPC share identical safety invariants.
    """
    rec = state_vector["stimulus_recency"]
    tid_7d = state_vector["tid_7d"]
    ev = evaluate_day_candidates(
        target_day=target_day,
        state_vector=state_vector,
        today_metrics=today_metrics,
        recent_metrics=recent_metrics,
        zones_info=zones_info,
        cfg=cfg,
        target_race_distance_km=target_race_distance_km,
        macrocycle_phase=macrocycle_phase,
        weather_info=weather_info,
        planned_override=planned_override,
        week_target_km=week_target_km,
        races=races,
        target_vert_m=target_vert_m,
        course_profile=course_profile,
        indoor_treadmill=indoor_treadmill,
        prev_week_phase=prev_week_phase,
        use_horizon_lookahead=use_horizon_lookahead or (forced_workout_type is not None),
        allow_lr_week_shift=allow_lr_week_shift or bool(horizon_meta and horizon_meta.get("allow_lr_week_shift")),
        assessment_candidate=assessment_candidate,
    )
    day_role = ev["day_role"]
    max_dur_min = ev["max_dur_min"]
    is_date_override = ev["is_date_override"]
    phase_bucket = ev["phase_bucket"]
    is_deload = ev["is_deload"]
    dist_km = ev["dist_km"]
    readiness_sev = ev["readiness_sev"]
    max_run_30d_km_val = ev["max_run_30d_km_val"]
    max_single_session_km = ev["max_single_session_km"]

    # Locked early returns
    locked_kind = ev["locked_kind"]
    if locked_kind == "RACE_EXECUTION":
        race_today = ev["locked_race"]
        adaptation = evaluate_daily_adaptation(
            today_metrics,
            recent_metrics,
            "RACE_EXECUTION",
            zones_info,
            cfg,
            target_race_distance_km=float(race_today.distance_km),
            macrocycle_phase=macrocycle_phase,
            weather_info=weather_info,
            modality_override=modality_override,
            max_duration_cap_min=360,
            week_target_km=week_target_km,
            race_name=race_today.name,
            race_priority=race_today.priority,
            race_elevation_gain_m=float(getattr(race_today, "elevation_gain_m", 0.0) or 0.0),
            course_profile=course_profile,
        )
        adaptation["tid_7d"] = tid_7d
        adaptation["week_progress"] = state_vector.get("week_progress")
        rationale_d = {
            "selected_type": adaptation["adapted_type"],
            "day_role": day_role,
            "max_duration_min": max_dur_min,
            "pin_honored": True,
            "pin_override_reason": None,
            "tid_guard_active": False,
            "summary": f"Locked {race_today.priority}-Race execution: {race_today.name} ({race_today.distance_km:g} km).",
            "score_breakdown": [{"workout_type": "RACE_EXECUTION", "score": 100.0, "reasons": [f"Scheduled {race_today.priority}-Race"]}],
            "top_alternative": None,
            "tid_7d": tid_7d,
            "stimulus_recency": rec,
        }
        if horizon_meta is not None:
            rationale_d["horizon_plan"] = horizon_meta
        adaptation["selection_rationale"] = rationale_d
        return adaptation

    if locked_kind == "PRE_RACE_SHAKEOUT":
        days_out = ev["locked_days_out"]
        next_race = ev["locked_race"]
        shakeout_type = ev["locked_type"]
        shakeout_cap = ev["locked_cap_min"]
        adaptation = evaluate_daily_adaptation(
            today_metrics,
            recent_metrics,
            shakeout_type,
            zones_info,
            cfg,
            target_race_distance_km=float(next_race.distance_km),
            macrocycle_phase="Taper",
            weather_info=weather_info,
            modality_override=modality_override,
            max_duration_cap_min=shakeout_cap if shakeout_cap > 0 else 30,
            week_target_km=week_target_km,
        )
        adaptation["tid_7d"] = tid_7d
        adaptation["week_progress"] = state_vector.get("week_progress")
        rationale_d = {
            "selected_type": adaptation["adapted_type"],
            "day_role": day_role,
            "max_duration_min": max_dur_min,
            "pin_honored": False if day_role in ("PIN_LONG_RUN", "PIN_SPEEDWORK") else True,
            "pin_override_reason": f"48h pre-race shakeout ({days_out}d before {next_race.priority}-Race: {next_race.name})",
            "tid_guard_active": False,
            "summary": f"48h pre-race shakeout ({days_out}d before {next_race.priority}-Race {next_race.name}): {adaptation['adapted_type']}.",
            "score_breakdown": [{"workout_type": shakeout_type, "score": 95.0, "reasons": [f"Pre-race shakeout (-{days_out}d)"]}],
            "top_alternative": None,
            "tid_7d": tid_7d,
            "stimulus_recency": rec,
        }
        if horizon_meta is not None:
            rationale_d["horizon_plan"] = horizon_meta
        adaptation["selection_rationale"] = rationale_d
        return adaptation

    if locked_kind == "PLANNED_OVERRIDE":
        chosen = ev["locked_type"]
        adaptation = evaluate_daily_adaptation(
            today_metrics,
            recent_metrics,
            chosen,
            zones_info,
            cfg,
            target_race_distance_km=dist_km,
            macrocycle_phase=macrocycle_phase,
            weather_info=weather_info,
            modality_override=modality_override,
            max_duration_cap_min=ev["locked_cap_min"],
            week_target_km=week_target_km,
            target_vert_m=target_vert_m,
            target_race_terrain=target_race_terrain,
            indoor_treadmill=indoor_treadmill,
            heat_acclimation_pct=heat_acclimation_pct,
            quality_tss_scale=quality_tss_scale if chosen in SPEEDWORK_TYPES else 1.0,
            max_single_session_km=max_single_session_km,
            max_run_30d_km=max_run_30d_km_val,
            progression_memory=state_vector.get("progression_memory"),
        )
        adaptation["tid_7d"] = tid_7d
        adaptation["week_progress"] = state_vector.get("week_progress")
        rationale_d = {
            "selected_type": adaptation["adapted_type"],
            "day_role": day_role,
            "max_duration_min": max_dur_min,
            "pin_honored": True,
            "pin_override_reason": None,
            "summary": f"Manual override selected ({chosen}); adapted to {adaptation['adapted_type']} based on readiness.",
            "score_breakdown": [{"workout_type": chosen, "score": 100.0, "reasons": ["Manual override"]}],
            "top_alternative": None,
            "tid_7d": tid_7d,
            "stimulus_recency": rec,
        }
        if horizon_meta is not None:
            rationale_d["horizon_plan"] = horizon_meta
        adaptation["selection_rationale"] = rationale_d
        return adaptation

    if locked_kind == "CALIBRATION_TEST":
        cal_wt = ev["locked_type"]
        adaptation = evaluate_daily_adaptation(
            today_metrics,
            recent_metrics,
            cal_wt,
            zones_info,
            cfg,
            target_race_distance_km=dist_km,
            macrocycle_phase=macrocycle_phase,
            weather_info=weather_info,
            modality_override=modality_override,
            max_duration_cap_min=ev["locked_cap_min"],
            week_target_km=week_target_km,
            indoor_treadmill=indoor_treadmill,
            heat_acclimation_pct=heat_acclimation_pct,
        )
        adaptation["tid_7d"] = tid_7d
        adaptation["week_progress"] = state_vector.get("week_progress")
        rationale_d = {
            "selected_type": adaptation["adapted_type"],
            "day_role": day_role,
            "max_duration_min": max_dur_min,
            "pin_honored": True,
            "pin_override_reason": None,
            "tid_guard_active": False,
            "summary": f"Scheduled opt-in calibration test ({adaptation['workout']['title']}) — readiness GREEN.",
            "score_breakdown": [{"workout_type": cal_wt, "score": 98.0, "reasons": ["Scheduled opt-in calibration test"]}],
            "top_alternative": None,
            "tid_7d": tid_7d,
            "stimulus_recency": rec,
        }
        if horizon_meta is not None:
            rationale_d["horizon_plan"] = horizon_meta
        adaptation["selection_rationale"] = rationale_d
        return adaptation

    blocked = ev["blocked"]
    pin_override_reason = ev["pin_override_reason"]
    deferred_cal_note = ev["deferred_cal_note"]
    tid_guard_active = ev["tid_guard_active"]
    b2b_weekend_cap_km = ev["b2b_weekend_cap_km"]
    b2b_weekend_cap_min = ev["b2b_weekend_cap_min"]
    scored = list(ev["scored"])

    if forced_workout_type:
        f_wt = str(forced_workout_type).strip().upper()
        match_entry = next((s for s in scored if s["workout_type"] == f_wt), None)
        if match_entry is not None:
            winner = match_entry
            runner_up = next((s for s in scored if s["workout_type"] != f_wt), None)
        else:
            winner = scored[0]
            runner_up = scored[1] if len(scored) > 1 else None
    else:
        winner = scored[0]
        runner_up = scored[1] if len(scored) > 1 else None
    chosen_type = winner["workout_type"]

    pin_honored = True
    if day_role == "PIN_LONG_RUN" and chosen_type not in LONG_TYPES:
        pin_honored = False
    elif day_role == "PIN_SPEEDWORK" and chosen_type not in SPEEDWORK_TYPES:
        pin_honored = False
    elif day_role == "PIN_EASY" and chosen_type not in (EASY_TYPES | {"MEDIUM_LONG_RUN", "REST"}):
        pin_honored = False

    # Build human-readable 1-line rationale
    top_reasons = ", ".join(winner["reasons"][:3]) if winner["reasons"] else "Optimal fit"
    if horizon_meta and horizon_meta.get("horizon_shifted") and horizon_meta.get("shift_reason"):
        summary_line = str(horizon_meta["shift_reason"])
        if day_role in ("PIN_LONG_RUN", "PIN_SPEEDWORK") and not pin_honored and not pin_override_reason:
            pin_override_reason = summary_line
    elif pin_override_reason:
        summary_line = f"{pin_override_reason}. Selected {chosen_type} ({top_reasons})."
    else:
        summary_line = f"Selected {chosen_type} ({day_role} day, cap {max_dur_min}m): {top_reasons}."

    # Keep compatibility-preserving score breakdown (strip internal helper fields)
    public_scored = [
        {"workout_type": s["workout_type"], "score": s["score"], "reasons": s["reasons"]}
        for s in scored[:4]
    ]
    public_runner_up = (
        {"workout_type": runner_up["workout_type"], "score": runner_up["score"], "reasons": runner_up["reasons"]}
        if runner_up is not None else None
    )

    is_ultra_b2b = (
        chosen_type == "EASY_AEROBIC"
        and 50.0 <= dist_km < 55.0
        and phase_bucket == "PEAK"
        and not is_deload
        and rec["days_since_long_run"] == 1
        and not _has_autonomic_or_medical_strain(today_metrics, recent_metrics, cfg)
        and readiness_sev <= 1
        and max_dur_min >= 60
    )

    week_prog = state_vector.get("week_progress")
    if week_target_km is not None and week_prog is not None and week_prog.get("target_km") != round(float(week_target_km), 1):
        tgt_f = float(week_target_km)
        comp_f = float(week_prog.get("completed_km", 0.0))
        week_prog = {
            **week_prog,
            "target_km": round(tgt_f, 1),
            "remaining_km": round(max(0.0, tgt_f - comp_f), 1),
            "pct_complete": round(min(200.0, (comp_f / tgt_f) * 100.0), 1) if tgt_f > 0 else 0.0,
        }
    z_map_alloc = {z["zone"]: z for z in (zones_info or {}).get("zones", [])}
    z2_pace_alloc = (
        (float(z_map_alloc["Z2"]["pace_fast_sec"]) + float(z_map_alloc["Z2"]["pace_slow_sec"])) / 2.0
        if "Z2" in z_map_alloc
        else 330.0
    )
    post_race_active = bool(today_metrics.get("post_race_recovery_active", False))
    rtr_active_now = bool(today_metrics.get("rtr_gate_active", False))
    mpc_tier = str((horizon_meta or {}).get("volume_tier") or "NORMAL").upper()
    mpc_tier_applied: Optional[str] = None
    can_use_mpc_km = (
        forced_day_target_km is not None
        and float(forced_day_target_km) > 0.0
        and mpc_tier in ("EXTENDED", "TRIMMED")
        and chosen_type in ("EASY_AEROBIC", "MEDIUM_LONG_RUN", "LONG_RUN")
        and not is_ultra_b2b
        and not post_race_active
        and not rtr_active_now
        and not (chosen_type in LONG_TYPES and float((week_prog or {}).get("long_run_km") or 0.0) > 0.0)
        and not (
            mpc_tier == "EXTENDED"
            and isinstance(week_prog, dict)
            and crowds_out_long_run(float(forced_day_target_km), week_prog)
        )
    )
    if can_use_mpc_km:
        day_target_km = round(float(forced_day_target_km), 1)
        mpc_tier_applied = mpc_tier
    else:
        day_target_km = (
            allocate_day_target_km(
                chosen_type,
                week_prog,
                max_run_30d_km=max_run_30d_km_val,
                cfg=cfg,
                z2_pace_sec_km=z2_pace_alloc,
            )
            if (not is_ultra_b2b and not post_race_active)
            else None
        )
    if not post_race_active:
        day_target_km = cap_recovery_long_run_km(chosen_type, day_target_km, ev["recovery_long_run_cap_km"])
    eff_max_dur_cap = max_dur_min if max_dur_min > 0 else (210 if dist_km >= 50.0 else 180)
    if chosen_type == "B2B_FATIGUE_RUN":
        if b2b_weekend_cap_km is not None:
            day_target_km = round(min(float(day_target_km), float(b2b_weekend_cap_km)), 1) if day_target_km is not None else round(float(b2b_weekend_cap_km), 1)
        if b2b_weekend_cap_min is not None and b2b_weekend_cap_min >= 70:
            eff_max_dur_cap = min(eff_max_dur_cap, b2b_weekend_cap_min)

    eff_target_vert_m = target_vert_m
    if target_vert_m is not None and isinstance(week_prog, dict) and week_prog.get("completed_vert_m") is not None:
        comp_v = float(week_prog.get("completed_vert_m") or 0.0)
        if comp_v > 0:
            eff_target_vert_m = round(max(0.0, float(target_vert_m) - comp_v), 1)

    # Delegate to planner for exact workout structure, heat adjustments, and compliance metadata
    adaptation = evaluate_daily_adaptation(
        today_metrics,
        recent_metrics,
        chosen_type,
        zones_info,
        cfg,
        target_race_distance_km=dist_km,
        macrocycle_phase=macrocycle_phase,
        weather_info=weather_info,
        modality_override=modality_override,
        max_duration_cap_min=eff_max_dur_cap,
        week_target_km=week_target_km,
        day_target_km=day_target_km,
        is_ultra_b2b=is_ultra_b2b,
        target_vert_m=eff_target_vert_m,
        target_race_terrain=target_race_terrain,
        course_profile=course_profile,
        indoor_treadmill=indoor_treadmill,
        heat_acclimation_pct=heat_acclimation_pct,
        quality_tss_scale=quality_tss_scale,
        max_single_session_km=max_single_session_km,
        max_run_30d_km=max_run_30d_km_val,
        progression_memory=state_vector.get("progression_memory"),
    )
    adaptation["week_progress"] = week_prog

    if pin_override_reason and pin_override_reason not in adaptation["triggers"]:
        adaptation["triggers"].insert(0, pin_override_reason)
    if deferred_cal_note and deferred_cal_note not in adaptation["triggers"]:
        adaptation["triggers"].append(deferred_cal_note)
    if adherence_profile and (adherence_profile.get("compliance_throttle") or adherence_profile.get("compliance_warning")) and adherence_profile.get("coaching_cue"):
        cue = adherence_profile["coaching_cue"]
        if cue not in adaptation["triggers"]:
            adaptation["triggers"].append(cue)
    if mpc_tier_applied is not None:
        verb = "extended" if mpc_tier_applied == "EXTENDED" else "trimmed"
        mpc_note = f"Risk-budget MPC {verb} target to {day_target_km:.1f} km ({mpc_tier_applied.lower()} tier)."
        if mpc_note not in adaptation["triggers"]:
            adaptation["triggers"].append(mpc_note)

    adaptation["tid_7d"] = tid_7d
    rationale_out = {
        "selected_type": adaptation["adapted_type"],
        "day_role": day_role,
        "is_date_override": is_date_override,
        "max_duration_min": max_dur_min,
        "pin_honored": pin_honored,
        "pin_override_reason": pin_override_reason,
        "tid_guard_active": tid_guard_active,
        "summary": summary_line,
        "score_breakdown": public_scored,
        "top_alternative": public_runner_up,
        "blocked_candidates": dict(blocked),
        "tid_7d": tid_7d,
        "stimulus_recency": rec,
    }
    if mpc_tier_applied is not None:
        rationale_out["mpc_volume_tier"] = mpc_tier_applied
    if horizon_meta is not None:
        rationale_out["horizon_plan"] = horizon_meta
    if isinstance(state_vector.get("bottleneck_profile"), dict):
        rationale_out["bottleneck_profile"] = state_vector["bottleneck_profile"]
    adaptation["selection_rationale"] = rationale_out
    return adaptation


def estimate_workout_load_and_tid(workout_type: str, duration_min: float) -> Tuple[float, float, Tuple[float, float, float]]:
    """
    Estimates (tss, mechanical_load, (low_min, mod_min, high_min)) for a projected workout
    during the rolling 14-day forward simulation.
    """
    wt = (workout_type or "REST").upper()
    dur = max(0.0, float(duration_min or 0.0))
    if wt == "REST" or dur <= 0:
        return 0.0, 0.0, (0.0, 0.0, 0.0)
    if wt == "RACE_EXECUTION":
        return round(dur * 1.45, 1), round(dur * 1.40, 1), (round(dur * 0.25, 1), round(dur * 0.45, 1), round(dur * 0.30, 1))

    if wt == "EASY_AEROBIC":
        return round(dur * 0.85, 1), round(dur * 0.80, 1), (round(dur * 0.95, 1), round(dur * 0.05, 1), 0.0)
    if wt == "EASY_STRIDES":
        return round(dur * 0.92, 1), round(dur * 0.88, 1), (round(dur * 0.90, 1), round(dur * 0.05, 1), round(dur * 0.05, 1))
    if wt == "MEDIUM_LONG_RUN":
        return round(dur * 0.89, 1), round(dur * 0.88, 1), (round(dur * 0.90, 1), round(dur * 0.10, 1), 0.0)
    if wt == "TEMPO_Z3":
        return round(dur * 1.15, 1), round(dur * 1.05, 1), (round(dur * 0.50, 1), round(dur * 0.42, 1), round(dur * 0.08, 1))
    if wt == "SUSTAINED_CLIMB":
        return round(dur * 1.22, 1), round(dur * 1.15, 1), (round(dur * 0.55, 1), round(dur * 0.35, 1), round(dur * 0.10, 1))
    if wt == "DOWNHILL_CONDITIONING":
        return round(dur * 0.98, 1), round(dur * 1.28, 1), (round(dur * 0.80, 1), round(dur * 0.20, 1), 0.0)
    if wt == "B2B_FATIGUE_RUN":
        return round(dur * 0.90, 1), round(dur * 0.95, 1), (round(dur * 0.92, 1), round(dur * 0.08, 1), 0.0)
    if wt == "HILL_REPS":
        return round(dur * 1.25, 1), round(dur * 1.20, 1), (round(dur * 0.65, 1), round(dur * 0.10, 1), round(dur * 0.25, 1))
    if wt == "THRESHOLD":
        return round(dur * 1.32, 1), round(dur * 1.22, 1), (round(dur * 0.52, 1), round(dur * 0.10, 1), round(dur * 0.38, 1))
    if wt == "VO2MAX":
        return round(dur * 1.38, 1), round(dur * 1.30, 1), (round(dur * 0.58, 1), round(dur * 0.08, 1), round(dur * 0.34, 1))
    if wt == "CALIBRATION_LTHR_30M":
        return round(dur * 1.35, 1), round(dur * 1.25, 1), (round(dur * 0.45, 1), round(dur * 0.05, 1), round(dur * 0.50, 1))
    if wt == "ASSESSMENT_6M_MAS":
        return round(dur * 1.35, 1), round(dur * 1.28, 1), (round(dur * 0.65, 1), round(dur * 0.10, 1), round(dur * 0.25, 1))
    if wt == "ASSESSMENT_3K_CS":
        return round(dur * 1.40, 1), round(dur * 1.32, 1), (round(dur * 0.55, 1), round(dur * 0.15, 1), round(dur * 0.30, 1))
    if wt == "CALIBRATION_AET_60M":
        return round(dur * 0.90, 1), round(dur * 0.90, 1), (round(dur * 0.94, 1), round(dur * 0.06, 1), 0.0)
    if wt == "RACE_PACE_LONG":
        return round(dur * 1.05, 1), round(dur * 1.05, 1), (round(dur * 0.72, 1), round(dur * 0.22, 1), round(dur * 0.06, 1))
    # LONG_RUN
    return round(dur * 0.92, 1), round(dur * 0.95, 1), (round(dur * 0.88, 1), round(dur * 0.12, 1), 0.0)
