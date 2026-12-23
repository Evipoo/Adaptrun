"""Chronic load is held during a short break, while recovery debt still fades."""



from backend.recovery import absorb_load, steady_state


def test_held_chronic_load_never_falls_but_debt_still_does():
    state = absorb_load(steady_state(40.0, 10.0), 200.0)
    held, free = state, state
    for _ in range(7):
        held, free = absorb_load(held, 0.0, hold_chronic=True), absorb_load(free, 0.0)
    assert held.chronic >= state.chronic > free.chronic
    assert held.debt <= free.debt
