"""Build & Recovery preview: compares unsaved settings with the saved plan and saves nothing."""

from datetime import date, timedelta

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient

import backend.database as DB
import backend.main as M
from backend.config import EngineConfig
from backend.models import RaceGoal
from backend.periodization import build_periodization_plan, summarize_plan

TODAY = date(2026, 6, 1)


def _plan(**kw):
    race = RaceGoal(race_id="a", name="Goal", race_date=TODAY + timedelta(weeks=14, days=6), distance_km=56.0, priority="A")
    rows = [{"date": (TODAY - timedelta(days=i)).isoformat(), "run_km": 5.0, "run_tss": 34.0} for i in range(84, 0, -1)]
    return build_periodization_plan(kw.pop("races", [race]), horizon_weeks=30, daily_metrics=rows, today=TODAY, **kw)


def test_summary_stops_at_race_week_and_flags_stretch_peaks():
    plan = _plan()
    out = summarize_plan(plan, TODAY)
    assert len(out["weeks"]) == 15 and out["race_name"] == "Goal"
    assert out["weeks"][-1]["kind"] == "race" and out["weeks"][0]["kind"] == "build"
    assert out["peak_km"] == max(w["target_km"] for w in plan["weeks"][:15])
    assert out["peak_is_stretch"] is (out["peak_km"] > 1.5 * out["best_4wk_km"])
    assert summarize_plan(_plan(risk_tolerance="VERY_HIGH", max_ctl_ramp_per_week=8.5), TODAY)["peak_is_stretch"] is True
    assert summarize_plan(_plan(max_weekly_run_hours=4.0, weekly_time_budget_km=45.0), TODAY)["peak_is_stretch"] is False


def test_summary_without_a_race_covers_16_weeks():
    out = summarize_plan(_plan(races=[]), TODAY)
    assert len(out["weeks"]) == 16 and out["race_name"] is None


def test_no_planned_recovery_means_tolerance_cannot_raise_the_peak():
    slow = [summarize_plan(_plan(max_ctl_ramp_per_week=4.0, risk_tolerance=t), TODAY) for t in ("NORMAL", "VERY_HIGH")]
    assert slow[0]["recovery_days"] == 0 and not slow[0]["load_triggers_recovery"]
    assert slow[0]["peak_km"] == slow[1]["peak_km"]


def test_slider_range_covers_every_effective_build_rate():
    rate = lambda r: _plan(max_ctl_ramp_per_week=r)["effective_ramp_cap_pct"]
    assert rate(2.5) == pytest.approx(rate(4.0), abs=0.2)
    assert rate(10.0) == pytest.approx(rate(8.5), abs=0.4)
    assert rate(4.0) < rate(4.5) < rate(8.0) < rate(8.5)


def test_preview_endpoint_changes_nothing(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(DB, "DB_PATH", db)
    monkeypatch.setattr(M, "DB_PATH", db)
    monkeypatch.setattr(M, "cfg", EngineConfig())
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN", raising=False)
    DB.init_db(db)
    M._invalidate_state_cache()
    before = M.cfg.export_persisted()
    client = TestClient(M.app)
    body = {"risk_tolerance": "HIGH", "max_ctl_ramp_per_week": 8.5, "starting_weekly_km_override": 50}
    res = client.post("/api/plan-preview", json=body)
    assert res.status_code == 200
    data = res.json()
    assert data["proposed"]["build_rate_pct"] > data["saved"]["build_rate_pct"]
    assert data["proposed"]["weeks"][0]["km"] > data["saved"]["weeks"][0]["km"]
    assert M.cfg.export_persisted() == before
    same = client.post("/api/plan-preview", json={}).json()
    assert same["saved"] == same["proposed"]
    M._invalidate_state_cache()
