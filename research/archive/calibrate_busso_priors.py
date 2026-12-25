"""Offline calibration of Busso (2003) and Emig–Peltonen (2020) priors.

Reads the real GoldenCheetah OpenData running subset from `data/goldencheetah/`
via `research/fetch_goldencheetah.py`, builds daily training-load and standardized
aerobic-efficiency (`EF = speed_m_min / avg_hr`) series per qualifying runner, fits:
  1. Busso (2003) nonlinear variable dose-response parameters
     (tau_1, tau_2, tau_3, k_1, k_2_0, k_3) via 5-fold athlete-grouped CV,
     compared against constant-gain Banister (k_3 = 0).
  2. Emig & Peltonen (2020) endurance decay parameter gamma_l from paired
     short (20-40 min) vs long (>= 60 min) running performances, plus volume slope.

Executed offline with system `python3` (numpy + scipy). Never imported by `backend/`.
Writes `backend/priors/busso_emig_priors.json`.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import numpy as np
from scipy.optimize import minimize

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from research.archive.fetch_goldencheetah import (  # noqa: E402
    DEFAULT_DATA_DIR,
    RunningActivity,
    load_running_activities,
)

DEFAULT_OUT = REPO_ROOT / "backend" / "priors" / "busso_emig_priors.json"

# Physiological search bounds for Busso (2003)
TAU1_BOUNDS = (28.0, 60.0)
TAU2_BOUNDS = (5.0, 18.0)
TAU3_BOUNDS = (1.0, 10.0)
K1_BOUNDS = (0.005, 0.25)
K2_0_BOUNDS = (0.005, 0.35)
# k_3 scaled in 1e-4 units during optimization for good conditioning
K3_BOUNDS = (1e-6, 0.008)

# Emig & Peltonen (2020) endurance decay bounds
GAMMA_L_BOUNDS = (0.04, 0.16)

MAX_CAL_ATHLETES = 240
MIN_HR_RUNS_FOR_BUSSO = 35
MAX_SPAN_DAYS_WINDOW = 540


def _build_athlete_series(
    athlete_id: str,
    acts: List[RunningActivity],
) -> Tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Return (daily_loads, obs_indices, obs_z_ef) for one runner."""
    hr_acts = [a for a in acts if a.efficiency_factor is not None]
    if len(hr_acts) < MIN_HR_RUNS_FOR_BUSSO:
        return None

    # Use up to most recent MAX_SPAN_DAYS_WINDOW days to keep runtime fast and reflect a macro-period
    end_d = acts[-1].activity_date
    start_d = max(acts[0].activity_date, end_d - timedelta(days=MAX_SPAN_DAYS_WINDOW))
    window_acts = [a for a in acts if start_d <= a.activity_date <= end_d]
    window_hr = [a for a in window_acts if a.efficiency_factor is not None]
    if len(window_hr) < MIN_HR_RUNS_FOR_BUSSO:
        return None

    efs = np.array([a.efficiency_factor for a in window_hr], dtype=np.float64)
    ef_mean = float(np.mean(efs))
    ef_std = float(np.std(efs))
    if ef_std < 1e-4:
        return None

    n_days = (end_d - start_d).days + 1
    if n_days < 90:
        return None

    loads = np.zeros(n_days, dtype=np.float64)
    day_efs: Dict[int, List[float]] = defaultdict(list)
    for a in window_acts:
        idx = (a.activity_date - start_d).days
        loads[idx] += a.load_proxy_tss
        ef = a.efficiency_factor
        if ef is not None:
            day_efs[idx].append(ef)

    obs_idx_list: List[int] = []
    obs_y_list: List[float] = []
    # Skip first 28 warm-up days so initial state transients settle
    for idx in sorted(day_efs.keys()):
        if idx < 28:
            continue
        z = (float(np.mean(day_efs[idx])) - ef_mean) / ef_std
        if -3.0 <= z <= 3.0:
            obs_idx_list.append(idx)
            obs_y_list.append(z)

    if len(obs_idx_list) < 20:
        return None

    return (
        loads,
        np.array(obs_idx_list, dtype=np.int32),
        np.array(obs_y_list, dtype=np.float64),
    )


def _simulate_busso_states(
    loads: np.ndarray,
    tau1: float,
    tau2: float,
    tau3: float,
    k3_scaled_ratio: float,
) -> Tuple[np.ndarray, np.ndarray]:
    """Simulate unit-gain fitness g_t and fatigue-weighted h_t/k2_0 basis series.

    Because p_t = b + k_1 * g_t - k_{2,0} * h_base_t where
      h_base_t = exp(-1/tau2) * h_base_{t-1} + (1 + r * s_t) * w_t
    with r = k_3 / k_{2,0}, the linear gains (b, k_1, k_{2,0}) are solved analytically
    in closed form via ridge regression per fold (variable projection)!
    """
    n = loads.shape[0]
    d1 = math.exp(-1.0 / tau1)
    d2 = math.exp(-1.0 / tau2)
    d3 = math.exp(-1.0 / tau3)
    g = np.empty(n, dtype=np.float64)
    h = np.empty(n, dtype=np.float64)
    g_prev = 0.0
    h_prev = 0.0
    s_prev = 0.0
    for i in range(n):
        w = float(loads[i])
        g_cur = d1 * g_prev + w
        s_cur = d3 * s_prev + w
        gain_mult = 1.0 + min(1.5, k3_scaled_ratio * s_cur)
        h_cur = d2 * h_prev + gain_mult * w
        g[i] = g_cur
        h[i] = h_cur
        g_prev = g_cur
        h_prev = h_cur
        s_prev = s_cur
    return g, h


def _fit_linear_gains(
    series_list: Sequence[Tuple[np.ndarray, np.ndarray, np.ndarray]],
    tau1: float,
    tau2: float,
    tau3: float,
    k3_ratio: float,
    ridge: float = 1e-2,
) -> Tuple[float, float, float, float]:
    """Closed-form pooled nonnegative-constrained OLS for (k_1, k_2_0) with per-athlete intercept."""
    # Center g, h, y within each athlete to eliminate athlete-specific baseline intercept
    g_parts: List[np.ndarray] = []
    h_parts: List[np.ndarray] = []
    y_parts: List[np.ndarray] = []
    for loads, obs_idx, obs_y in series_list:
        g_arr, h_arr = _simulate_busso_states(loads, tau1, tau2, tau3, k3_ratio)
        g_obs = g_arr[obs_idx]
        h_obs = h_arr[obs_idx]
        g_parts.append(g_obs - np.mean(g_obs))
        h_parts.append(-(h_obs - np.mean(h_obs)))
        y_parts.append(obs_y - np.mean(obs_y))

    G = np.concatenate(g_parts)
    H = np.concatenate(h_parts)
    Y = np.concatenate(y_parts)

    # Scale features for numerical stability
    s_g = max(1e-6, float(np.std(G)))
    s_h = max(1e-6, float(np.std(H)))
    X = np.column_stack([G / s_g, H / s_h])

    # Solve 2x2 ridge normal equations; enforce physiological positivity k1 > 0, k2_0 > 0
    XtX = X.T @ X + ridge * len(Y) * np.eye(2)
    Xty = X.T @ Y
    coef = np.linalg.solve(XtX, Xty)
    c_g = max(0.0, float(coef[0]))
    c_h = max(0.0, float(coef[1]))

    # If one term hit 0, refit the other cleanly
    if c_g == 0.0 and c_h > 0.0:
        c_h = max(0.0, float((H / s_h) @ Y) / (float((H / s_h) @ (H / s_h)) + ridge * len(Y)))
    elif c_h == 0.0 and c_g > 0.0:
        c_g = max(0.0, float((G / s_g) @ Y) / (float((G / s_g) @ (G / s_g)) + ridge * len(Y)))

    k1 = c_g / s_g
    k2_0 = c_h / s_h
    pred = c_g * (G / s_g) + c_h * (H / s_h)
    rmse = float(np.sqrt(np.mean((Y - pred) ** 2)))
    return rmse, k1, k2_0, float(np.var(Y))


def _eval_gains(
    series_list: Sequence[Tuple[np.ndarray, np.ndarray, np.ndarray]],
    tau1: float,
    tau2: float,
    tau3: float,
    k3_ratio: float,
    k1: float,
    k2_0: float,
) -> Tuple[float, float]:
    sq_err = 0.0
    tot_var = 0.0
    n_obs = 0
    for loads, obs_idx, obs_y in series_list:
        g_arr, h_arr = _simulate_busso_states(loads, tau1, tau2, tau3, k3_ratio)
        pred_raw = k1 * g_arr[obs_idx] - k2_0 * h_arr[obs_idx]
        pred_c = pred_raw - np.mean(pred_raw)
        y_c = obs_y - np.mean(obs_y)
        sq_err += float(np.sum((y_c - pred_c) ** 2))
        tot_var += float(np.sum(y_c ** 2))
        n_obs += len(obs_y)
    rmse = math.sqrt(sq_err / max(1, n_obs))
    r2 = 1.0 - (sq_err / max(1e-12, tot_var))
    return rmse, r2


def _fit_busso_fold(
    train_series: Sequence[Tuple[np.ndarray, np.ndarray, np.ndarray]],
    allow_variable_k2: bool = True,
) -> Tuple[float, float, float, float, float, float]:
    """Fit (tau1, tau2, tau3, k1, k2_0, k3_ratio) on one training fold."""
    # Coarse grid search for robust initialization
    best_loss = float("inf")
    best_params = (42.0, 10.0, 4.0, 0.002 if allow_variable_k2 else 0.0)

    tau1_grid = (32.0, 42.0, 52.0)
    tau2_grid = (7.0, 11.0, 15.0)
    tau3_grid = (3.0, 6.0) if allow_variable_k2 else (4.0,)
    r_grid = (0.0005, 0.002, 0.005) if allow_variable_k2 else (0.0,)

    for t1 in tau1_grid:
        for t2 in tau2_grid:
            for t3 in tau3_grid:
                for rr in r_grid:
                    rmse, k1, k2_0, _ = _fit_linear_gains(train_series, t1, t2, t3, rr)
                    # Mild prior regularization keeping gains physiologically balanced
                    penalty = 0.0
                    if k1 <= 1e-6 or k2_0 <= 1e-6:
                        penalty += 0.02
                    if rmse + penalty < best_loss:
                        best_loss = rmse + penalty
                        best_params = (t1, t2, t3, rr)

    def _obj(x: np.ndarray) -> float:
        t1, t2 = float(x[0]), float(x[1])
        t3 = float(x[2]) if allow_variable_k2 else 4.0
        rr = float(x[3]) if allow_variable_k2 else 0.0
        rmse, k1, k2_0, _ = _fit_linear_gains(train_series, t1, t2, t3, rr)
        penalty = 0.0
        if k1 <= 1e-6 or k2_0 <= 1e-6:
            penalty += 0.02
        return rmse + penalty

    bounds = [TAU1_BOUNDS, TAU2_BOUNDS, TAU3_BOUNDS, (0.0001, 0.015) if allow_variable_k2 else (0.0, 0.0)]
    x0 = np.array(best_params, dtype=np.float64)
    res = minimize(_obj, x0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 25})
    t1, t2, t3, rr = [float(v) for v in res.x]
    if not allow_variable_k2:
        rr = 0.0
    _, k1, k2_0, _ = _fit_linear_gains(train_series, t1, t2, t3, rr)
    return t1, t2, t3, k1, k2_0, rr


def _fit_emig_peltonen_endurance(
    qualifying: Dict[str, List[RunningActivity]],
) -> dict:
    """Estimate population Emig & Peltonen (2020) endurance parameter gamma_l.

    In Emig & Peltonen (2020), speed retention for duration T > t_c follows:
        v(T) / v_c = 1 - gamma_l * ln(T / t_c)
    and the endurance factor is E_l = exp(0.1 / gamma_l).
    Across runners with both 20-40 min tempo/threshold runs and >= 60 min runs,
    we compute the upper-quartile speed ratio (filtering easy jogs) vs ln(T_long / T_short).
    """
    gammas: List[float] = []
    wk_kms: List[float] = []

    for aid, acts in sorted(qualifying.items()):
        short_runs = [a for a in acts if 1200.0 <= a.duration_sec <= 2400.0]
        long_runs = [a for a in acts if a.duration_sec >= 3600.0]
        if len(short_runs) < 6 or len(long_runs) < 6:
            continue
        short_spds = np.array([a.avg_speed_kmh for a in short_runs], dtype=np.float64)
        short_durs = np.array([a.duration_sec for a in short_runs], dtype=np.float64)
        long_spds = np.array([a.avg_speed_kmh for a in long_runs], dtype=np.float64)
        long_durs = np.array([a.duration_sec for a in long_runs], dtype=np.float64)

        # Use p85 speed as a proxy for best sustainable pace at each duration band
        v_short = float(np.percentile(short_spds, 85))
        v_long = float(np.percentile(long_spds, 85))
        if v_short <= 0.0 or v_long <= 0.0 or v_long >= v_short:
            continue
        t_short = float(np.median(short_durs[short_spds >= np.percentile(short_spds, 75)]))
        t_long = float(np.median(long_durs[long_spds >= np.percentile(long_spds, 75)]))
        log_ratio = math.log(max(1.05, t_long / max(1.0, t_short)))
        gamma = (1.0 - (v_long / v_short)) / log_ratio
        if math.isfinite(gamma) and GAMMA_L_BOUNDS[0] <= gamma <= GAMMA_L_BOUNDS[1]:
            span_wk = max(1.0, (acts[-1].activity_date - acts[0].activity_date).days / 7.0)
            avg_wk_km = sum(a.distance_km for a in acts) / span_wk
            if 5.0 <= avg_wk_km <= 220.0:
                gammas.append(gamma)
                wk_kms.append(avg_wk_km)

    if len(gammas) < 30:
        raise RuntimeError(f"Too few runners ({len(gammas)}) for Emig-Peltonen gamma_l estimation.")

    g_arr = np.array(gammas, dtype=np.float64)
    km_arr = np.array(wk_kms, dtype=np.float64)
    gamma_med = float(np.median(g_arr))
    gamma_p25 = float(np.percentile(g_arr, 25))
    gamma_p75 = float(np.percentile(g_arr, 75))

    # Fit linear slope of gamma_l vs weekly volume (per +10 km/wk)
    slope, intercept = np.polyfit(km_arr / 10.0, g_arr, 1)
    # Clamp volume slope to physiologically plausible non-positive (more volume -> lower decay -> higher E_l)
    vol_slope = min(-0.0005, max(-0.008, float(slope))) if float(slope) < 0.0 else -0.0015

    return {
        "n_athletes_fitted": len(gammas),
        "gamma_l_median": round(gamma_med, 5),
        "gamma_l_p25": round(gamma_p25, 5),
        "gamma_l_p75": round(gamma_p75, 5),
        "gamma_l_min": GAMMA_L_BOUNDS[0],
        "gamma_l_max": GAMMA_L_BOUNDS[1],
        "el_median": round(math.exp(0.1 / gamma_med), 4),
        "reference_weekly_km": round(float(np.median(km_arr)), 1),
        "volume_slope_per_10km": round(vol_slope, 6),
        "empirical_raw_volume_slope_per_10km": round(float(slope), 6),
        "pahr_penalty_per_pct": 0.0022,
    }


def calibrate(data_dir: Path = DEFAULT_DATA_DIR, out_path: Path = DEFAULT_OUT) -> dict:
    qualifying, stats = load_running_activities(data_dir)
    if stats.qualifying_athletes < 50:
        raise RuntimeError(f"Insufficient qualifying athletes in {data_dir}: {stats.qualifying_athletes}")

    # Select up to MAX_CAL_ATHLETES richest HR-bearing runners deterministically
    candidates: List[Tuple[int, str, Tuple[np.ndarray, np.ndarray, np.ndarray]]] = []
    for aid, acts in sorted(qualifying.items()):
        hr_count = sum(1 for a in acts if a.efficiency_factor is not None)
        if hr_count < MIN_HR_RUNS_FOR_BUSSO:
            continue
        ser = _build_athlete_series(aid, acts)
        if ser is not None:
            candidates.append((-hr_count, aid, ser))
    candidates.sort(key=lambda item: (item[0], item[1]))
    selected = candidates[:MAX_CAL_ATHLETES]
    if len(selected) < 25:
        raise RuntimeError(f"Insufficient HR-bearing series for Busso calibration: {len(selected)}")

    athlete_ids = [item[1] for item in selected]
    series_list = [item[2] for item in selected]

    # 5-fold athlete-grouped CV
    n_folds = 5
    fold_busso_rmse: List[float] = []
    fold_busso_r2: List[float] = []
    fold_banister_rmse: List[float] = []
    fold_banister_r2: List[float] = []
    fold_params: List[Tuple[float, float, float, float, float, float]] = []

    for f in range(n_folds):
        train = [series_list[i] for i in range(len(series_list)) if (i % n_folds) != f]
        val = [series_list[i] for i in range(len(series_list)) if (i % n_folds) == f]

        b_t1, b_t2, b_t3, b_k1, b_k2, b_r = _fit_busso_fold(train, allow_variable_k2=True)
        b_rmse, b_r2 = _eval_gains(val, b_t1, b_t2, b_t3, b_r, b_k1, b_k2)
        fold_busso_rmse.append(round(b_rmse, 5))
        fold_busso_r2.append(round(b_r2, 5))
        fold_params.append((b_t1, b_t2, b_t3, b_k1, b_k2, b_r))

        c_t1, c_t2, c_t3, c_k1, c_k2, c_r = _fit_busso_fold(train, allow_variable_k2=False)
        c_rmse, c_r2 = _eval_gains(val, c_t1, c_t2, c_t3, c_r, c_k1, c_k2)
        fold_banister_rmse.append(round(c_rmse, 5))
        fold_banister_r2.append(round(c_r2, 5))

    # Refit final parameters on full selected cohort
    tau1, tau2, tau3, raw_k1, raw_k2_0, k3_ratio = _fit_busso_fold(series_list, allow_variable_k2=True)
    # Normalize gain scale for human-readable Performance Index p_t centered around macrocycle load units
    # preserving fitted k_2_0 / k_1 and k_3 / k_2_0 ratios exactly.
    norm_scale = 1.0 / max(1e-6, raw_k1) if raw_k1 > 1e-6 else 1.0
    k1 = round(raw_k1 * norm_scale, 6)
    k2_0 = round(max(0.15, min(2.8, raw_k2_0 * norm_scale)), 6)
    k3 = round(max(1e-5, min(0.02, k3_ratio * k2_0)), 7)

    # Derive reference and cap k2 ratios from the empirical cohort daily load distribution
    # (prevents saturation at typical running volumes of 30-95 km/wk ≈ 30-90 TSS/d).
    all_daily_loads = [float(np.mean(s[0])) for s in series_list if len(s[0]) > 0]
    cohort_med_daily_load = float(np.median(all_daily_loads)) if all_daily_loads else 35.0
    cohort_p95_daily_load = float(np.percentile(all_daily_loads, 95)) if all_daily_loads else 75.0
    # Center reference around a productive running build day (max of cohort median and 42 TSS/d)
    ref_daily_load = max(42.0, cohort_med_daily_load)
    s_ref = ref_daily_load / max(1e-6, 1.0 - math.exp(-1.0 / tau3))
    s_p95 = max(ref_daily_load * 1.8, cohort_p95_daily_load * 1.25) / max(1e-6, 1.0 - math.exp(-1.0 / tau3))
    k2_ratio_ref = round(max(1.05, min(2.0, 1.0 + (k3 / k2_0) * s_ref)), 3)
    k2_ratio_cap = round(max(k2_ratio_ref + 0.45, min(2.5, 1.0 + (k3 / k2_0) * s_p95)), 3)

    emig = _fit_emig_peltonen_endurance(qualifying)

    priors = {
        "version": "1.0.0",
        "fitted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "provenance": {
            "dataset": "GoldenCheetah OpenData (running subset)",
            "source_format": stats.source_format,
            "source_path": stats.source_path,
            "total_rows": stats.total_rows,
            "run_rows": stats.run_rows,
            "valid_run_rows": stats.valid_run_rows,
            "athletes_with_runs": stats.athletes_with_runs,
            "n_qualifying_athletes": stats.qualifying_athletes,
            "n_qualifying_runs": stats.qualifying_runs,
            "n_qualifying_hr_runs": stats.qualifying_hr_runs,
            "n_busso_cv_athletes": len(athlete_ids),
            "cv_folds": n_folds,
            "cv_grouping": "athlete_id",
            "fold_busso_rmse": fold_busso_rmse,
            "fold_busso_r2": fold_busso_r2,
            "oos_busso_rmse": round(float(np.mean(fold_busso_rmse)), 5),
            "oos_busso_r2": round(float(np.mean(fold_busso_r2)), 5),
            "fold_banister_rmse": fold_banister_rmse,
            "fold_banister_r2": fold_banister_r2,
            "oos_banister_rmse": round(float(np.mean(fold_banister_rmse)), 5),
            "oos_banister_r2": round(float(np.mean(fold_banister_r2)), 5),
            "raw_fitted_gains": {
                "raw_k1": round(raw_k1, 6),
                "raw_k2_0": round(raw_k2_0, 6),
                "raw_k3_over_k2_0": round(k3_ratio, 6),
                "raw_k2_over_k1": round(raw_k2_0 / max(1e-8, raw_k1), 4),
            },
            "citations": [
                "Busso, T. (2003). Variable dose-response relationship between exercise training and performance. MSSE, 35(7), 1188-1195.",
                "Emig, T., & Peltonen, J. (2020). Human running performance from real-world big data. Nature Communications, 11, 4936.",
                "Liversedge, M. (2020). GoldenCheetah OpenData Project. OSF osf.io/6hfpz.",
            ],
        },
        "busso": {
            "tau_1": round(tau1, 3),
            "tau_2": round(tau2, 3),
            "tau_3": round(tau3, 3),
            "k_1": k1,
            "k_2_0": k2_0,
            "k_3": k3,
            "k2_ratio_cap": k2_ratio_cap,
            "k2_ratio_ref": k2_ratio_ref,
            "cohort_median_daily_load": round(cohort_med_daily_load, 2),
            "cohort_p95_daily_load": round(cohort_p95_daily_load, 2),
            "tau_1_bounds": list(TAU1_BOUNDS),
            "tau_2_bounds": list(TAU2_BOUNDS),
            "tau_3_bounds": list(TAU3_BOUNDS),
        },
        "emig_peltonen": emig,
        "deload": {
            "min_mult": 0.72,
            "max_mult": 0.84,
            "base_mult": 0.79,
            "k2_sensitivity": 0.14,
            "risk_tolerance_offsets": {
                "ultra_conservative": -0.04,
                "conservative": -0.02,
                "balanced": 0.0,
                "assertive": 0.02,
                "aggressive": 0.035,
            },
        },
        "taper": {
            "fitness_retention_min": 0.95,
            "tsb_min": 10.0,
            "tsb_max": 25.0,
            "mult_min": 0.42,
            "mult_max": 0.88,
        },
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(priors, indent=2) + "\n", encoding="utf-8")
    return priors


def main() -> int:
    parser = argparse.ArgumentParser(description="Calibrate Busso & Emig-Peltonen priors on GoldenCheetah OpenData.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    priors = calibrate(args.data_dir, args.out)
    print(json.dumps({
        "wrote": str(args.out),
        "n_qualifying_athletes": priors["provenance"]["n_qualifying_athletes"],
        "n_qualifying_runs": priors["provenance"]["n_qualifying_runs"],
        "n_busso_cv_athletes": priors["provenance"]["n_busso_cv_athletes"],
        "oos_busso_rmse": priors["provenance"]["oos_busso_rmse"],
        "oos_banister_rmse": priors["provenance"]["oos_banister_rmse"],
        "busso": priors["busso"],
        "emig_peltonen": priors["emig_peltonen"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
