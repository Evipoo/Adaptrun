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
    assert 45.0 * 1.10 < state.refill < 45.0 * 2.00
    assert state.brake == 1.0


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


@pytest.mark.parametrize(
    "days_off, share, length_days",
    [(2, 1.0, 0), (3, 0.90, 4), (7, 0.75, 10), (10, 0.61, 18), (14, 0.55, 22), (28, 0.45, 35)],
)
def test_comeback_steps(days_off, share, length_days):
    state = start(45.0, "NORMAL", FLOOR)
    for _ in range(days_off):
        state = finish_day(state, 0.0)
    back = resume(state)
    assert todays_refill(back) / back.refill == pytest.approx(share)
    assert (back.comeback.length if back.comeback else 0) == length_days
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
    # 3 planned rest days + 3 unplanned days off -> on_break via effective_off=3, graded smoothly on days_off=6 at NORMAL.
    for _ in range(3):
        state = finish_day(state, 0.0, DayFacts(planned=True))
    for _ in range(3):
        state = finish_day(state, 0.0, DayFacts(planned=False))
    resumed = resume(state)
    assert resumed.comeback is not None
    assert resumed.comeback.first == pytest.approx(0.7875)
    assert resumed.comeback.length == 8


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


@pytest.mark.parametrize("tolerance", ["NORMAL", "VERY_HIGH"])
@pytest.mark.parametrize("days_off, share, length_days", [(3, 0.85, 7), (7, 0.60, 21), (14, 0.45, 35)])
def test_medical_comeback_uses_conservative_steps_regardless_of_tolerance(tolerance, days_off, share, length_days):
    state = start(45.0, tolerance, FLOOR)
    for _ in range(days_off):
        state = finish_day(state, 0.0, DayFacts(medical=True))
    back = resume(state)
    assert back.comeback is not None
    assert back.comeback.first == pytest.approx(share)
    assert back.comeback.length == length_days
    assert back.comeback.easy_only_days == 7
    assert back.comeback.easy_only_runs == 3


def test_non_medical_comeback_scales_with_risk_tolerance():
    def after_7d(tol):
        state = start(45.0, tol, FLOOR)
        for _ in range(7):
            state = finish_day(state, 0.0)
        return resume(state).comeback

    vh, norm, vl = after_7d("VERY_HIGH"), after_7d("NORMAL"), after_7d("VERY_LOW")
    assert vh.first > norm.first > vl.first
    assert vh.length < norm.length < vl.length
    # Smooth transition across 6d -> 7d -> 8d with no cliff > 5 percentage points.
    shares = []
    for n in (6, 7, 8):
        s = start(45.0, "NORMAL", FLOOR)
        for _ in range(n):
            s = finish_day(s, 0.0)
        shares.append(resume(s).comeback.first)
    assert shares[0] - shares[1] <= 0.05
    assert shares[1] - shares[2] <= 0.05


def test_post_comeback_growth_resumes_without_lag_when_compliant():
    state = start(30.0, "VERY_HIGH", 14.0, break_days=3)
    pattern = (52.5, 52.5, 0.0, 52.5, 0.0, 52.5, 0.0)
    for _ in range(4):
        for x in pattern:
            state = finish_day(state, x, DayFacts(), need=50.0)
    for _ in range(7):
        state = finish_day(state, 0.0, DayFacts(), need=50.0)
    pre_refill = state.refill
    first_grow_day = None
    cb_end_day = None
    for day in range(1, 20):
        s_eff = resume(state)
        load = todays_refill(s_eff, DayFacts())
        was_cb = s_eff.comeback is not None
        prev_r = state.refill
        state = finish_day(state, load, DayFacts(), need=50.0)
        if was_cb and state.comeback is None and cb_end_day is None:
            cb_end_day = day
        if first_grow_day is None and state.refill > prev_r + 1e-6:
            first_grow_day = day
    assert cb_end_day is not None
    assert first_grow_day is not None
    assert first_grow_day - cb_end_day <= 2
    assert state.refill > pre_refill


def test_post_comeback_growth_stays_paused_if_comeback_under_run():
    state = start(30.0, "VERY_HIGH", 14.0, break_days=3)
    pattern = (52.5, 52.5, 0.0, 52.5, 0.0, 52.5, 0.0)
    for _ in range(4):
        for x in pattern:
            state = finish_day(state, x, DayFacts(), need=50.0)
    for _ in range(7):
        state = finish_day(state, 0.0, DayFacts(), need=50.0)
    pre_refill = state.refill
    cb_end_day = None
    for day in range(1, 20):
        s_eff = resume(state)
        load = 0.5 * todays_refill(s_eff, DayFacts()) if s_eff.comeback is not None else todays_refill(s_eff, DayFacts())
        was_cb = s_eff.comeback is not None
        state = finish_day(state, load, DayFacts(), need=50.0)
        if was_cb and state.comeback is None and cb_end_day is None:
            cb_end_day = day
        if cb_end_day is not None and day <= cb_end_day + 2:
            assert state.refill <= pre_refill + 1e-6


def test_sustained_strain_resumes_growth_without_hangover_when_compliant():
    state = _train(start(30.0, "VERY_HIGH", 14.0, break_days=3), 28, need=60.0)
    pre_refill = state.refill
    strain_facts = DayFacts(refill_cap=0.78)
    for _ in range(5):
        load = todays_refill(state, strain_facts)
        state = finish_day(state, load, strain_facts, need=60.0)
        assert state.refill == pytest.approx(pre_refill)
    # First ordinary day after strain clears resumes growth immediately (no 3–5 day hangover).
    after = finish_day(state, todays_refill(state, DayFacts()), DayFacts(), need=60.0)
    assert after.refill > pre_refill


def test_sustained_strain_keeps_growth_paused_if_under_run_and_never_inflates_refill():
    base = _train(start(30.0, "VERY_HIGH", 14.0, break_days=3), 28, need=60.0)
    pre_refill = base.refill
    strain_facts = DayFacts(refill_cap=0.78)

    # Under-run during strain keeps growth paused on the first day back.
    under = base
    for _ in range(5):
        under = finish_day(under, 0.5 * todays_refill(under, strain_facts), strain_facts, need=60.0)
    under_after = finish_day(under, todays_refill(under, DayFacts()), DayFacts(), need=60.0)
    assert under_after.refill <= pre_refill + 1e-6

    # Running full unreduced load during strain never inflates refill via the 28-day recent - race_extra floor.
    over = base
    for _ in range(5):
        over = finish_day(over, pre_refill, strain_facts, need=60.0)
    assert over.refill <= pre_refill + 1e-6
