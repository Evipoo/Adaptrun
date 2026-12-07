import dataclasses
import statistics
from typing import List, Dict, Optional
from .config import EngineConfig
from .models import BacktestRequest
from .selector import _evaluate_readiness_level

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
    """
    Strictly causal day-by-day replay over [start_idx, end_idx) (v4.4).
    Clones live `cfg` via `dataclasses.replace()` so persisted sleep, HRV rest, Pa:Hr,
    and ramp-cap settings match production exactly, and invokes `_evaluate_readiness_level()`.
    """
    n = len(daily_metrics)
    s_idx = min(30, n) if start_idx is None else max(0, start_idx)
    e_idx = max(s_idx, n - 1) if end_idx is None else min(n, end_idx)
    lead_w = max(1, int(lead_window_days))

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

    tp = fp = tn = fn = 0
    flagged_events = []

    for i in range(s_idx, e_idx):
        m = daily_metrics[i]
        if m["state_tag"] in ("SYNC_GAP", "OFF_SEASON", "NO_DATA", "INJURY", "ILLNESS"):
            continue

        recent_slice = daily_metrics[max(0, i - 2): i + 1]
        severity, strain_points, _ = _evaluate_readiness_level(m, recent_slice, cand_cfg)
        flagged = severity >= 1

        window_end = min(e_idx, i + lead_w + 1)
        outcome_occurred = any(
            daily_metrics[j]["negative_outcome"]
            and (j == 0 or not daily_metrics[j - 1]["negative_outcome"])
            for j in range(i + 1, window_end)
        )

        if flagged and outcome_occurred:
            tp += 1
        elif flagged and not outcome_occurred:
            fp += 1
        elif not flagged and outcome_occurred:
            fn += 1
        else:
            tn += 1

        if flagged and len(flagged_events) < 25:
            flagged_events.append({
                "date": m["date"],
                "hrv_z": m["hrv_z"],
                "hrv_cv": m["hrv_cv"],
                "sys_acwr": m["sys_acwr"],
                "mech_acwr": m["mech_acwr"],
                "severity": severity,
                "strain_points": strain_points,
                "outcome_in_window": outcome_occurred,
            })

    stats = _score_counts(tp, fp, tn, fn)
    return {
        "thresholds": {
            "hrv_z_downgrade": hrv_z_thresh,
            "hrv_cv_alert": hrv_cv_thresh,
            "rhr_z_alert": rhr_z_thresh,
            "acwr_caution": acwr_thresh,
        },
        **stats,
        "sample_flagged_days": flagged_events,
    }

def _grid_search_slice(
    daily_metrics: List[dict],
    req: BacktestRequest,
    start_idx: int,
    end_idx: int,
    cfg: Optional[EngineConfig] = None,
) -> dict:
    best = evaluate_thresholds(
        daily_metrics,
        req.hrv_z_downgrade,
        req.hrv_cv_alert,
        req.rhr_z_alert,
        req.acwr_caution,
        req.lead_window_days,
        start_idx=start_idx,
        end_idx=end_idx,
        cfg=cfg,
    )
    for hz in (-0.5, -0.75, -1.0, -1.25):
        for hcv in (4.0, 5.0, 6.0, 7.5):
            for rz in (0.75, 1.0, 1.25, 1.5):
                for ac in (1.25, 1.35, 1.45, 1.55):
                    cand = evaluate_thresholds(
                        daily_metrics, hz, hcv, rz, ac, req.lead_window_days,
                        start_idx=start_idx, end_idx=end_idx, cfg=cfg,
                    )
                    if cand["f1_score"] > best["f1_score"] and cand["false_positive_rate"] <= 0.15:
                        best = cand
    return best

def run_walk_forward_backtest(
    daily_metrics: List[dict],
    req: BacktestRequest,
    cfg: Optional[EngineConfig] = None,
) -> dict:
    """
    Rolling Walk-Forward Cross-Validation (v4.4):
    Trains thresholds (HRV Z, HRV CV%, RHR Z, ACWR) on [fold_start, train_end) and evaluates
    strictly out-of-sample on [train_end, test_end) inheriting live calibration `cfg`.
    """
    n = len(daily_metrics)
    warmup = min(30, n)
    train_len = max(60, int(req.train_window_days))
    test_len = max(30, int(req.test_window_days))
    step = max(30, int(req.step_days))

    folds = []
    oos_tp = oos_fp = oos_tn = oos_fn = 0
    in_sample_f1s = []
    in_sample_fprs = []

    cursor = warmup
    fold_num = 1
    while (cursor + train_len + 15) <= n:
        train_start = cursor
        train_end = cursor + train_len
        test_end = min(n, train_end + test_len)

        best_train = _grid_search_slice(daily_metrics, req, train_start, train_end, cfg=cfg)
        th = best_train["thresholds"]

        oos_eval = evaluate_thresholds(
            daily_metrics,
            th["hrv_z_downgrade"],
            th["hrv_cv_alert"],
            th["rhr_z_alert"],
            th["acwr_caution"],
            req.lead_window_days,
            start_idx=train_end,
            end_idx=test_end,
            cfg=cfg,
        )

        cm = oos_eval["confusion_matrix"]
        oos_tp += cm["tp"]
        oos_fp += cm["fp"]
        oos_tn += cm["tn"]
        oos_fn += cm["fn"]
        in_sample_f1s.append(best_train["f1_score"])
        in_sample_fprs.append(best_train["false_positive_rate"])

        folds.append({
            "fold": fold_num,
            "train_range": f"{daily_metrics[train_start]['date']} -> {daily_metrics[train_end - 1]['date']}",
            "test_range": f"{daily_metrics[train_end]['date']} -> {daily_metrics[test_end - 1]['date']}",
            "learned_thresholds": th,
            "in_sample_f1": best_train["f1_score"],
            "in_sample_fpr": best_train["false_positive_rate"],
            "out_of_sample_f1": oos_eval["f1_score"],
            "out_of_sample_fpr": oos_eval["false_positive_rate"],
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
            "overfitting_gap_f1": 0.0,
            "oos_confusion_matrix": {"tp": 0, "fp": 0, "tn": 0, "fn": 0},
            "folds": [],
            "recommended_thresholds": None,
        }

    oos_agg = _score_counts(oos_tp, oos_fp, oos_tn, oos_fn)
    mean_is_f1 = round(statistics.mean(in_sample_f1s), 3)
    mean_is_fpr = round(statistics.mean(in_sample_fprs), 3)
    overfit_gap = round(mean_is_f1 - oos_agg["f1_score"], 3)

    # Select recommended thresholds strictly from the most recent training fold (no OOS peeking)
    rec_th = folds[-1]["learned_thresholds"]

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
        "overfitting_gap_f1": overfit_gap,
        "oos_confusion_matrix": oos_agg["confusion_matrix"],
        "folds": folds,
        "recommended_thresholds": rec_th,
    }

def run_backtest(
    daily_metrics: List[dict],
    req: BacktestRequest,
    cfg: Optional[EngineConfig] = None,
) -> dict:
    baseline = evaluate_thresholds(
        daily_metrics,
        req.hrv_z_downgrade,
        req.hrv_cv_alert,
        req.rhr_z_alert,
        req.acwr_caution,
        req.lead_window_days,
        cfg=cfg,
    )

    wf = run_walk_forward_backtest(daily_metrics, req, cfg=cfg) if req.walk_forward else None

    best = baseline
    if req.run_grid_search:
        if wf and wf["num_folds"] > 0 and wf["recommended_thresholds"]:
            # Strictly honor the walk-forward recommendation without falling back to a full-history
            # in-sample grid search (prevents OOS data leakage).
            rt = wf["recommended_thresholds"]
            best = evaluate_thresholds(
                daily_metrics,
                rt["hrv_z_downgrade"],
                rt["hrv_cv_alert"],
                rt["rhr_z_alert"],
                rt["acwr_caution"],
                req.lead_window_days,
                cfg=cfg,
            )
        elif not req.walk_forward:
            best = _grid_search_slice(daily_metrics, req, min(30, len(daily_metrics)), len(daily_metrics), cfg=cfg)

    return {
        "current_ruleset": baseline,
        "recommended_ruleset": best,
        "walk_forward": wf,
        "lead_window_days": max(1, int(req.lead_window_days)),
    }
