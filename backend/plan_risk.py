"""Injury-risk check for the daily allowance plan.

Uses the shared injury-risk model (ADR-0004). The one difference is after a break of up to 27
days: load ratios compare with the level held from before the break, not with the break's low mileage.
Every other risk factor, and the medical return-to-run limits, apply unchanged.
"""

from __future__ import annotations

import math
import statistics
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from .config import RISK_TOLERANCE_PRESETS, EngineConfig, normalize_risk_tolerance
from .injury_risk import evaluate_injury_risk, risk_tolerance_volume_params
from .physiology import advance_sim_peak_week, sim_chronic_capacity_ratio, sim_load_seed, sim_vol_ramp_2w_ratio
from .post_race import LongRace, gate_active, metric_fields

HISTORY_DAYS = 63
BASELINE_DAYS = 21
# Share of a run's distance above easy effort, and its load per km relative to easy running.
INTENSE_SHARE = {"EASY": 0.05, "LONG": 0.12, "HARD": 0.45, "RACE": 0.80}
LOAD_PER_KM = {"EASY": 1.0, "LONG": 1.0, "HARD": 1.5, "RACE": 1.5}
_NEUTRAL_DAY = {"state_tag": "NORMAL", "hrv_z": 0.0, "hrv_cv": 5.5, "rhr_z": 0.0, "sleep_hours": 7.5}


def risk_ceiling(cfg: EngineConfig) -> float:
    tolerance = normalize_risk_tolerance(cfg.risk_tolerance)
    ratio = float(risk_tolerance_volume_params(tolerance)["operating_ceiling_ratio"])
    return ratio * float(RISK_TOLERANCE_PRESETS[tolerance]["caution_pct"])


def _rolling_features(
    tss_hist: Tuple[float, ...],
    hi_km_hist: Tuple[float, ...],
    run_km_hist: Tuple[float, ...],
    consec_hard: int,
    max_run_30d_km: float,
    prev_day_km: float,
    prev_spike_ratio: float,
    spike_min_km: float = 10.0,
    recent_disruption: bool = False,
) -> dict:
    """The rolling inputs of the injury-risk model for a planned day."""
    loads_7d = tss_hist[-7:]
    if sum(1 for x in loads_7d if x > 0.0) >= 3:
        monotony = round(min(10.0, statistics.mean(loads_7d) / max(statistics.stdev(loads_7d), 1.0)), 2)
    else:
        monotony = 0.0
    vol_7d = sum(run_km_hist[-7:])
    hi_7d = sum(hi_km_hist[-7:])
    hi_share = round(max(0.0, min(1.0, hi_7d / max(vol_7d, 1.0))), 3) if vol_7d >= 5.0 else 0.0
    cur_spike = (
        round(prev_day_km / max_run_30d_km, 3)
        if (max_run_30d_km > 0.0 and prev_day_km > spike_min_km)
        else (1.0 if prev_day_km > 0.0 else 0.0)
    )
    return {
        "single_session_spike_ratio": cur_spike,
        "recent_spike_ratio": round(max(cur_spike, prev_spike_ratio), 3),
        "foster_monotony_7d": monotony,
        "high_intensity_share_7d": hi_share,
        "consecutive_hard_days": consec_hard,
        "vol_ramp_2w_ratio": sim_vol_ramp_2w_ratio(run_km_hist, recent_disruption),
    }


def _return_to_run_cap(day_n: int, tot_n: int) -> float:
    return 0.50 if day_n <= max(1, tot_n // 2) else 0.75


class PlanRisk:
    """Rolling load history that can score a candidate run on the next day."""

    def __init__(self, today: date, metrics: Sequence[dict], cfg: EngineConfig, held: Dict[date, float],
                 long_race: Optional[LongRace] = None):
        """`metrics` are daily rows; `held` maps break and comeback days to the share of earlier fitness kept."""
        self.cfg, self.day, self.long_race = cfg, today, long_race
        rows = {str(m["date"])[:10]: m for m in metrics}
        self.today_row = rows.get(today.isoformat(), {})
        past = [today - timedelta(days=i) for i in range(HISTORY_DAYS, 0, -1)]

        def column(key: str) -> List[float]:
            return [float((rows.get(d.isoformat()) or {}).get(key) or 0.0) for d in past]

        self.km, self.tss, self.mech = column("run_km"), column("systemic_tss"), column("mechanical_load")
        self.held = [held.get(d) for d in past]
        self._usual: Dict[str, float] = {}
        self._in_held = bool(self.held and self.held[-1] is not None)
        self.km_base, self.tss_base, self.mech_base = (
            self._baseline(name, x) for name, x in (("km", self.km), ("tss", self.tss), ("mech", self.mech))
        )

        run_km, run_mech = sum(self.km), sum(m for m, k in zip(self.mech, self.km) if k > 0)
        self.mech_per_km = min(8.0, max(2.0, run_mech / run_km)) if run_km > 0 else 4.5
        latest = rows.get((today - timedelta(days=1)).isoformat()) or (metrics[-1] if metrics else {})
        # Only the 7-day total is logged, so let it age out evenly.
        self.hard_km = [float(latest.get("high_intensity_km_7d") or 0.0) / 7.0] * 7
        self.atl = float(latest.get("atl") or 0.0)
        self.ctl = max(float(latest.get("ctl") or 0.0), self._ewma(self.tss_base, float(
            (rows.get(past[0].isoformat()) or {}).get("ctl") or 0.0)) if any(self.held) else 0.0)
        self.streak, self.prev_spike, self.peak_week = sim_load_seed(list(metrics), today)
        self.rtr_day = int(self.today_row.get("rtr_day") or 0) if self.today_row.get("rtr_gate_active") else 0
        self.rtr_total = int(self.today_row.get("rtr_total_days") or 0)
        self.rtr_type = self.today_row.get("rtr_break_type")
        self.recent_metrics: Optional[List[dict]] = list(metrics[-7:]) if metrics else None

    def _baseline(self, name: str, actual: List[float]) -> List[float]:
        out, usual = [], 0.0
        for i, (value, kept) in enumerate(zip(actual, self.held)):
            if kept is None:
                out.append(value)
            else:
                if i == 0 or self.held[i - 1] is None:
                    before = out[-BASELINE_DAYS:]
                    usual = sum(before) / len(before) if before else 0.0
                out.append(max(value, usual * kept))
        if self.held and self.held[-1] is not None:
            self._usual[name] = usual
        return out

    def _ewma(self, loads: Sequence[float], seed: float) -> float:
        k = 1.0 - math.exp(-1.0 / self.cfg.tau1_fitness)
        for x in loads:
            seed += k * (x - seed)
        return seed

    @property
    def medical_cap(self) -> float:
        """Share of normal volume allowed by the return-to-run gate."""
        return _return_to_run_cap(self.rtr_day, self.rtr_total) if self.rtr_day else 1.0

    def _after(self, km: float, tss: float, kind: str) -> dict:
        cfg = self.cfg
        k1, k2 = 1.0 - math.exp(-1.0 / cfg.tau1_fitness), 1.0 - math.exp(-1.0 / cfg.tau2_fatigue)
        mech = km * self.mech_per_km * LOAD_PER_KM.get(kind, 1.0)
        hard = km * INTENSE_SHARE.get(kind, 0.0)
        return {
            "ctl": self.ctl + k1 * (tss - self.ctl), "atl": self.atl + k2 * (tss - self.atl), "mech": mech,
            "hard": hard,
            "streak": self.streak + 1 if (kind in ("HARD", "RACE") or tss >= max(75.0, 1.35 * self.ctl)) else 0,
        }

    def score(self, km: float, tss: float, kind: str, longest_km: float) -> dict:
        """Injury-risk evaluation for the state left by this run."""
        cfg, a = self.cfg, self._after(km, tss, kind)
        km_hist, km_base = self.km + [km], self.km_base + [km]
        ramp_hist = km_base[-35:-14] + km_hist[-14:]
        recovering = bool(self.rtr_day) or gate_active(self.long_race, self.day)
        features = _rolling_features(
            tuple((self.tss + [tss])[-14:]), tuple((self.hard_km + [a["hard"]])[-7:]), tuple(km_hist[-35:]),
            a["streak"], longest_km, km, self.prev_spike, cfg.single_session_spike_min_km, recovering,
        )
        features["vol_ramp_2w_ratio"] = sim_vol_ramp_2w_ratio(ramp_hist, recovering)
        mech_chronic = max(sum(self.mech_base[-27:-6]) / BASELINE_DAYS, cfg.mechanical_chronic_floor)
        row = {
            **(self.today_row or _NEUTRAL_DAY),
            "date": self.day.isoformat(),
            "sys_acwr": round(a["atl"] / max(a["ctl"], cfg.metabolic_chronic_floor), 2),
            "mech_acwr": round((sum(self.mech[-6:]) + a["mech"]) / 7.0 / mech_chronic, 2),
            "ctl": round(a["ctl"], 1), "ctl_ramp_7d": 2.0, "vol_ramp_exceeded": False,
            "prior_30d_max_run_km": longest_km, "prior_365d_peak_wk_km": self.peak_week,
            "chronic_capacity_ratio": sim_chronic_capacity_ratio(km_base, self.peak_week),
            **features,
            "rtr_gate_active": bool(self.rtr_day), "rtr_day": self.rtr_day, "rtr_total_days": self.rtr_total,
            "rtr_volume_cap_pct": self.medical_cap, "rtr_break_type": self.rtr_type if self.rtr_day else None,
            **metric_fields(self.long_race, self.day),
        }
        if self.today_row.get("_simulated"):
            for key in (
                "sys_acwr", "mech_acwr", "ctl", "single_session_spike_ratio",
                "recent_spike_ratio", "foster_monotony_7d", "high_intensity_share_7d",
            ):
                if key in self.today_row and self.today_row[key] is not None:
                    row[key] = self.today_row[key]
        return evaluate_injury_risk(row, self.recent_metrics, cfg)

    def finish_day(self, km: float, tss: float, kind: str, longest_km: float, held: Optional[float]) -> None:
        a = self._after(km, tss, kind)
        self.prev_spike = km / longest_km if km > self.cfg.single_session_spike_min_km and longest_km > 0 else 0.0
        self.ctl, self.atl, self.streak = a["ctl"], a["atl"], a["streak"]
        if held is not None and not self._in_held:
            for name in ("km", "tss", "mech"):
                base = getattr(self, f"{name}_base")
                before = base[-BASELINE_DAYS:]
                self._usual[name] = sum(before) / len(before) if before else 0.0
        self._in_held = held is not None
        for name, value in (("km", km), ("tss", tss), ("mech", a["mech"])):
            actual, base = getattr(self, name), getattr(self, f"{name}_base")
            actual.append(value)
            base.append(value if held is None else max(value, self._usual[name] * held))
        self.hard_km.append(a["hard"])
        self.peak_week = advance_sim_peak_week(self.peak_week, self.km)
        if self.rtr_day:
            self.rtr_day = self.rtr_day + 1 if self.rtr_day < self.rtr_total else 0
        self.today_row = {}
        self.recent_metrics = None
        self.day += timedelta(days=1)
