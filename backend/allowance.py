"""Daily training-load allowance (docs/daily-load-allowance-design.md, sections 1 and 4).

The allowance is a balance of running load: it refills every day and running spends it. One state machine
is used for logged history and for the planned future, so rebuilding a plan replays the same decisions.

Rates, limits and comeback steps are planning heuristics, not validated physiological quantities.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Optional, Sequence, Tuple

from .config import normalize_risk_tolerance
from .recovery import RecoveryState, absorb_load, debt_limit, steady_state

WEEKLY_GROWTH = {"VERY_LOW": 0.025, "LOW": 0.040, "NORMAL": 0.055, "HIGH": 0.070, "VERY_HIGH": 0.085}
GROWTH_MIN_ABSORBED = 0.90        # refill only grows when the last 7 days averaged this share of it
MAX_BALANCE_DAYS = 3.0
MIN_BALANCE_DAYS = -1.0           # sustained overload is the fatigue brake's job; counting it here too would stop all running
BRAKE_START, BRAKE_FULL = 0.75, 1.25  # shares of the recovery-debt limit (no wearable mileage bonus)
BRAKE_DEPTH = 0.30
REPAY_DAYS = 7                    # overspending is repaid over this many days
STRAIN_REFILL = 0.60
MAX_REFILL_OVER_ABSORBED = 1.05   # stops the refill drifting above what is actually being run
RECENT_DAYS = 28

BREAK_DAYS = 3
MAX_PLANNED_GAP_DAYS = 7          # absolute calendar-gap cap before a gap counts as a break
MAX_WEEKEND_BALANCE_DAYS = 6.0    # balance-cap ceiling for weekend-only runners
REBUILD_DAYS = 28                 # historical reference marker; detraining is continuous across days 13..63
DETRAINING_FREE_DAYS = 13
DETRAINING_PER_DAY = 0.01
DETRAINING_MIN_KEEP = 0.50        # continuous decay across days 14..63 bottoms out at 0.50x pre-break refill
# (minimum days off, first refill, days until full refill) — retained for medical breaks.
COMEBACK_STEPS = ((14, 0.45, 35), (7, 0.60, 21), (3, 0.85, 7))
# Smooth non-medical comeback knots: (days_off, first_share, length_days, easy_only_days).
COMEBACK_KNOTS = (
    (3,  0.90, 4,  3),
    (7,  0.75, 10, 5),
    (10, 0.61, 18, 7),
    (14, 0.55, 22, 7),
    (28, 0.45, 35, 7),
)
COMEBACK_TOLERANCE_SCALE = {
    "VERY_LOW": 1.25,
    "LOW": 1.10,
    "NORMAL": 1.00,
    "HIGH": 0.80,
    "VERY_HIGH": 0.65,
}
EASY_RUNS_AFTER_BREAK = 3
EASY_DAYS_AFTER_BREAK = 7


@dataclass(frozen=True, slots=True)
class Comeback:
    first: float                  # refill share on the first day back
    length: int                   # days until the refill is full again
    day: int = 0                  # completed days since returning
    runs: int = 0                 # completed runs since returning
    easy_only_days: int = EASY_DAYS_AFTER_BREAK
    easy_only_runs: int = EASY_RUNS_AFTER_BREAK

    @property
    def share(self) -> float:
        return min(1.0, self.first + (1.0 - self.first) * self.day / self.length)

    @property
    def easy_only(self) -> bool:
        return self.easy_only_days > 0 and (self.day < self.easy_only_days or self.runs < self.easy_only_runs)


@dataclass(frozen=True, slots=True)
class DayFacts:
    """What is known about one day besides its load."""

    strained: bool = False        # poor sleep, HRV or another recovery signal
    medical: bool = False         # tagged ill or injured
    race_managed: bool = False    # taper, race and post-race days follow their own rules
    train_through: bool = False   # C-race day: its load must not lift the refill's 28-day averages
    signals: bool = False         # sleep and HRV were both recorded, so `strained` can be trusted
    planned: bool = False         # a future day: rest chosen by the plan is not time off
    refill_cap: float = 1.0       # e.g. a sustained-strain reduction


@dataclass(frozen=True, slots=True)
class Allowance:
    refill: float                 # R: load per day before any reduction
    balance: float
    fatigue: RecoveryState
    tolerance: str
    floor: float
    break_days: int = BREAK_DAYS  # consecutive days off that count as a break for this athlete
    days_off: int = 0
    recovered_days: int = 0       # days in a row with sleep and HRV recorded and normal
    repaying: int = 0             # days of this gap that are not part of a break: repaying overspending, or planned rest
    comeback: Optional[Comeback] = None
    recent: Tuple[float, ...] = ()  # loads of the last 28 ordinary training days, newest last
    calendar: Tuple[float, ...] = ()  # loads of the last 28 days of any kind, a C race counted as one normal day
    race_extra: Tuple[float, ...] = ()  # the part of `recent` that is C-race load beyond one normal day
    missed_signal_days: int = 0   # consecutive days without both sleep and HRV recorded
    cold_floor: Optional[float] = None  # established-athlete minimum keep floor (e.g. 20 km/wk equiv)
    medical_break: bool = False   # whether any zero-run day in the current streak off was medical
    lead_in_off: int = 0          # zero-run days appended to `recent` before `resting` kicked in

    @property
    def on_break(self) -> bool:
        return (self.days_off - self.repaying >= self.break_days) or (self.days_off >= max(MAX_PLANNED_GAP_DAYS, self.break_days))

    @property
    def debt_ratio(self) -> float:
        return self.fatigue.debt / debt_limit(self.tolerance)

    @property
    def brake(self) -> float:
        over = (self.debt_ratio - BRAKE_START) / (BRAKE_FULL - BRAKE_START)
        return 1.0 - BRAKE_DEPTH * min(1.0, max(0.0, over))


def comeback_after(days_off: int, current: Optional[Comeback] = None,
                   tolerance: str = "NORMAL", medical: bool = False) -> Comeback:
    if medical:
        first, length = next(((f, n) for least, f, n in COMEBACK_STEPS if days_off >= least), COMEBACK_STEPS[-1][1:])
        easy_days, easy_runs = EASY_DAYS_AFTER_BREAK, EASY_RUNS_AFTER_BREAK
    else:
        ks = COMEBACK_KNOTS
        if days_off <= ks[0][0]:
            f, length_f, easy_f = ks[0][1], float(ks[0][2]), float(ks[0][3])
        elif days_off >= ks[-1][0]:
            f, length_f, easy_f = ks[-1][1], float(ks[-1][2]), float(ks[-1][3])
        else:
            f, length_f, easy_f = ks[-1][1], float(ks[-1][2]), float(ks[-1][3])
            for (d0, f0, l0, e0), (d1, f1, l1, e1) in zip(ks, ks[1:]):
                if days_off <= d1:
                    t = (days_off - d0) / (d1 - d0)
                    f = f0 + t * (f1 - f0)
                    length_f = l0 + t * (l1 - l0)
                    easy_f = e0 + t * (e1 - e0)
                    break
        scale = COMEBACK_TOLERANCE_SCALE[normalize_risk_tolerance(tolerance)]
        first = round(max(0.35, min(0.95, 1.0 - (1.0 - f) * scale)), 4)
        length = max(3, int(round(length_f * scale)))
        easy_days = max(2, min(EASY_DAYS_AFTER_BREAK, length, int(round(easy_f * scale))))
        easy_runs = max(1, min(EASY_RUNS_AFTER_BREAK, (easy_days + 1) // 2))
    if current is not None and current.share < first:
        # A second break during a comeback resumes from where the first one had got to.
        first, length = current.share, max(length, current.length - current.day)
        easy_days = max(easy_days, current.easy_only_days - current.day)
        easy_runs = max(easy_runs, current.easy_only_runs - current.runs)
    return Comeback(first, length, easy_only_days=easy_days, easy_only_runs=easy_runs)


def start(daily_load: float, tolerance: str, floor: float, break_days: int = BREAK_DAYS,
          cold_floor: Optional[float] = None) -> Allowance:
    """An athlete in steady training at `daily_load`."""
    load = max(float(daily_load), floor)
    return Allowance(
        refill=load, balance=load, fatigue=steady_state(load, floor), floor=floor,
        tolerance=normalize_risk_tolerance(tolerance), break_days=max(BREAK_DAYS, int(break_days)), recent=(load,) * RECENT_DAYS,
        calendar=(load,) * RECENT_DAYS, cold_floor=cold_floor,
    )


def resume(state: Allowance) -> Allowance:
    """The state an athlete on a break returns to if they run today. Unchanged when not on a break."""
    if not state.on_break:
        return state
    # Use full `state.days_off` for detraining and comeback tier (repaying only affects `on_break` detection).
    days_off = state.days_off
    # Continuous detraining past day 13 down to DETRAINING_MIN_KEEP (0.50x) across days 14..63.
    # Never collapses established athletes below cold_floor (e.g. 20 km/wk) even if stale `state.floor < cold_floor`.
    kept = max(DETRAINING_MIN_KEEP, 1.0 - DETRAINING_PER_DAY * max(0, days_off - DETRAINING_FREE_DAYS))
    keep_floor = state.floor
    if state.cold_floor is not None and state.refill >= state.cold_floor:
        keep_floor = max(keep_floor, state.cold_floor)
    new_refill = max(keep_floor, state.refill * kept)
    fatigue = replace(state.fatigue, chronic=max(keep_floor, state.fatigue.chronic * kept))
    recent = tuple(max(0.0, r * kept) for r in state.recent)
    race_extra = tuple(x * kept for x in state.race_extra)
    return replace(
        state,
        refill=new_refill,
        balance=min(state.balance, new_refill),
        fatigue=fatigue,
        recent=recent,
        race_extra=race_extra,
        days_off=0,
        repaying=0,
        medical_break=False,
        comeback=comeback_after(days_off, state.comeback, tolerance=state.tolerance, medical=state.medical_break),
    )


def todays_refill(state: Allowance, facts: DayFacts = DayFacts()) -> float:
    """Load added to the balance at the start of a day. On a break, pass the state through `resume()` first."""
    if facts.medical:
        return 0.0
    # Repayment offsets the fatigue brake only; it never weakens biometric STRAIN_REFILL or sustained refill_cap.
    repaid = max(0.0, -state.balance) / (REPAY_DAYS * state.refill)
    share = min(min(1.0, state.brake + repaid), facts.refill_cap, STRAIN_REFILL if facts.strained else 1.0)
    return state.refill * share * (state.comeback.share if state.comeback else 1.0)


def available(state: Allowance, facts: DayFacts = DayFacts()) -> float:
    """Balance once the day's refill has been added."""
    max_days = min(MAX_WEEKEND_BALANCE_DAYS, max(MAX_BALANCE_DAYS, float(state.break_days)))
    return min(max_days * state.refill, state.balance + todays_refill(state, facts))


def finish_day(state: Allowance, load: float, facts: DayFacts = DayFacts(), need: Optional[float] = None,
               weekly_growth: Optional[float] = None) -> Allowance:
    """Moves the state past one completed or planned day. `need` is the refill at which growth stops."""
    load = max(0.0, float(load))
    ran = load > 0.0
    was_on_break = state.on_break
    lead_in_off = state.lead_in_off
    if ran:
        state = resume(state)
    repaying = state.repaying + int(not ran and not facts.medical and (state.balance < 0.0 or facts.planned))
    resting = not ran and (
        (state.days_off + 1 - repaying >= state.break_days)
        or (state.days_off + 1 >= max(MAX_PLANNED_GAP_DAYS, state.break_days))
    )  # this day is part of a break
    comeback = state.comeback
    refill = state.refill

    if facts.race_managed:
        balance = refill
    elif facts.medical and not ran:
        # Illness or injury earns zero refill even when the balance is negative (M-21).
        balance = state.balance
    elif resting:
        # Rest repays overspending, but time off saves up no more than one day of running.
        balance = min(refill, available(state, facts))
    else:
        balance = max(MIN_BALANCE_DAYS * refill, available(state, facts) - load)

    ordinary = not (resting or facts.medical or facts.race_managed or comeback is not None)
    cb_tracking = comeback is not None and not resting and not facts.medical and not facts.race_managed
    fatigue = absorb_load(state.fatigue, load)
    if not ordinary and fatigue.chronic < state.fatigue.chronic:
        fatigue = absorb_load(state.fatigue, load, hold_chronic=True)  # held: it may rise but not fall
    # A C race has no race rules, but one race is not the level the athlete trains at: the averages that can
    # raise the refill count it as one normal day. It still counts in full as fatigue, spending and a week absorbed.
    extra = max(0.0, load - refill) if facts.train_through else 0.0
    recent, race_extra = state.recent, state.race_extra
    if ordinary:
        # Plain 7-day means: a decaying average ripples through the week and would ratchet the refill upward.
        day_cap = min(facts.refill_cap, STRAIN_REFILL if facts.strained else 1.0)
        if day_cap < 1.0:
            recent_load = min(load / max(day_cap, 0.25), 6.0 * refill)
            recent_extra = max(0.0, recent_load - (load - extra))
        else:
            recent_load, recent_extra = load, extra
        recent = (recent + (recent_load,))[-RECENT_DAYS:]
        race_extra = (race_extra + (recent_extra,))[-RECENT_DAYS:]
        weeks = [sum(recent[i:i + 7]) / 7.0 for i in range(RECENT_DAYS - 6)]
        # Proportional growth scaling replaces the binary `brake >= 1.0` cliff (Split 1 Option B).
        brake_factor = max(0.0, (state.brake - (1.0 - BRAKE_DEPTH)) / BRAKE_DEPTH)
        growing = (
            weeks[-1] >= GROWTH_MIN_ABSORBED * refill
            and brake_factor > 0.0
            and facts.refill_cap >= 1.0
            and not facts.strained
            and (need is None or refill < need)
        )
        if growing:
            nominal = WEEKLY_GROWTH[state.tolerance] if weekly_growth is None else weekly_growth
            refill *= (1.0 + nominal * brake_factor) ** (1.0 / 7.0)
            refill = refill if need is None else min(refill, need)
        # Follow real training in both directions, so a deliberately lighter spell lowers the allowance.
        refill = min(refill, MAX_REFILL_OVER_ABSORBED * max(weeks))
        refill = max(refill, (sum(recent) - sum(race_extra)) / RECENT_DAYS, state.floor)
    elif cb_tracking:
        if was_on_break and lead_in_off > 0:
            drop = min(lead_in_off, len(recent) - 1)
            head = recent[:-drop]
            recent = (head[:1] * drop) + head
            if race_extra:
                drop_ex = min(lead_in_off, len(race_extra))
                race_extra = (0.0,) * drop_ex + race_extra[:-drop_ex]
            lead_in_off = 0
        cb_share = max(comeback.share, 0.25)
        normalized = min(load / cb_share, 6.0 * refill)
        recent = (recent + (normalized,))[-RECENT_DAYS:]
        cb_extra = max(0.0, normalized - refill) if facts.train_through else 0.0
        race_extra = (race_extra + (cb_extra,))[-RECENT_DAYS:]
    calendar = (state.calendar + (load - extra,))[-RECENT_DAYS:]
    if not facts.race_managed:
        refill = max(refill, sum(calendar) / RECENT_DAYS)  # what is actually being run, comeback or not

    if comeback is not None and not resting:
        comeback = replace(comeback, day=comeback.day + 1, runs=comeback.runs + int(ran))
        if comeback.day >= comeback.length and not comeback.easy_only:
            comeback = None
    if ran or facts.medical or facts.race_managed:
        next_lead_in = 0
    elif resting:
        next_lead_in = lead_in_off
    elif ordinary or cb_tracking:
        next_lead_in = lead_in_off + 1
    else:
        next_lead_in = lead_in_off
    next_medical_break = False if ran else (state.medical_break or facts.medical)
    if facts.strained or facts.medical or facts.refill_cap < 1.0:
        recovered_days = 0
        missed_signal_days = 0 if facts.signals else state.missed_signal_days + 1
    elif facts.signals:
        recovered_days = state.recovered_days + 1
        missed_signal_days = 0
    else:
        # One unrecorded night pauses (never increments) `recovered_days`; a second consecutive resets it.
        missed_signal_days = state.missed_signal_days + 1
        recovered_days = state.recovered_days if missed_signal_days == 1 else 0
    return replace(
        state, recovered_days=recovered_days, missed_signal_days=missed_signal_days, refill=refill, balance=balance,
        fatigue=fatigue, recent=recent, race_extra=race_extra, calendar=calendar, comeback=comeback,
        days_off=0 if ran else state.days_off + 1, repaying=0 if ran else repaying,
        medical_break=next_medical_break, lead_in_off=next_lead_in,
    )


def usual_break_days(loads: Sequence[float]) -> int:
    """Days off that count as a break. Someone who only runs at weekends is not on a break every Friday."""
    gaps, gap = [], 0
    for load in loads[-84:]:
        if load > 0.0:
            gaps.append(gap)
            gap = 0
        else:
            gap += 1
    gaps = sorted((g for g in gaps if g > 0), reverse=True)
    regular = gaps[5] if len(gaps) >= 6 else 0  # reached at least six times in 12 weeks
    return max(BREAK_DAYS, min(7, regular + 1))


def replay(loads: Sequence[float], facts: Iterable[DayFacts], tolerance: str, floor: float) -> Allowance:
    """Runs logged days (oldest first) through the allowance."""
    loads = list(loads)
    if not loads:
        return start(floor, tolerance, floor)
    head = loads[:14]
    state = start(sum(head) / len(head), tolerance, floor, usual_break_days(loads))
    for load, day_facts in zip(loads, facts):
        state = finish_day(state, load, day_facts)
    return state
