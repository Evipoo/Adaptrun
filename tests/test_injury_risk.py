"""Unit tests for Phase 1 pure-Python probabilistic injury-risk evaluator and continuous features."""

from datetime import date, timedelta

from backend.config import (
    EngineConfig,
    PERSISTED_KEYS,
    RISK_TOLERANCE_PRESETS,
    VALID_RISK_TOLERANCES,
    normalize_risk_tolerance,
)
from backend.injury_risk import evaluate_injury_risk
from backend.models import ActivityIn, WellnessDay
from backend.physiology import compute_daily_metrics
from backend.sanitizer import sanitize_activity


def _healthy_metrics(**overrides) -> dict:
    base = {
        "date": "2026-11-10",
        "state_tag": "NORMAL",
        "hrv_rmssd": 55.0,
        "hrv_z": 0.1,
        "hrv_cv": 3.0,
        "rhr_z": 0.0,
        "sleep_hours": 7.8,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "recent_spike_ratio": 1.0,
        "single_session_spike_ratio": 1.0,
        "foster_monotony_7d": 1.1,
        "high_intensity_share_7d": 0.12,
        "consecutive_hard_days": 0,
        "vol_ramp_2w_ratio": 1.05,
        "subjective_distress_score": 0.0,
        "heavy_strength_yesterday": False,
        "cardiac_cost_elevated": False,
        "pa_hr_valid_pct": None,
    }
    base.update(overrides)
    return base


def test_risk_tolerance_normalization_and_persistence():
    assert "risk_tolerance" in PERSISTED_KEYS
    assert VALID_RISK_TOLERANCES == ("VERY_LOW", "LOW", "NORMAL", "HIGH", "VERY_HIGH")
    assert normalize_risk_tolerance("very_high") == "VERY_HIGH"
    assert normalize_risk_tolerance(" invalid ") == "NORMAL"
    assert normalize_risk_tolerance(None) == "NORMAL"

    cfg = EngineConfig(risk_tolerance="bogus")
    assert cfg.risk_tolerance == "NORMAL"
    cfg.apply_persisted({"risk_tolerance": "LOW"})
    assert cfg.risk_tolerance == "LOW"
    assert cfg.export_persisted()["risk_tolerance"] == "LOW"

    # Caution & Rest thresholds rise monotonically across the 5 presets
    cautions = [RISK_TOLERANCE_PRESETS[k]["caution_pct"] for k in VALID_RISK_TOLERANCES]
    rests = [RISK_TOLERANCE_PRESETS[k]["rest_pct"] for k in VALID_RISK_TOLERANCES]
    assert cautions == sorted(cautions) and len(set(cautions)) == 5
    assert rests == sorted(rests) and len(set(rests)) == 5


def test_monotonic_risk_for_load_and_biometrics():
    cfg = EngineConfig()
    base = evaluate_injury_risk(_healthy_metrics(), [_healthy_metrics()], cfg)
    assert base["severity"] == 0
    assert base["band"] == "LOW"
    assert 8.0 <= base["risk_pct"] <= 12.0

    # Frandsen spike monotonicity
    r110 = evaluate_injury_risk(_healthy_metrics(recent_spike_ratio=1.10), None, cfg)
    r130 = evaluate_injury_risk(_healthy_metrics(recent_spike_ratio=1.30), None, cfg)
    r200 = evaluate_injury_risk(_healthy_metrics(recent_spike_ratio=2.00), None, cfg)
    assert r110["risk_pct"] <= r130["risk_pct"] < r200["risk_pct"]
    assert r200["drivers"][0]["key"] == "single_session_spike"

    # Monotony, HI share, consecutive hard days
    mono_hi = evaluate_injury_risk(_healthy_metrics(foster_monotony_7d=3.0), None, cfg)
    assert mono_hi["risk_pct"] > base["risk_pct"]
    hi_share = evaluate_injury_risk(_healthy_metrics(high_intensity_share_7d=0.45), None, cfg)
    assert hi_share["risk_pct"] > base["risk_pct"]
    consec = evaluate_injury_risk(_healthy_metrics(consecutive_hard_days=4), None, cfg)
    assert consec["risk_pct"] > base["risk_pct"]

    # Biometric stress monotonicity
    low_hrv = evaluate_injury_risk(_healthy_metrics(hrv_z=-1.2), None, cfg)
    high_cv = evaluate_injury_risk(_healthy_metrics(hrv_z=-0.2, hrv_cv=9.5), None, cfg)
    high_rhr = evaluate_injury_risk(_healthy_metrics(rhr_z=1.6), None, cfg)
    low_sleep = evaluate_injury_risk(_healthy_metrics(sleep_hours=5.0), None, cfg)
    pahr = evaluate_injury_risk(_healthy_metrics(pa_hr_valid_pct=8.5), None, cfg)
    for stressed in (low_hrv, high_cv, high_rhr, low_sleep, pahr):
        assert stressed["risk_pct"] > base["risk_pct"]

    # Heavy strength applies to quality sessions, not easy runs
    str_q = evaluate_injury_risk(_healthy_metrics(heavy_strength_yesterday=True), None, cfg, planned_type="THRESHOLD")
    str_e = evaluate_injury_risk(_healthy_metrics(heavy_strength_yesterday=True), None, cfg, planned_type="EASY_AEROBIC")
    assert str_q["risk_pct"] > str_e["risk_pct"]
    assert str_e["risk_pct"] == base["risk_pct"]


def test_systemic_acwr_never_triggers_red_alone():
    cfg = EngineConfig(risk_tolerance="VERY_LOW")
    res = evaluate_injury_risk(_healthy_metrics(sys_acwr=2.2), None, cfg)
    assert res["severity"] < 2


def test_hard_safety_overrides_ignore_very_high_tolerance():
    cfg = EngineConfig(risk_tolerance="VERY_HIGH")
    for override in (
        {"state_tag": "INJURY"},
        {"state_tag": "ILLNESS"},
        {"hrv_z": -1.8},
        {"sleep_hours": 4.2},
        {"post_race_recovery_active": True, "post_race_volume_cap_pct": 0.0, "post_race_day": 1, "post_race_total_days": 7},
    ):
        res = evaluate_injury_risk(_healthy_metrics(**override), None, cfg)
        assert res["hard_override"] is True
        assert res["severity"] == 2
        assert res["band"] == "HIGH"


def test_limited_biometrics_cold_start():
    cfg = EngineConfig()
    cold = {"date": "2026-11-10", "state_tag": "NORMAL", "hrv_rmssd": None, "sleep_hours": None}
    res = evaluate_injury_risk(cold, [cold], cfg)
    assert res["limited_biometrics"] is True
    assert res["severity"] == 0
    assert 0.0 < res["risk_pct"] < 100.0


def test_compute_daily_metrics_populates_continuous_risk_fields():
    cfg = EngineConfig()
    start = date(2026, 9, 1)
    acts = []
    wellness = []
    for i in range(40):
        d = start + timedelta(days=i)
        wellness.append(WellnessDay(day=d, hrv_rmssd=58.0, rhr=50.0, sleep_hours=7.8, soreness=1))
        if i < 38:
            is_hard = (i % 3 == 0)
            acts.append(
                ActivityIn(
                    activity_id=f"r_{i}",
                    activity_date=d,
                    sport_type="Run",
                    name="Tempo" if is_hard else "Easy",
                    duration_min=50.0 if is_hard else 45.0,
                    distance_km=10.0 if is_hard else 8.0,
                    avg_hr=162.0 if is_hard else 142.0,
                    raw_tss=70.0 if is_hard else 45.0,
                    is_interval_or_race=is_hard,
                    time_in_zones_min={"Z2": 25.0, "Z4": 25.0} if is_hard else {"Z2": 45.0},
                )
            )
        elif i == 38:
            # Big single-session spike (18 km vs 10 km prior 30d max = 1.8x)
            acts.append(
                ActivityIn(
                    activity_id=f"r_{i}",
                    activity_date=d,
                    sport_type="Run",
                    name="Sudden Long Run",
                    duration_min=110.0,
                    distance_km=18.0,
                    avg_hr=155.0,
                    raw_tss=130.0,
                    time_in_zones_min={"Z2": 90.0, "Z3": 20.0},
                )
            )

    sanitized = [sanitize_activity(a, cfg) for a in acts]
    rows = compute_daily_metrics(wellness, sanitized, cfg)
    required_keys = {
        "single_session_spike_ratio",
        "recent_spike_ratio",
        "foster_monotony_7d",
        "foster_strain_7d",
        "high_intensity_km_7d",
        "high_intensity_share_7d",
        "consecutive_hard_days",
        "vol_ramp_2w_ratio",
        "subjective_distress_score",
        "injury_risk_pct",
        "injury_risk_band",
    }
    assert required_keys.issubset(set(rows[-1].keys()))

    spike_day = rows[38]
    next_day = rows[39]
    assert abs(spike_day["single_session_spike_ratio"] - 1.8) < 0.02
    assert abs(next_day["recent_spike_ratio"] - 1.8) < 0.02
    assert spike_day["foster_monotony_7d"] > 0.0
    assert spike_day["foster_strain_7d"] > 0.0
    assert spike_day["high_intensity_km_7d"] > 0.0
    assert 0.0 < spike_day["high_intensity_share_7d"] <= 1.0
    spike_eval = evaluate_injury_risk(spike_day, rows[36:39], cfg)
    assert spike_eval["drivers"][0]["key"] == "single_session_spike"
    assert spike_eval["drivers"][0]["delta_pct"] > 5.0


def test_s5_acwr_decoupled_uncoupled_hrv_cold_start_and_feel_scale():
    cfg = EngineConfig()
    # 1. Coupled ACWRs no longer contribute to risk score; is_calibrated is False
    base = evaluate_injury_risk(_healthy_metrics(), None, cfg)
    high_acwr = evaluate_injury_risk(_healthy_metrics(sys_acwr=2.2, mech_acwr=2.4), None, cfg)
    assert base["is_calibrated"] is False
    assert high_acwr["is_calibrated"] is False
    assert high_acwr["risk_pct"] == base["risk_pct"]
    assert not any(d["key"] in ("sys_acwr_excess", "mech_acwr_excess") for d in high_acwr["drivers"])

    # 2. 53 healthy days + 7 days at -1.5 SD HRV triggers hrv_z <= -1.5 (no acute-window attenuation)
    import math
    start = date(2026, 1, 1)
    # Alternate +0.10 / -0.10 in ln(RMSSD) -> mean=4.0, daily SD ~0.101
    hi_ln, lo_ln = 4.10, 3.90
    healthy_vals = [math.exp(hi_ln if i % 2 == 0 else lo_ln) for i in range(53)]
    import statistics
    b_mean = statistics.mean(math.log(v) for v in healthy_vals)
    b_sd = max(statistics.stdev(math.log(v) for v in healthy_vals), 0.05)
    depressed_val = math.exp(b_mean - 1.5 * b_sd)
    well = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=v, rhr=50.0) for i, v in enumerate(healthy_vals)]
    well += [WellnessDay(day=start + timedelta(days=53 + i), hrv_rmssd=depressed_val, rhr=50.0) for i in range(7)]
    m_hrv = compute_daily_metrics(well, [], cfg)
    assert m_hrv[-1]["hrv_status"] == "OK"
    assert m_hrv[-1]["hrv_baseline_n"] == 53
    assert m_hrv[-1]["hrv_z"] <= -1.5

    # 3. Day 0 10k run yields mech_acwr <= 1.0; Day 2 3x50 TSS does not trigger 62.3% REST
    start2 = date(2026, 5, 1)
    w2 = [WellnessDay(day=start2 + timedelta(days=i), sleep_hours=7.5) for i in range(3)]
    a2 = [
        sanitize_activity(ActivityIn(
            activity_id=f"d{i}", activity_date=start2 + timedelta(days=i),
            sport_type="Run", name="Easy 10k", duration_min=55.0, distance_km=10.0, raw_tss=50.0,
        ), cfg)
        for i in range(3)
    ]
    m2 = compute_daily_metrics(w2, a2, cfg)
    assert m2[0]["mech_acwr"] <= 1.0
    assert m2[2]["foster_monotony_7d"] == 0.0
    assert m2[2]["injury_risk_pct"] < 30.0
    assert m2[2]["injury_risk_band"] != "HIGH"

    # 4. feel=5 maps to subjective_distress == 1.0
    w_feel5 = [WellnessDay(day=start2, feel=5)]
    m_feel5 = compute_daily_metrics(w_feel5, [], cfg)
    assert m_feel5[0]["subjective_distress_score"] == 1.0

    # 5. 2h easy Ride without load does NOT produce 312.5 TSS
    ride_no_load = sanitize_activity(ActivityIn(
        activity_id="ride_nl", activity_date=start2, sport_type="Ride", name="Easy Ride",
        duration_min=120.0, distance_km=60.0, avg_pace_sec_km=120.0, rpe=3.0,
    ), cfg)
    assert ride_no_load.sanitized_tss < 120.0
    assert ride_no_load.mechanical_load == 0.0

    # 6. T3-27: 4 km -> 8 km comeback spike is caught (blind 10 km floor removed)
    w_cb = [WellnessDay(day=start2 + timedelta(days=i)) for i in range(10)]
    a_cb = [
        sanitize_activity(ActivityIn(
            activity_id="cb0", activity_date=start2, sport_type="Run", duration_min=25.0, distance_km=4.0, raw_tss=20.0
        ), cfg),
        sanitize_activity(ActivityIn(
            activity_id="cb1", activity_date=start2 + timedelta(days=5), sport_type="Run", duration_min=50.0, distance_km=8.0, raw_tss=40.0
        ), cfg),
    ]
    m_cb = compute_daily_metrics(w_cb, a_cb, cfg)
    assert m_cb[5]["long_run_spike_exceeded"] is True
    assert abs(m_cb[5]["single_session_spike_ratio"] - 2.0) < 0.01
