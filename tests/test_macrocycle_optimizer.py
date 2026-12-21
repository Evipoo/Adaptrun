"""Tests for pure-Python Busso (2003) macrocycle optimizer and Emig–Peltonen (2020) E_l."""

from __future__ import annotations

import math
import time

import pytest

from backend.macrocycle_optimizer import (
    compute_adaptive_deload_multiplier,
    compute_busso_build_modulation,
    compute_emig_endurance_factor,
    load_busso_emig_priors,
    optimize_taper_multipliers,
    seed_busso_state_from_metrics,
    simulate_busso_trajectory,
    steady_state_busso_state,
    step_busso_week,
)


def test_load_priors_returns_valid_bounds():
    pr = load_busso_emig_priors()
    assert 28.0 <= pr["busso"]["tau_1"] <= 60.0
    assert 5.0 <= pr["busso"]["tau_2"] <= 18.0
    assert 1.0 <= pr["busso"]["tau_3"] <= 10.0
    assert pr["deload"]["min_mult"] == pytest.approx(0.72)
    assert pr["deload"]["max_mult"] == pytest.approx(0.84)


def test_fatigue_gain_rises_under_load_and_relaxes_on_deload():
    build_loads = [70.0] * 28
    deload_loads = [28.0] * 7
    traj = simulate_busso_trajectory(build_loads + deload_loads)
    assert len(traj) == 35
    # k2_ratio increases during sustained heavy loading
    assert traj[27]["busso_k2_ratio"] > traj[0]["busso_k2_ratio"]
    assert traj[27]["k2_t"] > traj[0]["k2_t"]
    # And relaxes during deload week
    assert traj[34]["busso_k2_ratio"] < traj[27]["busso_k2_ratio"]


def test_adaptive_deload_multiplier_bounds_and_monotonicity():
    low_k2 = compute_adaptive_deload_multiplier(1.02, risk_tolerance="balanced")
    mid_k2 = compute_adaptive_deload_multiplier(1.18, risk_tolerance="balanced")
    high_k2 = compute_adaptive_deload_multiplier(1.50, risk_tolerance="balanced")
    assert 0.72 <= high_k2 <= mid_k2 <= low_k2 <= 0.84
    assert high_k2 < low_k2

    levels = ["ultra_conservative", "conservative", "balanced", "assertive", "aggressive"]
    mults = [compute_adaptive_deload_multiplier(1.20, risk_tolerance=lv) for lv in levels]
    assert all(0.72 <= m <= 0.84 for m in mults)
    assert mults == sorted(mults)
    assert mults[0] < mults[-1]


def test_build_modulation_stays_bounded():
    m_low = compute_busso_build_modulation(1.02, risk_tolerance="balanced")
    m_high = compute_busso_build_modulation(1.55, risk_tolerance="balanced")
    assert 0.65 <= m_high <= m_low <= 1.05
    assert m_high < m_low


def test_taper_optimizer_l2_and_l3_constraints():
    for peak_km, taper_wks in ((52.0, 2), (88.0, 3)):
        res = optimize_taper_multipliers(
            peak_weekly_km=peak_km,
            tss_per_km=6.8,
            taper_weeks=taper_wks,
            risk_tolerance="balanced",
        )
        mults = res["multipliers"]
        assert len(mults) == taper_wks
        assert all(0.42 <= m <= 0.88 for m in mults)
        assert all(mults[i] > mults[i + 1] for i in range(len(mults) - 1))
        assert res["predicted_fitness_retention"] >= 0.95
        est_ctl = (peak_km * 6.8) / 7.0
        max_tsb = max(25.0, est_ctl * 0.42)
        assert 10.0 <= res["predicted_race_tsb"] <= max_tsb
        if taper_wks == 2:
            assert 10.0 <= res["predicted_race_tsb"] <= 25.0
        assert "Busso" in res["rationale"]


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


def test_cycle_solve_latency_under_100ms():
    t0 = time.perf_counter()
    st = seed_busso_state_from_metrics([{"run_tss": 45.0, "ctl": 42.0} for _ in range(90)])
    for w in range(14):
        wk_km = 45.0 + w * 2.0
        st = step_busso_week(st, wk_km * 6.8)
    _ = optimize_taper_multipliers(peak_weekly_km=72.0, tss_per_km=6.8, taper_weeks=3, pre_taper_busso=st)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 100.0


def test_steady_state_matches_nonzero_load():
    st = steady_state_busso_state(50.0)
    assert st["g"] > 0.0 and st["h"] > 0.0 and st["busso_k2_ratio"] >= 1.0
