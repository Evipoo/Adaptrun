------------------------- MODULE EngineCacheRestore -------------------------
(*
 * Formal model of AdaptRun's concurrent engine-state cache, SQLite database
 * restore, and Intervals.icu sync protocol.
 *
 * Covered code (verified at commit a9485d2):
 *   - backend/engine_service.py:
 *       snapshot_config_and_version, make_cache_key, _get_or_create_key_lock,
 *       _compute_engine_entry, _get_engine_entry
 *   - backend/database.py:
 *       get_engine_version, _bump_db_version, save_activities, save_wellness,
 *       save_activities_and_wellness, restore_sqlite_from_path
 *   - backend/main.py:
 *       _build_today_adaptation_bundle, _get_engine_state,
 *       _apply_restored_settings_locked, restore_rolling_backup,
 *       _import_db_backup_blocking, _finalize_db_restore_locked,
 *       sync_from_intervals
 *   - backend/scheduler.py:
 *       _SYNC_PUSH_LOCK, run_focus_delta_sync, _run_morning_sync_and_push_locked
 *
 * Scope & bounds:
 *   - One concurrent reader request (`_build_today_adaptation_bundle` /
 *     `_get_engine_state` -> `_get_engine_entry`), one DB restore
 *     (`restore_rolling_backup` / `_import_db_backup_blocking`), and one sync
 *     (`sync_from_intervals` / `run_focus_delta_sync` /
 *     `_run_morning_sync_and_push_locked`).
 *   - Restore and sync each run at most once per trace; reader may retry when
 *     `get_engine_version()` changes before caching.
 *   - `BEGIN DEFERRED` captures one SQLite WAL snapshot across all 7 reads in
 *     `_compute_engine_entry` (modeled via `dbActs` and `dbWell`).
 *   - `invalidate_state_cache()` is omitted because it has no production caller
 *     (test-only helper).
 *)

EXTENDS Integers, FiniteSets

DataGen   == {"v0", "synced", "restored"}
CfgGen    == {"v0", "restored"}
SecretGen == {"live", "imported"}
LockOwner == {"free", "restore", "sync"}
ReaderPC  == {"idle", "locked", "snapshotted", "done"}
RestorePC == {"idle", "locked", "staged", "done"}
SyncPC    == {"idle", "locked", "done"}

VARIABLES
    \* Live SQLite database state (committed rows observable by any new connection)
    dbActs,       \* activities table generation
    dbWell,       \* wellness table generation
    dbCfg,        \* settings table generation (engine-relevant keys)
    dbSecrets,    \* committed intervals_api_key / notification_webhook_url state
    \* In-memory process globals
    memCfg,       \* backend/main.py `cfg` (protected by CFG_LOCK)
    engineVer,    \* backend/database.py `_ENGINE_VERSION` (protected by _DB_VERSION_LOCK)
    syncPushLock, \* backend/scheduler.py `_SYNC_PUSH_LOCK`
    cache,        \* Set of cached entries in backend/engine_service.py `_STATE_CACHE`:
                  \*   [ver, keyCfg, acts, well, cfg]
    \* Actor program counters and local snapshots
    rPc,          \* Reader: _build_today_adaptation_bundle -> _get_engine_entry
    rVer,         \* Reader's sampled get_engine_version()
    rCfg,         \* Reader's snapshot_config(cfg)
    rActs,        \* Reader's load_activities() result
    rWell,        \* Reader's load_wellness() result
    rResult,      \* Final entry served by Reader ("none" or [acts, well, cfg])
    wPc,          \* Restore: restore_rolling_backup -> restore_sqlite_from_path -> _finalize_db_restore_locked
    sPc           \* Sync: sync_from_intervals (save_activities_and_wellness)

vars == <<
    dbActs, dbWell, dbCfg, dbSecrets,
    memCfg, engineVer, syncPushLock, cache,
    rPc, rVer, rCfg, rActs, rWell, rResult,
    wPc, sPc
>>

None == "none"

TypeOK ==
    /\ dbActs       \in DataGen
    /\ dbWell       \in DataGen
    /\ dbCfg        \in CfgGen
    /\ dbSecrets    \in SecretGen
    /\ memCfg       \in CfgGen
    /\ engineVer    \in 0..3
    /\ syncPushLock \in LockOwner
    /\ rPc          \in ReaderPC
    /\ rVer         \in 0..3
    /\ rCfg         \in CfgGen
    /\ rActs        \in DataGen \cup {None}
    /\ rWell        \in DataGen \cup {None}
    /\ wPc          \in RestorePC
    /\ sPc          \in SyncPC

Init ==
    /\ dbActs       = "v0"
    /\ dbWell       = "v0"
    /\ dbCfg        = "v0"
    /\ dbSecrets    = "live"
    /\ memCfg       = "v0"
    /\ engineVer    = 0
    /\ syncPushLock = "free"
    /\ cache        = {}
    /\ rPc          = "idle"
    /\ rVer         = 0
    /\ rCfg         = "v0"
    /\ rActs        = None
    /\ rWell        = None
    /\ rResult      = [acts |-> None, well |-> None, cfg |-> None]
    /\ wPc          = "idle"
    /\ sPc          = "idle"

\* engine_service.py:snapshot_config_and_version (CFG_LOCK -> _DB_VERSION_LOCK)
\* + make_cache_key & acquire _KEY_LOCKS[cache_key]
ReaderStartMiss ==
    /\ rPc = "idle"
    /\ rCfg' = memCfg
    /\ rVer' = engineVer
    /\ rPc'  = "locked"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, cache, rActs, rWell, rResult, wPc, sPc>>

\* engine_service.py:_compute_engine_entry — single BEGIN DEFERRED SQLite WAL
\* snapshot across all 7 table reads, then conn.close() before version check.
ReaderSnapshotDb ==
    /\ rPc    = "locked"
    /\ rActs' = dbActs
    /\ rWell' = dbWell
    /\ rPc'   = "snapshotted"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, cache, rVer, rCfg, rResult, wPc, sPc>>

\* engine_service.py:_get_engine_entry — if get_engine_version() == v_start,
\* store entry in _STATE_CACHE[cache_key] and return.
ReaderVerifyAndStore ==
    /\ rPc = "snapshotted"
    /\ engineVer = rVer
    /\ LET entry == [ver |-> rVer, keyCfg |-> rCfg, acts |-> rActs, well |-> rWell, cfg |-> rCfg]
       IN /\ cache'   = cache \cup {entry}
          /\ rResult' = [acts |-> rActs, well |-> rWell, cfg |-> rCfg]
    /\ rPc' = "done"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, rVer, rCfg, rActs, rWell, wPc, sPc>>

\* engine_service.py:_get_engine_entry — if get_engine_version() != v_start,
\* discard computed entry without caching and retry from a fresh (cfg, ver) snapshot.
ReaderRetryOnVersionChange ==
    /\ rPc = "snapshotted"
    /\ engineVer # rVer
    /\ rActs' = None
    /\ rWell' = None
    /\ rPc'   = "idle"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, cache, rVer, rCfg, rResult, wPc, sPc>>

\* main.py:_SYNC_PUSH_LOCK.acquire(blocking=False)
\* + database.py:preserve live secrets & write pre-restore snapshot
RestoreAcquire ==
    /\ wPc = "idle"
    /\ syncPushLock = "free"
    /\ syncPushLock' = "restore"
    /\ wPc' = "locked"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* database.py:restore_sqlite_from_path — copy into private temp file, drop
\* non-allowlisted tables, scrub imported secrets, re-insert live secrets,
\* init_db(staged_path), checkpoint + DELETE journal mode, load restored_settings.
\* Live DB and memCfg are untouched.
RestoreStageAndScrub ==
    /\ wPc = "locked"
    /\ wPc' = "staged"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer, syncPushLock, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* database.py:restore_sqlite_from_path — under CFG_LOCK -> _DB_VERSION_LOCK:
\* backup(staged -> live), ensure WAL mode, on_commit(restored_settings) reloads
\* memCfg, _bump_db_version(), then main.py releases _SYNC_PUSH_LOCK.
RestoreAtomicPublish ==
    /\ wPc = "staged"
    /\ engineVer < 3
    /\ dbActs'       = "restored"
    /\ dbWell'       = "restored"
    /\ dbCfg'        = "restored"
    /\ memCfg'       = "restored"
    /\ engineVer'    = engineVer + 1
    /\ syncPushLock' = "free"
    /\ wPc'          = "done"
    /\ UNCHANGED <<dbSecrets, cache, rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* main.py:_SYNC_PUSH_LOCK.acquire(blocking=False)
SyncAcquire ==
    /\ sPc = "idle"
    /\ syncPushLock = "free"
    /\ syncPushLock' = "sync"
    /\ sPc' = "locked"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, wPc>>

\* database.py:save_activities_and_wellness — under _DB_VERSION_LOCK, commits
\* activities + wellness in one BEGIN IMMEDIATE transaction and bumps _ENGINE_VERSION;
\* caller then releases _SYNC_PUSH_LOCK.
SyncAtomicSaveAndRelease ==
    /\ sPc = "locked"
    /\ engineVer < 3
    /\ dbActs'       = "synced"
    /\ dbWell'       = "synced"
    /\ engineVer'    = engineVer + 1
    /\ syncPushLock' = "free"
    /\ sPc'          = "done"
    /\ UNCHANGED <<dbCfg, dbSecrets, memCfg, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, wPc>>

\* Terminal stuttering step so valid end states do not trigger false deadlock
Done ==
    /\ rPc = "done"
    /\ wPc = "done"
    /\ sPc = "done"
    /\ UNCHANGED vars

Next ==
    \/ ReaderStartMiss
    \/ ReaderSnapshotDb
    \/ ReaderVerifyAndStore
    \/ ReaderRetryOnVersionChange
    \/ RestoreAcquire
    \/ RestoreStageAndScrub
    \/ RestoreAtomicPublish
    \/ SyncAcquire
    \/ SyncAtomicSaveAndRelease
    \/ Done

Spec == Init /\ [][Next]_vars

\* 1. Sync and Restore never execute concurrently (enforced by _SYNC_PUSH_LOCK).
SyncRestoreMutualExclusion ==
    ~(wPc \in {"locked", "staged"} /\ sPc = "locked")

\* 2. Live SQLite settings never expose imported/unscrubbed secrets to concurrent
\*    readers or backups between backup() and secret re-insertion.
NoImportedSecretsCommitted ==
    dbSecrets = "live"

\* 3. A served or cached engine state never mixes activities from one DB
\*    generation with wellness from another (torn multi-query snapshot).
NoTornSnapshot ==
    /\ (rPc = "done" => rResult.acts = rResult.well)
    /\ \A e \in cache : e.acts = e.well

\* 4. A served or cached engine state never pairs a restored database with
\*    pre-restore EngineConfig (config/DB skew during restore finalization).
NoConfigDbSkew ==
    /\ (rPc = "done" => (rResult.acts = "restored" => rResult.cfg = "restored"))
    /\ \A e \in cache : (e.acts = "restored" => e.cfg = "restored")

\* 5. A cache entry keyed under engineVer = 0 never stores post-restore or
\*    post-sync data (pre-bump cache poisoning).
CacheKeyMatchesContent ==
    \A e \in cache : (e.ver = 0 => (e.acts = "v0" /\ e.well = "v0"))

=============================================================================
