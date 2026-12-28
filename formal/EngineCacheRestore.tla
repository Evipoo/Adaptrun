------------------------- MODULE EngineCacheRestore -------------------------
(*
 * Formal model of AdaptRun's concurrent engine-state cache, SQLite database
 * restore, and Intervals.icu sync protocol.
 *
 * Covered code (verified at commit 6f48670):
 *   - backend/engine_service.py:
 *       make_cache_key, _get_or_create_key_lock, _compute_engine_entry,
 *       _get_engine_entry
 *   - backend/database.py:
 *       get_engine_version, _bump_db_version, save_activities, save_wellness,
 *       restore_sqlite_from_path
 *   - backend/main.py:
 *       _build_today_adaptation_bundle, restore_rolling_backup,
 *       _import_db_backup_blocking, _finalize_db_restore_locked,
 *       sync_from_intervals
 *
 * Scope & bounds:
 *   - One concurrent reader request (`_build_today_adaptation_bundle` ->
 *     `_get_engine_entry`), one DB restore (`restore_rolling_backup` /
 *     `_import_db_backup_blocking`), and one sync (`sync_from_intervals` /
 *     `run_focus_delta_sync` / `run_morning_sync_and_push`).
 *   - Each actor runs at most once per trace so the full reachable state space
 *     stays small and every interleaving is checked exhaustively.
 *   - Only `activities` and `wellness` reads are modeled out of the 7 sequential
 *     SQLite reads in `_compute_engine_entry`; any torn-read interleaving across
 *     2 reads also occurs across 7.
 *   - `invalidate_state_cache()` is omitted because it has no production caller
 *     (test-only helper).
 *)

EXTENDS Integers, FiniteSets

DataGen   == {"v0", "synced", "restored"}
CfgGen    == {"v0", "restored"}
SecretGen == {"live", "imported"}
LockOwner == {"free", "restore", "sync"}
ReaderPC  == {"idle", "locked", "read_acts", "computed", "done"}
RestorePC == {"idle", "locked", "copied", "scrubbed", "bumped", "done"}
SyncPC    == {"idle", "locked", "saved_acts", "done"}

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
    sPc           \* Sync: sync_from_intervals (save_activities + save_wellness)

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

\* ============================================================================
\* Reader actions: backend/main.py:_build_today_adaptation_bundle
\*                 -> backend/engine_service.py:_get_engine_entry
\* ============================================================================

\* main.py:558 snapshot_config(cfg) + engine_service.py:140-155 make_cache_key & key_lock
\* (On a single-reader model the initial cache is empty, so this always misses and
\* acquires _KEY_LOCKS[cache_key].)
ReaderStartMiss ==
    /\ rPc = "idle"
    /\ rCfg' = memCfg
    /\ rVer' = engineVer
    /\ rPc'  = "locked"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, cache, rActs, rWell, rResult, wPc, sPc>>

\* engine_service.py:69 load_activities(db_path) — own SQLite connection/transaction
ReaderReadActivities ==
    /\ rPc   = "locked"
    /\ rActs' = dbActs
    /\ rPc'  = "read_acts"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, cache, rVer, rCfg, rWell, rResult, wPc, sPc>>

\* engine_service.py:70 load_wellness(db_path) — separate SQLite connection/transaction
ReaderReadWellness ==
    /\ rPc   = "read_acts"
    /\ rWell' = dbWell
    /\ rPc'  = "computed"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, cache, rVer, rCfg, rActs, rResult, wPc, sPc>>

\* engine_service.py:157-169 write _STATE_CACHE[cache_key] = entry and return
ReaderStoreAndReturn ==
    /\ rPc = "computed"
    /\ LET entry == [ver |-> rVer, keyCfg |-> rCfg, acts |-> rActs, well |-> rWell, cfg |-> rCfg]
       IN /\ cache'   = cache \cup {entry}
          /\ rResult' = [acts |-> rActs, well |-> rWell, cfg |-> rCfg]
    /\ rPc' = "done"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer,
                   syncPushLock, rVer, rCfg, rActs, rWell, wPc, sPc>>

\* ============================================================================
\* Restore actions: backend/main.py:restore_rolling_backup / _import_db_backup_blocking
\*                  -> backend/database.py:restore_sqlite_from_path
\*                  -> backend/main.py:_finalize_db_restore_locked
\* ============================================================================

\* main.py:1178 / 1197 _SYNC_PUSH_LOCK.acquire(blocking=False)
\* + database.py:1423-1429 read preserved live secrets & write pre-restore snapshot
RestoreAcquire ==
    /\ wPc = "idle"
    /\ syncPushLock = "free"
    /\ syncPushLock' = "restore"
    /\ wPc' = "locked"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* database.py:1439 src_conn.backup(dst_conn) commits uploaded backup pages to live DB
RestoreCopyPages ==
    /\ wPc = "locked"
    /\ dbActs'    = "restored"
    /\ dbWell'    = "restored"
    /\ dbCfg'     = "restored"
    /\ dbSecrets' = "imported"
    /\ wPc'       = "copied"
    /\ UNCHANGED <<memCfg, engineVer, syncPushLock, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* database.py:1441-1460 drop non-allowlisted tables, delete imported secrets,
\* re-insert preserved live secrets, dst_conn.commit()
RestoreScrubSecrets ==
    /\ wPc = "copied"
    /\ dbSecrets' = "live"
    /\ wPc'       = "scrubbed"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, memCfg, engineVer, syncPushLock, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* database.py:1465-1466 init_db(db_path) + _bump_db_version()
RestoreBumpVersion ==
    /\ wPc = "scrubbed"
    /\ engineVer < 3
    /\ engineVer' = engineVer + 1
    /\ wPc'       = "bumped"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, syncPushLock, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* main.py:1162-1168 _finalize_db_restore_locked reloads cfg under CFG_LOCK
\* + main.py:1193 / 1210 _SYNC_PUSH_LOCK.release()
RestoreReloadCfgAndRelease ==
    /\ wPc = "bumped"
    /\ memCfg'       = dbCfg
    /\ syncPushLock' = "free"
    /\ wPc'          = "done"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, engineVer, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, sPc>>

\* ============================================================================
\* Sync actions: backend/main.py:sync_from_intervals
\*               (and backend/scheduler.py:run_focus_delta_sync / _run_morning_sync_and_push_locked)
\* ============================================================================

\* main.py:1973 _SYNC_PUSH_LOCK.acquire(blocking=False)
SyncAcquire ==
    /\ sPc = "idle"
    /\ syncPushLock = "free"
    /\ syncPushLock' = "sync"
    /\ sPc' = "locked"
    /\ UNCHANGED <<dbActs, dbWell, dbCfg, dbSecrets, memCfg, engineVer, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, wPc>>

\* main.py:2001 -> database.py:373,379 save_activities commits & bumps _ENGINE_VERSION
SyncSaveActivities ==
    /\ sPc = "locked"
    /\ engineVer < 3
    /\ dbActs'    = "synced"
    /\ engineVer' = engineVer + 1
    /\ sPc'       = "saved_acts"
    /\ UNCHANGED <<dbWell, dbCfg, dbSecrets, memCfg, syncPushLock, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, wPc>>

\* main.py:2002 -> database.py:456,462 save_wellness commits, bumps _ENGINE_VERSION,
\* and main.py:2125 releases _SYNC_PUSH_LOCK
SyncSaveWellnessAndRelease ==
    /\ sPc = "saved_acts"
    /\ engineVer < 3
    /\ dbWell'       = "synced"
    /\ engineVer'    = engineVer + 1
    /\ syncPushLock' = "free"
    /\ sPc'          = "done"
    /\ UNCHANGED <<dbActs, dbCfg, dbSecrets, memCfg, cache,
                   rPc, rVer, rCfg, rActs, rWell, rResult, wPc>>

\* Terminal stuttering step so valid end states do not trigger false deadlock
Done ==
    /\ rPc = "done"
    /\ wPc = "done"
    /\ sPc = "done"
    /\ UNCHANGED vars

Next ==
    \/ ReaderStartMiss
    \/ ReaderReadActivities
    \/ ReaderReadWellness
    \/ ReaderStoreAndReturn
    \/ RestoreAcquire
    \/ RestoreCopyPages
    \/ RestoreScrubSecrets
    \/ RestoreBumpVersion
    \/ RestoreReloadCfgAndRelease
    \/ SyncAcquire
    \/ SyncSaveActivities
    \/ SyncSaveWellnessAndRelease
    \/ Done

Spec == Init /\ [][Next]_vars

\* ============================================================================
\* Safety Invariants (promises the code makes)
\* ============================================================================

\* 1. Sync and Restore never execute concurrently (enforced by _SYNC_PUSH_LOCK).
SyncRestoreMutualExclusion ==
    ~(wPc \in {"locked", "copied", "scrubbed", "bumped"} /\ sPc \in {"locked", "saved_acts"})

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
