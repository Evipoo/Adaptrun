"""Regression tests for issue #4: calibration test prescription-record crash (NameError).

Exercises the real ``build_prescription_record`` on selector output for both opt-in
calibration test types, verifies compliance scoring against the built record, and
checks the record-today / push-today API flows don't 500.
"""
from datetime import date

import pytest

import backend.main as M
from backend.config import EngineConfig, normalize_scheduled_calibration_test
from backend.models import PrescriptionRecord, SanitizedActivity
from backend.physiology import estimate_lthr_and_zones, evaluate_workout_compliance
from backend.planner import build_prescription_record
from backend.selector import compute_athlete_state_vector, select_optimal_workout

TODAY = date(2026, 6, 3)  # Wednesday


def _zones(cfg):
    z = estimate_lthr_and_zones([], [], cfg)
    z.update({"lt1_bpm": 150, "lt2_bpm": 175, "lthr_bpm": 175})
    return z


def _green_metrics():
    return {
        "day": TODAY, "date": TODAY.isoformat(), "ctl": 50.0, "atl": 48.0, "tsb": 2.0,
        "hrv_z": 0.2, "hrv_cv": 3.0, "hrv_cv_pct": 3.0, "rhr_z": 0.0, "sleep_hours": 7.6,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "vert_acwr": 1.0, "loss_acwr": 1.0,
        "state_tag": "NORMAL", "rtr_gate_active": False, "post_race_recovery_active": False,
        "rhr": 48.0, "rolling_4w_km": 45.0,
    }


def _select_calibration(test_type: str):
    cfg = EngineConfig(max_hr_default=195, resting_hr_default=48)
    cfg.scheduled_calibration_test = normalize_scheduled_calibration_test(
        {"test_type": test_type, "scheduled_date": TODAY.isoformat()}
    )
    zones = _zones(cfg)
    m = _green_metrics()
    state_vec = compute_athlete_state_vector(TODAY, [m], [], zones, cfg)
    sel = select_optimal_workout(TODAY, state_vec, m, [m], zones, cfg, races=[])
    return sel, zones


def _run(act_id, duration_min, distance_km, avg_hr, is_interval, name):
    return SanitizedActivity(
        activity_id=act_id, activity_date=TODAY, sport_type="Run", name=name,
        duration_min=duration_min, distance_km=distance_km,
        elevation_gain_m=30.0, elevation_loss_m=30.0,
        avg_hr=avg_hr, max_hr=avg_hr + 12, avg_pace_sec_km=duration_min * 60 / distance_km,
        pa_hr_decoupling_pct=2.5, is_interval_or_race=is_interval,
    )


def test_lthr_30m_prescription_record_from_selector_output():
    sel, zones = _select_calibration("LTHR_30M")
    assert sel["adapted_type"] == "CALIBRATION_LTHR_30M"
    test_min = float(sel["workout"]["quality_min"])

    rx = build_prescription_record(sel, zones)

    assert isinstance(rx, PrescriptionRecord)
    assert rx.workout_type == "CALIBRATION_LTHR_30M"
    assert rx.day == TODAY
    assert rx.target_zone == "Z4"
    assert rx.target_quality_min == pytest.approx(test_min)
    assert rx.target_quality_min == pytest.approx(30.0)
    assert rx.target_duration_min == pytest.approx(float(sel["workout"]["duration_min"]))
    assert rx.title == sel["workout"]["title"]

    comp = evaluate_workout_compliance(
        rx,
        [_run("cal_lthr", rx.target_duration_min - 3, 10.5, 168.0, True, "[AdaptRun] 30m LTHR Calibration Test")],
        zones_info=zones,
    )
    assert comp["workout_type"] == "CALIBRATION_LTHR_30M"
    assert comp["compliance_score"] >= 80


def test_aet_60m_prescription_record_from_selector_output():
    sel, zones = _select_calibration("AET_DRIFT_60M")
    assert sel["adapted_type"] == "CALIBRATION_AET_60M"

    rx = build_prescription_record(sel, zones)

    assert isinstance(rx, PrescriptionRecord)
    assert rx.workout_type == "CALIBRATION_AET_60M"
    assert rx.target_zone == "Z2"
    assert rx.target_quality_min == 0.0
    assert rx.target_duration_min == pytest.approx(float(sel["workout"]["duration_min"]))

    comp = evaluate_workout_compliance(
        rx,
        [_run("cal_aet", rx.target_duration_min, 13.0, 148.0, False, "[AdaptRun] 60m AeT Drift Test")],
        zones_info=zones,
    )
    assert comp["workout_type"] == "CALIBRATION_AET_60M"
    assert comp["compliance_score"] >= 80


@pytest.mark.parametrize("test_type", ["LTHR_30M", "AET_DRIFT_60M"])
def test_record_and_push_today_endpoints_do_not_500(monkeypatch, test_type):
    try:
        from fastapi.testclient import TestClient
    except ImportError as exc:  # pragma: no cover
        pytest.skip(f"FastAPI TestClient unavailable: {exc}")

    sel, zones = _select_calibration(test_type)
    cfg = EngineConfig(max_hr_default=195, resting_hr_default=48)
    cfg.intervals_api_key = "test-key"
    cfg.intervals_athlete_id = "i1"
    cfg.push_horizon_days = 1
    saved, pushed = [], []

    class _FakeClient:
        def __init__(self, *_a, **_k):
            pass

        def push_daily_workout(self, day, title, syntax, **kw):
            pushed.append((day, title, kw.get("workout_type")))
            return {"action": "CREATED"}

    def _fake_bundle(**_kw):
        return {"adaptation": sel, "zones": zones, "cfg": cfg, "today": TODAY,
                "sanitized": [], "metrics": [_green_metrics()], "races": [],
                "periodization": {}, "target_dist": 21.1, "state_vec": {}}

    monkeypatch.setattr(M, "_build_today_adaptation_bundle", _fake_bundle)
    monkeypatch.setattr(M, "save_prescriptions", lambda rxs: saved.extend(rxs))
    monkeypatch.setattr(M, "add_system_log", lambda *a, **k: None)
    monkeypatch.setattr(M, "IntervalsClient", _FakeClient)
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN", raising=False)

    client = TestClient(M.app, raise_server_exceptions=False)
    r = client.post("/api/prescriptions/record-today")
    assert r.status_code == 200, r.text
    assert r.json()["prescription"]["workout_type"] == sel["adapted_type"]

    r_push = client.post("/api/intervals/push-today")
    assert r_push.status_code == 200, r_push.text
    assert pushed and pushed[0][2] == sel["adapted_type"]
    assert len(saved) == 2 and all(rx.workout_type == sel["adapted_type"] for rx in saved)
