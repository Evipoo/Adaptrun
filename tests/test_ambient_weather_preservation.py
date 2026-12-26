"""Issue #6: ambient weather survives focus-sync, run-hour backfill, strict unknown-weather LT1 drift gating."""
import json
import os
import shutil
import tempfile
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest

from backend.config import EngineConfig
from backend.database import init_db, load_activities, save_activities
from backend.hr_zones import estimate_candidate_lt1
from backend.intervals_client import parse_activities_csv, parse_intervals_activity
from backend.models import ActivityIn, SanitizedActivity
from backend import weather
from backend.weather import backfill_activities_ambient_weather


class _FakeResp:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _archive_payload(day: date, temps_by_hour: dict, dews_by_hour: dict) -> dict:
    times, temps, dews = [], [], []
    for hr in range(24):
        times.append(f"{day.isoformat()}T{hr:02d}:00")
        temps.append(temps_by_hour.get(hr, 10.0))
        dews.append(dews_by_hour.get(hr, 5.0))
    return {"hourly": {"time": times, "temperature_2m": temps, "dew_point_2m": dews}}


# ---------------------------------------------------------------- start hour extraction

def test_parse_intervals_activity_captures_local_start_hour():
    base = {"id": "i1", "type": "Run", "moving_time": 3000, "distance": 10000}
    act = parse_intervals_activity({**base, "start_date_local": "2026-11-20T17:42:10"})
    assert act is not None and act.start_hour == 17

    act_midnight = parse_intervals_activity({**base, "start_date_local": "2026-11-20T00:05:00"})
    assert act_midnight.start_hour == 0

    act_date_only = parse_intervals_activity({**base, "start_date_local": "2026-11-20"})
    assert act_date_only is not None and act_date_only.start_hour is None

    csv_acts = parse_activities_csv(
        "start_date_local,type,name,moving_time,distance\n2026-11-20T06:30:00,Run,Dawn Run,3000,10000\n"
    )
    assert csv_acts and csv_acts[0].start_hour == 6


def test_legacy_stored_rows_without_start_hour_still_load():
    legacy = ActivityIn.model_validate_json(
        json.dumps({"activity_id": "old", "activity_date": "2026-01-01", "duration_min": 40.0})
    )
    assert legacy.start_hour is None


# ---------------------------------------------------------------- upsert preservation

def test_upsert_preserves_stored_ambient_weather_and_start_hour_when_incoming_omits_them():
    tmp_dir = tempfile.mkdtemp(prefix="adaptrun_wx_upsert_")
    db_path = os.path.join(tmp_dir, "wx.db")
    try:
        init_db(db_path)
        day = date(2026, 11, 20)
        stored = ActivityIn(activity_id="icu_1", activity_date=day, name="Easy", duration_min=50.0, distance_km=9.0,
                            temp_c=14.2, dew_point_c=8.1, start_hour=17)
        save_activities([stored], db_path=db_path)

        incoming = ActivityIn(activity_id="icu_1", activity_date=day, name="Easy", duration_min=50.0, distance_km=9.0)
        save_activities([incoming], db_path=db_path)
        got = {a.activity_id: a for a in load_activities(db_path)}["icu_1"]
        assert got.temp_c == 14.2 and got.dew_point_c == 8.1 and got.start_hour == 17

        # Incoming device-recorded values still win over stored ones
        incoming2 = ActivityIn(activity_id="icu_1", activity_date=day, name="Easy", duration_min=50.0, distance_km=9.0,
                               temp_c=20.0, dew_point_c=11.0, start_hour=18)
        save_activities([incoming2], db_path=db_path)
        got2 = {a.activity_id: a for a in load_activities(db_path)}["icu_1"]
        assert got2.temp_c == 20.0 and got2.dew_point_c == 11.0 and got2.start_hour == 18
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------- Open-Meteo run-hour lookup

def test_backfill_queries_actual_run_hour_before_preferred_hour():
    day = date.today() - timedelta(days=5)
    payload = _archive_payload(day, {6: 4.0, 18: 21.0}, {6: 1.0, 18: 13.0})
    evening = ActivityIn(activity_id="pm", activity_date=day, name="Evening Run", duration_min=50.0, start_hour=18)
    legacy = ActivityIn(activity_id="leg", activity_date=day, name="Morning Run", duration_min=50.0)
    urls = []

    def _fake_urlopen(req, timeout=10):
        urls.append(getattr(req, "full_url", str(req)))
        return _FakeResp(payload)

    with patch("backend.weather.urllib.request.urlopen", side_effect=_fake_urlopen):
        n = backfill_activities_ambient_weather([evening, legacy], 45.0, -73.0, default_hour=6)
    assert n == 2
    assert (evening.temp_c, evening.dew_point_c) == (21.0, 13.0)
    assert (legacy.temp_c, legacy.dew_point_c) == (4.0, 1.0)
    assert len(urls) == 1
    assert "/v1/forecast" in urls[0] and "past_days=7" in urls[0]
    assert "shortwave_radiation" in urls[0] and "wind_speed_10m" in urls[0]


def test_backfill_splits_recent_vs_archive_uses_start_coords_and_duration_weights():
    from types import SimpleNamespace
    from backend.weather import compute_wbgt_outdoor_c, compute_window_wbgt_stats

    today = date.today()
    recent_day = today - timedelta(days=2)
    old_day = today - timedelta(days=20)
    urls = []

    def _mk_payload(day, temps, dews, rads, winds_kph):
        times = [f"{day.isoformat()}T{hr:02d}:00" for hr in range(24)]
        return {
            "hourly": {
                "time": times,
                "temperature_2m": [temps.get(hr, 18.0) for hr in range(24)],
                "dew_point_2m": [dews.get(hr, 10.0) for hr in range(24)],
                "shortwave_radiation": [rads.get(hr, 0.0) for hr in range(24)],
                "wind_speed_10m": [winds_kph.get(hr, 7.2) for hr in range(24)],
            }
        }

    def _fake_urlopen(req, timeout=10):
        u = getattr(req, "full_url", str(req))
        urls.append(u)
        if "/v1/forecast" in u:
            return _FakeResp(_mk_payload(recent_day, {10: 24.0, 11: 28.0}, {10: 14.0, 11: 16.0}, {10: 600.0, 11: 800.0}, {10: 7.2, 11: 7.2}))
        return _FakeResp(_mk_payload(old_day, {6: 12.0}, {6: 6.0}, {6: 0.0}, {6: 10.8}))

    recent_act = SimpleNamespace(
        activity_id="r2d", activity_date=recent_day, sport_type="Run", name="Sunny Long",
        start_hour=10, duration_min=90.0, temp_c=None, dew_point_c=None,
        start_lat=-34.1234, start_lon=18.5678,
    )
    old_act = SimpleNamespace(
        activity_id="old20d", activity_date=old_day, sport_type="Run", name="Dawn Easy",
        start_hour=6, duration_min=45.0, temp_c=None, dew_point_c=None,
    )
    with patch("backend.weather.urllib.request.urlopen", side_effect=_fake_urlopen):
        n = backfill_activities_ambient_weather([recent_act, old_act], 45.0, -73.0, default_hour=6)

    assert n == 2
    assert any("/v1/forecast" in u and "latitude=-34.1234" in u and "past_days=7" in u for u in urls)
    assert any("archive-api.open-meteo.com/v1/archive" in u and "latitude=45.0" in u for u in urls)
    # 60m at 24°C + 30m at 28°C -> weighted mean 25.3°C
    assert recent_act.temp_c == round((24.0 * 60 + 28.0 * 30) / 90.0, 1)
    assert recent_act.wbgt_variant == "solar"
    w10 = compute_wbgt_outdoor_c(24.0, 14.0, 600.0, 2.0)
    w11 = compute_wbgt_outdoor_c(28.0, 16.0, 800.0, 2.0)
    assert recent_act.wbgt_c == round((w10 * 60 + w11 * 30) / 90.0, 1)
    assert recent_act.wbgt_max_c == max(w10, w11)
    assert old_act.wbgt_variant == "shade"
    assert compute_window_wbgt_stats({}, recent_day, 10, 60.0) is None


# ---------------------------------------------------------------- focus-sync

def test_focus_sync_backfills_new_outdoor_runs_and_preserves_weather_with_changed_false():
    import backend.scheduler as sched_mod

    tmp_dir = tempfile.mkdtemp(prefix="adaptrun_wx_focus_")
    db_path = os.path.join(tmp_dir, "focus.db")
    orig_client_cls = sched_mod.IntervalsClient
    today = date.today()
    run_day = today - timedelta(days=1)
    url_calls = []
    payload = _archive_payload(run_day, {7: 9.0, 17: 16.0}, {7: 3.0, 17: 9.0})

    def _fake_urlopen(req, timeout=10):
        url_calls.append(getattr(req, "full_url", str(req)))
        return _FakeResp(payload)

    class FakeClient:
        def __init__(self, aid, key):
            pass

        def fetch_multi_year(self, oldest, newest):
            # Intervals.icu omits weather for this run on every pull
            return (
                [ActivityIn(activity_id="icu_pm", activity_date=run_day, sport_type="Run", name="After-Work Run",
                            duration_min=50.0, distance_km=10.0, raw_tss=50.0, start_hour=17)],
                [],
            )

    try:
        init_db(db_path)
        sched_mod.IntervalsClient = FakeClient
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False

        cfg = EngineConfig(intervals_athlete_id="0", intervals_api_key="k", weather_enabled=True,
                           weather_lat=45.5, weather_lon=-73.6, preferred_run_hour=7)
        t0 = datetime.combine(today, datetime.min.time()).replace(hour=19)
        with patch("backend.weather.urllib.request.urlopen", side_effect=_fake_urlopen):
            r1 = sched_mod.run_focus_delta_sync(cfg, lookback_days=3, min_interval_sec=300, now=t0, db_path=db_path)
            assert r1["status"] == "SYNCED" and r1["changed"] is True
            got = {a.activity_id: a for a in load_activities(db_path)}["icu_pm"]
            assert (got.temp_c, got.dew_point_c, got.start_hour) == (16.0, 9.0, 17)
            assert len(url_calls) == 1

            r2 = sched_mod.run_focus_delta_sync(cfg, lookback_days=3, min_interval_sec=300,
                                                now=t0 + timedelta(minutes=10), db_path=db_path)
        assert r2["status"] == "SYNCED" and r2["changed"] is False
        got2 = {a.activity_id: a for a in load_activities(db_path)}["icu_pm"]
        assert (got2.temp_c, got2.dew_point_c, got2.start_hour) == (16.0, 9.0, 17)
        # Already-backfilled run is not re-queried
        assert len(url_calls) == 1
    finally:
        sched_mod.IntervalsClient = orig_client_cls
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------- strict LT1 unknown-weather drift gate

def _run(act_id, day, avg_hr, pa_hr, temp_c=None, dew_point_c=None, name="Steady Aerobic Run", sport_type="Run"):
    return SanitizedActivity(
        activity_id=act_id, activity_date=day, sport_type=sport_type, name=name,
        duration_min=55.0, distance_km=10.0, elevation_gain_m=50.0, elevation_loss_m=50.0,
        avg_hr=avg_hr, max_hr=avg_hr + 12, pa_hr_decoupling=pa_hr, pa_hr_valid=True,
        temp_c=temp_c, dew_point_c=dew_point_c,
    )


def test_lt1_excludes_outdoor_drift_with_unknown_weather_but_allows_indoor():
    today = date(2026, 11, 15)
    cfg = EngineConfig(max_hr_default=198, resting_hr_default=48, weather_enabled=False)
    stable = [_run(f"s{i}", today - timedelta(days=4 + 7 * i), 146.0 + i, 2.5, 12.0, 6.0) for i in range(3)]
    unknown_drift = _run("ud", today - timedelta(days=2), 158.0, 6.5)  # outdoor, no weather
    res = estimate_candidate_lt1(stable + [unknown_drift], {}, lt2_bpm=178, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    diag = res["filter_diagnostics"]
    assert diag["excluded_unknown_weather_drift"] == 1
    assert all(r["date"] != unknown_drift.activity_date.isoformat() for r in res["supporting_runs"])
    assert res["status"] == "LOWER_BOUND"

    for indoor in (
        _run("tm", today - timedelta(days=2), 158.0, 6.5, name="Treadmill Steady"),
        _run("vr", today - timedelta(days=2), 158.0, 6.5, name="Zwift Run", sport_type="VirtualRun"),
    ):
        res_in = estimate_candidate_lt1(stable + [indoor], {}, lt2_bpm=178, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
        assert res_in["filter_diagnostics"]["excluded_unknown_weather_drift"] == 0
        assert res_in["status"] == "BRACKETED"


def test_lt1_stable_runs_without_weather_still_support_lower_bound():
    today = date(2026, 11, 15)
    cfg = EngineConfig(max_hr_default=198, resting_hr_default=48)
    stable_unknown = [_run(f"u{i}", today - timedelta(days=3 + 7 * i), 147.0 + i, 3.0) for i in range(3)]
    res = estimate_candidate_lt1(stable_unknown, {}, lt2_bpm=178, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    assert res["status"] == "LOWER_BOUND"
    assert res["filter_diagnostics"]["excluded_unknown_weather_drift"] == 0


def test_f5_activity_in_solar_wbgt_fields_preserved_and_90d_backfilled(tmp_path, monkeypatch):
    """Split 4a: ActivityIn stores solar WBGT/coords, _merge_ambient preserves them, 90d backfill picks up wbgt_c=None."""
    from backend.database import init_db, load_activities, save_activities
    from backend.intervals_client import parse_intervals_activity
    from backend.scheduler import filter_activities_needing_weather

    today = date.today()
    parsed = parse_intervals_activity({
        "id": "geo1",
        "type": "Run",
        "name": "Sunny Run",
        "start_date_local": f"{(today - timedelta(days=10)).isoformat()}T11:00:00",
        "moving_time": 3000,
        "distance": 10000,
        "start_latlng": [31.25, 34.79],
    })
    assert parsed.start_lat == pytest.approx(31.25)
    assert parsed.start_lon == pytest.approx(34.79)

    db = str(tmp_path / "wbgt.db")
    init_db(db)
    recent_shade = ActivityIn(
        activity_id="r_recent", activity_date=today - timedelta(days=15), sport_type="Run", name="Recent Sunny",
        duration_min=60.0, distance_km=10.0, temp_c=24.0, dew_point_c=14.0, start_hour=11,
        wbgt_c=23.5, wbgt_max_c=24.2, wbgt_variant="solar", start_lat=32.0, start_lon=34.8,
    )
    save_activities([recent_shade], db_path=db)
    # Re-sync omitting WBGT & coords must preserve stored values
    resync = ActivityIn(
        activity_id="r_recent", activity_date=today - timedelta(days=15), sport_type="Run", name="Recent Sunny",
        duration_min=60.0, distance_km=10.0,
    )
    save_activities([resync], db_path=db)
    stored = load_activities(db_path=db)[0]
    assert stored.wbgt_c == 23.5
    assert stored.wbgt_max_c == 24.2
    assert stored.wbgt_variant == "solar"
    assert stored.start_lat == 32.0
    assert stored.start_lon == 34.8

    # 90d run with temp/dew but wbgt_c=None MUST be selected; >90d run with temp/dew untouched
    need_solar = ActivityIn(
        activity_id="need_solar", activity_date=today - timedelta(days=20), sport_type="Run", name="Midday",
        duration_min=60.0, distance_km=10.0, temp_c=25.0, dew_point_c=15.0, start_hour=12,
    )
    old_ok = ActivityIn(
        activity_id="old_ok", activity_date=today - timedelta(days=120), sport_type="Run", name="Old Run",
        duration_min=60.0, distance_km=10.0, temp_c=20.0, dew_point_c=10.0, start_hour=7,
    )
    save_activities([need_solar, old_ok], db_path=db)
    filtered = filter_activities_needing_weather([need_solar, old_ok], db_path=db)
    assert [a.activity_id for a in filtered] == ["need_solar"]

    # Backfill sets wbgt_c on need_solar (even though temp_c/dew_point_c exist) and leaves old_ok alone
    def _fake_urlopen(req, timeout=10):
        d = need_solar.activity_date.isoformat()
        payload = {
            "hourly": {
                "time": [f"{d}T12:00", f"{d}T13:00"],
                "temperature_2m": [25.0, 25.0],
                "dew_point_2m": [15.0, 15.0],
                "shortwave_radiation": [850.0, 850.0],
                "wind_speed_10m": [3.6, 3.6],
            }
        }
        import json as _j
        class _R:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self): return _j.dumps(payload).encode("utf-8")
        return _R()

    monkeypatch.setattr(weather.urllib.request, "urlopen", _fake_urlopen)
    n_upd = weather.backfill_activities_ambient_weather([need_solar, old_ok], lat=32.0, lon=34.8, lookback_days=180)
    assert n_upd == 1
    assert need_solar.wbgt_variant == "solar"
    assert need_solar.wbgt_c > weather.compute_wbgt_shade_c(25.0, 15.0)
    assert old_ok.wbgt_c is None


def test_f5_hr_zones_uses_stored_solar_wbgt_over_shade():
    """Split 4a: LT1 WBGT gating must prefer stored solar wbgt_c via activity_ambient_wbgt_c."""
    today = date(2026, 7, 1)
    cfg = EngineConfig(max_hr_default=195, resting_hr_default=48)
    # Temp=24, DP=14 -> shade WBGT < 22.3 (COOL), but stored solar wbgt_c=23.5 (YELLOW)
    warm_solar_drift = _run("wsd", today - timedelta(days=5), 156.0, 6.5, temp_c=24.0, dew_point_c=14.0).model_copy(
        update={"wbgt_c": 23.5, "wbgt_variant": "solar"}
    )
    warm_solar_stable = _run("wss", today - timedelta(days=7), 148.0, 2.5, temp_c=24.0, dew_point_c=14.0).model_copy(
        update={"wbgt_c": 23.5, "wbgt_variant": "solar"}
    )
    cool = [_run(f"c{i}", today - timedelta(days=10 + i * 5), 145.0, 2.0, temp_c=14.0, dew_point_c=8.0) for i in range(3)]
    res = estimate_candidate_lt1(cool + [warm_solar_drift, warm_solar_stable], {}, lt2_bpm=180, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    assert res["filter_diagnostics"]["excluded_hot_drift"] == 1
    assert all(r["date"] != warm_solar_drift.activity_date.isoformat() for r in res["supporting_runs"])
    ws_rows = [r for r in res["supporting_runs"] if r["date"] == warm_solar_stable.activity_date.isoformat()]
    assert len(ws_rows) == 1 and ws_rows[0]["inclusion_tag"] == "WARM_STABLE" and ws_rows[0]["wbgt_c"] == 23.5
