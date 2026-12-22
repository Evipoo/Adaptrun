"""Regression tests for all confirmed v5.8.0 audit bugs fixed in AdaptRun Engine v5.8.1."""

import http.client
import json
import os
import re
import tempfile
import urllib.error
from datetime import date, datetime, timedelta
from unittest.mock import patch

from backend.backtester import evaluate_thresholds
from backend.config import EngineConfig, DEFAULT_DAY_CONSTRAINTS
from backend.database import (
    init_db,
    load_activities,
    load_races,
    load_wellness,
    log_post_run_feedback,
    prune_missing_icu_races,
    replace_all_training_data,
    save_activities,
    save_races,
    save_wellness,
    set_state_tag_atomic,
)
from backend.gpx_pacing import build_race_split_band, parse_gpx_course
from backend.intervals_client import (
    IntervalsAPIError,
    IntervalsClient,
    parse_gap_patch_csv,
    parse_intervals_activity,
    parse_intervals_wellness_row,
    parse_pace_curve_response,
)
from backend.mobility import build_strength_prehab_plan
from backend.models import ActivityIn, PrescriptionRecord, RaceGoal, WellnessDay
from backend.periodization import (
    _is_deload_week,
    assemble_adaptation_bundle,
    build_14day_schedule,
    build_periodization_plan,
    build_race_pacing_plan,
    build_training_calendar,
    last_week_supports_build_step,
    robust_build_anchor_km,
)
from backend.physiology import (
    compute_daily_metrics,
    compute_weekly_review,
    estimate_lthr_and_zones,
    evaluate_workout_compliance,
    fit_critical_speed_model,
)
from backend.planner import build_prescription_record, evaluate_daily_adaptation
from backend.sanitizer import sanitize_activity
from backend.scheduler import _sanitize_http_header, send_morning_digest_webhook
from backend.selector import compute_athlete_state_vector
from backend.weather import clear_weather_cache, fetch_open_meteo_weather


def test_v581_null_dew_point_and_severity2_over_post_race():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    # 1. Partial weather dict with dew_point_c=None must not crash evaluate_daily_adaptation
    today_m = {
        "date": "2026-06-01",
        "hrv_z": 0.0,
        "hrv_cv": 4.0,
        "rhr_z": 0.0,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "ctl": 50.0,
        "sleep_hours": 7.5,
        "pa_hr_valid_pct": None,
        "state_tag": "NORMAL",
        "rtr_active": False,
        "post_race_active": False,
        "ctl_ramp_7d": 2.0,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "vol_7d_km": 40.0,
        "prior_vol_7d_km": 38.0,
        "loss_acwr": 1.0,
    }
    res = evaluate_daily_adaptation(
        today_m,
        [today_m],
        "THRESHOLD",
        zones,
        cfg,
        weather_info={"temp_c": 28.0, "dew_point_c": None},
    )
    assert res["adapted_type"] == "THRESHOLD"

    # 2. severity == 2 (e.g. severe HRV drop + sleep deprivation) must override post-race active easy run
    today_m_pr = {
        **today_m,
        "post_race_active": True,
        "post_race_days_since": 4,
        "post_race_days_total": 7,
        "post_race_vol_scale": 0.50,
        "post_race_dist_km": 42.2,
        "hrv_z": -2.4,
        "sleep_hours": 4.0,
    }
    res_pr = evaluate_daily_adaptation(today_m_pr, [today_m_pr], "EASY_AEROBIC", zones, cfg)
    assert res_pr["adapted_type"] == "REST"
    assert res_pr["status"] == "REST_OVERRIDE"


def test_v581_cadence_lock_guards_compliance_tiz_selector_and_ef():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    d0 = date(2026, 6, 1)
    # Cadence-locked easy run with fake Z5 HR and high avg_hr
    act = ActivityIn(
        activity_id="cl_1",
        activity_date=d0,
        sport_type="Run",
        name="Easy Aerobic Run",
        duration_min=45.0,
        distance_km=8.0,
        avg_hr=182.0,
        max_hr=188.0,
        avg_cadence=180.0,
        avg_pace_sec_km=335.0,
        gap_sec_km=335.0,
        raw_tss=90.0,
        time_in_zones_min={"Z1": 2.0, "Z2": 5.0, "Z3": 5.0, "Z4": 15.0, "Z5": 18.0},
    )
    san = sanitize_activity(act, cfg, threshold_pace_sec_km=255.0)
    assert san.cadence_lock_flagged is True

    rx = PrescriptionRecord(
        day=d0,
        workout_type="EASY_AEROBIC",
        title="Easy Run",
        target_duration_min=45.0,
        target_zone="Z2",
        target_hr_low=125,
        target_hr_high=148,
        target_pace_low_sec_km=305,
        target_pace_high_sec_km=345,
        modality="HYBRID",
    )
    comp = evaluate_workout_compliance(rx, [san], zones)
    assert comp["auto_failed_workout"] is False
    assert comp["compliance_score"] >= 85.0

    # Weekly review & selector must not count cadence-locked HR zones as high-intensity Z4/Z5
    metrics = compute_daily_metrics([WellnessDay(day=d0)], [san], cfg, prescriptions=[rx], zones_info=zones, today_ref=d0 + timedelta(days=7))
    wk_rev = compute_weekly_review(metrics, [san], zones_info=zones, today=d0 + timedelta(days=7))
    assert wk_rev is not None and wk_rev["tid"]["high_pct"] == 0.0

    sv = compute_athlete_state_vector(d0 + timedelta(days=1), metrics, [san], zones, cfg)
    assert sv["stimulus_recency"]["days_since_vo2max"] > 10 and sv["stimulus_recency"]["days_since_tempo"] > 10

    # Clean steady run without precomputed efficiency_factor must derive EF in compute_daily_metrics
    clean_run = ActivityIn(
        activity_id="ef_1",
        activity_date=d0,
        sport_type="Run",
        name="Easy Run",
        duration_min=40.0,
        distance_km=7.5,
        avg_hr=140.0,
        avg_pace_sec_km=320.0,
        gap_sec_km=320.0,
        raw_tss=40.0,
        efficiency_factor=None,
    )
    clean_san = sanitize_activity(clean_run, cfg, threshold_pace_sec_km=255.0)
    m_ef = compute_daily_metrics([WellnessDay(day=d0)], [clean_san], cfg, zones_info=zones, today_ref=d0)
    assert m_ef[-1]["efficiency_factor"] is not None and m_ef[-1]["efficiency_factor"] > 1.0


def test_v581_layoff_zero_km_week_not_deload_and_same_week_post_race():
    # 0 km layoff week must NOT be classified as a planned deload or rebounded to pre-layoff volume
    wks = [45.0, 48.0, 50.0, 0.0]
    assert _is_deload_week(wks, 3) is False
    mon = date(2026, 6, 1)
    dm_layoff = []
    for w_idx, km in enumerate(wks):
        w_start = mon - timedelta(weeks=4 - w_idx)
        for d_off in range(7):
            dm_layoff.append({"date": (w_start + timedelta(days=d_off)).isoformat(), "run_km": km / 7.0})
    assert last_week_supports_build_step(dm_layoff, mon) is False
    assert robust_build_anchor_km(dm_layoff, mon) is None

    # Same-week past A-race (Mon-Sun) must transition Week 0 to Post-Race Recovery
    today = date(2026, 6, 4)  # Thursday
    tuesday_race = RaceGoal(
        race_id="past_a",
        name="Tuesday Marathon",
        race_date=date(2026, 6, 2),
        distance_km=42.2,
        priority="A",
    )
    plan = build_periodization_plan([tuesday_race], horizon_weeks=8, today=today)
    assert plan["active_phase"] == "Post-Race Recovery"
    assert plan["weeks"][0]["phase"] == "Post-Race Recovery"

    # Half marathon threshold lowered to 21.0 km
    zones = estimate_lthr_and_zones([], [], EngineConfig())
    hm_race = RaceGoal(race_id="hm21", name="City 21K", race_date=today + timedelta(days=30), distance_km=21.0, priority="A")
    pacing = build_race_pacing_plan(hm_race, None, zones)
    assert pacing is not None and pacing["first_half"]["hr_ceiling_bpm"] < zones["lthr_bpm"]


def test_v581_backtester_final_day_and_strength_prehab_pin_guards():
    # Backtester final day must not inflate FP when end_idx=None (0 future days to confirm outcome)
    rows = [
        {"date": f"2026-06-{i+1:02d}", "hrv_z": -2.5 if i == 4 else 0.0, "hrv_cv": 4.0, "rhr_z": 0.0,
         "sys_acwr": 1.0, "mech_acwr": 1.0, "sleep_hours": 7.5, "state_tag": "NORMAL", "negative_outcome": False}
        for i in range(5)
    ]
    res = evaluate_thresholds(rows, -1.2, 10.0, 1.5, 1.35, start_idx=0, end_idx=None)
    assert res["confusion_matrix"]["fp"] == 0

    # Strength prehab Loop 1 must skip day before PIN_LONG_RUN / PIN_SPEEDWORK and Loop 2 must skip UNAVAILABLE
    dc = {k: dict(v) for k, v in DEFAULT_DAY_CONSTRAINTS.items()}
    dc["4"] = {"role": "UNAVAILABLE", "max_duration_min": 0}
    dc["5"] = {"role": "PIN_LONG_RUN", "max_duration_min": 150}
    sp = build_strength_prehab_plan(
        macrocycle_phase="Base Building",
        day_constraints=dc,
        course_profile="FLAT",
        today_metrics={"ctl": 45.0, "hrv_z": 0.0, "mech_acwr": 1.0},
        activities=[],
        today=date(2026, 6, 5),  # Friday = UNAVAILABLE
    )
    assert "Fri" not in sp["recommended_days"]
    assert sp["lift_safe_today"] is False


def test_v581_gpx_sparse_climb_allocation_and_tiny_tail_fold():
    # Sparse GPX with a single 3 km segment climbing 300 m should spread elevation across all 3 km buckets
    gpx = """<?xml version="1.0" encoding="UTF-8"?>
    <gpx version="1.1"><trk><trkseg>
      <trkpt lat="0.0000" lon="0.0"><ele>100</ele></trkpt>
      <trkpt lat="0.0270" lon="0.0"><ele>400</ele></trkpt>
    </trkseg></trk></gpx>"""
    course = parse_gpx_course(gpx, filename="sparse.gpx")
    assert len(course["km_segments"]) >= 3
    assert all(seg["gain_m"] > 50.0 for seg in course["km_segments"][:3])

    # Tiny tail (< 0.3 km) in build_race_split_band should fold into final split instead of creating a 0.1 km row
    zones = estimate_lthr_and_zones([], [], EngineConfig())
    race = RaceGoal(race_id="r211", name="HM", race_date=date(2026, 7, 1), distance_km=21.1, priority="A")
    pacing = build_race_pacing_plan(race, None, zones)
    band = build_race_split_band(pacing, gpx_course=None)
    assert band is not None
    assert band["splits"][-1]["end_km"] == 21.1
    assert (band["splits"][-1]["end_km"] - band["splits"][-2]["end_km"]) >= 0.3


def test_v581_intervals_client_hardening():
    # 1. Strava stub & zero-metric activity rejected
    assert parse_intervals_activity({
        "id": "s1",
        "start_date_local": "2026-06-01T06:00:00",
        "_note": "Strava activity not available via API",
        "moving_time": 0,
        "distance": 0,
    }) is None

    # 2. hrv=0 / restingHR=0 sentinels mapped to None
    w = parse_intervals_wellness_row({"id": "2026-06-01", "hrv": 0, "restingHR": 0, "sleepSecs": 27000})
    assert w is not None and w.hrv_rmssd is None and w.rhr is None and w.sleep_hours == 7.5

    # 3. Malformed scalar pace-curve fields must not TypeError
    pts = parse_pace_curve_response({"list": [{"id": "90d", "secs": [300, 1200], "distance": "bad", "values": [4.0, 3.6]}]})
    assert len(pts) == 2

    # 4. parse_gap_patch_csv handles BOM/whitespace/timestamps/null tokens and rejects invalid state_tag
    csv_ok = " Date , HRV_RMSSD , RHR , Sleep_Hours , State_Tag \n2026-06-01T00:00:00,62.5,--,7.4,NORMAL\n"
    rows = parse_gap_patch_csv(csv_ok)
    assert len(rows) == 1 and rows[0].day == date(2026, 6, 1) and rows[0].rhr is None and rows[0].hrv_rmssd == 62.5
    try:
        parse_gap_patch_csv("date,state_tag\n2026-06-01,BOGUS_TAG\n")
        assert False, "Expected ValueError for invalid state_tag"
    except ValueError:
        pass

    # 5. GET /events network failure (status_code=None) must propagate and NOT fall through to POST
    client = IntervalsClient("i1", "secret")
    calls = []
    def _fake_req(method, path, body=None, max_retries=2):
        calls.append(method)
        if method == "GET":
            raise IntervalsAPIError("Timed out", status_code=None)
        return {"id": "dup"}
    with patch.object(client, "_request", side_effect=_fake_req):
        try:
            client.push_daily_workout(date(2026, 6, 1), "Easy Run", "- 30m Z2", workout_type="EASY_AEROBIC")
            assert False, "Expected IntervalsAPIError to propagate"
        except IntervalsAPIError:
            pass
    assert calls == ["GET"]

    # 6. POST must NOT retry on IncompleteRead; GET retries and wraps transport error cleanly
    attempts = {"post": 0, "get": 0}
    def _fail_post(*a, **kw):
        attempts["post"] += 1
        raise http.client.IncompleteRead(b"partial")
    with patch("urllib.request.urlopen", side_effect=_fail_post), patch("time.sleep", return_value=None):
        try:
            client._request("POST", "/athlete/i1/events", body={"a": 1})
            assert False, "Expected IntervalsAPIError"
        except IntervalsAPIError:
            pass
    assert attempts["post"] == 1

    # 7. fetch_race_events filters out non-running races (e.g. Ride)
    raw_evs = [
        {"id": "10", "category": "RACE_A", "start_date_local": "2026-09-01T07:00:00", "name": "Gran Fondo", "type": "Ride", "distance": 120000},
        {"id": "11", "category": "RACE_A", "start_date_local": "2026-09-15T07:00:00", "name": "City 10K", "type": "Run", "distance": 10000},
    ]
    with patch.object(client, "_request", return_value=raw_evs):
        races = client.fetch_race_events(date(2026, 6, 1), date(2026, 12, 31))
    assert [r.race_id for r in races] == ["icu_race_11"]


def test_v581_database_integrity_and_atomic_ops():
    with tempfile.TemporaryDirectory() as td:
        dbp = os.path.join(td, "v581.db")
        init_db(dbp)
        d0 = date(2026, 6, 1)

        # 1. Partial save_wellness must preserve existing HRV/RHR/sleep instead of clobbering with None
        save_wellness([WellnessDay(day=d0, hrv_rmssd=68.0, rhr=46.0, sleep_hours=7.8, state_tag="NORMAL")], dbp)
        save_wellness([WellnessDay(day=d0, hrv_rmssd=None, rhr=None, sleep_hours=8.1, state_tag="NORMAL")], dbp)
        w_loaded = load_wellness(dbp)[0]
        assert w_loaded.hrv_rmssd == 68.0 and w_loaded.rhr == 46.0 and w_loaded.sleep_hours == 8.1

        # 2. Atomic set_state_tag_atomic preserves biometrics
        set_state_tag_atomic(d0, "TRAVEL", "Flight day", dbp)
        w_tag = load_wellness(dbp)[0]
        assert w_tag.state_tag == "TRAVEL" and w_tag.hrv_rmssd == 68.0 and w_tag.notes == "Flight day"

        # 3. Re-importing same-day CSV doubles must NOT delete the second double during fuzzy dedup
        am = ActivityIn(activity_id="csv_am", activity_date=d0, sport_type="Run", name="AM Easy", duration_min=30.0, distance_km=5.5, raw_tss=30.0, rpe=4.0)
        pm = ActivityIn(activity_id="csv_pm", activity_date=d0, sport_type="Run", name="PM Easy", duration_min=30.5, distance_km=5.6, raw_tss=31.0, rpe=5.0)
        save_activities([am, pm], dbp)
        assert len(load_activities(dbp)) == 2
        # Re-import same batch (without RPE); both rows and their RPEs must survive!
        am_re = am.model_copy(update={"rpe": None})
        pm_re = pm.model_copy(update={"rpe": None})
        save_activities([am_re, pm_re], dbp)
        acts_after = {a.activity_id: a for a in load_activities(dbp)}
        assert set(acts_after.keys()) == {"csv_am", "csv_pm"}
        assert acts_after["csv_am"].rpe == 4.0 and acts_after["csv_pm"].rpe == 5.0

        # 4. Atomic log_post_run_feedback updates existing run cleanly
        fb_res = log_post_run_feedback(d0, rpe=6.0, expected_rpe=5.0, niggle_notes="tight calf", db_path=dbp)
        assert fb_res["updated_activity_id"] == "csv_pm"

        # 5. prune_missing_icu_races removes deleted upstream races in window while keeping manual races
        save_races([
            RaceGoal(race_id="icu_race_1", name="Deleted ICU", race_date=date(2026, 8, 1), distance_km=10.0, priority="B"),
            RaceGoal(race_id="icu_race_2", name="Kept ICU", race_date=date(2026, 8, 15), distance_km=21.1, priority="A"),
            RaceGoal(race_id="manual_1", name="Manual Race", race_date=date(2026, 8, 20), distance_km=42.2, priority="A"),
        ], dbp)
        pruned = prune_missing_icu_races(date(2026, 6, 1), date(2026, 12, 31), {"icu_race_2"}, dbp)
        assert pruned == 1
        assert {r.race_id for r in load_races(dbp)} == {"icu_race_2", "manual_1"}

        # 6. Atomic replace_all_training_data replaces activities & wellness in one transaction
        n_a, n_w = replace_all_training_data([am], [WellnessDay(day=d0, hrv_rmssd=70.0)], dbp)
        assert n_a == 1 and n_w == 1 and len(load_activities(dbp)) == 1


def test_v581_config_reset_and_webhook_header_sanitization():
    cfg = EngineConfig()
    cfg.shoe_alert_km = 950.0
    cfg.enable_fueling_cues = True
    cfg.reset_to_defaults()
    assert cfg.shoe_alert_km == 600.0
    assert cfg.enable_fueling_cues is False

    # Webhook Title header containing Unicode bullet '•' must sanitize cleanly to latin-1
    hdr = _sanitize_http_header("AdaptRun: Easy Run • 45m → Home\r\nInjected")
    hdr.encode("latin-1")
    assert "\r" not in hdr and "\n" not in hdr and "\u2022" not in hdr

    class _FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    captured_reqs = []
    def _cap(req, timeout=8):
        captured_reqs.append(req)
        return _FakeResp()
    with patch("urllib.request.urlopen", side_effect=_cap):
        res = send_morning_digest_webhook(
            "https://ntfy.sh/test-v581",
            {"status": "AS_PLANNED", "adapted_type": "EASY_AEROBIC", "date": "2026-06-01",
             "workout": {"title": "Easy Aerobic • 45m", "duration_min": 45, "summary": "Easy"}},
        )
    assert res["status"] == "SENT"
    captured_reqs[0].headers["Title"].encode("latin-1")


def test_v581_weather_coord_timezone_and_future_tag_isolation():
    clear_weather_cache()
    # Open-Meteo coordinate timezone is a different calendar date than host date.today()
    coord_date = "2099-01-02"
    payload = {
        "current": {"time": f"{coord_date}T05:30", "temperature_2m": 20.0, "dew_point_2m": 12.0, "relative_humidity_2m": 60.0},
        "hourly": {
            "time": [f"{coord_date}T06:00", f"{coord_date}T07:00"],
            "temperature_2m": [24.0, 26.0],
            "dew_point_2m": [15.0, 15.0],
            "relative_humidity_2m": [65.0, 60.0],
        },
    }
    class _FakeMeteo:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps(payload).encode("utf-8")

    with patch("urllib.request.urlopen", return_value=_FakeMeteo()):
        w = fetch_open_meteo_weather(35.0, 139.0, preferred_run_hour=6)
    assert w is not None and w["temp_c"] == 24.0 and len(w["forecast_5d"]) >= 1

    # Future state_tag row (next week TRAVEL) must not hijack today's adaptation in assemble_adaptation_bundle
    cfg = EngineConfig()
    today = date(2026, 6, 1)
    well = [WellnessDay(day=today, hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.6, state_tag="NORMAL"),
            WellnessDay(day=today + timedelta(days=5), state_tag="TRAVEL")]
    zones = estimate_lthr_and_zones([], well, cfg)
    metrics = compute_daily_metrics(well, [], cfg, zones_info=zones, extend_to_today=True, today_ref=today)
    bundle = assemble_adaptation_bundle(
        today=today, sanitized=[], metrics=metrics, zones=zones, deload={"recommended": False},
        races=[], adherence={"compliance_throttle": False, "volume_scale": 1.0}, cfg_snap=cfg,
    )
    assert bundle["adaptation"]["date"] == today.isoformat()
    assert bundle["adaptation"]["status"] != "STATE_TAG_OVERRIDE"


def test_v581_frontend_wiring_and_version():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")
    with open(os.path.join(fe, "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()
    with open(os.path.join(fe, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(fe, "app.js"), "r", encoding="utf-8") as f:
        app_js = f.read()
    with open(os.path.join(fe, "js", "mobility.js"), "r", encoding="utf-8") as f:
        mob_js = f.read()
    with open(os.path.join(fe, "js", "calendar.js"), "r", encoding="utf-8") as f:
        cal_js = f.read()

    assert "adaptrun-v5." in sw
    assert "v5." in html
    assert "dashReqSeq" in app_js
    assert "mobilityReqSeq" in mob_js
    assert "calReqSeq" in cal_js
    assert "Failed to save modality preference" in app_js
    assert "locked_prescription" in app_js
