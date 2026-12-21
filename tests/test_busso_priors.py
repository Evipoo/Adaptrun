"""Tests for GoldenCheetah OpenData ETL and calibrated Busso/Emig priors."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from research.fetch_goldencheetah import (
    DEFAULT_DATA_DIR,
    load_running_activities,
    resolve_activities_csv,
)

PRIORS_PATH = Path("backend/priors/busso_emig_priors.json")


def test_busso_emig_priors_schema_and_bounds():
    assert PRIORS_PATH.is_file(), f"Missing calibrated priors at {PRIORS_PATH}"
    data = json.loads(PRIORS_PATH.read_text(encoding="utf-8"))

    assert data["version"] == "1.0.0"
    assert isinstance(data["fitted_at"], str) and "T" in data["fitted_at"]

    prov = data["provenance"]
    assert "GoldenCheetah OpenData" in prov["dataset"]
    assert prov["n_qualifying_athletes"] >= 100
    assert prov["n_qualifying_runs"] >= 10000
    assert prov["n_busso_cv_athletes"] >= 25
    assert prov["cv_folds"] == 5
    assert len(prov["fold_busso_rmse"]) == 5
    assert len(prov["fold_banister_rmse"]) == 5
    assert math.isfinite(prov["oos_busso_rmse"]) and prov["oos_busso_rmse"] > 0.0
    assert math.isfinite(prov["oos_banister_rmse"]) and prov["oos_banister_rmse"] > 0.0

    busso = data["busso"]
    assert 28.0 <= busso["tau_1"] <= 60.0
    assert 5.0 <= busso["tau_2"] <= 18.0
    assert 1.0 <= busso["tau_3"] <= 10.0
    assert busso["tau_1"] > busso["tau_2"]
    assert busso["k_1"] > 0.0 and math.isfinite(busso["k_1"])
    assert busso["k_2_0"] > 0.0 and math.isfinite(busso["k_2_0"])
    assert busso["k_3"] > 0.0 and math.isfinite(busso["k_3"])
    assert 1.2 <= busso["k2_ratio_cap"] <= 2.5

    emig = data["emig_peltonen"]
    assert emig["n_athletes_fitted"] >= 30
    assert emig["gamma_l_min"] <= emig["gamma_l_median"] <= emig["gamma_l_max"]
    assert emig["gamma_l_p25"] <= emig["gamma_l_median"] <= emig["gamma_l_p75"]
    expected_el = math.exp(0.1 / emig["gamma_l_median"])
    assert abs(emig["el_median"] - expected_el) < 1e-2
    assert emig["volume_slope_per_10km"] < 0.0

    deload = data["deload"]
    assert deload["min_mult"] == pytest.approx(0.72)
    assert deload["max_mult"] == pytest.approx(0.84)
    offsets = deload["risk_tolerance_offsets"]
    assert (
        offsets["ultra_conservative"]
        < offsets["conservative"]
        < offsets["balanced"]
        < offsets["assertive"]
        < offsets["aggressive"]
    )

    taper = data["taper"]
    assert taper["fitness_retention_min"] == pytest.approx(0.95)
    assert taper["tsb_min"] == pytest.approx(10.0)
    assert taper["tsb_max"] == pytest.approx(25.0)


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
