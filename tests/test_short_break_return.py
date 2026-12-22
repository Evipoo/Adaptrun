"""A week off must not keep lowering the projected peak after the athlete returns."""

from datetime import date, timedelta

import pytest

from backend.models import RaceGoal
from backend.periodization import build_periodization_plan, find_short_break
from backend.recovery import absorb_load, steady_state

MON = date(2026, 6, 1)
RACE = RaceGoal(race_id="a", name="Ultra", race_date=MON + timedelta(weeks=15, days=6), distance_km=56.0, priority="A")


def _rows(weekly_km, end=MON, off=(), tag=None):
    """Even daily running for the listed weeks ending the day before `end`; `off` days have no running."""
    first = end - timedelta(weeks=len(weekly_km))
    rows = []
    for i in range(7 * len(weekly_km)):
        d = first + timedelta(days=i)
        km = 0.0 if d in off else weekly_km[i // 7] / 7.0
        rows.append({"date": d.isoformat(), "run_km": km, "run_tss": km * 6.8,
                     "state_tag": tag if tag and d in off else "NORMAL"})
    return rows


def _days(start, n):
    return {start + timedelta(days=i) for i in range(n)}


def _plan(rows, today=MON):
    return build_periodization_plan([RACE], horizon_weeks=20, daily_metrics=rows, today=today)


def _peak(plan):
    return plan["peak_feasibility"]["projected_peak_km"]


def test_peak_holds_on_every_monday_after_the_break_when_following_the_plan():
    rows = _rows([40, 40, 40, 40, 40, 0])
    # Cost is the week off plus the step-in week: same peak as steady running that starts building 2 weeks later.
    later = MON + timedelta(weeks=2)
    two_weeks_lost = _peak(_plan(_rows([40] * 8, end=later), today=later))
    today, peaks, targets = MON, [], []
    for _ in range(5):
        plan = _plan(rows, today)
        peaks.append(_peak(plan))
        targets.append(plan["weeks"][0]["target_km"])
        rows = rows + _rows([targets[-1]], end=today + timedelta(weeks=1))
        today += timedelta(weeks=1)
    assert targets[:2] == [34.0, 40.0]
    assert targets[2] > 40.0
    assert min(peaks) >= 0.97 * peaks[0]
    assert min(peaks) >= 0.97 * two_weeks_lost


@pytest.mark.parametrize("offset", range(7))
def test_break_is_found_on_any_weekday(offset):
    start = MON - timedelta(days=7 + offset)
    brk = find_short_break(_rows([40] * 7, off=_days(start, 7)), MON)
    assert brk is not None and brk.pre_break_km == 40.0
    assert abs((brk.start - start).days) <= 3


def test_long_layoff_is_not_bridged():
    for n in (14, 21):
        for offset in range(7):
            off = _days(MON - timedelta(days=n + offset), n)
            assert find_short_break(_rows([40] * 8, off=off), MON) is None, (n, offset)


def test_medical_and_race_breaks_are_not_bridged():
    off = _days(MON - timedelta(days=7), 7)
    for tag in ("ILLNESS", "INJURY"):
        assert find_short_break(_rows([40] * 7, off=off, tag=tag), MON) is None
    assert find_short_break(_rows([40] * 7, off=off), MON, race_managed_days=off) is None


def test_deload_and_steady_weeks_are_not_breaks():
    assert find_short_break(_rows([40, 40, 40, 40, 30]), MON) is None
    assert find_short_break(_rows([40] * 7), MON) is None


def test_poor_return_week_repeats_the_step_in():
    plan = _plan(_rows([40, 40, 40, 40, 0, 22]))
    assert plan["weeks"][0]["target_km"] == 34.0
    assert plan["weeks"][1]["target_km"] == 40.0


def test_held_chronic_load_never_falls_but_debt_still_does():
    state = absorb_load(steady_state(40.0, 10.0), 200.0)
    held, free = state, state
    for _ in range(7):
        held, free = absorb_load(held, 0.0, hold_chronic=True), absorb_load(free, 0.0)
    assert held.chronic >= state.chronic > free.chronic
    assert held.debt <= free.debt
