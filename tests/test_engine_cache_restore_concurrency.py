"""Deterministic concurrency regression tests for the four EngineCacheRestore.tla invariants.

Each test replays an exact TLC counterexample against the live backend modules:
  1. NoImportedSecretsCommitted: live SQLite settings never expose uploaded secrets during restore.
  2. NoTornSnapshot: engine reads never mix pre-write activities with post-write wellness.
  3. CacheKeyMatchesContent: _STATE_CACHE never stores post-write data under a pre-bump key.
  4. NoConfigDbSkew: concurrent readers never evaluate a restored DB under stale pre-restore cfg.
"""

from __future__ import annotations

import threading
from datetime import date

import backend.database as db
import backend.engine_service as es
import backend.main as main_mod
from backend.config import CFG_LOCK, EngineConfig
from backend.models import ActivityIn, WellnessDay


def _make_run(act_id: str, day: date, dist_km: float) -> ActivityIn:
    return ActivityIn(
        activity_id=act_id,
        activity_date=day,
        name=f"Run {act_id}",
        sport_type="Run",
        duration_min=dist_km * 5.0,
        distance_km=dist_km,
        avg_hr=145,
        max_hr=165,
    )


def _make_well(day: date, hrv: float) -> WellnessDay:
    return WellnessDay(day=day, hrv_rmssd=hrv, resting_hr=50, sleep_hours=7.5, state_tag="NORMAL")


def _seed_db(path: str, act_id: str, hrv: float, max_hr: int, secret: str) -> None:
    db.init_db(path)
    today = date(2026, 6, 1)
    db.save_activities([_make_run(act_id, today, 10.0)], db_path=path)
    db.save_wellness([_make_well(today, hrv)], db_path=path)
    db.save_settings({"max_hr_default": max_hr, "intervals_api_key": secret}, db_path=path)


def test_restore_never_commits_imported_secrets_to_live_db(tmp_path, monkeypatch):
    """Invariant: NoImportedSecretsCommitted.

    Checks the live DB at the exact step where preserved secrets are serialized during
    restore_sqlite_from_path. The live DB must still hold LIVE_API_KEY, never the
    uploaded backup's secret or a deleted key.
    """
    live_db = str(tmp_path / "live.db")
    backup_db = str(tmp_path / "uploaded.db")
    bdir = str(tmp_path / "backups")
    _seed_db(live_db, "live_act", 60.0, 190, "LIVE_API_KEY")
    _seed_db(backup_db, "restored_act", 45.0, 175, "UPLOADED_ATTACKER_KEY")

    observed_mid_restore = []
    real_dumps = db.json.dumps

    def spy_dumps(obj, *args, **kwargs):
        if obj == "LIVE_API_KEY":
            observed_mid_restore.append(db.load_settings(live_db).get("intervals_api_key"))
        return real_dumps(obj, *args, **kwargs)

    monkeypatch.setattr(db.json, "dumps", spy_dumps)
    db.restore_sqlite_from_path(backup_db, backup_dir=bdir, db_path=live_db)

    assert observed_mid_restore, "Expected secret preservation path to execute"
    assert all(k == "LIVE_API_KEY" for k in observed_mid_restore), (
        f"Live DB exposed non-live secrets mid-restore: {observed_mid_restore!r}"
    )
    assert db.load_settings(live_db).get("intervals_api_key") == "LIVE_API_KEY"


def test_concurrent_sync_and_read_never_returns_torn_snapshot(tmp_path, monkeypatch):
    """Invariant: NoTornSnapshot.

    A reader pausing between load_activities and load_wellness while an Intervals.icu
    sync writes new activities and wellness must never return pre-sync activities paired
    with post-sync wellness.
    """
    live_db = str(tmp_path / "live.db")
    today = date(2026, 6, 1)
    _seed_db(live_db, "act_v0", 60.0, 190, "LIVE_KEY")
    es.invalidate_state_cache()
    cfg_snap = EngineConfig(max_hr_default=190)

    entered_wellness = threading.Event()
    writer_finished = threading.Event()
    real_load_well = es.load_wellness
    fired = {"once": False}

    def barrier_load_well(*args, **kwargs):
        if not fired["once"]:
            fired["once"] = True
            entered_wellness.set()
            writer_finished.wait(timeout=5.0)
        return real_load_well(*args, **kwargs)

    monkeypatch.setattr(es, "load_wellness", barrier_load_well)

    result_box = {}

    def reader():
        result_box["state"] = es.get_engine_state(cfg_snap, today=today, db_path=live_db)

    t = threading.Thread(target=reader)
    t.start()
    assert entered_wellness.wait(timeout=5.0)

    new_acts = [_make_run("act_synced", today, 15.0)]
    new_well = [_make_well(today, 77.0)]
    if hasattr(db, "save_activities_and_wellness"):
        db.save_activities_and_wellness(new_acts, new_well, db_path=live_db)
    else:
        db.save_activities(new_acts, db_path=live_db)
        db.save_wellness(new_well, db_path=live_db)

    writer_finished.set()
    t.join(timeout=5.0)

    sanitized, wellness, _, _, _ = result_box["state"]
    act_ids = {a.activity_id for a in sanitized}
    hrv = wellness[0].hrv_rmssd

    is_pre = (act_ids == {"act_v0"} and hrv == 60.0)
    is_post = ("act_synced" in act_ids and hrv == 77.0)
    assert is_pre or is_post, f"Observed torn snapshot: act_ids={act_ids}, hrv={hrv}"


def test_cache_never_stores_post_write_data_under_stale_engine_version(tmp_path, monkeypatch):
    """Invariant: CacheKeyMatchesContent.

    If a writer commits while a reader is computing an entry for an older engine_version,
    the reader must not populate _STATE_CACHE under that stale version key.
    """
    live_db = str(tmp_path / "live.db")
    today = date(2026, 6, 1)
    _seed_db(live_db, "act_v0", 60.0, 190, "LIVE_KEY")
    es.invalidate_state_cache()
    cfg_snap = EngineConfig(max_hr_default=190)

    ver_before = db.get_engine_version()
    key_before = es.make_cache_key(cfg_snap, today, live_db)

    entered_compute = threading.Event()
    writer_finished = threading.Event()
    real_load_acts = es.load_activities
    fired = {"once": False}

    def barrier_load_acts(*args, **kwargs):
        if not fired["once"]:
            fired["once"] = True
            entered_compute.set()
            writer_finished.wait(timeout=5.0)
        return real_load_acts(*args, **kwargs)

    monkeypatch.setattr(es, "load_activities", barrier_load_acts)

    def reader():
        es.get_engine_state(cfg_snap, today=today, db_path=live_db)

    t = threading.Thread(target=reader)
    t.start()
    assert entered_compute.wait(timeout=5.0)

    db.save_activities([_make_run("act_new", today, 12.0)], db_path=live_db)
    db.save_wellness([_make_well(today, 82.0)], db_path=live_db)
    assert db.get_engine_version() > ver_before

    writer_finished.set()
    t.join(timeout=5.0)

    with es._STATE_CACHE_LOCK:
        stale_cached = es._STATE_CACHE.get(key_before)

    if stale_cached is not None:
        cached_ids = {a.activity_id for a in stale_cached["sanitized"]}
        cached_hrv = stale_cached["wellness"][0].hrv_rmssd
        assert cached_ids == {"act_v0"} and cached_hrv == 60.0, (
            f"Stale cache key v{ver_before} was poisoned with post-write data: "
            f"acts={cached_ids}, hrv={cached_hrv}"
        )


def test_restore_never_exposes_restored_db_with_pre_restore_config(tmp_path, monkeypatch):
    """Invariant: NoConfigDbSkew (gap between DB swap and _finalize_db_restore_locked)."""
    live_db = str(tmp_path / "live.db")
    bdir = tmp_path / "backups"
    bdir.mkdir()
    backup_name = "adaptrun-weekly-20260601.db"
    backup_db = str(bdir / backup_name)

    _seed_db(live_db, "act_v0", 60.0, 190, "LIVE_KEY")
    _seed_db(backup_db, "act_restored", 42.0, 175, "BACKUP_KEY")

    old_db_path = db.DB_PATH
    with CFG_LOCK:
        old_max_hr = main_mod.cfg.max_hr_default
        main_mod.cfg.max_hr_default = 190
    es.invalidate_state_cache()

    restore_swapped = threading.Event()
    reader_done = threading.Event()
    observed = {}

    real_finalize = main_mod._finalize_db_restore_locked

    def hooked_finalize(res, log_verb="Restored"):
        restore_swapped.set()
        reader_done.wait(timeout=5.0)
        return real_finalize(res, log_verb=log_verb)

    monkeypatch.setattr(main_mod, "_finalize_db_restore_locked", hooked_finalize)

    try:
        db.DB_PATH = live_db

        def do_restore():
            main_mod.restore_rolling_backup(main_mod.RestoreBackupRequest(filename=backup_name))

        t = threading.Thread(target=do_restore)
        t.start()
        assert restore_swapped.wait(timeout=5.0)

        sanitized, _, _, _, _ = main_mod._get_engine_state()
        with CFG_LOCK:
            cfg_max_hr = main_mod.cfg.max_hr_default
        observed["sanitized_ids"] = [a.activity_id for a in sanitized]
        observed["cfg_max_hr"] = cfg_max_hr

        reader_done.set()
        t.join(timeout=5.0)
    finally:
        db.DB_PATH = old_db_path
        with CFG_LOCK:
            main_mod.cfg.max_hr_default = old_max_hr
        es.invalidate_state_cache()

    if observed["sanitized_ids"] == ["act_restored"]:
        assert observed["cfg_max_hr"] == 175, (
            f"Config/DB skew: served restored DB {observed['sanitized_ids']} "
            f"while in-memory cfg still had pre-restore max_hr_default={observed['cfg_max_hr']}"
        )


def test_inflight_reader_retries_instead_of_pairing_old_cfg_with_restored_db(tmp_path, monkeypatch):
    """Invariant: NoConfigDbSkew (reader snapshotted old cfg before restore swapped DB + cfg)."""
    live_db = str(tmp_path / "live.db")
    bdir = tmp_path / "backups"
    bdir.mkdir()
    backup_name = "adaptrun-weekly-20260602.db"
    backup_db = str(bdir / backup_name)

    _seed_db(live_db, "act_v0", 60.0, 190, "LIVE_KEY")
    _seed_db(backup_db, "act_restored", 42.0, 175, "BACKUP_KEY")

    old_db_path = db.DB_PATH
    with CFG_LOCK:
        old_max_hr = main_mod.cfg.max_hr_default
        main_mod.cfg.max_hr_default = 190
    es.invalidate_state_cache()

    reader_entered_db = threading.Event()
    restore_completed = threading.Event()
    real_load_acts = es.load_activities
    fired = {"once": False}

    def barrier_load_acts(*args, **kwargs):
        if not fired["once"]:
            fired["once"] = True
            reader_entered_db.set()
            restore_completed.wait(timeout=5.0)
        return real_load_acts(*args, **kwargs)

    monkeypatch.setattr(es, "load_activities", barrier_load_acts)
    result_box = {}

    try:
        db.DB_PATH = live_db

        def reader():
            result_box["state"] = main_mod._get_engine_state()

        t = threading.Thread(target=reader)
        t.start()
        assert reader_entered_db.wait(timeout=5.0)

        main_mod.restore_rolling_backup(main_mod.RestoreBackupRequest(filename=backup_name))
        restore_completed.set()
        t.join(timeout=5.0)
    finally:
        db.DB_PATH = old_db_path
        with CFG_LOCK:
            main_mod.cfg.max_hr_default = old_max_hr
        es.invalidate_state_cache()

    sanitized, _, _, zones, _ = result_box["state"]
    act_ids = [a.activity_id for a in sanitized]
    if act_ids == ["act_restored"]:
        assert zones.get("max_hr_used") == 175, (
            f"In-flight reader evaluated restored DB {act_ids} under pre-restore "
            f"max_hr_used={zones.get('max_hr_used')} instead of retrying with restored max_hr_used=175"
        )
