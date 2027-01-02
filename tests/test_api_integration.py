"""Full-stack FastAPI TestClient smoke tests (runs in Docker/CI when fastapi + httpx are installed)."""
import os
import tempfile
from datetime import date, timedelta

try:
    import pytest
except ImportError:
    pytest = None


def _skip(reason: str):
    if pytest is not None:
        pytest.skip(reason)
    return


def test_api_smoke_dashboard_cold_start_swaps_shoes_and_backup_restore():
    try:
        from fastapi.testclient import TestClient
        import backend.main as M
        import backend.database as DB
    except ImportError as exc:
        _skip(f"FastAPI/TestClient not installed in this environment: {exc}")
        return

    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "smoke.db")
        orig_db_path = DB.DB_PATH
        orig_token = os.environ.get("RUNBUG_AUTH_TOKEN")
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)
            os.environ["RUNBUG_AUTH_TOKEN"] = "smoke-secret-token"

            client = TestClient(M.app)

            # 1. Auth middleware rejects unauthenticated /api/* and /docs
            assert client.get("/api/dashboard").status_code == 401
            assert client.get("/docs").status_code == 401
            # Absolute URL: httpx treats a bare "//api/..." as a host named "api" and drops it from the path.
            assert client.get("http://testserver//api/dashboard").status_code == 401

            headers = {"Authorization": "Bearer smoke-secret-token"}

            # 2. Cold-start empty DB returns 200 (not 404)
            r_dash = client.get("/api/dashboard", headers=headers)
            assert r_dash.status_code == 200
            body = r_dash.json()
            assert "adaptation" in body and "system" in body
            assert body["system"]["total_activities_count"] == 0

            # 3. Indoor treadmill query param works
            r_tm = client.get("/api/dashboard?indoor_treadmill=true", headers=headers)
            assert r_tm.status_code == 200
            assert r_tm.json()["adaptation"]["indoor_treadmill"] is True

            # 4. Ad-hoc schedule swap & reset
            d1 = date.today().isoformat()
            d2 = (date.today() + timedelta(days=1)).isoformat()
            r_sw = client.post("/api/schedule/swap-days", json={"date_a": d1, "date_b": d2}, headers=headers)
            assert r_sw.status_code == 200 and d1 in r_sw.json()["date_overrides"]
            r_clr = client.delete("/api/schedule/date-overrides", headers=headers)
            assert r_clr.status_code == 200 and r_clr.json()["date_overrides"] == {}

            # 5. Shoe role persistence
            r_sh = client.post("/api/shoes/role", json={"gear_id": "g_test", "role": "TEMPO"}, headers=headers)
            assert r_sh.status_code == 200 and r_sh.json()["role"] == "TEMPO"

            # 6. Daily mobility & v5.8.0 strength / weekly review / GPX endpoints
            r_mob = client.get("/api/mobility?mode=post_run&minutes=8", headers=headers)
            assert r_mob.status_code == 200 and len(r_mob.json()["stretches"]) >= 5
            r_mob_done = client.post("/api/mobility/complete", json={"completed": True}, headers=headers)
            assert r_mob_done.status_code == 200 and r_mob_done.json()["streak"]["completed_today"] is True

            r_str = client.get("/api/strength", headers=headers)
            assert r_str.status_code == 200 and len(r_str.json()["exercises"]) >= 3
            r_str_done = client.post("/api/strength/complete", json={"completed": True}, headers=headers)
            assert r_str_done.status_code == 200 and r_str_done.json()["strength_prehab"]["completed_today"] is True

            # Pruned endpoints return 404/405
            assert client.get("/api/weekly-review", headers=headers).status_code == 404
            assert client.get("/api/templates/activities.csv", headers=headers).status_code == 404
            assert client.get("/api/templates/wellness-patch.csv", headers=headers).status_code == 404
            assert client.post("/api/zones/reset-to-auto", headers=headers).status_code == 404

            # Create an A-race and upload/clear a synthetic GPX course
            r_race = client.post(
                "/api/races",
                json={
                    "name": "Test Hill 21K",
                    "race_date": (date.today() + timedelta(days=10)).isoformat(),
                    "distance_km": 21.1,
                    "priority": "A",
                    "elevation_gain_m": 250,
                    "elevation_loss_m": 250,
                    "terrain": "ROAD",
                },
                headers=headers,
            )
            assert r_race.status_code == 200
            rid = r_race.json()["race"]["race_id"]
            pts = "\n".join(
                f'<trkpt lat="{-33.90 + i * 0.0045:.5f}" lon="18.42"><ele>{100 + (i % 10) * 15}</ele></trkpt>'
                for i in range(45)
            )
            gpx_xml = f'<?xml version="1.0"?><gpx version="1.1"><trk><trkseg>{pts}</trkseg></trk></gpx>'
            r_gpx = client.post(
                f"/api/races/{rid}/gpx",
                files={"file": ("hill.gpx", gpx_xml.encode(), "application/gpx+xml")},
                headers=headers,
            )
            assert r_gpx.status_code == 200 and r_gpx.json()["course"]["distance_km"] > 5.0
            r_gpx_del = client.delete(f"/api/races/{rid}/gpx", headers=headers)
            assert r_gpx_del.status_code == 200 and r_gpx_del.json()["status"] == "DELETED"

            # 7. Rolling backup creation, download, and restore
            r_bak = client.post("/api/system/backup-now", headers=headers)
            assert r_bak.status_code == 200 and r_bak.json()["filename"]
            fname = r_bak.json()["filename"]
            r_res = client.post("/api/system/restore-backup", json={"filename": fname}, headers=headers)
            assert r_res.status_code == 200 and r_res.json()["status"] == "RESTORED"

            # 8. Probabilistic injury risk & 5-level risk_tolerance API contract
            r_cal = client.post("/api/calibration", json={"risk_tolerance": "HIGH"}, headers=headers)
            assert r_cal.status_code == 200 and r_cal.json()["calibration"]["risk_tolerance"] == "HIGH"
            r_dash2 = client.get("/api/dashboard", headers=headers)
            assert r_dash2.status_code == 200
            d2 = r_dash2.json()
            assert d2["calibration"]["risk_tolerance"] == "HIGH"
            assert d2["adaptation"]["injury_risk"]["caution_threshold_pct"] == 35.0
            assert "risk_pct" in d2["adaptation"]["injury_risk"]
            assert "drivers" in d2["adaptation"]["injury_risk"]

            r_sim = client.post(
                "/api/simulate",
                json={
                    "hrv_z": 0.0, "hrv_cv": 3.0, "rhr_z": 0.0,
                    "sys_acwr": 1.0, "mech_acwr": 1.0,
                    "single_session_spike_ratio": 1.8, "foster_monotony_7d": 2.5,
                    "risk_tolerance": "VERY_LOW",
                },
                headers=headers,
            )
            assert r_sim.status_code == 200
            sim_ir = r_sim.json()["adaptation"]["injury_risk"]
            assert sim_ir["risk_tolerance"] == "VERY_LOW"
            assert sim_ir["risk_pct"] >= 22.0

            r_th = client.post("/api/thresholds", json={"risk_tolerance": "LOW"}, headers=headers)
            assert r_th.status_code == 200 and r_th.json()["thresholds"]["risk_tolerance"] == "LOW"
        finally:
            DB.DB_PATH = orig_db_path
            if orig_token is None:
                os.environ.pop("RUNBUG_AUTH_TOKEN", None)
            else:
                os.environ["RUNBUG_AUTH_TOKEN"] = orig_token


def test_s9_security_bounds_demo_seed_and_pruning(monkeypatch):
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    import backend.main as M
    import backend.database as DB
    import backend.scheduler as SCH
    from backend.intervals_client import IntervalsAPIError

    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "s9.db")
        orig_db_path = DB.DB_PATH
        orig_token = os.environ.pop("RUNBUG_AUTH_TOKEN", None)
        orig_demo = os.environ.pop("RUNBUG_DEMO", None)
        orig_lan = os.environ.pop("RUNBUG_ALLOW_LAN_WEBHOOKS", None)
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)

            # 1. Default empty DB startup does NOT auto-seed 730 synthetic days unless RUNBUG_DEMO=1
            with TestClient(M.app) as client:
                assert DB.load_activities(test_db) == []
                assert DB.load_wellness(test_db) == []

                # 2. Cross-origin POST to /api/system/import-backup returns 403 even with no auth token
                r_csrf = client.post(
                    "/api/system/import-backup",
                    headers={"Origin": "https://evil.example"},
                    files={"file": ("b.db", b"SQLite format 3\x00bad", "application/octet-stream")},
                )
                assert r_csrf.status_code == 403
                r_sfs = client.post(
                    "/api/system/import-backup",
                    headers={"Sec-Fetch-Site": "cross-site"},
                    files={"file": ("b.db", b"SQLite format 3\x00bad", "application/octet-stream")},
                )
                assert r_sfs.status_code == 403

                # 3. Dynamic host guard: rejects rogue/LAN Host without token, allows LAN/Tailscale with token,
                #    and respects explicit RUNBUG_ALLOWED_HOSTS pinning.
                assert client.get("/api/dashboard", headers={"Host": "evil.example"}).status_code == 400
                assert client.get("/api/dashboard", headers={"Host": "100.101.102.103:8000"}).status_code == 400
                assert client.get("/api/dashboard", headers={"Host": "192.168.1.20:8000"}).status_code == 400
                # Invalid Host must reject BEFORE body parsing (even with invalid NaN JSON)
                r_host_first = client.post(
                    "/api/thresholds",
                    content='{"risk_tolerance":NaN}',
                    headers={"Host": "evil.example", "Content-Type": "application/json"},
                )
                assert r_host_first.status_code == 400
                assert "host" in r_host_first.text.lower()
                # With RUNBUG_AUTH_TOKEN and no RUNBUG_ALLOWED_HOSTS, Tailscale/LAN hosts are allowed (still auth-guarded)
                monkeypatch.setenv("RUNBUG_AUTH_TOKEN", "secret-tok-123")
                monkeypatch.delenv("RUNBUG_ALLOWED_HOSTS", raising=False)
                assert client.get(
                    "/api/dashboard",
                    headers={"Host": "100.101.102.103:8000", "Authorization": "Bearer secret-tok-123"},
                ).status_code == 200
                assert client.get(
                    "/api/dashboard",
                    headers={"Host": "100.101.102.103:8000"},
                ).status_code == 401
                # With explicit RUNBUG_ALLOWED_HOSTS, non-listed hosts are rejected even with a valid token
                monkeypatch.setenv("RUNBUG_ALLOWED_HOSTS", "home.local")
                assert client.get(
                    "/api/dashboard",
                    headers={"Host": "100.101.102.103:8000", "Authorization": "Bearer secret-tok-123"},
                ).status_code == 400
                assert client.get(
                    "/api/dashboard",
                    headers={"Host": "home.local:8000", "Authorization": "Bearer secret-tok-123"},
                ).status_code == 200
                # Wildcard '*' allowed explicitly
                monkeypatch.setenv("RUNBUG_ALLOWED_HOSTS", "*")
                assert client.get(
                    "/api/dashboard",
                    headers={"Host": "100.101.102.103:8000", "Authorization": "Bearer secret-tok-123"},
                ).status_code == 200
                monkeypatch.delenv("RUNBUG_AUTH_TOKEN", raising=False)
                monkeypatch.delenv("RUNBUG_ALLOWED_HOSTS", raising=False)

                # 4. POST /api/thresholds with NaN returns 400; tolerance-only never resets thresholds
                with M.CFG_LOCK:
                    M.cfg.hrv_z_downgrade = -1.1
                    M.cfg.hrv_cv_alert = 8.5
                    M.cfg.rhr_z_alert = 1.4
                    M.cfg.acwr_caution = 1.28
                    M.cfg.lthr_override_bpm = 171
                    M.cfg.lthr_source = "MANUAL"
                    M.cfg.max_hr_default = 191
                    M.cfg.max_hr_source = "MANUAL"
                r_nan = client.post(
                    "/api/thresholds",
                    content='{"risk_tolerance":"NORMAL","hrv_z_downgrade":NaN}',
                    headers={"Content-Type": "application/json"},
                )
                assert r_nan.status_code == 400
                r_tol = client.post("/api/thresholds", json={"risk_tolerance": "HIGH"})
                assert r_tol.status_code == 200
                th = r_tol.json()["thresholds"]
                assert th["risk_tolerance"] == "HIGH"
                assert th["hrv_z_downgrade"] == -1.1 and th["hrv_cv_alert"] == 8.5
                assert th["rhr_z_alert"] == 1.4 and th["acwr_caution"] == 1.28

                # 5. Partial POST /api/calibration preserves lthr_override_bpm & validates bounds/pairs
                r_part = client.post("/api/calibration", json={"tau1_fitness": 45.0})
                assert r_part.status_code == 200
                assert M.cfg.lthr_override_bpm == 171
                assert client.post("/api/calibration", json={"tau1_fitness": 10.0, "tau2_fatigue": 9.0}).status_code == 400
                assert client.post("/api/calibration", json={"tau1_fitness": True}).status_code == 400
                assert client.post("/api/calibration", json={"sleep_downgrade_hours": 4.7}).status_code == 400

                # 6. /api/dashboard.calibration matches exact 11 UI controls & drops removed keys
                d = client.get("/api/dashboard").json()
                assert set(d["calibration"].keys()) == {
                    "tau1_fitness", "tau2_fatigue", "max_hr_default",
                    "lthr_override_bpm", "lt1_override_bpm", "hr_zone_model",
                    "metabolic_chronic_floor", "mechanical_chronic_floor",
                    "sleep_downgrade_hours", "risk_tolerance", "auto_schedule_assessments",
                }
                for removed_key in ("weekly_review", "adaptive_deload", "resolved_planned_type"):
                    assert removed_key not in d

                # 7. Upstream Intervals 401/403 maps to HTTP 502 with upstream_status
                class _UnauthClient:
                    def __init__(self, aid, key): pass
                    def test_connection(self):
                        raise IntervalsAPIError("Unauthorized", status_code=401)
                with patch.object(M, "IntervalsClient", _UnauthClient):
                    r_401 = client.post("/api/intervals/test", json={"athlete_id": "i1", "api_key": "bad"})
                assert r_401.status_code == 502
                assert r_401.json()["detail"]["upstream_status"] == 401

                # 8. replace_existing requires lookback_days >= 365
                r_rep = client.post("/api/intervals/sync", json={"api_key": "k", "lookback_days": 30, "replace_existing": True})
                assert r_rep.status_code == 400

                # 9. Webhook SSRF blocks loopback, metadata, RFC1918 (unless RUNBUG_ALLOW_LAN_WEBHOOKS=1), and redirects
                with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 80))]):
                    with pytest.raises(ValueError):
                        SCH.validate_webhook_url("http://127.0.0.1:9999/hook")
                with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("169.254.169.254", 80))]):
                    with pytest.raises(ValueError):
                        SCH.validate_webhook_url("http://169.254.169.254/latest/meta-data")
                with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("192.168.1.50", 8080))]):
                    with pytest.raises(ValueError):
                        SCH.validate_webhook_url("http://192.168.1.50:8080/hook")
                    os.environ["RUNBUG_ALLOW_LAN_WEBHOOKS"] = "1"
                    _, _, pinned, _ = SCH.validate_webhook_url("http://192.168.1.50:8080/hook")
                    assert pinned == "192.168.1.50"
                # Redirect handler refuses 302
                with pytest.raises(ValueError):
                    SCH._NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1/")
                # Provider matching uses parsed.hostname (rejects spoofed userinfo/subdomain)
                _, hdrs = SCH._format_webhook_payload(
                    __import__("urllib.parse").parse.urlparse("https://discord.com.evil.example/api"),
                    "discord.com.evil.example", "hi", "T", "r",
                )
                assert hdrs["Content-Type"].startswith("text/plain")

                # 10. RpeLogRequest bounds & bracket stripping; clearing intervals_api_key
                assert client.post("/api/log-rpe", json={"day": date.today().isoformat(), "rpe": 11}).status_code == 422
                with M.CFG_LOCK:
                    M.cfg.intervals_api_key = "TEMP_KEY"
                assert client.post("/api/system/settings", json={"clear_intervals_api_key": True}).status_code == 200
                assert M.cfg.intervals_api_key == ""
                assert client.post("/api/system/settings", json={"auto_sync_hour": True}).status_code == 400
                assert client.post("/api/system/settings", json={"body_weight_kg": 72.5}).status_code == 200
                assert M.cfg.weight_source == "MANUAL"

                # 11. RUNBUG_DEMO=1 seeds an empty DB on startup
                os.environ["RUNBUG_DEMO"] = "1"
                with TestClient(M.app):
                    assert len(DB.load_activities(test_db)) > 0
        finally:
            DB.DB_PATH = orig_db_path
            if orig_token is None:
                os.environ.pop("RUNBUG_AUTH_TOKEN", None)
            else:
                os.environ["RUNBUG_AUTH_TOKEN"] = orig_token
            if orig_demo is None:
                os.environ.pop("RUNBUG_DEMO", None)
            else:
                os.environ["RUNBUG_DEMO"] = orig_demo
            if orig_lan is None:
                os.environ.pop("RUNBUG_ALLOW_LAN_WEBHOOKS", None)
            else:
                os.environ["RUNBUG_ALLOW_LAN_WEBHOOKS"] = orig_lan


def test_s10_cache_isolation_plan_writes_uploads_and_future_dates():
    import io
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    import backend.database as DB
    import backend.engine_service as ES
    import backend.main as M
    import backend.plan_history as PH
    from backend.models import WellnessDay

    orig_db_path = DB.DB_PATH
    orig_prefs = dict(M.cfg.mobility_prefs or {})
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = os.path.join(tmpdir, "s10.db")
        DB.DB_PATH = test_db
        try:
            with TestClient(M.app) as client:
                today = date.today()
                DB.save_wellness([
                    WellnessDay(day=today - timedelta(days=i), hrv_rmssd=62.0, rhr=49.0, sleep_hours=7.5)
                    for i in range(15)
                ], db_path=test_db)

                # 1. Warm dashboard & engine cache; second steady-state GET performs zero daily_plans writes
                r1 = client.get("/api/dashboard")
                assert r1.status_code == 200
                assert "backup_status" not in r1.json()["system"]
                assert "backup_status" in client.get("/api/system/logs").json()

                write_calls = []
                with patch.object(PH, "save_daily_plan", lambda *a, **kw: write_calls.append(a)):
                    r2 = client.get("/api/dashboard")
                    assert r2.status_code == 200
                    assert client.get("/api/mobility?mode=post_run&minutes=8").status_code == 200
                    assert client.get("/api/calendar?weeks=2").status_code == 200
                    assert client.get("/api/strength").status_code == 200
                assert write_calls == [], f"Unexpected daily_plans writes: {write_calls}"

                # 2. Toggling mobility_prefs does not bump engine version or evict _STATE_CACHE
                eng_v_before = DB.get_engine_version()
                with ES._STATE_CACHE_LOCK:
                    keys_before = set(ES._STATE_CACHE.keys())
                r_prefs = client.post("/api/mobility/prefs", json={"hold_scale": 1.25})
                assert r_prefs.status_code == 200
                assert DB.get_engine_version() == eng_v_before
                with ES._STATE_CACHE_LOCK:
                    assert keys_before.issubset(set(ES._STATE_CACHE.keys()))

                # 3. GET /api/mobility applies hold_scale to estimated_total_sec/min without mutating stretches
                r_mob_base = client.get("/api/mobility?mode=post_run&minutes=8")
                assert r_mob_base.status_code == 200
                mob_j = r_mob_base.json()
                unscaled_sum = sum(st["total_sec"] for st in mob_j["stretches"])
                assert mob_j["estimated_total_sec"] > unscaled_sum

                # 4. Future completion dates rejected with 400
                tomorrow = (today + timedelta(days=1)).isoformat()
                assert client.post("/api/mobility/complete", json={"day": tomorrow, "completed": True}).status_code == 400
                assert client.post("/api/strength/complete", json={"day": tomorrow, "completed": True}).status_code == 400

                # 5. Oversized CSV upload rejected with 413 via capped reader
                big_csv = io.BytesIO(b"date,hrv_rmssd\n" + b"a" * (M.MAX_CSV_UPLOAD_BYTES + 64))
                r_big = client.post("/api/patch-csv", files={"file": ("big.csv", big_csv, "text/csv")})
                assert r_big.status_code == 413

                # 6. Shared race validation rejects invalid distance
                assert client.post("/api/races", json={"name": "Bad", "race_date": tomorrow, "distance_km": 0}).status_code == 400
        finally:
            DB.DB_PATH = orig_db_path
            with M.CFG_LOCK:
                M.cfg.mobility_prefs = orig_prefs
            ES.invalidate_state_cache()


def test_static_assets_and_sw_send_no_cache_revalidation_headers():
    import re
    from pathlib import Path
    from fastapi.testclient import TestClient
    import backend.main as M

    client = TestClient(M.app)
    for url in ("/", "/sw.js", "/static/styles.css", "/static/js/daily_plan.js"):
        r = client.get(url)
        assert r.status_code == 200, url
        assert "no-cache" in (r.headers.get("cache-control") or "").lower(), (url, r.headers.get("cache-control"))

    sw_src = (Path(__file__).resolve().parent.parent / "frontend" / "sw.js").read_text(encoding="utf-8")
    assert re.search(r'const CACHE_NAME = "runbug-v\d+\.\d+\.\d+-[a-z0-9-]+-r\d+";', sw_src)
    assert '"/static/js/hr_zones.js"' in sw_src
    assert 'cache: "no-cache"' in sw_src


def test_guard4_frontend_backend_api_contracts(tmp_path):
    """Structural Guard #4: verify frontend readers match backend payload schemas and dead UI strings are gone."""
    from datetime import date
    from pathlib import Path
    from fastapi.testclient import TestClient
    import backend.database as DB
    import backend.main as M
    import backend.engine_service as ES
    from backend.models import SanitizedActivity
    from backend.physiology import compute_rep_split_debrief
    from backend.planner import parse_workout_steps

    root = Path(__file__).resolve().parent.parent
    today_js = (root / "frontend" / "js" / "today.js").read_text(encoding="utf-8")
    app_js = (root / "frontend" / "app.js").read_text(encoding="utf-8")
    lab_js = (root / "frontend" / "js" / "lab.js").read_text(encoding="utf-8")
    risk_js = (root / "frontend" / "js" / "risk_settings.js").read_text(encoding="utf-8")
    system_js = (root / "frontend" / "js" / "system.js").read_text(encoding="utf-8")
    index_html = (root / "frontend" / "index.html").read_text(encoding="utf-8")

    # 1. Rep-split debrief shape matches renderRepDebriefBox readers
    act = SanitizedActivity(
        activity_id="deb1", activity_date=date.today(), sport_type="Run", name="Threshold 4x5m",
        duration_min=45.0, distance_km=10.0, is_interval_or_race=True,
        work_reps=[
            {"duration_sec": 300.0, "gap_sec_km": 230.0, "avg_hr": 172.0},
            {"duration_sec": 300.0, "gap_sec_km": 232.0, "avg_hr": 175.0},
            {"duration_sec": 300.0, "gap_sec_km": 245.0, "avg_hr": 178.0},
            {"duration_sec": 300.0, "gap_sec_km": 255.0, "avg_hr": 180.0},
        ],
    )
    debrief = compute_rep_split_debrief(act)
    assert debrief is not None
    for k in ("verdict", "coaching_note", "label", "suggested_action", "suggested_tss_scale", "suggested_pct_reduction"):
        assert k in debrief
    assert "!d.available" not in today_js
    assert "d.suggested_tss_scale" in today_js and "d.suggested_pct_reduction" in today_js

    # 2. RTR gate, top-level gaps, heat_hr_fallback_wbgt_c dashboard contract
    db_file = str(tmp_path / "g4.db")
    orig_db = DB.DB_PATH
    try:
        DB.DB_PATH = db_file
        DB.init_db(db_file)
        ES.invalidate_state_cache()
        client = TestClient(M.app, base_url="http://localhost:8000")
        dash = client.get("/api/dashboard", headers={"Host": "localhost:8000"}).json()
        assert "rtr_gate" in dash["adaptation"] and "active" in dash["adaptation"]["rtr_gate"]
        assert "rtr_cleared_date" in dash["system"]
        assert "gaps" in dash and isinstance(dash["gaps"], list)
        assert "heat_hr_fallback_wbgt_c" in dash["system"]
        assert "ad.rtr_gate" in today_js and "systemInfo.rtr_cleared_date" in today_js
        assert "data.gaps" in app_js
        assert "heat_hr_fallback_wbgt_c" in system_js
    finally:
        DB.DB_PATH = orig_db
        ES.invalidate_state_cache()

    # 3. Lab preset, Overload Risk Index copy, dead DOM/functions removed
    assert 'name === "acwr_overload"' in lab_js
    assert "% injury risk" not in risk_js
    assert "Overload Risk Index" in risk_js
    assert 'id="deloadBanner"' not in index_html
    assert "function renderToday(" not in (root / "frontend" / "js" / "daily_plan.js").read_text(encoding="utf-8")

    # 4. Bare Z5 assessment Pace lines tag Z5
    mas_steps = parse_workout_steps("6m MAS Assessment\n- 6m 3:30-3:45/km Pace", 30)
    cs_steps = parse_workout_steps("3.2 km CS Assessment\n- 3.2km 3:45-3:55/km Pace", 30)
    assert mas_steps[0]["zone"] == "Z5"
    assert cs_steps[0]["zone"] == "Z5"


def test_f6_csrf_scheme_mismatch_max_hr_source_and_dashboard_hold_scale(tmp_path):
    """M-09, M-10, P3: cross-scheme Origin returns 403; unchanged max_hr_default preserves source; dashboard honors hold_scale."""
    from fastapi.testclient import TestClient
    import backend.database as DB
    import backend.main as M
    import backend.engine_service as ES

    db_file = str(tmp_path / "f6_api.db")
    orig_db = DB.DB_PATH
    orig_cfg = M.cfg.export_persisted()
    try:
        DB.DB_PATH = db_file
        DB.init_db(db_file)
        ES.invalidate_state_cache()
        client = TestClient(M.app, base_url="http://localhost:8000")

        # Cross-scheme Origin on http://localhost:8000 must return 403
        r_csrf = client.post(
            "/api/mobility/prefs",
            json={"hold_scale": 1.0},
            headers={"Origin": "https://localhost:8000", "Host": "localhost:8000"},
        )
        assert r_csrf.status_code == 403

        # Saving tau1_fitness with unchanged max_hr_default preserves non-MANUAL max_hr_source
        with M.CFG_LOCK:
            M.cfg.max_hr_default = 192
            M.cfg.max_hr_source = "INTERVALS"
        r_cal = client.post(
            "/api/calibration",
            json={"tau1_fitness": 40.0, "max_hr_default": 192},
            headers={"Host": "localhost:8000"},
        )
        assert r_cal.status_code == 200
        assert M.cfg.max_hr_source == "INTERVALS"

        # GET /api/dashboard daily_mobility respects hold_scale
        r_base = client.get("/api/dashboard", headers={"Host": "localhost:8000"})
        assert r_base.status_code == 200
        base_sec = r_base.json()["daily_mobility"]["estimated_total_sec"]
        assert base_sec > 0
        r_pref = client.post(
            "/api/mobility/prefs",
            json={"hold_scale": 1.5},
            headers={"Host": "localhost:8000"},
        )
        assert r_pref.status_code == 200
        r_scaled = client.get("/api/dashboard", headers={"Host": "localhost:8000"})
        assert r_scaled.status_code == 200
        scaled_sec = r_scaled.json()["daily_mobility"]["estimated_total_sec"]
        assert scaled_sec > base_sec
    finally:
        DB.DB_PATH = orig_db
        with M.CFG_LOCK:
            M.cfg.apply_persisted(orig_cfg)
        ES.invalidate_state_cache()


def test_swap_days_promotes_auto_planned_sessions_and_moves_calibration_test(tmp_path):
    """Swapping two AUTO days promotes their planned kinds so workouts actually exchange."""
    from fastapi.testclient import TestClient
    import backend.database as DB
    import backend.main as M
    import backend.engine_service as ES

    orig_db = DB.DB_PATH
    with M.CFG_LOCK:
        orig_cfg = M.cfg.export_persisted()
    try:
        db_file = str(tmp_path / "swap_auto.db")
        DB.DB_PATH = db_file
        DB.init_db(db_file)
        with M.CFG_LOCK:
            M.cfg.apply_persisted({})
            M.cfg.day_constraints = {
                str(i): {"role": "AUTO", "max_duration_min": 100} for i in range(7)
            }
            M.cfg.day_constraints["5"] = {"role": "PIN_LONG_RUN", "max_duration_min": 180}
            M.cfg.date_overrides = {}
            M.cfg.scheduled_calibration_test = None
            DB.save_settings(M.cfg.export_persisted(), db_path=db_file)
        ES.invalidate_state_cache()

        headers = {"Origin": "http://localhost:8000", "Host": "localhost:8000"}
        client = TestClient(M.app, base_url="http://localhost:8000")

        # Inspect next 14 days to pick two AUTO days with distinct planned kinds (e.g. EASY vs REST or HARD vs EASY)
        b = M._build_today_adaptation_bundle(planned_type="AUTO", modality="HYBRID", horizon_weeks=3, indoor_treadmill=False)
        plan_days = [
            d for d in (b.get("daily_plan") or {}).get("days") or []
            if d["date"] > date.today().isoformat() and d["day_rule"].startswith("AUTO ")
            and d["kind"] in ("HARD", "EASY", "REST")
        ]
        pair = None
        for i in range(len(plan_days)):
            for j in range(i + 1, len(plan_days)):
                if plan_days[i]["kind"] != plan_days[j]["kind"]:
                    pair = (plan_days[i], plan_days[j])
                    break
            if pair:
                break
        assert pair is not None, f"Expected two AUTO days with different kinds, got {plan_days}"
        day_a, day_b = pair

        # Also book a calibration test on day_a to verify it travels with the swap
        with M.CFG_LOCK:
            M.cfg.scheduled_calibration_test = {
                "test_type": "LTHR_30M",
                "scheduled_date": day_a["date"],
                "created_at": date.today().isoformat(),
            }
            DB.save_settings(M.cfg.export_persisted(), db_path=db_file)

        r_sw = client.post(
            "/api/schedule/swap-days",
            json={"date_a": day_a["date"], "date_b": day_b["date"]},
            headers=headers,
        )
        assert r_sw.status_code == 200, r_sw.text
        ov = r_sw.json()["date_overrides"]
        assert ov[day_a["date"]]["role"] != "AUTO"
        assert ov[day_b["date"]]["role"] != "AUTO"
        assert ov[day_a["date"]]["role"] != ov[day_b["date"]]["role"]
        assert M.cfg.scheduled_calibration_test["scheduled_date"] == day_b["date"]

        # Verify the resulting daily plan actually exchanged the two kinds
        b_after = M._build_today_adaptation_bundle(planned_type="AUTO", modality="HYBRID", horizon_weeks=3, indoor_treadmill=False)
        after_map = {d["date"]: d["kind"] for d in (b_after.get("daily_plan") or {}).get("days") or []}
        assert after_map[day_a["date"]] == day_b["kind"]
        assert after_map[day_b["date"]] == day_a["kind"]
    finally:
        DB.DB_PATH = orig_db
        with M.CFG_LOCK:
            M.cfg.apply_persisted(orig_cfg)
        ES.invalidate_state_cache()
