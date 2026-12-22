"""Pure-Python probabilistic walk-forward backtester (Phase 1).

Evaluates `backend.injury_risk.evaluate_injury_risk()` strictly causally across
the 5 TrainAsONE-style `risk_tolerance` presets (`VERY_LOW` .. `VERY_HIGH`),
reporting out-of-sample ROC-AUC (Mann-Whitney U with tie handling), Brier score,
precision, recall, F1, and false-positive rate.
"""

import dataclasses
import statistics
from typing import List, Optional, Sequence

from .config import (
    EngineConfig,
    RISK_TOLERANCE_PRESETS,
    VALID_RISK_TOLERANCES,
    normalize_risk_tolerance,
)
from .injury_risk import evaluate_injury_risk
from .models import BacktestRequest

_SKIP_STATE_TAGS = {"SYNC_GAP", "OFF_SEASON", "NO_DATA", "INJURY", "ILLNESS"}


def _score_counts(tp: int, fp: int, tn: int, fn: int) -> dict:
    precision = round(tp / (tp + fp), 3) if (tp + fp) > 0 else 0.0
    recall = round(tp / (tp + fn), 3) if (tp + fn) > 0 else 0.0
    f1 = round(2 * precision * recall / (precision + recall), 3) if (precision + recall) > 0 else 0.0
    fpr = round(fp / (fp + tn), 3) if (fp + tn) > 0 else 0.0
    return {
        "confusion_matrix": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        "precision": precision,
        "recall": recall,
        "f1_score": f1,
        "false_positive_rate": fpr,
        "total_evaluated_days": tp + fp + tn + fn,
    }


def _compute_roc_auc(scores: Sequence[float], labels: Sequence[int]) -> Optional[float]:
    """Exact pure-Python Mann-Whitney U ROC-AUC with average-rank tie handling."""
    n_pos = sum(1 for y in labels if y == 1)
    n_neg = len(labels) - n_pos
    if n_pos == 0 or n_neg == 0:
        return None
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
    return round((rank_sum_pos - n_pos * (n_pos + 1) * 0.5) / (n_pos * n_neg), 4)


def _compute_brier_score(probs: Sequence[float], labels: Sequence[int]) -> Optional[float]:
    """Mean squared probability error (0.0 = perfect calibration)."""
    if not probs:
        return None
    return round(sum((float(p) - int(y)) ** 2 for p, y in zip(probs, labels)) / len(probs), 4)


def _evaluate_with_cfg(
    daily_metrics: List[dict],
    cand_cfg: EngineConfig,
    lead_window_days: int = 3,
    start_idx: Optional[int] = None,
    end_idx: Optional[int] = None,
) -> tuple:
    n = len(daily_metrics)
    s_idx = min(30, n) if start_idx is None else max(0, start_idx)
    e_idx = max(s_idx, n - 1) if end_idx is None else min(n, end_idx)
    lead_w = max(1, int(lead_window_days))

    tp = fp = tn = fn = 0
    total_run_km = 0.0
    allowed_run_km = 0.0
    probs: List[float] = []
    labels: List[int] = []
    flagged_events: List[dict] = []

    for i in range(s_idx, e_idx):
        m = daily_metrics[i]
        if m.get("state_tag") in _SKIP_STATE_TAGS:
            continue

        recent_slice = daily_metrics[max(0, i - 2): i + 1]
        risk_eval = evaluate_injury_risk(m, recent_slice, cand_cfg)
        severity = int(risk_eval["severity"])
        flagged = severity >= 1
        day_km = max(0.0, float(m.get("run_km") or 0.0))
        total_run_km += day_km
        if not flagged:
            allowed_run_km += day_km

        window_end = min(e_idx, i + lead_w + 1)
        outcome_occurred = any(
            daily_metrics[j]["negative_outcome"]
            and (j == 0 or not daily_metrics[j - 1]["negative_outcome"])
            for j in range(i + 1, window_end)
        )

        probs.append(float(risk_eval["prob_7d"]))
        labels.append(1 if outcome_occurred else 0)

        if flagged and outcome_occurred:
            tp += 1
        elif flagged and not outcome_occurred:
            fp += 1
        elif not flagged and outcome_occurred:
            fn += 1
        else:
            tn += 1

        if flagged and len(flagged_events) < 25:
            top_driver = risk_eval["drivers"][0]["label"] if risk_eval.get("drivers") else (
                risk_eval["hard_override_reason"] or "Cumulative risk"
            )
            flagged_events.append({
                "date": m["date"],
                "hrv_z": m.get("hrv_z"),
                "hrv_cv": m.get("hrv_cv"),
                "sys_acwr": m.get("sys_acwr"),
                "mech_acwr": m.get("mech_acwr"),
                "risk_pct": risk_eval["risk_pct"],
                "band": risk_eval["band"],
                "severity": severity,
                "top_driver": top_driver,
                "outcome_in_window": outcome_occurred,
            })

    tol_key = normalize_risk_tolerance(cand_cfg.risk_tolerance)
    preset = RISK_TOLERANCE_PRESETS[tol_key]
    stats = _score_counts(tp, fp, tn, fn)
    roc_auc = _compute_roc_auc(probs, labels)
    brier = _compute_brier_score(probs, labels)
    sum_prob_7d = sum(probs)
    unblocked_volume_pct = round((allowed_run_km / total_run_km) * 100.0, 1) if total_run_km > 0.0 else 100.0
    mean_risk_pct = round((sum_prob_7d / len(probs)) * 100.0, 1) if probs else 0.0
    km_per_risk_unit = round(allowed_run_km / max(1.0, sum_prob_7d), 1) if total_run_km > 0.0 else 0.0

    res = {
        "risk_tolerance": tol_key,
        "risk_tolerance_label": preset["label"],
        "caution_threshold_pct": float(preset["caution_pct"]),
        "rest_threshold_pct": float(preset["rest_pct"]),
        "roc_auc": roc_auc,
        "brier_score": brier,
        "unblocked_volume_pct": unblocked_volume_pct,
        "mean_risk_pct": mean_risk_pct,
        "km_per_risk_unit": km_per_risk_unit,
        **stats,
        "sample_flagged_days": flagged_events,
    }
    return res, probs, labels


def evaluate_risk_tolerance(
    daily_metrics: List[dict],
    risk_tolerance: str = "NORMAL",
    lead_window_days: int = 3,
    start_idx: Optional[int] = None,
    end_idx: Optional[int] = None,
    cfg: Optional[EngineConfig] = None,
) -> dict:
    """Strictly causal replay of `evaluate_injury_risk()` for one `risk_tolerance` preset."""
    base_cfg = cfg if cfg is not None else EngineConfig()
    tol_key = normalize_risk_tolerance(risk_tolerance)
    cand_cfg = dataclasses.replace(base_cfg, risk_tolerance=tol_key)
    res, _, _ = _evaluate_with_cfg(
        daily_metrics, cand_cfg, lead_window_days, start_idx=start_idx, end_idx=end_idx
    )
    return res


def evaluate_thresholds(
    daily_metrics: List[dict],
    hrv_z_thresh: float,
    hrv_cv_thresh: float,
    rhr_z_thresh: float,
    acwr_thresh: float,
    lead_window_days: int = 3,
    start_idx: Optional[int] = None,
    end_idx: Optional[int] = None,
    cfg: Optional[EngineConfig] = None,
) -> dict:
    """Compatibility wrapper replaying the unified probabilistic evaluator with custom biometric anchors."""
    base_cfg = cfg if cfg is not None else EngineConfig()
    cand_cfg = dataclasses.replace(
        base_cfg,
        hrv_z_downgrade=hrv_z_thresh,
        hrv_z_rest=min(base_cfg.hrv_z_rest, round(hrv_z_thresh - 0.3, 2)),
        hrv_cv_alert=hrv_cv_thresh,
        rhr_z_alert=rhr_z_thresh,
        acwr_caution=acwr_thresh,
        acwr_danger=max(base_cfg.acwr_danger, round(acwr_thresh + 0.15, 2)),
    )
    res, _, _ = _evaluate_with_cfg(
        daily_metrics, cand_cfg, lead_window_days, start_idx=start_idx, end_idx=end_idx
    )
    res["thresholds"] = {
        "hrv_z_downgrade": hrv_z_thresh,
        "hrv_cv_alert": hrv_cv_thresh,
        "rhr_z_alert": rhr_z_thresh,
        "acwr_caution": acwr_thresh,
    }
    return res


def _tolerance_sweep_slice(
    daily_metrics: List[dict],
    lead_window_days: int,
    start_idx: int,
    end_idx: int,
    cfg: Optional[EngineConfig] = None,
) -> tuple:
    """Sweeps all 5 `VALID_RISK_TOLERANCES`, returning (best_eval, sweep_list)."""
    sweep: List[dict] = []
    for tol in VALID_RISK_TOLERANCES:
        ev = evaluate_risk_tolerance(
            daily_metrics, tol, lead_window_days, start_idx=start_idx, end_idx=end_idx, cfg=cfg
        )
        sweep.append(ev)

    normal_idx = VALID_RISK_TOLERANCES.index("NORMAL")

    def _rank_key(ev: dict, prefer_fpr: bool) -> tuple:
        idx = VALID_RISK_TOLERANCES.index(ev["risk_tolerance"])
        dist_from_normal = abs(idx - normal_idx)
        return (ev["f1_score"], -dist_from_normal)

    under_cap = [ev for ev in sweep if ev["false_positive_rate"] <= 0.20]
    pool = under_cap if under_cap else sweep
    best = max(pool, key=lambda ev: _rank_key(ev, prefer_fpr=bool(under_cap)))
    return best, sweep


def run_walk_forward_backtest(
    daily_metrics: List[dict],
    req: BacktestRequest,
    cfg: Optional[EngineConfig] = None,
) -> dict:
    """Rolling Walk-Forward Cross-Validation across the 5 `risk_tolerance` presets."""
    base_cfg = cfg if cfg is not None else EngineConfig()
    n = len(daily_metrics)
    warmup = min(30, n)
    train_len = max(60, int(req.train_window_days))
    test_len = max(30, int(req.test_window_days))
    step = max(30, int(req.step_days))

    folds = []
    oos_tp = oos_fp = oos_tn = oos_fn = 0
    oos_probs: List[float] = []
    oos_labels: List[int] = []
    in_sample_f1s = []
    in_sample_fprs = []

    cursor = warmup
    fold_num = 1
    while (cursor + train_len + 15) <= n:
        train_start = cursor
        train_end = cursor + train_len
        test_end = min(n, train_end + test_len)

        best_train, _ = _tolerance_sweep_slice(
            daily_metrics, req.lead_window_days, train_start, train_end, cfg=base_cfg
        )
        learned_tol = best_train["risk_tolerance"]
        cand_cfg = dataclasses.replace(base_cfg, risk_tolerance=learned_tol)
        oos_eval, f_probs, f_labels = _evaluate_with_cfg(
            daily_metrics, cand_cfg, req.lead_window_days, start_idx=train_end, end_idx=test_end
        )

        cm = oos_eval["confusion_matrix"]
        oos_tp += cm["tp"]
        oos_fp += cm["fp"]
        oos_tn += cm["tn"]
        oos_fn += cm["fn"]
        oos_probs.extend(f_probs)
        oos_labels.extend(f_labels)
        in_sample_f1s.append(best_train["f1_score"])
        in_sample_fprs.append(best_train["false_positive_rate"])

        folds.append({
            "fold": fold_num,
            "train_range": f"{daily_metrics[train_start]['date']} -> {daily_metrics[train_end - 1]['date']}",
            "test_range": f"{daily_metrics[train_end]['date']} -> {daily_metrics[test_end - 1]['date']}",
            "learned_risk_tolerance": learned_tol,
            "in_sample_f1": best_train["f1_score"],
            "in_sample_fpr": best_train["false_positive_rate"],
            "out_of_sample_f1": oos_eval["f1_score"],
            "out_of_sample_fpr": oos_eval["false_positive_rate"],
            "out_of_sample_roc_auc": oos_eval["roc_auc"],
            "out_of_sample_brier_score": oos_eval["brier_score"],
            "oos_confusion_matrix": cm,
        })

        fold_num += 1
        cursor += step

    if not folds:
        return {
            "enabled": True,
            "num_folds": 0,
            "in_sample_mean_f1": 0.0,
            "in_sample_mean_fpr": 0.0,
            "out_of_sample_f1": 0.0,
            "out_of_sample_fpr": 0.0,
            "out_of_sample_precision": 0.0,
            "out_of_sample_recall": 0.0,
            "oos_roc_auc": None,
            "oos_brier_score": None,
            "oos_f1": 0.0,
            "overfitting_gap_f1": 0.0,
            "oos_confusion_matrix": {"tp": 0, "fp": 0, "tn": 0, "fn": 0},
            "folds": [],
            "recommended_risk_tolerance": None,
        }

    oos_agg = _score_counts(oos_tp, oos_fp, oos_tn, oos_fn)
    oos_roc_auc = _compute_roc_auc(oos_probs, oos_labels)
    oos_brier = _compute_brier_score(oos_probs, oos_labels)
    mean_is_f1 = round(statistics.mean(in_sample_f1s), 3)
    mean_is_fpr = round(statistics.mean(in_sample_fprs), 3)
    overfit_gap = round(mean_is_f1 - oos_agg["f1_score"], 3)

    # Strictly select from the most recent training fold (no OOS peeking)
    rec_tol = folds[-1]["learned_risk_tolerance"]

    return {
        "enabled": True,
        "num_folds": len(folds),
        "train_window_days": train_len,
        "test_window_days": test_len,
        "step_days": step,
        "in_sample_mean_f1": mean_is_f1,
        "in_sample_mean_fpr": mean_is_fpr,
        "out_of_sample_f1": oos_agg["f1_score"],
        "out_of_sample_fpr": oos_agg["false_positive_rate"],
        "out_of_sample_precision": oos_agg["precision"],
        "out_of_sample_recall": oos_agg["recall"],
        "oos_roc_auc": oos_roc_auc,
        "oos_brier_score": oos_brier,
        "oos_f1": oos_agg["f1_score"],
        "overfitting_gap_f1": overfit_gap,
        "oos_confusion_matrix": oos_agg["confusion_matrix"],
        "folds": folds,
        "recommended_risk_tolerance": rec_tol,
    }


def run_backtest(
    daily_metrics: List[dict],
    req: BacktestRequest,
    cfg: Optional[EngineConfig] = None,
) -> dict:
    base_cfg = cfg if cfg is not None else EngineConfig()
    active_tol = normalize_risk_tolerance(req.risk_tolerance or base_cfg.risk_tolerance)
    s_idx = min(30, len(daily_metrics))
    e_idx = len(daily_metrics)

    baseline = evaluate_risk_tolerance(
        daily_metrics, active_tol, req.lead_window_days, start_idx=s_idx, end_idx=e_idx, cfg=base_cfg
    )
    _, tolerance_sweep = _tolerance_sweep_slice(
        daily_metrics, req.lead_window_days, s_idx, e_idx, cfg=base_cfg
    )

    wf = run_walk_forward_backtest(daily_metrics, req, cfg=base_cfg) if req.walk_forward else None

    best = baseline
    if req.run_grid_search:
        if wf and wf["num_folds"] > 0 and wf["recommended_risk_tolerance"]:
            best = evaluate_risk_tolerance(
                daily_metrics,
                wf["recommended_risk_tolerance"],
                req.lead_window_days,
                start_idx=s_idx,
                end_idx=e_idx,
                cfg=base_cfg,
            )
        elif not req.walk_forward:
            best, tolerance_sweep = _tolerance_sweep_slice(
                daily_metrics, req.lead_window_days, s_idx, e_idx, cfg=base_cfg
            )

    return {
        "current_ruleset": baseline,
        "recommended_ruleset": best,
        "tolerance_sweep": tolerance_sweep,
        "walk_forward": wf,
        "lead_window_days": max(1, int(req.lead_window_days)),
    }
