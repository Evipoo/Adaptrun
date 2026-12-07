"""Issue #10: calibration test auto-detection hardening and background schedule clearing."""
import os
import shutil
import tempfile
from datetime import date, datetime, timedelta

from backend.config import EngineConfig
from backend.database import init_db, load_settings
from backend.hr_zones import (
    _extract_lthr_30m_final20_hr,
    detect_completed_calibration_tests,
    estimate_candidate_lt1,
    sanitize_hr_stream,
    should_clear_scheduled_calibration_test,
)
from backend.intervals_client import parse_intervals_activity
from backend.models import ActivityIn, SanitizedActivity


def _san(act_id, day, name, duration_min=55.0, avg_hr=150.0, pa_hr=2.0, is_interval=False):
    return SanitizedActivity(
        activity_id=act_id, activity_date=day, sport_type="Run", name=name,
        duration_min=duration_min, distance_km=10.0, elevation_gain_m=40.0, elevation_loss_m=40.0,
        avg_hr=avg_hr, max_hr=avg_hr + 10, pa_hr_decoupling=pa_hr, pa_hr_valid=True,
        is_interval_or_race=is_interval, temp_c=10.0, dew_point_c=3.0,
        raw_tss=60.0, sanitized_tss=60.0,
    )


# ---------------------------------------------------------------- 1795s LTHR extraction

def _lthr_block_with_spike():
    # Exactly a 30m test block: 10m @ 166 then 20m @ 178, one out-of-range 5s optical spike bucket
    times = list(range(0, 1800, 5))
    hrs = [166.0 if t < 600 else 178.0 for t in times]
    hrs[150] = 245.0  # scrubbed (> 230 bpm)
    return {"time": times, "heartrate": hrs}


def test_lthr_final20_extracts_from_1795s_clean_segment():
    stream = _lthr_block_with_spike()
    san = sanitize_hr_stream(stream)
    clean = sum(d for h, d in zip(san["heartrate"], san["dt"]) if h is not None and d > 0)
    assert 1750.0 <= clean < 1800.0
    hr = _extract_lthr_30m_final20_hr(stream)
    assert hr is not None and abs(hr - 178.0) < 0.5


def test_lthr_1795s_test_detected_from_stream_not_avg_hr():
    today = date(2026, 11, 20)
    act = _san("lthr_1795", today, "[AdaptRun] 30m LTHR Calibration Test", duration_min=45.0, avg_hr=160.0, is_interval=True)
    det = detect_completed_calibration_tests([act], {"lthr_1795": _lthr_block_with_spike()})
    assert len(det) == 1 and det[0]["lt2_bpm"] == 178


# ---------------------------------------------------------------- 80m AeT 15m/5m trimming

def _aet_stream(wu_sec, steady_sec, cd_sec, wu_hr=110.0, steady_hr=145.0, cd_hr=112.0):
    times, hrs, vel = [], [], []
    total = wu_sec + steady_sec + cd_sec
    for t in range(0, total, 5):
        times.append(t)
        if t < wu_sec:
            hrs.append(wu_hr)
        elif t < wu_sec + steady_sec:
            hrs.append(steady_hr)
        else:
            hrs.append(cd_hr)
        vel.append(3.0)
    return {"time": times, "heartrate": hrs, "velocity_smooth": vel, "grade_smooth": [0.0] * len(times)}


def test_full_protocol_aet_trims_15m_warmup_and_5m_cooldown():
    today = date(2026, 11, 20)
    act = _san("aet_full", today, "[AdaptRun] 60m AeT Drift Test", duration_min=80.0, avg_hr=140.0, pa_hr=None)
    det = detect_completed_calibration_tests([act], {"aet_full": _aet_stream(900, 3600, 300)})
    assert len(det) == 1
    assert det[0]["test_type"] == "AET_DRIFT_60M"
    assert det[0]["lt1_bpm"] == 145
    assert abs(det[0]["drift_pct"]) < 0.5


def test_standalone_60m_aet_keeps_10m_warmup_trim():
    today = date(2026, 11, 20)
    act = _san("aet_solo", today, "AeT Drift Test", duration_min=62.0, avg_hr=142.0, pa_hr=None)
    det = detect_completed_calibration_tests([act], {"aet_solo": _aet_stream(600, 3120, 0)})
    assert len(det) == 1 and det[0]["lt1_bpm"] == 145


# ---------------------------------------------------------------- LTHR quality classification & LT1 exclusion

def test_lthr_calibration_test_parses_as_quality_on_ingestion():
    act = parse_intervals_activity({
        "id": "i900", "start_date_local": "2026-11-20T07:00:00", "type": "Run",
        "name": "[AdaptRun] 30m LTHR Calibration Test", "moving_time": 3300, "distance": 11000,
        "average_heartrate": 165,
    })
    assert act is not None and act.is_interval_or_race is True
    aet = parse_intervals_activity({
        "id": "i901", "start_date_local": "2026-11-21T07:00:00", "type": "Run",
        "name": "[AdaptRun] 60m AeT Drift Test", "moving_time": 4800, "distance": 14000,
        "average_heartrate": 145,
    })
    assert aet is not None and aet.is_interval_or_race is False


def test_lt1_collection_excludes_already_synced_lthr_tests():
    today = date(2026, 11, 20)
    leak = _san("lthr_old", today - timedelta(days=3), "[AdaptRun] 30m LTHR Calibration Test",
                duration_min=55.0, avg_hr=172.0, pa_hr=1.0, is_interval=False)
    res = estimate_candidate_lt1([leak], None, 180, EngineConfig(), ref_date=today, heat_acclimation_pct=0.0)
    diag = res["filter_diagnostics"]
    assert diag["excluded_interval_or_flag"] == 1
    assert diag["qualified_count"] == 0
    assert all("LTHR" not in (r.get("name") or "") for r in res.get("supporting_runs") or [])


# ---------------------------------------------------------------- schedule clearing

def test_should_clear_scheduled_calibration_test_rules():
    today = date(2026, 11, 20)
    sched = {"test_type": "LTHR_30M", "scheduled_date": "2026-11-22", "created_at": "2026-11-18"}
    easy = ActivityIn(activity_id="e", activity_date=today, name="Easy Run", duration_min=40.0)
    assert should_clear_scheduled_calibration_test(sched, [easy], today) is False
    assert should_clear_scheduled_calibration_test(None, [easy], today) is False
    done = ActivityIn(activity_id="d", activity_date=date(2026, 11, 22),
                      name="[AdaptRun] 30m LTHR Calibration Test", duration_min=55.0)
    assert should_clear_scheduled_calibration_test(sched, [done], date(2026, 11, 22)) is True
    assert should_clear_scheduled_calibration_test(sched, [], date(2026, 11, 23)) is True


def test_focus_sync_clears_completed_calibration_schedule():
    import backend.scheduler as sched_mod

    tmp_dir = tempfile.mkdtemp(prefix="adaptrun_cal_focus_")
    db_path = os.path.join(tmp_dir, "focus.db")
    orig_client_cls = sched_mod.IntervalsClient
    today = date.today()

    class FakeClient:
        def __init__(self, aid, key):
            pass

        def fetch_multi_year(self, oldest, newest):
            return (
                [ActivityIn(activity_id="icu_cal", activity_date=today, sport_type="Run",
                            name="[AdaptRun] 30m LTHR Calibration Test", duration_min=55.0,
                            distance_km=11.0, raw_tss=70.0, avg_hr=165.0, temp_c=10.0, dew_point_c=3.0)],
                [],
            )

    try:
        init_db(db_path)
        sched_mod.IntervalsClient = FakeClient
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
        cfg = EngineConfig(intervals_athlete_id="0", intervals_api_key="k", weather_enabled=False)
        cfg.scheduled_calibration_test = {
            "test_type": "LTHR_30M", "scheduled_date": today.isoformat(), "created_at": today.isoformat(),
        }
        now = datetime.combine(today, datetime.min.time()).replace(hour=18)
        res = sched_mod.run_focus_delta_sync(cfg, lookback_days=3, min_interval_sec=0, now=now, db_path=db_path)
        assert res["status"] == "SYNCED"
        assert cfg.scheduled_calibration_test is None
        persisted = load_settings(db_path=db_path) or {}
        assert persisted.get("scheduled_calibration_test") is None
    finally:
        sched_mod.IntervalsClient = orig_client_cls
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_focus_sync_clears_expired_calibration_schedule():
    import backend.scheduler as sched_mod

    tmp_dir = tempfile.mkdtemp(prefix="adaptrun_cal_focus_exp_")
    db_path = os.path.join(tmp_dir, "focus.db")
    orig_client_cls = sched_mod.IntervalsClient
    today = date.today()

    class FakeClient:
        def __init__(self, aid, key):
            pass

        def fetch_multi_year(self, oldest, newest):
            return ([], [])

    try:
        init_db(db_path)
        sched_mod.IntervalsClient = FakeClient
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
        cfg = EngineConfig(intervals_athlete_id="0", intervals_api_key="k", weather_enabled=False)
        past = (today - timedelta(days=2)).isoformat()
        cfg.scheduled_calibration_test = {"test_type": "AET_DRIFT_60M", "scheduled_date": past, "created_at": past}
        now = datetime.combine(today, datetime.min.time()).replace(hour=18)
        sched_mod.run_focus_delta_sync(cfg, lookback_days=3, min_interval_sec=0, now=now, db_path=db_path)
        assert cfg.scheduled_calibration_test is None
    finally:
        sched_mod.IntervalsClient = orig_client_cls
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
        shutil.rmtree(tmp_dir, ignore_errors=True)
