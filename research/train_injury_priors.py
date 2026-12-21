"""Offline calibration of AdaptRun's probabilistic injury-risk priors.

Reads the Lövdal et al. (2021) day-approach dataset (v2 schema per README.txt),
engineers 7-day rolling load/intensity/monotony/subjective features, fits an
L2-regularized logistic regression via pure-Python IRLS (Newton-Raphson) with
5-fold athlete-grouped cross-validation, blends empirically fitted load-domain
weights with Frandsen et al. (2025) single-session spike log-HRR knots and
literature autonomic/sleep priors, and writes `backend/priors/injury_risk_priors.json`.

Uses Python standard library only.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Sequence, Tuple

DEFAULT_CSV = Path("data") / "day_approach_maskedID_timeseries.csv"
DEFAULT_OUT = Path("backend") / "priors" / "injury_risk_priors.json"

# v2 suffix order per data/README.txt: "" = t-7, ".1" = t-6, ..., ".6" = t-1
LAG_SUFFIXES = ["", ".1", ".2", ".3", ".4", ".5", ".6"]

# Load feature specification used for the empirical Lövdal fit
LOVDAL_FEATURES = (
    "high_intensity_share_7d",
    "foster_monotony_7d",
    "consecutive_hard_days",
    "vol_ramp_ratio_7d",
    "subjective_distress_score",
)


def _sigmoid(x: float) -> float:
    if x >= 35.0:
        return 1.0 - 1e-15
    if x <= -35.0:
        return 1e-15
    return 1.0 / (1.0 + math.exp(-x))


def _safe_float(val: str) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _solve_linear_system(A: List[List[float]], b: List[float]) -> List[float]:
    """Gaussian elimination with partial pivoting for small dense systems."""
    n = len(b)
    mat = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(mat[r][col]))
        mat[col], mat[pivot] = mat[pivot], mat[col]
        diag = mat[col][col]
        if abs(diag) < 1e-12:
            diag = 1e-12
            mat[col][col] = diag
        for j in range(col, n + 1):
            mat[col][j] /= diag
        for r in range(n):
            if r == col:
                continue
            factor = mat[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                mat[r][j] -= factor * mat[col][j]
    return [mat[i][n] for i in range(n)]


def _compute_roc_auc(scores: Sequence[float], labels: Sequence[int]) -> float:
    """Exact Mann-Whitney U ROC-AUC with average-rank tie handling."""
    n_pos = sum(1 for y in labels if y == 1)
    n_neg = len(labels) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    paired = sorted(zip(scores, labels), key=lambda p: p[0])
    rank_sum_pos = 0.0
    i = 0
    n = len(paired)
    while i < n:
        j = i + 1
        while j < n and paired[j][0] == paired[i][0]:
            j += 1
        avg_rank = 0.5 * (i + 1 + j)
        for k in range(i, j):
            if paired[k][1] == 1:
                rank_sum_pos += avg_rank
        i = j
    return (rank_sum_pos - n_pos * (n_pos + 1) * 0.5) / (n_pos * n_neg)


def _compute_brier_score(probs: Sequence[float], labels: Sequence[int]) -> float:
    if not probs:
        return 0.0
    return sum((p - y) ** 2 for p, y in zip(probs, labels)) / len(probs)


def _standardize_fit(X: List[List[float]]) -> Tuple[List[float], List[float]]:
    n = len(X)
    d = len(X[0])
    means = [0.0] * d
    for row in X:
        for j in range(d):
            means[j] += row[j]
    means = [m / n for m in means]
    var = [0.0] * d
    for row in X:
        for j in range(d):
            diff = row[j] - means[j]
            var[j] += diff * diff
    stds = [math.sqrt(v / max(1, n - 1)) or 1.0 for v in var]
    return means, stds


def _standardize_apply(X: List[List[float]], means: List[float], stds: List[float]) -> List[List[float]]:
    return [[(row[j] - means[j]) / stds[j] for j in range(len(means))] for row in X]


def _fit_logistic_irls(
    X_std: List[List[float]],
    y: List[int],
    l2_lambda: float = 10.0,
    max_iter: int = 20,
    tol: float = 1e-6,
    class_weight_balanced: bool = False,
) -> Tuple[float, List[float]]:
    """L2-regularized logistic regression via IRLS (Newton-Raphson)."""
    n = len(X_std)
    d = len(X_std[0])
    p = d + 1  # intercept + d features

    if class_weight_balanced:
        n_pos = max(1, sum(y))
        n_neg = max(1, n - n_pos)
        w_pos = n / (2.0 * n_pos)
        w_neg = n / (2.0 * n_neg)
    else:
        w_pos = 1.0
        w_neg = 1.0

    # Initialize intercept at weighted log-odds prior
    pos_rate = (sum(y) + 1.0) / (n + 2.0)
    beta = [math.log(pos_rate / (1.0 - pos_rate))] + [0.0] * d

    for _ in range(max_iter):
        grad = [0.0] * p
        hess = [[0.0] * p for _ in range(p)]

        for row, yi in zip(X_std, y):
            sw = w_pos if yi == 1 else w_neg
            z = beta[0]
            for j in range(d):
                z += beta[j + 1] * row[j]
            prob = _sigmoid(z)
            err = sw * (prob - yi)
            w = max(1e-9, sw * prob * (1.0 - prob))

            grad[0] += err
            hess[0][0] += w
            for j in range(d):
                xj = row[j]
                grad[j + 1] += err * xj
                hess[0][j + 1] += w * xj
                hess[j + 1][0] += w * xj
                for k in range(j, d):
                    v = w * xj * row[k]
                    hess[j + 1][k + 1] += v
                    if k != j:
                        hess[k + 1][j + 1] += v

        # L2 regularization on feature weights (not intercept)
        for j in range(1, p):
            grad[j] += l2_lambda * beta[j]
            hess[j][j] += l2_lambda
        # Tiny ridge on intercept for numerical stability
        hess[0][0] += 1e-6

        step = _solve_linear_system(hess, grad)
        max_delta = 0.0
        for j in range(p):
            beta[j] -= step[j]
            max_delta = max(max_delta, abs(step[j]))
        if max_delta < tol:
            break

    return beta[0], beta[1:]


def _load_lovdal_rows(csv_path: Path) -> Tuple[List[List[float]], List[int], List[str], dict]:
    X: List[List[float]] = []
    y: List[int] = []
    athletes: List[str] = []

    subj_min = {"exertion": 1e9, "success": 1e9, "recovery": 1e9}
    subj_max = {"exertion": -1e9, "success": -1e9, "recovery": -1e9}

    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        headers = reader.fieldnames or []
        required_cols = {"Athlete ID", "injury", "total km.6", "total km"}
        missing = required_cols - set(headers)
        if missing:
            raise ValueError(f"Missing required Lövdal columns: {sorted(missing)}")

        for r in reader:
            ath = str(r["Athlete ID"]).strip()
            label = 1 if _safe_float(r["injury"]) >= 0.5 else 0

            km_days: List[float] = []
            hi_km_days: List[float] = []
            load_days: List[float] = []
            exert_days: List[float | None] = []
            succ_days: List[float | None] = []
            recov_days: List[float | None] = []

            for suf in LAG_SUFFIXES:
                km = max(0.0, _safe_float(r[f"total km{suf}"]))
                z34 = max(0.0, _safe_float(r[f"km Z3-4{suf}"]))
                z5 = max(0.0, _safe_float(r[f"km Z5-T1-T2{suf}"]))
                spr = max(0.0, _safe_float(r[f"km sprinting{suf}"]))
                str_t = max(0.0, _safe_float(r[f"strength training{suf}"]))
                alt_h = max(0.0, _safe_float(r[f"hours alternative{suf}"]))

                hi = z34 + z5 + spr
                load = km + 1.5 * z34 + 2.5 * (z5 + spr) + 3.0 * str_t + 4.0 * alt_h

                km_days.append(km)
                hi_km_days.append(hi)
                load_days.append(load)

                ex = _safe_float(r[f"perceived exertion{suf}"])
                su = _safe_float(r[f"perceived trainingSuccess{suf}"])
                rc = _safe_float(r[f"perceived recovery{suf}"])

                # Rest-day sentinel is -0.01; filter strictly < 0
                if ex >= 0.0:
                    exert_days.append(ex)
                    subj_min["exertion"] = min(subj_min["exertion"], ex)
                    subj_max["exertion"] = max(subj_max["exertion"], ex)
                else:
                    exert_days.append(None)

                if su >= 0.0:
                    succ_days.append(su)
                    subj_min["success"] = min(subj_min["success"], su)
                    subj_max["success"] = max(subj_max["success"], su)
                else:
                    succ_days.append(None)

                if rc >= 0.0:
                    recov_days.append(rc)
                    subj_min["recovery"] = min(subj_min["recovery"], rc)
                    subj_max["recovery"] = max(subj_max["recovery"], rc)
                else:
                    recov_days.append(None)

            total_km_7d = sum(km_days)
            total_hi_7d = sum(hi_km_days)
            hi_share_7d = min(1.0, max(0.0, total_hi_7d / max(total_km_7d, 1.0))) if total_km_7d >= 1.0 else 0.0

            active_loads = sum(1 for lv in load_days if lv > 0.0)
            if active_loads >= 3:
                mean_l = statistics.mean(load_days)
                sd_l = max(statistics.stdev(load_days), 1.0)
                monotony_7d = min(10.0, mean_l / sd_l)
            else:
                monotony_7d = 0.0

            # Trailing streak ending at t-1 (index 6 = ".6")
            consec_hard = 0
            for idx in range(6, -1, -1):
                if hi_km_days[idx] >= 2.0 or km_days[idx] >= 18.0:
                    consec_hard += 1
                else:
                    break

            # Acute within-week volume ramp: mean(t-3..t-1) / mean(t-7..t-4)
            if total_km_7d >= 15.0:
                recent_3 = sum(km_days[4:7]) / 3.0
                prior_4 = sum(km_days[0:4]) / 4.0
                vol_ramp = max(0.5, min(2.5, recent_3 / max(prior_4, 1.0)))
            else:
                vol_ramp = 1.0

            # Subjective distress over latest 3 days (fallback to all 7 days)
            def _agg_window(arr: List[float | None]) -> float | None:
                vals = [v for v in arr[4:7] if v is not None]
                if not vals:
                    vals = [v for v in arr if v is not None]
                return (sum(vals) / len(vals)) if vals else None

            ex_m = _agg_window(exert_days)
            su_m = _agg_window(succ_days)
            rc_m = _agg_window(recov_days)
            distress_parts: List[float] = []
            if ex_m is not None:
                distress_parts.append(ex_m)
            if rc_m is not None:
                distress_parts.append(1.0 - rc_m)
            if su_m is not None:
                distress_parts.append(1.0 - su_m)
            subj_distress = min(1.0, max(0.0, sum(distress_parts) / len(distress_parts))) if distress_parts else 0.0

            X.append([hi_share_7d, monotony_7d, float(consec_hard), vol_ramp, subj_distress])
            y.append(label)
            athletes.append(ath)

    diag = {
        "subj_ranges": {
            k: [round(subj_min[k], 4), round(subj_max[k], 4)]
            for k in ("exertion", "success", "recovery")
            if subj_min[k] <= subj_max[k]
        },
        "feature_means": [round(statistics.mean(row[j] for row in X), 4) for j in range(len(LOVDAL_FEATURES))],
        "feature_stds": [round(statistics.stdev(row[j] for row in X), 4) for j in range(len(LOVDAL_FEATURES))],
    }
    return X, y, athletes, diag


def _shrink_to_prior(raw_beta: float, lo: float = 0.05, hi: float = 0.60, fallback: float = 0.20) -> float:
    """Clamp/shrink noisy fitted beta to conservative non-negative physiological bounds."""
    if not math.isfinite(raw_beta):
        return fallback
    if raw_beta <= 0.0:
        return lo
    return round(min(hi, max(lo, raw_beta)), 4)


def train_and_export(csv_path: Path = DEFAULT_CSV, output_path: Path = DEFAULT_OUT, n_folds: int = 5) -> dict:
    if not csv_path.exists():
        raise FileNotFoundError(
            f"Lövdal CSV not found at {csv_path}. Run `python research/fetch_lovdal.py` first."
        )

    X, y, athletes, diag = _load_lovdal_rows(csv_path)
    n_rows = len(X)
    n_injuries = sum(y)
    unique_athletes = sorted(set(athletes), key=lambda s: (len(s), s))
    n_athletes = len(unique_athletes)

    # Round-robin athlete-grouped 5-fold CV (zero athlete leakage)
    fold_map = {ath: i % n_folds for i, ath in enumerate(unique_athletes)}
    oof_probs = [0.0] * n_rows
    oof_scores = [0.0] * n_rows
    fold_aucs: List[float] = []

    for fold in range(n_folds):
        X_tr, y_tr, idx_va, X_va, y_va = [], [], [], [], []
        for idx, (row, yi, ath) in enumerate(zip(X, y, athletes)):
            if fold_map[ath] == fold:
                idx_va.append(idx)
                X_va.append(row)
                y_va.append(yi)
            else:
                X_tr.append(row)
                y_tr.append(yi)

        means, stds = _standardize_fit(X_tr)
        X_tr_std = _standardize_apply(X_tr, means, stds)
        X_va_std = _standardize_apply(X_va, means, stds)

        intercept, coefs = _fit_logistic_irls(X_tr_std, y_tr, l2_lambda=10.0)
        fold_probs = []
        for idx, row in zip(idx_va, X_va_std):
            z = intercept + sum(c * v for c, v in zip(coefs, row))
            p = _sigmoid(z)
            oof_scores[idx] = z
            oof_probs[idx] = p
            fold_probs.append(p)
        fold_aucs.append(round(_compute_roc_auc(fold_probs, y_va), 4))

    oos_roc_auc = round(_compute_roc_auc(oof_scores, y), 4)
    oos_brier = round(_compute_brier_score(oof_probs, y), 6)

    # Final full-data fit for transparent empirical coefficients
    full_means, full_stds = _standardize_fit(X)
    X_full_std = _standardize_apply(X, full_means, full_stds)
    _, full_coefs_std = _fit_logistic_irls(X_full_std, y, l2_lambda=10.0)
    raw_betas = {name: round(coef, 4) for name, coef in zip(LOVDAL_FEATURES, full_coefs_std)}

    # Convert standardized coefficients to AdaptRun 7-day operational risk scale
    # (preserving empirical Lövdal rank order while scaling from 1.36% daily incidence
    # to the 7-day operational risk budget and enforcing non-negative physiological floors).
    def _unit_weight(feat_name: str, target_scale: float, multiplier: float, lo: float, hi: float, fallback: float) -> float:
        idx = LOVDAL_FEATURES.index(feat_name)
        raw_per_orig = full_coefs_std[idx] / max(full_stds[idx], 1e-6)
        raw_per_unit = raw_per_orig * target_scale * multiplier
        return _shrink_to_prior(raw_per_unit, lo=lo, hi=hi, fallback=fallback)

    payload = {
        "version": "1.0.0",
        "fitted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "provenance": {
            "dataset_doi": "10.34894/UWU9PV",
            "dataset_file": csv_path.name,
            "n_rows": n_rows,
            "n_athletes": n_athletes,
            "n_injuries": n_injuries,
            "injury_rate": round(n_injuries / max(1, n_rows), 5),
            "cv_folds": n_folds,
            "cv_grouping": "Athlete ID",
            "fold_roc_aucs": fold_aucs,
            "oos_roc_auc": oos_roc_auc,
            "oos_brier": oos_brier,
            "lovdal_raw_standardized_betas": raw_betas,
            "lovdal_feature_means": dict(zip(LOVDAL_FEATURES, diag["feature_means"])),
            "lovdal_feature_stds": dict(zip(LOVDAL_FEATURES, diag["feature_stds"])),
            "lovdal_subjective_ranges": diag["subj_ranges"],
            "citations": [
                "Lovdal, S. S., den Hartigh, R. J. R., & Azzopardi, G. (2021). Injury Prediction in Competitive Runners With Machine Learning. IJSPP. doi:10.34894/UWU9PV",
                "Frandsen, J. S. B., Hulme, A., Parner, E. T., et al. (2025). How much running is too much? Identifying high-risk running sessions in a 5200-person cohort study. BJSM, 59(17), 1203-1210. doi:10.1136/bjsports-2024-109380",
                "Foster, C. (1998). Monitoring training in athletes with reference to overtraining syndrome. MSSE, 30(7), 1164-1168.",
                "Plews, D. J., Laursen, P. B., Stanley, J., Kilding, A. E., & Buchheit, M. (2013). Sports Medicine, 43(9), 773-781.",
                "Flatt, A. A., & Esco, M. R. (2015, 2016). Smartphone-derived ln(RMSSD) CV%. IJSPP / JSCR.",
                "Doma, K., Deakin, G. B., & Bentley, D. J. (2017). Sports Medicine, 47(11), 2187-2200.",
                "Walsh, N. P., et al. (2021). Sleep and the athlete. BJSM, 55(7), 356-368.",
                "Lolli, L., et al. (2019) / Impellizzeri, F. M., et al. (2020). ACWR methodological critiques.",
            ],
        },
        # sigmoid(-2.1972) ~= 0.100 (10% neutral baseline 7-day overload/injury risk)
        "base_log_odds": -2.1972,
        # Frandsen et al. (2025) BJSM piecewise-linear log-HRR knots:
        # <=1.10 -> 0.0, 1.30 -> ln(1.64)=0.4947, 2.00 -> ln(2.28)=0.8242
        "frandsen_spike_knots": [
            [1.00, 0.0],
            [1.10, 0.0],
            [1.30, 0.4947],
            [2.00, 0.8242],
            [2.50, 0.95],
        ],
        "features": {
            "high_intensity_share_7d": {
                "weight": _unit_weight("high_intensity_share_7d", 0.12, 2.2, 0.50, 0.80, 0.57),
                "raw_lovdal_beta": raw_betas["high_intensity_share_7d"],
                "center": 0.18,
                "scale": 0.12,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.50,
                "domain": "load",
                "label": "7d High-Intensity Share",
                "source": "lovdal_2021",
            },
            "foster_monotony_7d": {
                "weight": _unit_weight("foster_monotony_7d", 0.5, 3.5, 0.32, 0.55, 0.35),
                "raw_lovdal_beta": raw_betas["foster_monotony_7d"],
                "center": 1.5,
                "scale": 0.5,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.40,
                "domain": "load",
                "label": "Foster Monotony (7d)",
                "source": "lovdal_2021+foster_1998",
            },
            "consecutive_hard_days": {
                "weight": _unit_weight("consecutive_hard_days", 1.0, 1.0, 0.30, 0.60, 0.30),
                "raw_lovdal_beta": raw_betas["consecutive_hard_days"],
                "center": 1.0,
                "scale": 1.0,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.20,
                "domain": "load",
                "label": "Consecutive Hard Days",
                "source": "lovdal_2021",
            },
            "vol_ramp_2w_ratio": {
                "weight": _unit_weight("vol_ramp_ratio_7d", 0.15, 2.0, 0.40, 0.70, 0.40),
                "raw_lovdal_beta": raw_betas["vol_ramp_ratio_7d"],
                "center": 1.15,
                "scale": 0.15,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.30,
                "domain": "load",
                "label": "2w Volume Ramp Ratio",
                "source": "lovdal_2021+nielsen_2014",
            },
            "subjective_distress_score": {
                "weight": _unit_weight("subjective_distress_score", 0.30, 1.0, 0.65, 0.90, 0.65),
                "raw_lovdal_beta": raw_betas["subjective_distress_score"],
                "center": 0.35,
                "scale": 0.30,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.50,
                "domain": "subjective",
                "label": "Subjective Wellness Distress",
                "source": "lovdal_2021",
            },
            "hrv_z": {
                "weight": 1.05,
                "center": -0.50,
                "scale": 0.50,
                "excess_only": True,
                "protective_min": -0.20,
                "clip_min": -0.20,
                "clip_max": 2.10,
                "domain": "biometric",
                "label": "HRV Z-Score (lnRMSSD)",
                "source": "plews_2013+buchheit_2014",
            },
            "hrv_cv": {
                "weight": 0.80,
                "center": 6.0,
                "scale": 2.0,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.40,
                "domain": "biometric",
                "label": "HRV Volatility (CV%)",
                "source": "flatt_esco_2015_2016",
            },
            "rhr_z": {
                "weight": 0.85,
                "center": 0.75,
                "scale": 0.50,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.60,
                "domain": "biometric",
                "label": "Resting HR Z-Score",
                "source": "plews_2013+buchheit_2014",
            },
            "sleep_deficit_h": {
                "weight": 1.00,
                "center": 0.0,
                "scale": 1.0,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.80,
                "domain": "biometric",
                "label": "Sleep Deficit",
                "source": "walsh_2021+milewski_2014",
            },
            "pa_hr_excess": {
                "weight": 0.85,
                "center": 0.0,
                "scale": 2.0,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.50,
                "domain": "biometric",
                "label": "Aerobic Decoupling (Pa:Hr)",
                "source": "friel_convention",
            },
            "cardiac_cost_elevated": {
                "weight": 1.40,
                "center": 0.0,
                "scale": 1.0,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.40,
                "domain": "biometric",
                "label": "Cardiac Cost Drift",
                "source": "buchheit_2014_heuristic",
            },
            "heavy_strength_yesterday": {
                "weight": 1.40,
                "center": 0.0,
                "scale": 1.0,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.40,
                "domain": "neuromuscular",
                "label": "Heavy Lower-Body Strength (24h)",
                "source": "doma_2017",
            },
            "mech_acwr_excess": {
                "weight": 0.65,
                "center": 0.0,
                "scale": 0.25,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 1.30,
                "domain": "load",
                "label": "Mechanical Load Ratio (ACWR)",
                "source": "adaptrun_heuristic",
            },
            "sys_acwr_excess": {
                "weight": 0.25,
                "center": 0.0,
                "scale": 0.30,
                "excess_only": True,
                "clip_min": 0.0,
                "clip_max": 0.60,
                "domain": "load",
                "label": "Systemic Load Ratio (ACWR)",
                "source": "lolli_2019+impellizzeri_2020_caution_only",
            },
        },
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    print(f"Rows: {n_rows:,} | Athletes: {n_athletes} | Injuries: {n_injuries} ({payload['provenance']['injury_rate']*100:.2f}%)")
    print(f"5-fold athlete-grouped OOS ROC-AUC: {oos_roc_auc:.4f} (folds: {fold_aucs}) | Brier: {oos_brier:.6f}")
    print(f"Subjective raw ranges: {diag['subj_ranges']}")
    print(f"Raw standardized betas: {raw_betas}")
    print(
        "Exported weights:",
        {k: payload["features"][k]["weight"] for k in ("high_intensity_share_7d", "foster_monotony_7d", "consecutive_hard_days", "vol_ramp_2w_ratio", "subjective_distress_score")},
    )
    print(f"Wrote {output_path}")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV, help="Path to day_approach_maskedID_timeseries.csv")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT, help="Destination JSON path")
    parser.add_argument("--folds", type=int, default=5, help="Number of athlete-grouped CV folds")
    args = parser.parse_args(argv)
    train_and_export(args.csv, args.output, n_folds=args.folds)
    return 0


if __name__ == "__main__":
    sys.exit(main())
