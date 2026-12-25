> [!IMPORTANT]
> **Superseded by [ADR-0003](0003-true-hadley-wbgt-heat-model.md).**

# ADR-0001: Heat Acclimation Kinetics and Pace-Penalty Dampening

**Heat Acclimation** (`0–100%`) is modeled using evidence-based decay kinetics (Daanen, Racinais & Périard 2018; Tyler et al. 2016): qualifying outdoor runs (`>= 30 min`, excluding `VirtualRun`/treadmill) in elevated **Heat Stress** (`heat_sum_c >= 34°C`, or `temp_c >= 22°C` with `heat_sum_c >= 32°C`) add `+10% × duration_factor × heat_factor` per exposure day, retain adaptation over a 3-day plasma-volume grace period, and decay by `-2.5` percentage points per non-exposure day thereafter.

## Considered Options

- **Unweighted 14-day hot-run counter or fast 12-day exponential decay:** Simpler to compute, but decays ~3× faster than empirical human HR/core-temperature loss rates (~2.3–2.6%/day) and breaks down during short taper/travel gaps.
- **Adjusting HR fallback, hydration, and historical EF alongside pace:** Rejected because heat-acclimated athletes sweat earlier and more (reducing fluid/sodium targets would be unsafe), cardiac safety ceilings remain fixed by `heat_hr_fallback_threshold_c`, and normalizing Lab's historical `heat_adj_ef` against dynamic acclimation would shift past efficiency baselines over time.

## Consequences

- `compute_heat_adjustment()` dampens `pace_penalty_pct` up to **45%** at `100%` **Heat Acclimation** (leaving `0% HA = 1.0×` base penalty), while `force_hr_fallback`, race hydration/sodium targets, and historical `heat_adj_ef` remain anchored to raw **Heat Stress**.
- **Audit remediation note (2026-12-25):** The 3-day grace / `-2.5 pp/day` decay kinetics remain intact, while pace slowdown and HR fallback are unified onto solar outdoor WBGT (see [ADR-0003](0003-true-hadley-wbgt-heat-model.md) amendment), the `45%` dampening cap (`max_heat_dampening_pct`) is documented as an operational heuristic rather than literature-derived, and the heat-acclimation induction floor in `backend/physiology.py` is raised to `21.0°C` WBGT.
