"""Issue #5: Critical Speed- and GAP-aware stream cadence-lock scrubbing + single-pass stream sanitization."""
from datetime import date, timedelta
import os
import tempfile

import pytest

import backend.database as DB
import backend.hr_zones as HZ
import backend.main as M
from backend.hr_zones import (
    compute_stream_time_in_zones,
    presanitize_activity_streams,
    sanitize_hr_stream,
)
from backend.models import ActivityIn


def _lock_stream(n=600, vel=3.0, hr=172.0, cad=170.0, grade=None, gap=None):
    """1 Hz stream where HR sits within 3.5% of cadence (classic cadence-lock signature)."""
    s = {
        "time": list(range(n)),
        "heartrate": [hr] * n,
        "velocity_smooth": [vel] * n if not isinstance(vel, list) else vel,
        "cadence": [cad] * n,
    }
    if grade is not None:
        s["grade_smooth"] = [grade] * n if not isinstance(grade, list) else grade
    if gap is not None:
        s["gap"] = [gap] * n if not isinstance(gap, list) else gap
    return s


def _scrubbed_frac(san):
    return sum(1 for h in san["heartrate"] if h is None) / len(san["heartrate"])


# --- AC1: slow recreational runner threshold effort is preserved ---------------------------------

def test_slow_runner_threshold_hr_not_scrubbed_against_critical_speed():
    # 5:25/km (3.077 m/s) threshold effort against a 5:30/km (330 s/km) Critical Speed.
    stream = _lock_stream(vel=1000.0 / 325.0, grade=0.0)
    san = sanitize_hr_stream(stream, threshold_pace_sec_km=330.0)
    assert san["scrubbed_count"] == 0
    assert _scrubbed_frac(san) == 0.0


# --- AC2: uphill threshold effort and steep unadjusted climbs are preserved ----------------------

def test_uphill_threshold_effort_preserved_via_minetti_grade():
    # +4% grade at 3.0 m/s raw (< 3.2) is ~3.7 m/s grade-adjusted: threshold effort for a 4:10/km CS.
    stream = _lock_stream(vel=3.0, grade=4.0)
    san = sanitize_hr_stream(stream, threshold_pace_sec_km=250.0)
    assert san["scrubbed_count"] == 0


def test_uphill_threshold_effort_preserved_via_gap_stream():
    stream = _lock_stream(vel=3.0, gap=3.9)
    san = sanitize_hr_stream(stream, threshold_pace_sec_km=250.0)
    assert san["scrubbed_count"] == 0


def test_steep_climb_without_grade_or_gap_telemetry_preserved():
    # 20 min flat tempo at 3.9 m/s, then a 5 min climb where raw speed collapses to 2.9 m/s.
    # No grade/GAP telemetry -> the sustained raw-speed collapse is protected as a possible climb.
    n_flat, n_climb = 1200, 300
    vel = [3.9] * n_flat + [2.9] * n_climb
    stream = _lock_stream(n=n_flat + n_climb, vel=vel)
    san = sanitize_hr_stream(stream, threshold_pace_sec_km=250.0)
    assert all(h is not None for h in san["heartrate"][n_flat:])


# --- AC3: fast runner easy-pace cadence lock above 3.2 m/s is scrubbed ---------------------------

def test_fast_runner_easy_pace_cadence_lock_scrubbed_above_flat_threshold():
    # CS 3:40/km (220 s/km -> 4.55 m/s); easy ceiling = 1.16 x CS pace = 4:15/km (3.92 m/s).
    # 3.5 m/s easy running (> legacy 3.2 m/s) with HR locked to cadence must be scrubbed.
    n = 900
    hr = [140.0] * n
    cad = [172.0] * n
    for k in range(300, 360):
        hr[k] = 173.0
    stream = {"time": list(range(n)), "heartrate": hr, "velocity_smooth": [3.5] * n, "grade_smooth": [0.0] * n, "cadence": cad}
    san = sanitize_hr_stream(stream, threshold_pace_sec_km=220.0)
    assert all(san["heartrate"][k] is None for k in range(300, 360))
    assert san["heartrate"][100] == 140.0
    assert san["scrubbed_count"] == 60
    # Legacy flat 3.2 m/s rule would have missed it.
    assert sanitize_hr_stream(stream)["scrubbed_count"] == 0


# --- AC4: standalone fallback retains legacy flat 3.2 m/s behaviour ------------------------------

def test_standalone_fallback_without_threshold_keeps_legacy_behaviour():
    slow = _lock_stream(vel=3.0, grade=0.0)
    assert sanitize_hr_stream(slow)["scrubbed_count"] == 600
    assert sanitize_hr_stream(slow, threshold_pace_sec_km=None)["scrubbed_count"] == 600
    # Invalid threshold values degrade to the legacy fallback rather than crashing.
    for bad in (0.0, -5.0, float("nan"), float("inf")):
        assert sanitize_hr_stream(slow, threshold_pace_sec_km=bad)["scrubbed_count"] == 600
    fast = _lock_stream(vel=3.5, grade=0.0)
    assert sanitize_hr_stream(fast)["scrubbed_count"] == 0


# --- AC5/AC6: single-pass pre-sanitization reused across Pa:Hr, HR zones, and local TIZ ----------

def test_presanitize_activity_streams_reused_downstream_without_resanitizing(monkeypatch):
    slow_tempo = _lock_stream(vel=1000.0 / 325.0, grade=0.0)
    streams = {"a1": slow_tempo, "a2": _lock_stream(vel=3.0, grade=4.0)}
    pre = presanitize_activity_streams(streams, threshold_pace_sec_km=330.0)
    assert set(pre) == {"a1", "a2"}
    assert all("dt" in s and "is_pause" in s for s in pre.values())
    assert pre["a1"]["scrubbed_count"] == 0

    calls = {"n": 0}
    orig = HZ.sanitize_hr_stream

    def _counting(*a, **kw):
        calls["n"] += 1
        return orig(*a, **kw)

    monkeypatch.setattr(HZ, "sanitize_hr_stream", _counting)
    zones = [
        {"zone": "Z1", "hr_min": 0, "hr_max": 130},
        {"zone": "Z2", "hr_min": 131, "hr_max": 145},
        {"zone": "Z3", "hr_min": 146, "hr_max": 160},
        {"zone": "Z4", "hr_min": 161, "hr_max": 178},
        {"zone": "Z5", "hr_min": 179, "hr_max": 220},
    ]
    tiz = compute_stream_time_in_zones(pre["a1"], zones)
    HZ.compute_stream_peak_hrs(pre["a1"], windows_sec=(1200,))
    HZ.compute_stream_pa_hr_decoupling(pre["a1"])
    assert calls["n"] == 0
    # Genuine slow-runner threshold HR lands in Z4 instead of being scrubbed away.
    assert tiz is not None and tiz.get("Z4", 0.0) == pytest.approx(10.0, abs=0.1)


def _steady_stream(n=3000, step=5):
    t = list(range(0, n, step))
    m = len(t)
    return {
        "time": t,
        "heartrate": [148.0] * m,
        "velocity_smooth": [3.0] * m,
        "grade_smooth": [0.0] * m,
        "cadence": [170.0] * m,
    }


def test_engine_state_and_morning_sync_sanitize_each_stream_once(monkeypatch):
    import backend.scheduler as S
    from backend.config import EngineConfig

    today = date.today()
    acts = [
        ActivityIn(
            activity_id=f"run_{i}",
            activity_date=today - timedelta(days=2 + i * 3),
            sport_type="Run",
            name="Steady Run",
            duration_min=50.0,
            distance_km=9.0,
            avg_hr=148.0,
            max_hr=160.0,
            raw_tss=45.0,
            pa_hr_decoupling=None,
        )
        for i in range(3)
    ]
    streams = {a.activity_id: _steady_stream() for a in acts}

    calls = {"n": 0, "thresholds": []}
    orig = HZ.sanitize_hr_stream

    def _counting(stream, *a, **kw):
        calls["n"] += 1
        calls["thresholds"].append(kw.get("threshold_pace_sec_km", a[0] if a else None))
        return orig(stream, *a, **kw)

    monkeypatch.setattr(HZ, "sanitize_hr_stream", _counting)

    import backend.engine_service as ES

    # --- /api engine state rebuild ---
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = os.path.join(tmpdir, "single_pass.db")
        DB.init_db(test_db)
        monkeypatch.setattr(ES, "load_activities", lambda *a, **kw: list(acts))
        monkeypatch.setattr(ES, "load_wellness", lambda *a, **kw: [])
        monkeypatch.setattr(ES, "load_prescriptions", lambda *a, **kw: [])
        monkeypatch.setattr(ES, "load_races", lambda *a, **kw: [])
        monkeypatch.setattr(ES, "load_pace_curve_points", lambda *a, **kw: [])
        monkeypatch.setattr(ES, "load_hr_curve_points", lambda *a, **kw: [])
        monkeypatch.setattr(ES, "load_activity_streams", lambda *a, **kw: {k: dict(v) for k, v in streams.items()})
        seen = {}
        orig_tiz = ES.apply_local_stream_time_in_zones

        def _spy_tiz(sanitized, act_streams, zones):
            seen["tiz_streams"] = act_streams
            return orig_tiz(sanitized, act_streams, zones)

        monkeypatch.setattr(ES, "apply_local_stream_time_in_zones", _spy_tiz)
        M._invalidate_state_cache()
        try:
            M._get_engine_state()
        except Exception:
            pass  # downstream planning on synthetic data is irrelevant; streams must be sanitized once
        finally:
            M._invalidate_state_cache()
        assert calls["n"] == len(streams)
        assert all(t is not None and t > 0 for t in calls["thresholds"])
        assert all("dt" in s for s in seen["tiz_streams"].values())

    # --- morning sync ---
    calls["n"] = 0
    calls["thresholds"] = []

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def fetch_multi_year(self, *a, **kw):
            return [], []

    class _Stop(Exception):
        pass

    def _stop_metrics(*a, **kw):
        raise _Stop()

    monkeypatch.setattr(S, "IntervalsClient", _FakeClient)
    monkeypatch.setattr(S, "maybe_backfill_activities_weather", lambda *a, **kw: None)
    for fn in ("save_activities", "save_wellness", "add_system_log"):
        monkeypatch.setattr(S, fn, lambda *a, **kw: None)
    monkeypatch.setattr(S, "load_activities", lambda *a, **kw: list(acts))
    monkeypatch.setattr(S, "load_wellness", lambda *a, **kw: [])
    monkeypatch.setattr(ES, "load_activities", lambda *a, **kw: list(acts))
    monkeypatch.setattr(ES, "load_wellness", lambda *a, **kw: [])
    monkeypatch.setattr(ES, "load_races", lambda *a, **kw: [])
    monkeypatch.setattr(ES, "load_prescriptions", lambda *a, **kw: [])
    monkeypatch.setattr(ES, "load_pace_curve_points", lambda *a, **kw: [])
    monkeypatch.setattr(ES, "load_hr_curve_points", lambda *a, **kw: [])
    monkeypatch.setattr(ES, "load_activity_streams", lambda *a, **kw: {k: dict(v) for k, v in streams.items()})
    monkeypatch.setattr(ES, "compute_daily_metrics", _stop_metrics)
    cfg = EngineConfig(intervals_api_key="k", intervals_athlete_id="i1", sync_intervals_races=False)
    import copy
    state_backup = copy.deepcopy(S._scheduler_state)
    try:
        S._run_morning_sync_and_push_locked(cfg)
    except _Stop:
        pass
    finally:
        S._scheduler_state.clear()
        S._scheduler_state.update(state_backup)
    assert calls["n"] == len(streams)
    assert all(t is not None and t > 0 for t in calls["thresholds"])


def test_f3_m08_streak_parity_and_m14_cs_high_dprime_and_fallback():
    from backend.config import EngineConfig
    from backend.models import ActivityIn, WellnessDay
    from backend.physiology import compute_daily_metrics, fit_critical_speed_model
    from backend.plan_risk import PlanRisk
    from backend.sanitizer import sanitize_activity

    cfg = EngineConfig()
    base = date(2026, 1, 1)
    # 1. M-08 parity: 75-85 km/wk runner doing 6 consecutive 12.5 km easy runs (~78-80 TSS, CTL ~67-80)
    well = [WellnessDay(day=base + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(60)]
    acts = []
    for i in range(60):
        if i >= 54 or i % 7 != 6:
            acts.append(sanitize_activity(ActivityIn(
                activity_id=f"e_{i}", activity_date=base + timedelta(days=i), sport_type="Run",
                name="Easy Run", duration_min=72.0, distance_km=12.5, avg_hr=140.0,
                gap_sec_km=345.0, raw_tss=78.0,
                time_in_zones_min={"Z1": 10.0, "Z2": 62.0},
            ), cfg))
    metrics = compute_daily_metrics(well, acts, cfg)
    assert metrics[-1]["consecutive_hard_days"] == 0, metrics[-1]
    pr = PlanRisk(base + timedelta(days=59), metrics, cfg, {})
    assert pr.streak == 0

    # 2. M-06: compute_daily_metrics passes athlete zones_info to classify_run_zones (4:10/km easy not flagged HI)
    easy_zones = {
        "active": True,
        "lt1_bpm": 158,
        "lt2_bpm": 178,
        "max_hr_used": 195,
        "zones": [
            {"zone": "Z2", "hr_min": 136, "hr_max": 158},
            {"zone": "Z3", "hr_min": 159, "hr_max": 170},
            {"zone": "Z4", "hr_min": 171, "hr_max": 182},
        ],
    }
    fast_easy = [sanitize_activity(ActivityIn(
        activity_id="fe_1", activity_date=base + timedelta(days=1), sport_type="Run",
        name="Easy aerobic", duration_min=41.7, distance_km=10.0, avg_hr=148.0,
        gap_sec_km=250.0, avg_pace_sec_km=250.0, raw_tss=48.0,
    ), cfg)]
    m_fe = compute_daily_metrics(well[:2], fast_easy, cfg, zones_info=easy_zones)
    assert m_fe[-1]["high_intensity_share_7d"] == 0.0

    # 3. M-14: clean fresh CS=4.0 / D'=250 curve fits HYPERBOLIC_2P cleanly (not rejected by old 1.28x cap)
    fresh_day = (date.today() - timedelta(days=10)).isoformat()
    pts = [
        {"duration_sec": t, "distance_m": 4.0 * t + 250.0, "activity_date": fresh_day}
        for t in (180, 480, 1200)
    ]
    fit = fit_critical_speed_model([], pace_curve_points=pts, max_lookback_days=365)
    assert fit["cs_model"] == "HYPERBOLIC_2P", fit
    assert abs(fit["cs_speed_ms"] - 4.0) < 0.05
    assert abs(fit["d_prime_m"] - 250.0) < 5.0

    # 4. M-14 fallback: noisy points falling back to FALLBACK_LONG_EFFORT do NOT inflate CS via 0.85 * best_short
    noisy_pts = [
        {"duration_sec": 180, "distance_m": 180 * 5.8, "activity_date": fresh_day},
        {"duration_sec": 480, "distance_m": 480 * 4.5, "activity_date": fresh_day},
        {"duration_sec": 1200, "distance_m": 1200 * 3.9, "activity_date": fresh_day},
    ]
    fb = fit_critical_speed_model([], pace_curve_points=noisy_pts, max_lookback_days=365)
    if fb["cs_model"] == "FALLBACK_LONG_EFFORT":
        assert fb["cs_speed_ms"] <= 3.9 * 0.99, fb
