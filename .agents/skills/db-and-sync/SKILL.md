---
name: db-and-sync
description: >-
  Use when modifying SQLite schema, migrations, persistence helpers, Intervals.icu
  sync, Garmin CSV import, or scheduled background sync (database.py,
  intervals_client.py, scheduler.py, or sync endpoints in main.py).
---

# Database & Sync Change Workflow

## 1. Schema & migration rules

- Every schema change in `backend/database.py` must be **idempotent** and registered in the ordered `PRAGMA user_version` migration path (currently `user_version = 2`) so existing `adaptrun.db` databases upgrade cleanly on startup:
  - Use `CREATE TABLE IF NOT EXISTS` for new tables (all 10 tables incl. `daily_plans` live in `init_db()`).
  - Guard `ALTER TABLE ... ADD COLUMN` by checking `PRAGMA table_info(<table>)` first.
  - Use `BEGIN IMMEDIATE` for read-modify-write upserts so concurrent sync/API writes cannot lose updates.
- Never require deleting or manually migrating an existing `adaptrun.db`.

## 2. Dynamic `DB_PATH` resolution

- Resolve `DB_PATH` at call time (do not bind `DB_PATH` as a default argument value or module-import snapshot).
- Tests monkeypatch `DB_PATH` to isolate temporary SQLite databases; binding it early leaks state into `adaptrun.db` and breaks test isolation.

## 3. Sync & import safety

- Preserve ambient weather / historical stream data when re-syncing activities unless explicitly refreshing them (see `tests/test_ambient_weather_preservation.py`).
- Handle missing/partial telemetry fields gracefully without breaking Garmin CSV import or Intervals.icu sync.

## 4. Verify

Run the database and sync tests first, then the full non-browser suite:

```bash
pytest tests/test_sync_database_scheduler.py tests/test_db_import.py tests/test_api_integration.py -q --tb=short
pytest -q -m "not browser" --tb=short
```
