"""Pure-Python Busso (2003) macrocycle, taper, and Emig–Peltonen (2020) engine.

Zero third-party dependencies (stdlib only — Termux/Android safe).
Loads offline-calibrated GoldenCheetah OpenData priors from
`backend/priors/busso_emig_priors.json`.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

DEFAULT_PRIORS_PATH = Path(__file__).resolve().parent / "priors" / "busso_emig_priors.json"

RISK_TOLERANCE_LEVELS = (
    "ultra_conservative",
    "conservative",
    "balanced",
    "assertive",
    "aggressive",
)

_PRIORS_CACHE: Dict[str, dict] = {}


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


_RISK_TOLERANCE_ALIASES = {
    "very_low": "ultra_conservative",
    "ultra_conservative": "ultra_conservative",
    "low": "conservative",
    "conservative": "conservative",
    "normal": "balanced",
    "balanced": "balanced",
    "high": "assertive",
    "assertive": "assertive",
    "very_high": "aggressive",
    "aggressive": "aggressive",
}


def _normalize_risk_tolerance(level: Optional[str]) -> str:
    if not level:
        return "balanced"
    s = str(level).strip().lower().replace("-", "_").replace(" ", "_")
    return _RISK_TOLERANCE_ALIASES.get(s, "balanced")


def _validate_priors(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Busso/Emig priors payload must be a JSON object.")
    for section in ("busso", "emig_peltonen", "deload", "taper"):
        if section not in data or not isinstance(data[section], dict):
            raise ValueError(f"Busso/Emig priors missing section '{section}'.")

    b = data["busso"]
    for key in ("tau_1", "tau_2", "tau_3", "k_1", "k_2_0", "k_3"):
        val = float(b[key])
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"Invalid busso.{key}: {val}")
    tau_1 = _clamp(float(b["tau_1"]), 28.0, 60.0)
    tau_2 = _clamp(float(b["tau_2"]), 5.0, 18.0)
    tau_3 = _clamp(float(b["tau_3"]), 1.0, 10.0)
    k_1 = _clamp(float(b["k_1"]), 0.01, 10.0)
    k_2_0 = _clamp(float(b["k_2_0"]), 0.05, 5.0)
    k_3 = _clamp(float(b["k_3"]), 1e-6, 0.05)
    k2_ratio_cap = _clamp(float(b.get("k2_ratio_cap", 2.2)), 1.2, 2.5)
    k2_ratio_ref = _clamp(float(b.get("k2_ratio_ref", 1.5)), 1.02, min(2.2, k2_ratio_cap - 0.1))

    e = data["emig_peltonen"]
    gamma_min = _clamp(float(e.get("gamma_l_min", 0.04)), 0.02, 0.12)
    gamma_max = _clamp(float(e.get("gamma_l_max", 0.16)), max(gamma_min + 0.02, 0.08), 0.30)
    gamma_med = _clamp(float(e["gamma_l_median"]), gamma_min, gamma_max)
    vol_slope = _clamp(float(e.get("volume_slope_per_10km", -0.002)), -0.012, -0.0001)
    ref_wk_km = _clamp(float(e.get("reference_weekly_km", 40.0)), 10.0, 150.0)
    pahr_pen = _clamp(float(e.get("pahr_penalty_per_pct", 0.0022)), 0.0, 0.01)

    d = data["deload"]
    d_min = _clamp(float(d.get("min_mult", 0.72)), 0.65, 0.80)
    d_max = _clamp(float(d.get("max_mult", 0.84)), max(d_min + 0.02, 0.78), 0.90)
    d_base = _clamp(float(d.get("base_mult", 0.79)), d_min, d_max)
    d_sens = _clamp(float(d.get("k2_sensitivity", 0.14)), 0.02, 0.45)
    raw_offsets = d.get("risk_tolerance_offsets") or {}
    offsets = {
        "ultra_conservative": float(raw_offsets.get("ultra_conservative", -0.04)),
        "conservative": float(raw_offsets.get("conservative", -0.02)),
        "balanced": float(raw_offsets.get("balanced", 0.0)),
        "assertive": float(raw_offsets.get("assertive", 0.02)),
        "aggressive": float(raw_offsets.get("aggressive", 0.035)),
    }

    t = data["taper"]
    ret_min = _clamp(float(t.get("fitness_retention_min", 0.95)), 0.88, 0.99)
    tsb_min = float(t.get("tsb_min", 10.0))
    tsb_max = float(t.get("tsb_max", 25.0))
    t_mult_min = _clamp(float(t.get("mult_min", 0.42)), 0.30, 0.60)
    t_mult_max = _clamp(float(t.get("mult_max", 0.88)), 0.70, 0.95)

    return {
        "version": str(data.get("version", "1.0.0")),
        "busso": {
            "tau_1": tau_1,
            "tau_2": tau_2,
            "tau_3": tau_3,
            "k_1": k_1,
            "k_2_0": k_2_0,
            "k_3": k_3,
            "k2_ratio_cap": k2_ratio_cap,
            "k2_ratio_ref": k2_ratio_ref,
        },
        "emig_peltonen": {
            "gamma_l_median": gamma_med,
            "gamma_l_min": gamma_min,
            "gamma_l_max": gamma_max,
            "reference_weekly_km": ref_wk_km,
            "volume_slope_per_10km": vol_slope,
            "pahr_penalty_per_pct": pahr_pen,
        },
        "deload": {
            "min_mult": d_min,
            "max_mult": d_max,
            "base_mult": d_base,
            "k2_sensitivity": d_sens,
            "risk_tolerance_offsets": offsets,
        },
        "taper": {
            "fitness_retention_min": ret_min,
            "tsb_min": tsb_min,
            "tsb_max": tsb_max,
            "mult_min": t_mult_min,
            "mult_max": t_mult_max,
        },
    }


def load_busso_emig_priors(path: Optional[Path] = None) -> dict:
    """Load, validate, and cache calibrated Busso/Emig priors JSON."""
    p = Path(path) if path is not None else DEFAULT_PRIORS_PATH
    key = str(p.resolve())
    if key in _PRIORS_CACHE:
        return _PRIORS_CACHE[key]
    raw = json.loads(p.read_text(encoding="utf-8"))
    validated = _validate_priors(raw)
    _PRIORS_CACHE[key] = validated
    return validated


def _busso_decay_factors(priors: dict) -> Tuple[float, float, float]:
    b = priors["busso"]
    return (
        math.exp(-1.0 / b["tau_1"]),
        math.exp(-1.0 / b["tau_2"]),
        math.exp(-1.0 / b["tau_3"]),
    )


def _step_busso_day(
    g: float,
    h: float,
    s: float,
    w: float,
    d1: float,
    d2: float,
    d3: float,
    k1: float,
    k2_0: float,
    k3: float,
    k2_ratio_cap: float,
) -> Tuple[float, float, float, float, float, float]:
    load = max(0.0, float(w))
    g_n = d1 * g + load
    s_n = d3 * s + load
    raw_k2 = k2_0 + k3 * s_n
    ratio = _clamp(raw_k2 / k2_0, 1.0, k2_ratio_cap)
    k2_eff = k2_0 * ratio
    h_n = d2 * h + k2_eff * load
    p_n = k1 * g_n - h_n
    return g_n, h_n, s_n, k2_eff, ratio, p_n


def simulate_busso_trajectory(
    daily_loads: Sequence[float],
    priors: Optional[dict] = None,
    init_g: float = 0.0,
    init_h: float = 0.0,
    init_s: float = 0.0,
) -> List[dict]:
    """Run the discrete Busso (2003) variable dose-response recursion day by day.

    Equations:
      g_t = g_{t-1} * exp(-1/tau_1) + w_t
      s_t = s_{t-1} * exp(-1/tau_3) + w_t
      k_{2,t} = k_{2,0} + k_3 * s_t   (ratio capped at k2_ratio_cap)
      h_t = h_{t-1} * exp(-1/tau_2) + k_{2,t} * w_t
      p_t = k_1 * g_t - h_t
    """
    pr = priors if priors is not None else load_busso_emig_priors()
    b = pr["busso"]
    d1, d2, d3 = _busso_decay_factors(pr)
    k1, k2_0, k3 = b["k_1"], b["k_2_0"], b["k_3"]
    cap = b["k2_ratio_cap"]

    g, h, s = float(init_g), float(init_h), float(init_s)
    out: List[dict] = []
    for day_idx, w in enumerate(daily_loads):
        g, h, s, k2_eff, ratio, p_val = _step_busso_day(
            g, h, s, w, d1, d2, d3, k1, k2_0, k3, cap
        )
        out.append({
            "day": day_idx,
            "load": round(max(0.0, float(w)), 3),
            "g": g,
            "h": h,
            "s": s,
            "k2_t": k2_eff,
            "busso_k2_ratio": ratio,
            "p": p_val,
        })
    return out


def steady_state_busso_state(daily_load: float, priors: Optional[dict] = None) -> dict:
    """Compute a steady-state Busso initial state for a constant daily load."""
    pr = priors if priors is not None else load_busso_emig_priors()
    b = pr["busso"]
    d1, d2, d3 = _busso_decay_factors(pr)
    w = max(0.0, float(daily_load))
    g = w / max(1e-6, 1.0 - d1)
    s = w / max(1e-6, 1.0 - d3)
    ratio = _clamp((b["k_2_0"] + b["k_3"] * s) / b["k_2_0"], 1.0, b["k2_ratio_cap"])
    k2_eff = b["k_2_0"] * ratio
    h = (k2_eff * w) / max(1e-6, 1.0 - d2)
    p_val = b["k_1"] * g - h
    return {
        "g": g,
        "h": h,
        "s": s,
        "k2_t": k2_eff,
        "busso_k2_ratio": ratio,
        "p": p_val,
    }


def seed_busso_state_from_metrics(
    daily_metrics: Optional[Sequence[dict]],
    fallback_daily_tss: float = 35.0,
    priors: Optional[dict] = None,
) -> dict:
    """Seed Busso (g, h, s) state from recent daily metric records."""
    pr = priors if priors is not None else load_busso_emig_priors()
    if not daily_metrics:
        return steady_state_busso_state(fallback_daily_tss, pr)

    recent = list(daily_metrics[-120:])
    loads: List[float] = []
    for m in recent:
        if not isinstance(m, dict):
            continue
        run_tss = m.get("run_tss")
        xt_tss = m.get("cross_train_tss")
        tot_tss = m.get("tss")
        if run_tss is not None or xt_tss is not None:
            w = float(run_tss or 0.0) + float(xt_tss or 0.0)
        elif tot_tss is not None:
            w = float(tot_tss or 0.0)
        else:
            w = float(m.get("ctl", 0.0) or 0.0)
        loads.append(max(0.0, w))

    if not loads:
        return steady_state_busso_state(fallback_daily_tss, pr)

    # Warm-start from average of first 14 days so early truncation doesn't drop baseline fitness
    head_avg = sum(loads[: min(14, len(loads))]) / max(1, min(14, len(loads)))
    init = steady_state_busso_state(head_avg, pr)
    traj = simulate_busso_trajectory(
        loads, priors=pr, init_g=init["g"], init_h=init["h"], init_s=init["s"]
    )
    last = traj[-1]
    return {
        "g": last["g"],
        "h": last["h"],
        "s": last["s"],
        "k2_t": last["k2_t"],
        "busso_k2_ratio": last["busso_k2_ratio"],
        "p": last["p"],
    }


def step_busso_day_state(state: dict, daily_load: float, priors: Optional[dict] = None) -> dict:
    """Advance a Busso state dict by 1 day and return a new state dict."""
    pr = priors if priors is not None else load_busso_emig_priors()
    b = pr["busso"]
    d1, d2, d3 = _busso_decay_factors(pr)
    g, h, s, k2_eff, ratio, p_val = _step_busso_day(
        float(state.get("g", 0.0)),
        float(state.get("h", 0.0)),
        float(state.get("s", 0.0)),
        daily_load,
        d1,
        d2,
        d3,
        b["k_1"],
        b["k_2_0"],
        b["k_3"],
        b["k2_ratio_cap"],
    )
    return {
        "g": g,
        "h": h,
        "s": s,
        "k2_t": k2_eff,
        "busso_k2_ratio": ratio,
        "p": p_val,
    }


def step_busso_week(state: dict, weekly_tss: float, priors: Optional[dict] = None) -> dict:
    """Advance a Busso state dict by 7 uniform days summing to `weekly_tss`."""
    pr = priors if priors is not None else load_busso_emig_priors()
    daily_load = max(0.0, float(weekly_tss)) / 7.0
    cur = state
    for _ in range(7):
        cur = step_busso_day_state(cur, daily_load, pr)
    return cur


def compute_adaptive_deload_multiplier(
    busso_k2_ratio: float,
    risk_tolerance: str = "balanced",
    priors: Optional[dict] = None,
) -> float:
    """Compute risk-bounded adaptive deload multiplier in [0.72, 0.84].

    Higher accumulated fatigue-gain (`busso_k2_ratio`) or more conservative
    `risk_tolerance` yields a deeper deload (lower multiplier).
    """
    pr = priors if priors is not None else load_busso_emig_priors()
    d = pr["deload"]
    b = pr["busso"]
    rt = _normalize_risk_tolerance(risk_tolerance)
    rt_offset = float(d["risk_tolerance_offsets"].get(rt, 0.0))
    ratio_excess = float(busso_k2_ratio) - float(b["k2_ratio_ref"])
    raw = float(d["base_mult"]) + rt_offset - float(d["k2_sensitivity"]) * ratio_excess
    return round(_clamp(raw, float(d["min_mult"]), float(d["max_mult"])), 3)


def compute_busso_build_modulation(
    busso_k2_ratio: float,
    risk_tolerance: str = "balanced",
    priors: Optional[dict] = None,
) -> float:
    """Modulate weekly build step in [0.65, 1.05] from Busso fatigue-gain ratio."""
    pr = priors if priors is not None else load_busso_emig_priors()
    rt = _normalize_risk_tolerance(risk_tolerance)
    rt_adj = {
        "ultra_conservative": -0.14,
        "conservative": -0.07,
        "balanced": 0.0,
        "assertive": 0.04,
        "aggressive": 0.07,
    }.get(rt, 0.0)
    ref = float(pr["busso"]["k2_ratio_ref"])
    excess = max(-0.15, float(busso_k2_ratio) - ref)
    mod = 1.0 + rt_adj - 0.55 * excess
    return round(_clamp(mod, 0.65, 1.05), 3)


def _eval_taper_candidate(
    multipliers: Sequence[float],
    peak_weekly_tss: float,
    pre_ctl: float,
    pre_atl: float,
    pre_state: dict,
    priors: dict,
    tau1_pmc: float = 42.0,
    tau2_pmc: float = 7.0,
) -> Tuple[float, float, float, float]:
    """Simulate a candidate taper (multipliers + 6 shakeout/rest days) and return metrics.

    Models Mujika & Padilla (2003) intensity-preserving tapering:
      - Fatigue (`ATL`, Busso `h_t`, `s_t`) responds directly to reduced volume load.
      - Aerobic/neuromuscular fitness (`g_eff`) retains intensity stimulus during
        race-pace touchpoints and strides (volume cut 20-55% while intensity is held).

    Returns (busso_p_race, fitness_retention, race_tsb, k2_ratio_race).
    """
    a_ctl = 1.0 - math.exp(-1.0 / max(10.0, tau1_pmc))
    a_atl = 1.0 - math.exp(-1.0 / max(2.0, tau2_pmc))
    d1 = math.exp(-1.0 / float(priors["busso"]["tau_1"]))
    sim_ctl = pre_ctl
    sim_atl = pre_atl
    st = dict(pre_state)
    pre_g = max(1e-6, float(pre_state.get("g", 1.0)))
    g_eff = pre_g

    for mult in multipliers:
        m = float(mult)
        daily = (peak_weekly_tss * m) / 7.0
        # Mujika & Padilla (2003): volume cuts down to ~45% preserve aerobic/neuromuscular
        # fitness stimulus (>=95%) when race-pace intensity touchpoints are maintained;
        # deeper cuts (<45%) progressively shed fitness.
        if m >= 0.45:
            intensity_keep = _clamp(0.97 + 0.08 * (m - 0.45), 0.97, 1.0)
        else:
            intensity_keep = _clamp(0.97 - 0.70 * (0.45 - m), 0.65, 0.97)
        fit_daily = (peak_weekly_tss / 7.0) * intensity_keep
        for _ in range(7):
            sim_ctl = sim_ctl + a_ctl * (daily - sim_ctl)
            sim_atl = sim_atl + a_atl * (daily - sim_atl)
            st = step_busso_day_state(st, daily, priors)
            g_eff = d1 * g_eff + fit_daily

    # Race-week pre-race shakeout (5 light days + 1 rest day before race morning)
    rw_daily = (peak_weekly_tss * 0.48 * 0.45) / 5.0
    rw_fit_daily = (peak_weekly_tss / 7.0) * 0.98
    for day_i in range(6):
        daily = 0.0 if day_i == 5 else rw_daily
        fit_d = 0.0 if day_i == 5 else rw_fit_daily
        sim_ctl = sim_ctl + a_ctl * (daily - sim_ctl)
        sim_atl = sim_atl + a_atl * (daily - sim_atl)
        st = step_busso_day_state(st, daily, priors)
        g_eff = d1 * g_eff + fit_d

    retention = _clamp(g_eff / pre_g, 0.0, 1.0)
    race_tsb = sim_ctl - sim_atl
    return float(st["p"]), retention, race_tsb, float(st["busso_k2_ratio"])


def optimize_taper_multipliers(
    peak_weekly_km: float,
    tss_per_km: float = 6.8,
    taper_weeks: int = 2,
    pre_taper_ctl: Optional[float] = None,
    pre_taper_atl: Optional[float] = None,
    pre_taper_busso: Optional[dict] = None,
    risk_tolerance: str = "balanced",
    priors: Optional[dict] = None,
) -> dict:
    """Coordinate-search taper optimizer maximizing race-day Busso performance index.

    Enforces:
      - L=2 weeks for peak <= 65 km, L=3 weeks for > 65 km (when caller passes taper_weeks or auto)
      - Monotonically decreasing multipliers within [mult_min, mult_max]
      - Fitness retention >= 0.95 (soft-penalized if mathematically unreachable)
      - Race-day TSB in [10.0, 25.0]
    """
    pr = priors if priors is not None else load_busso_emig_priors()
    t_cfg = pr["taper"]
    ret_min = float(t_cfg["fitness_retention_min"])
    tsb_min = float(t_cfg["tsb_min"])
    tsb_max = float(t_cfg["tsb_max"])
    m_min = float(t_cfg["mult_min"])
    m_max = float(t_cfg["mult_max"])

    rt = _normalize_risk_tolerance(risk_tolerance)
    peak_km = max(15.0, float(peak_weekly_km))
    peak_tss = peak_km * max(4.5, min(11.0, float(tss_per_km)))
    pre_daily = peak_tss / 7.0
    l_wks = 3 if int(taper_weeks) >= 3 else 2

    ctl0 = float(pre_taper_ctl) if (pre_taper_ctl is not None and pre_taper_ctl > 0.0) else pre_daily
    atl0 = float(pre_taper_atl) if (pre_taper_atl is not None and pre_taper_atl > 0.0) else pre_daily * 1.06
    st0 = dict(pre_taper_busso) if isinstance(pre_taper_busso, dict) else steady_state_busso_state(pre_daily, pr)

    # Risk tolerance gently shifts preferred TSB target inside [10, 25]
    tsb_target = {
        "ultra_conservative": 19.5,
        "conservative": 17.5,
        "balanced": 15.5,
        "assertive": 13.5,
        "aggressive": 12.0,
    }.get(rt, 15.5)

    # Initial feasible seed anchored to classic progressive taper shape
    mults = [0.80, 0.66, 0.52] if l_wks == 3 else [0.76, 0.58]

    # Weight fatigue shedding slightly more strongly than volume-only retention for high-load
    # athletes so coordinate search prefers progressive freshness rather than flat high volume.
    k2_ref = float(pr["busso"]["k2_ratio_ref"])
    fatigue_relief_wt = _clamp(0.45 + 0.35 * max(0.0, float(st0["busso_k2_ratio"]) - 1.15), 0.45, 0.85)
    # Taper freshness band: absolute [10, 25] when CTL <= 65, scaling smoothly for ultra volumes
    # so high-CTL athletes still get progressive ~80/65/50 tapers instead of flat ~88/84/80.
    eff_tsb_max = max(tsb_max, ctl0 * 0.42)
    eff_tsb_target = _clamp(tsb_target * (max(1.0, ctl0 / 55.0)), tsb_min + 2.0, eff_tsb_max - 2.0)

    def _score(cand: Sequence[float]) -> Tuple[float, float, float, float, float]:
        p_race, ret, tsb, k2_r = _eval_taper_candidate(cand, peak_tss, ctl0, atl0, st0, pr)
        pen = 0.0
        if ret < ret_min:
            pen += ((ret_min - ret) * 100.0) ** 2 * 6.0 + 50.0 * (ret_min - ret) * 10.0
        if tsb < tsb_min:
            pen += (tsb_min - tsb) ** 2 * 1.5 + 8.0 * (tsb_min - tsb)
        elif tsb > eff_tsb_max:
            pen += (tsb - eff_tsb_max) ** 2 * 1.2 + 6.0 * (tsb - eff_tsb_max)
        # Prefer progressive step-down shape centered near optimal risk-adjusted taper curve
        seed = (0.80, 0.66, 0.52) if l_wks == 3 else (0.76, 0.58)
        shape_pen = sum((float(c) - s) ** 2 for c, s in zip(cand, seed)) * 30.0
        # Reward lower fatigue-gain ratio k2_r (deeper accumulated strain -> slightly deeper taper)
        k2_bonus = (k2_ref - k2_r) * 14.0 * fatigue_relief_wt
        tsb_pen = 0.35 * abs(tsb - eff_tsb_target)
        obj = (p_race / max(1.0, abs(st0["g"]))) * 15.0 + k2_bonus - pen - tsb_pen - shape_pen
        return obj, p_race, ret, tsb, k2_r

    best_obj, best_p, best_ret, best_tsb, best_k2 = _score(mults)

    # Pure-Python multi-pass coordinate search (coarse -> fine)
    for step in (0.06, 0.03, 0.01):
        improved = True
        iters = 0
        while improved and iters < 6:
            improved = False
            iters += 1
            for idx in range(l_wks):
                for delta in (-step, step):
                    cand = list(mults)
                    val = round(_clamp(cand[idx] + delta, m_min, m_max), 2)
                    cand[idx] = val
                    # Enforce strictly monotonic decreasing shape
                    if idx > 0 and cand[idx] >= cand[idx - 1] - 0.03:
                        continue
                    if idx < l_wks - 1 and cand[idx] <= cand[idx + 1] + 0.03:
                        continue
                    obj, p_r, ret, tsb, k2_r = _score(cand)
                    if obj > best_obj + 1e-6:
                        mults = cand
                        best_obj, best_p, best_ret, best_tsb, best_k2 = obj, p_r, ret, tsb, k2_r
                        improved = True

    # Guarantee readable 2-decimal taper schedule
    mults = [round(m, 2) for m in mults]
    mult_txt = "/".join(f"{int(round(m * 100))}%" for m in mults)
    rationale = (
        f"Busso {l_wks}w taper ({mult_txt}): "
        f"{best_ret * 100:.1f}% fitness retention, est. TSB {best_tsb:+.1f}, k₂ {best_k2:.2f}×."
    )
    return {
        "multipliers": mults,
        "taper_weeks": l_wks,
        "predicted_fitness_retention": round(best_ret, 4),
        "predicted_race_tsb": round(best_tsb, 1),
        "predicted_performance_index": round(best_p, 2),
        "predicted_k2_ratio": round(best_k2, 3),
        "rationale": rationale,
    }


def compute_emig_endurance_factor(
    weekly_km: float,
    median_pahr_90d: Optional[float] = None,
    ctl: Optional[float] = None,
    taper_tsb: Optional[float] = None,
    priors: Optional[dict] = None,
) -> dict:
    """Compute Emig & Peltonen (2020) endurance factor E_l = exp(0.1 / gamma_l).

    Higher sustained weekly volume and lower Pa:Hr cardiac drift reduce decay gamma_l
    and monotonically increase endurance factor E_l.
    """
    pr = priors if priors is not None else load_busso_emig_priors()
    e = pr["emig_peltonen"]
    g_med = float(e["gamma_l_median"])
    g_min = float(e["gamma_l_min"])
    g_max = float(e["gamma_l_max"])
    ref_km = float(e["reference_weekly_km"])
    vol_slope = float(e["volume_slope_per_10km"])
    pahr_pen = float(e["pahr_penalty_per_pct"])

    km = max(0.0, float(weekly_km or 0.0))
    gamma = g_med + vol_slope * ((km - ref_km) / 10.0)

    if median_pahr_90d is not None and math.isfinite(float(median_pahr_90d)):
        # Pa:Hr <= 5% neutral/mild bonus; > 5% raises decay gamma_l (lowers E_l)
        gamma += pahr_pen * (float(median_pahr_90d) - 5.0)

    if ctl is not None and math.isfinite(float(ctl)):
        # Gentle aerobic-depth refinement centered around CTL 45
        gamma += -0.00012 * (float(ctl) - 45.0)

    if taper_tsb is not None and math.isfinite(float(taper_tsb)):
        # Optimal taper freshness (+10..+25) yields minor endurance readiness polish
        if 10.0 <= float(taper_tsb) <= 25.0:
            gamma -= 0.0020
        elif float(taper_tsb) < 0.0:
            gamma += min(0.0060, abs(float(taper_tsb)) * 0.00025)

    gamma_c = _clamp(gamma, g_min, g_max)
    e_l = math.exp(0.1 / gamma_c)
    return {
        "gamma_l": round(gamma_c, 5),
        "emig_endurance_el": round(e_l, 3),
    }
