"""Risk tolerance preview: compares an unsaved level with the saved plan and saves nothing."""


import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient

import backend.database as DB
import backend.main as M
from backend.config import EngineConfig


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
    body = {"risk_tolerance": "VERY_LOW"}
    res = client.post("/api/plan-preview", json=body)
    assert res.status_code == 200
    data = res.json()
    assert set(data["saved"]) == {"next_7_days_km", "peak_week_km", "longest_run_km"}
    assert data["proposed"]["peak_week_km"] <= data["saved"]["peak_week_km"]
    assert M.cfg.export_persisted() == before
    same = client.post("/api/plan-preview", json={"risk_tolerance": "NORMAL"}).json()
    assert same["saved"] == same["proposed"]
    M._invalidate_state_cache()
