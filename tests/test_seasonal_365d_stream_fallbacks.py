"""Issue #8: real Intervals.icu data reaches the 365d SEASONAL_365D LT1 / 186-365d LT2 stream fallbacks."""
from datetime import date, timedelta

import pytest

import backend.database as DB
from backend.config import EngineConfig
from backend.hr_zones import estimate_candidate_lt1
from backend.intervals_client import backfill_activity_streams, parse_intervals_activity
from backend.models import ActivityIn
from backend.sanitizer import sanitize_activity

TODAY = date(2026, 12, 1)


def _steady_stream(h1: float, h2: float, minutes: int = 60, speed: float = 3.0) -> dict:
    """5s-sampled constant-pace stream; HR steps from h1 to h2 at the steady-window midpoint (Pa:Hr ~ 1 - h1/h2)."""
    times = list(range(0, minutes * 60, 5))
    mid = 600 + (minutes * 60 - 600) / 2.0
    return {
        "sample_step_sec": 5,
        "time": times,
        "heartrate": [h1 if t < mid else h2 for t in times],
        "velocity_smooth": [speed] * len(times),
    }


class _StreamClient:
    def __init__(self, streams: dict):
        self.streams = streams
        self.fetched = []

    def fetch_activity_streams(self, aid):
        self.fetched.append(aid)
        return self.streams.get(aid)


def _run(aid: str, age: int, duration: float = 60.0, pa_hr=None, interval: bool = False) -> ActivityIn:
    return ActivityIn(
        activity_id=aid, activity_date=TODAY - timedelta(days=age), sport_type="Run", name="Steady Run",
        duration_min=duration, distance_km=round(duration * 0.18, 2), avg_hr=148.0, raw_tss=duration * 0.9,
        pa_hr_decoupling=pa_hr, is_interval_or_race=interval,
    )


def _stored(db_file: str) -> dict:
    return {a.activity_id: a for a in DB.load_activities(db_path=db_file)}


# ---------------------------------------------------------------- AC1: persist stream Pa:Hr

def test_backfill_persists_stream_pahr_without_overwriting_upstream(tmp_path):
    db_file = str(tmp_path / "pahr.db")
    DB.init_db(db_file)
    acts = [
        _run("missing", 20),
        _run("upstream", 25, pa_hr=3.3),
        _run("short", 30, duration=30.0),
        _run("interval", 35, interval=True),
    ]
    DB.save_activities(acts, db_path=db_file)
    stream = _steady_stream(147.0, 150.0)
    client = _StreamClient({a.activity_id: stream for a in acts})

    res = backfill_activity_streams(client, acts, db_path=db_file, max_per_sync=10, sleep_sec=0.0, today_ref=TODAY)
    assert res["fetched_ok"] == 4
    assert res["pahr_persisted"] == 1

    stored = _stored(db_file)
    assert stored["missing"].pa_hr_decoupling == pytest.approx(2.0, abs=0.3)
    assert stored["upstream"].pa_hr_decoupling == pytest.approx(3.3)
    assert stored["short"].pa_hr_decoupling is None
    assert stored["interval"].pa_hr_decoupling is None
    assert "missing" in DB.load_activity_streams(db_path=db_file)


def test_stream_save_and_pahr_persist_share_one_transaction(tmp_path):
    db_file = str(tmp_path / "txn.db")
    DB.init_db(db_file)
    DB.save_activities([_run("a1", 20)], db_path=db_file)
    bad = [
        {"activity_id": "a1", "activity_date": (TODAY - timedelta(days=20)).isoformat(), "status": "OK",
         "payload": {"heartrate": [1]}, "pa_hr_decoupling": 2.4},
        {"activity_id": "a2", "activity_date": "2026-11-11", "status": "OK", "payload": {"heartrate": [1]},
         "sample_step_sec": "not-an-int"},
    ]
    with pytest.raises(Exception):
        DB.save_activity_streams(bad, db_path=db_file)
    assert _stored(db_file)["a1"].pa_hr_decoupling is None
    assert DB.load_activity_streams(db_path=db_file) == {}


# ---------------------------------------------------------------- AC2: sync merge survival

def test_stored_pahr_survives_resync_returning_none(tmp_path):
    db_file = str(tmp_path / "merge.db")
    DB.init_db(db_file)
    DB.save_activities([_run("r1", 10, pa_hr=2.7)], db_path=db_file)
    DB.save_activities([_run("r1", 10, pa_hr=None)], db_path=db_file)
    assert _stored(db_file)["r1"].pa_hr_decoupling == pytest.approx(2.7)
    # A fresh upstream value still wins
    DB.save_activities([_run("r1", 10, pa_hr=4.1)], db_path=db_file)
    assert _stored(db_file)["r1"].pa_hr_decoupling == pytest.approx(4.1)


# ---------------------------------------------------------------- AC3: 370d retention & loading

def test_stream_retention_defaults_to_370_days_but_honors_explicit_shorter(tmp_path):
    db_file = str(tmp_path / "ret.db")
    DB.init_db(db_file)
    assert DB.STREAM_RETENTION_DAYS == 370
    rows = [
        {"activity_id": f"s{age}", "activity_date": (TODAY - timedelta(days=age)).isoformat(), "status": "OK",
         "payload": {"time": [0], "heartrate": [140]}, "fetched_date": TODAY.isoformat()}
        for age in (100, 240, 365, 380)
    ]
    DB.save_activity_streams(rows, db_path=db_file)
    assert DB.prune_old_activity_streams(db_path=db_file, today_ref=TODAY) == 1
    assert set(DB.load_activity_streams(db_path=db_file)) == {"s100", "s240", "s365"}
    assert DB.prune_old_activity_streams(keep_days=185, db_path=db_file, today_ref=TODAY) == 2
    assert set(DB.load_activity_streams(db_path=db_file)) == {"s100"}


def test_backfill_default_window_keeps_seasonal_streams(tmp_path):
    db_file = str(tmp_path / "win.db")
    DB.init_db(db_file)
    acts = [_run("old", 300)]
    client = _StreamClient({"old": _steady_stream(147.0, 150.0)})
    backfill_activity_streams(client, acts, db_path=db_file, max_per_sync=5, sleep_sec=0.0, today_ref=TODAY)
    assert client.fetched == ["old"]
    assert "old" in DB.load_activity_streams(db_path=db_file)


def test_engine_and_scheduler_load_streams_with_370_day_cutoff():
    import inspect
    import backend.engine_service as ES
    import backend.main as M
    import backend.scheduler as S

    for src in (inspect.getsource(ES), inspect.getsource(M), inspect.getsource(S)):
        assert "days=185" not in src
        assert "window_days=180" not in src
    assert "STREAM_RETENTION_DAYS" in inspect.getsource(ES)
    assert "build_today_bundle" in inspect.getsource(S)


# ---------------------------------------------------------------- AC4: prioritization

def test_backfill_prioritizes_recent_180d_runs_ahead_of_seasonal():
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        db_file = os.path.join(td, "prio.db")
        DB.init_db(db_file)
        acts = [
            _run("season_steady", 200),
            _run("season_threshold", 250, duration=30.0, interval=True),
            _run("season_tiny", 210, duration=16.0),
            _run("recent_short", 170, duration=16.0),
            _run("recent_interval", 100, duration=40.0, interval=True),
            _run("recent_steady", 150),
            _run("ancient", 400),
        ]
        client = _StreamClient({})
        res = backfill_activity_streams(client, acts, db_path=db_file, max_per_sync=3, sleep_sec=0.0, today_ref=TODAY)
        assert client.fetched == ["recent_steady", "recent_interval", "recent_short"]
        # seasonal steady + threshold remain queued; tiny seasonal and >365d runs are never candidates
        assert res["remaining_candidates"] == 2
        client.fetched.clear()
        backfill_activity_streams(client, acts, db_path=db_file, max_per_sync=10, sleep_sec=0.0, today_ref=TODAY)
        assert client.fetched == ["season_steady", "season_threshold"]


# ---------------------------------------------------------------- AC5: manual sync weather lookback

def test_manual_sync_weather_backfill_extends_to_365_days(monkeypatch):
    import backend.main as M

    seen = []

    class _Stop(Exception):
        pass

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def fetch_multi_year(self, oldest, newest):
            return ([_run("sync_wx_1", 10)], [])

    def _fake_wx(acts, cfg_snap, lookback_days=180):
        seen.append(lookback_days)
        raise _Stop()

    monkeypatch.setattr(M, "IntervalsClient", _Client)
    monkeypatch.setattr(M, "filter_activities_needing_weather", lambda acts, **kw: list(acts))
    monkeypatch.setattr(M, "maybe_backfill_activities_weather", _fake_wx)
    for days, expected in ((365, 365), (730, 365), (90, 180), (240, 240)):
        with pytest.raises(Exception):
            M.sync_from_intervals(M.IntervalsSyncRequest(api_key="k", lookback_days=days))
        assert seen[-1] == expected


# ---------------------------------------------------------------- AC6: end-to-end regression

def _icu_json(aid: str, age: int, temp=None, dew=None) -> dict:
    d = TODAY - timedelta(days=age)
    out = {
        "id": aid, "type": "Run", "name": "Easy Steady", "start_date_local": f"{d.isoformat()}T07:00:00",
        "moving_time": 3600, "distance": 10800, "average_heartrate": 149, "max_heartrate": 160,
        "total_elevation_gain": 40, "icu_training_load": 55, "decoupling": None,
    }
    if temp is not None:
        out["average_weather_temp"] = temp
        out["average_weather_dew_point"] = dew
    return out


def test_end_to_end_seasonal_runs_activate_seasonal_365d_lt1(tmp_path):
    db_file = str(tmp_path / "e2e.db")
    DB.init_db(db_file)
    raw = [
        _icu_json("i_recent", 20),
        _icu_json("i_old1", 210),
        _icu_json("i_old2", 225),
        _icu_json("i_old3", 240, temp=12.0, dew=6.0),
    ]
    acts = [parse_intervals_activity(r) for r in raw]
    assert all(a is not None and a.pa_hr_decoupling is None for a in acts)
    DB.save_activities(acts, db_path=db_file)

    streams = {
        "i_recent": _steady_stream(147.0, 150.0),
        "i_old1": _steady_stream(146.0, 149.0),
        "i_old2": _steady_stream(148.0, 151.0),
        "i_old3": _steady_stream(148.0, 158.0),  # ~6% drift in cool weather -> bracket ceiling
    }
    client = _StreamClient(streams)
    res = backfill_activity_streams(client, DB.load_activities(db_path=db_file), db_path=db_file,
                                    max_per_sync=10, sleep_sec=0.0, today_ref=TODAY)
    assert client.fetched[0] == "i_recent"
    assert res["fetched_ok"] == 4 and res["pahr_persisted"] == 4

    # Next sync: Intervals.icu still returns decoupling=None; stored values must survive
    DB.save_activities([parse_intervals_activity(r) for r in raw], db_path=db_file)
    stored = _stored(db_file)
    for aid in streams:
        assert stored[aid].pa_hr_decoupling is not None, aid
    assert stored["i_old3"].pa_hr_decoupling >= 5.0

    cfg = EngineConfig()
    san = [sanitize_activity(a, cfg) for a in DB.load_activities(db_path=db_file)]

    # Persisted values alone (no streams loaded) reach SEASONAL_365D
    lt1_persisted = estimate_candidate_lt1(san, {}, lt2_bpm=178, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=0.0)
    assert lt1_persisted["lt1_tier"] == "SEASONAL_365D"
    assert lt1_persisted["filter_diagnostics"]["seasonal_365d_included"] == 3

    # Streams retained & loaded with the 370d engine cutoff also reach SEASONAL_365D
    loaded = DB.load_activity_streams(cutoff_date=TODAY - timedelta(days=DB.STREAM_RETENTION_DAYS), db_path=db_file)
    assert set(loaded) == set(streams)
    lt1_streams = estimate_candidate_lt1(san, loaded, lt2_bpm=178, cfg=cfg, ref_date=TODAY, heat_acclimation_pct=0.0)
    assert lt1_streams["lt1_tier"] == "SEASONAL_365D"
    assert lt1_streams["status"] == "BRACKETED"
