"""Regression tests for v5.9.3 Base-phase quality detection & 48h spacing fix."""

import os
from datetime import date, timedelta

from backend.config import EngineConfig
from backend.intervals_client import parse_intervals_activity
from backend.models import ActivityIn, strip_phase_tag
from backend.physiology import estimate_lthr_and_zones
from backend.sanitizer import sanitize_activity
from backend.selector import (
    _is_high_intensity_activity,
    compute_athlete_state_vector,
    select_optimal_workout,
)


def _green_metrics(d: date) -> dict:
    return {
        "date": d.isoformat(),
        "state_tag": "NORMAL",
        "hrv_z": 0.2,
        "hrv_cv": 5.0,
        "rhr_z": 0.0,
        "sys_acwr": 1.0,
        "mech_acwr": 1.0,
        "ctl": 48.0,
        "ctl_ramp_7d": 1.0,
        "ctl_ramp_exceeded": False,
        "vol_ramp_exceeded": False,
        "heavy_strength_yesterday": False,
        "pa_hr_valid_pct": 1.8,
        "sleep_hours": 8.0,
    }


def test_v593_base_phase_quality_workouts_enforce_48h_spacing():
    """
    Exact screenshot scenario:
      2026-11-30: [AdaptRun] Hill Repeats 5x45s (Base) with Z4+Z5 < 8m and is_interval_or_race=False
      2026-12-01: [AdaptRun] Lactate Threshold 2x5m (Base) with Z4+Z5 < 8m and is_interval_or_race=False
    On 2026-12-02, days_since_high_intensity must be 1 (NOT 6+), days_since_hard_or_long == 1,
    and select_optimal_workout must enforce 48h spacing (Easy/Strides/Rest, NOT Hill Repeats).
    """
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    d_mon = date(2026, 11, 30)
    d_tue = date(2026, 12, 1)
    d_wed = date(2026, 12, 2)

    acts = [
        sanitize_activity(
            ActivityIn(
                activity_id="a_mon_hills",
                activity_date=d_mon,
                sport_type="Run",
                name="[AdaptRun] Hill Repeats 5x45s (Base)",
                duration_min=39.0,
                distance_km=5.4,
                avg_hr=154.0,
                is_interval_or_race=False,
                time_in_zones_min={"Z1": 6.0, "Z2": 26.0, "Z3": 4.0, "Z4": 2.5, "Z5": 0.5},
            ),
            cfg,
        ),
        sanitize_activity(
            ActivityIn(
                activity_id="a_tue_thr",
                activity_date=d_tue,
                sport_type="Run",
                name="[AdaptRun] Lactate Threshold 2x5m (Base)",
                duration_min=39.0,
                distance_km=6.1,
                avg_hr=157.0,
                is_interval_or_race=False,
                time_in_zones_min={"Z1": 5.0, "Z2": 24.0, "Z3": 4.0, "Z4": 5.5, "Z5": 0.5},
            ),
            cfg,
        ),
    ]

    metrics = [_green_metrics(d_mon - timedelta(days=1)), _green_metrics(d_mon), _green_metrics(d_tue), _green_metrics(d_wed)]
    sv = compute_athlete_state_vector(d_wed, metrics, acts, zones, cfg)
    rec = sv["stimulus_recency"]
    assert rec["days_since_high_intensity"] == 1
    assert rec["days_since_hard_or_long"] == 1
    assert rec["days_since_threshold"] == 1
    assert rec["days_since_hills"] == 2

    ad = select_optimal_workout(d_wed, sv, metrics[-1], metrics, zones, cfg, macrocycle_phase="Base")
    assert ad["adapted_type"] in ("EASY_AEROBIC", "EASY_STRIDES", "MEDIUM_LONG_RUN", "REST")
    assert ad["adapted_type"] != "HILL_REPS"


def test_v593_aerobic_tempo_climb_downhill_base_quality_and_negative_controls():
    cfg = EngineConfig()
    zones = estimate_lthr_and_zones([], [], cfg)
    d_yest = date(2026, 12, 1)
    d_today = date(2026, 12, 2)

    assert strip_phase_tag("[AdaptRun] Hill Repeats 5x45s (Base)") == "[AdaptRun] Hill Repeats 5x45s"
    assert strip_phase_tag("Aerobic Long Run (75m • Base)") == "Aerobic Long Run"

    quality_titles = [
        "[AdaptRun] Aerobic Tempo 15m Z3 (Base)",
        "[AdaptRun] Sustained Road Climbs 3x6m (Base)",
        "[AdaptRun] Downhill Eccentric Conditioning 4x4m (Base)",
    ]
    for idx, title in enumerate(quality_titles):
        parsed = parse_intervals_activity(
            {
                "id": f"icu_q_{idx}",
                "start_date_local": f"{d_yest.isoformat()}T07:00:00",
                "type": "Run",
                "name": title,
                "moving_time": 2400,
                "distance": 7500,
                "icu_hr_zone_times": [600, 1500, 300, 0, 0],
            }
        )
        assert parsed.is_interval_or_race is True, f"Expected quality flag for {title}"

        raw_no_flag = sanitize_activity(
            ActivityIn(
                activity_id=f"raw_q_{idx}",
                activity_date=d_yest,
                sport_type="Run",
                name=title,
                duration_min=40.0,
                distance_km=7.5,
                avg_hr=148.0,
                is_interval_or_race=False,
                time_in_zones_min={"Z1": 10.0, "Z2": 22.0, "Z3": 5.0, "Z4": 3.0, "Z5": 0.0},
            ),
            cfg,
        )
        sv = compute_athlete_state_vector(d_today, [_green_metrics(d_yest), _green_metrics(d_today)], [raw_no_flag], zones, cfg)
        assert sv["stimulus_recency"]["days_since_high_intensity"] == 1, f"Expected quality recency=1 for {title}"

    easy_titles = [
        "Easy Run on Track",
        "Easy Aerobic Run (Base)",
        "Easy Aerobic Jog",
        "Aerobic Long Run (75m • Base)",
        "Recovery Jog after 10k Race",
    ]
    for idx, title in enumerate(easy_titles):
        parsed_easy = parse_intervals_activity(
            {
                "id": f"icu_e_{idx}",
                "start_date_local": f"{d_yest.isoformat()}T07:00:00",
                "type": "Run",
                "name": title,
                "moving_time": 2400,
                "distance": 7500,
                "icu_hr_zone_times": [600, 1800, 0, 0, 0],
            }
        )
        assert parsed_easy.is_interval_or_race is False, f"Unexpected quality flag for {title}"

        sa_easy = sanitize_activity(
            ActivityIn(
                activity_id=f"raw_e_{idx}",
                activity_date=d_yest,
                sport_type="Run",
                name=title,
                duration_min=40.0,
                distance_km=7.5,
                avg_hr=138.0,
                is_interval_or_race=False,
                time_in_zones_min={"Z1": 10.0, "Z2": 30.0, "Z3": 0.0, "Z4": 0.0, "Z5": 0.0},
            ),
            cfg,
        )
        assert _is_high_intensity_activity(sa_easy, zones) is False, f"Unexpected high-intensity detection for {title}"


def test_v593_version_strings():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(base_dir, "frontend", "index.html"), encoding="utf-8").read()
    sw = open(os.path.join(base_dir, "frontend", "sw.js"), encoding="utf-8").read()
    assert "v5." in html
    assert "adaptrun-v5." in sw
