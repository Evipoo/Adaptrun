"""
Issue #13: telemetry pipeline & HR profile boundary edge cases.

1. HR channel selection + 1 Hz scrubbing before 5s compaction (bucket median HR).
2. Sustained 15s Max HR on Garmin Smart Recording (>= 6s step) streams.
3. Background focus/morning sync never retry cached UNAVAILABLE streams; manual sync keeps recovery retry.
4. Non-inverted Zone 2 under extreme resting HR; wellness RHR bounded to 25-120 bpm.
5. Logged HR test anchor `max_hr_bpm` feeds sustained Max HR.
6. Intervals.icu HR profile prefers exact `Run` sportSettings over TrailRun/VirtualRun.
"""
from datetime import date, datetime, timedelta

import pytest

import backend.database as DB
from backend.config import EngineConfig
from backend.hr_zones import (
    build_empirical_lt1_lt2_zones,
    compute_stream_sustained_max_hr,
    compute_sustained_max_hr,
)
from backend.intervals_client import (
    backfill_activity_streams,
    compact_activity_stream,
    parse_activity_streams_response,
    parse_athlete_hr_profile,
    parse_intervals_wellness_row,
)
from backend.models import ActivityIn

TODAY = date(2026, 7, 20)


# --- 1. HR channel selection & pre-compaction scrubbing ----------------------------------------

def test_stream_parser_falls_back_to_fixed_heartrate_when_raw_heartrate_empty():
    parsed = parse_activity_streams_response([
        {"type": "time", "data": list(range(120))},
        {"type": "heartrate", "data": [None] * 120},
        {"type": "fixed_heartrate", "data": [146.0] * 120},
    ])
    assert parsed is not None
    assert parsed["heartrate"][0] == pytest.approx(146.0)


def test_stream_parser_prefers_fixed_heartrate_and_skips_non_physiological_channels():
    # fixed_heartrate first when valid
    parsed = parse_activity_streams_response({
        "time": list(range(60)),
        "heartrate": [150.0] * 60,
        "fixed_heartrate": [140.0] * 60,
    })
    assert parsed["heartrate"][0] == pytest.approx(140.0)

    # A channel full of sub-60 garbage (e.g. 40 bpm) is not "valid physiological" -> next alias wins
    parsed2 = parse_activity_streams_response({
        "time": list(range(60)),
        "fixed_heartrate": [40.0] * 60,
        "heartrate": [152.0] * 60,
    })
    assert parsed2 is not None
    assert parsed2["heartrate"][0] == pytest.approx(152.0)

    # Out-of-range 1 Hz values (> 230) are scrubbed at ingestion
    hr = [150.0] * 60
    hr[10] = 235.0
    parsed3 = parse_activity_streams_response({"time": list(range(60)), "heartrate": hr})
    assert parsed3["heartrate"][10] is None

    # < 30 valid physiological samples in every channel -> no stream
    assert parse_activity_streams_response({"time": list(range(60)), "heartrate": [45.0] * 60}) is None


def test_compaction_scrubs_one_hz_spikes_before_bucketing():
    n = 1200
    hr = [150.0] * n
    # 3s optical spike (+40 bpm) returning to baseline inside one 5s bucket
    for i in (601, 602, 603):
        hr[i] = 192.0
    # out-of-range single value
    hr[302] = 250.0
    stream = {"time": list(range(n)), "heartrate": hr}
    out = compact_activity_stream(stream, target_step_sec=5)
    assert out["sample_step_sec"] == 5
    assert len(out["time"]) == 240
    assert max(h for h in out["heartrate"] if h is not None) == pytest.approx(150.0)


def test_compaction_uses_bucket_median_hr():
    n = 1000
    hr = []
    for i in range(n):
        hr.append(160.0 if i % 5 == 0 else 150.0)  # one +10 bpm (not a spike) sample per bucket
    out = compact_activity_stream({"time": list(range(n)), "heartrate": hr}, target_step_sec=5)
    assert out["heartrate"][0] == pytest.approx(150.0)


def test_compaction_keeps_genuine_sustained_hr_rise():
    n = 1200
    hr = [140.0] * 600 + [172.0] * 600  # sustained step change (does not return within 10s)
    out = compact_activity_stream({"time": list(range(n)), "heartrate": hr}, target_step_sec=5)
    assert out["heartrate"][-1] == pytest.approx(172.0)
    assert out["heartrate"][121] == pytest.approx(172.0)


# --- 2. Smart Recording sustained 15s Max HR ---------------------------------------------------

def test_sustained_max_hr_on_smart_recording_8s_stream():
    times = list(range(0, 8 * 300, 8))
    hr = [150.0] * len(times)
    hr[100] = 186.0
    hr[101] = 186.0  # 2 samples x 8s = 16s >= 15s
    pk = compute_stream_sustained_max_hr({"time": times, "heartrate": hr})
    assert pk is not None
    assert pk == pytest.approx(186.0, abs=1.0)


def test_sustained_max_hr_keeps_three_sample_floor_on_1s_and_5s_streams():
    # 5s stream: 2 high samples (10s) can't make a 15s peak; must not exceed baseline much
    times5 = list(range(0, 5 * 300, 5))
    hr5 = [150.0] * len(times5)
    hr5[100] = 180.0
    hr5[101] = 180.0
    pk5 = compute_stream_sustained_max_hr({"time": times5, "heartrate": hr5})
    assert pk5 is not None and pk5 < 175.0

    times1 = list(range(600))
    hr1 = [150.0] * 600
    pk1 = compute_stream_sustained_max_hr({"time": times1, "heartrate": hr1})
    assert pk1 == pytest.approx(150.0)


# --- 3. UNAVAILABLE stream retry policy --------------------------------------------------------

def _unavailable_db(tmp_path, name):
    db_file = str(tmp_path / name)
    DB.init_db(db_file)
    DB.save_activities([
        ActivityIn(activity_id="no_hr", activity_date=TODAY - timedelta(days=5), sport_type="Run",
                   name="Steady", duration_min=50.0, distance_km=9.0, raw_tss=45.0),
    ], db_path=db_file)
    DB.save_activity_streams([{
        "activity_id": "no_hr",
        "activity_date": (TODAY - timedelta(days=5)).isoformat(),
        "status": "UNAVAILABLE",
        "sample_step_sec": 1,
        "payload": {},
        "fetched_date": TODAY.isoformat(),
    }], db_path=db_file)
    return db_file


def test_focus_sync_does_not_refetch_unavailable_streams_on_hr_less_account(tmp_path):
    import backend.scheduler as sched_mod

    db_file = _unavailable_db(tmp_path, "focus.db")
    fetched = []

    class _Client:
        def __init__(self, aid, key):
            pass

        def fetch_multi_year(self, oldest, newest):
            return ([], [])

        def fetch_run_hr_curves(self):
            return []

        def fetch_activity_streams(self, aid):
            fetched.append(aid)
            return None

    orig = sched_mod.IntervalsClient
    try:
        sched_mod.IntervalsClient = _Client
        for k in range(2):
            with sched_mod._SCHEDULER_LOCK:
                sched_mod._last_focus_sync_ts = None
                sched_mod._focus_sync_in_progress = False
            sched_mod.run_focus_delta_sync(
                EngineConfig(intervals_athlete_id="i1", intervals_api_key="secret"),
                lookback_days=3,
                min_interval_sec=300,
                now=datetime(2026, 7, 20, 9, 0, 0) + timedelta(minutes=6 * k),
                db_path=db_file,
            )
    finally:
        sched_mod.IntervalsClient = orig
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
    assert fetched == []


def test_morning_sync_backfill_does_not_retry_unavailable(monkeypatch):
    import backend.scheduler as S

    seen = {}

    class _Stop(Exception):
        pass

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def fetch_multi_year(self, *a, **kw):
            return [], []

        def fetch_activity_streams(self, aid):
            return None

    def _spy(*a, **kw):
        seen.update(kw)
        raise _Stop()

    monkeypatch.setattr(S, "IntervalsClient", _Client)
    monkeypatch.setattr(S, "maybe_backfill_activities_weather", lambda *a, **kw: None)
    for fn in ("save_activities", "save_wellness", "add_system_log"):
        monkeypatch.setattr(S, fn, lambda *a, **kw: None)
    monkeypatch.setattr(S, "load_activities", lambda *a, **kw: [])
    monkeypatch.setattr(S, "fetch_hr_curves_logged", lambda *a, **kw: [])
    monkeypatch.setattr(S, "backfill_activity_streams", _spy)
    import backend.engine_service as ES
    monkeypatch.setattr(ES, "load_pace_curve_points", lambda *a, **kw: (_ for _ in ()).throw(_Stop()))
    import copy
    state_backup = copy.deepcopy(S._scheduler_state)
    try:
        S._run_morning_sync_and_push_locked(EngineConfig(intervals_api_key="k", intervals_athlete_id="i1", sync_intervals_races=False))
    except _Stop:
        pass
    finally:
        S._scheduler_state.clear()
        S._scheduler_state.update(state_backup)
    assert seen, "morning sync must run stream backfill"
    assert seen.get("retry_unavailable_if_empty", False) is False


def test_manual_sync_keeps_unavailable_recovery_retry(monkeypatch):
    import backend.main as M

    seen = {}

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def fetch_multi_year(self, *a, **kw):
            return [], []

        def fetch_run_pace_curves(self):
            return []

    def _spy(*a, **kw):
        seen.update(kw)
        return {"fetched_ok": 0, "marked_unavailable": 0, "errors": 0, "rate_limited": False,
                "last_error": None, "remaining_candidates": 0}

    monkeypatch.setattr(M, "IntervalsClient", _Client)
    monkeypatch.setattr(M, "maybe_backfill_activities_weather", lambda *a, **kw: None)
    monkeypatch.setattr(M, "save_activities", lambda *a, **kw: 0)
    monkeypatch.setattr(M, "save_wellness", lambda *a, **kw: 0)
    monkeypatch.setattr(M, "fetch_hr_curves_logged", lambda *a, **kw: [])
    monkeypatch.setattr(M, "load_activities", lambda *a, **kw: [])
    monkeypatch.setattr(M, "backfill_activity_streams", _spy)
    try:
        M.sync_from_intervals(M.IntervalsSyncRequest(api_key="k", athlete_id="i1", lookback_days=7))
    except Exception:
        pass
    assert seen.get("retry_unavailable_if_empty") is True


def test_backfill_retry_flag_semantics(tmp_path):
    db_file = _unavailable_db(tmp_path, "flag.db")
    acts = DB.load_activities(db_path=db_file)
    fetched = []

    class _C:
        def fetch_activity_streams(self, aid):
            fetched.append(aid)
            return None

    backfill_activity_streams(_C(), acts, db_path=db_file, sleep_sec=0.0, today_ref=TODAY)
    assert fetched == []
    backfill_activity_streams(_C(), acts, db_path=db_file, sleep_sec=0.0, today_ref=TODAY, retry_unavailable_if_empty=True)
    assert fetched == ["no_hr"]


# --- 4. Extreme resting HR -----------------------------------------------------------------------

@pytest.mark.parametrize("rhr", [25.0, 48.0, 90.0, 110.0, 120.0, 160.0])
@pytest.mark.parametrize("lt1,lt2", [(100, 125), (150, 175), (85, 120)])
def test_empirical_zones_never_invert_z2_under_extreme_rhr(rhr, lt1, lt2):
    zones = build_empirical_lt1_lt2_zones(lt1, lt2, 190, rhr)
    for z in zones:
        assert z["hr_min"] <= z["hr_max"], (z, rhr)
    for a, b in zip(zones, zones[1:]):
        assert b["hr_min"] == a["hr_max"] + 1
    z2 = zones[1]
    assert z2["hr_max"] - z2["hr_min"] >= 1


def test_wellness_rhr_bounded_25_to_120():
    def _rhr(v):
        w = parse_intervals_wellness_row({"id": "2026-07-01", "restingHR": v})
        return w.rhr if w else None

    assert _rhr(48) == pytest.approx(48.0)
    assert _rhr(25) == pytest.approx(25.0)
    assert _rhr(120) == pytest.approx(120.0)
    assert _rhr(24) is None
    assert _rhr(121) is None
    assert _rhr(250) is None


# --- 5. Test anchor Max HR -----------------------------------------------------------------------

def test_logged_anchor_max_hr_contributes_to_sustained_max_hr():
    cfg = EngineConfig(max_hr_default=185, hr_test_anchors=[{
        "test_date": "2026-06-01", "test_type": "LAB_LACTATE", "lt1_bpm": 150, "lt2_bpm": 176, "max_hr_bpm": 199,
    }])
    assert cfg.hr_test_anchors[0]["max_hr_bpm"] == 199
    mx, src = compute_sustained_max_hr([], {}, [], cfg)
    assert (mx, src) == (199, "TEST_ANCHOR")

    # Out-of-range anchor Max HR ignored
    cfg_bad = EngineConfig(max_hr_default=185, hr_test_anchors=[{
        "test_date": "2026-06-01", "test_type": "LAB_LACTATE", "lt2_bpm": 176, "max_hr_bpm": 260,
    }])
    assert compute_sustained_max_hr([], {}, [], cfg_bad) == (185, "CONFIG_DEFAULT")


# --- 6. HR profile Run precedence ----------------------------------------------------------------

def test_hr_profile_prefers_exact_run_sport_settings():
    prof = parse_athlete_hr_profile({
        "sportSettings": [
            {"id": 11, "types": ["TrailRun"], "lthr": 165, "max_hr": 188, "hr_zones": [130, 150, 160, 168, 188]},
            {"id": 12, "types": ["VirtualRun"], "lthr": 166, "max_hr": 189},
            {"id": 13, "types": ["Run"], "lthr": 172, "max_hr": 195, "hr_zones": [135, 155, 165, 175, 195]},
        ]
    })
    assert prof["run_sport_settings_id"] == "13"
    assert prof["lthr"] == 172
    assert prof["max_hr"] == 195
    assert prof["intervals_hr_zones"] == [135, 155, 165, 175, 195]

    # Combined Run+TrailRun entry still counts as exact Run
    prof_combo = parse_athlete_hr_profile({
        "sportSettings": [
            {"id": 21, "types": ["TrailRun"], "lthr": 160},
            {"id": 22, "types": ["Run", "TrailRun"], "lthr": 170},
        ]
    })
    assert prof_combo["run_sport_settings_id"] == "22"

    # Only TrailRun available -> still used
    prof_trail = parse_athlete_hr_profile({"sportSettings": [{"id": 31, "types": ["TrailRun"], "lthr": 168}]})
    assert prof_trail["run_sport_settings_id"] == "31"
    assert prof_trail["lthr"] == 168


# --- 7. S8 M-22: UNAVAILABLE TTL, 5xx retry cap, and flush-every-5 --------------------------------

def test_s8_unavailable_ttl_expires_after_14_days(tmp_path):
    db_file = str(tmp_path / "ttl.db")
    DB.init_db(db_file)
    DB.save_activity_streams([{
        "activity_id": "stale_unavail",
        "activity_date": (TODAY - timedelta(days=20)).isoformat(),
        "status": "UNAVAILABLE",
        "sample_step_sec": 1,
        "payload": {},
        "fetched_date": (TODAY - timedelta(days=15)).isoformat(),
    }], db_path=db_file)
    acts = [ActivityIn(
        activity_id="stale_unavail", activity_date=TODAY - timedelta(days=20),
        sport_type="Run", name="Steady", duration_min=50.0, distance_km=9.0,
    )]
    fetched = []

    class _C:
        def fetch_activity_streams(self, aid):
            fetched.append(aid)
            return None

    backfill_activity_streams(_C(), acts, db_path=db_file, sleep_sec=0.0, today_ref=TODAY)
    assert fetched == ["stale_unavail"]


def test_s8_5xx_stream_hits_retry_cap_and_flushes_every_5(tmp_path):
    from backend.intervals_client import IntervalsAPIError

    db_file = str(tmp_path / "err_cap.db")
    DB.init_db(db_file)
    bad_act = ActivityIn(
        activity_id="bad_500", activity_date=TODAY - timedelta(days=1),
        sport_type="Run", name="Boom", duration_min=50.0, distance_km=9.0,
    )
    calls = []

    class _BadClient:
        def fetch_activity_streams(self, aid):
            calls.append(aid)
            raise IntervalsAPIError("Internal Server Error", status_code=500)

    for _ in range(5):
        backfill_activity_streams(_BadClient(), [bad_act], db_path=db_file, sleep_sec=0.0, today_ref=TODAY)
    # Stopped after STREAM_ERROR_MAX_RETRIES (3) instead of stalling forever
    assert len(calls) == DB.STREAM_ERROR_MAX_RETRIES
    assert "bad_500" in DB.load_cached_stream_ids(db_path=db_file, today_ref=TODAY)

    # Flush every 5 streams
    ok_acts = [
        ActivityIn(
            activity_id=f"ok_{i}", activity_date=TODAY - timedelta(days=i + 1),
            sport_type="Run", name=f"Run {i}", duration_min=50.0, distance_km=9.0,
        )
        for i in range(12)
    ]
    save_batch_sizes = []
    orig_save = DB.save_activity_streams

    def _spy_save(items, db_path=None):
        save_batch_sizes.append(len(items))
        return orig_save(items, db_path=db_path)

    class _OkClient:
        def fetch_activity_streams(self, aid):
            return {"time": list(range(60)), "heartrate": [145.0] * 60, "sample_step_sec": 1}

    DB.save_activity_streams = _spy_save
    try:
        res = backfill_activity_streams(_OkClient(), ok_acts, db_path=db_file, max_per_sync=12, sleep_sec=0.0, today_ref=TODAY)
    finally:
        DB.save_activity_streams = orig_save
    assert res["fetched_ok"] == 12
    assert save_batch_sizes == [5, 5, 2]
