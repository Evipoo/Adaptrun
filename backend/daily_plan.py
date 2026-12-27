"""Daily training plan paid for from the load allowance (docs/daily-load-allowance-design.md).

`build_daily_plan()` returns 14 exact days and a weekly forecast range. It sets every distance in the app;
`sessions.py` turns the days into workouts.
"""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .allowance import (
    BREAK_DAYS, DETRAINING_FREE_DAYS, DETRAINING_MIN_KEEP, DETRAINING_PER_DAY, REPAY_DAYS, WEEKLY_GROWTH, Allowance,
    Comeback, DayFacts, available, finish_day, resume, start, todays_refill, usual_break_days,
)
from .config import EngineConfig, normalize_day_constraints, normalize_risk_tolerance, resolve_day_constraint
from .long_run import MAX_KM, MAX_WEEKS_OUT, REFERENCE_DAYS, STEP_MULT, TAPER_MULTS, LongRunSettings, post_race_recovery_weeks
from .models import RaceGoal
from .periodization import estimate_tss_per_km
from .physiology import MEDICAL_BREAK_TAGS, compute_adaptive_deload_status, compute_strain_days
from .plan_risk import LOAD_PER_KM, PlanRisk, _return_to_run_cap, risk_ceiling
from .post_race import LONG_RACE_KM, LongRace, gate_active, gate_days, hard_sessions_held, metric_fields
from .race_need import RaceNeed, race_need
from .recovery import SUGGESTED_MULT, daily_run_loads
from .season import LONG_ULTRA_KM, POST_RACE_SHARES_BY_WEEKS, RACE_WEEK_SHARE, TAPER_SHARES
from .selector import has_biometric_or_medical_strain

PLAN_DAYS = 14
MAX_FORECAST_WEEKS = MAX_WEEKS_OUT + 2
NO_RACE_FORECAST_WEEKS = 12
MAX_WEEK_SHARE = 0.45
WEEKEND_ONLY_MAX_SHARE = 0.60
NO_RACE_LONG_SHARE = 0.32
OTHER_RUNS_FLOOR = 0.80          # beyond the protected distance, other runs keep this share of their length
BUILD_WEEKS_REFERENCE = 16
HARD_SHARE = {0: 0.0, 1: 0.17, 2: 0.15}
ONE_HARD_RAMP_SPAN_KM = 10.0     # 1st hard session ramps continuously from 20 -> 30 km (T1-17)
TWO_HARD_START_TOTAL_SHARE = 0.23  # 11.5% each at 40 km (~4.6 km, >= 25 min), ramping to 30% by 50 km
TWO_HARD_RAMP_SPAN_KM = 10.0
MAX_HARD_PER_WEEK = 2
FIRST_HARD_RUN_KM = 20.0
SECOND_HARD_RUN_KM = 40.0
COLD_START_WEEKLY_KM = 20.0
MIN_FLOOR_WEEKLY_KM = 8.0
POST_COMEBACK_HOLD_DAYS = 14
POST_RACE_RETURN_DAYS = 14       # week 1 at 0.80x pre-taper long run, week 2 at 1.00x (ADR-0009, Split 2B)
POST_RACE_WK1_LONG_MULT = 0.80
LONGEST_DECAY_MIN = 0.70         # smooth break decay floor for longest_recent_km (Split 2B)
PEAK_PLATEAU_DIV = 1.26          # T1-13: hold build target at peak/1.26 until final build ramp weeks
PEAK_RAMP_WEEKS = 5
HOLD_WEEK_ANCHOR = date(2020, 1, 6)  # calendar Monday anchor for deterministic 4th-week long-run hold (T1-14)
MIN_RUN_KM = 3.0
MIN_HARD_MIN = 25                # aligned with sessions.py: below this a hard session has no room for its main set
HARD_PACE_MULT = 0.90            # blended Z2/Z4 pace relative to easy pace when converting HARD km <-> minutes
MIN_SHARE = 0.5                  # easy runs shrink to this share before long and hard runs do
KEY_RUN_MIN_SHARE = 0.7          # a long or hard run cut below this is just an easy run
PRE_RACE_KM = 5.0                # longest run on the day before a race
MIN_SINGLE_RUN_CAP_KM = 5.0
WEEK_LOAD_HEADROOM = 1.05        # saved allowance is spread out rather than spent in one week
SMALL_CHANGE = 0.10
EASY_GROWTH_BEFORE_EXTRA_RUN = 1.4
NO_RACE_BUILD_GROWTH = 0.03
RACE_RETURN_LONG = Comeback(0.82, 7, easy_only_days=0)
RACE_RETURN_SHORT = Comeback(0.88, 7, easy_only_days=0)

REASONS = {
    "NORMAL": "Fits your allowance.",
    "RISK": "Kept shorter by today's injury-risk limit.",
    "MEDICAL": "Return-to-run limit after illness or injury.",
    "SINGLE_RUN": "No run goes more than 10% beyond your longest in the last 30 days.",
    "WEEK_SHARE": "Kept to 45% of your week's distance.",
    "DAY_LIMIT": "Limited by the time you set for this day.",
    "WEEK_LIMIT": "Limited by your weekly hours.",
    "ALLOWANCE": "Kept shorter so your allowance also covers the days ahead.",
    "FATIGUE": "Lighter while recent training is absorbed.",
    "COMEBACK": "Easing back after time off.",
    "STRAIN": "Easy today: your recovery signals are down.",
    "STRAIN_SUSTAINED": "Lighter while sustained strain clears.",
    "TAPER": "Tapering for your race.",
    "RACE_RECOVERY": "Recovering from your race.",
    "RACE": "Race day.",
    "REST_DAY": "Planned rest day.",
    "REST_SAFETY": "Rest: running today would exceed your safety limits.",
    "DONE": "Already run today.",
}


def _pace_for_kind(easy_pace: float, kind: str) -> float:
    return easy_pace * HARD_PACE_MULT if kind == "HARD" else easy_pace


@dataclass
class _Inputs:
    """Everything that stays the same while days are planned."""

    today: date
    cfg: EngineConfig
    races: List[RaceGoal]
    managed: Dict[date, Tuple[str, float]]
    managed_days: Set[date]
    load_per_km: float
    easy_pace: float
    typical_runs: int
    typical_other_km: float
    build_other_km: float
    weekly_cap_km: float
    maintain: bool
    long_day: LongRunSettings
    signals: bool                 # the athlete records sleep and HRV, so future days are assumed normal
    strain_reasons: List[str] = field(default_factory=list)
    day_km: Dict[date, float] = field(default_factory=dict)  # filled in as days are looked up


@dataclass
class _Athlete:
    """What changes from day to day."""

    allowance: Allowance
    runs: Dict[date, Tuple[float, float]] = field(default_factory=dict)  # day -> (km, longest training run)
    run_minutes: Dict[date, float] = field(default_factory=dict)  # day -> actual/planned run duration in minutes
    hard_days: Set[date] = field(default_factory=set)
    ordinary: List[date] = field(default_factory=list)  # days that count toward the longest-run window
    held: Dict[date, float] = field(default_factory=dict)
    rebuild_date: Optional[date] = None
    post_comeback_days: int = 0
    post_race_return_days: int = 0


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _need_race(races: Sequence[RaceGoal], day: date) -> Optional[RaceGoal]:
    """The race this day's training is for: the next A race within 24 weeks, else the next B race."""
    near = [r for r in races if day <= r.race_date and (_monday(r.race_date) - _monday(day)).days // 7 <= MAX_WEEKS_OUT]
    for priority in ("A", "B"):
        found = [r for r in near if r.priority.upper() == priority]
        if found:
            return min(found, key=lambda r: r.race_date)
    return None


def _is_train_through(race: RaceGoal) -> bool:
    """A C race: no taper or race-week cut. Only from 40 km does it get recovery weeks."""
    return race.priority.upper() not in ("A", "B")


def _nearer_b_peak_km(races: Sequence[RaceGoal], day: date, a_race: Optional[RaceGoal]) -> float:
    """Highest peak-week need among upcoming B races falling before `a_race` within MAX_WEEKS_OUT."""
    if a_race is None or a_race.priority.upper() != "A":
        return 0.0
    return max(
        (
            race_need(r).peak_km
            for r in races
            if r.priority.upper() == "B"
            and day <= r.race_date < a_race.race_date
            and (_monday(r.race_date) - _monday(day)).days // 7 <= MAX_WEEKS_OUT
        ),
        default=0.0,
    )


def _total_hard_share(week_km: float, max_hard: int = 2) -> float:
    """Continuous total weekly share of hard running (zero flat spots at 19.9 or 39.9 km, T1-17)."""
    if max_hard <= 0 or week_km <= FIRST_HARD_RUN_KM:
        return 0.0
    one_full_km = FIRST_HARD_RUN_KM + ONE_HARD_RAMP_SPAN_KM
    if week_km <= one_full_km:
        t = (week_km - FIRST_HARD_RUN_KM) / ONE_HARD_RAMP_SPAN_KM
        return t * HARD_SHARE[1]
    if max_hard == 1:
        return HARD_SHARE[1]
    if week_km < SECOND_HARD_RUN_KM:
        span = max(1.0, SECOND_HARD_RUN_KM - one_full_km)
        t = (week_km - one_full_km) / span
        return HARD_SHARE[1] + t * (TWO_HARD_START_TOTAL_SHARE - HARD_SHARE[1])
    t = min(1.0, (week_km - SECOND_HARD_RUN_KM) / TWO_HARD_RAMP_SPAN_KM)
    return TWO_HARD_START_TOTAL_SHARE + t * (2.0 * HARD_SHARE[2] - TWO_HARD_START_TOTAL_SHARE)


def _hard_share_per_run(week_km: float, n_hard: int, max_hard: int = 2) -> float:
    if n_hard <= 0:
        return 0.0
    eff_max = min(max_hard, max(1, n_hard)) if n_hard == 1 else max(max_hard, n_hard)
    total = _total_hard_share(week_km, eff_max)
    return total / n_hard


def _week_cost(week_km: float, max_hard: int = 2) -> float:
    """Load of a week relative to running the same distance easy, parameterized by allowed hard days."""
    if max_hard <= 0:
        return 1.0
    return 1.0 + (LOAD_PER_KM["HARD"] - 1.0) * _total_hard_share(week_km, max_hard)


def growth_limit(races: Sequence[RaceGoal], day: date, cfg: EngineConfig, load_per_km: float,
                 weekly_cap_km: float, max_hard: int = 2) -> Tuple[float, float]:
    """(refill at which growth stops, weekly growth rate) for this day's race or no-race setting."""
    rate = WEEKLY_GROWTH[normalize_risk_tolerance(cfg.risk_tolerance)]
    race = _need_race(races, day)
    if race is not None:
        peak_km = max(race_need(race).peak_km, _nearer_b_peak_km(races, day, race))
        km = min(weekly_cap_km, peak_km)
    elif cfg.no_race_goal == "BUILD":
        km, rate = weekly_cap_km, min(rate, NO_RACE_BUILD_GROWTH)
    else:
        km = 0.0
    return km * load_per_km * _week_cost(km, max_hard) / 7.0, rate


def longest_recent_km(athlete: _Athlete, day: date) -> float:
    """Longest training run in the last 30 ordinary days.

    Pauses `athlete.ordinary` aging during `race_managed` blocks (Split 2 Option B) so a 3w taper +
    race + 3w recovery retains the pre-taper long run (0.80x week 1 -> 1.00x week 2), and applies
    smooth break decay down to 0.70x instead of resetting to 0 km at day 28.
    """
    window = [d for d in athlete.ordinary[-(REFERENCE_DAYS + 1):] if d < day][-REFERENCE_DAYS:]
    lookback = day - timedelta(days=REFERENCE_DAYS)
    if athlete.rebuild_date is not None:
        lookback = max(lookback, athlete.rebuild_date)
    window_max = max((athlete.runs[d][1] for d in window if d in athlete.runs), default=0.0)
    cal_max = max((longest for d, (_, longest) in athlete.runs.items() if lookback <= d < day), default=0.0)
    raw = max(window_max, cal_max)
    if raw <= 0.0:
        return 0.0
    if athlete.post_race_return_days > 7:
        return raw * POST_RACE_WK1_LONG_MULT
    # Smooth decay during/after a break (no 27->28d cliff to 5 km)
    off = athlete.allowance.days_off
    if off > DETRAINING_FREE_DAYS:
        break_mult = max(LONGEST_DECAY_MIN, 1.0 - DETRAINING_PER_DAY * (off - DETRAINING_FREE_DAYS))
        return raw * break_mult
    if athlete.post_comeback_days > 0 or athlete.allowance.comeback is not None:
        held_mult = athlete.held.get(day - timedelta(days=1), 1.0)
        return raw * max(LONGEST_DECAY_MIN, held_mult)
    return raw


def _note_day(athlete: _Athlete, day: date, km: float, longest: float, before: Allowance, medical: bool,
              duration_min: float = 0.0, is_hard: bool = False, race_managed: bool = False) -> None:
    """Keeps the running record that the longest-run and risk baselines read."""
    if km > 0.0:
        athlete.runs[day] = (km, longest)
        if duration_min > 0.0:
            athlete.run_minutes[day] = duration_min
        if is_hard:
            athlete.hard_days.add(day)
    off = 0 if km > 0.0 else before.days_off + 1
    on_break = athlete.allowance.on_break
    if before.comeback is not None and athlete.allowance.comeback is None:
        athlete.post_comeback_days = POST_COMEBACK_HOLD_DAYS
    if race_managed and not medical and not on_break:
        # Pause ordinary-day aging during taper, race, and post-race recovery blocks (Split 2 Option B).
        return
    if on_break or medical or athlete.allowance.comeback is not None:
        athlete.post_comeback_days = 0
        lost = max(0, max(off, before.days_off) - DETRAINING_FREE_DAYS)
        previous = athlete.held.get(day - timedelta(days=1), 1.0)
        athlete.held[day] = min(previous, max(DETRAINING_MIN_KEEP, 1.0 - DETRAINING_PER_DAY * lost))
        if not medical and not on_break and athlete.post_race_return_days > 0:
            athlete.post_race_return_days -= 1
    elif athlete.post_comeback_days > 0:
        athlete.held[day] = athlete.held.get(day - timedelta(days=1), 1.0)
        athlete.post_comeback_days -= 1
        athlete.ordinary.append(day)
        if athlete.post_race_return_days > 0:
            athlete.post_race_return_days -= 1
    else:
        athlete.ordinary.append(day)
        if athlete.post_race_return_days > 0:
            athlete.post_race_return_days -= 1


def _return_from_race(race: Optional[RaceGoal]) -> Optional[Comeback]:
    if race is None or post_race_recovery_weeks(race) == 0:
        return None
    return RACE_RETURN_LONG if float(race.distance_km) >= LONG_RACE_KM else RACE_RETURN_SHORT


def _last_race(races: Sequence[RaceGoal], day: date) -> Optional[RaceGoal]:
    return max(
        (r for r in races if r.race_date < day and post_race_recovery_weeks(r) > 0),
        key=lambda r: r.race_date,
        default=None,
    )


def _step(athlete: _Athlete, inp_races: Sequence[RaceGoal], managed: Set[date], day: date, load: float, km: float,
          longest: float, facts: DayFacts, need: float, growth: float, duration_min: float = 0.0,
          is_hard: bool = False) -> None:
    before = athlete.allowance
    after = finish_day(before, load, facts, need, growth)
    if day in managed and day + timedelta(days=1) not in managed:
        back = _return_from_race(_last_race(inp_races, day + timedelta(days=1)))
        if (
            back
            and not after.on_break
            and after.days_off < after.break_days
            and after.comeback is None
            and not facts.medical
        ):
            after = replace(after, comeback=back, days_off=0)
            athlete.post_race_return_days = POST_RACE_RETURN_DAYS
    athlete.allowance = after
    _note_day(athlete, day, km, longest, before, facts.medical, duration_min,
              is_hard=is_hard, race_managed=facts.race_managed)


def _signal_days(metrics: Sequence[dict]) -> Set[date]:
    """Days with both sleep and HRV recorded. One missed night pauses recovery streak in allowance.py."""
    return {date.fromisoformat(str(m["date"])[:10]) for m in metrics
            if m.get("hrv_rmssd") is not None and m.get("sleep_hours") is not None}


# --- History -----------------------------------------------------------------------------------------------

def _configured_schedule_profile(cfg: EngineConfig) -> Tuple[int, int]:
    """(available run days per week, consecutive off-days implied by the recurring schedule)."""
    recurring = normalize_day_constraints(cfg.day_constraints)
    avail = {int(k) for k, v in recurring.items() if v["role"] != "UNAVAILABLE" and int(v["max_duration_min"]) >= 20}
    configured_break = min(7, _max_rest_gap(avail) + 1) if avail else BREAK_DAYS
    return len(avail), max(BREAK_DAYS, configured_break)


def read_history(today: date, metrics: Sequence[dict], cfg: EngineConfig, races: Sequence[RaceGoal],
                 load_per_km: float, weekly_cap_km: float,
                 managed: Optional[Dict[date, Tuple[str, float]]] = None,
                 planned_rest_days: Optional[Set[date]] = None) -> _Athlete:
    """Replays logged days before `today` through the allowance."""
    rows = {date.fromisoformat(str(m["date"])[:10]): m for m in metrics}
    loads = {d: x for d, x in daily_run_loads(metrics, load_per_km).items() if d < today}
    configured_avail, configured_break = _configured_schedule_profile(cfg)
    max_hard = 2 if configured_avail >= 5 else 1 if configured_avail >= 3 else 0
    run_days = [d for d, x in loads.items() if x > 0.0]
    cold_floor = COLD_START_WEEKLY_KM * load_per_km / 7.0
    if not run_days:
        return _Athlete(start(cold_floor, cfg.risk_tolerance, cold_floor, configured_break, cold_floor=cold_floor))
    first = max(min(run_days), today - timedelta(days=400))
    days = [first + timedelta(days=i) for i in range((today - first).days)]
    if len(days) >= 28:
        head = [loads.get(d, 0.0) for d in days[:14]]
        head_daily = sum(head) / 14.0
        floor = min(cold_floor, max(MIN_FLOOR_WEEKLY_KM * load_per_km / 7.0, head_daily))
    else:
        total_load = sum(loads.get(d, 0.0) for d in days)
        weeks_observed = max(1.0, len(days) / 7.0)
        implied_weekly_km = total_load / (max(load_per_km, 0.1) * weeks_observed)
        head_daily = max(12.0, implied_weekly_km) * load_per_km / 7.0
        floor = min(
            cold_floor,
            max(MIN_FLOOR_WEEKLY_KM * load_per_km / 7.0, head_daily),
        )
    series = [loads.get(d, 0.0) for d in days]
    athlete = _Athlete(
        start(head_daily, cfg.risk_tolerance, floor, max(usual_break_days(series), configured_break), cold_floor=cold_floor)
    )
    managed_days = set(managed) if managed is not None else set(_daily_managed_schedule(races, ()))
    sustained = set(compute_strain_days(list(metrics), cfg, lookback_days=len(days)))
    race_days = {r.race_date for r in races}
    train_through_days = {r.race_date for r in races if _is_train_through(r)}
    signal_days = _signal_days(metrics)
    for d in days:
        row = rows.get(d, {})
        medical = str(row.get("state_tag") or "").upper() in MEDICAL_BREAK_TAGS
        rule_d = resolve_day_constraint(cfg, d)
        scheduled_off = rule_d["role"] == "UNAVAILABLE" or int(rule_d["max_duration_min"]) < 20
        # Recurring UNAVAILABLE days are already covered by `configured_break`; medical days are real time off.
        # Only one-off planned rest days increment `repaying` (fixes M-21).
        planned_rest = (
            planned_rest_days is not None
            and d in planned_rest_days
            and not medical
            and not scheduled_off
        )
        recent_slice = [rows[d - timedelta(days=k)] for k in (2, 1, 0) if (d - timedelta(days=k)) in rows]
        facts = DayFacts(
            strained=not medical and bool(row) and has_biometric_or_medical_strain(row, recent_slice, cfg),
            medical=medical,
            signals=d in signal_days,
            race_managed=d in managed_days or bool(row.get("post_race_recovery_active")),
            train_through=d in train_through_days,
            planned=planned_rest,
            refill_cap=SUGGESTED_MULT if d in sustained else 1.0,
        )
        km = float(row.get("run_km") or 0.0)
        duration_min = float(row.get("run_duration_min") or 0.0)
        day_load = loads.get(d, 0.0)
        is_hard = km > 0.0 and day_load >= 1.25 * km * load_per_km
        longest = 0.0 if d in race_days else float(row.get("today_max_run_km") or km)
        _step(athlete, races, managed_days, d, day_load, km, longest, facts,
              *growth_limit(races, d, cfg, load_per_km, weekly_cap_km, max_hard=max_hard),
              duration_min=duration_min, is_hard=is_hard)
    return athlete


def _run_habits(athlete: _Athlete, until: date, weeks: int) -> Tuple[int, float]:
    """(runs per week, usual distance of runs other than the weekly longest) on ordinary training weeks."""
    counts, others = [], []
    for back in range(1, weeks + 1):
        days = [until - timedelta(days=7 * back - i) for i in range(7)]
        if any(d in athlete.held for d in days):
            continue
        km = sorted((athlete.runs[d][0] for d in days if d in athlete.runs), reverse=True)
        if km:
            counts.append(len(km))
            others.extend(km[1:])
    runs = round(sum(counts) / len(counts)) if counts else 4
    return max(2, runs), sum(others) / len(others) if others else 0.0


# --- Week shape --------------------------------------------------------------------------------------------

def _day_gap(a: date, b: date) -> int:
    diff = abs((a - b).days) % 7
    return min(diff, 7 - diff)


def _max_rest_gap(active_weekdays: Set[int]) -> int:
    if not active_weekdays:
        return 7
    ordered = sorted(active_weekdays)
    gaps = [ordered[i + 1] - ordered[i] - 1 for i in range(len(ordered) - 1)]
    gaps.append(ordered[0] + 7 - ordered[-1] - 1)
    return max(gaps)


def week_template(inp: _Inputs, monday: date, week_km: float, long_km: float) -> Tuple[Dict[date, str], List[date], int]:
    """(LONG / HARD / REST per day, days an easy run may use in order of preference, number of easy runs).

    Built from the athlete's day settings. Rest days are never used.
    """
    days = [monday + timedelta(days=i) for i in range(7)]
    rules = {d: resolve_day_constraint(inp.cfg, d) for d in days}
    free = [d for d in days if rules[d]["role"] != "UNAVAILABLE" and int(rules[d]["max_duration_min"]) >= 20]
    kinds = {d: "REST" for d in days}
    long_day = inp.long_day.day_for_week(monday)[0]
    if long_day in free:
        kinds[long_day] = "LONG"
    hard: List[date] = []

    def add_hard(d: date) -> None:
        if len(hard) < MAX_HARD_PER_WEEK and all(_day_gap(d, h) > 1 for h in hard):
            hard.append(d)

    if week_km >= FIRST_HARD_RUN_KM:
        for d in free:
            if rules[d]["role"] == "PIN_SPEEDWORK" and kinds[d] == "REST":
                add_hard(d)
    target_hard = (
        2 if len(free) >= 5 and week_km >= SECOND_HARD_RUN_KM
        else 1 if len(free) >= 3 and week_km >= FIRST_HARD_RUN_KM
        else 0
    )
    while len(hard) < min(MAX_HARD_PER_WEEK, target_hard):
        options = [
            d for d in free
            if rules[d]["role"] == "AUTO" and kinds[d] == "REST" and d not in hard
            and (long_day is None or _day_gap(d, long_day) > 1)
            and all(_day_gap(d, h) > 1 for h in hard)
        ]
        if not options:
            break
        add_hard(max(options, key=lambda d: (min((_day_gap(d, h) for h in hard), default=3), -d.weekday())))
    for d in hard:
        kinds[d] = "HARD"

    others = [d for d in free if kinds[d] == "REST"]
    wanted = max(0, inp.typical_runs - (len(free) - len(others)))
    rest_km = max(0.0, week_km - long_km - _hard_share_per_run(week_km, len(hard)) * len(hard) * week_km)
    while wanted < len(others) and (
        rest_km / max(1, wanted) > EASY_GROWTH_BEFORE_EXTRA_RUN * max(5.0, inp.typical_other_km)
        or rest_km > sum(sorted((_day_km(inp, d) for d in others), reverse=True)[:wanted])
    ):
        wanted += 1
    if rest_km / max(1, wanted) < MIN_RUN_KM:
        wanted = max(1, int(rest_km / MIN_RUN_KM))

    def preference(d: date) -> tuple:
        beside_long = long_day is not None and _day_gap(d, long_day) == 1
        beside_hard = sum(_day_gap(d, h) == 1 for h in hard)
        return (rules[d]["role"] != "PIN_EASY", beside_long, beside_hard, d.weekday())

    n_easy = min(wanted, len(others))
    if 0 < n_easy < len(others):
        chosen: List[date] = []
        remaining = sorted(others, key=preference)
        active = {d.weekday() for d, k in kinds.items() if k != "REST"}
        while len(chosen) < n_easy:
            pick = min(remaining, key=lambda d: (_max_rest_gap(active | {d.weekday()}), preference(d)))
            chosen.append(pick)
            active.add(pick.weekday())
            remaining.remove(pick)
        ordered_others = chosen + remaining
    else:
        ordered_others = sorted(others, key=preference)
    return kinds, ordered_others, n_easy


def _day_km(inp: _Inputs, d: date) -> float:
    """Longest run that fits the time the athlete set for this day."""
    if d not in inp.day_km:
        rule = resolve_day_constraint(inp.cfg, d)
        minutes = 0 if rule["role"] == "UNAVAILABLE" else int(rule["max_duration_min"])
        inp.day_km[d] = minutes * 60.0 / inp.easy_pace
    return inp.day_km[d]


def day_rule(cfg: EngineConfig, d: date) -> str:
    """The athlete's setting for this day, stored with the plan so a change to it is noticed."""
    rule = resolve_day_constraint(cfg, d)
    return f"{rule['role']} {int(rule['max_duration_min'])}"


def _whole_minutes(km: float, pace: float) -> float:
    # The tolerance stops a kept run, stored to 0.01 km, from losing a minute at every daily re-plan.
    return math.floor(km * pace / 60.0 + 0.05) * 60.0 / pace


# --- One day -----------------------------------------------------------------------------------------------

class _Planner:
    def __init__(self, inp: _Inputs, athlete: _Athlete, risk: Optional[PlanRisk], facts: Dict[date, DayFacts],
                 previous: Optional[dict] = None, growth_share: float = 1.0, easy_done: float = 1.0,
                 rtr_day: int = 0, rtr_total: int = 0, long_race: Optional[LongRace] = None):
        self.inp, self.athlete, self.risk, self.facts = inp, athlete, risk, facts
        self.previous = {date.fromisoformat(d["date"]): d for d in (previous or {}).get("days", [])}
        self.fixed_until = date.fromisoformat(previous["date"]) + timedelta(days=1) if previous else None
        self.easy_done = easy_done  # share of easy distance completed, for the cautious forecast
        self.growth_share = growth_share
        self.rtr_day = rtr_day
        self.rtr_total = rtr_total
        self.long_race = long_race if long_race is not None else (risk.long_race if risk is not None else None)
        self._hard_downgraded_by_yesterday: Set[date] = set()
        self.hold_km = self.weekly_km(athlete.allowance.refill)

    def _medical_cap(self) -> float:
        if self.risk is not None:
            return self.risk.medical_cap
        return _return_to_run_cap(self.rtr_day, self.rtr_total) if self.rtr_day else 1.0

    def _max_hard_days(self) -> int:
        avail, _ = _configured_schedule_profile(self.inp.cfg)
        effective = min(avail, self.inp.typical_runs) if avail else self.inp.typical_runs
        return 2 if effective >= 5 else 1 if effective >= 3 else 0

    def weekly_km(self, refill: float, n_hard: Optional[int] = None) -> float:
        """Weekly km funded by `refill` given the actual scheduled hard-day count `n_hard` (M-01)."""
        easy_km = 7.0 * refill / self.inp.load_per_km
        max_hard = self._max_hard_days() if n_hard is None else max(0, min(MAX_HARD_PER_WEEK, int(n_hard)))
        if max_hard <= 0 or easy_km <= FIRST_HARD_RUN_KM:
            return easy_km
        lo, hi = 0.0, easy_km
        for _ in range(20):
            mid = (lo + hi) / 2.0
            lo, hi = (mid, hi) if mid * _week_cost(mid, max_hard) <= easy_km else (lo, mid)
        return lo

    def need_at(self, day: date) -> Tuple[Optional[RaceGoal], Optional[RaceNeed], float]:
        """(race, its need, weekly km at which growth stops)."""
        race = _need_race(self.inp.races, day)
        if race is not None:
            need = race_need(race)
            a_full_peak = min(self.inp.weekly_cap_km, need.peak_km)
            # T1-13: hold at peak / 1.26 until the final build ramp weeks before taper.
            # Use nominal rate (not growth_share-scaled) so cautious forecast never starts ramping earlier than full.
            weeks_left = self._build_weeks_left(day, race)
            rate = WEEKLY_GROWTH[normalize_risk_tolerance(self.inp.cfg.risk_tolerance)]
            ramp_weeks = max(PEAK_RAMP_WEEKS, math.ceil(math.log(PEAK_PLATEAU_DIV) / math.log(1.0 + max(rate, 0.01))))
            if weeks_left > ramp_weeks:
                a_target = a_full_peak / PEAK_PLATEAU_DIV
            elif weeks_left > 0 and ramp_weeks > 0:
                frac = 1.0 - (weeks_left / ramp_weeks)
                a_target = (a_full_peak / PEAK_PLATEAU_DIV) + frac * (a_full_peak - a_full_peak / PEAK_PLATEAU_DIV)
            else:
                a_target = a_full_peak
            b_cap = min(self.inp.weekly_cap_km, _nearer_b_peak_km(self.inp.races, day, race))
            eff_full_peak = max(a_full_peak, b_cap)
            target = max(a_target, b_cap)
            return race, need, min(eff_full_peak, max(target, min(self.hold_km, eff_full_peak)))
        target = self.hold_km if self.inp.maintain else self.inp.weekly_cap_km
        return None, None, min(self.inp.weekly_cap_km, target)

    def _build_weeks_left(self, day: date, race: RaceGoal) -> int:
        """Full build weeks after this one, before the target race's own taper/race rules take over."""
        target_start = _target_race_managed_start(race, self.inp.managed)
        week, n = _monday(day) + timedelta(days=7), 0
        while week < target_start:
            if week not in self.inp.managed_days:
                n += 1
            week += timedelta(days=7)
        return n

    def long_km(self, day: date, week_km: float, runs: int) -> float:
        """Just-enough long run for the week containing `day`."""
        reference = longest_recent_km(self.athlete, day)
        # T1-14: deterministic periodic long-run hold every 4th calendar week (4-week cumulative cap).
        is_hold_week = ((_monday(day) - HOLD_WEEK_ANCHOR).days // 7) % 4 == 3
        step_mult = 1.0 if is_hold_week else STEP_MULT
        cap = step_mult * reference if reference else MIN_SINGLE_RUN_CAP_KM
        share_cap = WEEKEND_ONLY_MAX_SHARE if runs <= 2 else MAX_WEEK_SHARE
        ceiling = min(MAX_KM, share_cap * week_km)
        race, need, _ = self.need_at(day)
        mode = self.inp.managed.get(day, (None, 1.0))[0]
        if mode == "taper" and race is not None:
            weeks_out = (_monday(race.race_date) - _monday(day)).days // 7
            return min(ceiling, TAPER_MULTS[-1 if weeks_out <= 1 else 0] * reference)
        if mode is not None or need is None or not reference:
            return min(ceiling, cap, (share_cap if runs <= 2 else NO_RACE_LONG_SHARE) * week_km)
        if reference >= need.long_km:
            if runs <= 2:
                keep = max(need.long_km, min(cap, 0.50 * week_km))
            elif week_km > need.peak_km:
                keep = max(need.long_km, min(reference, NO_RACE_LONG_SHARE * week_km))
            else:
                keep = need.long_km
            return min(ceiling, keep)
        rate = (need.long_km / reference) ** (1.0 / max(1, self._build_weeks_left(day, race)))
        km = min(ceiling, reference * min(step_mult, rate), need.long_km)
        if runs <= 2:
            km = max(km, min(ceiling, cap, 0.50 * week_km))
        room = week_km - max(1, runs - 1) * OTHER_RUNS_FLOOR * self.inp.build_other_km
        if km > need.protected_long_km:
            km = max(min(km, need.protected_long_km), min(km, max(room, NO_RACE_LONG_SHARE * week_km)))
        return km

    def week_shape(self, day: date, state: Allowance, facts: DayFacts) -> Tuple[Dict[date, str], float, float, float]:
        """(kinds, long km, hard km, easy km) for the week containing `day`, at the current allowance."""
        monday = _monday(day)
        mode, share = self.inp.managed.get(day, (None, 1.0))
        _, _, target = self.need_at(day)
        long_race, back = self._long_race(day), state.comeback
        medical_active = self._medical_cap() < 1.0
        returning_day = back is not None and back.easy_only_days > 0 and back.easy_only
        longest_now = longest_recent_km(self.athlete, day)
        risk_gated = False
        if self.risk is not None:
            resting_r = self.risk.score(0.0, 0.0, "EASY", longest_now)
            if resting_r["severity"] >= 1:
                risk_gated = True
            else:
                probe_hard_km = max(MIN_RUN_KM, 0.14 * self.weekly_km(state.refill, n_hard=self._max_hard_days()))
                probe_r = self.risk.score(
                    probe_hard_km, probe_hard_km * self.inp.load_per_km * LOAD_PER_KM["HARD"], "HARD", longest_now
                )
                ceiling_r = max(risk_ceiling(self.inp.cfg), resting_r["risk_pct"] + 0.5)
                risk_gated = probe_r["risk_pct"] > ceiling_r
        hard_blocked = (
            returning_day or mode == "post_race" or medical_active or gate_active(long_race, day)
            or hard_sessions_held(long_race, day) or risk_gated
        )
        allowed_hard = 0 if hard_blocked else self._max_hard_days()
        hold_km = self.weekly_km(self.athlete.allowance.refill, n_hard=allowed_hard) if hard_blocked else self.hold_km
        full = min(
            self.weekly_km(state.refill, n_hard=allowed_hard),
            max(target, min(hold_km, self.inp.weekly_cap_km)),
        )
        if mode is None:
            share = todays_refill(state, replace(facts, medical=False, strained=False)) / state.refill
        week_km = max(MIN_RUN_KM, full * share)
        runs = self.inp.typical_runs
        long_km = self.long_km(day, week_km, runs)
        kinds, easy_days, n_easy = week_template(self.inp, monday, week_km, long_km)
        for d, kind in list(kinds.items()):
            returning = back is not None and back.easy_only_days > 0 and (
                (d - day).days + back.day < back.easy_only_days or back.easy_only and d == day
            )
            d_race = self._long_race(d)
            if kind in ("HARD", "LONG") and (
                returning or mode == "post_race" or medical_active or gate_active(d_race, d)
            ):
                kinds[d] = "EASY"
            elif kind == "HARD" and (hard_sessions_held(d_race, d) or risk_gated):
                kinds[d] = "EASY"
        # Race-week sharpening: no hard run within 3 days before any race, and at most 1 hard run in a race week.
        for race in self.inp.races:
            for d, kind in list(kinds.items()):
                if kind == "HARD" and 0 < (race.race_date - d).days <= 3:
                    kinds[d] = "EASY"
        if mode == "race":
            hard_days = sorted(d for d, k in kinds.items() if k == "HARD")
            for d in hard_days[1:]:
                kinds[d] = "EASY"
        n_hard = sum(k == "HARD" for k in kinds.values())
        hard_km = _hard_share_per_run(week_km, n_hard, max(1, allowed_hard)) * week_km
        while n_hard > 1 and hard_km * _pace_for_kind(self.inp.easy_pace, "HARD") / 60.0 < MIN_HARD_MIN:
            extra_hard = max(d for d, k in kinds.items() if k == "HARD")
            kinds[extra_hard] = "EASY"
            n_hard -= 1
            hard_km = _hard_share_per_run(week_km, n_hard, max(1, allowed_hard)) * week_km
        n_easy_now = n_easy + sum(k == "EASY" for k in kinds.values())
        if "LONG" not in kinds.values():
            long_km = 0.0
        easy_km = max(0.0, week_km - long_km - n_hard * hard_km) / n_easy_now if n_easy_now else 0.0

        # Runs not done yet move to the days that are left.
        ran = {d: km for d, (km, _) in self.athlete.runs.items() if monday <= d < day and km > 0.0}
        left = n_easy - sum(kinds[d] == "REST" for d in ran)
        for d in [d for d in easy_days if d >= day][:max(0, left)]:
            kinds[d] = "EASY"
        yest_day = day - timedelta(days=1)
        yesterday = self.athlete.runs.get(yest_day, (0.0, 0.0))[0]
        ref_easy = max(self.inp.typical_other_km, easy_km, MIN_RUN_KM)
        ref_long = max(longest_recent_km(self.athlete, day), long_km)
        self._hard_downgraded_by_yesterday.discard(day)
        if kinds[day] == "HARD" and (
            yest_day in self.athlete.hard_days
            or (ref_long > 0.0 and yesterday >= max(1.35 * ref_easy, 0.80 * ref_long))
        ):
            kinds[day] = "EASY"
            self._hard_downgraded_by_yesterday.add(day)
        for race in self.inp.races:
            # Nothing long or hard the day before a race or in the two days after it.
            for offset in (-1, 0, 1, 2):
                d = race.race_date + timedelta(days=offset)
                if d in kinds and kinds[d] != "RACE":
                    kinds[d] = "RACE" if offset == 0 else "REST" if kinds[d] == "REST" else "EASY"
        # Enforce the 45% long-run share against actual achievable week distance (not theoretical allowance).
        done_other = sum(km for d, km in ran.items() if kinds.get(d) != "LONG")
        future_other = sum(
            min(hard_km if k == "HARD" else easy_km, _day_km(self.inp, d))
            for d, k in kinds.items() if d >= day and k in ("EASY", "HARD")
        )
        run_days_in_week = len({d for d, k in kinds.items() if k in ("EASY", "HARD", "LONG")} | set(ran))
        if long_km > 0.0 and mode != "taper":
            if run_days_in_week >= 3:
                max_long = (MAX_WEEK_SHARE / (1.0 - MAX_WEEK_SHARE)) * (done_other + future_other)
                race_for_wk, _, _ = self.need_at(day)
                is_marathon_build = race_for_wk is not None and float(race_for_wk.distance_km) >= 42.0
                if long_km > max_long and is_marathon_build:
                    # For marathons (>= 42 km), cut future hard sessions before shrinking the long run.
                    future_hard = sorted((d for d, k in kinds.items() if d >= day and k == "HARD"), reverse=True)
                    for hd in future_hard:
                        if long_km <= max_long:
                            break
                        kinds[hd] = "EASY"
                        n_hard -= 1
                        n_easy_now += 1
                    hard_km = _hard_share_per_run(week_km, n_hard) * week_km
                    easy_km = max(0.0, week_km - long_km - n_hard * hard_km) / n_easy_now if n_easy_now else 0.0
                    future_other = sum(
                        min(hard_km if k == "HARD" else easy_km, _day_km(self.inp, d))
                        for d, k in kinds.items() if d >= day and k in ("EASY", "HARD")
                    )
                    max_long = (MAX_WEEK_SHARE / (1.0 - MAX_WEEK_SHARE)) * (done_other + future_other)
                if long_km > max_long:
                    surplus = long_km - max_long
                    long_km = max_long
                    rem_easy = [d for d, k in kinds.items() if d >= day and k == "EASY"]
                    if rem_easy:
                        easy_km += surplus / len(rem_easy)
            else:
                long_km = min(long_km, WEEKEND_ONLY_MAX_SHARE * week_km)
                easy_km = min(easy_km, long_km)
        return kinds, long_km, hard_km, easy_km

    def _long_race(self, day: date) -> Optional[LongRace]:
        past = [r for r in self.inp.races if r.race_date < day and float(r.distance_km) >= LONG_RACE_KM
                and r.race_date >= self.inp.today]
        if past:
            last = max(past, key=lambda r: r.race_date)
            return LongRace(last.race_date, gate_days(float(last.distance_km)))
        return self.long_race

    def _affordable(self, day: date, state: Allowance, facts: DayFacts) -> Tuple[str, float, float]:
        """(kind, km, share of normal easy distance) for `day`, with the coming week paid for."""
        shapes = {}

        def shape(d: date):
            key = (_monday(d), self.inp.managed.get(d, (None, 1.0)))
            if key not in shapes:
                shapes[key] = self.week_shape(max(d, day), state, facts)
            return shapes[key]

        def distance(d: date, easy: float, hard: float, long_s: float) -> Tuple[str, float]:
            kinds, long_km, hard_km, easy_km = shape(d)
            kind = kinds[d]
            km = {"REST": 0.0, "EASY": easy * easy_km, "HARD": hard * hard_km, "LONG": long_s * long_km,
                  "RACE": 0.0}[kind]
            return kind, min(km, _day_km(self.inp, d))

        mode = self.inp.managed.get(day, (None, 1.0))[0]
        if mode is not None:
            return (*distance(day, 1.0, 1.0, 1.0), 1.0)

        credit_now = available(state, facts)
        per_day = todays_refill(state, replace(facts, strained=False, medical=False))
        race, _, target = self.need_at(day)
        protect_long = race is not None and float(race.distance_km) >= 42.0
        today_kinds = shape(day)[0]
        hold_km = self.weekly_km(state.refill, n_hard=0) if all(k != "HARD" for k in today_kinds.values()) else self.hold_km
        week_limit = max(target, min(hold_km, self.inp.weekly_cap_km))
        most = 7.0 * state.refill * WEEK_LOAD_HEADROOM
        slack = 0.05 * state.refill  # rounding of runs to whole minutes

        sunday = _monday(day) + timedelta(days=6)
        run_this_week = sum(km for d, (km, _) in self.athlete.runs.items() if _monday(day) <= d < day)
        most_this_week = max(week_limit, run_this_week) + 0.5

        def fits(easy: float, hard: float, long_s: float, day0_easy_km: Optional[float] = None) -> bool:
            balance, load_7, km_7, km_week = credit_now, 0.0, 0.0, run_this_week
            for i in range(7):
                d = day + timedelta(days=i)
                if d in self.inp.managed:
                    # Race rules set these days; count them as normal ones so nothing is spent early.
                    load_7, km_7 = load_7 + state.refill, km_7 + week_limit / 7.0
                    continue
                balance = balance + per_day if i else balance
                if i == 0 and day0_easy_km is not None:
                    kind_i, km_i = "EASY", min(day0_easy_km, _day_km(self.inp, d))
                else:
                    kind_i, km_i = distance(d, easy, hard, long_s)
                load = km_i * LOAD_PER_KM.get(kind_i, 1.0) * self.inp.load_per_km
                balance, load_7, km_7 = balance - load, load_7 + load, km_7 + km_i
                km_week += km_i if d <= sunday else 0.0
                if km_week > most_this_week:
                    return False
                # Overspending is repaid over the coming week rather than by stopping.
                owed = min(0.0, state.balance) * (1.0 - (i + 1) / REPAY_DAYS)
                if balance < owed - slack or load_7 > most or km_7 > week_limit + 0.5:
                    return False
            return True

        def largest(test, high: float) -> float:
            if test(high):
                return high
            low = 0.0
            for _ in range(12):
                mid = (low + high) / 2.0
                low, high = (mid, high) if test(mid) else (low, mid)
            return low

        # Easy runs give way first. For marathons/ultras, hard runs give way before the long run; otherwise reverse.
        ahead = [day + timedelta(days=i) for i in range(1, 7)]
        c_race = min((r.race_date for r in self.inp.races if _is_train_through(r) and r.race_date in ahead
                      and post_race_recovery_weeks(r) > 0), default=date.max)
        # Recovery weeks after a C race must not lighten the days before it: that would be a taper.
        near_managed = any(d in self.inp.managed for d in ahead
                           if d < c_race or self.inp.managed.get(d, ("", 1.0))[0] != "post_race")
        easy_high = 1.0 if (self.inp.typical_runs <= 2 or near_managed) else 1.15
        if fits(MIN_SHARE, 1.0, 1.0):
            easy, hard, long_s = largest(lambda x: fits(x, 1.0, 1.0), easy_high), 1.0, 1.0
        elif protect_long:
            if fits(MIN_SHARE, MIN_SHARE, 1.0):
                easy, hard, long_s = MIN_SHARE, largest(lambda x: fits(MIN_SHARE, x, 1.0), 1.0), 1.0
            elif fits(MIN_SHARE, MIN_SHARE, MIN_SHARE):
                easy, hard, long_s = MIN_SHARE, MIN_SHARE, largest(lambda x: fits(MIN_SHARE, MIN_SHARE, x), 1.0)
            else:
                easy = hard = long_s = largest(lambda x: fits(x, x, x), MIN_SHARE)
        else:
            if fits(MIN_SHARE, 1.0, MIN_SHARE):
                easy, hard, long_s = MIN_SHARE, 1.0, largest(lambda x: fits(MIN_SHARE, 1.0, x), 1.0)
            elif fits(MIN_SHARE, MIN_SHARE, MIN_SHARE):
                easy, hard, long_s = MIN_SHARE, largest(lambda x: fits(MIN_SHARE, x, MIN_SHARE), 1.0), MIN_SHARE
            else:
                easy = hard = long_s = largest(lambda x: fits(x, x, x), MIN_SHARE)
        kind, km = distance(day, easy, hard, long_s)
        if kind == "HARD" and hard < KEY_RUN_MIN_SHARE:
            kind = "EASY"
        elif kind == "LONG" and long_s < KEY_RUN_MIN_SHARE:
            kind = "EASY"
        # Low-volume deadlock guard: if shrinking all easy runs equally pushes today's easy run
        # below MIN_RUN_KM (which plan_day would drop to REST), check if running today at >= MIN_RUN_KM
        # while dropping later easy days in the 7-day window still preserves key runs and all limits.
        if kind == "EASY" and 0.0 < km < MIN_RUN_KM:
            if fits(0.0, hard, long_s, day0_easy_km=MIN_RUN_KM):
                _, full_easy = distance(day, 1.0, hard, long_s)
                km = largest(lambda x: fits(0.0, hard, long_s, day0_easy_km=x), max(MIN_RUN_KM, full_easy))
        key_share = long_s if kind == "LONG" else hard if kind == "HARD" else easy
        return kind, km, key_share

    def _week_minutes_left(self, day: date) -> float:
        hours = self.inp.cfg.max_weekly_run_hours
        if not hours:
            return float("inf")
        done_min = 0.0
        for i in range(day.weekday()):
            d = _monday(day) + timedelta(days=i)
            if d in self.athlete.run_minutes:
                done_min += self.athlete.run_minutes[d]
            elif d in self.athlete.runs:
                done_min += self.athlete.runs[d][0] * self.inp.easy_pace / 60.0
        return max(0.0, float(hours) * 60.0 - done_min)

    def _limit_risk(self, day: date, kind: str, km: float, longest: float) -> Tuple[str, float, float, bool]:
        """Largest run up to `km` inside the risk ceiling. Returns (kind, km, risk %, limited)."""
        if self.risk is None:
            return kind, km, 0.0, False
        per_km = self.inp.load_per_km

        def score(k: float, as_kind: str) -> dict:
            return self.risk.score(k, k * per_km * LOAD_PER_KM[as_kind], as_kind, longest)

        resting = self.risk.score(0.0, 0.0, "EASY", longest)
        if resting["severity"] >= 2:
            return "REST", 0.0, resting["risk_pct"], True
        if kind == "HARD" and resting["severity"] >= 1:  # above the athlete's caution level
            _, km, risk_pct, _ = self._limit_risk(day, "EASY", km, longest)
            return "EASY" if km else "REST", km, risk_pct, True
        # Risk that rest would not lower cannot be a reason to stop an easy run.
        ceiling = max(risk_ceiling(self.inp.cfg), resting["risk_pct"] + 0.5)
        found = score(km, kind)
        if found["risk_pct"] <= ceiling:
            return kind, km, found["risk_pct"], False
        if kind == "HARD":
            kind, found = "EASY", score(km, "EASY")
            if found["risk_pct"] <= ceiling:
                return kind, km, found["risk_pct"], True
        low, high = 0.0, km
        for _ in range(8):
            mid = (low + high) / 2.0
            low, high = (mid, high) if score(mid, kind)["risk_pct"] <= ceiling else (low, mid)
        if low < MIN_RUN_KM:
            return "REST", 0.0, resting["risk_pct"], True
        return kind, low, score(low, kind)["risk_pct"], True

    def plan_day(self, day: date, done: Optional[Tuple[float, float, float]] = None) -> dict:
        """Plans one day and moves the athlete past it. `done` is (km, longest run, load) when already run."""
        inp, facts = self.inp, self.facts.get(day, DayFacts())
        mode, _ = inp.managed.get(day, (None, 1.0))
        rule = resolve_day_constraint(inp.cfg, day)
        scheduled_off = rule["role"] == "UNAVAILABLE" or int(rule["max_duration_min"]) < 20
        race = next((r for r in inp.races if r.race_date == day), None)
        # As in read_history(): the post-race gate saves up no allowance, whatever the race's priority.
        facts = replace(facts, race_managed=mode is not None or gate_active(self._long_race(day), day),
                        train_through=race is not None and _is_train_through(race),
                        planned=day > inp.today and not scheduled_off,
                        signals=facts.signals or day > inp.today and inp.signals)
        state = resume(self.athlete.allowance)
        longest = longest_recent_km(self.athlete, day)
        balance = available(state, facts)
        risk_pct, code, limit_km = 0.0, "NORMAL", None

        duration_min = 0.0
        race_blocked = False
        if done is not None:
            km, longest_run, load = done[:3]
            duration_min = float(done[3]) if len(done) > 3 else km * inp.easy_pace / 60.0
            kind, code = "DONE", "DONE"
        elif facts.medical:
            kind, km, load, longest_run, code = "REST", 0.0, 0.0, 0.0, "REST_SAFETY"
            risk_pct = self.risk.score(0.0, 0.0, "EASY", longest)["risk_pct"] if self.risk else 0.0
            race_blocked = True
        elif race is not None:
            resting_risk = self.risk.score(0.0, 0.0, "EASY", longest) if self.risk else None
            if resting_risk is not None and resting_risk["severity"] >= 2:
                kind, km, load, longest_run, code = "REST", 0.0, 0.0, 0.0, "REST_SAFETY"
                risk_pct = resting_risk["risk_pct"]
                race_blocked = True
            else:
                kind, km, code = "RACE", float(race.distance_km), "RACE"
                load, longest_run = km * inp.load_per_km * LOAD_PER_KM["RACE"], 0.0
                duration_min = km * inp.easy_pace / 60.0
        else:
            kind, km, run_share = self._affordable(day, state, facts)
            fresh_km = km
            if kind == "REST":
                code = "REST_DAY"
            elif state.comeback is not None:
                code = "COMEBACK"
            elif mode == "taper" or mode == "race":
                code = "TAPER"
            elif mode == "post_race":
                code = "RACE_RECOVERY"
            elif facts.refill_cap < 1.0:
                code = "STRAIN_SUSTAINED"
            elif state.brake < 1.0:
                code = "FATIGUE"
            elif run_share < (0.85 if kind == "EASY" else 0.99):
                code = "ALLOWANCE"
            if facts.strained and kind != "REST":
                kind, km, code = "EASY", km * 0.6, "STRAIN"
            kind, km, code = self._keep_previous(day, kind, km, code, facts, balance)

            if any(r.race_date == day + timedelta(days=1) for r in inp.races) and kind != "REST":
                if kind in ("HARD", "LONG") or km > PRE_RACE_KM:
                    kind, km, code = "EASY", min(km, PRE_RACE_KM), "TAPER"
            elif any(1 < (r.race_date - day).days <= 3 for r in inp.races) and kind == "HARD":
                kind, km, code = "EASY", min(km, fresh_km or km), "TAPER"
            elif any(1 <= (day - r.race_date).days <= 2 for r in inp.races) and kind in ("HARD", "LONG"):
                kind, km, code = "EASY", min(km, fresh_km or km), "RACE_RECOVERY"

            yest = day - timedelta(days=1)
            yest_km = self.athlete.runs.get(yest, (0.0, 0.0))[0]
            yest_was_hard = yest in self.athlete.hard_days
            yest_was_long = False
            if kind == "HARD" and yest_km > 0.0 and not yest_was_hard:
                _, week_long_km, _, week_easy_km = self.week_shape(day, state, facts)
                ref_easy = max(inp.typical_other_km, week_easy_km, MIN_RUN_KM)
                ref_long = max(longest, week_long_km)
                yest_was_long = ref_long > 0.0 and yest_km >= max(1.35 * ref_easy, 0.80 * ref_long)
            if kind == "HARD" and (yest_was_hard or yest_was_long):
                kind, km, code = "EASY", min(km, fresh_km or km), "RISK"
            elif kind == "EASY" and code == "NORMAL" and day in self._hard_downgraded_by_yesterday:
                code = "RISK"

            long_race = self._long_race(day)
            if hard_sessions_held(long_race, day) and kind == "HARD":
                kind, km, code = "EASY", min(km, fresh_km or km), "RACE_RECOVERY"

            caps = {
                "SINGLE_RUN": min(MAX_KM, max(MIN_RUN_KM, STEP_MULT * longest)) if longest > 0 else MIN_SINGLE_RUN_CAP_KM,
                "DAY_LIMIT": _day_km(inp, day),
                "WEEK_LIMIT": self._week_minutes_left(day) * 60.0 / inp.easy_pace,
            }
            medical = self._medical_cap()
            if medical < 1.0:
                kind = "EASY" if kind != "REST" else kind
                usual = self.weekly_km(state.refill) / max(3, inp.typical_runs)
                caps["MEDICAL"] = medical * usual
            post_race = metric_fields(long_race, day)
            if post_race["post_race_recovery_active"]:
                if kind in ("HARD", "LONG"):
                    kind = "EASY"
                if kind != "REST":
                    code = "RACE_RECOVERY"
                usual = self.weekly_km(state.refill) / max(3, inp.typical_runs)
                caps["RACE_RECOVERY"] = post_race["post_race_volume_cap_pct"] * usual
            tight = min(caps, key=caps.get)
            limit_km = _whole_minutes(self._limit_risk(day, "EASY", caps[tight], longest)[1], inp.easy_pace)
            if kind != "REST" and caps[tight] < km:
                km, code = caps[tight], tight
            if kind != "REST" and km <= 0.0:
                kind, km = "REST", 0.0
            if kind == "LONG" and mode != "taper":
                monday = _monday(day)
                ran_days = {d for d, (k_val, _) in self.athlete.runs.items() if monday <= d < day and k_val > 0.0}
                kinds_wk, _, hard_km_wk, easy_km_wk = self.week_shape(day, state, facts)
                other_days = {d for d, k_val in kinds_wk.items() if k_val in ("EASY", "HARD") and d > day} | ran_days
                if len(other_days | {day}) >= 3:
                    done_other = sum(
                        k_val for d, (k_val, _) in self.athlete.runs.items()
                        if monday <= d < day and kinds_wk.get(d) != "LONG"
                    )
                    future_other = sum(
                        min(hard_km_wk if k_val == "HARD" else easy_km_wk, _day_km(inp, d))
                        for d, k_val in kinds_wk.items() if d > day and k_val in ("EASY", "HARD")
                    )
                    share_cap = NO_RACE_LONG_SHARE if self.need_at(day)[1] is None else MAX_WEEK_SHARE
                    max_long_share = (share_cap / (1.0 - share_cap)) * (done_other + future_other)
                    if max_long_share < km:
                        if share_cap == NO_RACE_LONG_SHARE and max_long_share < MIN_RUN_KM:
                            kind, km = "EASY", min(km, max(MIN_RUN_KM, easy_km_wk))
                        else:
                            km, code = max_long_share, "WEEK_SHARE"
            if kind == "HARD" and km * _pace_for_kind(inp.easy_pace, "HARD") / 60.0 < MIN_HARD_MIN:
                kind = "EASY"
            if kind != "REST":
                orig_kind, orig_km = kind, km
                kind, km, risk_pct, limited = self._limit_risk(day, kind, km, longest)
                if limited:
                    code = "REST_SAFETY" if kind == "REST" else "RISK"
                    # M-01: when a HARD day is downgraded to EASY (not resting-gated), preserve its load
                    # within caps and risk ceiling so hard-only risk-gated athletes do not detrain.
                    if orig_kind == "HARD" and kind == "EASY" and km > 0.0:
                        easy_cap = caps[tight]
                        target_easy_km = min(orig_km * LOAD_PER_KM["HARD"], easy_cap)
                        if target_easy_km > km:
                            _, scaled_km, scaled_risk, _ = self._limit_risk(day, "EASY", target_easy_km, longest)
                            if scaled_km > km:
                                km, risk_pct = scaled_km, scaled_risk
                pace_k = _pace_for_kind(inp.easy_pace, kind)
                km = _whole_minutes(km, pace_k)
                if kind == "HARD" and km * pace_k / 60.0 < MIN_HARD_MIN:
                    kind = "EASY"
                    pace_k = inp.easy_pace
                    km = _whole_minutes(km, pace_k)
                if kind != "REST" and km < MIN_RUN_KM - 0.1:
                    kind, km = "REST", 0.0
                    if code not in ("RACE_RECOVERY", "MEDICAL"):
                        own_choice = not limited and code in ("NORMAL", "ALLOWANCE", "FATIGUE", "STRAIN_SUSTAINED")
                        code = "ALLOWANCE" if own_choice else "REST_SAFETY"
            if kind == "EASY":
                km *= self.easy_done
            if kind == "REST":
                km = 0.0
                risk_pct = self.risk.score(0.0, 0.0, "EASY", longest)["risk_pct"] if self.risk else 0.0
            pace_k = _pace_for_kind(inp.easy_pace, kind)
            load, longest_run = km * inp.load_per_km * LOAD_PER_KM.get(kind, 1.0), km
            duration_min = km * pace_k / 60.0

        need_refill, rate = growth_limit(inp.races, day, inp.cfg, inp.load_per_km, inp.weekly_cap_km,
                                         max_hard=self._max_hard_days())
        refill_today = todays_refill(state, facts)
        is_hard_day = kind in ("HARD", "RACE") or (done is not None and km > 0.0 and load >= 1.25 * km * inp.load_per_km)
        _step(self.athlete, inp.races, inp.managed_days, day, load, km, longest_run, facts, need_refill,
              rate * self.growth_share, duration_min=duration_min, is_hard=is_hard_day)
        if race is not None and not race_blocked and km >= LONG_RACE_KM:
            new_lr = LongRace.from_metrics(
                {"last_long_race_date": day.isoformat(), "last_long_race_gate_days": gate_days(km)}, day)
            self.long_race = new_lr
            if self.risk is not None:
                self.risk.long_race = new_lr
        if self.risk is not None:
            self.risk.finish_day(km, load, "EASY" if kind in ("REST", "DONE") else kind, longest, self.athlete.held.get(day))
        elif self.rtr_day:
            self.rtr_day = self.rtr_day + 1 if self.rtr_day < self.rtr_total else 0
        reason_text = REASONS[code]
        if code == "STRAIN_SUSTAINED" and inp.strain_reasons:
            reason_text = f"{reason_text} ({', '.join(inp.strain_reasons)})"
        return {
            "date": day.isoformat(), "kind": kind, "km": round(km, 2), "minutes": int(round(duration_min)),
            "load": round(load, 1), "refill": round(refill_today, 1), "balance_before": round(balance, 1),
            "balance_after": round(self.athlete.allowance.balance, 1), "risk_pct": round(risk_pct, 1),
            "code": code, "reason": reason_text, "day_rule": day_rule(inp.cfg, day),
            "risk_tolerance": normalize_risk_tolerance(inp.cfg.risk_tolerance),
            # Most the safety limits allow today, whatever the plan asks for.
            "limit_km": None if limit_km is None else round(max(limit_km, km), 1),
        }

    def _keep_previous(self, day: date, kind: str, km: float, code: str, facts: DayFacts, balance: float):
        """Days shown as fixed (today and tomorrow of the last plan) stay; others ignore small changes.

        Safety limits are applied afterwards, so they can still shorten a fixed day.
        """
        old = self.previous.get(day)
        if not old or old.get("kind") not in ("REST", "EASY", "HARD", "LONG"):
            return kind, km, code
        old_kind, old_km = old["kind"], float(old["km"])
        if old.get("day_rule", day_rule(self.inp.cfg, day)) != day_rule(self.inp.cfg, day):
            return kind, km, code  # the athlete changed or swapped this day
        if old.get("risk_tolerance") and old["risk_tolerance"] != normalize_risk_tolerance(self.inp.cfg.risk_tolerance):
            return kind, km, code  # the athlete changed risk tolerance
        if day <= self.fixed_until and self.inp.cfg.plan_keep_two_days_fixed:
            state = self.athlete.allowance
            if state.on_break or (state.comeback is not None and state.comeback.easy_only and old_kind in ("HARD", "LONG")):
                # Time off since that plan was made: keep the day, but as an easy run no longer than now allowed.
                capped_km = min(km, old_km)
                if capped_km <= 0.0:
                    return "REST", 0.0, "COMEBACK" if old_km else "REST_DAY"
                return "EASY", capped_km, "COMEBACK"
            if old_kind == "HARD" and state.balance < -0.5 * state.refill:
                capped_km = min(km, old_km)
                return ("EASY", capped_km, "RISK") if capped_km > 0.0 else ("REST", 0.0, "REST_SAFETY")
            if facts.strained and old_kind != "REST":
                return "EASY", 0.6 * old_km, "STRAIN"
            return old_kind, old_km, old["code"]
        cost = old_km * LOAD_PER_KM.get(old_kind, 1.0) * self.inp.load_per_km
        if old_kind == kind and not facts.strained and abs(old_km - km) < SMALL_CHANGE * old_km and cost <= balance:
            return kind, old_km, code
        return kind, km, code


# --- Whole plan --------------------------------------------------------------------------------------------

def _managed_weeks(weeks: Sequence[dict]) -> Dict[date, Tuple[str, float]]:
    """Taper, race and post-race days with their share of normal volume, from the race rules already in the plan."""
    out: Dict[date, Tuple[str, float]] = {}
    for week in weeks:
        mode = week.get("plan_mode")
        if mode in ("taper", "race", "post_race") and week.get("volume_multiplier"):
            monday = date.fromisoformat(week["start_date"])
            out.update({monday + timedelta(days=i): (mode, float(week["volume_multiplier"])) for i in range(7)})
    return out


def _daily_managed_schedule(races: Sequence[RaceGoal], weeks: Sequence[dict]) -> Dict[date, Tuple[str, float]]:
    """Shared taper, race and post-race days for both history replay and future planning.

    Uses the unified static taper and distance-scaled post-race recovery tables from `season.py`
    (Split 3A, M-17) so races follow identical distance-based recovery schedules.
    A C race under 40 km has none, and no C race cuts the days before it.
    """
    out = _managed_weeks(weeks)
    for r in races:
        prio, dist = r.priority.upper(), float(r.distance_km)
        race_monday = _monday(r.race_date)
        if prio == "A":
            before = 3 if dist > LONG_ULTRA_KM else 2
            taper_shares = TAPER_SHARES[before]
            after = post_race_recovery_weeks(r)
            post_shares = POST_RACE_SHARES_BY_WEEKS[after]
            for idx, w in enumerate(range(-before, 0)):
                wk = race_monday + timedelta(weeks=w)
                if wk not in out:
                    out.update({wk + timedelta(days=i): ("taper", taper_shares[idx]) for i in range(7)})
            if race_monday not in out:
                out.update({race_monday + timedelta(days=i): ("race", RACE_WEEK_SHARE) for i in range(7)})
            for w in range(1, after + 1):
                wk = race_monday + timedelta(weeks=w)
                if wk not in out:
                    out.update({wk + timedelta(days=i): ("post_race", post_shares[w - 1]) for i in range(7)})
        else:
            after = post_race_recovery_weeks(r)
            if after > 0:
                post_shares = POST_RACE_SHARES_BY_WEEKS[after]
                if prio == "B" and dist >= LONG_RACE_KM and race_monday not in out:
                    out.update({race_monday + timedelta(days=i): ("race", RACE_WEEK_SHARE) for i in range(7)})
                for w in range(1, after + 1):
                    wk = race_monday + timedelta(weeks=w)
                    if wk not in out:
                        out.update({wk + timedelta(days=i): ("post_race", post_shares[w - 1]) for i in range(7)})
    return out


def _target_race_managed_start(race: RaceGoal, managed: Dict[date, Tuple[str, float]]) -> date:
    """Earliest Monday of the target race's own taper/race block."""
    wk = _monday(race.race_date)
    while wk - timedelta(days=7) in managed and managed[wk - timedelta(days=7)][0] in ("taper", "race"):
        wk -= timedelta(days=7)
    return wk


def _by_week(days: Sequence[dict]) -> Dict[date, List[dict]]:
    out: Dict[date, List[dict]] = {}
    for d in days:
        out.setdefault(_monday(date.fromisoformat(d["date"])), []).append(d)
    return out


def _run_km(days: Sequence[dict]) -> float:
    return sum(d["km"] for d in days if d["kind"] != "RACE")


def _project(inp: _Inputs, athlete: _Athlete, facts: Dict[date, DayFacts], done, weeks: int,
             rtr_day: int = 0, rtr_total: int = 0, long_race: Optional[LongRace] = None, **how) -> List[dict]:
    planner = _Planner(inp, deepcopy(athlete), None, facts, rtr_day=rtr_day, rtr_total=rtr_total,
                       long_race=long_race, **how)
    n_days = (_monday(inp.today) + timedelta(days=7 * weeks) - inp.today).days
    return [planner.plan_day(inp.today + timedelta(days=i), done if i == 0 else None) for i in range(n_days)]


def _forecast(inp: _Inputs, athlete: _Athlete, days: Sequence[dict], full: Sequence[dict],
              cautious: Sequence[dict]) -> List[dict]:
    """Likely weekly range: running everything planned, against 85% of easy distance and half the growth.

    Weeks inside the exact 14 days use those days, which also respect the injury-risk ceiling.
    """
    exact = _by_week(days)
    full_weeks, low_weeks = _by_week(full), _by_week(cautious)
    logged = [(d, athlete.runs.get(d, (0.0, 0.0))[0]) for d in
              (_monday(inp.today) + timedelta(days=i) for i in range(inp.today.weekday()))]
    out = []
    for monday, projected in full_weeks.items():
        complete = monday + timedelta(days=6) <= date.fromisoformat(days[-1]["date"])
        week = exact[monday] if complete else projected
        before = sum(km for _, km in logged) if monday == _monday(inp.today) else 0.0
        high = _run_km(week)
        low = min(high, _run_km(low_weeks[monday])) if monday in low_weeks else None
        out.append({
            "week_start": monday.isoformat(), "high_km": round(high + before),
            "low_km": None if low is None else round(low + before),
            "load": round(sum(d["load"] for d in week if d["kind"] != "RACE") + before * inp.load_per_km),
            "long_km": round(max((d["km"] for d in week if d["kind"] == "LONG"), default=0.0), 1) or None,
        })
    return out


def _reach(need: RaceNeed, race: RaceGoal, inp: _Inputs, athlete: _Athlete, full: Sequence[dict]) -> dict:
    """The peak week and longest run the plan reaches before the target race's own taper/race rules start."""
    stop = min(race.race_date, _target_race_managed_start(race, inp.managed)).isoformat()
    days = [d for d in full if d["date"] < stop]
    peak = max((_run_km(week) for week in _by_week(days).values()), default=0.0)
    longest = max([longest_recent_km(athlete, inp.today)] + [d["km"] for d in days if d["kind"] == "LONG"])
    raced = max((float(r.distance_km) for r in inp.races if inp.today <= r.race_date < race.race_date), default=0.0)
    warnings = []
    if days and peak < 0.95 * need.peak_km:
        warnings.append(f"The plan reaches about {peak:.0f} km a week before {race.name}, short of the {need.peak_km:.0f} km "
                        "it aims for. A lower ambition or a later race would fit better.")
    if days and max(longest, raced) < need.protected_long_km - 0.5:
        warnings.append(f"The longest run reaches about {longest:.0f} km before {race.name}, short of "
                        f"{need.protected_long_km:.0f} km. A longer build or a lower ambition would fit better.")
    return {"peak_week_km": round(peak, 1), "longest_run_km": round(longest, 1), "warnings": warnings}


def build_daily_plan(
    today: date, metrics: Sequence[dict], zones: Optional[dict], cfg: EngineConfig, races: Sequence[RaceGoal],
    weeks: Sequence[dict], previous: Optional[dict] = None, ran_today: bool = False,
    outlook: bool = True, planned_rest_days: Optional[Set[date]] = None,
) -> dict:
    """The daily allowance plan.

    `weeks` come from `season.build_season()`: their race rules, and how far ahead to forecast. `previous` is the
    last plan this function returned. `outlook=False` skips everything beyond the 14 days.
    """
    metrics = [m for m in metrics if str(m["date"])[:10] <= today.isoformat()]
    races = sorted(races, key=lambda r: r.race_date)
    load_per_km = estimate_tss_per_km(list(metrics))
    zone2 = next((z for z in (zones or {}).get("zones", []) if z["zone"] == "Z2"), None)
    pace = (float(zone2["pace_fast_sec"]) + float(zone2["pace_slow_sec"])) / 2.0 if zone2 else 330.0
    recurring = normalize_day_constraints(cfg.day_constraints)
    day_minutes = sum(
        0 if c["role"] == "UNAVAILABLE" else int(c["max_duration_min"])
        for c in recurring.values()
    )
    minutes = min(day_minutes, float(cfg.max_weekly_run_hours) * 60.0) if cfg.max_weekly_run_hours else day_minutes
    weekly_cap_km = minutes * 60.0 / pace
    managed = _daily_managed_schedule(races, weeks)
    athlete = read_history(today, metrics, cfg, races, load_per_km, weekly_cap_km,
                           managed=managed, planned_rest_days=planned_rest_days)
    signal_days = _signal_days(metrics)
    row = next((m for m in reversed(metrics) if str(m["date"])[:10] == today.isoformat()), {})
    rtr_day = int(row.get("rtr_day") or 0) if row.get("rtr_gate_active") else 0
    rtr_total = int(row.get("rtr_total_days") or 0)
    race = _need_race(races, today)
    build_start = min(today, _monday(race.race_date) - timedelta(weeks=BUILD_WEEKS_REFERENCE)) if race else today
    configured_avail, _ = _configured_schedule_profile(cfg)
    runs, other_km = _run_habits(athlete, today, 8)
    if configured_avail:
        runs = max(1, min(runs, configured_avail))
    _, build_other = _run_habits(athlete, build_start, 4)
    deload_status = compute_adaptive_deload_status(list(metrics), cfg)
    strain_reasons: List[str] = list(deload_status.get("reasons") or []) if deload_status["recommended"] else []
    inp = _Inputs(
        today=today, cfg=cfg, races=list(races), managed=managed, managed_days=set(managed), load_per_km=load_per_km,
        easy_pace=pace, typical_runs=runs, typical_other_km=other_km, build_other_km=build_other or other_km,
        weekly_cap_km=weekly_cap_km, maintain=cfg.no_race_goal != "BUILD",
        long_day=LongRunSettings(cfg=cfg), signals=today in signal_days, strain_reasons=strain_reasons,
    )
    medical = str(row.get("state_tag") or "").upper() in MEDICAL_BREAK_TAGS
    strained = bool(row) and not medical and has_biometric_or_medical_strain(row, metrics[-3:], cfg)
    facts = {today: DayFacts(strained=strained, medical=medical, signals=today in signal_days)}
    if deload_status["recommended"]:
        # ADR-0008: assume sustained strain lasts 7 days in total, or 2 more days if it has already lasted longer.
        sustained = set(compute_strain_days(list(metrics), cfg, lookback_days=21))
        prior_days = 0
        check = today - timedelta(days=1)
        while check in sustained:
            prior_days += 1
            check -= timedelta(days=1)
        hold_days = max(2, 7 - prior_days)
        for i in range(hold_days):
            d = today + timedelta(days=i)
            facts[d] = replace(facts.get(d, DayFacts()), refill_cap=SUGGESTED_MULT)
    done = None
    if ran_today:
        km = float(row.get("run_km") or 0.0)
        done_min = float(row.get("run_duration_min") or 0.0) or km * pace / 60.0
        is_race_today = any(r.race_date == today for r in races)
        longest_today = 0.0 if is_race_today else float(row.get("today_max_run_km") or km)
        done = (km, longest_today, float(row.get("run_tss") or km * load_per_km), done_min)

    long_race = LongRace.from_metrics(row or (metrics[-1] if metrics else {}), today)
    risk = PlanRisk(today, metrics, cfg, athlete.held, long_race)
    planner = _Planner(inp, deepcopy(athlete), risk, facts, previous, long_race=long_race)
    days = [planner.plan_day(today + timedelta(days=i), done if i == 0 else None) for i in range(PLAN_DAYS)]

    state = resume(athlete.allowance)
    lighter_codes = ("FATIGUE", "STRAIN_SUSTAINED")
    lighter = 0
    for i, d in enumerate(days):
        if d["code"] in lighter_codes:
            lighter += 1
        elif i == 0 and (d["code"] in ("STRAIN", "REST_DAY", "REST_SAFETY") or d["kind"] == "REST"):
            continue
        elif lighter and d["kind"] == "REST":
            lighter += 1
        else:
            break
    result = {
        "date": today.isoformat(),
        "days": days,
        "allowance": {
            "balance": days[0]["balance_before"], "refill_per_day": round(state.refill, 1),
            "refill_today": days[0]["refill"], "weekly_km": round(planner.weekly_km(state.refill), 1),
            "load_per_km": load_per_km, "fatigue_pct": round(100.0 * state.debt_ratio),
            "risk_ceiling_pct": round(risk_ceiling(cfg), 1), "days_off": athlete.allowance.days_off,
            "comeback_share": round(state.comeback.share, 2) if state.comeback else None,
        },
        "easy_pace": round(pace, 1),
        "longest_recent_km": round(longest_recent_km(athlete, today), 2),
        "lighter_days": lighter,
        "strain_reasons": strain_reasons,
        "need": None,
        "forecast": [],      # every week of the season; only the first `forecast_weeks` have a range
        "forecast_weeks": 0,
        "outline": [],       # the likely kind and load of each day after the 14 exact ones
    }
    shown = 0
    if outlook:
        shown = (_monday(race.race_date) - _monday(today)).days // 7 + 3 if race else NO_RACE_FORECAST_WEEKS
        shown = min(shown, MAX_FORECAST_WEEKS, len(weeks))
        full = _project(inp, athlete, facts, done, len(weeks), rtr_day=rtr_day, rtr_total=rtr_total, long_race=long_race)
        cautious = _project(inp, athlete, facts, done, shown, rtr_day=rtr_day, rtr_total=rtr_total,
                            long_race=long_race, growth_share=0.5, easy_done=0.85)
        result["forecast"] = _forecast(inp, athlete, days, full, cautious)
        result["forecast_weeks"] = shown
        result["outline"] = [{"date": d["date"], "kind": d["kind"], "load": d["load"]} for d in full[PLAN_DAYS:]]
    if race is not None:
        need = race_need(race)
        result["need"] = {
            "race_id": race.race_id, "race": race.name, "race_date": race.race_date.isoformat(),
            "peak_week_km": need.peak_km, "long_run_km": need.long_km, "protected_long_run_km": need.protected_long_km,
            "source": need.source, "confidence": need.confidence,
        }
        if outlook:
            result["need"]["outlook"] = _reach(need, race, inp, athlete, full)
    return result
