"""Comprehensive regression tests for v5.12.0 Data-Driven LT1/LT2 & Empirical HR Zones."""
from datetime import date, timedelta
import os
import re
import tempfile

import pytest

import backend.database as DB
import backend.main as M
from backend.config import (
    EngineConfig,
    normalize_dismissed_calibration_prompts,
    normalize_dismissed_zone_proposal,
    normalize_hr_test_anchors,
    normalize_scheduled_calibration_test,
)
from backend.hr_zones import (
    apply_local_stream_time_in_zones,
    build_empirical_lt1_lt2_zones,
    build_zones_for_model,
    compute_stream_pa_hr_decoupling,
    compute_stream_peak_hrs,
    compute_stream_time_in_zones,
    compute_sustained_max_hr,
    detect_completed_calibration_tests,
    enrich_activities_with_stream_pahr,
    estimate_candidate_lt1,
    estimate_candidate_lt2,
    evaluate_calibration_test_prompt,
    evaluate_hr_zones_full,
    sanitize_hr_stream,
)
from backend.intervals_client import (
    IntervalsAPIError,
    IntervalsClient,
    backfill_activity_streams,
    compact_activity_stream,
    parse_activity_streams_response,
    parse_athlete_hr_profile,
    parse_hr_curve_response,
)
from backend.models import ActivityIn, PrescriptionRecord, RaceGoal, SanitizedActivity, WellnessDay
from backend.physiology import estimate_lthr_and_zones, evaluate_workout_compliance
from backend.planner import build_structured_workout
from backend.weather import compute_wbgt_shade_c


def _san_run(
    act_id: str,
    day: date,
    duration_min: float = 55.0,
    distance_km: float = 10.0,
    avg_hr: float = 148.0,
    max_hr: float = 162.0,
    elev_gain: float = 50.0,
    pa_hr: float = 2.5,
    is_interval: bool = False,
    cadence_lock: bool = False,
    gps_spike: bool = False,
    temp_c: float = 12.0,
    dew_point_c: float = 6.0,
    name: str = "Steady Aerobic Run",
    sport_type: str = "Run",
) -> SanitizedActivity:
    return SanitizedActivity(
        activity_id=act_id,
        activity_date=day,
        sport_type=sport_type,
        name=name,
        duration_min=duration_min,
        distance_km=distance_km,
        elevation_gain_m=elev_gain,
        elevation_loss_m=elev_gain,
        avg_hr=avg_hr,
        max_hr=max_hr,
        avg_pace_sec_km=(duration_min * 60.0 / distance_km) if distance_km > 0 else 0.0,
        gap_sec_km=(duration_min * 60.0 / distance_km) if distance_km > 0 else 0.0,
        raw_tss=duration_min * 0.9,
        corrected_tss=duration_min * 0.9,
        pa_hr_decoupling=pa_hr,
        pa_hr_valid=not is_interval,
        is_interval_or_race=is_interval,
        cadence_lock_flagged=cadence_lock,
        gps_spike_flagged=gps_spike,
        temp_c=temp_c,
        dew_point_c=dew_point_c,
    )


def test_empirical_lt1_lt2_zone_carving_and_guardrails():
    zones = build_empirical_lt1_lt2_zones(lt1_bpm=152, lt2_bpm=178, max_hr_used=202, rhr_base=50.0)
    assert [(z["zone"], z["hr_min"], z["hr_max"], z["domain"], z["domain_name"]) for z in zones] == [
        ("Z1", 0, 137, "D1", "Moderate"),
        ("Z2", 138, 152, "D1", "Moderate"),
        ("Z3", 153, 165, "D2", "Heavy"),
        ("Z4", 166, 178, "D2", "Heavy"),
        ("Z5", 179, 202, "D3", "Severe"),
    ]
    for i in range(4):
        assert zones[i + 1]["hr_min"] == zones[i]["hr_max"] + 1

    tight = build_empirical_lt1_lt2_zones(lt1_bpm=162, lt2_bpm=170, max_hr_used=188, rhr_base=48.0)
    assert [(z["zone"], z["hr_min"], z["hr_max"]) for z in tight[2:4]] == [("Z3", 163, 166), ("Z4", 167, 170)]
    assert tight[3]["hr_max"] == 170
    assert tight[1]["hr_max"] == 162
    for i in range(4):
        assert tight[i + 1]["hr_min"] == tight[i]["hr_max"] + 1

    for m_name in ("FRIEL_LTHR", "KARVONEN_HRR", "PCT_MAX_HR"):
        m_out, z_rows = build_zones_for_model(m_name, lt1_bpm=152, lt2_bpm=178, max_hr_used=202, rhr_base=50.0)
        assert m_out == m_name
        assert len(z_rows) == 5
        assert [z["domain"] for z in z_rows] == ["D1", "D1", "D2", "D2", "D3"]
        assert [z["domain_name"] for z in z_rows] == ["Moderate", "Moderate", "Heavy", "Heavy", "Severe"]
        for i in range(4):
            assert z_rows[i + 1]["hr_min"] == z_rows[i]["hr_max"] + 1


def test_stream_scrubbing_sustained_max_hr_pahr_and_local_tiz():
    # Build 50m (3000s @ 1Hz) steady run with 1s optical spikes, out-of-range sample, and 45s cadence-lock burst
    times = list(range(3000))
    hrs = [148.0] * 3000
    vel = [3.0] * 3000  # easy pace < 3.2 m/s
    grade = [0.0] * 3000
    cad = [168.0] * 3000

    # Inject 2s 215 bpm optical spike (must NOT raise sustained >=15s MaxHR)
    hrs[400] = 215.0
    hrs[401] = 215.0
    # Inject out-of-range sample
    hrs[450] = 245.0
    # Inject 45s easy-pace cadence lock burst (t=700..744): cad=176, hr=178 (>165, within 3.5%)
    for k in range(700, 745):
        cad[k] = 176.0
        hrs[k] = 178.0
    # Inject 25s genuine sustained effort at t=1800..1824 (all 195 bpm)
    for k in range(1800, 1825):
        hrs[k] = 195.0
        vel[k] = 4.6

    raw_stream = {
        "time": times,
        "heartrate": hrs,
        "velocity_smooth": vel,
        "grade_smooth": grade,
        "cadence": cad,
    }
    san = sanitize_hr_stream(raw_stream)
    assert san["heartrate"][400] is None
    assert san["heartrate"][401] is None
    assert san["heartrate"][450] is None
    assert san["heartrate"][715] is None
    assert san["scrubbed_count"] >= 48

    peaks = compute_stream_peak_hrs(san, windows_sec=(15,))
    assert peaks[15] == pytest.approx(195.0, abs=0.2)

    today = date(2026, 6, 1)
    act = _san_run("a_peak", today, duration_min=50.0, max_hr=215.0)
    cfg = EngineConfig(max_hr_default=188)
    max_used, max_src = compute_sustained_max_hr([act], {"a_peak": raw_stream}, [], cfg)
    assert max_used == 195
    assert max_src == "15S_STREAM_PEAK"

    # Pa:Hr Decoupling: 10m warmup (600s @ 130 bpm) + 40m steady (2400s @ 145 bpm -> 156 bpm at constant 3.0 m/s)
    n_tot = 3000
    t2 = list(range(0, n_tot, 5))
    m_len = len(t2)
    warm_end = 600 // 5
    mid = warm_end + (m_len - warm_end) // 2
    hr2 = [130.0 if i < warm_end else (145.0 if i < mid else 156.0) for i in range(m_len)]
    vel2 = [3.0] * m_len
    # Inject stopped samples (< 1.0 m/s) that must be skipped without distorting Pa:Hr
    vel2[warm_end + 5] = 0.2
    grade2 = [0.0] * m_len
    pahr_res = compute_stream_pa_hr_decoupling({"time": t2, "heartrate": hr2, "velocity_smooth": vel2, "grade_smooth": grade2})
    assert pahr_res is not None
    assert pahr_res["pa_hr_pct"] == pytest.approx(6.53, abs=0.2)
    assert pahr_res["method"] == "EF_RATIO"
    assert pahr_res["steady_avg_hr"] == pytest.approx(150.1, abs=0.4)
    assert pahr_res["max_pause_sec"] == pytest.approx(10.0, abs=0.1)

    vel_prog = [2.6 if i < mid else 3.4 for i in range(m_len)]
    assert compute_stream_pa_hr_decoupling({"time": t2, "heartrate": [145.0] * m_len, "velocity_smooth": vel_prog, "grade_smooth": grade2}) is None

    # Enrich missing pa_hr_decoupling + recompute local Time-in-Zones
    raw_in = ActivityIn(
        activity_id="a_pahr",
        activity_date=today - timedelta(days=1),
        sport_type="Run",
        name="Easy Steady Run",
        duration_min=50.0,
        distance_km=9.0,
        avg_hr=148.0,
        max_hr=160.0,
        raw_tss=45.0,
        pa_hr_decoupling=None,
    )
    enriched = enrich_activities_with_stream_pahr([raw_in], {"a_pahr": {"time": t2, "heartrate": hr2, "velocity_smooth": vel2, "grade_smooth": grade2}})
    assert enriched[0].pa_hr_decoupling == pytest.approx(pahr_res["pa_hr_pct"], abs=0.05)

    zones = build_empirical_lt1_lt2_zones(150, 175, 195, 48.0)
    san_tiz = _san_run("a_tiz", today, duration_min=50.0)
    tiz = compute_stream_time_in_zones({"time": t2, "heartrate": hr2}, zones)
    assert tiz is not None
    assert sum(tiz.values()) == pytest.approx(50.0, abs=1.0)
    assert apply_local_stream_time_in_zones([san_tiz], {"a_tiz": {"time": t2, "heartrate": hr2}}, {"zones": zones}) == 1
    assert san_tiz.time_in_zones_min == tiz


def test_lt2_four_tier_hierarchy_and_lt1_wbgt_gating():
    today = date(2026, 6, 1)
    cfg = EngineConfig(max_hr_default=195, resting_hr_default=48)

    # Tier 4: Cold start when no curves/streams/tests
    t4 = estimate_candidate_lt2([], {}, [], max_hr_used=195, rhr_base=48.0, cfg=cfg, ref_date=today)
    assert t4["tier"] == 4
    assert t4["status"] == "COLD_START"
    assert t4["lt2_bpm"] == round(48.0 + 0.88 * (195 - 48.0))

    # Tier 3: 365d fallback -> STALE / LOW
    curve_365 = [{"window_days": 365, "duration_sec": 1200, "bpm": 182.0, "fetched_date": (today - timedelta(days=150)).isoformat()}]
    t3 = estimate_candidate_lt2([], {}, curve_365, max_hr_used=195, rhr_base=48.0, cfg=cfg, ref_date=today)
    assert t3["tier"] == 3
    assert t3["is_stale"] is True
    assert t3["confidence"] == "LOW"
    assert t3["lt2_bpm"] == round(182.0 * 0.95)

    # Tier 2: 90d HR Curve max(0.95*20m, 0.98*30m, 1.00*60m) with >= 85% MaxHR -> HIGH
    curve_90 = curve_365 + [
        {"window_days": 90, "duration_sec": 1200, "bpm": 185.0, "fetched_date": (today - timedelta(days=20)).isoformat()},
        {"window_days": 90, "duration_sec": 1800, "bpm": 182.0, "fetched_date": (today - timedelta(days=20)).isoformat()},
    ]
    t2 = estimate_candidate_lt2([], {}, curve_90, max_hr_used=195, rhr_base=48.0, cfg=cfg, ref_date=today)
    assert t2["tier"] == 2
    assert t2["is_stale"] is False
    assert t2["confidence"] == "HIGH"
    # 0.98 * 182 = 178.36 (178) > 0.95 * 185 = 175.75 (176)
    assert t2["lt2_bpm"] == 178

    # Tier 1: Formal lab test <= 90d beats Tier 2
    cfg_lab = EngineConfig(
        max_hr_default=195,
        resting_hr_default=48,
        hr_test_anchors=[{
            "id": "t_lab",
            "test_date": (today - timedelta(days=10)).isoformat(),
            "test_type": "LAB_LACTATE",
            "lt1_bpm": 154,
            "lt2_bpm": 176,
        }],
    )
    t1 = estimate_candidate_lt2([], {}, curve_90, max_hr_used=195, rhr_base=48.0, cfg=cfg_lab, ref_date=today)
    assert t1["tier"] == 1
    assert t1["lt2_bpm"] == 176
    assert t1["source"] == "LAB_TEST"

    # LT1 gating: Verify 26°C / 21°C dew point produces shade WBGT >= 22.3°C (gated out!)
    assert compute_wbgt_shade_c(26.0, 21.0) >= 22.3

    hot_drift = _san_run("hot1", today - timedelta(days=5), avg_hr=142.0, pa_hr=7.5, temp_c=26.0, dew_point_c=21.0)
    hilly_drift = _san_run("hill1", today - timedelta(days=6), avg_hr=144.0, pa_hr=7.0, elev_gain=400.0, distance_km=10.0)
    short_drift = _san_run("short1", today - timedelta(days=7), duration_min=35.0, avg_hr=145.0, pa_hr=7.2)
    cool_stable = [
        _san_run(f"st{i}", today - timedelta(days=10 + i * 7), avg_hr=148.0 + i, pa_hr=2.1)
        for i in range(4)
    ]

    # Hot/hilly/short runs must be excluded => only 4 stable runs => LOWER_BOUND (MEDIUM)
    lt1_lb = estimate_candidate_lt1(cool_stable + [hot_drift, hilly_drift, short_drift], {}, lt2_bpm=178, cfg=cfg, ref_date=today)
    assert lt1_lb["status"] == "LOWER_BOUND"
    assert lt1_lb["is_lower_bound"] is True
    assert lt1_lb["confidence"] == "MEDIUM"
    assert lt1_lb["qualifying_run_count"] == 4

    # Adding cool drifted runs at 156/158 bpm brackets LT1 < ~156 bpm
    cool_drifted = [
        _san_run("dr1", today - timedelta(days=4), avg_hr=156.0, pa_hr=6.2),
        _san_run("dr2", today - timedelta(days=12), avg_hr=158.0, pa_hr=6.8),
    ]
    lt1_br = estimate_candidate_lt1(cool_stable + cool_drifted, {}, lt2_bpm=178, cfg=cfg, ref_date=today)
    assert lt1_br["status"] == "BRACKETED"
    assert lt1_br["is_lower_bound"] is False
    # Streamless Intervals.icu-supplied Pa:Hr decoupling is capped at MEDIUM LT1 weight
    assert lt1_br["confidence"] == "MEDIUM"
    assert 148 <= lt1_br["lt1_bpm"] <= 154

    # < 3 qualifying runs -> Friel 89% LT2 cold-start fallback
    lt1_cs = estimate_candidate_lt1(cool_stable[:2], {}, lt2_bpm=178, cfg=cfg, ref_date=today)
    assert lt1_cs["status"] == "COLD_START"
    assert lt1_cs["lt1_bpm"] == round(0.89 * 178)


def test_propose_confirm_governance_migration_and_overrides():
    # Legacy INTERVALS_ICU source must migrate cleanly to CONFIRMED baseline without locking lthr_override_bpm
    c_mig = EngineConfig()
    c_mig.apply_persisted({"lthr_source": "INTERVALS_ICU", "lthr_override_bpm": 174})
    assert c_mig.lthr_source == "CONFIRMED"
    assert c_mig.confirmed_lt2_bpm == 174
    assert c_mig.lthr_override_bpm == 0

    today = date(2026, 6, 1)
    well = [WellnessDay(day=today - timedelta(days=i), rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5) for i in range(10)]
    acts = [_san_run(f"s{i}", today - timedelta(days=5 + i * 7), avg_hr=151.0 + (i % 2), pa_hr=2.2) for i in range(4)]
    hr_curves = [{"window_days": 90, "duration_sec": 1200, "bpm": 190.0, "fetched_date": today.isoformat()}]  # -> LT2 = 180

    # Confirmed baseline was 172 LT2 / 145 LT1 => >= 2 bpm shift must propose without auto-applying
    cfg = EngineConfig(
        max_hr_default=198,
        resting_hr_default=48,
        hr_zone_model="EMPIRICAL_LT1_LT2",
        confirmed_lt1_bpm=145,
        confirmed_lt2_bpm=172,
        lt1_source="CONFIRMED",
        lthr_source="CONFIRMED",
    )
    res = evaluate_hr_zones_full(acts, well, cfg, hr_curve_points=hr_curves, reference_date=today)
    assert res["lt1_bpm"] == 145
    assert res["lt2_bpm"] == 172
    assert res["pending_proposal"]["has_proposal"] is True
    assert res["pending_proposal"]["proposed_lt2_bpm"] == 180
    assert res["pending_proposal"]["proposed_lt1_bpm"] >= 150

    # Dismissing proposal suppresses exact same candidate within 14d...
    cfg.dismissed_zone_proposal = normalize_dismissed_zone_proposal({
        "lt1_bpm": res["pending_proposal"]["proposed_lt1_bpm"],
        "lt2_bpm": res["pending_proposal"]["proposed_lt2_bpm"],
        "dismissed_at": (today - timedelta(days=5)).isoformat(),
    })
    res_sup = evaluate_hr_zones_full(acts, well, cfg, hr_curve_points=hr_curves, reference_date=today)
    assert res_sup["pending_proposal"]["has_proposal"] is False

    # ...unless a newer lab/field test anchor arrives after dismissed_at
    cfg.hr_test_anchors = normalize_hr_test_anchors([{
        "id": "t_new",
        "test_date": (today - timedelta(days=1)).isoformat(),
        "test_type": "LAB_LACTATE",
        "lt1_bpm": 152,
        "lt2_bpm": 180,
    }])
    res_unsup = evaluate_hr_zones_full(acts, well, cfg, hr_curve_points=hr_curves, reference_date=today)
    assert res_unsup["pending_proposal"]["has_proposal"] is True

    # Independent manual overrides lock without proposing shifts on locked thresholds
    cfg_lock = EngineConfig(max_hr_default=198, lt1_override_bpm=150, lthr_override_bpm=175)
    res_lock = evaluate_hr_zones_full(acts, well, cfg_lock, hr_curve_points=hr_curves, reference_date=today)
    assert res_lock["lt1_bpm"] == 150
    assert res_lock["lt2_bpm"] == 175
    assert res_lock["lt1_confidence"] == "LOCKED"
    assert res_lock["confidence"] == "LOCKED"
    assert res_lock["pending_proposal"]["has_proposal"] is False


def test_intervals_parsers_backfill_put_zones_and_sqlite_crud(tmp_path):
    db_file = str(tmp_path / "test_hr.db")
    DB.init_db(db_file)

    # Profile parser exposes run_sport_settings_id & intervals_hr_zones
    prof = parse_athlete_hr_profile({
        "id": "i999",
        "icu_resting_hr": 47,
        "sportSettings": [
            {"id": 11, "types": ["Ride"], "lthr": 165},
            {"id": 22, "types": ["Run", "TrailRun"], "lthr": 176, "max_hr": 198, "hr_zones": [138, 152, 165, 176, 198]},
        ],
    })
    assert prof["run_sport_settings_id"] == "22"
    assert prof["lthr"] == 176
    assert prof["intervals_hr_zones"] == [138, 152, 165, 176, 198]

    # HR curves parser discards < 12s spikes and parses both 90d & 365d curves
    hc = parse_hr_curve_response({
        "list": [
            {"id": "90d", "secs": [5, 15, 1200], "values": [205, 196, 184], "activity_id": ["a1", "a2", "a3"]},
            {"id": "365d", "secs": [1800], "values": [179], "activity_ids": ["a4"]},
        ]
    }, fetched_date="2026-06-01")
    assert len(hc) == 3
    assert not any(p["duration_sec"] < 12 for p in hc)
    assert DB.save_hr_curve_points(hc, db_path=db_file) == 3
    loaded_hc = DB.load_hr_curve_points(db_path=db_file)
    assert len(loaded_hc) == 3 and loaded_hc[0]["window_days"] == 90

    # Stream parser handles list-of-objects, doubles half-cadence (< 120 spm), and compacts > 900 samples to 5s
    raw_1hz = [
        {"type": "time", "data": list(range(1200))},
        {"type": "heartrate", "data": [150.0] * 1200},
        {"type": "velocity_smooth", "data": [3.2] * 1200},
        {"type": "cadence", "data": [88] * 1200},
    ]
    parsed_s = parse_activity_streams_response(raw_1hz)
    assert parsed_s is not None
    assert parsed_s["cadence"][0] == pytest.approx(176.0)
    compact = compact_activity_stream(parsed_s, target_step_sec=5)
    assert compact["sample_step_sec"] == 5
    assert len(compact["time"]) == 240

    # SQLite stream CRUD + backfill 404 negative cache & 429 graceful halt
    today = date(2026, 6, 1)
    acts = [
        ActivityIn(activity_id="ok_run", activity_date=today - timedelta(days=1), sport_type="Run", name="Ok", duration_min=45.0, distance_km=8.0, raw_tss=40.0),
        ActivityIn(activity_id="missing_404", activity_date=today - timedelta(days=2), sport_type="Run", name="NoStream", duration_min=45.0, distance_km=8.0, raw_tss=40.0),
        ActivityIn(activity_id="hit_429", activity_date=today - timedelta(days=3), sport_type="Run", name="RateLim", duration_min=45.0, distance_km=8.0, raw_tss=40.0),
        ActivityIn(activity_id="after_429", activity_date=today - timedelta(days=4), sport_type="Run", name="AfterLim", duration_min=45.0, distance_km=8.0, raw_tss=40.0),
    ]

    class _FakeClient:
        def __init__(self):
            self.calls = []

        def fetch_activity_streams(self, aid):
            self.calls.append(aid)
            if aid == "ok_run":
                return compact
            if aid == "missing_404":
                return None
            if aid == "hit_429":
                raise IntervalsAPIError("Rate limited", status_code=429)
            return compact

    fc = _FakeClient()
    bf1 = backfill_activity_streams(fc, acts, db_path=db_file, max_per_sync=10, window_days=180, sleep_sec=0.0, today_ref=today)
    assert bf1["fetched_ok"] == 1
    assert bf1["marked_unavailable"] == 1
    assert bf1["rate_limited"] is True
    assert fc.calls == ["ok_run", "missing_404", "hit_429"]
    assert DB.load_cached_stream_ids(db_path=db_file) == {"ok_run", "missing_404"}
    assert list(DB.load_activity_streams(db_path=db_file).keys()) == ["ok_run"]

    # Second pass skips both ok_run and UNAVAILABLE missing_404, picking up at hit_429
    fc.calls.clear()

    class _FakeClient2:
        def fetch_activity_streams(self, aid):
            fc.calls.append(aid)
            return compact

    bf2 = backfill_activity_streams(_FakeClient2(), acts, db_path=db_file, max_per_sync=10, window_days=180, sleep_sec=0.0, today_ref=today)
    assert bf2["fetched_ok"] == 2
    assert fc.calls == ["hit_429", "after_429"]

    # Prune old streams
    DB.save_activity_streams([
        {"activity_id": "ancient_run", "activity_date": "2025-01-01", "status": "OK", "sample_step_sec": 5, "payload": compact}
    ], db_path=db_file)
    deleted = DB.prune_old_activity_streams(keep_days=185, db_path=db_file, today_ref=today)
    assert deleted == 1
    assert "ancient_run" not in DB.load_activity_streams(db_path=db_file)

    # IntervalsClient.update_run_hr_zones PUT request payload check
    client = IntervalsClient("i999", "secret")
    requests_sent = []

    def _fake_req(method, path, body=None, max_retries=2):
        requests_sent.append((method, path, body))
        if method == "GET":
            return {"id": "i999", "sportSettings": [{"id": 77, "types": ["Run"], "lthr": 170}]}
        return {"id": 77, **body}

    client._request = _fake_req  # type: ignore[method-assign]
    z_out = build_empirical_lt1_lt2_zones(152, 178, 202, 50.0)
    put_res = client.update_run_hr_zones(lthr_bpm=178, zones=z_out, max_hr=202)
    assert put_res["ok"] is True
    assert requests_sent[1][0] == "PUT"
    assert requests_sent[1][1] == "/athlete/i999/sport-settings/77"
    assert requests_sent[1][2]["lthr"] == 178
    assert requests_sent[1][2]["hr_zones"] == [137, 152, 165, 178, 202]
    assert requests_sent[1][2]["max_hr"] == 202


def test_api_zone_governance_sync_preservation_and_frontend_wiring(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = os.path.join(tmpdir, "zones_api.db")
        orig_db = DB.DB_PATH
        orig_cfg_dump = M.cfg.export_persisted()

        DB.DB_PATH = test_db
        try:
            DB.init_db(test_db)
            for fn_name in (
                "load_activities",
                "load_wellness",
                "load_races",
                "load_prescriptions",
                "load_pace_curve_points",
                "load_hr_curve_points",
                "save_hr_curve_points",
                "load_activity_streams",
                "save_settings",
                "save_activities",
                "save_wellness",
                "save_races",
                "has_only_seed_data",
            ):
                if hasattr(M, fn_name):
                    orig_fn = getattr(DB, fn_name)
                    monkeypatch.setattr(M, fn_name, lambda *a, _f=orig_fn, **kw: _f(*a, **{**kw, "db_path": test_db}))
            monkeypatch.setattr(M, "load_race_course", lambda rid: DB.load_race_course(rid, db_path=test_db))
            monkeypatch.setattr(M, "get_backup_status", lambda *a, **kw: {"status": "ok"})
            monkeypatch.setattr(M, "add_system_log", lambda *a, **kw: None)
            today = date.today()
            M.cfg.apply_persisted({
                "hr_zone_model": "EMPIRICAL_LT1_LT2",
                "max_hr_default": 198,
                "resting_hr_default": 48,
                "confirmed_lt1_bpm": 146,
                "confirmed_lt2_bpm": 170,
                "lt1_source": "CONFIRMED",
                "lthr_source": "CONFIRMED",
                "intervals_athlete_id": "i1",
                "intervals_api_key": "fake_key",
            })
            DB.save_wellness([WellnessDay(day=today - timedelta(days=i), rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5) for i in range(10)], db_path=test_db)
            DB.save_activities([
                ActivityIn(
                    activity_id=f"s_api_{i}",
                    activity_date=today - timedelta(days=4 + i * 6),
                    sport_type="Run",
                    name="Steady Cool Run",
                    duration_min=55.0,
                    distance_km=10.0,
                    avg_hr=152.0,
                    max_hr=164.0,
                    raw_tss=50.0,
                    pa_hr_decoupling=2.2,
                )
                for i in range(4)
            ], db_path=test_db)
            DB.save_hr_curve_points([{"window_days": 90, "duration_sec": 1200, "bpm": 188.0, "fetched_date": today.isoformat()}], db_path=test_db)
            M._invalidate_state_cache()

            # 1. sync_to_intervals failure returns non-fatal warning after local apply
            class _FailingSyncClient:
                def __init__(self, aid, key):
                    pass

                def update_run_hr_zones(self, **kwargs):
                    raise IntervalsAPIError("Simulated Intervals outage", status_code=502)

            monkeypatch.setattr(M, "IntervalsClient", _FailingSyncClient)
            res_apply = M.apply_zone_proposal(M.ZoneProposalApplyRequest(sync_to_intervals=True))
            assert res_apply["status"] == "APPLIED"
            assert res_apply["zones"]["lt2_bpm"] == 179
            assert "Intervals.icu sync failed" in res_apply["intervals_sync"]["warning"]

            # 2. Dismiss proposal
            res_dis = M.dismiss_zone_proposal(M.ZoneProposalDismissRequest(lt1_bpm=150, lt2_bpm=179))
            assert res_dis["status"] == "DISMISSED"
            assert M.cfg.dismissed_zone_proposal["lt2_bpm"] == 179

            # 3. Log & delete HR test anchor
            res_log = M.log_hr_test_anchor(M.HrTestCreateRequest(
                test_date=today - timedelta(days=2), test_type="LAB_LACTATE", lt1_bpm=153, lt2_bpm=177, notes="Blood lactate step"
            ))
            assert res_log["status"] == "LOGGED"
            tid = res_log["test"]["id"]
            res_del = M.delete_hr_test_anchor(tid)
            assert res_del["status"] == "DELETED"

            # 4. Calibration test schedule & dismiss/cancel
            res_sched = M.schedule_calibration_test(M.CalibrationTestScheduleRequest(test_type="LTHR_30M", scheduled_date=today + timedelta(days=2)))
            assert res_sched["status"] == "SCHEDULED"
            assert M.cancel_or_dismiss_calibration_test()["status"] == "UPDATED"
            assert M.cfg.scheduled_calibration_test is None

            # 5. sync_from_intervals never overwrites AdaptRun LTHR ownership
            M.cfg.lthr_override_bpm = 177

            class _MockSyncClient:
                def __init__(self, aid, key):
                    pass

                def fetch_multi_year(self, oldest, newest):
                    return ([
                        ActivityIn(activity_id="icu_1", activity_date=today, sport_type="Run", name="Run", duration_min=45.0, distance_km=9.0, avg_hr=150.0, raw_tss=45.0)
                    ], [WellnessDay(day=today, rhr=47.0, hrv_rmssd=68.0, sleep_hours=7.6)])

                def fetch_run_pace_curves(self):
                    return []

                def fetch_run_hr_curves(self):
                    return [{"window_days": 90, "duration_sec": 1200, "bpm": 186.0, "fetched_date": today.isoformat()}]

                def fetch_activity_streams(self, aid):
                    return None

                def fetch_race_events(self, oldest, newest):
                    return []

                def fetch_athlete_hr_profile(self):
                    return {"lthr": 162, "max_hr": 200, "resting_hr": 47, "weight_kg": 70.0}

            monkeypatch.setattr(M, "IntervalsClient", _MockSyncClient)
            res_sync = M.sync_from_intervals(M.IntervalsSyncRequest(lookback_days=30, replace_existing=False))
            assert "synced_lthr" not in res_sync
            assert M.cfg.lthr_override_bpm == 177
            # Issue #12: confirmed Max HR (set by apply above) is protected from Intervals.icu profile sync
            assert M.cfg.confirmed_max_hr_bpm > 0
            assert M.cfg.max_hr_default == 198
        finally:
            DB.DB_PATH = orig_db
            M.cfg.apply_persisted(orig_cfg_dump)
            M._invalidate_state_cache()

    # 6. Frontend payload contract & button handler wiring check
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    hr_js = open(os.path.join(base_dir, "frontend", "js", "hr_zones.js"), encoding="utf-8").read()
    app_js = open(os.path.join(base_dir, "frontend", "app.js"), encoding="utf-8").read()
    html = open(os.path.join(base_dir, "frontend", "index.html"), encoding="utf-8").read()

    for expected_key in ("prop.reasons", "prop.zone_diffs", "a.peak_hr", "a.implied_lt2", "r.steady_hr", "r.pa_hr_pct", "res.lthr", "BRACKETED"):
        assert expected_key in hr_js, f"Missing aligned key {expected_key} in hr_zones.js"
    for bad_cls in ("btn-primary", "btn-secondary", "btn-ghost", "btn-sm"):
        assert bad_cls not in hr_js

    onclick_fns = set(re.findall(r'onclick="([a-zA-Z0-9_]+)\(', hr_js))
    assert onclick_fns == {
        "syncZonesToIntervals",
        "applyZoneProposal",
        "dismissZoneProposal",
        "deleteHrTestAnchor",
        "logHrTestAnchor",
        "cancelCalibrationTest",
        "scheduleCalibrationTest",
        "dismissCalibrationPrompt",
    }
    for fn in onclick_fns:
        assert f"export async function {fn}(" in hr_js
        assert fn in app_js

    for dom_id in ("calLt1Override", "zoneProposalCard", "calibrationPromptBannerToday", "calibrationPromptBannerLab", "hrEvidenceDrawer"):
        assert f'id="{dom_id}"' in html


def test_lt1_asymmetric_heat_gating_acclimated_seasonal_and_hill_relaxation():
    today = date(2026, 7, 15)
    cfg = EngineConfig(max_hr_default=198, resting_hr_default=48)

    # Verify WBGT test temperatures match ACSM bands
    wbgt_yellow = compute_wbgt_shade_c(26.0, 19.0)
    wbgt_red = compute_wbgt_shade_c(28.0, 24.0)
    wbgt_black = compute_wbgt_shade_c(31.0, 26.0)
    assert 22.3 <= wbgt_yellow < 25.7
    assert 25.7 <= wbgt_red < 27.8
    assert wbgt_black >= 27.8

    # 1. Asymmetric heat gating: warm <5% stable runs included; unacclimated YELLOW drift & BLACK excluded
    warm_stable = [
        _san_run(f"ws{i}", today - timedelta(days=5 + i * 7), avg_hr=149.0 + i, pa_hr=2.8, temp_c=26.0, dew_point_c=19.0)
        for i in range(3)
    ]
    black_stable = _san_run("blk1", today - timedelta(days=3), avg_hr=155.0, pa_hr=3.0, temp_c=31.0, dew_point_c=26.0)
    yellow_drift_1 = _san_run("yd1", today - timedelta(days=6), avg_hr=157.0, pa_hr=6.4, temp_c=26.0, dew_point_c=19.0)

    res_asym = estimate_candidate_lt1(
        warm_stable + [black_stable, yellow_drift_1],
        {},
        lt2_bpm=178,
        cfg=cfg,
        ref_date=today,
        heat_acclimation_pct=20.0,
    )
    assert res_asym["status"] == "LOWER_BOUND"
    assert res_asym["lt1_tier"] == "WARM_STABLE_180D"
    d_asym = res_asym["filter_diagnostics"]
    assert d_asym["warm_stable_included"] == 3
    assert d_asym["excluded_extreme_heat"] == 1
    assert d_asym["excluded_hot_drift"] == 1
    assert d_asym["acclimated_yellow_included"] == 0

    # 2. Heat-acclimated YELLOW fallback (>= 80%): promotes YELLOW drift, keeps RED drift excluded, caps confidence at MEDIUM
    yellow_drift_2 = _san_run("yd2", today - timedelta(days=14), avg_hr=159.0, pa_hr=6.8, temp_c=26.0, dew_point_c=19.0)
    red_drift = _san_run("rd1", today - timedelta(days=8), avg_hr=144.0, pa_hr=7.5, temp_c=28.0, dew_point_c=24.0)

    res_accl = estimate_candidate_lt1(
        warm_stable + [yellow_drift_1, yellow_drift_2, red_drift],
        {},
        lt2_bpm=178,
        cfg=cfg,
        ref_date=today,
        heat_acclimation_pct=85.0,
    )
    assert res_accl["status"] == "BRACKETED"
    assert res_accl["lt1_tier"] == "HEAT_ACCLIMATED_180D"
    assert res_accl["confidence"] == "MEDIUM"
    # Bracket-edge midpoint of top 2 stable (150, 151 -> 150.5) and drift floor (157, 159 -> 158.0) = 154
    assert 148 <= res_accl["lt1_bpm"] <= 155
    d_accl = res_accl["filter_diagnostics"]
    assert d_accl["acclimated_yellow_included"] == 2
    assert d_accl["excluded_hot_drift"] == 1  # red_drift stayed excluded

    # 3. Seasonal 365d fallback: 1 run in 180d + 3 cool runs at 210..240d rescues from COLD_START at MEDIUM confidence
    season_runs = [
        _san_run("rec1", today - timedelta(days=10), avg_hr=150.0, pa_hr=2.5),
        _san_run("old1", today - timedelta(days=210), avg_hr=149.0, pa_hr=2.2),
        _san_run("old2", today - timedelta(days=225), avg_hr=151.0, pa_hr=2.4),
        _san_run("old3", today - timedelta(days=240), avg_hr=155.0, pa_hr=6.0),
    ]
    res_season = estimate_candidate_lt1(season_runs, {}, lt2_bpm=178, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    assert res_season["status"] == "BRACKETED"
    assert res_season["lt1_tier"] == "SEASONAL_365D"
    assert res_season["confidence"] == "MEDIUM"
    assert res_season["filter_diagnostics"]["window_days"] == 365
    assert res_season["filter_diagnostics"]["seasonal_365d_included"] == 3

    t_hill = list(range(0, 3000, 5))
    hr_hill = [132.0 if idx < 120 else 150.0 for idx in range(len(t_hill))]
    vel_hill = [2.9] * len(t_hill)
    grade_hill = [2.8] * len(t_hill)
    stream_hill = {"time": t_hill, "heartrate": hr_hill, "velocity_smooth": vel_hill, "grade_smooth": grade_hill}

    hilly_ok = [_san_run(f"h_ok_{i}", today - timedelta(days=10 + i * 7), elev_gain=280.0, distance_km=10.0) for i in range(3)]
    hilly_no_stream = _san_run("h_nostream", today - timedelta(days=4), elev_gain=280.0, distance_km=10.0, pa_hr=6.5)
    hilly_too_steep = _san_run("h_steep", today - timedelta(days=5), elev_gain=350.0, distance_km=10.0)
    streams_map = {**{r.activity_id: stream_hill for r in hilly_ok}, "h_steep": stream_hill}

    res_hill = estimate_candidate_lt1(
        hilly_ok + [hilly_no_stream, hilly_too_steep],
        streams_map,
        lt2_bpm=178,
        cfg=cfg,
        ref_date=today,
        heat_acclimation_pct=0.0,
    )
    assert res_hill["status"] == "LOWER_BOUND"
    assert res_hill["qualifying_run_count"] == 3
    assert res_hill["filter_diagnostics"]["excluded_hilly"] == 2

    # 5. evaluate_hr_zones_full exposes lt1_tier + evidence.lt1_filter_diagnostics, and frontend renders them
    full = evaluate_hr_zones_full(
        warm_stable + [black_stable, _san_run("short_1", today - timedelta(days=2), duration_min=30.0)],
        [WellnessDay(day=today, rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5)],
        cfg,
        reference_date=today,
        heat_acclimation_pct=25.0,
    )
    assert full["lt1_tier"] == "WARM_STABLE_180D"
    assert full["evidence"]["lt1_filter_diagnostics"]["excluded_short"] == 1
    assert full["evidence"]["lt1_filter_diagnostics"]["excluded_extreme_heat"] == 1

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    hr_js = open(os.path.join(base_dir, "frontend", "js", "hr_zones.js"), encoding="utf-8").read()
    for token in ("lt1_filter_diagnostics", "WARM_STABLE", "ACCLIMATED_YELLOW", "SEASONAL_365D"):
        assert token in hr_js


def test_stream_hr_curve_fallbacks_priority_and_focus_backfill(tmp_path):
    from datetime import datetime
    import backend.scheduler as sched_mod

    # 1. parse_activity_streams_response: nested {"data": [...]} dict, fixed_heartrate, heart_rate, ga_velocity
    parsed_nested = parse_activity_streams_response({
        "time": {"data": list(range(60))},
        "fixed_heartrate": {"data": [148.0] * 60},
        "velocity_smooth": {"data": [3.1] * 60},
        "ga_velocity": {"data": [3.2] * 60},
    })
    assert parsed_nested is not None
    assert parsed_nested["heartrate"][0] == pytest.approx(148.0)
    assert parsed_nested["gap"][0] == pytest.approx(3.2)

    parsed_hr_alias = parse_activity_streams_response([
        {"type": "time", "data": list(range(45))},
        {"type": "heart_rate", "data": [151.0] * 45},
    ])
    assert parsed_hr_alias is not None and parsed_hr_alias["heartrate"][0] == pytest.approx(151.0)

    # 2. fetch_activity_streams falls back from 400/422 on types= to unfiltered /streams.json
    client = IntervalsClient("i1", "tok")
    tried_stream_paths = []

    def _mock_req_streams(method, path, body=None, max_retries=2):
        tried_stream_paths.append(path)
        if "types=" in path:
            raise IntervalsAPIError("Unknown stream type", status_code=400)
        return [
            {"type": "time", "data": list(range(60))},
            {"type": "heartrate", "data": [146.0] * 60},
            {"type": "velocity_smooth", "data": [3.0] * 60},
        ]

    client._request = _mock_req_streams  # type: ignore[method-assign]
    s_ok = client.fetch_activity_streams("act_fb_1")
    assert s_ok is not None
    assert len(tried_stream_paths) == 3
    assert tried_stream_paths[-1] == "/activity/act_fb_1/streams.json"

    # 3. fetch_run_hr_curves falls back to /activity-hr-curves when /hr-curves fails
    tried_hc_paths = []

    def _mock_req_hc(method, path, body=None, max_retries=2):
        tried_hc_paths.append(path)
        if "/activity-hr-curves" not in path:
            raise IntervalsAPIError("Not found", status_code=404)
        return {"list": [{"id": "90d", "secs": [1200], "values": [184]}]}

    client._request = _mock_req_hc  # type: ignore[method-assign]
    hc_pts = client.fetch_run_hr_curves()
    assert len(hc_pts) == 1 and hc_pts[0]["bpm"] == pytest.approx(184.0)
    assert any("/activity-hr-curves" in p for p in tried_hc_paths)

    # 4. backfill_activity_streams prioritizes >=45m steady runs ahead of newer short/interval runs
    db_file = str(tmp_path / "prio.db")
    DB.init_db(db_file)
    today = date(2026, 7, 20)
    acts_prio = [
        ActivityIn(activity_id="short_new", activity_date=today, sport_type="Run", name="Shakeout", duration_min=25.0, distance_km=4.5, raw_tss=22.0),
        ActivityIn(activity_id="interval_new", activity_date=today - timedelta(days=1), sport_type="Run", name="Track Intervals", duration_min=55.0, distance_km=11.0, raw_tss=75.0, is_interval_or_race=True),
        ActivityIn(activity_id="steady_45_old", activity_date=today - timedelta(days=15), sport_type="Run", name="Steady Easy", duration_min=52.0, distance_km=9.5, raw_tss=50.0),
    ]
    fetched_order = []

    class _PrioClient:
        def fetch_activity_streams(self, aid):
            fetched_order.append(aid)
            if aid == "short_new":
                return None
            return {"sample_step_sec": 5, "time": [0, 5, 10], "heartrate": [145.0, 145.0, 145.0]}

    pc = _PrioClient()
    r_p1 = backfill_activity_streams(pc, acts_prio, db_path=db_file, max_per_sync=1, window_days=180, sleep_sec=0.0, today_ref=today)
    assert fetched_order == ["steady_45_old"]
    assert r_p1["fetched_ok"] == 1

    # Verify retry_unavailable_if_empty=True retries previous UNAVAILABLE row when zero OK streams exist
    db_retry = str(tmp_path / "retry_unavail.db")
    DB.init_db(db_retry)
    DB.save_activity_streams([{
        "activity_id": "steady_45_old",
        "activity_date": (today - timedelta(days=15)).isoformat(),
        "status": "UNAVAILABLE",
        "sample_step_sec": 1,
        "payload": {},
        "fetched_date": today.isoformat(),
    }], db_path=db_retry)
    fetched_order.clear()
    r_retry = backfill_activity_streams(pc, [acts_prio[2]], db_path=db_retry, max_per_sync=5, window_days=180, sleep_sec=0.0, today_ref=today, retry_unavailable_if_empty=True)
    assert fetched_order == ["steady_45_old"]
    assert r_retry["fetched_ok"] == 1
    assert "steady_45_old" in DB.load_activity_streams(db_path=db_retry)

    # 5. run_focus_delta_sync backfills older missing streams & empty hr_curves even when recent 3d has 0 acts
    db_focus = str(tmp_path / "focus_hist.db")
    DB.init_db(db_focus)
    hist_day = today - timedelta(days=25)
    DB.save_activities([
        ActivityIn(activity_id="hist_steady", activity_date=hist_day, sport_type="Run", name="Steady Base", duration_min=55.0, distance_km=10.0, avg_hr=148.0, raw_tss=52.0)
    ], db_path=db_focus)

    orig_client_cls = sched_mod.IntervalsClient
    try:
        class _FocusHistClient:
            def __init__(self, aid, key):
                pass

            def fetch_multi_year(self, oldest, newest):
                return ([], [])

            def fetch_run_hr_curves(self):
                return [{"window_days": 90, "duration_sec": 1200, "bpm": 182.0, "fetched_date": today.isoformat()}]

            def fetch_activity_streams(self, aid):
                if aid == "hist_steady":
                    return {"sample_step_sec": 5, "time": list(range(0, 3000, 5)), "heartrate": [148.0] * 600, "velocity_smooth": [3.0] * 600}
                return None

        sched_mod.IntervalsClient = _FocusHistClient
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False
        f_res = sched_mod.run_focus_delta_sync(
            EngineConfig(intervals_athlete_id="i1", intervals_api_key="secret"),
            lookback_days=3,
            min_interval_sec=300,
            now=datetime(2026, 7, 20, 9, 0, 0),
            db_path=db_focus,
        )
        assert f_res["status"] == "SYNCED"
        assert f_res["changed"] is True
        assert f_res["streams_fetched"] == 1
        assert f_res["hr_curves_saved"] == 1
        assert "hist_steady" in DB.load_activity_streams(db_path=db_focus)
        assert len(DB.load_hr_curve_points(db_path=db_focus)) == 1
    finally:
        sched_mod.IntervalsClient = orig_client_cls
        with sched_mod._SCHEDULER_LOCK:
            sched_mod._last_focus_sync_ts = None
            sched_mod._focus_sync_in_progress = False


def test_calibration_prompts_workouts_selection_and_auto_detection():
    today = date(2026, 6, 3)  # Wednesday
    cfg = EngineConfig(max_hr_default=195, resting_hr_default=48)
    zones_stale = estimate_lthr_and_zones([], [], cfg)
    zones_stale.update({
        "lt1_bpm": 150,
        "lt2_bpm": 175,
        "lthr_bpm": 175,
        "lt2_is_stale": True,
        "lt2_anchor_age_days": 110,
        "lt1_is_lower_bound": False,
        "lt1_unbracketed_span_days": 0,
    })
    green_metrics = {"state_tag": "NORMAL", "rtr_gate_active": False, "post_race_recovery_active": False}
    green_adapt = {"severity": 0, "status": "READY"}

    # Prompt triggers LTHR_30M on GREEN readiness in Build phase
    prompt = evaluate_calibration_test_prompt(zones_stale, green_metrics, green_adapt, {"active_phase": "Build"}, [], cfg, today=today)
    assert prompt["available"] is True
    assert prompt["status"] == "PROMPT"
    assert prompt["test_type"] == "LTHR_30M"

    # Blocked in Taper / AMBER+ severity / upcoming A race <= 14d
    for bad_phase, bad_sev, near_races in [
        ("Taper", 0, []),
        ("Build", 1, []),
        ("Build", 0, [RaceGoal(race_id="rA", name="10K", race_date=today + timedelta(days=10), distance_km=10.0, priority="A")]),
    ]:
        gated = evaluate_calibration_test_prompt(zones_stale, green_metrics, {"severity": bad_sev, "status": "READY"}, {"active_phase": bad_phase}, near_races, cfg, today=today)
        assert gated["status"] == "GATED"

    # Scheduled override integrates with workout selector, planner syntax, and compliance
    cfg.scheduled_calibration_test = normalize_scheduled_calibration_test({"test_type": "LTHR_30M", "scheduled_date": today.isoformat()})
    sched_p = evaluate_calibration_test_prompt(zones_stale, green_metrics, green_adapt, {"active_phase": "Build"}, [], cfg, today=today)
    assert sched_p["status"] == "SCHEDULED"

    wo_lthr = build_structured_workout("CALIBRATION_LTHR_30M", zones_stale)
    wo_aet = build_structured_workout("CALIBRATION_AET_60M", zones_stale)
    assert "30m LTHR" in wo_lthr["title"] and "30m" in wo_lthr["intervals_icu_syntax"]
    assert "60m AeT" in wo_aet["title"] and "60m" in wo_aet["intervals_icu_syntax"]

    comp = evaluate_workout_compliance(
        PrescriptionRecord(
            day=today,
            workout_type="CALIBRATION_LTHR_30M",
            title="30m LTHR Calibration Test",
            target_duration_min=55,
            target_zone="Z4",
            target_quality_min=30.0,
        ),
        [_san_run("cal_done", today, duration_min=52.0, distance_km=10.5, avg_hr=168.0, is_interval=True, name="[AdaptRun] 30m LTHR Calibration Test")],
        zones_info=zones_stale,
    )
    assert comp["compliance_score"] >= 90

    # Auto-detection: 15m warmup @ 135 bpm, then 30m max block (10m @ 166 bpm + 20m @ 178 bpm), then 5m @ 130 bpm
    t_test = list(range(0, 3000, 5))
    hr_test = []
    for ts in t_test:
        if ts < 900:
            hr_test.append(135.0)
        elif ts < 1500:
            hr_test.append(166.0)
        elif ts < 2700:
            hr_test.append(178.0)
        else:
            hr_test.append(130.0)
    cal_act = _san_run("cal_auto_1", today, duration_min=50.0, distance_km=11.0, avg_hr=158.0, is_interval=True, name="[AdaptRun] 30m LTHR Calibration Test")
    detected = detect_completed_calibration_tests([cal_act], {"cal_auto_1": {"time": t_test, "heartrate": hr_test}})
    assert len(detected) == 1
    assert detected[0]["test_type"] == "LTHR_30M"
    assert detected[0]["lt2_bpm"] == 178


def test_s6_lt1_bracket_edge_lt2_maximality_regression_pahr_and_edge_peaks():
    today = date(2026, 7, 1)
    cfg = EngineConfig(max_hr_default=195, resting_hr_default=48)

    # 1. Polarized 80/20 test: 18x140 + 3x152 + 2x160 -> LT1 ~156 bpm (never collapsed to 140)
    pol_runs = (
        [_san_run(f"e{i}", today - timedelta(days=i * 3 + 1), avg_hr=140.0, pa_hr=2.0) for i in range(18)]
        + [_san_run(f"m{i}", today - timedelta(days=i * 5 + 2), avg_hr=152.0, pa_hr=2.5) for i in range(3)]
        + [_san_run(f"d{i}", today - timedelta(days=i * 7 + 4), avg_hr=160.0, pa_hr=6.2) for i in range(2)]
    )
    res_pol = estimate_candidate_lt1(pol_runs, {}, lt2_bpm=182, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    assert res_pol["status"] == "BRACKETED"
    assert res_pol["lt1_bpm"] == 156

    # LOWER_BOUND never proposes lowering confirmed LT1=155
    cfg_lb = EngineConfig(
        max_hr_default=195, resting_hr_default=48,
        confirmed_lt1_bpm=155, confirmed_lt2_bpm=178,
        lt1_source="CONFIRMED", lthr_source="CONFIRMED",
    )
    lb_runs = [_san_run(f"lb{i}", today - timedelta(days=i * 5 + 1), avg_hr=146.0 + (i % 2), pa_hr=2.0) for i in range(5)]
    well = [WellnessDay(day=today, rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5)]
    full_lb = evaluate_hr_zones_full(lb_runs, well, cfg_lb, reference_date=today, heat_acclimation_pct=0.0)
    assert full_lb["lt1_bpm"] == 155
    assert full_lb["pending_proposal"]["has_proposal"] is False

    # 2. 60m easy run at 80.5% MaxHR and 20m at 85% MaxHR do not emit HIGH/MEDIUM LT2 downward proposals
    cfg_lt2 = EngineConfig(
        max_hr_default=200, resting_hr_default=48,
        confirmed_lt1_bpm=155, confirmed_lt2_bpm=180,
        lt1_source="CONFIRMED", lthr_source="CONFIRMED",
    )
    easy60 = _san_run("e60", today - timedelta(days=5), duration_min=65.0)
    mod20 = _san_run("m20", today - timedelta(days=10), duration_min=25.0)
    streams_sub = {
        "e60": {"time": list(range(0, 3900, 10)), "heartrate": [161.0] * 390},  # 80.5% of 200
        "m20": {"time": list(range(0, 1500, 10)), "heartrate": [170.0] * 150},  # 85.0% of 200
    }
    full_sub = evaluate_hr_zones_full([easy60, mod20], well, cfg_lt2, activity_streams=streams_sub, reference_date=today)
    assert full_sub["lt2_confidence"] == "LOW"
    assert full_sub["lt2_status"] == "STALE"
    assert full_sub["pending_proposal"]["has_proposal"] is False

    t_reg = list(range(0, 3000, 5))
    n_reg = len(t_reg)
    wu_idx = 600 // 5
    mid_idx = wu_idx + (n_reg - wu_idx) // 2
    vel_prog = [3.0 if i < mid_idx else 3.3 for i in range(n_reg)]
    hr_prog = [110.0 + 15.0 * v for v in vel_prog]
    assert compute_stream_pa_hr_decoupling(
        {"time": t_reg, "heartrate": hr_prog, "velocity_smooth": vel_prog, "grade_smooth": [0.0] * n_reg}
    ) is None

    vel_fade = [3.2 if i < mid_idx else 2.944 for i in range(n_reg)]
    hr_const = [148.0] * n_reg
    pahr_fade = compute_stream_pa_hr_decoupling(
        {"time": t_reg, "heartrate": hr_const, "velocity_smooth": vel_fade, "grade_smooth": [0.0] * n_reg}
    )
    assert pahr_fade is not None and pahr_fade["method"] == "EF_RATIO"
    assert pahr_fade["pa_hr_pct"] > 5.0

    # 4. 10s stream [200, 160, 140] 15s peak returns 186.7 bpm (not 173.3)
    peaks_10s = compute_stream_peak_hrs({"time": [0, 10, 20], "heartrate": [200.0, 160.0, 140.0]}, windows_sec=(15,))
    assert peaks_10s[15] == pytest.approx(186.7, abs=0.1)

    # 1s GPS blip (max_speed_spike_flagged=True, avg_speed_corrupted_flagged=False) preserves LTHR test detection
    cal_blip = _san_run("cal_blip", today, duration_min=32.0, distance_km=7.0, avg_hr=174.0, is_interval=True, name="[AdaptRun] 30m LTHR Calibration Test")
    cal_blip = cal_blip.model_copy(update={"gps_spike_flagged": True, "max_speed_spike_flagged": True, "avg_speed_corrupted_flagged": False})
    det_blip = detect_completed_calibration_tests([cal_blip], {})
    assert len(det_blip) == 1
    assert det_blip[0]["lt2_bpm"] == 174

    # 5. T3-16: reject future candidate test dates within 14d before any A/B race
    from backend.models import RaceGoal
    races_16d = [RaceGoal(race_id="ab16", name="Peak 10K", race_date=today + timedelta(days=16), distance_km=10.0, priority="A")]
    zones_stale = {"lt2_is_stale": True, "lt2_anchor_age_days": 120, "lt1_is_lower_bound": False, "lt1_unbracketed_span_days": 0, "lt1_bpm": 150}
    prompt_res = evaluate_calibration_test_prompt(zones_stale, {}, {"severity": 0, "status": "OPTIMAL"}, {"active_phase": "Build"}, races_16d, cfg, today=today)
    if prompt_res.get("available"):
        assert (races_16d[0].race_date - date.fromisoformat(prompt_res["suggested_date"])).days > 14

    # 6. T3-14: >= 2 robust 365d maxima propose lowering configured max_hr_default prior
    cfg_hi_max = EngineConfig(max_hr_default=198, resting_hr_default=48, hr_zone_model="EMPIRICAL_LT1_LT2")
    r_max1 = _san_run("rm1", today - timedelta(days=10), duration_min=20.0)
    r_max2 = _san_run("rm2", today - timedelta(days=25), duration_min=20.0)
    streams_max = {
        "rm1": {"time": list(range(0, 1200, 10)), "heartrate": [186.0] * 120},
        "rm2": {"time": list(range(0, 1200, 10)), "heartrate": [184.0] * 120},
    }
    full_max = evaluate_hr_zones_full([r_max1, r_max2], well, cfg_hi_max, activity_streams=streams_max, reference_date=today)
    assert full_max["pending_proposal"]["has_proposal"] is True
    assert full_max["pending_proposal"]["proposed_max_hr_bpm"] == 184

    # 7. M-14: Bad 3-point CS fit (315s, 750s, slow 1710s) fails SE gate / <=20m band; undated 90d curve has age_days=None
    from backend.physiology import fit_critical_speed_model
    bad_3pt = [
        {"window_days": 90, "duration_sec": 315.0, "distance_m": 4.0 * 315.0 + 200.0, "fetched_date": today.isoformat()},
        {"window_days": 90, "duration_sec": 750.0, "distance_m": 4.0 * 750.0 + 200.0, "fetched_date": today.isoformat()},
        {"window_days": 90, "duration_sec": 1710.0, "distance_m": 3.8 * 1710.0, "fetched_date": today.isoformat()},
    ]
    fit_bad = fit_critical_speed_model([], reference_date=today, pace_curve_points=bad_3pt)
    assert fit_bad["cs_model"] != "HYPERBOLIC_2P"

    undated_90 = [
        {"window_days": 90, "duration_sec": 240.0, "distance_m": 1160.0, "fetched_date": today.isoformat()},
        {"window_days": 90, "duration_sec": 1200.0, "distance_m": 5000.0, "fetched_date": today.isoformat()},
    ]
    fit_undated = fit_critical_speed_model([], reference_date=today, pace_curve_points=undated_90)
    assert fit_undated["cs_model"] == "HYPERBOLIC_2P"
    assert all(pt["age_days"] is None for pt in fit_undated["cs_points_used"])

    # In-band bad 3-point fit (315s, 600s, slow 1140s) also fails SE gate without 2-point fallback
    bad_inband = [
        {"window_days": 90, "duration_sec": 315.0, "distance_m": 4.0 * 315.0 + 200.0, "fetched_date": today.isoformat()},
        {"window_days": 90, "duration_sec": 600.0, "distance_m": 4.0 * 600.0 + 200.0, "fetched_date": today.isoformat()},
        {"window_days": 90, "duration_sec": 1140.0, "distance_m": 3.7 * 1140.0, "fetched_date": today.isoformat()},
    ]
    fit_bad_ib = fit_critical_speed_model([], reference_date=today, pace_curve_points=bad_inband)
    assert fit_bad_ib["cs_model"] != "HYPERBOLIC_2P"


def test_ef_ratio_pause_progression_and_erratic_cv_gates():
    t_s = list(range(0, 3600, 5))
    n = len(t_s)
    wu_idx = 600 // 5
    steady_n = n - wu_idx
    mid_idx = wu_idx + (n - wu_idx - 180 // 5) // 2

    vel_const = [3.0] * n
    hr_drift = [
        142.0 if i < wu_idx else (142.0 + 16.0 * ((i - wu_idx) / max(1, steady_n - 1)))
        for i in range(n)
    ]
    res_ef = compute_stream_pa_hr_decoupling(
        {"time": t_s, "heartrate": hr_drift, "velocity_smooth": vel_const, "grade_smooth": [0.0] * n}
    )
    assert res_ef is not None and res_ef["method"] == "EF_RATIO"
    assert res_ef["pa_hr_pct"] == pytest.approx((1.0 - res_ef["ef_2"] / res_ef["ef_1"]) * 100.0, abs=0.05)

    t_paused = [t + (960 if t >= 1800 else 0) for t in t_s]
    assert compute_stream_pa_hr_decoupling(
        {"time": t_paused, "heartrate": [146.0] * n, "velocity_smooth": vel_const, "grade_smooth": [0.0] * n}
    ) is None

    vel_pos = [3.0 if i < mid_idx else 3.16 for i in range(n)]
    assert compute_stream_pa_hr_decoupling(
        {"time": t_s, "heartrate": [148.0] * n, "velocity_smooth": vel_pos, "grade_smooth": [0.0] * n}
    ) is None

    vel_int = [3.0 if i < wu_idx else (4.2 if ((i - wu_idx) // 24) % 2 == 0 else 2.2) for i in range(n)]
    assert compute_stream_pa_hr_decoupling(
        {"time": t_s, "heartrate": [150.0] * n, "velocity_smooth": vel_int, "grade_smooth": [0.0] * n}
    ) is None

    vel_fade = [3.0 if i < mid_idx else 2.76 for i in range(n)]
    res_fade = compute_stream_pa_hr_decoupling(
        {"time": t_s, "heartrate": [148.0] * n, "velocity_smooth": vel_fade, "grade_smooth": [0.0] * n}
    )
    assert res_fade is not None and res_fade["method"] == "EF_RATIO"
    assert res_fade["pace_shift_pct"] < -4.0
    assert res_fade["pa_hr_pct"] == pytest.approx(8.0, abs=0.4)


def test_lt1_90d_window_nonsteady_names_theil_sen_and_10bpm_proposal_cap():
    today = date(2026, 7, 1)
    cfg = EngineConfig(max_hr_default=198, resting_hr_default=48)

    recent_90 = [
        _san_run(f"r{i}", today - timedelta(days=5 + i * 10), avg_hr=150.0 + i, pa_hr=2.0 + 0.3 * i)
        for i in range(5)
    ]
    old_120 = [
        _san_run("old_det", today - timedelta(days=120), avg_hr=138.0, pa_hr=8.5),
    ]
    nonsteady = [
        _san_run("ns1", today - timedelta(days=3), avg_hr=158.0, pa_hr=9.0, name="Easy + Strides"),
        _san_run("ns2", today - timedelta(days=4), avg_hr=158.0, pa_hr=9.0, name="Progressive Long Run"),
        _san_run("ns3", today - timedelta(days=6), avg_hr=158.0, pa_hr=9.0, name="Fartlek fun"),
        _san_run("ns4", today - timedelta(days=7), avg_hr=158.0, pa_hr=9.0, name="Hilly Progression"),
    ]
    res_90 = estimate_candidate_lt1(recent_90 + old_120 + nonsteady, {}, lt2_bpm=182, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    assert res_90["filter_diagnostics"]["window_days"] == 90
    assert res_90["lt1_tier"] == "PRIMARY_90D"
    assert res_90["qualifying_run_count"] == 5
    assert res_90["filter_diagnostics"]["excluded_interval_or_flag"] == 4

    pts = [(142.0, 1.0), (144.0, 2.0), (146.0, 3.0), (148.0, 4.0), (154.0, 7.0), (156.0, 8.0), (158.0, 9.0), (164.0, 22.0)]
    ts_runs = [
        _san_run(f"ts{i}", today - timedelta(days=3 + i * 5), avg_hr=hr, pa_hr=pahr)
        for i, (hr, pahr) in enumerate(pts)
    ]
    res_ts = estimate_candidate_lt1(ts_runs, {}, lt2_bpm=182, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    assert res_ts["status"] == "BRACKETED"
    assert res_ts["lt1_bpm"] == 150

    t_s = list(range(0, 3600, 10))
    wu = 600 // 10
    mid = wu + (len(t_s) - wu - 180 // 10) // 2
    stable_stream = {
        "time": t_s,
        "heartrate": [132.0 if i < wu else 140.0 for i in range(len(t_s))],
        "velocity_smooth": [3.0] * len(t_s),
        "grade_smooth": [0.0] * len(t_s),
    }
    drift_stream = {
        "time": t_s,
        "heartrate": [132.0 if i < wu else (140.0 if i < mid else 152.0) for i in range(len(t_s))],
        "velocity_smooth": [3.0] * len(t_s),
        "grade_smooth": [0.0] * len(t_s),
    }
    stable_runs = [
        _san_run("cs1", today - timedelta(days=3), duration_min=60.0, avg_hr=140.0),
        _san_run("cs2", today - timedelta(days=7), duration_min=60.0, avg_hr=140.0),
    ]
    drift_runs = [
        _san_run("cd1", today - timedelta(days=4), duration_min=60.0, avg_hr=146.0),
        _san_run("cd2", today - timedelta(days=9), duration_min=60.0, avg_hr=146.0),
    ]
    cfg_cap = EngineConfig(
        max_hr_default=198, resting_hr_default=48,
        confirmed_lt1_bpm=156, confirmed_lt2_bpm=180,
        lt1_source="CONFIRMED", lthr_source="CONFIRMED",
    )
    well = [WellnessDay(day=today, rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5)]
    streams_cap = {
        **{r.activity_id: stable_stream for r in stable_runs},
        **{r.activity_id: drift_stream for r in drift_runs},
    }
    res_cap = evaluate_hr_zones_full(
        stable_runs + drift_runs, well, cfg_cap, activity_streams=streams_cap, reference_date=today, heat_acclimation_pct=0.0
    )
    assert res_cap["lt1_bpm"] == 156
    assert res_cap["pending_proposal"]["has_proposal"] is True
    assert res_cap["pending_proposal"]["proposed_lt1_bpm"] == 146


def test_lt2_fresh_90d_not_demoted_stream_cs_maximality_and_maxhr_tie():
    today = date(2026, 7, 1)
    cfg = EngineConfig(max_hr_default=195, resting_hr_default=48)

    r90 = _san_run("r90", today - timedelta(days=15), duration_min=26.0)
    r200 = _san_run("r200", today - timedelta(days=200), duration_min=26.0)
    streams = {
        "r90": {"time": list(range(0, 1560, 10)), "heartrate": [180.0] * 156},
        "r200": {"time": list(range(0, 1560, 10)), "heartrate": [188.0] * 156},
    }
    lt2 = estimate_candidate_lt2([r90, r200], streams, [], max_hr_used=195, rhr_base=48.0, cfg=cfg, ref_date=today)
    assert lt2["tier"] == 2
    assert lt2["status"] == "HIGH_90D"
    assert lt2["confidence"] == "HIGH"
    assert lt2["is_stale"] is False
    assert lt2["lt2_bpm"] == round(180.0 * 0.95)

    diluted = _san_run("dil", today - timedelta(days=10), duration_min=60.0, distance_km=12.0, avg_hr=155.0)
    t_dil = list(range(0, 3600, 5))
    dil_stream = {
        "time": t_dil,
        "heartrate": [172.0 if t < 1260 else 135.0 for t in t_dil],
        "velocity_smooth": [4.05 if t < 1260 else 2.5 for t in t_dil],
        "grade_smooth": [0.0] * len(t_dil),
    }
    cs_fit = {"se_passed": True, "cs_speed_ms": 3.8, "d_prime_m": 180.0}
    lt2_cs = estimate_candidate_lt2([diluted], {"dil": dil_stream}, [], max_hr_used=195, rhr_base=48.0, cfg=cfg, ref_date=today, cs_fit=cs_fit)
    assert lt2_cs["tier"] == 2 and lt2_cs["status"] == "HIGH_90D"

    r_tie = _san_run("tie", today - timedelta(days=10), duration_min=20.0)
    r_old = _san_run("old", today - timedelta(days=400), duration_min=20.0)
    st_max = {
        "tie": {"time": list(range(0, 120, 1)), "heartrate": [195.0] * 120},
        "old": {"time": list(range(0, 120, 1)), "heartrate": [210.0] * 120},
    }
    max_val, max_src = compute_sustained_max_hr([r_tie, r_old], st_max, [], cfg, ref_date=today)
    assert (max_val, max_src) == (195, "15S_STREAM_PEAK")


def test_f4_lt2_maximality_rejects_intervals_and_easy_10k_at_submax_hr():
    """M-03: 2 interval runs at 82% HRmax and 'Easy 10k' at 81% HRmax must not propose downward LT2."""
    today = date(2026, 7, 1)
    cfg = EngineConfig(
        max_hr_default=200,
        resting_hr_default=48,
        confirmed_lt1_bpm=155,
        confirmed_lt2_bpm=180,
        lt1_source="CONFIRMED",
        lthr_source="CONFIRMED",
    )
    well = [WellnessDay(day=today, rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5)]
    int1 = _san_run("int1", today - timedelta(days=5), duration_min=25.0, is_interval=True, name="Threshold Intervals")
    int2 = _san_run("int2", today - timedelta(days=12), duration_min=25.0, is_interval=True, name="VO2max Repeats")
    easy10 = _san_run("easy10", today - timedelta(days=18), duration_min=55.0, is_interval=False, name="Easy 10k")
    streams = {
        "int1": {"time": list(range(0, 1500, 10)), "heartrate": [164.0] * 150},   # 82% HRmax
        "int2": {"time": list(range(0, 1500, 10)), "heartrate": [164.0] * 150},   # 82% HRmax
        "easy10": {"time": list(range(0, 3300, 10)), "heartrate": [162.0] * 330}, # 81% HRmax
    }
    res = evaluate_hr_zones_full([int1, int2, easy10], well, cfg, activity_streams=streams, reference_date=today)
    assert res["pending_proposal"]["has_proposal"] is False


def test_f4_lt1_stream_only_cool_drift_and_edge_stream_confidence_cap():
    """M-02: Intervals-only drift runs cannot passively lower LT1, and 1 unrelated streamed run cannot lift MEDIUM cap."""
    today = date(2026, 7, 1)
    cfg = EngineConfig(
        max_hr_default=195,
        resting_hr_default=48,
        confirmed_lt1_bpm=158,
        confirmed_lt2_bpm=182,
        lt1_source="CONFIRMED",
        lthr_source="CONFIRMED",
    )
    runs_no_stream = (
        [_san_run(f"s{i}", today - timedelta(days=i * 4 + 1), avg_hr=146.0 + i, pa_hr=2.0) for i in range(4)]
        + [_san_run(f"d{i}", today - timedelta(days=i * 5 + 3), avg_hr=152.0 + i, pa_hr=6.5) for i in range(2)]
    )
    well = [WellnessDay(day=today, rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5)]
    cand = estimate_candidate_lt1(runs_no_stream, {}, lt2_bpm=182, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0)
    assert cand["cool_drift_hrs"] == []
    full = evaluate_hr_zones_full(runs_no_stream, well, cfg, activity_streams={}, reference_date=today, heat_acclimation_pct=0.0)
    assert full["pending_proposal"]["has_proposal"] is False

    # Add ONE unrelated streamed run far below the bracket edge (135 bpm, flat pace) — must NOT lift MEDIUM cap
    unrelated = _san_run("u_stream", today - timedelta(days=2), duration_min=55.0, avg_hr=135.0, pa_hr=1.5)
    t_s = list(range(0, 3300, 10))
    streams = {
        "u_stream": {
            "time": t_s,
            "heartrate": [135.0] * len(t_s),
            "velocity_smooth": [3.0] * len(t_s),
            "grade_smooth": [0.0] * len(t_s),
        }
    }
    cand_one_stream = estimate_candidate_lt1(
        runs_no_stream + [unrelated], streams, lt2_bpm=182, cfg=cfg, ref_date=today, heat_acclimation_pct=0.0
    )
    assert cand_one_stream["confidence"] == "MEDIUM"
