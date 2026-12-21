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
        orig_main_db = M.DB_PATH
        orig_token = os.environ.get("ADAPTRUN_AUTH_TOKEN")
        try:
            DB.DB_PATH = test_db
            M.DB_PATH = test_db
            DB.init_db(test_db)
            os.environ["ADAPTRUN_AUTH_TOKEN"] = "smoke-secret-token"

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

            r_wk = client.get("/api/weekly-review", headers=headers)
            # Endpoint returns compute_weekly_review() unwrapped: null on a fresh DB with too little history.
            assert r_wk.status_code == 200 and (r_wk.json() is None or isinstance(r_wk.json(), dict))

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
            M.DB_PATH = orig_main_db
            if orig_token is None:
                os.environ.pop("ADAPTRUN_AUTH_TOKEN", None)
            else:
                os.environ["ADAPTRUN_AUTH_TOKEN"] = orig_token
