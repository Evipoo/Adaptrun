"""Tests for GitHub issue #17: optional weekly time-on-feet ceiling (max_weekly_run_hours)."""

from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.config import EngineConfig
from backend.database import init_db, load_settings, save_settings
import backend.database as DB
import backend.main as M
from backend.periodization import compute_weekly_time_budget_km


def _zones_with_z2(z2_mid_sec: float) -> dict:
    return {
        "zones": [
            {"zone": "Z2", "pace_fast_sec": z2_mid_sec - 15.0, "pace_slow_sec": z2_mid_sec + 15.0},
        ]
    }


def test_compute_weekly_time_budget_km_clamps_slow_vs_fast_pace_and_daily_caps():
    slow_zones = _zones_with_z2(405.0)  # 6:45/km
    fast_zones = _zones_with_z2(270.0)  # 4:30/km

    # Default daily caps sum to 495 min (8.25h). 5.0h (300 min) is tighter -> ceiling wins.
    cfg_5h = EngineConfig(max_weekly_run_hours=5.0)
    slow_budget = compute_weekly_time_budget_km(cfg_5h, slow_zones)
    fast_budget = compute_weekly_time_budget_km(cfg_5h, fast_zones)
    assert slow_budget == round(((300.0 * 60.0) / 405.0) * 1.10, 1)  # 48.9 km
    assert fast_budget == round(((300.0 * 60.0) / 270.0) * 1.10, 1)  # 73.3 km
    assert slow_budget < fast_budget

    # 12.0h (720 min) > 495 min daily cap -> daily cap wins: min(daily_cap_km, time_ceiling_km)
    cfg_12h = EngineConfig(max_weekly_run_hours=12.0)
    cfg_none = EngineConfig(max_weekly_run_hours=None)
    assert compute_weekly_time_budget_km(cfg_12h, slow_zones) == compute_weekly_time_budget_km(
        cfg_none, slow_zones
    )

    # Sustained seasonal heat pace penalty reduces km budget proportionally to protect time-on-feet
    cool_budget = compute_weekly_time_budget_km(cfg_5h, _zones_with_z2(360.0), heat_pace_penalty_pct=0.0)
    hot_budget = compute_weekly_time_budget_km(cfg_5h, _zones_with_z2(360.0), heat_pace_penalty_pct=8.0)
    assert cool_budget == 55.0
    assert hot_budget == round(((300.0 * 60.0) / (360.0 * 1.08)) * 1.10, 1)
    assert hot_budget < cool_budget


def test_engine_config_and_sqlite_roundtrip_and_reset(tmp_path):
    db_file = str(tmp_path / "settings_rt.db")
    init_db(db_file)

    cfg = EngineConfig(max_weekly_run_hours=5.5)
    assert cfg.max_weekly_run_hours == 5.5
    save_settings(cfg.export_persisted(), db_path=db_file)

    loaded = load_settings(db_path=db_file)
    assert loaded["max_weekly_run_hours"] == 5.5

    cfg2 = EngineConfig()
    assert cfg2.max_weekly_run_hours is None
    cfg2.apply_persisted(loaded)
    assert cfg2.max_weekly_run_hours == 5.5

    # Clearing back to None persists and reloads as None
    cfg2.max_weekly_run_hours = None
    save_settings(cfg2.export_persisted(), db_path=db_file)
    cfg3 = EngineConfig(max_weekly_run_hours=6.0)
    cfg3.apply_persisted(load_settings(db_path=db_file))
    assert cfg3.max_weekly_run_hours is None

    # reset_to_defaults resets back to None
    cfg3.max_weekly_run_hours = 7.0
    cfg3.reset_to_defaults()
    assert cfg3.max_weekly_run_hours is None


def test_api_system_settings_validation_persistence_and_clear(tmp_path, monkeypatch):
    test_db = str(tmp_path / "api_time_cap.db")
    init_db(test_db)

    orig_db = DB.DB_PATH
    orig_main_db = M.DB_PATH
    orig_cfg = M.cfg
    try:
        DB.DB_PATH = test_db
        M.DB_PATH = test_db
        M.cfg = EngineConfig()
        monkeypatch.setattr(M, "save_settings", lambda d: save_settings(d, db_path=test_db))
        monkeypatch.setattr(M, "update_scheduler_hour", lambda h: None)
        monkeypatch.setattr(M, "add_system_log", lambda *a, **kw: None)

        # Out-of-bounds values (<2.0 or >20.0) are rejected with 400
        with pytest.raises(HTTPException) as exc_low:
            M.update_system_settings(M.SystemSettingsRequest(max_weekly_run_hours=1.5))
        assert exc_low.value.status_code == 400

        with pytest.raises(HTTPException) as exc_high:
            M.update_system_settings(M.SystemSettingsRequest(max_weekly_run_hours=20.5))
        assert exc_high.value.status_code == 400

        # Valid boundaries (2.0, 20.0) and mid-value (5.5) persist to SQLite
        for val in (2.0, 20.0, 5.5):
            r_ok = M.update_system_settings(M.SystemSettingsRequest(max_weekly_run_hours=val))
            assert r_ok["status"] == "PERSISTED"
            assert r_ok["max_weekly_run_hours"] == val
            assert load_settings(db_path=test_db)["max_weekly_run_hours"] == val

        # Partial update omitting max_weekly_run_hours preserves 5.5
        r_partial = M.update_system_settings(M.SystemSettingsRequest(auto_sync_hour=6))
        assert r_partial["max_weekly_run_hours"] == 5.5
        assert load_settings(db_path=test_db)["max_weekly_run_hours"] == 5.5

        # Explicit null in payload clears back to None
        r_null = M.update_system_settings(
            M.SystemSettingsRequest.model_validate({"max_weekly_run_hours": None})
        )
        assert r_null["max_weekly_run_hours"] is None
        assert load_settings(db_path=test_db)["max_weekly_run_hours"] is None

        # Setting again and clearing via clear_max_weekly_run_hours flag
        assert M.update_system_settings(M.SystemSettingsRequest(max_weekly_run_hours=6.0))["max_weekly_run_hours"] == 6.0
        r_clear = M.update_system_settings(M.SystemSettingsRequest(clear_max_weekly_run_hours=True))
        assert r_clear["max_weekly_run_hours"] is None
        assert load_settings(db_path=test_db)["max_weekly_run_hours"] is None
    finally:
        DB.DB_PATH = orig_db
        M.DB_PATH = orig_main_db
        M.cfg = orig_cfg


def test_frontend_exposes_weekly_time_ceiling_setting_and_plan_indicator():
    root = Path(__file__).resolve().parent.parent
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    sys_js = (root / "frontend" / "js" / "system.js").read_text(encoding="utf-8")
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")

    plan_js = (root / "frontend" / "js" / "plan.js").read_text(encoding="utf-8")

    assert 'id="sysMaxWeeklyRunHours"' in html
    assert "Unset (use daily caps only)" in html
    assert "max_weekly_run_hours" in sys_js
    assert "clear_max_weekly_run_hours" in sys_js
    assert "sysMaxWeeklyRunHours" in app_js
    assert "weekly_time_budget_km" in plan_js
