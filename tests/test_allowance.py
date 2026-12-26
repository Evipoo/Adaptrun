"""Property tests for the load allowance (docs/daily-load-allowance-design.md, sections 1 and 4)."""

from dataclasses import replace

import pytest

from backend.allowance import (
    BREAK_DAYS, MAX_BALANCE_DAYS, STRAIN_REFILL, WEEKLY_GROWTH, DayFacts, available, finish_day, resume, start,
    todays_refill, usual_break_days,
)

SHAPE = (0.98, 1.19, 0.98, 1.19, 0.0, 1.89, 0.77)
FLOOR = 17.0


def _train(state, days, share=1.0, **kwargs):
    """Runs the usual weekly pattern at the current refill."""
    for i in range(days):
        state = finish_day(state, share * SHAPE[i % 7] * state.refill, **kwargs)
    return state


@pytest.mark.parametrize("tolerance", list(WEEKLY_GROWTH))
def test_growth_never_doubles_in_eight_weeks(tolerance):
    state = _train(start(45.0, tolerance, FLOOR), 56)
    assert 45.0 * 1.10 < state.refill < 45.0 * 1.75


def test_growth_stops_at_the_need_and_when_training_is_not_absorbed():
    assert _train(start(45.0, "NORMAL", FLOOR), 140, need=60.0).refill == pytest.approx(60.0, rel=0.03)
    assert _train(start(45.0, "NORMAL", FLOOR), 28, share=0.8).refill <= 45.0


def test_steady_training_above_the_need_holds_level():
    state = start(60.0, "HIGH", FLOOR)
    for i in range(140):
        state = finish_day(state, SHAPE[i % 7] * 60.0, need=0.0)
    assert state.refill == pytest.approx(60.0, rel=0.02)


def test_a_long_lighter_spell_lowers_the_refill():
    state = start(60.0, "NORMAL", FLOOR)
    for i in range(56):
        state = finish_day(state, SHAPE[i % 7] * 35.0)
    assert state.refill < 45.0


def test_balance_is_capped_and_falls_with_hard_days():
    state = start(45.0, "NORMAL", FLOOR)
    rested = finish_day(finish_day(state, 0.0), 0.0)
    assert available(rested) == MAX_BALANCE_DAYS * 45.0
    assert finish_day(state, 200.0).balance < 0.0
    assert finish_day(state, 2000.0).balance >= -1.01 * state.refill


def test_fatigue_and_strain_slow_the_refill():
    state = start(45.0, "NORMAL", FLOOR)
    assert todays_refill(state, DayFacts(strained=True)) == pytest.approx(45.0 * STRAIN_REFILL)
    tired = state
    for _ in range(12):
        tired = finish_day(tired, 110.0)
    assert 0.70 <= tired.brake < 1.0
    # M-21: repayment offsets brake only and never weakens biometric STRAIN_REFILL.
    assert todays_refill(tired, DayFacts(strained=True)) == pytest.approx(tired.refill * STRAIN_REFILL)
    repaid = max(0.0, -tired.balance) / (7.0 * tired.refill) * tired.refill
    assert todays_refill(tired) - repaid == pytest.approx(min(tired.refill * tired.brake, tired.refill - repaid))


@pytest.mark.parametrize("days_off, share, weeks", [(2, 1.0, 0), (3, 0.85, 1), (7, 0.60, 3), (14, 0.45, 5)])
def test_comeback_steps(days_off, share, weeks):
    state = start(45.0, "NORMAL", FLOOR)
    for _ in range(days_off):
        state = finish_day(state, 0.0)
    back = resume(state)
    assert todays_refill(back) / back.refill == pytest.approx(share)
    assert (back.comeback.length if back.comeback else 0) == 7 * weeks
    if back.comeback:
        assert state.balance <= state.refill and back.comeback.easy_only


def test_refill_after_long_breaks():
    state = start(60.0, "NORMAL", FLOOR)
    prev = 60.0
    for n in range(1, 65):
        state = finish_day(state, 0.0)
        cur = resume(state).refill
        assert prev - cur <= 0.61, (n, prev, cur)
        if n == 13:
            assert cur == 60.0
        if n == 20:
            assert cur == pytest.approx(60.0 * 0.93)
        if n == 27:
            assert cur == pytest.approx(60.0 * 0.86)
        if n == 28:
            # Smooth continuation past day 27 (no cliff to FLOOR).
            assert cur == pytest.approx(60.0 * 0.85)
        if n == 63:
            assert cur == pytest.approx(60.0 * 0.50)
        prev = cur


def test_resume_scales_recent_so_detraining_is_not_undone():
    state = start(60.0, "NORMAL", FLOOR)
    for _ in range(27):
        state = finish_day(state, 0.0)
    pre_mean = sum(state.recent) / len(state.recent)
    resumed = resume(state)
    assert resumed.refill == pytest.approx(60.0 * 0.86)
    assert sum(resumed.recent) / len(resumed.recent) == pytest.approx(pre_mean * 0.86)
    assert max(sum(resumed.recent[i:i + 7]) / 7.0 for i in range(len(resumed.recent) - 6)) <= 60.0 * 0.86 + 1e-9


def test_illness_earns_nothing_from_the_first_day():
    state = start(45.0, "NORMAL", FLOOR)
    ill = finish_day(state, 0.0, DayFacts(medical=True))
    assert ill.balance == state.balance and ill.refill == state.refill
    # Even with negative balance, illness earns zero refill (M-21).
    neg = replace(state, balance=-20.0)
    ill_neg = finish_day(neg, 0.0, DayFacts(medical=True))
    assert ill_neg.balance == -20.0


def test_break_severity_grades_on_days_off_minus_repaying():
    state = start(45.0, "NORMAL", FLOOR)
    # 3 planned rest days + 3 unplanned days off -> effective_off = 3 -> lightest comeback (0.85, 7d)
    for _ in range(3):
        state = finish_day(state, 0.0, DayFacts(planned=True))
    for _ in range(3):
        state = finish_day(state, 0.0, DayFacts(planned=False))
    resumed = resume(state)
    assert resumed.comeback is not None
    assert resumed.comeback.first == pytest.approx(0.85)
    assert resumed.comeback.length == 7


def test_a_second_break_continues_from_where_the_comeback_was():
    state = start(45.0, "NORMAL", FLOOR)
    for _ in range(10):
        state = finish_day(state, 0.0)
    state = finish_day(state, 15.0)
    for _ in range(BREAK_DAYS):
        state = finish_day(state, 0.0)
    assert resume(state).comeback.share < 0.70


def test_regular_rest_is_not_a_break():
    weekend_runner = [0.0, 0.0, 0.0, 0.0, 0.0, 40.0, 40.0] * 12
    assert usual_break_days(weekend_runner) == 6
    assert usual_break_days([30.0] * 60 + [0.0] * 10 + [30.0] * 14) == BREAK_DAYS


def test_race_weeks_leave_the_refill_alone():
    state = start(45.0, "NORMAL", FLOOR)
    for i in range(21):
        state = finish_day(state, 10.0 if i % 2 else 0.0, DayFacts(race_managed=True))
    assert state.refill == 45.0 and state.balance == 45.0


def _overloaded(facts, days=12):
    state = start(45.0, "NORMAL", FLOOR)
    for _ in range(days):
        state = finish_day(state, 110.0, facts)
    return state


def test_brake_has_no_wearable_mileage_bonus():
    normal, unknown = DayFacts(signals=True), DayFacts()
    assert _overloaded(normal).brake == pytest.approx(0.70)
    assert _overloaded(unknown).brake == pytest.approx(0.70)
    # Normal signals no longer relax the brake threshold or depth (Split 1 Option B).
    bad_night = finish_day(_overloaded(normal), 110.0, DayFacts(signals=True, strained=True))
    assert bad_night.brake == pytest.approx(0.70)
    for _ in range(3):
        bad_night = finish_day(bad_night, 110.0, normal)
    assert bad_night.brake == pytest.approx(0.70)


def test_brake_and_repayment_do_not_add_up():
    state = _overloaded(DayFacts())
    assert state.balance < 0.0
    repaid = -state.balance / 7.0
    left = todays_refill(state) - repaid
    assert left == pytest.approx(min(state.refill * state.brake, state.refill - repaid))


def test_brake_onset_is_identical_with_or_without_signals_and_scales_growth():
    from backend.recovery import debt_limit

    target_debt = 0.90 * debt_limit("NORMAL")
    base = start(45.0, "NORMAL", FLOOR)
    moderate_unknown = replace(base, fatigue=replace(base.fatigue, debt=target_debt), recovered_days=0)
    moderate_recovered = replace(base, fatigue=replace(base.fatigue, debt=target_debt), recovered_days=3)
    assert moderate_unknown.brake == moderate_recovered.brake < 1.0
    # Proportional growth continues smoothly when brake is between 0.70 and 1.0.
    stepped = finish_day(moderate_unknown, moderate_unknown.refill)
    assert stepped.refill > moderate_unknown.refill
    heavy_unknown = replace(base, fatigue=replace(base.fatigue, debt=1.60 * debt_limit("NORMAL")), recovered_days=0)
    heavy_recovered = replace(base, fatigue=replace(base.fatigue, debt=1.60 * debt_limit("NORMAL")), recovered_days=3)
    assert heavy_unknown.brake == pytest.approx(0.70)
    assert heavy_recovered.brake == pytest.approx(0.70)


def test_m21_medical_break_with_planned_or_negative_balance_uses_full_days_off():
    # 20-day medical break flagged planned=True AND starting on negative balance must return on 14+ day tier (0.45, 35d).
    for planned_flag, start_bal in ((True, 10.0), (False, -5.0), (True, -5.0)):
        state = replace(start(60.0 / 7.0, "NORMAL", 10.0 / 7.0, cold_floor=20.0 / 7.0), balance=start_bal)
        for _ in range(20):
            state = finish_day(state, 0.0, DayFacts(medical=True, planned=planned_flag))
        assert state.on_break
        assert state.days_off == 20
        assert state.repaying == 0
        back = resume(state)
        assert back.comeback.first == pytest.approx(0.45)
        assert back.comeback.length == 35
        assert back.refill < 60.0 / 7.0


def test_m21_repayment_never_weakens_strain_or_sustained_caps():
    state = replace(start(50.0, "NORMAL", FLOOR), balance=-50.0)
    assert todays_refill(state, DayFacts(strained=True)) == pytest.approx(50.0 * 0.60)
    assert todays_refill(state, DayFacts(refill_cap=0.78)) == pytest.approx(50.0 * 0.78)


def test_split2b_established_athlete_never_decays_below_cold_floor():
    # Started at floor=10 km/wk equiv, grew to 35 km/wk equiv; 63d off must stop at cold_floor=20 km/wk, not 17.5.
    state = replace(start(35.0, "NORMAL", 10.0, cold_floor=20.0), refill=35.0)
    for _ in range(63):
        state = finish_day(state, 0.0)
    back = resume(state)
    assert back.refill == pytest.approx(20.0)
