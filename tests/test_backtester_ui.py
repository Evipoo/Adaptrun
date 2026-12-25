import os
import re
import tempfile
from datetime import date, timedelta
from backend.config import EngineConfig
from backend.models import ActivityIn, WellnessDay, BacktestRequest, PrescriptionRecord, RaceGoal
from backend.sanitizer import sanitize_activity, detect_data_gaps
from backend.physiology import (
    compute_daily_metrics, estimate_lthr_and_zones, compute_adaptive_deload_status,
    estimate_threshold_pace_prefit, evaluate_workout_compliance
)
from backend.planner import evaluate_daily_adaptation
from backend.backtester import run_backtest
from backend.intervals_client import parse_activities_csv, parse_intervals_activity, _convert_gap_to_sec_km, IntervalsClient, _parse_zone_times
from backend.database import (
    init_db, seed_realistic_dataset, save_activities, load_activities, save_wellness, load_wellness,
    save_settings, load_settings, log_post_run_feedback, save_prescriptions,
    load_prescriptions, save_races, load_races, delete_race, get_conn
)
from backend.injury_risk import evaluate_injury_risk


def test_full_730d_pipeline_lthr_and_backtester():
    cfg = EngineConfig()
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        seed_realistic_dataset(db_path=db_path, days=730)
        raw_acts = load_activities(db_path=db_path)
        well = load_wellness(db_path=db_path)
        san = [sanitize_activity(a, cfg) for a in raw_acts]

        assert sum(1 for a in san if a.cadence_lock_flagged) >= 5
        gaps = detect_data_gaps(well, san)
        assert any(g["type"] == "BIOMETRIC_GAP" for g in gaps)

        metrics = compute_daily_metrics(well, san, cfg)
        zones = estimate_lthr_and_zones(san, well, cfg)
        assert 150 <= zones["lthr_bpm"] <= 215
        assert len(zones["zones"]) == 5

        adaptation = evaluate_daily_adaptation(metrics[-1], metrics[-7:], "THRESHOLD", zones, cfg)
        assert "Z2 HR" in adaptation["workout"]["intervals_icu_syntax"]

        bt_insample = run_backtest(metrics, BacktestRequest(run_grid_search=True, walk_forward=False))
        assert bt_insample["current_ruleset"]["total_evaluated_days"] > 600
        assert bt_insample["recommended_ruleset"]["f1_score"] >= bt_insample["current_ruleset"]["f1_score"]

        bt_wf = run_backtest(metrics, BacktestRequest(run_grid_search=True, walk_forward=True))
        assert bt_wf["walk_forward"]["num_folds"] >= 5
        assert bt_wf["recommended_ruleset"]["total_evaluated_days"] > 600
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v15_pwa_manifest_and_assets():
    import json
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")

    manifest_path = os.path.join(fe, "manifest.json")
    assert os.path.exists(manifest_path)
    assert os.path.exists(os.path.join(fe, "sw.js"))
    assert os.path.exists(os.path.join(fe, "icon.svg"))
    with open(manifest_path, "r", encoding="utf-8") as f:
        m = json.load(f)
    assert m["short_name"] == "AdaptRun"
    assert m["display"] == "standalone"


def test_v20_automated_workout_compliance_loop_and_walk_forward():
    d1 = date(2026, 9, 1)
    d2 = date(2026, 9, 2)
    rx_fail = PrescriptionRecord(day=d2, workout_type="THRESHOLD", title="Threshold 4x8m", target_duration_min=65.0, target_zone="Z4", target_quality_min=24.0)
    act_bad = sanitize_activity(ActivityIn(
        activity_id="c2", activity_date=d2, sport_type="Run", name="Bailed Threshold",
        duration_min=25.0, distance_km=4.8, avg_hr=158, gap_sec_km=315, raw_tss=28.0,
        time_in_zones_min={"Z1": 8.0, "Z2": 14.0, "Z3": 0.0, "Z4": 3.0, "Z5": 0.0}
    ), EngineConfig())
    comp_bad = evaluate_workout_compliance(rx_fail, [act_bad])
    assert comp_bad["auto_failed_workout"] is True

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        seed_realistic_dataset(db_path=db_path, days=730)
        metrics = compute_daily_metrics(load_wellness(db_path), [sanitize_activity(a, EngineConfig()) for a in load_activities(db_path)], EngineConfig())
        bt = run_backtest(metrics, BacktestRequest(run_grid_search=True, walk_forward=True))
        assert bt["walk_forward"]["num_folds"] >= 5
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_v44_backtester_inherits_live_calibration_config():
    from backend.backtester import evaluate_risk_tolerance
    base = date(2026, 9, 1)
    metrics = []
    for i in range(35):
        metrics.append({
            "date": (base + timedelta(days=i)).isoformat(),
            "state_tag": "NORMAL", "hrv_z": 0.1, "hrv_cv": 5.0, "rhr_z": 0.0,
            "sleep_hours": 6.0, "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_7d": 1.0,
            "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
            "pa_hr_valid_pct": None, "negative_outcome": False,
        })
    metrics[32]["negative_outcome"] = True

    # With default sleep_downgrade_hours=5.5, 6.0h sleep is NOT flagged
    res_default = evaluate_risk_tolerance(metrics, "NORMAL", start_idx=30, end_idx=35, cfg=EngineConfig(sleep_downgrade_hours=5.5))
    assert len(res_default["sample_flagged_days"]) == 0

    # With athlete's live sleep_downgrade_hours=6.5, 6.0h sleep IS flagged via inherited cfg
    res_custom = evaluate_risk_tolerance(metrics, "NORMAL", start_idx=30, end_idx=35, cfg=EngineConfig(sleep_downgrade_hours=6.5))
    assert len(res_custom["sample_flagged_days"]) == 5


def test_v54_cream_sage_ui_theme_charts_and_controls():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", "styles.css"), "r", encoding="utf-8") as f:
        css = f.read()
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    js = _read_frontend_js(base_dir)

    # Pine-Carbon Dark Swiss Broadsheet CSS tokens
    assert "--bg: #0f1411;" in css and "--card-elevated: #19221c;" in css and "--accent: #ff5a1f;" in css and "--muted: #8b978a;" in css and "--text: #eef0ea;" in css
    # New v5.4 UI controls
    assert 'id="raceElevLoss"' in html and 'id="sysFuelingCues"' in html
    assert 'value="SUSTAINED_CLIMB"' in html and 'value="DOWNHILL_CONDITIONING"' in html and 'value="B2B_FATIGUE_RUN"' in html
    # Analytics chart upgrades (corridor plugin + dual-axis vert + index tooltips)
    assert "normalCorridorBand" in js and "yVert" in js and 'mode: "index"' in js


def test_v545_backtester_causality_onset_and_unbiased_fold_selection():
    from backend.backtester import evaluate_risk_tolerance, run_walk_forward_backtest

    base = date(2026, 1, 1)
    def mk_day(idx, **overrides):
        row = {
            "date": (base + timedelta(days=idx)).isoformat(),
            "state_tag": "NORMAL",
            "hrv_z": 0.1,
            "hrv_cv": 5.0,
            "rhr_z": 0.0,
            "sleep_hours": 7.5,
            "sys_acwr": 1.0,
            "mech_acwr": 1.0,
            "ctl_ramp_7d": 1.0,
            "ctl_ramp_exceeded": False,
            "vol_ramp_exceeded": False,
            "pa_hr_valid_pct": None,
            "negative_outcome": False,
        }
        row.update(overrides)
        return row

    # 1. INJURY, ILLNESS, NO_DATA days are skipped (no trivial self-prediction TP)
    metrics = [mk_day(i) for i in range(45)]
    # Day 32: flagged normal day -> future onset on Day 34 (true positive)
    metrics[32]["hrv_z"] = -1.5
    # Days 34..37: ongoing INJURY block (negative_outcome=True on all 4 days)
    for j in range(34, 38):
        metrics[j]["state_tag"] = "INJURY"
        metrics[j]["negative_outcome"] = True
    # Day 39: NO_DATA with low HRV (must be skipped)
    metrics[39]["state_tag"] = "NO_DATA"
    metrics[39]["hrv_z"] = -2.0
    # Day 40: ILLNESS (must be skipped)
    metrics[40]["state_tag"] = "ILLNESS"
    # Day 42: same-day negative_outcome with low HRV (must NOT count as future TP; no future onset on 43..44)
    metrics[42]["hrv_z"] = -1.5
    metrics[42]["negative_outcome"] = True

    res = evaluate_risk_tolerance(metrics, "NORMAL", lead_window_days=3, start_idx=30, end_idx=45)
    # 15 days minus 4 INJURY - 1 NO_DATA - 1 ILLNESS = 9 evaluated days
    assert res["total_evaluated_days"] == 9
    flagged_by_date = {ev["date"]: ev for ev in res["sample_flagged_days"]}
    assert metrics[32]["date"] in flagged_by_date and flagged_by_date[metrics[32]["date"]]["outcome_in_window"] is True
    # Day 42 only had same-day outcome, NOT a strictly future onset -> False Positive
    assert metrics[42]["date"] in flagged_by_date and flagged_by_date[metrics[42]["date"]]["outcome_in_window"] is False
    # Skipped INJURY / NO_DATA / ILLNESS dates never appear in flagged_events
    assert metrics[34]["date"] not in flagged_by_date
    assert metrics[39]["date"] not in flagged_by_date
    assert metrics[40]["date"] not in flagged_by_date

    # 2. Ongoing continuation of negative_outcome is NOT treated as a new onset
    cont_metrics = [mk_day(i) for i in range(40)]
    cont_metrics[32]["hrv_z"] = -1.5
    cont_metrics[32]["negative_outcome"] = True
    cont_metrics[33]["negative_outcome"] = True  # Continuation of day 32, NOT a new onset!
    res_cont = evaluate_risk_tolerance(cont_metrics, "NORMAL", lead_window_days=2, start_idx=30, end_idx=40)
    ev32 = next(ev for ev in res_cont["sample_flagged_days"] if ev["date"] == cont_metrics[32]["date"])
    assert ev32["outcome_in_window"] is False

    # 3. Walk-forward chooses recommended_thresholds strictly from the most recent training fold (folds[-1])
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        seed_realistic_dataset(db_path=db_path, days=730)
        m_full = compute_daily_metrics(
            load_wellness(db_path),
            [sanitize_activity(a, EngineConfig()) for a in load_activities(db_path)],
            EngineConfig(),
        )
        wf = run_walk_forward_backtest(m_full, BacktestRequest(run_grid_search=True, walk_forward=True))
        assert wf["num_folds"] >= 5
        assert wf["recommended_risk_tolerance"] == wf["folds"][-1]["learned_risk_tolerance"]
        assert wf["oos_roc_auc"] is None or (0.0 <= wf["oos_roc_auc"] <= 1.0)
        assert wf["oos_brier_score"] is None or (0.0 <= wf["oos_brier_score"] <= 1.0)
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_probabilistic_backtester_auc_brier_and_5level_sweep():
    from backend.backtester import _compute_brier_score, _compute_roc_auc
    from backend.config import VALID_RISK_TOLERANCES

    assert _compute_roc_auc([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1]) == 1.0
    assert _compute_roc_auc([0.9, 0.8, 0.2, 0.1], [0, 0, 1, 1]) == 0.0
    assert _compute_roc_auc([0.5, 0.5, 0.5, 0.5], [0, 0, 1, 1]) == 0.5
    assert _compute_roc_auc([0.2, 0.4], [0, 0]) is None
    assert _compute_brier_score([0.0, 1.0], [0, 1]) == 0.0
    assert _compute_brier_score([0.5, 0.5], [0, 1]) == 0.25

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        seed_realistic_dataset(db_path=db_path, days=360)
        m_full = compute_daily_metrics(
            load_wellness(db_path),
            [sanitize_activity(a, EngineConfig()) for a in load_activities(db_path)],
            EngineConfig(),
        )
        bt = run_backtest(m_full, BacktestRequest(risk_tolerance="NORMAL", run_grid_search=True, walk_forward=True))
        assert [s["risk_tolerance"] for s in bt["tolerance_sweep"]] == list(VALID_RISK_TOLERANCES)
        assert bt["recommended_ruleset"]["risk_tolerance"] in VALID_RISK_TOLERANCES
        assert bt["walk_forward"]["oos_brier_score"] is not None
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def _read_frontend_js(base_dir: str) -> str:
    """Reads frontend/app.js plus all modular ES files under frontend/js/*.js."""
    parts = []
    fe_dir = os.path.join(base_dir, "frontend")
    with open(os.path.join(fe_dir, "app.js"), "r", encoding="utf-8") as f:
        parts.append(f.read())
    js_dir = os.path.join(fe_dir, "js")
    if os.path.isdir(js_dir):
        for fname in sorted(os.listdir(js_dir)):
            if fname.endswith(".js"):
                with open(os.path.join(js_dir, fname), "r", encoding="utf-8") as f:
                    parts.append(f.read())
    return "\n".join(parts)


def test_v551_morning_first_ux_wcag_contrast_and_chart_clarity():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(base_dir, "frontend", "styles.css"), "r", encoding="utf-8") as f:
        css = f.read()
    js = _read_frontend_js(base_dir)
    with open(os.path.join(base_dir, "frontend", "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()

    # 1. Required Milestone 3 DOM IDs, controls & CSS tokens (legacy backtester threshold inputs removed in Option A)
    for dead_bt_id in ("btHrvZ", "btHrvCv", "btRhrZ", "btAcwr"):
        assert f'id="{dead_bt_id}"' not in html
    assert 'id="btRiskTolerance"' in html
    assert 'id="efSvgSection"' in html
    assert 'id="todayInspector"' in html
    assert 'id="overrideActivePill"' in html
    assert 'id="modalitySelect"' in html and 'id="plannedSelect"' in html
    assert 'id="icuId"' not in html and 'id="icuKey"' not in html
    assert 'data-viewport="90"' in html
    assert 'id="planSeasonSvg"' in html
    assert 'height="110"' not in html and 'height="80"' not in html

    # 2. CSS WCAG AA tokens & chart heights
    assert "--text-soft:" in css
    assert ".sw-row1" in css
    assert "tabular-nums" in css
    assert "#151c17" in css

    # 3. JS features, fixes & sandbox isolation
    assert "function editRace(" in js
    assert "function cancelEditRace(" in js
    assert "function restoreRtrGate(" in js
    assert "maintainAspectRatio: false" in js
    assert 'Pa:Hr: ${l.pa_hr_valid_pct ?? "Gated"}%' not in js
    assert 'Pa:Hr ${infoTip("pahr")}' in js
    assert "window.confirm(" in js
    assert "has_only_seed_data" in js
    assert "rhr_z_alert" in js
    assert "loss_acwr" in js and "sys_acwr" in js and "mech_acwr" in js and "vol_7d_km" in js
    assert "adaptrun-v5." in sw

    # 4. Sandbox isolation: runSimulation() must not overwrite global Plan & Races schedule
    m_sim = re.search(r"async function runSimulation\(\)\s*\{(.*?)\n\}", js, re.S)
    assert m_sim is not None and "renderSchedule(" not in m_sim.group(1)

    # 5. Every inline onclick/onchange/oninput handler in index.html & JS is defined
    defined_funcs = set(re.findall(r"(?:export\s+)?(?:async\s+)?function\s+([a-zA-Z0-9_]+)\s*\(", js))
    for src in (html, js):
        for handler in re.findall(r'on(?:click|input|change)="([^"]+)"', src):
            m = re.match(r"\s*([a-zA-Z0-9_]+)\s*\(", handler)
            assert m and m.group(1) in defined_funcs, f"Unwired handler: {handler}"


def test_v560_race_pacing_qualifier_backup_and_shoe_ui_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    js = _read_frontend_js(base_dir)
    with open(os.path.join(base_dir, "frontend", "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()

    # Race Pacing content, Qualifier checkbox, Shoe settings + table, Rolling backup controls, SW v5.x
    assert 'id="racePacingContent"' in html
    assert 'id="raceIsQualifier"' in html
    assert 'id="sysShoeAlerts"' in html and 'id="sysShoeAlertKm"' in html
    assert 'id="shoeMileageTable"' in html
    assert 'id="backupStatusReadout"' in html and 'onclick="triggerBackupNow()"' in html
    assert "adaptrun-v5." in sw

    assert "function renderRacePacingPlan(" in js
    assert "function renderShoeMileage(" in js
    assert "function renderBackupStatus(" in js
    assert "function triggerBackupNow(" in js
    assert "is_qualifier" in js and "enable_shoe_alerts" in js and "shoe_alert_km" in js

    # Every inline onclick/onchange/oninput handler in index.html & JS is defined
    defined_funcs = set(re.findall(r"(?:export\s+)?(?:async\s+)?function\s+([a-zA-Z0-9_]+)\s*\(", js))
    for src in (html, js):
        for handler in re.findall(r'on(?:click|input|change)="([^"]+)"', src):
            m = re.match(r"\s*([a-zA-Z0-9_]+)\s*\(", handler)
            assert m and m.group(1) in defined_funcs, f"Unwired handler: {handler}"


def test_v562_race_day_fitness_and_times_ui_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    js = _read_frontend_js(base_dir)
    with open(os.path.join(base_dir, "frontend", "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()

    assert 'id="raceDayFitnessContent"' in html
    assert 'id="raceDayTimesTable"' in html
    assert "function renderRaceDayProjection(" in js
    assert "race_day_projection" in js and "realistic_85" in js and "ceiling_100" in js
    assert "adaptrun-v5." in sw


def test_v563_focus_sync_frontend_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = _read_frontend_js(base_dir)
    with open(os.path.join(base_dir, "frontend", "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()

    assert "async function triggerFocusSync()" in js
    assert "/api/intervals/focus-sync" in js
    assert 'document.addEventListener("visibilitychange"' in js
    assert 'window.addEventListener("focus"' in js
    assert "FOCUS_SYNC_COOLDOWN_MS" in js
    assert "adaptrun-v5." in sw


def test_v564_completed_today_ui_wiring():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = _read_frontend_js(base_dir)
    with open(os.path.join(base_dir, "frontend", "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()

    assert 'ad.status === "COMPLETED_TODAY"' in js
    assert 'd.workout_type === "COMPLETED_RUN"' in js
    assert "adaptrun-v5." in sw


def test_phase5_backtester_volume_per_risk_metrics_and_ui_columns():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name
    try:
        cfg = EngineConfig()
        seed_realistic_dataset(db_path=db_path, days=240)
        metrics = compute_daily_metrics(
            load_wellness(db_path),
            [sanitize_activity(a, cfg) for a in load_activities(db_path)],
            cfg,
        )
        bt = run_backtest(metrics, BacktestRequest(run_grid_search=True, walk_forward=False))
        sweep = bt["tolerance_sweep"]
        assert len(sweep) == 5
        for row in sweep:
            assert 0.0 <= row["unblocked_volume_pct"] <= 100.0
            assert 0.0 <= row["mean_risk_pct"] <= 100.0
            assert row["km_per_risk_unit"] >= 0.0
        unblocked = [row["unblocked_volume_pct"] for row in sweep]
        assert unblocked == sorted(unblocked)
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", "js", "lab.js"), "r", encoding="utf-8") as f:
        lab_js = f.read()
    assert "Allow Vol" in lab_js and "km / Risk" in lab_js
    assert "unblocked_volume_pct" in lab_js and "km_per_risk_unit" in lab_js


def _readiness(metrics, recent, cfg):
    found = evaluate_injury_risk(metrics, recent, cfg)
    return found["severity"], found["risk_pct"], found["notes"]


def test_v43_backtester_matches_live_readiness_engine():
    from backend.backtester import evaluate_risk_tolerance

    # Build 35 days of metrics: days 0..29 warmup, days 30..34 test distinct readiness paths
    base = date(2026, 9, 1)
    metrics = []
    for i in range(35):
        metrics.append({
            "date": (base + timedelta(days=i)).isoformat(),
            "state_tag": "NORMAL",
            "hrv_z": 0.1,
            "hrv_cv": 5.0,
            "rhr_z": 0.0,
            "sleep_hours": 7.5,
            "sys_acwr": 1.0,
            "mech_acwr": 1.0,
            "ctl_ramp_7d": 1.0,
            "ctl_ramp_exceeded": False,
            "vol_ramp_exceeded": False,
            "pa_hr_valid_pct": None,
            "negative_outcome": False,
        })

    # Day 30: green (severity 0)
    # Day 31: sleep deficit 5.0h -> live readiness flags severity=1 (previously ignored by old backtester!)
    metrics[31]["sleep_hours"] = 5.0
    metrics[31]["negative_outcome"] = True
    # Day 32: Acute single-session spike + high monotony -> live readiness flags severity>=1
    metrics[32]["recent_spike_ratio"] = 1.9
    metrics[32]["foster_monotony_7d"] = 2.8
    # Day 33: green
    # Day 34: HRV Z = -1.4 -> live readiness flags severity=1
    metrics[34]["hrv_z"] = -1.4
    metrics[34]["negative_outcome"] = True

    cand_cfg = EngineConfig(
        risk_tolerance="NORMAL", hrv_z_downgrade=-1.2, hrv_cv_alert=10.0, rhr_z_alert=1.5, acwr_caution=1.35, acwr_danger=1.50
    )
    res = evaluate_risk_tolerance(metrics, "NORMAL", lead_window_days=1, start_idx=30, end_idx=35, cfg=cand_cfg)
    flagged_dates = {ev["date"] for ev in res["sample_flagged_days"]}

    expected_flagged = set()
    for i in range(30, 35):
        sev, _, _ = _readiness(metrics[i], metrics[max(0, i - 2): i + 1], cand_cfg)
        if sev >= 1:
            expected_flagged.add(metrics[i]["date"])

    assert flagged_dates == expected_flagged
    assert metrics[31]["date"] in flagged_dates  # Sleep deficit flagged via unified engine
    assert metrics[32]["date"] in flagged_dates  # Continuous load risk flagged via unified engine
    assert metrics[34]["date"] in flagged_dates  # HRV Z flagged via unified engine
    assert metrics[30]["date"] not in flagged_dates
