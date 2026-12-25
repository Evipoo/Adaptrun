"""Issue #7: LT2 Tier 2 self-sabotage, scrubbed-stream precedence over HR Curves, HR Curve staleness."""
from datetime import date, timedelta
import logging

import pytest

import backend.hr_zones as HZ
from backend.config import EngineConfig
from backend.hr_zones import compute_sustained_max_hr, estimate_candidate_lt2
from backend.intervals_client import IntervalsAPIError, IntervalsClient
from backend.models import SanitizedActivity

TODAY = date(2026, 6, 1)


def _run(act_id: str, day: date, duration_min: float = 60.0, sport_type: str = "Run", gps_spike: bool = False) -> SanitizedActivity:
    return SanitizedActivity(
        activity_id=act_id,
        activity_date=day,
        sport_type=sport_type,
        name=f"Run {act_id}",
        duration_min=duration_min,
        distance_km=duration_min / 5.0,
        elevation_gain_m=20.0,
        elevation_loss_m=20.0,
        avg_hr=150.0,
        max_hr=170.0,
        avg_pace_sec_km=300.0,
        gap_sec_km=300.0,
        raw_tss=duration_min,
        corrected_tss=duration_min,
        gps_spike_flagged=gps_spike,
    )


def _stream(hr: float, secs: int) -> dict:
    n = secs + 1
    return {"time": list(range(n)), "heartrate": [hr] * n, "velocity_smooth": [3.3] * n}


def _curve(win: int, dur: int, bpm: float, fetched_age: int = 5, aid=None) -> dict:
    pt = {"window_days": win, "duration_sec": dur, "bpm": bpm, "fetched_date": (TODAY - timedelta(days=fetched_age)).isoformat()}
    if aid is not None:
        pt["activity_id"] = aid
    return pt


CFG = EngineConfig(max_hr_default=188, resting_hr_default=48)


# --- AC1: M-03 maximality gate: >= 90% MaxHR (or race/test/CS-maximal) stays Tier 2 HIGH; sub-90% falls back ---

def test_streams_60m_below_85pct_plus_hard_20m_stay_tier2_high():
    # MaxHR 190 -> 90% = 171. 20m @172 (maximal) qualifies; 60m @160 (84.2%) alone is non-maximal.
    acts = [_run("s60", TODAY - timedelta(days=10), 62.0), _run("s20", TODAY - timedelta(days=20), 26.0)]
    streams = {"s60": _stream(160.0, 3600), "s20": _stream(172.0, 1500)}
    res = estimate_candidate_lt2(acts, streams, [], max_hr_used=190, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert res["tier"] == 2
    assert res["status"] == "HIGH_90D"
    assert res["confidence"] == "HIGH"
    assert res["is_stale"] is False
    assert res["lt2_bpm"] == int(round(172.0 * 0.95))

    # Without >=90% / race / CS proof, sub-90% 90d peaks fall back to Tier 3 STALE / LOW
    streams_sub = {"s60": _stream(160.0, 3600), "s20": _stream(166.0, 1500)}
    res_sub = estimate_candidate_lt2(acts, streams_sub, [], max_hr_used=190, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert res_sub["tier"] == 3
    assert res_sub["status"] == "STALE"
    assert res_sub["confidence"] == "LOW"


def test_hr_curve_30m_below_85pct_plus_hard_20m_with_mirrored_1y_curve_stays_tier2_high():
    # 30m @162 (84.4%) is sub-maximal; 20m @174 (90.6% of 192) passes M-03 >= 90% MaxHR gate.
    pts = [
        _curve(90, 1800, 162.0), _curve(90, 1200, 174.0),
        _curve(365, 1800, 162.0), _curve(365, 1200, 174.0),
    ]
    res = estimate_candidate_lt2([], {}, pts, max_hr_used=192, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert (res["tier"], res["status"], res["confidence"], res["is_stale"]) == (2, "HIGH_90D", "HIGH", False)
    assert res["lt2_bpm"] == int(round(174.0 * 0.95))


# --- AC2: 365d demotion only for genuinely older anchors implying higher LT2 ----------------------

def test_older_hard_anchor_with_lower_implied_lt2_does_not_demote_moderate_90d():
    # MaxHR 190: 90d 60m @156 (82%, non-maximal without race/CS proof) falls back to Tier 3 STALE / LOW.
    acts = [_run("r", TODAY - timedelta(days=10), 62.0), _run("old", TODAY - timedelta(days=150), 26.0)]
    streams = {"r": _stream(156.0, 3600), "old": _stream(172.0, 1500)}
    res = estimate_candidate_lt2(acts, streams, [], max_hr_used=190, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert res["tier"] == 3
    assert res["status"] == "STALE"
    assert res["confidence"] == "LOW"


def test_older_hard_anchor_with_higher_implied_lt2_demotes_moderate_90d_to_stale():
    acts = [_run("r", TODAY - timedelta(days=10), 62.0), _run("old", TODAY - timedelta(days=150), 26.0)]
    streams = {"r": _stream(156.0, 3600), "old": _stream(168.0, 1500)}  # 0.95*168 = 160 > 156
    res = estimate_candidate_lt2(acts, streams, [], max_hr_used=190, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert res["tier"] == 3
    assert res["status"] == "STALE"
    assert res["lt2_bpm"] == 160


def test_unmatched_1y_curve_rows_only_demote_when_genuinely_older():
    # MaxHR 190: 90d 60m @156 is sub-85% and non-maximal -> Tier 3 STALE / LOW under M-03.
    mirror = [_curve(90, 3600, 156.0), _curve(365, 3600, 156.0)]
    res = estimate_candidate_lt2([], {}, mirror, max_hr_used=190, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert (res["tier"], res["status"], res["confidence"]) == (3, "STALE", "LOW")
    # A 1y 20m @170 absent from the 90d curve implies 162 > 156.
    older = mirror + [_curve(365, 1200, 170.0)]
    res2 = estimate_candidate_lt2([], {}, older, max_hr_used=190, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert (res2["tier"], res2["status"], res2["lt2_bpm"]) == (3, "STALE", 162)


# --- AC3: scrubbed streams take precedence over raw HR Curve points for the same activity ---------

def test_scrubbed_stream_overrides_spiked_hr_curve_points_for_lt2():
    acts = [_run("a1", TODAY - timedelta(days=7), 62.0)]
    streams = {"a1": _stream(158.0, 3600)}
    pts = [_curve(90, 1200, 185.0, aid="a1"), _curve(365, 1200, 185.0, aid="a1")]
    res = estimate_candidate_lt2(acts, streams, pts, max_hr_used=195, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert res["lt2_bpm"] == 158
    assert res["tier"] == 3
    assert res["confidence"] == "LOW"
    assert all(r["source"] == "STREAM" for r in res["supporting_runs"])


def test_scrubbed_stream_overrides_spiked_hr_curve_points_for_sustained_max():
    acts = [_run("a1", TODAY - timedelta(days=7), 62.0)]
    streams = {"a1": _stream(158.0, 3600)}
    pts = [_curve(90, 15, 212.0, aid="a1")]
    max_used, src = compute_sustained_max_hr(acts, streams, pts, CFG)
    assert (max_used, src) == (188, "CONFIG_DEFAULT")


# --- AC4: HR Curve linkage, window and staleness checks -------------------------------------------

def test_sustained_max_ignores_curve_points_from_non_running_or_gps_spike_activities():
    acts = [_run("ride", TODAY - timedelta(days=3), sport_type="Ride"), _run("gps", TODAY - timedelta(days=4), gps_spike=True)]
    pts = [_curve(90, 15, 205.0, aid="ride"), _curve(90, 20, 207.0, aid="gps")]
    assert compute_sustained_max_hr(acts, {}, pts, CFG) == (188, "CONFIG_DEFAULT")
    # Control: an unflagged run's curve point is still used.
    acts.append(_run("ok", TODAY - timedelta(days=2)))
    assert compute_sustained_max_hr(acts, {}, pts + [_curve(90, 15, 196.0, aid="ok")], CFG) == (196, "15S_HR_CURVE")


def test_lt2_rejects_matched_curve_rows_outside_activity_window():
    acts = [_run("old", TODAY - timedelta(days=120))]
    pts = [_curve(90, 1200, 182.0, aid="old")]
    res = estimate_candidate_lt2(acts, {}, pts, max_hr_used=195, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert res["tier"] == 4


def test_lt2_rejects_stale_unmatched_90d_and_expired_365d_rows():
    stale = [_curve(90, 1200, 182.0, fetched_age=60), _curve(365, 1200, 182.0, fetched_age=400)]
    res = estimate_candidate_lt2([], {}, stale, max_hr_used=195, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert res["tier"] == 4
    # Within freshness: 90d row fetched 30d ago -> Tier 2; 365d row fetched 200d ago -> Tier 3.
    fresh90 = estimate_candidate_lt2([], {}, [_curve(90, 1200, 182.0, fetched_age=30)], max_hr_used=195, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert fresh90["tier"] == 2
    ok365 = estimate_candidate_lt2([], {}, [_curve(365, 1200, 182.0, fetched_age=200)], max_hr_used=195, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert ok365["tier"] == 3


# --- AC5: HR Curve fetch failures are surfaced -----------------------------------------------------

def test_hr_curve_fetch_failure_across_all_endpoints_logs_warning(caplog):
    client = IntervalsClient("i1", "tok")
    tried = []

    def _fail(method, path, body=None, max_retries=2):
        tried.append(path)
        raise IntervalsAPIError("Server error", status_code=500)

    client._request = _fail  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        assert client.fetch_run_hr_curves() == []
    assert len(tried) == 3
    assert client.last_hr_curve_error and "Server error" in client.last_hr_curve_error
    assert any("HR curve" in r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


def test_hr_curve_fetch_failure_surfaces_in_system_logs():
    import backend.scheduler as S

    class _FailClient:
        last_hr_curve_error = None

        def fetch_run_hr_curves(self):
            self.last_hr_curve_error = "HTTP 500 on all endpoints"
            return []

    before = len(S.get_system_logs())
    assert S.fetch_hr_curves_logged(_FailClient(), "focus-sync") == []
    logs = S.get_system_logs()
    assert len(logs) == before + 1
    assert logs[0]["level"] == "WARN" and "HR curve" in logs[0]["message"]

    class _EmptyOk:
        last_hr_curve_error = None

        def fetch_run_hr_curves(self):
            return []

    S.fetch_hr_curves_logged(_EmptyOk(), "focus-sync")
    assert len(S.get_system_logs()) == before + 1


# --- AC6: single-pass stream peak extraction -------------------------------------------------------

def test_stream_peaks_computed_once_per_stream(monkeypatch):
    calls = []
    real = HZ.compute_stream_peak_hrs

    def _counting(stream, windows_sec=(15, 300, 1200, 1800, 3600)):
        calls.append(tuple(windows_sec))
        return real(stream, windows_sec=windows_sec)

    monkeypatch.setattr(HZ, "compute_stream_peak_hrs", _counting)
    acts = [_run("a", TODAY - timedelta(days=5)), _run("b", TODAY - timedelta(days=40)), _run("c", TODAY - timedelta(days=200))]
    streams = {k: _stream(160.0, 3600) for k in ("a", "b", "c")}
    estimate_candidate_lt2(acts, streams, [], max_hr_used=190, rhr_base=48.0, cfg=CFG, ref_date=TODAY)
    assert len(calls) == 3
