"""Integration tests for Phase 4 Busso cutover inside build_periodization_plan()."""

from __future__ import annotations

from datetime import date, timedelta

from backend.models import RaceGoal
from backend.periodization import build_periodization_plan


def test_busso_metadata_and_plan_model_present():
    today = date(2026, 3, 2)
    race = RaceGoal(
        race_id="b_mar",
        name="City Marathon",
        race_date=today + timedelta(weeks=18),
        distance_km=42.2,
        priority="A",
    )
    plan = build_periodization_plan([race], horizon_weeks=24, current_weekly_km=45.0, today=today)
    assert plan["taper_model"] == "busso_2003"
    assert plan["risk_tolerance"] == "NORMAL"
    for wk in plan["weeks"]:
        assert "busso_k2_ratio" in wk and wk["busso_k2_ratio"] >= 1.0
        assert "busso_performance_index" in wk
        assert "plan_rationale" in wk and len(wk["plan_rationale"]) > 5
        assert wk["plan_mode"] in ("build", "recovery", "taper", "race", "post_race")


def test_busso_horizon_invariance_including_busso_fields():
    today = date(2026, 3, 2)
    race = RaceGoal(
        race_id="hi_b",
        name="Autumn Marathon",
        race_date=today + timedelta(weeks=20),
        distance_km=42.2,
        priority="A",
    )
    p16 = build_periodization_plan([race], horizon_weeks=16, current_weekly_km=42.0, today=today)
    p26 = build_periodization_plan([race], horizon_weeks=26, current_weekly_km=42.0, today=today)
    p52 = build_periodization_plan([race], horizon_weeks=52, current_weekly_km=42.0, today=today)
    for w in range(16):
        for f in ("target_km", "target_tss", "phase", "is_deload", "busso_k2_ratio", "busso_performance_index"):
            assert p16["weeks"][w][f] == p26["weeks"][w][f] == p52["weeks"][w][f]


def test_optimized_taper_uses_busso_multipliers():
    today = date(2026, 3, 2)
    race = RaceGoal(
        race_id="tp_u",
        name="Trail Ultra 85",
        race_date=today + timedelta(weeks=18),
        distance_km=85.0,
        priority="A",
        terrain="TRAIL",
        elevation_gain_m=2200.0,
    )
    plan = build_periodization_plan([race], horizon_weeks=22, current_weekly_km=60.0, today=today)
    taper_wks = [w for w in plan["weeks"] if w["plan_mode"] == "taper"]
    assert len(taper_wks) == 3
    assert taper_wks[0]["target_km"] > taper_wks[1]["target_km"] > taper_wks[2]["target_km"]
    assert all("Busso 3w taper" in w["plan_rationale"] for w in taper_wks)
