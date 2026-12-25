"""Tests for Emig–Peltonen (2020) endurance factor E_l and static taper/recovery shares."""

from __future__ import annotations

import math

import pytest

from backend.periodization import compute_emig_endurance_factor
from backend.season import POST_RACE_SHARES_BY_WEEKS, RACE_WEEK_SHARE, TAPER_SHARES


def test_static_taper_and_race_share_tables():
    assert RACE_WEEK_SHARE == pytest.approx(0.50)
    assert TAPER_SHARES[2] == (0.78, 0.63)
    assert TAPER_SHARES[3] == (0.80, 0.68, 0.57)
    for length, mults in TAPER_SHARES.items():
        assert len(mults) == length
        assert all(0.42 <= m <= 0.88 for m in mults)
        assert all(mults[i] > mults[i + 1] for i in range(len(mults) - 1))
        assert all(mults[i] - mults[i + 1] >= 0.09 for i in range(len(mults) - 1))
    assert POST_RACE_SHARES_BY_WEEKS[0] == ()
    assert POST_RACE_SHARES_BY_WEEKS[1] == (0.70,)
    assert len(POST_RACE_SHARES_BY_WEEKS[2]) == 2
    assert len(POST_RACE_SHARES_BY_WEEKS[3]) == 3


def test_emig_endurance_el_monotonicity():
    low_vol = compute_emig_endurance_factor(weekly_km=30.0, median_pahr_90d=6.0)
    high_vol = compute_emig_endurance_factor(weekly_km=90.0, median_pahr_90d=6.0)
    assert high_vol["emig_endurance_el"] > low_vol["emig_endurance_el"]
    assert high_vol["gamma_l"] < low_vol["gamma_l"]
    assert math.isclose(
        high_vol["emig_endurance_el"],
        math.exp(0.1 / high_vol["gamma_l"]),
        abs_tol=0.01,
    )

    good_pahr = compute_emig_endurance_factor(weekly_km=60.0, median_pahr_90d=2.5)
    poor_pahr = compute_emig_endurance_factor(weekly_km=60.0, median_pahr_90d=9.5)
    assert good_pahr["emig_endurance_el"] > poor_pahr["emig_endurance_el"]
    assert "gamma_l" in good_pahr and "emig_endurance_el" in good_pahr
