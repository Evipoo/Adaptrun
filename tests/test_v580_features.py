"""Regression & feature tests for v5.8.0 high-yield training intelligence & recovery suite."""
import json
import os
import re
import tempfile
from datetime import date, timedelta
from unittest.mock import patch

from backend.config import EngineConfig
from backend.database import init_db, save_races, load_race_course, save_race_course, delete_race
from backend.gpx_pacing import parse_gpx_course, build_race_split_band
from backend.mobility import build_strength_prehab_plan
from backend.models import ActivityIn, RaceGoal, WellnessDay
from backend.periodization import build_race_pacing_plan, build_race_week_countdown
from backend.physiology import (
    compute_daily_metrics,
    estimate_lthr_and_zones,
    compute_niggle_correlations,
    compute_long_run_durability_log,
    compute_weekly_review,
)
from backend.planner import build_cross_train_substitute, evaluate_daily_adaptation
from backend.sanitizer import sanitize_activity
from backend.scheduler import send_weekly_digest_webhook
from backend.weather import fetch_open_meteo_weather, compute_heat_adjustment, _WEATHER_CACHE


def _synthetic_gpx(num_pts: int = 100, step_lat: float = 0.002, profile: str = "HILLY") -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1"><trk><trkseg>']
    for i in range(num_pts):
        lat = -33.90 + i * step_lat
        lon = 18.42
        if profile == "HILLY":
            ele = 100.0 + (i * 8.0 if i < num_pts // 2 else (num_pts - i) * 8.0)
        else:
            ele = 50.0
        lines.append(f'<trkpt lat="{lat:.6f}" lon="{lon:.6f}"><ele>{ele:.1f}</ele></trkpt>')
    lines.append("</trkseg></trk></gpx>")
    return "\n".join(lines)


def test_v580_strength_prehab_companion_phase_scaling_and_day_timing():
    cfg = EngineConfig()
    # Pin Tue (1) Speedwork, Sat (5) Long Run
    dc = {
        "0": {"role": "AUTO", "max_min": 60},
        "1": {"role": "PIN_SPEEDWORK", "max_min": 60},
        "2": {"role": "AUTO", "max_min": 60},
        "3": {"role": "AUTO", "max_min": 60},
        "4": {"role": "AUTO", "max_min": 60},
        "5": {"role": "PIN_LONG_RUN", "max_min": 180},
        "6": {"role": "AUTO", "max_min": 60},
    }
    # 1. Build Downhill -> 2x/wk with eccentric step-down + split squat, never recommending Mon/Fri (day before pins)
    tue = date(2026, 11, 24)  # Tuesday
    p_build = build_strength_prehab_plan(
        macrocycle_phase="Build",
        day_constraints=dc,
        course_profile="DOWNHILL",
        today_metrics={"state_tag": "NORMAL", "rtr_gate_active": False},
        activities=[],
        completed_dates=[tue.isoformat()],
        today=tue,
    )
    assert p_build["target_sessions_per_week"] == 2
    assert p_build["completed_this_week"] == 1
    assert p_build["completed_today"] is True
    assert "Mon" not in p_build["recommended_days"] and "Fri" not in p_build["recommended_days"]
    ex_ids = [e["id"] for e in p_build["exercises"]]
    assert "step_down" in ex_ids and "split_squat" in ex_ids

    # 2. Friday (day before Sat Long Run) must NOT be lift_safe_today
    fri = date(2026, 11, 27)
    p_fri = build_strength_prehab_plan(
        macrocycle_phase="Build",
        day_constraints=dc,
        course_profile="FLAT",
        today_metrics={"state_tag": "NORMAL"},
        activities=[],
        completed_dates=[],
        today=fri,
    )
    assert p_fri["lift_safe_today"] is False
    assert "LONG_RUN" in p_fri["timing_note"]

    # 3. Taper -> 1x/wk; Race Week / INJURY -> 0x/wk
    p_taper = build_strength_prehab_plan(macrocycle_phase="Taper", day_constraints=dc, today=tue)
    assert p_taper["target_sessions_per_week"] == 1
    p_rw = build_strength_prehab_plan(macrocycle_phase="Race Week", day_constraints=dc, today=tue)
    assert p_rw["target_sessions_per_week"] == 0
    p_inj = build_strength_prehab_plan(
        macrocycle_phase="Build",
        day_constraints=dc,
        today_metrics={"state_tag": "INJURY"},
        today=tue,
    )
    assert p_inj["target_sessions_per_week"] == 0

    # 4. Config persistence round-trip for strength_completed_dates & body_weight_kg
    cfg.strength_completed_dates = ["2026-11-26", "2026-11-24"]
    cfg.body_weight_kg = 64.5
    cfg.enable_weekly_digest_webhook = True
    dumped = cfg.export_persisted()
    cfg2 = EngineConfig()
    cfg2.apply_persisted(dumped)
    assert cfg2.strength_completed_dates == ["2026-11-24", "2026-11-26"]
    assert cfg2.body_weight_kg == 64.5
    assert cfg2.enable_weekly_digest_webhook is True


def test_v580_cross_train_substitutes_safety_gates():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    base_m = {
        "date": "2026-11-26",
        "state_tag": "NORMAL",
        "hrv_z": 0.1,
        "hrv_cv": 4.0,
        "rhr_z": 0.0,
        "sleep_hours": 7.5,
        "sys_acwr": 1.05,
        "mech_acwr": 1.05,
        "loss_acwr": 1.0,
        "vert_acwr": 1.0,
        "ctl": 55.0,
        "ctl_ramp_7d": 2.0,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "rtr_gate_active": False,
        "post_race_recovery_active": False,
    }

    # Normal healthy day -> None
    assert build_cross_train_substitute(base_m, "EASY_AEROBIC", "AS_PLANNED", zones, cfg) is None

    # INJURY with healthy systemic biometrics -> recommends zero-impact substitute
    inj_m = dict(base_m, state_tag="INJURY")
    sub_inj = build_cross_train_substitute(inj_m, "REST", "REST_OVERRIDE", zones, cfg)
    assert sub_inj is not None and sub_inj["recommended"] is True
    assert sub_inj["mechanical_impact"] == 0 and sub_inj["duration_min"] == 45

    # High mechanical ACWR -> recommends substitute & wired into evaluate_daily_adaptation
    mech_m = dict(base_m, mech_acwr=1.60)
    ad = evaluate_daily_adaptation(mech_m, [mech_m], "LONG_RUN", zones, cfg)
    assert ad["cross_train_substitute"] is not None
    assert ad["cross_train_substitute"]["duration_min"] == 60

    # ILLNESS -> MUST return None (never prescribe cardio during illness)
    ill_m = dict(base_m, state_tag="ILLNESS")
    assert build_cross_train_substitute(ill_m, "REST", "REST_OVERRIDE", zones, cfg) is None

    # Critical red HRV during injury -> MUST return None
    red_inj = dict(base_m, state_tag="INJURY", hrv_z=-2.2)
    assert build_cross_train_substitute(red_inj, "REST", "REST_OVERRIDE", zones, cfg) is None


def test_v580_niggle_correlations_durability_log_and_weekly_review():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    today = date(2026, 11, 26)  # Thursday; last completed week is Mon Nov 16 .. Sun Nov 22

    acts = []
    wells = []
    for offset in range(28, 0, -1):
        d = today - timedelta(days=offset)
        wells.append(WellnessDay(day=d, hrv_ms=65.0, rhr_bpm=48.0, sleep_hours=7.5))
        if d.weekday() in (0, 2, 4, 5):
            name = "Steady Aerobic Run"
            inj = False
            if d in (date(2026, 11, 16), date(2026, 11, 21)):
                name = "Long Run [tight left Achilles]"
                inj = True
            dur = 95.0 if d.weekday() == 5 else 52.0
            dist = 17.0 if d.weekday() == 5 else 9.5
            raw = ActivityIn(
                activity_id=f"run_{d.isoformat()}",
                activity_date=d,
                sport_type="Run",
                name=name,
                duration_min=dur,
                distance_km=dist,
                avg_hr=142.0,
                avg_pace_sec_km=325.0,
                elevation_gain_m=120.0,
                elevation_loss_m=120.0,
                pa_hr_decoupling=2.4 if d.weekday() == 5 else 4.1,
                temp_c=19.5,
                gear_id="shoe_1",
                gear_name="Daily Trainer X",
                injury_flag=inj,
                time_in_zones_min={"Z1": 5.0, "Z2": dur - 10.0, "Z3": 5.0},
            )
            acts.append(sanitize_activity(raw, cfg))

    dm = compute_daily_metrics(wells, acts, cfg)

    # 1. Niggle detector links Achilles to shoe & load, AND ignores [AdaptRun] / [Treadmill] / non-niggle titles
    extra_false = [
        sanitize_activity(ActivityIn(
            activity_id="ar_1", activity_date=today - timedelta(days=2), sport_type="Run",
            name="[AdaptRun] Easy Aerobic Run", duration_min=45.0, distance_km=8.0,
            gear_id="shoe_1", gear_name="Daily Trainer X",
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="ar_2", activity_date=today - timedelta(days=3), sport_type="Run",
            name="March Foothills Run [Treadmill] [Z2]", duration_min=45.0, distance_km=8.0,
            gear_id="shoe_1", gear_name="Daily Trainer X",
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="ar_3", activity_date=today - timedelta(days=1), sport_type="Run",
            name="[AdaptRun] Easy Run [tight calf]", duration_min=40.0, distance_km=7.0,
            gear_id="shoe_1", gear_name="Daily Trainer X",
        ), cfg),
    ]
    nig = compute_niggle_correlations(dm, acts + extra_false)
    assert nig["total_events"] == 3  # 2 Achilles + 1 real [tight calf]; [AdaptRun] & [Treadmill] ignored
    area_names = {p["area"] for p in nig["patterns"]}
    assert "General / Unspecified" not in area_names
    assert "Achilles / Lower Calf" in area_names and "Calf / Gastroc" in area_names
    ach = next(p for p in nig["patterns"] if p["area"] == "Achilles / Lower Calf")
    assert ach["count"] == 2
    assert ach["top_shoe"] == "Daily Trainer X"

    # Mobility stretch niggle extraction ignores "March Foothills [Treadmill]" (no false arch/foot hits)
    # AND every stretch in both post-run and pre-run libraries provides a same-muscle alternative
    from backend.mobility import build_daily_mobility_plan, POST_RUN_LIBRARY, PRE_RUN_DYNAMIC_LIBRARY
    mob_clean = build_daily_mobility_plan({"adapted_type": "EASY_AEROBIC"}, {}, extra_false[:2], today=today)
    assert mob_clean["niggle_alerts"] == []
    assert all(isinstance(s.get("alternative"), dict) and s["alternative"].get("name") and s["alternative"].get("cue") for s in mob_clean["stretches"])
    for item in list(POST_RUN_LIBRARY.values()) + list(PRE_RUN_DYNAMIC_LIBRARY):
        alt = item.get("alternative")
        assert isinstance(alt, dict) and alt.get("name") and alt.get("cue") and alt.get("when_to_use"), f"Missing alternative for {item['id']}"

    # 2. Durability log returns steady >= 45m runs with EF and ROCK_SOLID / STEADY drift badges
    dur_log = compute_long_run_durability_log(acts, zones, limit=15)
    assert len(dur_log) >= 8
    assert dur_log[0]["ef"] is not None and dur_log[0]["ef"] > 0
    assert any(r["drift_status"] == "ROCK_SOLID" for r in dur_log)

    # 3. Weekly review summarizes Mon Nov 16 .. Sun Nov 22
    wk = compute_weekly_review(dm, acts, zones, today=today)
    assert wk is not None
    assert wk["week_start"] == "2026-11-16" and wk["week_end"] == "2026-11-22"
    assert wk["run_days"] == 4
    assert wk["actual_km"] > 40.0
    assert wk["tid"]["low_pct"] >= 80.0
    assert "Longest run" in wk["highlight"]

    # 4. Weekly digest webhook validates URL and posts formatted summary
    try:
        send_weekly_digest_webhook("", wk)
        assert False, "Expected ValueError on empty webhook URL"
    except ValueError:
        pass

    class _FakeHookResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    with patch("urllib.request.urlopen", return_value=_FakeHookResp()) as mock_post:
        res_ok = send_weekly_digest_webhook("https://ntfy.sh/adaptrun-test", wk)
        assert res_ok["status"] == "SENT" and res_ok["http_status"] == 200
        assert mock_post.called


def test_v580_gpx_course_parser_split_band_db_cascade_and_race_week_countdown():
    # 1. Parse synthetic hilly GPX
    gpx_str = _synthetic_gpx(num_pts=100, step_lat=0.002, profile="HILLY")
    course = parse_gpx_course(gpx_str, filename="hilly_22k.gpx")
    assert 20.0 <= course["distance_km"] <= 24.0
    assert course["elevation_gain_m"] > 300
    assert course["elevation_loss_m"] > 300
    assert len(course["km_segments"]) >= 20

    # Invalid GPX raises ValueError
    try:
        parse_gpx_course("<not-valid-xml", filename="bad.gpx")
        assert False, "Expected ValueError on malformed GPX"
    except ValueError:
        pass

    # 2. Build pacing plan + GPX split band + non-GPX fallback split band
    today = date(2026, 11, 26)
    race = RaceGoal(
        race_id="race_hill_21",
        name="Hill City 21K",
        race_date=today + timedelta(days=3),
        distance_km=21.1,
        priority="A",
        elevation_gain_m=380,
        elevation_loss_m=380,
        terrain="ROAD",
    )
    zones = estimate_lthr_and_zones([], [], EngineConfig())
    pacing = build_race_pacing_plan(race=race, prediction=None, zones_info=zones)
    band_gpx = build_race_split_band(pacing, gpx_course=course)
    assert band_gpx is not None
    assert band_gpx["source"] == "GPX_COURSE"
    assert len(band_gpx["splits"]) >= 8
    # Uphill early split should be slower than downhill later split
    first_pace = band_gpx["splits"][0]["target_pace_sec_km"]
    last_pace = band_gpx["splits"][-1]["target_pace_sec_km"]
    assert first_pace > last_pace
    assert any("Gel #" in s["fuel_cue"] for s in band_gpx["splits"])

    band_est = build_race_split_band(pacing, gpx_course=None)
    assert band_est is not None and band_est["source"] == "COURSE_PROFILE"

    # 3. SQLite race_courses persistence + cascade delete on delete_race()
    with tempfile.TemporaryDirectory() as td:
        dbp = os.path.join(td, "gpx.db")
        init_db(dbp)
        save_races([race], dbp)
        save_race_course(race.race_id, course, dbp)
        loaded = load_race_course(race.race_id, dbp)
        assert loaded is not None and loaded["filename"] == "hilly_22k.gpx"
        delete_race(race.race_id, dbp)
        assert load_race_course(race.race_id, dbp) is None

    # 4. Race-week countdown activates <= 14d out, scales carbs to body_weight_kg, returns None > 14d out
    cd = build_race_week_countdown(race, pacing_plan=pacing, today=today, body_weight_kg=80.0)
    assert cd is not None
    assert cd["days_to_race"] == 3
    assert cd["body_weight_kg"] == 80.0
    assert len(cd["milestones"]) == 6

    far_race = RaceGoal(
        race_id="far_1",
        name="Autumn Marathon",
        race_date=today + timedelta(days=35),
        distance_km=42.2,
        priority="A",
    )
    assert build_race_week_countdown(far_race, pacing_plan=None, today=today, body_weight_kg=70.0) is None


def test_v580_weather_full_day_heat_window_and_5day_forecast():
    _WEATHER_CACHE.clear()
    base_day = date.today()
    times = []
    temps = []
    dews = []
    hums = []
    # Realistic diurnal temperature curve: cool 05-06 (15°C), hot midday 13-15 (31°C), cooling 18-20 (18-21°C)
    hourly_base_t = {
        0: 15, 1: 14.5, 2: 14, 3: 14, 4: 14, 5: 15, 6: 16, 7: 18, 8: 21, 9: 24, 10: 26,
        11: 28, 12: 30, 13: 31, 14: 31.5, 15: 30, 16: 28, 17: 25, 18: 22, 19: 19, 20: 17.5, 21: 16.5, 22: 16, 23: 15.5,
    }
    for d_off in range(5):
        ds = (base_day + timedelta(days=d_off)).isoformat()
        for hr in range(24):
            times.append(f"{ds}T{hr:02d}:00")
            temps.append(hourly_base_t[hr] + (4.0 if d_off == 2 else 0.0))
            dews.append(13.0 + (3.0 if 11 <= hr <= 17 else 0.0))
            hums.append(65.0)

    fake_payload = json.dumps({
        "hourly": {
            "time": times,
            "temperature_2m": temps,
            "dew_point_2m": dews,
            "relative_humidity_2m": hums,
        }
    }).encode("utf-8")

    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return fake_payload

    # 1. Afternoon/evening runner (preferred_run_hour=17) gets PM-focused window + full 05:00-21:00 slots
    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        w_pm = fetch_open_meteo_weather(-33.9, 18.4, preferred_run_hour=17)

    assert w_pm is not None and w_pm["temp_c"] == 25.0
    hw = w_pm["heat_window"]
    assert hw["scan_range"] == "05:00–21:00"
    assert len(hw["slots"]) == 17  # 05:00 through 21:00 inclusive
    assert hw["best_morning"]["hour"] == 5
    assert hw["best_evening"]["hour"] == 21
    assert hw["warmest_hour"] == 14
    assert hw["preferred_hour"] == 17
    assert "Best PM window:" in hw["advice"] and "Best AM:" in hw["advice"]
    assert len(w_pm["forecast_5d"]) == 5
    assert w_pm["forecast_5d"][0]["date"] == base_day.isoformat()
    assert w_pm["forecast_5d"][2]["temp_c"] > w_pm["forecast_5d"][0]["temp_c"]

    # 2. Morning runner (preferred_run_hour=6) gets AM-focused advice with PM alternative
    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        w_am = fetch_open_meteo_weather(-33.9, 18.4, preferred_run_hour=6)
    assert "Best AM window:" in w_am["heat_window"]["advice"] and "Best PM:" in w_am["heat_window"]["advice"]

    # 3. Verify unshifted Hadley + ACSM WBGT risk bands (Armstrong 2007 / Roberts 2023)
    assert compute_heat_adjustment(20.0, 11.0)["level"] == "GREEN"
    assert compute_heat_adjustment(22.0, 14.0)["level"] == "MODERATE"
    assert compute_heat_adjustment(22.0, 14.0)["force_hr_fallback"] is False
    assert compute_heat_adjustment(29.0, 16.0)["level"] == "YELLOW"
    assert compute_heat_adjustment(32.0, 17.0)["force_hr_fallback"] is True
    assert compute_heat_adjustment(35.0, 22.0)["level"] == "BLACK"
    assert compute_heat_adjustment(35.0, 22.0)["force_hr_fallback"] is True


def test_v580_frontend_ui_wiring_and_sw_version():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")
    with open(os.path.join(fe, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(fe, "styles.css"), "r", encoding="utf-8") as f:
        css = f.read()
    with open(os.path.join(fe, "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()
    with open(os.path.join(fe, "app.js"), "r", encoding="utf-8") as f:
        app_js = f.read()

    assert "adaptrun-v5." in sw
    for dom_id in (
        "raceWeekCountdownCard",
        "todaySpecMatrix",
        "weatherForecastStrip",
        "durabilityLogTable",
        "nigglePatternsContent",
        "sysBodyWeightKg",
        "sysWeeklyDigest",
    ):
        assert f'id="{dom_id}"' in html, f"Missing v5.8.0 DOM id {dom_id}"
    assert 'data-mobmode="strength"' in html

    for cls in (".sw-row1", ".sw-row2", ".sw-seg-svg", ".countdown-card", ".lc-week-sheet", ".lc-inrow-drawer", ".la-hero", ".lb-shell", ".lc-spec-grid", ".niggle-pattern-item"):
        assert cls in css, f"Missing Swiss Broadsheet CSS class {cls}"

    # Verify self-hosted woff2 fonts exist and are precached in SW
    for font_name in ("BarlowCondensed-700.woff2", "BarlowCondensed-800.woff2", "SpaceGrotesk-500.woff2", "SpaceGrotesk-700.woff2", "JetBrainsMono-500.woff2", "JetBrainsMono-700.woff2"):
        fp = os.path.join(fe, "vendor", "fonts", font_name)
        assert os.path.isfile(fp) and os.path.getsize(fp) > 5_000, f"Missing font {font_name}"
        assert f"/static/vendor/fonts/{font_name}" in sw

    # Verify every inline onclick/onchange handler in index.html is bound to window in app.js
    m_win = re.search(r"Object\.assign\(window,\s*\{(.*?)\}\);", app_js, re.S)
    assert m_win is not None
    bound_names = set(re.findall(r"\b([a-zA-Z0-9_]+)\b", m_win.group(1)))
    for handler in re.findall(r'on(?:click|input|change)="([^"]+)"', html):
        m = re.match(r"\s*([a-zA-Z0-9_]+)\s*\(", handler)
        assert m and m.group(1) in bound_names, f"Handler {handler} not bound to window in app.js"


def test_s6_flat_noisy_gpx_upload_no_overwrite_and_10k_zero_gels(tmp_path, monkeypatch):
    import asyncio
    import io
    import math
    from starlette.datastructures import UploadFile
    import backend.main as M
    import backend.database as DB

    # 1. Flat 42 km GPX with +-1m alternating GPS noise -> < 50 m gain and FLAT profile
    step_lat = 0.00027  # ~30 m per point -> 1400 pts ~= 42 km
    trkpts = []
    for i in range(1401):
        lat = 40.0 + i * step_lat
        ele = 100.0 + (1.0 if i % 2 == 0 else -1.0)
        trkpts.append(f'<trkpt lat="{lat:.6f}" lon="-74.0"><ele>{ele:.1f}</ele></trkpt>')
    flat_gpx = f'<?xml version="1.0"?><gpx version="1.1"><trk><trkseg>{"".join(trkpts)}</trkseg></trk></gpx>'
    parsed = parse_gpx_course(flat_gpx, filename="flat_42k.gpx")
    assert 41.0 <= parsed["distance_km"] <= 43.0
    assert parsed["elevation_gain_m"] < 50
    assert parsed["terrain_profile"] == "FLAT"
    assert parsed["noise_score"] > 0.9

    # 2. upload_race_gpx does NOT silently overwrite race.elevation_gain_m / elevation_loss_m
    dbp = str(tmp_path / "gpx_no_ow.db")
    DB.init_db(dbp)
    monkeypatch.setattr(DB, "DB_PATH", dbp)
    race = RaceGoal(
        race_id="r_no_ow",
        name="Flat City 10K",
        race_date=date(2026, 12, 1),
        distance_km=10.0,
        priority="A",
        elevation_gain_m=0.0,
        elevation_loss_m=0.0,
    )
    DB.save_races([race], dbp)
    hilly_gpx = _synthetic_gpx(num_pts=80, step_lat=0.002, profile="HILLY")
    up = UploadFile(filename="hilly.gpx", file=io.BytesIO(hilly_gpx.encode("utf-8")))
    resp = asyncio.run(M.upload_race_gpx("r_no_ow", up))
    assert resp["status"] == "UPLOADED"
    assert resp["suggested_elevation_gain_m"] > 100
    reloaded = DB.get_race("r_no_ow", dbp)
    assert reloaded is not None
    assert reloaded.elevation_gain_m == 0.0
    assert reloaded.elevation_loss_m == 0.0

    # 3. 10K pacing plan emits 0 gel cues (even when total duration exceeds 30 min)
    pacing_10k = {
        "race_id": "r_no_ow",
        "race_name": "Flat City 10K",
        "race_date": "2026-12-01",
        "distance_km": 10.0,
        "avg_pace_sec_km": 270.0,
        "predicted_time": "45:00",
        "first_half": {"hr_ceiling_bpm": 172, "target_pace_sec_km": 272.0},
        "second_half": {"hr_ceiling_bpm": 178, "target_pace_sec_km": 268.0},
        "fueling_plan": {"est_gels_25g": 0},
    }
    band_10k = build_race_split_band(pacing_10k)
    assert band_10k is not None
    assert not any("Gel #" in s["fuel_cue"] for s in band_10k["splits"])
