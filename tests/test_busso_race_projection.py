"""Tests for Phase 4 Busso readiness and Emig–Peltonen E_l in race-day projection."""

from __future__ import annotations

import math
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.models import RaceGoal
from backend.periodization import build_periodization_plan, project_race_day_fitness_and_times


def _make_history(today: date, days: int = 90, run_km: float = 6.0, run_tss: float = 42.0):
    hist = []
    for i in range(days):
        d = today - timedelta(days=days - 1 - i)
        hist.append({
            "date": d.isoformat(),
            "run_km": run_km,
            "run_tss": run_tss,
            "ctl": run_tss,
            "atl": run_tss,
            "cross_train_tss": 0.0,
        })
    return hist


def test_race_day_projection_includes_busso_and_emig_with_anchored_cs():
    today = date(2026, 3, 2)
    race = RaceGoal(
        race_id="p4_mar",
        name="Spring Marathon",
        race_date=today + timedelta(weeks=16),
        distance_km=42.2,
        priority="A",
    )
    hist = _make_history(today, days=90, run_km=6.5, run_tss=44.0)
    cfg = EngineConfig()
    zones = {"cs_pace_sec_km": 250.0, "d_prime_m": 180.0}
    per = build_periodization_plan([race], horizon_weeks=20, daily_metrics=hist, today=today)
    proj = project_race_day_fitness_and_times(
        upcoming_a_race=race,
        periodization=per,
        daily_metrics=hist,
        zones_info=zones,
        cfg=cfg,
        today=today,
    )
    assert proj is not None
    assert proj["cs_gain_cap_pct"] == 0.0
    assert math.isfinite(proj["current_busso_performance_index"])
    assert proj["current_emig_endurance_el"] > 1.0

    for key in ("realistic_85", "ceiling_100"):
        scen = proj[key]
        assert scen["cs_gain_pct"] == 0.0
        assert scen["projected_cs_pace_sec_km"] == 250.0
        for fld in (
            "busso_performance_index",
            "busso_fatigue_gain_k2",
            "busso_readiness_delta_pct",
            "emig_endurance_el",
        ):
            assert fld in scen and math.isfinite(scen[fld])
        assert scen["busso_fatigue_gain_k2"] >= 1.0
        assert scen["emig_endurance_el"] > 1.0

    # Higher sustained compliance (100%) yields >= Emig-Peltonen E_l than 85%
    assert proj["ceiling_100"]["emig_endurance_el"] >= proj["realistic_85"]["emig_endurance_el"]


def test_emig_el_higher_for_higher_volume_build():
    today = date(2026, 3, 2)
    race = RaceGoal(
        race_id="p4_cmp",
        name="Target Marathon",
        race_date=today + timedelta(weeks=14),
        distance_km=42.2,
        priority="A",
    )
    cfg = EngineConfig()
    zones = {"cs_pace_sec_km": 255.0, "d_prime_m": 180.0}

    h_low = _make_history(today, days=90, run_km=4.0, run_tss=27.0)
    h_high = _make_history(today, days=90, run_km=11.0, run_tss=75.0)
    p_low = build_periodization_plan([race], horizon_weeks=18, daily_metrics=h_low, today=today)
    p_high = build_periodization_plan([race], horizon_weeks=18, daily_metrics=h_high, today=today)

    pr_low = project_race_day_fitness_and_times(race, p_low, h_low, zones, cfg, today=today)
    pr_high = project_race_day_fitness_and_times(race, p_high, h_high, zones, cfg, today=today)

    assert pr_high["ceiling_100"]["emig_endurance_el"] > pr_low["ceiling_100"]["emig_endurance_el"]
    assert pr_high["realistic_85"]["emig_endurance_el"] > pr_low["realistic_85"]["emig_endurance_el"]
