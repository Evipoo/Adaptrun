"""Tests for GoldenCheetah OpenData ETL and Emig–Peltonen (2020) scalar priors."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from backend.periodization import compute_emig_endurance_factor
from research.fetch_goldencheetah import (
    DEFAULT_DATA_DIR,
    load_running_activities,
    resolve_activities_csv,
)


def test_emig_scalars_and_legacy_busso_file_removed():
    assert not Path("backend/priors/busso_emig_priors.json").exists()
    assert not Path("backend/macrocycle_optimizer.py").exists()

    base = compute_emig_endurance_factor(weekly_km=15.0, ctl=45.0)
    assert 0.04 <= base["gamma_l"] <= 0.16
    assert math.isclose(base["emig_endurance_el"], math.exp(0.1 / base["gamma_l"]), abs_tol=0.01)

    fresh = compute_emig_endurance_factor(weekly_km=50.0, ctl=55.0, taper_tsb=15.0)
    fatigued = compute_emig_endurance_factor(weekly_km=50.0, ctl=55.0, taper_tsb=-12.0)
    assert fresh["emig_endurance_el"] > fatigued["emig_endurance_el"]


def test_fetch_goldencheetah_rejects_missing_dir(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_running_activities(tmp_path / "does_not_exist")


def test_fetch_goldencheetah_rejects_empty_dir(tmp_path: Path):
    empty = tmp_path / "empty_gc"
    empty.mkdir()
    with pytest.raises(FileNotFoundError):
        load_running_activities(empty)


def test_fetch_goldencheetah_filters_flat_csv(tmp_path: Path):
    csv_path = tmp_path / "activities.csv"
    lines = ["id,date,sport,workout_time,total_distance,average_speed,average_hr,elevation_gain,coggan_tss,coggan_if,"]
    # Non-run should be skipped
    lines.append('a1,"2020/01/01 08:00:00 UTC","Bike",3600,30.0,30.0,140,100,,')
    # Too short duration should be skipped
    lines.append('a1,"2020/01/02 08:00:00 UTC","Run",600,2.5,15.0,150,10,,')
    # Valid runs for a1 across >= 90 days (32 runs)
    for i in range(32):
        month = 1 + (i // 8)
        day = 1 + (i % 8) * 3
        lines.append(f'a1,"2020/{month:02d}/{day:02d} 08:00:00 UTC","Run",3000,10.0,12.0,152,50,,')
    # Athlete a2 with too few runs (5 runs)
    for i in range(5):
        lines.append(f'a2,"2020/01/{i+1:02d} 08:00:00 UTC","Run",3000,10.0,12.0,150,20,,')
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    qualifying, stats = load_running_activities(tmp_path)
    assert stats.source_format == "kaggle_csv"
    assert stats.qualifying_athletes == 1
    assert "a1" in qualifying and "a2" not in qualifying
    assert stats.qualifying_runs == 32


def test_fetch_goldencheetah_resolves_nested_dir_if_present():
    if DEFAULT_DATA_DIR.exists():
        resolved = resolve_activities_csv(DEFAULT_DATA_DIR)
        assert resolved is not None and resolved.is_file()
