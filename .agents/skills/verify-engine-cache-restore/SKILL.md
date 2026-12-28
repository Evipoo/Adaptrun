---
name: verify-engine-cache-restore
description: >-
  Formally verify AdaptRun's concurrent engine-state cache, SQLite backup/restore,
  and Intervals.icu sync protocol with TLA+ (TLC) when editing backend/engine_service.py,
  backend/database.py (versioning, upserts, restore), backend/main.py (restore/sync/bundle
  endpoints), or backend/scheduler.py (_SYNC_PUSH_LOCK sync paths).
---

# Formal Verification: Engine Cache, DB Restore & Sync Concurrency

This skill checks every interleaving between concurrent API reads (`_build_today_adaptation_bundle` / `_get_engine_state` -> `_get_engine_entry`), SQLite database restores (`restore_rolling_backup` / `_import_db_backup_blocking`), and Intervals.icu syncs (`sync_from_intervals` / scheduled syncs) using the TLA+ model in [EngineCacheRestore.tla](../../../formal/EngineCacheRestore.tla).

## 1. Check whether your change touches covered code

**Sync commit:** `a9485d2` (last commit confirmed to match the TLA+ model)

| File | Covered functions & globals |
| --- | --- |
| `backend/engine_service.py` | `snapshot_config_and_version`, `make_cache_key`, `_get_or_create_key_lock`, `_compute_engine_entry`, `_get_engine_entry`, `_STATE_CACHE`, `_STATE_CACHE_LOCK`, `_KEY_LOCKS` |
| `backend/database.py` | `get_engine_version`, `_bump_db_version`, `save_activities`, `save_wellness`, `save_activities_and_wellness`, `restore_sqlite_from_path`, `_ENGINE_VERSION`, `_DB_VERSION_LOCK` |
| `backend/main.py` | `_build_today_adaptation_bundle`, `_get_engine_state`, `_apply_restored_settings_locked`, `restore_rolling_backup`, `_import_db_backup_blocking`, `_finalize_db_restore_locked`, `sync_from_intervals` |
| `backend/scheduler.py` | `_SYNC_PUSH_LOCK` serialization and `save_activities_and_wellness` calls in `run_focus_delta_sync` and `_run_morning_sync_and_push_locked` |

Check for drift since the sync commit before trusting a pass:

```bash
git diff a9485d2 -- backend/engine_service.py backend/database.py backend/main.py backend/scheduler.py
```

If any covered function changed lock acquisition order (`_SYNC_PUSH_LOCK -> CFG_LOCK -> _DB_VERSION_LOCK -> SQLite write lock`, with `_KEY_LOCKS` / `_STATE_CACHE_LOCK` disjoint and SQLite read connections closed before acquiring `_DB_VERSION_LOCK`), SQLite transaction boundaries, `_bump_db_version()` placement, or `cfg` reload timing, update `formal/EngineCacheRestore.tla` first so every TLA+ action still corresponds to one indivisible step in the Python code.

## 2. Run the check

Run the pinned TLC (`tla2tools.jar` `v1.7.4`, TLC `2.19`) check from the repository root:

```bash
./formal/check.sh
```

`formal/check.sh` uses `TLA2TOOLS` if set, otherwise `formal/.cache/tla2tools-1.7.4.jar` or `~/.local/share/tla/tla2tools-1.7.4.jar`, and downloads + SHA-256-verifies `v1.7.4` automatically if absent.

Read every TLC result with the pstack **`/statechart`** skill against `formal/EngineCacheRestore.tla` (using `formal/EngineCacheRestore.view.mjs` for plain-English labels). When invariants fail, `/statechart` isolates every broken rule and prints its shortest counterexample path in plain words; when all invariants pass, it draws the state transition chart.

## 3. Properties, harms, and current baseline (`a9485d2`)

| Invariant | Promise (plain English) | User harm if broken | Baseline at `a9485d2` |
| --- | --- | --- | --- |
| `SyncRestoreMutualExclusion` | Sync and DB restore never execute concurrently (`_SYNC_PUSH_LOCK`). | Interleaved sync writes are silently wiped by restore or corrupt restored tables. | **Holds** |
| `NoDeadlock` | Every execution can finish without deadlock. | API requests, restores, or morning sync hang indefinitely. | **Holds** |
| `TypeOK` | Model variables stay within their valid domains. | Spec modeling error. | **Holds** |
| `NoImportedSecretsCommitted` | Live SQLite `settings` never commits an uploaded backup's unscrubbed secrets. | Concurrent readers or backups observe uploaded credentials and miss live keys. | **Holds** |
| `NoTornSnapshot` | A served or cached engine state pairs `activities` and `wellness` from the same DB generation. | Daily plan, readiness, or Intervals.icu watch push mixes old activities with new or restored wellness. | **Holds** |
| `CacheKeyMatchesContent` | An entry cached under pre-bump `engineVer = 0` never stores post-restore or post-sync data. | Readers arriving before a version bump get a cache hit on stale or mismatched data. | **Holds** |
| `NoConfigDbSkew` | A restored database is never evaluated under pre-restore `EngineConfig`. | Concurrent requests compute and cache plans using old Max HR, LTHR, or hour caps against restored history. | **Holds** |

Do **not** weaken any invariant or remove a failing invariant from `formal/EngineCacheRestore.cfg` to make the check pass. Every invariant above must remain green after any change to covered code.

## 4. Distinguish a real bug from a modeling error

When any invariant breaks:

1. Read the shortest counterexample path via `/statechart`.
2. Map each step to its cited line in `backend/engine_service.py`, `backend/database.py`, or `backend/main.py`.
3. Replay the exact step sequence against the real Python code in a small threading script (using `threading.Event` barriers between the cited calls) with `.venv/bin/python`:
   - **If the real Python code reproduces the bad state:** it is a real concurrency bug. Report it with the exact step sequence and fix or escalate before landing.
   - **If the real Python code cannot reach that state** (for example, a lock or single SQLite transaction already prevents the interleaving): the model is stale or too loose. Tighten the TLA+ action to match the real code and re-run.

## 5. Update the verification after an intended code change

1. Edit `formal/EngineCacheRestore.tla` (and `formal/EngineCacheRestore.view.mjs` if phases or outcomes changed) so each action matches one indivisible step in the updated code.
2. Re-run `./formal/check.sh` and inspect all invariants with `/statechart`.
3. Update the **Baseline** column in Section 3 if a new invariant was added.
4. Update the **Sync commit** in Section 1 (and the header comment in `formal/EngineCacheRestore.tla`) **only after** confirming the model matches the new commit.

## 6. Scope and limitations

- **Bounds:** 1 concurrent reader (with retry on version change), 1 restore, and 1 sync (restore and sync each run at most once per trace; 84 reachable states at `a9485d2`). Models 2 of the 7 `BEGIN DEFERRED` SQLite table reads in `_compute_engine_entry` (`activities` and `wellness`).
- **Not covered:**
  - Two simultaneous readers racing on the same cache key (`_KEY_LOCKS` single-flight coalescing under eviction).
  - Write storms exceeding `MAX_SNAPSHOT_RETRIES = 4` consecutive version changes during one reader request (in code, `_get_engine_entry` returns the latest uncached snapshot rather than looping indefinitely).
  - Callers passing an explicit pre-snapshotted `cfg_snap` instead of `cfg_source=cfg`.
  - `invalidate_state_cache()` (omitted because it is test-only and has no production callers).
  - `POST /api/system/settings` racing with `restore_sqlite_from_path`'s `preserved_secrets` read.
  - SQLite crash recovery, power loss, disk full errors, and physiological or daily-plan math (covered by `pytest` and `backend/plan_checks.py`).
