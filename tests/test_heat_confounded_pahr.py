"""
Issue #11: heat-confounded Pa:Hr Decoupling must not inject readiness strain.

Outdoor runs in YELLOW+ shade WBGT (>= 22.3°C) whose decoupling exceeds the alert threshold are
gated off in activity sanitization (`pa_hr_valid = False`, explicit heat-confounded note) and contribute
zero readiness strain points (incl. the cardiac-cost fallback and back-to-back autonomic gates).
"""
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.models import ActivityIn, WellnessDay
from backend.physiology import compute_daily_metrics
from backend.injury_risk import evaluate_injury_risk
from backend.sanitizer import sanitize_activity
from backend.selector import has_biometric_or_medical_strain
from backend.weather import compute_wbgt_shade_c

BASE = date(2026, 6, 1)


def _steady_run(**kw) -> ActivityIn:
    fields = dict(
        activity_id="r", activity_date=BASE, sport_type="Run", name="Easy Aerobic",
        duration_min=70.0, distance_km=12.0, elevation_gain_m=60.0, elevation_loss_m=60.0,
        avg_hr=142.0, avg_pace_sec_km=350.0, gap_sec_km=348.0, raw_tss=60.0,
    )
    fields.update(kw)
    return ActivityIn(**fields)


# --- Activity sanitization -------------------------------------------------------------------

def test_wbgt_fixtures_are_in_expected_bands():
    assert compute_wbgt_shade_c(28.0, 20.0) >= 22.3      # YELLOW
    assert compute_wbgt_shade_c(32.0, 22.0) >= 25.7      # RED
    assert compute_wbgt_shade_c(26.0, 18.0) < 22.3       # MODERATE (just under)
    assert compute_wbgt_shade_c(18.0, 10.0) < 18.3       # GREEN


def test_hot_outdoor_drift_run_is_gated_with_heat_note():
    cfg = EngineConfig()
    for temp, dew in ((28.0, 20.0), (32.0, 22.0)):
        san = sanitize_activity(_steady_run(pa_hr_decoupling=8.5, temp_c=temp, dew_point_c=dew), cfg)
        assert san.pa_hr_valid is False
        assert san.pa_hr_heat_confounded is True
        assert any("heat-confounded" in n.lower() for n in san.sanitizer_notes), san.sanitizer_notes
        assert any("WBGT" in n for n in san.sanitizer_notes)


def test_warm_stable_run_below_alert_remains_valid():
    cfg = EngineConfig()
    for dec in (3.2, cfg.pa_hr_decoupling_alert):  # threshold itself does not "exceed" the alert
        san = sanitize_activity(_steady_run(pa_hr_decoupling=dec, temp_c=30.0, dew_point_c=20.0), cfg)
        assert san.pa_hr_valid is True
        assert san.pa_hr_heat_confounded is False
        assert not any("heat-confounded" in n.lower() for n in san.sanitizer_notes)


def test_cool_and_indoor_drift_runs_remain_valid():
    cfg = EngineConfig()
    cool_moderate = sanitize_activity(_steady_run(pa_hr_decoupling=8.5, temp_c=26.0, dew_point_c=18.0), cfg)
    cool_green = sanitize_activity(_steady_run(pa_hr_decoupling=8.5, temp_c=18.0, dew_point_c=10.0), cfg)
    virtual = sanitize_activity(
        _steady_run(sport_type="VirtualRun", pa_hr_decoupling=8.5, temp_c=32.0, dew_point_c=22.0), cfg
    )
    treadmill = sanitize_activity(
        _steady_run(name="Treadmill Easy", pa_hr_decoupling=8.5, temp_c=32.0, dew_point_c=22.0), cfg
    )
    for san in (cool_moderate, cool_green, virtual, treadmill):
        assert san.pa_hr_valid is True, san.sanitizer_notes
        assert san.pa_hr_heat_confounded is False


def test_hot_run_failing_other_criteria_still_gated_for_those_reasons():
    cfg = EngineConfig()
    short_hot = sanitize_activity(
        _steady_run(duration_min=30.0, distance_km=5.0, pa_hr_decoupling=9.0, temp_c=30.0, dew_point_c=20.0), cfg
    )
    assert short_hot.pa_hr_valid is False
    note = " ".join(short_hot.sanitizer_notes)
    assert "duration" in note and "heat-confounded" in note.lower()


# --- Downstream readiness strain ---------------------------------------------------------------

def _metrics_with_final_run(final_run: ActivityIn, cfg: EngineConfig, cc_baseline: bool = False):
    days = 30
    well = [WellnessDay(day=BASE + timedelta(days=i), hrv_rmssd=65.0, rhr=48.0, sleep_hours=7.5) for i in range(days)]
    acts = []
    if cc_baseline:
        for i in range(0, days - 2, 2):
            acts.append(sanitize_activity(_steady_run(
                activity_id=f"b{i}", activity_date=BASE + timedelta(days=i), duration_min=40.0,
                distance_km=7.0, hr_load=40.0, pace_load=40.0, temp_c=15.0, dew_point_c=8.0,
            ), cfg))
    acts.append(sanitize_activity(final_run.model_copy(update={"activity_date": BASE + timedelta(days=days - 1)}), cfg))
    return compute_daily_metrics(well, acts, cfg)


def test_hot_drift_run_adds_zero_strain_and_no_autonomic_block():
    cfg = EngineConfig()
    hot = _steady_run(activity_id="hot", pa_hr_decoupling=9.0, temp_c=30.0, dew_point_c=20.0)
    metrics = _metrics_with_final_run(hot, cfg)
    today = metrics[-1]
    assert today["pa_hr_valid_pct"] is None
    risk = evaluate_injury_risk(today, metrics, cfg)
    assert not any("Pa:Hr" in d["label"] or "Decoupling" in d["label"] for d in risk["drivers"])
    assert not any("Cardiac Cost" in d["label"] for d in risk["drivers"])
    assert has_biometric_or_medical_strain(today, metrics, cfg) is False


def test_cool_drift_run_still_triggers_hidden_aerobic_fatigue():
    cfg = EngineConfig()
    cool = _steady_run(activity_id="cool", pa_hr_decoupling=9.0, temp_c=15.0, dew_point_c=8.0)
    metrics = _metrics_with_final_run(cool, cfg)
    today = metrics[-1]
    assert today["pa_hr_valid_pct"] == 9.0
    risk = evaluate_injury_risk(today, metrics, cfg)
    assert any(d["key"] == "pa_hr_excess" for d in risk["drivers"])
    assert risk["severity"] >= 1
    assert has_biometric_or_medical_strain(today, metrics, cfg) is True


def test_heat_gated_run_does_not_fall_back_to_cardiac_cost_strain():
    cfg = EngineConfig()
    # HR load / pace load = 1.6x the 60d baseline (1.0) -> would trip the cardiac-cost fallback if counted.
    hot = _steady_run(activity_id="hot", pa_hr_decoupling=9.0, temp_c=30.0, dew_point_c=20.0,
                      hr_load=80.0, pace_load=50.0)
    metrics = _metrics_with_final_run(hot, cfg, cc_baseline=True)
    today = metrics[-1]
    assert today["cardiac_cost_elevated"] is False
    risk = evaluate_injury_risk(today, metrics, cfg)
    assert not any(d["key"] == "cardiac_cost_elevated" for d in risk["drivers"])
    assert has_biometric_or_medical_strain(today, metrics, cfg) is False

    # <45m hot run without Pa:Hr must also be directly gated off by ambient WBGT >= 22.3°C
    short_hot = _steady_run(activity_id="short_hot", duration_min=35.0, distance_km=6.0,
                            temp_c=30.0, dew_point_c=20.0, hr_load=80.0, pace_load=50.0)
    metrics_sh = _metrics_with_final_run(short_hot, cfg, cc_baseline=True)
    assert metrics_sh[-1]["cardiac_cost_elevated"] is False

    # Control: the same ratio on a cool, non-Pa:Hr run does trip the fallback.
    cool = _steady_run(activity_id="cool", duration_min=40.0, distance_km=7.0, temp_c=15.0, dew_point_c=8.0,
                       hr_load=80.0, pace_load=50.0)
    metrics_c = _metrics_with_final_run(cool, cfg, cc_baseline=True)
    assert metrics_c[-1]["cardiac_cost_elevated"] is True
