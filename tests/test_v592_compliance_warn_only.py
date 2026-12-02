"""Regression tests for v5.9.2 Compliance Auto-Throttle warning-only toggle."""

import os
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.models import ActivityIn, PrescriptionRecord, WellnessDay
from backend.periodization import assemble_adaptation_bundle, build_periodization_plan
from backend.physiology import compute_adherence_profile, compute_daily_metrics, estimate_lthr_and_zones
from backend.sanitizer import sanitize_activity


def test_v592_compliance_warn_only_config_roundtrip():
    cfg = EngineConfig()
    assert cfg.compliance_throttle_warn_only is False

    cfg.compliance_throttle_warn_only = True
    dumped = cfg.export_persisted()
    assert dumped["compliance_throttle_warn_only"] is True

    cfg2 = EngineConfig()
    cfg2.apply_persisted(dumped)
    assert cfg2.compliance_throttle_warn_only is True

    cfg2.reset_to_defaults()
    assert cfg2.compliance_throttle_warn_only is False


def test_v592_compliance_warn_only_behavior_and_periodization():
    cfg_default = EngineConfig(compliance_throttle_warn_only=False)
    cfg_warn_only = EngineConfig(compliance_throttle_warn_only=True)
    today = date(2026, 7, 15)

    # 30 days of steady base mileage so rolling 28d volume is ~40 km/wk
    well = [WellnessDay(day=today - timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(30, -1, -1)]
    acts = []
    for i in range(30, 3, -1):
        d = today - timedelta(days=i)
        if i % 2 == 0:
            acts.append(sanitize_activity(
                ActivityIn(activity_id=f"run_{i}", activity_date=d, sport_type="Run", name="Easy Run", duration_min=45.0, distance_km=8.0, raw_tss=42.0),
                cfg_default,
            ))

    # Last 3 days have locked prescriptions that were missed -> <75% adherence
    rxs = [
        PrescriptionRecord(day=today - timedelta(days=k), workout_type="EASY_AEROBIC", title="Easy Run", target_duration_min=45.0)
        for k in (1, 2, 3)
    ]
    zones = estimate_lthr_and_zones(acts, well, cfg_default)
    metrics = compute_daily_metrics(well, acts, cfg_default, prescriptions=rxs, zones_info=zones, extend_to_today=True, today_ref=today)

    adh_throttle = compute_adherence_profile(metrics, acts, rxs, zones, ref_date=today, warn_only=False)
    adh_warn = compute_adherence_profile(metrics, acts, rxs, zones, ref_date=today, warn_only=True)

    assert adh_throttle["scored_count_14d"] >= 3
    assert adh_throttle["compliance_warning"] is True
    assert adh_throttle["compliance_throttle"] is True
    assert "auto-throttle active" in (adh_throttle["coaching_cue"] or "").lower()

    assert adh_warn["compliance_warning"] is True
    assert adh_warn["compliance_throttle"] is False
    assert adh_warn["warn_only"] is True
    assert "warn-only mode" in (adh_warn["coaching_cue"] or "").lower()

    # Verify build progression stays flat when throttled vs ramps up when warn-only
    plan_throttled = build_periodization_plan([], horizon_weeks=4, daily_metrics=metrics, compliance_throttle=adh_throttle["compliance_throttle"], today=today)
    plan_warn = build_periodization_plan([], horizon_weeks=4, daily_metrics=metrics, compliance_throttle=adh_warn["compliance_throttle"], today=today)
    assert plan_warn["weeks"][2]["target_km"] > plan_throttled["weeks"][2]["target_km"]

    # Verify Today triggers still include the warning cue in warn-only mode
    bundle = assemble_adaptation_bundle(
        today=today, sanitized=acts, metrics=metrics, zones=zones,
        deload={"recommended": False}, races=[], adherence=adh_warn, cfg_snap=cfg_warn_only,
    )
    assert any("warn-only mode" in t.lower() for t in bundle["adaptation"]["triggers"])


def test_v592_frontend_wiring_and_version():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fe = os.path.join(base_dir, "frontend")
    html = open(os.path.join(fe, "index.html"), encoding="utf-8").read()
    app_js = open(os.path.join(fe, "app.js"), encoding="utf-8").read()
    sys_js = open(os.path.join(fe, "js", "system.js"), encoding="utf-8").read()
    sw = open(os.path.join(fe, "sw.js"), encoding="utf-8").read()

    assert 'id="sysComplianceWarnOnly"' in html
    assert "v5.9.2" in html
    assert "adaptrun-v5.9.2" in sw
    assert 'setIfIdle("sysComplianceWarnOnly", data.system.compliance_throttle_warn_only, true)' in app_js
    assert "data.adherence.compliance_warning" in app_js
    assert "compliance_throttle_warn_only" in sys_js
