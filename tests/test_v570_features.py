"""Regression & feature tests for AdaptRun Engine v5.7.0."""
import json
import os
import re
import sqlite3
import tempfile
from datetime import date, timedelta
from unittest.mock import patch

from backend.config import EngineConfig, resolve_day_constraint
from backend.database import (
    init_db, save_activities, save_wellness, save_races, save_settings, load_settings,
    load_activities, create_rolling_backup, restore_sqlite_backup,
)
from backend.models import ActivityIn, WellnessDay, RaceGoal, PrescriptionRecord
from backend.periodization import build_race_pacing_plan
from backend.physiology import (
    estimate_lthr_and_zones, compute_daily_metrics, compute_shoe_mileage,
    recommend_shoe_for_workout, compute_last_execution_summary,
)
from backend.planner import build_structured_workout, evaluate_daily_adaptation, parse_workout_steps
from backend.sanitizer import sanitize_activity
from backend.scheduler import get_backup_status, send_morning_digest_webhook
from backend.selector import compute_athlete_state_vector


def _default_zones():
    return estimate_lthr_and_zones([], [], EngineConfig())


def test_v570_workout_step_profile_parser_matches_all_archetypes():
    zones = _default_zones()
    archetypes = [
        "EASY_AEROBIC", "EASY_STRIDES", "TEMPO_Z3", "HILL_REPS",
        "THRESHOLD", "VO2MAX", "SUSTAINED_CLIMB", "DOWNHILL_CONDITIONING",
        "B2B_FATIGUE_RUN", "LONG_RUN",
    ]
    for wt in archetypes:
        wo = build_structured_workout(wt, zones, modality="HYBRID", current_ctl=55.0, target_race_distance_km=56.0, macrocycle_phase="Peak")
        steps = wo.get("steps", [])
        assert len(steps) >= 1, f"{wt} produced no step segments"
        tot_min = sum(s["duration_sec"] for s in steps) / 60.0
        assert abs(tot_min - wo["duration_min"]) <= 2.0, f"{wt}: steps sum {tot_min:.1f}m != duration_min {wo['duration_min']}m"
        assert all(s["zone"] in ("Z1", "Z2", "Z3", "Z4", "Z5") for s in steps)


def test_v570_indoor_treadmill_skips_heat_and_adds_incline_cues():
    zones = _default_zones()
    cfg = EngineConfig(weather_enabled=True, heat_hr_fallback_threshold_c=35.0)
    today_m = {
        "date": "2026-06-10", "state_tag": "NORMAL", "hrv_z": 0.2, "hrv_cv": 5.0, "rhr_z": 0.0,
        "sleep_hours": 7.5, "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl": 55.0,
        "ctl_ramp_7d": 2.0, "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False, "pa_hr_valid_pct": None, "rtr_gate_active": False,
    }
    hot_weather = {"temp_c": 31.0, "dew_point_c": 22.0, "source": "open-meteo"}

    out_outdoor = evaluate_daily_adaptation(today_m, [today_m], "HILL_REPS", zones, cfg, weather_info=hot_weather, modality_override="HYBRID", indoor_treadmill=False)
    out_indoor = evaluate_daily_adaptation(today_m, [today_m], "HILL_REPS", zones, cfg, weather_info=hot_weather, modality_override="HYBRID", indoor_treadmill=True)

    assert out_outdoor["modality"] == "HR_ONLY"
    assert out_indoor["modality"] == "HYBRID"
    assert out_indoor["indoor_treadmill"] is True
    assert "[Treadmill]" in out_indoor["workout"]["title"]
    assert "6-8% incline" in out_indoor["workout"]["summary"]
    assert out_indoor["workout"]["scaling"]["heat_pace_penalty_pct"] == 0.0


def test_v570_race_day_fueling_and_hydration_calculator():
    zones = _default_zones()
    ultra = RaceGoal(race_id="u1", name="Two Oceans 56k", race_date=date(2027, 4, 10), distance_km=56.0, priority="A", elevation_gain_m=1100.0, elevation_loss_m=1100.0)
    pred = {"pace_sec_km": 330.0, "distance_km": 56.0}

    plan_cool = build_race_pacing_plan(ultra, pred, zones, weather_info={"temp_c": 14.0, "dew_point_c": 9.0})
    plan_hot = build_race_pacing_plan(ultra, pred, zones, weather_info={"temp_c": 29.0, "dew_point_c": 19.0})

    assert plan_cool is not None and "fueling_plan" in plan_cool
    fp_cool = plan_cool["fueling_plan"]
    fp_hot = plan_hot["fueling_plan"]
    assert fp_cool["carbs_g_per_hr"] == "70–90"
    assert fp_cool["total_carbs_g"] >= 350 and fp_cool["est_gels_25g"] >= 14
    assert fp_cool["heat_adjusted"] is False
    assert fp_hot["heat_adjusted"] is True
    assert fp_hot["total_fluid_l"] > fp_cool["total_fluid_l"]


def test_v570_ad_hoc_schedule_swap_overrides_single_week_only():
    cfg = EngineConfig()
    # Default: Fri (4) = UNAVAILABLE, Sat (5) = PIN_LONG_RUN (150m)
    fri = date(2026, 6, 12)  # Friday
    sat = date(2026, 6, 13)  # Saturday
    next_sat = date(2026, 6, 20)
    cfg.date_overrides = {
        fri.isoformat(): {"role": "PIN_LONG_RUN", "max_duration_min": 150},
        sat.isoformat(): {"role": "UNAVAILABLE", "max_duration_min": 0},
    }
    dc_fri = resolve_day_constraint(cfg, fri)
    dc_sat = resolve_day_constraint(cfg, sat)
    dc_next_sat = resolve_day_constraint(cfg, next_sat)
    assert dc_fri["role"] == "PIN_LONG_RUN" and dc_fri["is_override"] is True
    assert dc_sat["role"] == "UNAVAILABLE" and dc_sat["is_override"] is True
    assert dc_next_sat["role"] == "PIN_LONG_RUN" and dc_next_sat["is_override"] is False


def test_v570_shoe_roles_and_workout_recommendation():
    cfg = EngineConfig()
    acts = [
        sanitize_activity(ActivityIn(activity_id="a1", activity_date=date(2026, 6, 1), sport_type="Run", name="Easy", duration_min=50, distance_km=120, gear_id="g_daily", gear_name="Pegasus"), cfg),
        sanitize_activity(ActivityIn(activity_id="a2", activity_date=date(2026, 6, 2), sport_type="Run", name="Tempo", duration_min=45, distance_km=90, gear_id="g_tempo", gear_name="Endorphin Speed"), cfg),
        sanitize_activity(ActivityIn(activity_id="a3", activity_date=date(2026, 6, 3), sport_type="Run", name="Long", duration_min=110, distance_km=210, gear_id="g_long", gear_name="Superblast"), cfg),
    ]
    roles = {"g_daily": "DAILY", "g_tempo": "TEMPO", "g_long": "LONG_RACE"}
    shoes = compute_shoe_mileage(acts, alert_km=600.0, shoe_roles=roles)
    rec_thr = recommend_shoe_for_workout(shoes, "THRESHOLD", terrain="ROAD")
    rec_lr = recommend_shoe_for_workout(shoes, "LONG_RUN", terrain="ROAD")
    rec_rest = recommend_shoe_for_workout(shoes, "REST", terrain="ROAD")
    assert rec_thr["gear_id"] == "g_tempo"
    assert rec_lr["gear_id"] == "g_long"
    assert rec_rest is None


def test_v570_last_execution_summary_side_by_side():
    cfg = EngineConfig()
    today = date(2026, 6, 10)
    yest = today - timedelta(days=1)
    well = [WellnessDay(day=yest, hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5), WellnessDay(day=today, hrv_rmssd=66.0, rhr=48.0, sleep_hours=7.5)]
    act = sanitize_activity(ActivityIn(activity_id="run_y", activity_date=yest, sport_type="Run", name="Threshold 4x8", duration_min=58.0, distance_km=11.5, raw_tss=78.0, avg_pace_sec_km=302.0), cfg)
    rx = PrescriptionRecord(day=yest, workout_type="THRESHOLD", title="Lactate Threshold 4x8m", target_duration_min=60.0, target_zone="Z4", target_quality_min=32.0, modality="HYBRID")
    zones = _default_zones()
    metrics = compute_daily_metrics(well, [act], cfg, prescriptions=[rx], zones_info=zones, extend_to_today=True, today_ref=today)
    summary = compute_last_execution_summary(metrics, [act], prescriptions=[rx], today=today)
    assert summary is not None
    assert summary["date"] == yest.isoformat()
    assert summary["days_ago"] == 1
    assert summary["prescribed_min"] == 60
    assert summary["actual_min"] == 58
    assert summary["compliance_score"] is not None
    assert summary["rpe_logged"] is False


def test_v570_webhook_formatting_and_scheme_validation():
    adaptation = {
        "date": "2026-06-10",
        "status": "AS_PLANNED",
        "adapted_type": "THRESHOLD",
        "workout": {"title": "Lactate Threshold 4x8m", "duration_min": 65, "summary": "15m WU | 4x8m @ Z4 | 10m CD"},
    }
    try:
        send_morning_digest_webhook("file:///etc/passwd", adaptation)
        assert False, "Should reject non-http(s) scheme"
    except ValueError:
        pass

    captured = {}

    class _FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class _FakeOpener:
        def open(self, req, timeout=8):
            captured["url"] = req.full_url
            captured["data"] = req.data
            captured["headers"] = dict(req.header_items())
            return _FakeResp()

    fake_addrinfo = [(2, 1, 6, "", ("93.184.216.34", 443))]
    with patch("socket.getaddrinfo", return_value=fake_addrinfo), patch(
        "urllib.request.build_opener", return_value=_FakeOpener()
    ):
        res_discord = send_morning_digest_webhook("https://discord.com/api/webhooks/123/abc", adaptation)
        assert res_discord["status"] == "SENT"
        body_d = json.loads(captured["data"].decode("utf-8"))
        assert "Lactate Threshold 4x8m" in body_d["content"]

        res_ntfy = send_morning_digest_webhook("https://ntfy.sh/adaptrun-test", adaptation)
        assert res_ntfy["status"] == "SENT"
        assert "AdaptRun: Lactate Threshold 4x8m" in captured["headers"].get("Title", "")


def test_v570_backup_scrubs_webhook_and_restore_preserves_secrets():
    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "live.db")
        bak_dir = os.path.join(td, "backups")
        init_db(db_path)
        save_settings({
            "intervals_api_key": "SECRET_ICU_KEY",
            "notification_webhook_url": "https://ntfy.sh/secret-topic",
            "auto_sync_hour": 6,
        }, db_path=db_path)
        save_activities([ActivityIn(activity_id="a_old", activity_date=date(2026, 6, 1), sport_type="Run", name="Original Run", duration_min=40, distance_km=8.0)], db_path=db_path)

        bak_path = create_rolling_backup(bak_dir, keep=4, prefix="adaptrun-weekly", db_path=db_path)
        assert bak_path and os.path.isfile(bak_path)

        # Verify secrets scrubbed from backup
        bak_settings = load_settings(bak_path)
        assert "intervals_api_key" not in bak_settings
        assert "notification_webhook_url" not in bak_settings

        # Mutate live DB after backup
        save_activities([ActivityIn(activity_id="a_new", activity_date=date(2026, 6, 2), sport_type="Run", name="Later Run", duration_min=50, distance_km=10.0)], db_path=db_path)
        assert len(load_activities(db_path)) == 2

        # Path traversal must be rejected
        try:
            restore_sqlite_backup("../live.db", bak_dir, db_path=db_path)
            assert False, "Path traversal should be rejected"
        except ValueError:
            pass

        # Restore backup -> restores 1 activity, creates pre-restore safety snapshot, preserves live secrets!
        res = restore_sqlite_backup(os.path.basename(bak_path), bak_dir, db_path=db_path)
        assert res["safety_backup"] and res["safety_backup"].startswith("pre-restore-")
        assert len(load_activities(db_path)) == 1
        assert load_activities(db_path)[0].activity_id == "a_old"
        restored_settings = load_settings(db_path)
        assert restored_settings.get("intervals_api_key") == "SECRET_ICU_KEY"
        assert restored_settings.get("notification_webhook_url") == "https://ntfy.sh/secret-topic"

        bs = get_backup_status(db_path, backup_dir=bak_dir)
        assert bs["backup_count"] >= 2 and len(bs["backups"]) >= 2
        assert bs["current_counts"]["activities"] == 1


def test_v570_frontend_modular_self_hosted_chartjs_and_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")
    with open(os.path.join(fe, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(fe, "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()
    with open(os.path.join(fe, "styles.css"), "r", encoding="utf-8") as f:
        css = f.read()
    with open(os.path.join(fe, "app.js"), "r", encoding="utf-8") as f:
        app_js = f.read()

    # Self-hosted Chart.js bundle (zero CDN dependency)
    vendor_chart = os.path.join(fe, "vendor", "chart.umd.min.js")
    assert os.path.isfile(vendor_chart) and os.path.getsize(vendor_chart) > 100_000
    assert "/static/vendor/chart.umd.min.js" in html
    assert "cdn.jsdelivr.net" not in html and "cdn.jsdelivr.net" not in sw
    assert 'type="module" src="/static/app.js"' in html
    assert "adaptrun-v5." in sw

    # Modular JS files exist and are precached in SW
    expected_mods = ["state.js", "api.js", "charts.js", "today.js", "calendar.js", "plan.js", "mobility.js", "lab.js", "system.js"]
    for mod in expected_mods:
        assert os.path.isfile(os.path.join(fe, "js", mod)), f"Missing ES module {mod}"
        assert f"/static/js/{mod}" in sw

    # New v5.7.0 UI elements & CSS
    for dom_id in ("indoorTreadmillToggle", "onboardingBanner", "todaySpecMatrix", "rpeDrawer", "stateTagDrawer", "swapDateA", "swapDateB", "sysWebhookUrl", "backupSnapshotsTable"):
        assert f'id="{dom_id}"' in html, f"Missing DOM id {dom_id}"
    assert ".sw-seg-svg" in css and ".fueling-grid" in css and ".toast-stack" in css and "env(safe-area-inset-bottom" in css

    # Verify every inline onclick/onchange handler in index.html is bound on window in app.js
    m_win = re.search(r"Object\.assign\(window,\s*\{(.*?)\}\);", app_js, re.S)
    assert m_win is not None
    bound_names = set(re.findall(r"\b([a-zA-Z0-9_]+)\b", m_win.group(1)))
    for handler in re.findall(r'on(?:click|input|change)="([^"]+)"', html):
        m = re.match(r"\s*([a-zA-Z0-9_]+)\s*\(", handler)
        assert m and m.group(1) in bound_names, f"Handler {handler} not bound to window in app.js"


def test_v570_docker_entrypoint_fixes_legacy_root_data_permissions(tmp_path, monkeypatch, capsys):
    import importlib.util

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ep_path = os.path.join(base_dir, "entrypoint.py")
    df_path = os.path.join(base_dir, "Dockerfile")
    assert os.path.isfile(ep_path)
    with open(ep_path, "r", encoding="utf-8") as f:
        ep = f.read()
    with open(df_path, "r", encoding="utf-8") as f:
        df = f.read()
    assert "os.setuid(uid)" in ep and "os.setgid(gid)" in ep and "os.execvp(" in ep
    assert "follow_symlinks=False" in ep
    assert 'DATA_DIR = "/app/data"' in ep
    assert 'ENTRYPOINT ["python", "/app/entrypoint.py"]' in df
    assert "COPY entrypoint.py ./entrypoint.py" in df

    spec = importlib.util.spec_from_file_location("entrypoint_test_mod", ep_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    data_dir = tmp_path / "data"
    outside = tmp_path / "outside.txt"
    data_dir.mkdir()
    outside.write_text("secret", encoding="utf-8")
    inside = data_dir / "adaptrun.db"
    inside.write_text("db", encoding="utf-8")
    owned = data_dir / "already_owned.db"
    owned.write_text("db", encoding="utf-8")
    link = data_dir / "escape_link"
    link.symlink_to(outside)

    chowned = []
    real_lstat = os.lstat

    def _fake_lstat(p):
        st = real_lstat(p)
        if str(p) == str(owned):
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, 1000, 1000, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
        if str(p) in (str(data_dir), str(inside)):
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, 0, 0, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
        return st

    def _fake_chown(p, uid, gid, follow_symlinks=True):
        assert follow_symlinks is False
        if str(p) == str(data_dir):
            raise PermissionError("simulated chown failure")
        chowned.append((str(p), uid, gid))

    monkeypatch.setattr(os, "lstat", _fake_lstat)
    monkeypatch.setattr(os, "chown", _fake_chown)
    mod._chown_tree(str(data_dir), 1000, 1000)

    chowned_paths = {p for p, _, _ in chowned}
    assert str(inside) in chowned_paths
    assert str(owned) not in chowned_paths
    assert str(link) not in chowned_paths
    assert str(outside) not in chowned_paths
    assert "failed to chown" in capsys.readouterr().err


def test_v571_daily_running_stretches_adaptive_routines_niggles_and_streak():
    from backend.mobility import build_daily_mobility_plan, compute_mobility_streak
    cfg = EngineConfig()
    today = date(2026, 11, 26)

    # 1. Pre-run dynamic warmup stays ~5 minutes and excludes static deep holds
    pre = build_daily_mobility_plan({"adapted_type": "THRESHOLD"}, {}, [], mode="pre_run", target_minutes=5, today=today)
    assert pre["mode"] == "pre_run"
    assert 4.0 <= pre["estimated_total_min"] <= 6.5
    assert all(s["id"].startswith("dyn_") for s in pre["stretches"])

    # 2. Long Run / Downhill eccentric focus scales cleanly across 5m / 8m / 10m
    p5 = build_daily_mobility_plan({"adapted_type": "LONG_RUN"}, {"loss_acwr": 1.32}, [], mode="post_run", target_minutes=5, today=today)
    p8 = build_daily_mobility_plan({"adapted_type": "LONG_RUN"}, {"loss_acwr": 1.32}, [], mode="post_run", target_minutes=8, today=today)
    p10 = build_daily_mobility_plan({"adapted_type": "LONG_RUN"}, {"loss_acwr": 1.32}, [], mode="post_run", target_minutes=10, today=today)
    assert p8["focus_badge"] == "LONG / ECCENTRIC"
    assert p5["estimated_total_min"] < p8["estimated_total_min"] < p10["estimated_total_min"]
    assert 4.5 <= p5["estimated_total_min"] <= 6.5
    assert 7.0 <= p8["estimated_total_min"] <= 9.5
    assert 9.0 <= p10["estimated_total_min"] <= 12.0
    assert any(s["id"] == "quad_couch_elevated" for s in p8["stretches"])

    # 3. Recent niggle note pins matching stretch to #1 with priority flag
    niggle_act = sanitize_activity(
        ActivityIn(activity_id="n1", activity_date=today - timedelta(days=1), sport_type="Run", name="Easy Run [tight left Achilles]", duration_min=45, distance_km=8.0),
        cfg,
    )
    p_nig = build_daily_mobility_plan({"adapted_type": "EASY_AEROBIC"}, {}, [niggle_act], mode="post_run", target_minutes=8, today=today)
    assert len(p_nig["niggle_alerts"]) >= 1
    assert p_nig["stretches"][0]["id"] == "soleus_wall"
    assert p_nig["stretches"][0]["priority"] is True

    # 4. Streak computation + persistence round-trip
    dates = [(today - timedelta(days=k)).isoformat() for k in (0, 1, 2, 5)]
    st = compute_mobility_streak(dates, today=today)
    assert st["completed_today"] is True
    assert st["streak_days"] == 3
    assert st["completed_last_7d"] == 4

    cfg.mobility_completed_dates = dates
    dumped = cfg.export_persisted()
    cfg2 = EngineConfig()
    cfg2.apply_persisted(dumped)
    assert cfg2.mobility_completed_dates == sorted(dates)


def test_v571_mobility_tab_ui_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(base_dir, "frontend", "styles.css"), "r", encoding="utf-8") as f:
        css = f.read()
    with open(os.path.join(base_dir, "frontend", "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()
    assert 'data-tab="mobility"' in html
    assert 'id="mobility"' in html and 'id="mobilityTimerCard"' in html and 'id="mobilityCardsGrid"' in html
    assert ".lc-spec-grid" in css and ".mobility-clock" in css
    assert "/static/js/mobility.js" in sw and "adaptrun-v5." in sw
