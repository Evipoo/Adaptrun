from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import backend.auth as AUTH
from backend.database import _extract_bracket_niggle
from backend.env import env_get
from backend.intervals_client import IntervalsClient
from backend.mobility import _extract_recent_niggles
from backend.models import SanitizedActivity
from backend.physiology import compute_niggle_correlations
import entrypoint


def test_env_get_prefers_runbug_and_falls_back_to_legacy_adaptrun(monkeypatch):
    monkeypatch.delenv("RUNBUG_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN", raising=False)
    assert env_get("AUTH_TOKEN", "fallback") == "fallback"

    monkeypatch.setenv("ADAPTRUN_AUTH_TOKEN", "legacy-secret")
    assert env_get("AUTH_TOKEN") == "legacy-secret"
    assert AUTH.get_auth_token() == "legacy-secret"

    monkeypatch.setenv("RUNBUG_AUTH_TOKEN", "new-secret")
    assert env_get("AUTH_TOKEN") == "new-secret"
    assert AUTH.get_auth_token() == "new-secret"

    monkeypatch.setenv("RUNBUG_AUTH_TOKEN", "")
    assert env_get("AUTH_TOKEN", "default") == ""


def test_entrypoint_accepts_legacy_adaptrun_proxy_env(monkeypatch):
    base = ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
    monkeypatch.delenv("RUNBUG_TRUST_PROXY_HEADERS", raising=False)
    monkeypatch.delenv("RUNBUG_FORWARDED_ALLOW_IPS", raising=False)
    monkeypatch.setenv("ADAPTRUN_TRUST_PROXY_HEADERS", "1")
    monkeypatch.setenv("ADAPTRUN_FORWARDED_ALLOW_IPS", "10.1.2.3")
    out = entrypoint._apply_proxy_header_flags(base)
    assert "--proxy-headers" in out
    assert out[out.index("--forwarded-allow-ips") + 1] == "10.1.2.3"


def test_auth_accepts_runbug_and_legacy_adaptrun_headers():
    req_new = SimpleNamespace(headers={"x-runbug-token": "tok-new"}, cookies={})
    assert AUTH.extract_direct_token(req_new) == "tok-new"

    req_legacy = SimpleNamespace(headers={"x-adaptrun-token": "tok-old"}, cookies={})
    assert AUTH.extract_direct_token(req_legacy) == "tok-old"

    req_cookie_legacy = SimpleNamespace(headers={}, cookies={"adaptrun_token": "cookie-old"})
    assert AUTH.extract_direct_token(req_cookie_legacy) == "cookie-old"

    cleared = []
    fake_resp = SimpleNamespace(delete_cookie=lambda **kw: cleared.append(kw["key"]))
    AUTH.clear_auth_cookies(fake_resp, secure=True)
    assert set(cleared) == {"runbug_session", "runbug_token", "adaptrun_token"}


def test_intervals_push_upgrades_legacy_adaptrun_events_in_place():
    calls = []

    class FakeClient(IntervalsClient):
        def __init__(self):
            self.athlete_id = "i123"
            self.api_key = "k"

        def _request(self, method, path, body=None, timeout=15):
            calls.append((method, path, body))
            if method == "GET":
                return [
                    {"id": "ev-legacy", "name": "[AdaptRun] Easy Run", "start_date_local": "2026-06-01T06:00:00"},
                ]
            return {"id": "ev-legacy"}

    client = FakeClient()
    res = client.push_daily_workout(date(2026, 6, 1), "Easy Run", "- 45m 65% Pace", workout_type="EASY")
    assert res["action"] == "UPDATED"
    put_calls = [c for c in calls if c[0] == "PUT"]
    assert len(put_calls) == 1
    assert put_calls[0][1].endswith("/events/ev-legacy")
    assert put_calls[0][2]["name"] == "[RunBug] Easy Run"

    calls.clear()
    hres = client.push_schedule_horizon(
        [{"date": "2026-06-01", "workout_type": "EASY", "title": "Easy Run", "intervals_icu_syntax": "- 45m"}],
    )
    assert hres["updated"] == 1
    assert hres["created"] == 0
    assert any(c[0] == "PUT" and c[2]["name"] == "[RunBug] Easy Run" for c in calls)


def test_legacy_adaptrun_bracket_tags_ignored_as_niggles():
    assert _extract_bracket_niggle("Easy Run [AdaptRun]") == ""
    assert _extract_bracket_niggle("Easy Run [RunBug]") == ""
    assert _extract_bracket_niggle("Easy Run [left calf tight]") == "[left calf tight]"

    act = SanitizedActivity(
        activity_id="a1",
        activity_date=date(2026, 6, 1),
        sport="Run",
        name="[AdaptRun] 30m LTHR Calibration Test",
        duration_sec=1800,
        distance_km=6.0,
    )
    corr = compute_niggle_correlations([], [act])
    assert corr["recent_events"] == []
    assert _extract_recent_niggles([act], date(2026, 6, 2)) == []


def test_entrypoint_preserves_legacy_docker_db_on_upgrade(tmp_path, monkeypatch):
    monkeypatch.delenv("RUNBUG_DB_PATH", raising=False)
    monkeypatch.delenv("ADAPTRUN_DB_PATH", raising=False)
    legacy = tmp_path / "adaptrun.db"
    legacy.write_bytes(b"sqlite")

    entrypoint._resolve_docker_db_path(str(tmp_path))
    assert entrypoint._env("DB_PATH") == str(legacy)

    monkeypatch.setenv("RUNBUG_DB_PATH", str(tmp_path / "runbug.db"))
    (tmp_path / "runbug.db").write_bytes(b"new-sqlite")
    entrypoint._resolve_docker_db_path(str(tmp_path))
    assert entrypoint._env("DB_PATH") == str(tmp_path / "runbug.db")


def test_intervals_push_deletes_legacy_adaptrun_events_on_rest_and_dedups():
    calls = []

    class FakeClient(IntervalsClient):
        def __init__(self):
            self.athlete_id = "i123"
            self.api_key = "k"

        def _request(self, method, path, body=None, timeout=15):
            calls.append((method, path, body))
            if method == "GET":
                return [
                    {"id": "ev-1", "name": "[AdaptRun] Easy Run", "start_date_local": "2026-06-02T06:00:00"},
                    {"id": "ev-2", "name": "[RunBug] Easy Run", "start_date_local": "2026-06-02T06:00:00"},
                ]
            return {"id": "ev-1"}

    client = FakeClient()
    res = client.push_daily_workout(date(2026, 6, 2), "Rest", "", workout_type="REST")
    assert res["action"] == "DELETED"
    assert sorted(res["deleted_ids"]) == ["ev-1", "ev-2"]

    calls.clear()
    hres = client.push_schedule_horizon(
        [{"date": "2026-06-02", "workout_type": "EASY", "title": "Easy Run", "intervals_icu_syntax": "- 30m"}],
    )
    assert hres["updated"] == 1
    assert hres["deleted"] == 1


def test_weekly_backup_recognizes_legacy_adaptrun_backup(tmp_path):
    import os
    from backend.scheduler import maybe_run_weekly_backup

    db_file = tmp_path / "runbug.db"
    db_file.write_bytes(b"")
    bdir = tmp_path / "backups"
    bdir.mkdir()
    legacy_bak = bdir / "adaptrun-weekly-20261228-050000.db"
    legacy_bak.write_bytes(b"bk")
    now_ts = os.path.getmtime(legacy_bak) + 3600
    assert maybe_run_weekly_backup(str(db_file), backup_dir=str(bdir), now_ts=now_ts) is None


def test_updaters_preserve_legacy_adaptrun_db():
    import os

    root = os.path.dirname(os.path.dirname(__file__))
    upd_sh = open(os.path.join(root, "update.sh"), encoding="utf-8").read()
    upd_ps1 = open(os.path.join(root, "update-windows.ps1"), encoding="utf-8").read()
    assert "--exclude='adaptrun.db*'" in upd_sh
    assert "--exclude='runbug.db*'" in upd_sh
    assert 'adaptrun.db*' in upd_ps1
    assert 'runbug.db*' in upd_ps1
