"""Tests for SQLite database backup import (backend.database, FastAPI endpoint, and frontend wiring)."""

import os
import re
import sqlite3
import tempfile
from datetime import date

try:
    import pytest
except ImportError:
    pytest = None


def _skip(reason: str):
    if pytest is not None:
        pytest.skip(reason)
    return


def test_restore_sqlite_from_path_round_trip_and_safety():
    try:
        from backend.database import (
            init_db,
            save_settings,
            load_settings,
            save_activities,
            load_activities,
            create_sqlite_backup,
            restore_sqlite_from_path,
            get_db_version,
            get_conn,
        )
        from backend.models import ActivityIn
    except ImportError as exc:
        _skip(f"Backend dependencies unavailable: {exc}")
        return

    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "live.db")
        bak_dir = os.path.join(td, "backups")
        export_path = os.path.join(td, "exported-backup.db")
        init_db(db_path)

        save_settings(
            {
                "intervals_api_key": "LIVE_SECRET_KEY",
                "notification_webhook_url": "https://ntfy.sh/live-secret",
                "auto_sync_hour": 5,
                "training_modality": "RUN_ONLY",
            },
            db_path=db_path,
        )
        save_activities(
            [
                ActivityIn(
                    activity_id="act_keep",
                    activity_date=date(2026, 5, 1),
                    sport_type="Run",
                    name="Exported Run",
                    duration_min=45,
                    distance_km=9.0,
                )
            ],
            db_path=db_path,
        )

        # Create exported secret-scrubbed backup
        create_sqlite_backup(export_path, db_path=db_path)
        assert "intervals_api_key" not in load_settings(export_path)

        # Mutate live DB after export
        save_activities(
            [
                ActivityIn(
                    activity_id="act_mutated",
                    activity_date=date(2026, 5, 2),
                    sport_type="Run",
                    name="Extra Run",
                    duration_min=30,
                    distance_km=5.0,
                )
            ],
            db_path=db_path,
        )
        save_settings(
            {
                "intervals_api_key": "LIVE_SECRET_KEY",
                "notification_webhook_url": "https://ntfy.sh/live-secret",
                "auto_sync_hour": 9,
                "training_modality": "HYBRID",
            },
            db_path=db_path,
        )
        assert len(load_activities(db_path)) == 2

        ver_before = get_db_version()
        res = restore_sqlite_from_path(
            export_path,
            backup_dir=bak_dir,
            db_path=db_path,
            source_label="exported-backup.db",
        )
        assert res["restored_from"] == "exported-backup.db"
        assert res["safety_backup"] and res["safety_backup"].startswith("pre-restore-")
        assert os.path.isfile(os.path.join(bak_dir, res["safety_backup"]))
        assert get_db_version() > ver_before

        acts = load_activities(db_path)
        assert len(acts) == 1 and acts[0].activity_id == "act_keep"

        restored_settings = load_settings(db_path)
        assert restored_settings.get("intervals_api_key") == "LIVE_SECRET_KEY"
        assert restored_settings.get("notification_webhook_url") == "https://ntfy.sh/live-secret"
        assert restored_settings.get("auto_sync_hour") == 5
        assert restored_settings.get("training_modality") == "RUN_ONLY"

        conn = get_conn(db_path)
        try:
            jm = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            assert str(jm).lower() == "wal"
        finally:
            conn.close()


def test_restore_sqlite_from_path_legacy_schema_and_validation_rejections():
    try:
        from backend.database import (
            init_db,
            save_activities,
            load_activities,
            load_races,
            load_prescriptions,
            restore_sqlite_from_path,
        )
        from backend.models import ActivityIn
    except ImportError as exc:
        _skip(f"Backend dependencies unavailable: {exc}")
        return

    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "live.db")
        bak_dir = os.path.join(td, "backups")
        init_db(db_path)
        save_activities(
            [
                ActivityIn(
                    activity_id="live_1",
                    activity_date=date(2026, 6, 1),
                    sport_type="Run",
                    name="Live Run",
                    duration_min=40,
                    distance_km=8.0,
                )
            ],
            db_path=db_path,
        )

        # 1. Non-SQLite file must be rejected without touching live DB
        bad_txt = os.path.join(td, "not-sqlite.db")
        with open(bad_txt, "w", encoding="utf-8") as f:
            f.write("SELECT * FROM activities;")
        try:
            restore_sqlite_from_path(bad_txt, bak_dir, db_path=db_path)
            assert False, "Expected ValueError for non-SQLite file"
        except ValueError:
            pass
        assert [a.activity_id for a in load_activities(db_path)] == ["live_1"]

        # 2. Corrupted bytes with SQLite header must be rejected
        corrupt_db = os.path.join(td, "corrupt.db")
        with open(corrupt_db, "wb") as f:
            f.write(b"SQLite format 3\x00" + b"\xff" * 4096)
        try:
            restore_sqlite_from_path(corrupt_db, bak_dir, db_path=db_path)
            assert False, "Expected ValueError for corrupted SQLite file"
        except ValueError:
            pass
        assert [a.activity_id for a in load_activities(db_path)] == ["live_1"]

        # 3. Missing required tables must be rejected
        missing_tbl_db = os.path.join(td, "missing-tables.db")
        c = sqlite3.connect(missing_tbl_db)
        c.execute("CREATE TABLE other (id INTEGER PRIMARY KEY)")
        c.commit()
        c.close()
        try:
            restore_sqlite_from_path(missing_tbl_db, bak_dir, db_path=db_path)
            assert False, "Expected ValueError for missing tables"
        except ValueError:
            pass

        # 4. Wrong columns on required table must be rejected
        bad_cols_db = os.path.join(td, "bad-cols.db")
        c = sqlite3.connect(bad_cols_db)
        c.execute("CREATE TABLE activities (id TEXT PRIMARY KEY)")
        c.execute("CREATE TABLE wellness (day TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.commit()
        c.close()
        try:
            restore_sqlite_from_path(bad_cols_db, bak_dir, db_path=db_path)
            assert False, "Expected ValueError for missing required columns"
        except ValueError:
            pass

        # 5. Self-restore must be rejected
        try:
            restore_sqlite_from_path(db_path, bak_dir, db_path=db_path)
            assert False, "Expected ValueError for self-restore"
        except ValueError:
            pass

        # 6. Legacy backup containing only core tables upgrades cleanly via init_db
        legacy_db = os.path.join(td, "legacy.db")
        c = sqlite3.connect(legacy_db)
        c.execute("CREATE TABLE activities (activity_id TEXT PRIMARY KEY, activity_date TEXT NOT NULL, payload TEXT NOT NULL)")
        c.execute("CREATE TABLE wellness (day TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        legacy_act = ActivityIn(
            activity_id="legacy_1",
            activity_date=date(2026, 4, 1),
            sport_type="Run",
            name="Legacy Run",
            duration_min=35,
            distance_km=6.5,
        )
        c.execute(
            "INSERT INTO activities (activity_id, activity_date, payload) VALUES (?, ?, ?)",
            (legacy_act.activity_id, legacy_act.activity_date.isoformat(), legacy_act.model_dump_json()),
        )
        c.commit()
        c.close()

        restore_sqlite_from_path(legacy_db, bak_dir, db_path=db_path, source_label="legacy.db")
        assert [a.activity_id for a in load_activities(db_path)] == ["legacy_1"]
        assert load_races(db_path) == []
        assert load_prescriptions(db_path) == []


def test_api_import_backup_round_trip_auth_and_validation():
    try:
        from fastapi.testclient import TestClient
        import backend.main as M
        import backend.database as DB
    except (ImportError, RuntimeError) as exc:
        _skip(f"FastAPI/TestClient not available in this environment: {exc}")
        return

    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "api_import.db")
        orig_db_path = DB.DB_PATH
        orig_token = os.environ.get("ADAPTRUN_AUTH_TOKEN")
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)
            os.environ["ADAPTRUN_AUTH_TOKEN"] = "import-secret-token"
            headers = {"Authorization": "Bearer import-secret-token"}

            client = TestClient(M.app)

            # Configure initial state and create a race
            r_set = client.post(
                "/api/system/settings",
                json={
                    "intervals_athlete_id": "i999",
                    "intervals_api_key": "KEEP_THIS_API_KEY",
                    "auto_sync_hour": 6,
                    "training_modality": "PACE_ONLY",
                },
                headers=headers,
            )
            assert r_set.status_code == 200
            r_race = client.post(
                "/api/races",
                json={
                    "name": "Baseline Race",
                    "race_date": "2026-10-18",
                    "distance_km": 21.1,
                    "priority": "A",
                    "elevation_gain_m": 120,
                    "elevation_loss_m": 120,
                    "terrain": "ROAD",
                },
                headers=headers,
            )
            assert r_race.status_code == 200

            # Export DB via GET /api/system/backup
            r_dl = client.get("/api/system/backup", headers=headers)
            assert r_dl.status_code == 200
            exported_bytes = r_dl.content
            assert exported_bytes.startswith(b"SQLite format 3\x00")

            # Mutate live DB & settings after export
            r_set2 = client.post(
                "/api/system/settings",
                json={
                    "intervals_athlete_id": "i111",
                    "auto_sync_hour": 11,
                    "training_modality": "HYBRID",
                },
                headers=headers,
            )
            assert r_set2.status_code == 200
            r_race2 = client.post(
                "/api/races",
                json={
                    "name": "Temporary Race",
                    "race_date": "2026-11-22",
                    "distance_km": 42.2,
                    "priority": "B",
                    "elevation_gain_m": 200,
                    "elevation_loss_m": 200,
                    "terrain": "ROAD",
                },
                headers=headers,
            )
            assert r_race2.status_code == 200
            assert len(DB.load_races(test_db)) == 2

            # 1. Auth required
            r_unauth = client.post(
                "/api/system/import-backup",
                files={"file": ("backup.db", exported_bytes, "application/octet-stream")},
            )
            assert r_unauth.status_code == 401

            # 2. Validation rejections keep live DB untouched
            r_bad_ext = client.post(
                "/api/system/import-backup",
                files={"file": ("notes.csv", b"a,b\n1,2\n", "text/csv")},
                headers=headers,
            )
            assert r_bad_ext.status_code == 400

            r_empty = client.post(
                "/api/system/import-backup",
                files={"file": ("empty.db", b"", "application/octet-stream")},
                headers=headers,
            )
            assert r_empty.status_code == 400

            r_not_sqlite = client.post(
                "/api/system/import-backup",
                files={"file": ("fake.db", b"not a sqlite database", "application/octet-stream")},
                headers=headers,
            )
            assert r_not_sqlite.status_code == 400
            assert len(DB.load_races(test_db)) == 2

            # 3. Valid import restores exported state, reloads cfg, preserves live secret, and creates safety backup
            r_imp = client.post(
                "/api/system/import-backup",
                files={"file": ("my-export.db", exported_bytes, "application/octet-stream")},
                headers=headers,
            )
            assert r_imp.status_code == 200
            body = r_imp.json()
            assert body["status"] == "RESTORED"
            assert body["restored_from"] == "my-export.db"
            assert body["safety_backup"] and body["safety_backup"].startswith("pre-restore-")
            assert body["counts"]["races"] == 1

            races_after = DB.load_races(test_db)
            assert len(races_after) == 1 and races_after[0].name == "Baseline Race"
            assert M.cfg.training_modality == "PACE_ONLY"
            assert M.cfg.auto_sync_hour == 6
            assert M.cfg.intervals_api_key == "KEEP_THIS_API_KEY"
            assert DB.load_settings(test_db).get("intervals_api_key") == "KEEP_THIS_API_KEY"
        finally:
            DB.DB_PATH = orig_db_path
            if orig_token is None:
                os.environ.pop("ADAPTRUN_AUTH_TOKEN", None)
            else:
                os.environ["ADAPTRUN_AUTH_TOKEN"] = orig_token


def test_fastapi_import_backup_endpoint_direct():
    """Exercises FastAPI endpoint functions directly without requiring httpx."""
    try:
        import asyncio
        import io
        from fastapi import HTTPException, UploadFile
        import backend.main as M
        import backend.database as DB
    except ImportError as exc:
        _skip(f"FastAPI not installed in this environment: {exc}")
        return

    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "direct_import.db")
        orig_db_path = DB.DB_PATH
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)

            # Configure initial state & export using download_db_backup()
            DB.save_settings(
                {
                    "intervals_athlete_id": "i777",
                    "intervals_api_key": "DIRECT_SECRET_KEY",
                    "auto_sync_hour": 6,
                    "training_modality": "RUN_ONLY",
                },
                db_path=test_db,
            )
            with M.CFG_LOCK:
                M.cfg.reset_to_defaults()
                M.cfg.apply_persisted(DB.load_settings(test_db))

            from backend.models import RaceGoal
            DB.save_races(
                [
                    RaceGoal(
                        race_id="r_base",
                        name="Direct Baseline Race",
                        race_date=date(2026, 10, 18),
                        distance_km=21.1,
                        priority="A",
                    )
                ],
                db_path=test_db,
            )

            resp = M.download_db_backup()
            try:
                with open(resp.path, "rb") as fh:
                    exported_bytes = fh.read()
            finally:
                M._cleanup_temp_file(resp.path)
            assert exported_bytes.startswith(b"SQLite format 3\x00")

            # Mutate live DB & in-memory cfg
            DB.save_races(
                [
                    RaceGoal(
                        race_id="r_extra",
                        name="Mutated Extra Race",
                        race_date=date(2026, 11, 20),
                        distance_km=42.2,
                        priority="B",
                    )
                ],
                db_path=test_db,
            )
            DB.save_settings(
                {
                    "intervals_athlete_id": "i111",
                    "intervals_api_key": "DIRECT_SECRET_KEY",
                    "auto_sync_hour": 10,
                    "training_modality": "HYBRID",
                },
                db_path=test_db,
            )
            with M.CFG_LOCK:
                M.cfg.apply_persisted(DB.load_settings(test_db))
            assert len(DB.load_races(test_db)) == 2
            assert M.cfg.training_modality == "HYBRID"

            # Reject bad extension, empty file, and non-SQLite file
            for fname, payload in (
                ("notes.csv", b"a,b\n1,2\n"),
                ("empty.db", b""),
                ("fake.db", b"not sqlite bytes"),
            ):
                up = UploadFile(file=io.BytesIO(payload), filename=fname)
                try:
                    asyncio.run(M.import_db_backup(up))
                    assert False, f"Expected HTTPException for {fname}"
                except HTTPException as exc:
                    assert exc.status_code == 400
            assert len(DB.load_races(test_db)) == 2

            # Valid import restores exported state, reloads cfg, preserves live secret
            good_up = UploadFile(file=io.BytesIO(exported_bytes), filename="dir\\my-export.db")
            body = asyncio.run(M.import_db_backup(good_up))
            assert body["status"] == "RESTORED"
            assert body["restored_from"] == "my-export.db"
            assert body["safety_backup"] and body["safety_backup"].startswith("pre-restore-")
            assert body["counts"]["races"] == 1

            races_after = DB.load_races(test_db)
            assert len(races_after) == 1 and races_after[0].name == "Direct Baseline Race"
            assert M.cfg.training_modality == "RUN_ONLY"
            assert M.cfg.auto_sync_hour == 6
            assert M.cfg.intervals_api_key == "DIRECT_SECRET_KEY"
            assert DB.load_settings(test_db).get("intervals_api_key") == "DIRECT_SECRET_KEY"
        finally:
            DB.DB_PATH = orig_db_path


def test_frontend_db_import_ui_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")
    with open(os.path.join(fe, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(fe, "js", "system.js"), "r", encoding="utf-8") as f:
        system_js = f.read()
    with open(os.path.join(fe, "app.js"), "r", encoding="utf-8") as f:
        app_js = f.read()

    assert 'id="dbImportFile"' in html
    assert 'accept=".db,.sqlite,.sqlite3"' in html
    assert 'onclick="importDbBackup()"' in html
    assert "/api/system/import-backup" in system_js
    assert "export async function importDbBackup()" in system_js

    m_win = re.search(r"Object\.assign\(window,\s*\{(.*?)\}\);", app_js, re.S)
    assert m_win is not None
    bound_names = set(re.findall(r"\b([a-zA-Z0-9_]+)\b", m_win.group(1)))
    assert "importDbBackup" in bound_names


def test_restore_rejects_triggers_views_invalid_json_drops_extra_tables_and_scrubs_secrets():
    import sqlite3
    from backend import database as DB
    with tempfile.TemporaryDirectory() as td:
        live_db = os.path.join(td, "live.db")
        backup_dir = os.path.join(td, "backups")
        DB.init_db(live_db)

        # 1. Trigger in uploaded DB is rejected
        trig_db = os.path.join(td, "trig.db")
        DB.init_db(trig_db)
        c = sqlite3.connect(trig_db)
        c.execute("CREATE TRIGGER evil_trig AFTER INSERT ON settings BEGIN SELECT 1; END;")
        c.commit()
        c.close()
        try:
            DB.restore_sqlite_from_path(trig_db, backup_dir=backup_dir, db_path=live_db)
            raise AssertionError("Expected ValueError for trigger in backup")
        except ValueError as exc:
            assert "trigger" in str(exc).lower()

        # 2. View in uploaded DB is rejected
        view_db = os.path.join(td, "view.db")
        DB.init_db(view_db)
        c = sqlite3.connect(view_db)
        c.execute("CREATE VIEW evil_view AS SELECT * FROM settings;")
        c.commit()
        c.close()
        try:
            DB.restore_sqlite_from_path(view_db, backup_dir=backup_dir, db_path=live_db)
            raise AssertionError("Expected ValueError for view in backup")
        except ValueError as exc:
            assert "view" in str(exc).lower()

        # 3. Corrupted JSON payload is rejected before swapping
        bad_json_db = os.path.join(td, "badjson.db")
        DB.init_db(bad_json_db)
        c = sqlite3.connect(bad_json_db)
        c.execute("INSERT INTO activities (activity_id, activity_date, payload) VALUES ('a1', '2026-01-01', '{bad')")
        c.commit()
        c.close()
        try:
            DB.restore_sqlite_from_path(bad_json_db, backup_dir=backup_dir, db_path=live_db)
            raise AssertionError("Expected ValueError for invalid JSON payload")
        except ValueError as exc:
            assert "json" in str(exc).lower()

        # 4. Rogue secrets in uploaded DB are scrubbed even when live DB has NO secrets, and extra tables are dropped
        rogue_db = os.path.join(td, "rogue.db")
        DB.init_db(rogue_db)
        DB.save_settings({
            "intervals_api_key": "ROGUE_KEY",
            "notification_webhook_url": "http://169.254.169.254/steal",
        }, db_path=rogue_db)
        c = sqlite3.connect(rogue_db)
        c.execute("CREATE TABLE rogue_extra (id INTEGER PRIMARY KEY, x TEXT);")
        c.commit()
        c.close()
        DB.restore_sqlite_from_path(rogue_db, backup_dir=backup_dir, db_path=live_db)
        restored = DB.load_settings(live_db)
        assert "intervals_api_key" not in restored
        assert "notification_webhook_url" not in restored
        c = sqlite3.connect(live_db)
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        c.close()
        assert "rogue_extra" not in tables


def test_f6_restore_rejects_malformed_optional_allowlisted_tables(tmp_path):
    """M-09: restore_sqlite_from_path validates schemas for all allowlisted tables and activity_streams JSON."""
    import sqlite3
    import backend.database as DB

    live_db = str(tmp_path / "live.db")
    bdir = str(tmp_path / "backups")
    os.makedirs(bdir, exist_ok=True)
    DB.init_db(live_db)

    # 1. Crafted races(bogus INT) rejected before swap
    bad_races = str(tmp_path / "bad_races.db")
    DB.init_db(bad_races)
    c = sqlite3.connect(bad_races)
    c.execute("DROP TABLE races;")
    c.execute("CREATE TABLE races (bogus INT);")
    c.commit()
    c.close()
    try:
        DB.restore_sqlite_from_path(bad_races, backup_dir=bdir, db_path=live_db)
        assert False, "Expected ValueError for malformed races table"
    except ValueError as exc:
        assert "races" in str(exc).lower()

    # 2. Malformed JSON in activity_streams rejected before swap
    bad_stream = str(tmp_path / "bad_stream.db")
    DB.init_db(bad_stream)
    c = sqlite3.connect(bad_stream)
    c.execute(
        "INSERT INTO activity_streams (activity_id, activity_date, status, sample_step_sec, payload, fetched_date, retry_count) "
        "VALUES ('a1', '2026-12-01', 'OK', 1, '{bad-json', '2026-12-01', 0);"
    )
    c.commit()
    c.close()
    try:
        DB.restore_sqlite_from_path(bad_stream, backup_dir=bdir, db_path=live_db)
        assert False, "Expected ValueError for invalid JSON in activity_streams"
    except ValueError as exc:
        assert "json" in str(exc).lower()
