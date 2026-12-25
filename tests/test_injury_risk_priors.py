"""Validation tests for committed probabilistic injury-risk priors (no network / data/ required)."""

import json
import math
from pathlib import Path
import pytest

from backend.injury_risk import load_injury_risk_priors

PRIORS_PATH = Path(__file__).resolve().parent.parent / "backend" / "priors" / "injury_risk_priors.json"

REQUIRED_FEATURES = {
    "high_intensity_share_7d",
    "foster_monotony_7d",
    "consecutive_hard_days",
    "vol_ramp_2w_ratio",
    "chronic_capacity_ratio",
    "subjective_distress_score",
    "hrv_z",
    "hrv_cv",
    "rhr_z",
    "sleep_deficit_h",
    "pa_hr_excess",
    "cardiac_cost_elevated",
    "heavy_strength_yesterday",
}


def test_priors_json_schema_and_provenance():
    assert PRIORS_PATH.exists(), f"Missing committed priors artifact: {PRIORS_PATH}"
    data = json.loads(PRIORS_PATH.read_text(encoding="utf-8"))

    assert data["version"]
    assert data["fitted_at"]
    assert data["is_calibrated"] is False
    assert data["model_classification"] == "evidence_informed_heuristic"

    prov = data["provenance"]
    assert prov["is_calibrated"] is False
    assert prov["model_type"] == "evidence_informed_heuristic"
    assert "consecutive_hard_days" in prov["clamped_or_overridden_features"]
    assert "subjective_distress_score" in prov["clamped_or_overridden_features"]
    assert "vol_ramp_2w_ratio" in prov["clamped_or_overridden_features"]
    assert "vol_ramp_ratio_7d" in prov["clamped_or_overridden_features"]["vol_ramp_2w_ratio"]
    assert prov["dataset_doi"] == "10.34894/UWU9PV"
    assert prov["n_rows"] > 40000
    assert prov["n_athletes"] >= 70
    assert prov["n_injuries"] > 0
    assert prov["cv_folds"] == 5
    assert prov["cv_grouping"] == "Athlete ID"
    assert math.isfinite(prov["oos_roc_auc"])
    assert 0.5 < prov["oos_roc_auc"] < 1.0
    assert math.isfinite(prov["oos_brier"])
    assert 0.0 < prov["oos_brier"] < 0.25
    assert len(prov["citations"]) >= 3


def test_priors_baseline_and_frandsen_knots():
    data = json.loads(PRIORS_PATH.read_text(encoding="utf-8"))
    base = float(data["base_log_odds"])
    base_prob = 1.0 / (1.0 + math.exp(-base))
    assert 0.08 <= base_prob <= 0.12

    knots = data["frandsen_spike_knots"]
    assert len(knots) >= 3
    for i in range(1, len(knots)):
        assert knots[i][0] > knots[i - 1][0], "Frandsen ratios must be strictly increasing"
        assert knots[i][1] >= knots[i - 1][1], "Frandsen log-HRR must be monotonically non-decreasing"
    knot_map = {round(r, 2): v for r, v in knots}
    assert knot_map[1.10] == 0.0
    assert abs(knot_map[1.30] - math.log(1.64)) < 0.01
    assert abs(knot_map[2.00] - math.log(2.28)) < 0.01


def test_priors_features_finite_and_bounded():
    data = json.loads(PRIORS_PATH.read_text(encoding="utf-8"))
    feats = data["features"]
    assert REQUIRED_FEATURES.issubset(set(feats.keys()))
    for name, spec in feats.items():
        w = float(spec["weight"])
        assert math.isfinite(w) and w > 0.0, f"{name} weight must be positive & finite"
        assert math.isfinite(float(spec["center"]))
        assert math.isfinite(float(spec["scale"])) and float(spec["scale"]) > 0.0
        assert spec["domain"] in ("load", "subjective", "biometric", "neuromuscular")
        assert spec["label"]
        assert spec["source"]
    # Coupled ACWR excess features were removed from risk scoring (Split 4b)
    assert "mech_acwr_excess" not in feats
    assert "sys_acwr_excess" not in feats


def test_load_injury_risk_priors_requires_chronic_capacity_ratio(tmp_path):
    data = json.loads(PRIORS_PATH.read_text(encoding="utf-8"))
    data["features"].pop("chronic_capacity_ratio", None)
    bad_path = tmp_path / "missing_chronic_cap.json"
    bad_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="chronic_capacity_ratio"):
        load_injury_risk_priors(bad_path)
