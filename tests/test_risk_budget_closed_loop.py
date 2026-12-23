"""Regression tests for the ADR-0011 audit: multi-week behaviour, and the risk model behind it."""

from datetime import date


from backend.physiology import (
    advance_sim_peak_week,
    sim_chronic_capacity_ratio,
    sim_load_seed,
)

MONDAY = date(2026, 11, 23)


def test_chronic_capacity_helpers():
    assert sim_chronic_capacity_ratio([10.0] * 35, 50.0) == 1.4
    assert sim_chronic_capacity_ratio([10.0] * 35, 0.0) == 1.0  # no real peak yet
    assert advance_sim_peak_week(50.0, [10.0] * 7 + [0.0] * 28) == 70.0
    short = [{"date": MONDAY.isoformat(), "prior_365d_peak_wk_km": 25.0, "chronic_capacity_known": False}]
    assert sim_load_seed(short, MONDAY) == (0, 0.0, 0.0)
