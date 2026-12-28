import os
import re
import tempfile
from datetime import date, timedelta
from backend.config import EngineConfig
from backend.models import ActivityIn, WellnessDay, BacktestRequest, PrescriptionRecord, RaceGoal
from backend.sanitizer import sanitize_activity, detect_data_gaps
from backend.physiology import (
    compute_daily_metrics, estimate_lthr_and_zones, compute_adaptive_deload_status,
    estimate_threshold_pace_prefit, evaluate_workout_compliance
)
from backend.planner import evaluate_daily_adaptation, build_structured_workout
from backend.periodization import predict_race_times
from backend.backtester import run_backtest
from backend.intervals_client import parse_activities_csv, parse_intervals_activity, _convert_gap_to_sec_km, IntervalsClient, _parse_zone_times
from backend.database import (
    init_db, seed_realistic_dataset, save_activities, load_activities, save_wellness, load_wellness,
    save_settings, load_settings, log_post_run_feedback, save_prescriptions,
    load_prescriptions, save_races, load_races, delete_race, get_conn
)


def test_settings_persistence_rpe_and_activities_csv():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        cfg = EngineConfig(tau1_fitness=38.0, hrv_z_downgrade=-1.4)
        save_settings(cfg.export_persisted(), db_path)
        loaded = load_settings(db_path)
        cfg2 = EngineConfig()
        cfg2.apply_persisted(loaded)
        assert cfg2.tau1_fitness == 38.0
        assert cfg2.hrv_z_downgrade == -1.4

        res = log_post_run_feedback(date(2026, 5, 10), rpe=9.0, expected_rpe=6.0, failed_workout=True, niggle_notes="calf", db_path=db_path)
        assert res["date"] == "2026-05-10"

        csv_sample = "activity_id,activity_date,sport_type,name,duration_min,distance_km,raw_tss\na1,2026-05-01,Run,Easy,45,8.5,45\n"
        parsed = parse_activities_csv(csv_sample)
        assert len(parsed) == 1 and parsed[0].distance_km == 8.5
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v13_system_settings_logs_and_scheduler():
    from backend.scheduler import add_system_log, get_system_logs, update_scheduler_hour, get_scheduler_status, run_morning_sync_and_push

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        cfg = EngineConfig(intervals_athlete_id="i99999", intervals_api_key="secret_key_123", auto_sync_hour=6)
        save_settings(cfg.export_persisted(), db_path)

        loaded = load_settings(db_path)
        cfg2 = EngineConfig(intervals_athlete_id="", intervals_api_key="", auto_sync_hour=5)
        cfg2.apply_persisted(loaded)
        assert cfg2.intervals_athlete_id == "i99999"
        assert cfg2.intervals_api_key == "secret_key_123"
        assert cfg2.auto_sync_hour == 6

        update_scheduler_hour(7)
        assert get_scheduler_status()["auto_sync_hour"] == 7

        for i in range(60):
            add_system_log("INFO", "test", f"event {i}")
        logs = get_system_logs()
        assert len(logs) == 50
        assert logs[0]["message"] == "event 59"

        cfg_empty = EngineConfig(intervals_athlete_id="", intervals_api_key="")
        res = run_morning_sync_and_push(cfg_empty)
        assert res["status"] == "SKIPPED"
        assert get_system_logs()[0]["level"] == "WARN"
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v21_idempotent_intervals_push_updates_existing_event():
    calls = []
    client = IntervalsClient("0", "fake_key")

    def fake_request(method, path, body=None):
        calls.append((method, path))
        if method == "GET" and "/events?" in path:
            return [{"id": 98765, "name": "[AdaptRun] Old Threshold"}]
        if method == "PUT":
            return {"id": 98765, "name": body["name"]}
        return {"id": 11111, "name": body["name"]}

    client._request = fake_request
    resp = client.push_daily_workout(date(2026, 11, 22), "Updated Easy Run", "- 40m Z2 HR")
    assert resp["action"] == "UPDATED"
    assert calls[0][0] == "GET"
    assert calls[1][0] == "PUT"
    assert calls[1][1].endswith("/events/98765")


def test_v40_backward_compatible_v30_migration():
    from backend.config import migrate_weekly_schedule_to_constraints
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        legacy_v3_settings = {
            "weekly_schedule": {
                "0": "EASY_STRIDES",
                "1": "THRESHOLD",
                "2": "EASY_AEROBIC",
                "3": "HILL_REPS",
                "4": "REST",
                "5": "LONG_RUN",
                "6": "EASY_AEROBIC",
            },
            "max_weekday_run_min": 65,
        }
        save_settings(legacy_v3_settings, db_path)
        loaded = load_settings(db_path)
        cfg_new = EngineConfig()
        cfg_new.apply_persisted(loaded)
        assert cfg_new.day_constraints["0"]["role"] == "PIN_EASY"
        assert cfg_new.day_constraints["1"]["role"] == "PIN_SPEEDWORK"
        assert cfg_new.day_constraints["1"]["max_duration_min"] == 65
        assert cfg_new.day_constraints["4"]["role"] == "UNAVAILABLE"
        assert cfg_new.day_constraints["4"]["max_duration_min"] == 0
        assert cfg_new.day_constraints["5"]["role"] == "PIN_LONG_RUN"
        assert cfg_new.day_constraints["5"]["max_duration_min"] == 150
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v41_sync_preserves_manual_injury_tag():
    from backend.database import save_wellness, load_wellness
    from backend.intervals_client import parse_intervals_wellness_row

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        d = date(2026, 11, 20)
        # 1. Athlete manually sets INJURY tag + notes
        save_wellness([WellnessDay(day=d, hrv_rmssd=60.0, rhr=50.0, sleep_hours=7.2, state_tag="INJURY", notes="Left calf strain")], db_path, overwrite_tags=True)

        # 2. Subsequent Intervals.icu sync arrives with NORMAL state_tag & updated HRV/sleep
        save_wellness([WellnessDay(day=d, hrv_rmssd=64.0, rhr=49.0, sleep_hours=7.8, state_tag="NORMAL", notes="")], db_path)
        loaded = {w.day: w for w in load_wellness(db_path)}
        assert loaded[d].state_tag == "INJURY"
        assert loaded[d].notes == "Left calf strain"
        assert loaded[d].hrv_rmssd == 64.0
        assert loaded[d].sleep_hours == 7.8

        # 3. Explicit manual override (overwrite_tags=True) can clear tag back to NORMAL
        save_wellness([WellnessDay(day=d, hrv_rmssd=64.0, rhr=49.0, sleep_hours=7.8, state_tag="NORMAL", notes="Recovered")], db_path, overwrite_tags=True)
        loaded2 = {w.day: w for w in load_wellness(db_path)}
        assert loaded2[d].state_tag == "NORMAL"
        assert loaded2[d].notes == "Recovered"

        # 4. Intervals.icu wellness parser maps 1-4 scale: 1=None, 2=Niggle/Mild (NORMAL + note), >=3=INJURY/ILLNESS
        w_niggle = parse_intervals_wellness_row({"id": "2026-11-21", "hrv": 52, "restingHR": 54, "sleepSecs": 25200, "sickness": 2})
        w_none = parse_intervals_wellness_row({"id": "2026-11-22", "hrv": 61, "restingHR": 49, "sleepSecs": 27000, "injury": 1, "comments": "Achilles"})
        w_inj = parse_intervals_wellness_row({"id": "2026-11-23", "hrv": 48, "restingHR": 56, "sleepSecs": 25200, "injury": 4, "comments": "Calf"})
        w_sick = parse_intervals_wellness_row({"id": "2026-11-24", "hrv": 45, "restingHR": 58, "sleepSecs": 25200, "sickness": 3})
        assert w_niggle is not None and w_niggle.state_tag == "NORMAL" and "Mild" in w_niggle.notes
        assert w_none is not None and w_none.state_tag == "NORMAL" and "Achilles" in w_none.notes
        assert w_inj is not None and w_inj.state_tag == "INJURY" and "Calf" in w_inj.notes
        assert w_sick is not None and w_sick.state_tag == "ILLNESS"
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v41_scheduler_retries_when_biometrics_missing():
    from datetime import datetime
    import backend.scheduler as sched_mod

    # Reset scheduler state cleanly
    sched_mod._scheduler_state.update({
        "running": True,
        "auto_sync_hour": 5,
        "last_run_date": None,
        "last_attempt_ts": None,
        "biometrics_pending": False,
        "retry_count_today": 0,
        "last_status": "IDLE",
    })

    calls = []
    orig_fn = sched_mod.run_morning_sync_and_push

    def fake_sync(cfg_arg, now=None):
        calls.append(now)
        day_str = now.date().isoformat()
        # First call at 05:00 -> biometrics still missing; second call at 05:30 -> biometrics arrive
        missing = len(calls) == 1
        sched_mod._scheduler_state["last_run_date"] = day_str
        sched_mod._scheduler_state["last_attempt_ts"] = now.isoformat()
        sched_mod._scheduler_state["biometrics_pending"] = missing
        sched_mod._scheduler_state["retry_count_today"] = len(calls) - 1
        return {"status": "PUSHED", "biometrics_missing": missing}

    cfg_s = EngineConfig(intervals_athlete_id="0", intervals_api_key="fake_key", auto_sync_hour=5)
    try:
        sched_mod.run_morning_sync_and_push = fake_sync
        # 1. Primary run at 05:00 -> triggers sync, sets biometrics_pending=True
        r1 = sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 5, 0))
        assert r1 is not None and r1["biometrics_missing"] is True
        assert sched_mod._scheduler_state["biometrics_pending"] is True

        # 2. At 05:15 (< 30m elapsed) -> does NOT retry yet
        r_early = sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 5, 15))
        assert r_early is None and len(calls) == 1

        # 3. At 05:30 (>= 30m elapsed, < 09:00) -> retries and biometrics arrive
        r2 = sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 5, 30))
        assert r2 is not None and r2["biometrics_missing"] is False
        assert len(calls) == 2
        assert sched_mod._scheduler_state["biometrics_pending"] is False

        # 4. At 06:00 -> no further retries once biometrics have arrived
        r3 = sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 6, 0))
        assert r3 is None and len(calls) == 2

        # 5. If biometrics remained pending past 09:00, window closes without retrying
        sched_mod._scheduler_state["biometrics_pending"] = True
        sched_mod._scheduler_state["last_attempt_ts"] = datetime(2026, 11, 22, 8, 30).isoformat()
        r_cutoff = sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 9, 0))
        assert r_cutoff is None and len(calls) == 2
        assert sched_mod._scheduler_state["biometrics_pending"] is False
    finally:
        sched_mod.run_morning_sync_and_push = orig_fn


def test_v44_sync_preserves_manual_rpe_and_merges_stub():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        d = date(2026, 11, 20)
        # 1. Pre-sync manual RPE check-in creates stub rpe_2026-11-20
        log_post_run_feedback(d, rpe=8.5, expected_rpe=6.0, failed_workout=True, injury_flag=False, niggle_notes="tight calf", db_path=db_path)
        assert any(a.activity_id == f"rpe_{d.isoformat()}" for a in load_activities(db_path))

        # 2. Intervals.icu sync arrives with real run -> merges stub feedback & deletes stub
        synced_run = ActivityIn(
            activity_id="i_run_1", activity_date=d, sport_type="Run", name="Morning Threshold",
            duration_min=52.0, distance_km=10.5, avg_hr=168.0, raw_tss=72.0
        )
        save_activities([synced_run], db_path)
        acts = load_activities(db_path)
        assert len(acts) == 1
        assert acts[0].activity_id == "i_run_1"
        assert acts[0].rpe == 8.5 and acts[0].expected_rpe == 6.0 and acts[0].failed_workout is True
        assert "[tight calf]" in acts[0].name

        # 3. Subsequent sync without RPE preserves local feedback
        save_activities([ActivityIn(
            activity_id="i_run_1", activity_date=d, sport_type="Run", name="Morning Threshold",
            duration_min=52.0, distance_km=10.5, avg_hr=169.0, raw_tss=74.0
        )], db_path)
        acts2 = load_activities(db_path)
        assert acts2[0].rpe == 8.5 and acts2[0].raw_tss == 74.0 and "[tight calf]" in acts2[0].name

        # 4. Two-a-day: evening WeightTraining + morning Run -> log_post_run_feedback targets longest Run
        d2 = date(2026, 11, 21)
        save_activities([
            ActivityIn(activity_id="m_run", activity_date=d2, sport_type="Run", name="AM Run", duration_min=65.0, distance_km=12.0, raw_tss=60.0),
            ActivityIn(activity_id="pm_str", activity_date=d2, sport_type="WeightTraining", name="PM Lift", duration_min=45.0, raw_tss=35.0),
        ], db_path)
        res = log_post_run_feedback(d2, rpe=7.0, expected_rpe=5.0, niggle_notes="heavy quads", db_path=db_path)
        assert res["updated_activity_id"] == "m_run"
        by_id = {a.activity_id: a for a in load_activities(db_path)}
        assert by_id["m_run"].rpe == 7.0 and by_id["pm_str"].rpe is None
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v44_cross_source_csv_and_intervals_deduplication():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        # 1. Renaming a run in Garmin CSV produces identical SHA-1 ID
        csv_orig = 'Activity Type,Date,Title,Distance,Moving Time,Avg HR\nRunning,2026-11-18 06:00:00,"Morning Run",10.0,"00:52:00","152"\n'
        csv_renamed = 'Activity Type,Date,Title,Distance,Moving Time,Avg HR\nRunning,2026-11-18 06:00:00,"Renamed Tempo",10.0,"00:52:00","152"\n'
        p_orig = parse_activities_csv(csv_orig)
        p_ren = parse_activities_csv(csv_renamed)
        assert p_orig[0].activity_id == p_ren[0].activity_id

        # 2. CSV imported first with manual RPE, then Intervals.icu sync arrives -> native ID wins, csv_* deleted, feedback preserved
        save_activities(p_orig, db_path)
        log_post_run_feedback(date(2026, 11, 18), rpe=8.0, expected_rpe=6.0, niggle_notes="hamstring", db_path=db_path)
        icu_act = ActivityIn(
            activity_id="i998877", activity_date=date(2026, 11, 18), sport_type="Run", name="Morning Run",
            duration_min=52.3, distance_km=10.05, avg_hr=152.0, raw_tss=58.0,
            time_in_zones_min={"Z1": 5.0, "Z2": 45.0, "Z3": 2.3, "Z4": 0.0, "Z5": 0.0}
        )
        save_activities([icu_act], db_path)
        acts = load_activities(db_path)
        assert len(acts) == 1
        assert acts[0].activity_id == "i998877"
        assert acts[0].rpe == 8.0 and "[hamstring]" in acts[0].name
        assert acts[0].time_in_zones_min is not None

        # 3. Re-importing CSV after Intervals.icu sync does NOT overwrite richer native row or duplicate
        save_activities(p_ren, db_path)
        acts2 = load_activities(db_path)
        assert len(acts2) == 1 and acts2[0].activity_id == "i998877" and acts2[0].time_in_zones_min is not None
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v44_scheduler_backoff_and_catchup_window():
    from datetime import datetime
    import backend.scheduler as sched_mod

    with sched_mod._SCHEDULER_LOCK:
        sched_mod._scheduler_state.update({
            "running": True, "auto_sync_hour": 5, "last_run_date": None, "last_attempt_ts": None,
            "biometrics_pending": False, "retry_count_today": 0,
            "consecutive_errors": 0, "next_retry_after": None, "last_status": "IDLE",
        })

    attempts = []
    orig_fn = sched_mod.run_morning_sync_and_push

    def flaky_sync(cfg_arg, now=None):
        attempts.append(now)
        if len(attempts) <= 2:
            with sched_mod._SCHEDULER_LOCK:
                err_n = sched_mod._scheduler_state["consecutive_errors"] + 1
                backoff_m = sched_mod.ERROR_BACKOFF_STEPS_MIN[min(err_n - 1, 2)]
                sched_mod._scheduler_state["consecutive_errors"] = err_n
                sched_mod._scheduler_state["next_retry_after"] = (now + timedelta(minutes=backoff_m)).isoformat()
            raise RuntimeError("Transient 503")
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._scheduler_state["last_run_date"] = now.date().isoformat()
            sched_mod._scheduler_state["consecutive_errors"] = 0
            sched_mod._scheduler_state["next_retry_after"] = None
            sched_mod._scheduler_state["biometrics_pending"] = False
        return {"status": "PUSHED", "biometrics_missing": False}

    cfg_s = EngineConfig(intervals_athlete_id="0", intervals_api_key="fake_key", auto_sync_hour=5)
    try:
        sched_mod.run_morning_sync_and_push = flaky_sync
        # 1. Fail at 05:00 -> backoff 5 min (until 05:05)
        sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 5, 0))
        assert len(attempts) == 1
        # 2. At 05:03 -> blocked by 5m backoff
        sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 5, 3))
        assert len(attempts) == 1
        # 3. At 05:06 -> second attempt fails -> backoff 15 min (until 05:21)
        sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 5, 6))
        assert len(attempts) == 2
        sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 5, 15))
        assert len(attempts) == 2
        # 4. Catch-up succeeds at 07:30 (well past auto_sync_hour=5, still inside [5, 10) window)
        res = sched_mod.run_scheduler_tick(cfg_s, now=datetime(2026, 11, 22, 7, 30))
        assert res is not None and res["status"] == "PUSHED" and len(attempts) == 3
    finally:
        sched_mod.run_morning_sync_and_push = orig_fn


def test_v50_multiday_intervals_push_updates_and_prunes_stale_events():
    calls = []
    client = IntervalsClient("0", "fake_key")

    def fake_request(method, path, body=None):
        calls.append((method, path, body))
        if method == "GET" and "/events?" in path:
            return [
                {"id": 101, "start_date_local": "2026-11-23T06:00:00", "name": "[AdaptRun] Old Day 1"},
                {"id": 102, "start_date_local": "2026-11-24T06:00:00", "name": "[AdaptRun] Stale Threshold"},
                {"id": 999, "start_date_local": "2026-11-24T09:00:00", "name": "User Manual Yoga"},
            ]
        if method == "POST":
            return {"id": 203, "name": body["name"]}
        if method == "PUT":
            return {"id": 101, "name": body["name"]}
        return {}

    client._request = fake_request
    sched_3d = [
        {"date": "2026-11-23", "workout_type": "EASY_AEROBIC", "title": "Easy 45m", "intervals_icu_syntax": "- 45m Z2 HR"},
        {"date": "2026-11-24", "workout_type": "REST", "title": "Rest", "intervals_icu_syntax": "Rest"},
        {"date": "2026-11-25", "workout_type": "THRESHOLD", "title": "Threshold 4x8m", "intervals_icu_syntax": "- 32m Z4 Pace"},
    ]
    res = client.push_schedule_horizon(sched_3d)
    assert res["updated"] == 1
    assert res["deleted"] == 1
    assert res["created"] == 1
    methods_paths = [(m, p) for m, p, _ in calls]
    assert ("PUT", "/athlete/0/events/101") in methods_paths
    assert ("DELETE", "/athlete/0/events/102") in methods_paths
    assert ("POST", "/athlete/0/events") in methods_paths
    # Never touches non-[AdaptRun] user event 999
    assert not any("/events/999" in p for _, p, _ in calls)


def test_v50_intervals_race_calendar_import():
    client = IntervalsClient("0", "fake_key")

    def fake_request(method, path, body=None):
        return [
            {"id": 5001, "category": "RACE_A", "start_date_local": "2027-04-18T07:00:00", "name": "Two Oceans 56K Ultra", "distance": 56000, "total_elevation_gain": 1200, "type": "Run"},
            {"id": 5002, "category": "RACE_B", "start_date_local": "2027-02-14T07:00:00", "name": "Bay Half Marathon", "distance": 21100, "total_elevation_gain": 120, "type": "Run"},
            {"id": 5004, "category": "RACE_A", "start_date_local": "2027-06-13T05:30:00", "name": "Comrades Up Run", "distance": 87000, "total_elevation_gain": 1850, "type": "Run"},
            {"id": 5005, "category": "RACE_B", "start_date_local": "2027-09-12T06:00:00", "name": "Otter Classic", "distance": 42000, "total_elevation_gain": 2600, "type": "TrailRun"},
            {"id": 5006, "category": "RACE_C", "start_date_local": "2027-10-10T06:00:00", "name": "Table Mountain Skyrun", "distance": 35000, "total_elevation_gain": 2100, "type": "Run"},
            {"id": 5003, "category": "WORKOUT", "start_date_local": "2027-01-10T06:00:00", "name": "[AdaptRun] Easy"},
        ]

    client._request = fake_request
    imported = client.fetch_race_events(date(2026, 11, 23), date(2027, 11, 23))
    assert len(imported) == 5
    by_id = {r.race_id: r for r in imported}
    r_a = by_id["icu_race_5001"]
    assert r_a.priority == "A" and r_a.distance_km == 56.0 and r_a.elevation_gain_m == 1200.0 and r_a.terrain == "ROAD"
    r_b = by_id["icu_race_5002"]
    assert r_b.priority == "B" and r_b.distance_km == 21.1 and r_b.terrain == "ROAD"
    r_com = by_id["icu_race_5004"]
    assert r_com.distance_km == 87.0 and r_com.terrain == "ROAD"
    r_tr = by_id["icu_race_5005"]
    assert r_tr.terrain == "TRAIL"
    r_sky = by_id["icu_race_5006"]
    assert r_sky.terrain == "TRAIL"


def test_v545_race_target_peak_km_persistence_and_get_race():
    from backend.database import get_race

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        race = RaceGoal(
            race_id="r_peak_1",
            name="Comrades Custom Peak",
            race_date=date(2027, 6, 13),
            distance_km=89.0,
            priority="A",
            elevation_gain_m=1150.0,
            elevation_loss_m=1850.0,
            terrain="ROAD",
            target_peak_km=115.0,
        )
        assert race.target_peak_km == 115.0
        assert not hasattr(PrescriptionRecord(day=date(2026, 11, 24), workout_type="EASY_AEROBIC", title="Easy"), "target_peak_km")

        save_races([race], db_path)
        loaded = load_races(db_path)
        assert len(loaded) == 1
        assert loaded[0].target_peak_km == 115.0

        fetched = get_race("r_peak_1", db_path)
        assert fetched is not None and fetched.target_peak_km == 115.0
        assert get_race("missing_id", db_path) is None
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v545_wal_atomic_backup_rolling_pruning_and_seed_check():
    import shutil
    import sqlite3
    from backend.database import create_sqlite_backup, create_rolling_backup, has_only_seed_data

    tmp_dir = tempfile.mkdtemp(prefix="adaptrun_bak_test_")
    db_path = os.path.join(tmp_dir, "live.db")
    snap_path = os.path.join(tmp_dir, "snapshot.db")
    bak_dir = os.path.join(tmp_dir, "backups")
    try:
        seed_realistic_dataset(db_path=db_path, days=60)
        assert has_only_seed_data(db_path) is True

        # Keep an active WAL writer open with a newly committed non-checkpointed row
        writer = get_conn(db_path)
        writer.execute("PRAGMA wal_autocheckpoint=0;")
        user_act = ActivityIn(
            activity_id="i_wal_live_1",
            activity_date=date(2026, 11, 24),
            sport_type="Run",
            name="WAL Active Run",
            duration_min=45.0,
            distance_km=9.0,
            raw_tss=50.0,
        )
        writer.execute(
            "INSERT INTO activities (activity_id, activity_date, payload) VALUES (?, ?, ?)",
            (user_act.activity_id, user_act.activity_date.isoformat(), user_act.model_dump_json()),
        )
        writer.commit()

        # Atomic backup must capture the uncommitted-to-main-file WAL row and pass integrity_check
        create_sqlite_backup(snap_path, db_path=db_path)
        writer.close()

        chk_conn = sqlite3.connect(snap_path)
        assert chk_conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        row = chk_conn.execute("SELECT payload FROM activities WHERE activity_id = ?", ("i_wal_live_1",)).fetchone()
        chk_conn.close()
        assert row is not None
        assert has_only_seed_data(db_path) is False

        # Rolling backups prune beyond keep=3
        created = [create_rolling_backup(bak_dir, keep=3, prefix="pre-wipe", db_path=db_path) for _ in range(5)]
        assert all(p is not None for p in created)
        remaining = [f for f in os.listdir(bak_dir) if f.startswith("pre-wipe-") and f.endswith(".db")]
        assert len(remaining) == 3
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_v545_intervals_quality_inference_and_csv_same_day_doubles():
    # 1. is_interval_or_race inferred from race flag, >=2 WORK intervals, or quality title keywords
    act_race = parse_intervals_activity({
        "id": "q_race", "start_date_local": "2026-11-20T07:00:00", "type": "Run",
        "name": "Sunday Morning 10K", "moving_time": 2400, "distance": 10000, "race": True,
    })
    act_ivs = parse_intervals_activity({
        "id": "q_ivs", "start_date_local": "2026-11-21T06:00:00", "type": "Run",
        "name": "Tuesday Session", "moving_time": 3000, "distance": 10000,
        "icu_intervals": [{"type": "WORK", "moving_time": 480}, {"type": "RECOVERY", "moving_time": 120}, {"type": "WORK", "moving_time": 480}],
    })
    act_kw = parse_intervals_activity({
        "id": "q_kw", "start_date_local": "2026-11-22T06:00:00", "type": "Run",
        "name": "Track Fartlek Repeats", "moving_time": 2700, "distance": 9000,
    })
    act_easy = parse_intervals_activity({
        "id": "q_easy", "start_date_local": "2026-11-23T06:00:00", "type": "Run",
        "name": "Easy Aerobic Jog", "moving_time": 2700, "distance": 8000,
    })
    assert act_race.is_interval_or_race is True
    assert act_ivs.is_interval_or_race is True
    assert act_kw.is_interval_or_race is True
    assert act_easy.is_interval_or_race is False

    # 2. Identical same-day CSV runs produce distinct IDs (both with timestamps and date-only) and both persist
    csv_times = (
        "Activity Type,Date,Title,Distance,Moving Time\n"
        'Running,2026-11-24 06:00:00,"AM Commute",8.0,"00:45:00"\n'
        'Running,2026-11-24 17:30:00,"PM Commute",8.0,"00:45:00"\n'
    )
    p_times = parse_activities_csv(csv_times)
    assert len(p_times) == 2 and p_times[0].activity_id != p_times[1].activity_id

    csv_date_only = (
        "Activity Type,Date,Title,Distance,Moving Time\n"
        'Running,2026-11-24,"Run 1",8.0,"00:45:00"\n'
        'Running,2026-11-24,"Run 2",8.0,"00:45:00"\n'
    )
    p_date_only = parse_activities_csv(csv_date_only)
    assert len(p_date_only) == 2 and p_date_only[0].activity_id != p_date_only[1].activity_id

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        init_db(db_path)
        save_activities(p_date_only, db_path)
        stored = load_activities(db_path)
        assert len(stored) == 2
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v545_snapshot_config_and_weather_date_cache_key():
    import json
    import urllib.request
    from backend.config import snapshot_config
    import backend.weather as wmod

    live_cfg = EngineConfig(tau1_fitness=42.0)
    snap = snapshot_config(live_cfg)
    live_cfg.tau1_fitness = 30.0
    live_cfg.day_constraints["0"]["max_duration_min"] = 120
    assert snap.tau1_fitness == 42.0
    assert snap.day_constraints["0"]["max_duration_min"] != 120

    wmod.clear_weather_cache()
    class FakeResp:
        def __init__(self, data):
            self._b = json.dumps(data).encode("utf-8")
        def read(self):
            return self._b
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    orig_urlopen = urllib.request.urlopen
    try:
        urllib.request.urlopen = lambda req, timeout=8: FakeResp({
            "current": {"temperature_2m": 21.0, "dew_point_2m": 12.0, "relative_humidity_2m": 55.0}
        })
        res = wmod.fetch_open_meteo_weather(-33.96, 25.60, preferred_run_hour=6)
        assert res is not None
        today_key = (-33.96, 25.6, 6, date.today().isoformat())
        assert today_key in wmod._WEATHER_CACHE
    finally:
        urllib.request.urlopen = orig_urlopen
        wmod.clear_weather_cache()


def test_v560_weekly_rolling_backup_idempotency_and_pruning():
    import shutil
    import sqlite3
    import time
    from backend.scheduler import maybe_run_weekly_backup, get_backup_status

    tmp_dir = tempfile.mkdtemp(prefix="adaptrun_weekly_bak_")
    db_path = os.path.join(tmp_dir, "adaptrun.db")
    bak_dir = os.path.join(tmp_dir, "backups")
    try:
        init_db(db_path)
        save_activities([ActivityIn(activity_id="wk_1", activity_date=date(2026, 11, 24), sport_type="Run", duration_min=45.0, distance_km=9.0)], db_path)

        # Initially empty
        st0 = get_backup_status(db_path, backup_dir=bak_dir)
        assert st0["backup_count"] == 0 and st0["last_backup_at"] is None

        # 1. First call creates weekly backup
        p1 = maybe_run_weekly_backup(db_path=db_path, backup_dir=bak_dir, keep=4)
        assert p1 is not None and os.path.exists(p1)
        chk = sqlite3.connect(p1)
        assert chk.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        chk.close()

        # 2. Immediate repeat (within 7 days) is idempotent -> returns None
        p_skip = maybe_run_weekly_backup(db_path=db_path, backup_dir=bak_dir, keep=4)
        assert p_skip is None

        # 3. Advancing now_ts by +8 days creates a new backup; repeating 5 times prunes cleanly to keep=4
        base_ts = time.time()
        for step in range(1, 6):
            # Backdate existing files so each step looks >= 8 days old
            for fn in os.listdir(bak_dir):
                fp = os.path.join(bak_dir, fn)
                os.utime(fp, (base_ts - 10 * 86400, base_ts - 10 * 86400 + step))
            p_new = maybe_run_weekly_backup(db_path=db_path, backup_dir=bak_dir, keep=4, now_ts=base_ts + step)
            assert p_new is not None

        st_final = get_backup_status(db_path, backup_dir=bak_dir)
        assert st_final["backup_count"] == 4
        assert st_final["latest_filename"].startswith("adaptrun-weekly-")
        assert st_final["last_backup_at"] is not None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_v563_focus_delta_sync_pull_only_cooldown_and_change_detection():
    import shutil
    from datetime import datetime
    import backend.scheduler as sched_mod

    tmp_dir = tempfile.mkdtemp(prefix="adaptrun_focus_sync_")
    db_path = os.path.join(tmp_dir, "focus.db")
    orig_client_cls = sched_mod.IntervalsClient
    push_calls = []
    fetch_calls = []

    try:
        init_db(db_path)
        today = date(2026, 11, 24)
        # Seed a manual RPE check-in stub and a manual TRAVEL tag to confirm both are preserved
        log_post_run_feedback(today, rpe=7.5, expected_rpe=6.0, niggle_notes="calves", db_path=db_path)
        save_wellness([WellnessDay(day=today - timedelta(days=1), hrv_rmssd=62.0, rhr=48.0, state_tag="TRAVEL", notes="Flight")], db_path, overwrite_tags=True)

        class FakeClient:
            def __init__(self, aid, key):
                pass
            def fetch_multi_year(self, oldest, newest):
                fetch_calls.append((oldest, newest))
                return (
                    [ActivityIn(activity_id="icu_new_run", activity_date=today, sport_type="Run", name="Post-Work 10K", duration_min=50.0, distance_km=10.0, raw_tss=56.0)],
                    [
                        WellnessDay(day=today - timedelta(days=1), hrv_rmssd=63.0, rhr=48.0, state_tag="NORMAL"),
                        WellnessDay(day=today, hrv_rmssd=66.0, rhr=47.0, sleep_hours=7.6, state_tag="NORMAL"),
                    ],
                )
            def push_daily_workout(self, *args, **kwargs):
                push_calls.append(("daily", args))
            def push_schedule_horizon(self, *args, **kwargs):
                push_calls.append(("horizon", args))

        sched_mod.IntervalsClient = FakeClient
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False

        # 1. Skipped when no API key configured
        res_skip = sched_mod.run_focus_delta_sync(EngineConfig(intervals_api_key=""), db_path=db_path)
        assert res_skip["status"] == "SKIPPED" and res_skip["changed"] is False

        cfg_ok = EngineConfig(intervals_athlete_id="0", intervals_api_key="secret_key")
        t0 = datetime(2026, 11, 24, 18, 0, 0)

        # 2. First focus sync pulls 3-day window, reports changed=True, merges manual RPE, preserves TRAVEL tag, and NEVER pushes
        r1 = sched_mod.run_focus_delta_sync(cfg_ok, lookback_days=3, min_interval_sec=300, now=t0, db_path=db_path)
        assert r1["status"] == "SYNCED" and r1["changed"] is True and r1["new_activities"] == 1
        assert len(push_calls) == 0
        assert fetch_calls[0] == (today - timedelta(days=3), today)

        acts = load_activities(db_path)
        assert len(acts) == 1 and acts[0].activity_id == "icu_new_run" and acts[0].rpe == 7.5 and "[calves]" in acts[0].name
        well_by_day = {w.day: w for w in load_wellness(db_path)}
        assert well_by_day[today - timedelta(days=1)].state_tag == "TRAVEL"

        # 3. Within 5-minute cooldown (2 min later) -> THROTTLED without calling API
        r2 = sched_mod.run_focus_delta_sync(cfg_ok, lookback_days=3, min_interval_sec=300, now=t0 + timedelta(minutes=2), db_path=db_path)
        assert r2["status"] == "THROTTLED" and r2["changed"] is False and len(fetch_calls) == 1

        # 4. After cooldown (6 min later) with identical remote payload -> SYNCED with changed=False and zero new log spam
        logs_before = len(sched_mod.get_system_logs())
        r3 = sched_mod.run_focus_delta_sync(cfg_ok, lookback_days=3, min_interval_sec=300, now=t0 + timedelta(minutes=6), db_path=db_path)
        assert r3["status"] == "SYNCED" and r3["changed"] is False and len(fetch_calls) == 2
        assert len(sched_mod.get_system_logs()) == logs_before
        assert len(push_calls) == 0
    finally:
        sched_mod.IntervalsClient = orig_client_cls
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_s8_schema_tables_indexes_migrations_and_malformed_row_skip():
    import sqlite3
    import backend.database as db_mod

    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "schema.db")
        init_db(db_path)
        conn = get_conn(db_path)
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            assert tables == {
                "activities", "wellness", "settings", "prescriptions", "races",
                "pace_curves", "hr_curves", "activity_streams", "race_courses", "daily_plans",
            }
            indexes = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            assert "idx_activities_date" in indexes
            assert "idx_activity_streams_status_date" in indexes
            assert conn.execute("PRAGMA user_version").fetchone()[0] == db_mod.SCHEMA_VERSION

            # Query planner uses idx_activities_date
            plan_rows = conn.execute(
                "EXPLAIN QUERY PLAN SELECT payload FROM activities WHERE activity_date >= '2026-01-01'"
            ).fetchall()
            plan_text = " ".join(str(r[3]) for r in plan_rows)
            assert "idx_activities_date" in plan_text

            # Malformed rows are skipped instead of crashing loaders
            conn.execute("INSERT INTO activities VALUES ('bad_a', '2026-01-01', '{bad json')")
            conn.execute("INSERT INTO wellness VALUES ('2026-01-02', '{bad json')")
            conn.execute("INSERT INTO races VALUES ('bad_r', '{bad json')")
            conn.commit()
        finally:
            conn.close()

        d_old = date(2026, 1, 10)
        d_new = date(2026, 5, 10)
        save_activities([
            ActivityIn(activity_id="ok_old", activity_date=d_old, sport_type="Run", duration_min=30.0, distance_km=5.0),
            ActivityIn(activity_id="ok_new", activity_date=d_new, sport_type="Run", duration_min=45.0, distance_km=8.0),
        ], db_path=db_path)
        save_wellness([
            WellnessDay(day=d_old, hrv_rmssd=55.0),
            WellnessDay(day=d_new, hrv_rmssd=65.0),
        ], db_path=db_path)
        save_races([RaceGoal(race_id="ok_r", name="Good Race", race_date=d_new, distance_km=21.1)], db_path=db_path)

        assert [a.activity_id for a in load_activities(db_path)] == ["ok_old", "ok_new"]
        assert [a.activity_id for a in db_mod.load_activities_since(date(2026, 4, 1), db_path)] == ["ok_new"]
        assert [w.day for w in load_wellness(db_path)] == [d_old, d_new]
        assert [w.day for w in db_mod.load_wellness_since(date(2026, 4, 1), db_path)] == [d_new]
        assert [r.race_id for r in load_races(db_path)] == ["ok_r"]


def test_s8_date_shift_commute_doubles_and_concurrent_feedback_sync():
    import threading
    import backend.database as db_mod

    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "upsert.db")
        init_db(db_path)

        # W-11: Shifting an activity's date +1d preserves RPE, injury_flag, [niggle], and ambient weather
        d0 = date(2026, 6, 1)
        d1 = date(2026, 6, 2)
        orig = ActivityIn(
            activity_id="icu_shift_1", activity_date=d0, sport_type="Run", name="Easy Run [achilles]",
            duration_min=45.0, distance_km=8.5, rpe=7.5, injury_flag=True,
            temp_c=23.5, dew_point_c=16.2, start_hour=6,
        )
        save_activities([orig], db_path=db_path)
        shifted_upstream = ActivityIn(
            activity_id="icu_shift_1", activity_date=d1, sport_type="Run", name="Easy Run",
            duration_min=45.0, distance_km=8.5,
        )
        save_activities([shifted_upstream], db_path=db_path)
        acts = load_activities(db_path)
        assert len(acts) == 1
        got = acts[0]
        assert got.activity_date == d1
        assert got.rpe == 7.5
        assert got.injury_flag is True
        assert "[achilles]" in got.name
        assert got.temp_c == 23.5 and got.dew_point_c == 16.2 and got.start_hour == 6

        # W-12: Two same-day CSV commute doubles (7h, 17h) + one 7h Intervals run preserves 17h CSV row
        d_dbl = date(2026, 6, 10)
        csv_am = ActivityIn(
            activity_id="csv_am_7", activity_date=d_dbl, sport_type="Run", name="AM Commute",
            duration_min=40.0, distance_km=7.5, start_hour=7, rpe=4.0,
        )
        csv_pm = ActivityIn(
            activity_id="csv_pm_17", activity_date=d_dbl, sport_type="Run", name="PM Commute",
            duration_min=40.0, distance_km=7.5, start_hour=17, rpe=5.0,
        )
        save_activities([csv_am, csv_pm], db_path=db_path)
        icu_am = ActivityIn(
            activity_id="icu_am_7", activity_date=d_dbl, sport_type="Run", name="Morning Commute",
            duration_min=40.2, distance_km=7.55, start_hour=7, raw_tss=42.0,
        )
        save_activities([icu_am], db_path=db_path)
        by_id = {a.activity_id: a for a in load_activities(db_path) if a.activity_date == d_dbl}
        assert set(by_id.keys()) == {"icu_am_7", "csv_pm_17"}
        assert by_id["icu_am_7"].rpe == 4.0
        assert by_id["csv_pm_17"].rpe == 5.0

        # M-11: Concurrent feedback + sync retains RPE under BEGIN IMMEDIATE
        d_conc = date(2026, 6, 20)
        save_activities([
            ActivityIn(activity_id="conc_run", activity_date=d_conc, sport_type="Run", name="Sync Run", duration_min=50.0, distance_km=9.5)
        ], db_path=db_path)
        errors = []
        barrier = threading.Barrier(2)

        def _do_feedback():
            try:
                barrier.wait(timeout=5)
                log_post_run_feedback(d_conc, rpe=8.0, expected_rpe=6.0, niggle_notes="knee", db_path=db_path)
            except Exception as exc:
                errors.append(exc)

        def _do_sync():
            try:
                barrier.wait(timeout=5)
                for i in range(5):
                    save_activities([
                        ActivityIn(activity_id="conc_run", activity_date=d_conc, sport_type="Run", name="Sync Run", duration_min=50.0, distance_km=9.5, raw_tss=50.0 + i)
                    ], db_path=db_path)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_do_feedback)
        t2 = threading.Thread(target=_do_sync)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert not errors
        conc_got = next(a for a in load_activities(db_path) if a.activity_id == "conc_run")
        assert conc_got.rpe == 8.0 and "[knee]" in conc_got.name

        # M-11: save_synced_races uses a single connection (verify BEGIN IMMEDIATE + goal retention)
        r_date = date(2026, 10, 1)
        conn_calls = []
        orig_get_conn = db_mod.get_conn

        def _spy_conn(p=None):
            conn_calls.append(p)
            return orig_get_conn(p)

        db_mod.get_conn = _spy_conn
        try:
            db_mod.save_synced_races([RaceGoal(race_id="icu_race_s8", name="Initial", race_date=r_date, distance_km=42.2)], db_path=db_path)
            assert len(conn_calls) == 1
        finally:
            db_mod.get_conn = orig_get_conn


def test_s8_csv_parsing_race_distance_regex_and_empty_race_response():
    from backend.intervals_client import IntervalsAPIError, guess_race_distance_km

    # W-14 & W-15: 210.5 km ride stays 210.5 km; 6:30 parses start_hour=6; 5x1k sets is_interval_or_race=True;
    # reused explicit ID on different dates keeps both rows namespaced as csv_*
    csv_txt = (
        "id,date,activity type,title,time,distance\n"
        "csv_1,2026-06-01 6:30,Cycling,Long Gran Fondo,7:00:00,210.5\n"
        "csv_1,2026-06-02 6:30,Running,5x1k Track Work,0:45:00,9.5\n"
    )
    parsed = parse_activities_csv(csv_txt)
    assert len(parsed) == 2
    assert parsed[0].distance_km == 210.5
    assert parsed[0].start_hour == 6
    assert parsed[1].start_hour == 6
    assert parsed[1].is_interval_or_race is True
    assert parsed[0].activity_id.startswith("csv_") and parsed[1].activity_id.startswith("csv_")
    assert parsed[0].activity_id != parsed[1].activity_id

    # W-15: missing duration uses > 500 meter heuristic
    csv_nodur = "date,activity type,title,distance\n2026-06-03,Cycling,Ride 250,250\n2026-06-04,Running,Run 10k,10000\n"
    p_nd = parse_activities_csv(csv_nodur)
    assert p_nd[0].distance_km == 250.0
    assert p_nd[1].distance_km == 10.0

    # W-16: word-bounded race distance regexes; unknown -> None (never 10.0)
    assert guess_race_distance_km("London Marathon 2021") == 42.2
    assert guess_race_distance_km("Parkrun 5k #142") == 5.0
    assert guess_race_distance_km("Trail 25k") == 25.0
    assert guess_race_distance_km("City Half Marathon") == 21.1
    assert guess_race_distance_km("42nd Annual Classic") is None
    assert guess_race_distance_km("Autumn Mystery Race") is None

    # W-17: empty/non-list race-events response raises IntervalsAPIError (no silent pruning)
    client = IntervalsClient("0", "fake_key")
    for bad_payload in ({}, None, "unexpected", {"error": "oops"}):
        client._request = lambda m, p, body=None, _bp=bad_payload: _bp
        try:
            client.fetch_race_events(date(2026, 6, 1), date(2027, 6, 1))
            assert False, f"Expected IntervalsAPIError for {bad_payload!r}"
        except IntervalsAPIError:
            pass

    # M-22: fetch_multi_year returns partial results & records last_failed_chunks; push_schedule_horizon returns failed_days
    calls = []
    def _partial_req(method, path, body=None):
        calls.append(path)
        if "activities" in path:
            return [{"id": "p1", "start_date_local": "2026-06-01T07:00:00", "type": "Run", "moving_time": 1800, "distance": 5000}]
        raise IntervalsAPIError("Server 503", status_code=503)

    client._request = _partial_req
    p_acts, p_well = client.fetch_multi_year(date(2026, 6, 1), date(2026, 6, 5))
    assert len(p_acts) == 1 and p_well == []
    assert len(client.last_failed_chunks) == 1 and client.last_failed_chunks[0]["kind"] == "wellness"

    def _partial_push(method, path, body=None):
        if method == "GET":
            return []
        if body and "2026-06-02" in body.get("start_date_local", ""):
            raise IntervalsAPIError("Temporary 502", status_code=502)
        return {"id": 42}

    client._request = _partial_push
    push_res = client.push_schedule_horizon([
        {"date": "2026-06-01", "workout_type": "EASY_AEROBIC", "title": "Easy", "intervals_icu_syntax": "- 30m Z2"},
        {"date": "2026-06-02", "workout_type": "THRESHOLD", "title": "Tempo", "intervals_icu_syntax": "- 20m Z4"},
    ])
    assert push_res["created"] == 1
    assert len(push_res["failed_days"]) == 1 and push_res["failed_days"][0]["date"] == "2026-06-02"


def test_s8_t406_icu_race_rejects_non_goal_edits_with_409():
    from fastapi.testclient import TestClient
    import backend.database as db_mod
    import backend.main as main_mod

    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "races.db")
        orig_db = db_mod.DB_PATH
        db_mod.DB_PATH = db_path
        try:
            init_db(db_path)
            r_date = date(2027, 4, 18)
            save_races([RaceGoal(
                race_id="icu_race_999", name="Two Oceans", race_date=r_date,
                distance_km=56.0, priority="A", elevation_gain_m=1200.0, elevation_loss_m=1200.0, terrain="ROAD",
            )], db_path=db_path)

            tc = TestClient(main_mod.app)
            headers = {"Origin": "http://testserver"}
            # Non-goal edit -> 409
            r_bad = tc.put(
                "/api/races/icu_race_999",
                headers=headers,
                json={"name": "Locally Renamed", "race_date": r_date.isoformat(), "distance_km": 56.0, "priority": "A", "elevation_gain_m": 1200.0, "elevation_loss_m": 1200.0, "terrain": "ROAD"},
            )
            assert r_bad.status_code == 409
            assert "Intervals.icu" in r_bad.json()["detail"]

            # Goal + course profile (vert/terrain) edit -> 200
            r_ok = tc.put(
                "/api/races/icu_race_999",
                headers=headers,
                json={
                    "name": "Two Oceans", "race_date": r_date.isoformat(), "distance_km": 56.0,
                    "priority": "A", "elevation_gain_m": 900.0, "elevation_loss_m": 850.0, "terrain": "TRAIL",
                    "target_peak_km": 95.0, "ambition": "TIME", "goal_time_min": 310.0, "is_qualifier": True,
                },
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["race"]["target_peak_km"] == 95.0
            assert r_ok.json()["race"]["ambition"] == "TIME"
            assert r_ok.json()["race"]["elevation_gain_m"] == 900.0
            assert r_ok.json()["race"]["elevation_loss_m"] == 850.0
            assert r_ok.json()["race"]["terrain"] == "TRAIL"

            # Subsequent Intervals.icu sync omitting vert/terrain preserves locally-edited course profile & goals
            db_mod.save_synced_races([RaceGoal(
                race_id="icu_race_999", name="Two Oceans", race_date=r_date,
                distance_km=56.0, priority="A", elevation_gain_m=0.0, elevation_loss_m=0.0, terrain="ROAD",
            )], db_path=db_path)
            after_sync = db_mod.get_race("icu_race_999", db_path=db_path)
            assert after_sync is not None
            assert after_sync.elevation_gain_m == 900.0
            assert after_sync.elevation_loss_m == 850.0
            assert after_sync.terrain == "TRAIL"
            assert after_sync.target_peak_km == 95.0
            assert after_sync.ambition == "TIME"
            assert after_sync.is_qualifier is True

            # Explicit non-zero upstream elevation updates the synced race
            db_mod.save_synced_races([RaceGoal(
                race_id="icu_race_999", name="Two Oceans", race_date=r_date,
                distance_km=56.0, priority="A", elevation_gain_m=1500.0, elevation_loss_m=1400.0, terrain="ROAD",
            )], db_path=db_path)
            after_upstream = db_mod.get_race("icu_race_999", db_path=db_path)
            assert after_upstream.elevation_gain_m == 1500.0
            assert after_upstream.elevation_loss_m == 1400.0
            assert after_upstream.terrain == "TRAIL"
        finally:
            db_mod.DB_PATH = orig_db


def test_save_synced_races_deduplicates_against_local_manual_races():
    import backend.database as db_mod

    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "dedup_races.db")
        init_db(db_path)
        a_date = date(2027, 4, 4)
        b_date = date(2027, 2, 12)
        other_date = date(2027, 5, 1)

        # Existing manual A race with vert + a distinct manual 5k on another date
        manual_a = RaceGoal(
            race_id="r_5361c6",
            name="Two Oceans Ultra Marathon",
            race_date=a_date,
            distance_km=56.0,
            priority="A",
            elevation_gain_m=900.0,
            elevation_loss_m=900.0,
            terrain="ROAD",
        )
        manual_5k = RaceGoal(
            race_id="r_park5k",
            name="Parkrun 5k",
            race_date=other_date,
            distance_km=5.0,
            priority="C",
        )
        save_races([manual_a, manual_5k], db_path=db_path)

        # Sync brings in the same A race without vert, a different B race, and a different 10k on other_date
        icu_a = RaceGoal(
            race_id="icu_race_147441816",
            name="Two Oceans Ultra Marathon",
            race_date=a_date,
            distance_km=56.0,
            priority="A",
            elevation_gain_m=0.0,
            elevation_loss_m=0.0,
            terrain="ROAD",
        )
        icu_b = RaceGoal(
            race_id="icu_race_147460924",
            name="Knysna Head Marathon",
            race_date=b_date,
            distance_km=43.17,
            priority="B",
            elevation_gain_m=0.0,
            elevation_loss_m=0.0,
            terrain="ROAD",
        )
        icu_10k = RaceGoal(
            race_id="icu_race_99910",
            name="Evening 10k",
            race_date=other_date,
            distance_km=10.0,
            priority="B",
        )
        db_mod.save_synced_races([icu_a, icu_b, icu_10k], db_path=db_path)

        races = db_mod.load_races(db_path=db_path)
        by_id = {r.race_id: r for r in races}
        assert "r_5361c6" in by_id
        assert "icu_race_147441816" not in by_id
        assert by_id["r_5361c6"].elevation_gain_m == 900.0
        assert by_id["r_5361c6"].elevation_loss_m == 900.0
        assert "icu_race_147460924" in by_id
        assert "r_park5k" in by_id
        assert "icu_race_99910" in by_id

        # Pre-existing stale duplicate icu_race_* row + course is cleaned up and merged onto manual race
        save_races([
            icu_a.model_copy(update={"target_peak_km": 92.0, "is_qualifier": True}),
        ], db_path=db_path)
        db_mod.save_race_course("icu_race_147441816", {"filename": "tom.gpx", "distance_km": 56.0}, db_path=db_path)
        assert db_mod.get_race("icu_race_147441816", db_path=db_path) is not None

        db_mod.save_synced_races([icu_a, icu_b, icu_10k], db_path=db_path)
        assert db_mod.get_race("icu_race_147441816", db_path=db_path) is None
        kept_a = db_mod.get_race("r_5361c6", db_path=db_path)
        assert kept_a is not None
        assert kept_a.elevation_gain_m == 900.0
        assert kept_a.elevation_loss_m == 900.0
        assert kept_a.target_peak_km == 92.0
        assert kept_a.is_qualifier is True
        assert db_mod.load_race_course("r_5361c6", db_path=db_path) is not None
        assert db_mod.load_race_course("icu_race_147441816", db_path=db_path) is None

        # Variant name ("Two Oceans 56k") on same date also does not duplicate r_5361c6
        db_mod.save_synced_races([
            icu_a.model_copy(update={"race_id": "icu_race_88888", "name": "Two Oceans 56k"}),
        ], db_path=db_path)
        assert db_mod.get_race("icu_race_88888", db_path=db_path) is None

        # Next year's edition on a different date IS imported as its own race
        next_year = icu_a.model_copy(update={"race_id": "icu_race_2028", "race_date": date(2028, 4, 8)})
        db_mod.save_synced_races([next_year], db_path=db_path)
        assert db_mod.get_race("icu_race_2028", db_path=db_path) is not None


def test_s10_scheduler_rapid_stop_start_and_digest_dedup_and_focus_cooldown():
    from datetime import datetime
    from unittest.mock import patch
    import pytest
    import backend.database as db_mod
    import backend.scheduler as sched_mod
    from backend.engine_service import expand_horizon_weeks

    # 1. Rapid stop -> start keeps a live scheduler thread running with its own Event
    cfg_bg = EngineConfig(intervals_api_key="", auto_sync_hour=5)
    try:
        sched_mod.start_background_scheduler(cfg_bg)
        sched_mod.stop_background_scheduler(timeout=2.0)
        st = sched_mod.start_background_scheduler(cfg_bg)
        assert st["running"] is True
        assert sched_mod._scheduler_thread is not None and sched_mod._scheduler_thread.is_alive()
    finally:
        sched_mod.stop_background_scheduler(timeout=2.0)
    assert sched_mod.get_scheduler_status()["running"] is False

    # 2. Shared expand_horizon_weeks covers an upcoming A-race beyond 52w
    far_race = RaceGoal(
        race_id="far_a", name="Far Ultra", race_date=date.today() + timedelta(weeks=60),
        distance_km=100.0, priority="A",
    )
    assert expand_horizon_weeks([far_race], date.today(), 52) >= 62

    # 3. Morning digest dedup across biometric retries + focus sync cooldown on failure + lock contention
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "sched_s10.db")
        orig_db = db_mod.DB_PATH
        db_mod.DB_PATH = db_path
        init_db(db_path)
        today = date(2026, 11, 25)
        save_activities([ActivityIn(
            activity_id="wx_cached", activity_date=today - timedelta(days=1),
            sport_type="Run", name="Cached Run", duration_min=45.0, distance_km=9.0,
            raw_tss=50.0, temp_c=18.0, dew_point_c=11.0, wbgt_c=16.0, wbgt_variant="shade",
        )], db_path=db_path)
        save_wellness([WellnessDay(day=today - timedelta(days=i), hrv_rmssd=62.0, rhr=49.0, sleep_hours=7.5) for i in range(1, 20)], db_path=db_path)
        try:
            # filter_activities_needing_weather skips already-stored temp/dew
            a_cached = ActivityIn(activity_id="wx_cached", activity_date=today - timedelta(days=1), sport_type="Run", name="Cached Run", duration_min=45.0, distance_km=9.0, raw_tss=50.0)
            a_new = ActivityIn(activity_id="wx_new", activity_date=today, sport_type="Run", name="New Run", duration_min=40.0, distance_km=8.0, raw_tss=44.0)
            assert [a.activity_id for a in sched_mod.filter_activities_needing_weather([a_cached, a_new], db_path=db_path)] == ["wx_new"]

            # Lock contention returns IN_PROGRESS
            with sched_mod._SCHEDULER_LOCK:
                sched_mod._last_focus_sync_ts = None
                sched_mod._focus_sync_in_progress = False
            cfg_key = EngineConfig(intervals_athlete_id="0", intervals_api_key="k", notification_webhook_url="https://ntfy.example/topic")
            with sched_mod._SYNC_PUSH_LOCK:
                res_busy = sched_mod.run_focus_delta_sync(cfg_key, now=datetime(2026, 11, 25, 10, 0), db_path=db_path)
            assert res_busy["status"] == "IN_PROGRESS"

            # Failed focus sync sets cooldown timestamp so immediate retry is THROTTLED
            class _BoomClient:
                def __init__(self, aid, key):
                    pass
                def fetch_multi_year(self, oldest, newest):
                    raise RuntimeError("network down")

            t0 = datetime(2026, 11, 25, 10, 0)
            with patch.object(sched_mod, "IntervalsClient", _BoomClient):
                with pytest.raises(RuntimeError, match="network down"):
                    sched_mod.run_focus_delta_sync(cfg_key, min_interval_sec=300, now=t0, db_path=db_path)
            res_throttled = sched_mod.run_focus_delta_sync(cfg_key, min_interval_sec=300, now=t0 + timedelta(seconds=30), db_path=db_path)
            assert res_throttled["status"] == "THROTTLED"

            # Biometric retry sends only 1 morning digest when workout signature is unchanged (even CREATED -> UPDATED)
            push_actions = iter(["CREATED", "UPDATED"])

            class _OkMorningClient:
                def __init__(self, aid, key):
                    pass
                def fetch_multi_year(self, oldest, newest):
                    return [], [WellnessDay(day=today, state_tag="NORMAL")]
                def fetch_run_pace_curves(self):
                    return []
                def fetch_run_hr_curves(self):
                    return []
                def push_daily_workout(self, *args, **kwargs):
                    return {"action": next(push_actions, "UPDATED")}

            sent_digests = []
            with patch.object(sched_mod, "IntervalsClient", _OkMorningClient), \
                 patch.object(sched_mod, "send_morning_digest_webhook", lambda *a, **kw: sent_digests.append(a)):
                sched_mod.run_morning_sync_and_push(cfg_key, now=datetime(2026, 11, 25, 5, 0))
                sched_mod.run_morning_sync_and_push(cfg_key, now=datetime(2026, 11, 25, 5, 30))
            assert len(sent_digests) == 1
        finally:
            db_mod.DB_PATH = orig_db
            with sched_mod._SCHEDULER_LOCK:
                sched_mod._last_focus_sync_ts = None
                sched_mod._focus_sync_in_progress = False


def test_guard1_engine_cfg_reads_covered_by_engine_keys():
    """Structural Guard #1: every PERSISTED_KEYS field read in engine modules must be in ENGINE_KEYS or allowlisted."""
    import ast
    from pathlib import Path
    from backend.config import ENGINE_KEYS, PERSISTED_KEYS

    # Keys read in daily_plan.py AFTER engine_service.get_engine_state() (computed live per request, never cached inside state).
    non_engine_live_keys = {
        "day_constraints",
        "max_weekly_run_hours",
        "no_race_goal",
    }
    assert "strength_completed_dates" in ENGINE_KEYS

    for rel in ("backend/engine_service.py", "backend/physiology.py", "backend/daily_plan.py"):
        tree = ast.parse(Path(rel).read_text(encoding="utf-8"))
        reads = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("cfg", "config"):
                reads.add(node.attr)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in ("cfg", "config")
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                reads.add(node.args[1].value)
        uncovered = sorted((reads & set(PERSISTED_KEYS)) - set(ENGINE_KEYS) - non_engine_live_keys)
        assert uncovered == [], f"{rel} reads persisted config keys missing from ENGINE_KEYS: {uncovered}"


def test_strength_completed_dates_bumps_engine_version(tmp_path):
    import backend.database as db_mod

    db_file = str(tmp_path / "eng_ver.db")
    orig_db = db_mod.DB_PATH
    try:
        db_mod.DB_PATH = db_file
        db_mod.init_db(db_file)
        v0 = db_mod.get_engine_version()
        db_mod.save_setting_key("strength_completed_dates", ["2026-12-25"])
        assert db_mod.get_engine_version() > v0
    finally:
        db_mod.DB_PATH = orig_db


def test_f6_webhook_ignores_proxy_and_fails_over_dual_stack(monkeypatch):
    """M-22: _post_webhook_pinned passes ProxyHandler({}) and fails over to the next validated IP on connect OSError."""
    import urllib.request
    import backend.scheduler as sched_mod

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setattr(
        sched_mod,
        "validate_webhook_url_all",
        lambda url: (urllib.parse.urlparse(url), "ntfy.example", ["93.184.216.34", "93.184.216.35"], 443),
    )

    seen_handlers = []
    attempts = []

    class _Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    class _FakeOpener:
        def __init__(self, handlers):
            self.handlers = handlers
        def open(self, req, timeout=8):
            ip = next(h._pinned_ip for h in self.handlers if hasattr(h, "_pinned_ip"))
            attempts.append(ip)
            if len(attempts) == 1:
                raise OSError("connect refused")
            return _Resp()

    def _fake_build_opener(*handlers):
        seen_handlers.append(handlers)
        return _FakeOpener(handlers)

    monkeypatch.setattr(sched_mod.urllib.request, "build_opener", _fake_build_opener)
    res = sched_mod._post_webhook_pinned("https://ntfy.example/topic", "hello", "Title", "tags")
    assert res["status"] == "SENT"
    assert attempts == ["93.184.216.34", "93.184.216.35"]
    assert any(isinstance(h, urllib.request.ProxyHandler) and h.proxies == {} for h in seen_handlers[0])
