# ADR-0003: Solar Outdoor WBGT Heat Model and Ambient Weather Ingestion

> [!NOTE]
> **Status:** Accepted (amended 2026-12-25 — unified onto solar outdoor WBGT; Hadley `Temp+Dew` pace curve and `T+DP > 45°C` HR fallback rule retired).

Supersedes [ADR-0001](0001-heat-acclimation-kinetics-and-dampening.md).

AdaptRun originally replaced the warm-climate-shifted metric curve with the Mark Hadley `Temp+Dew (°F)` pace curve and shade WBGT risk bands (2026-12-08). Following the 2026-12-25 backend audit (Split 4a), thermal pace slowdowns, risk bands, and HR fallback are **unified onto solar outdoor WBGT** in pure Python stdlib math:

- **Solar outdoor WBGT (`compute_wbgt_outdoor_c()`):** Computes `0.7*Tnwb + 0.2*Tg + 0.1*Ta` using a 150 mm black-globe energy balance and Stull/Magnus wet-bulb from Open-Meteo `shortwave_radiation` and `wind_speed_10m` (`wbgt_variant = 'solar'`), falling back to `compute_wbgt_shade_c()` (`wbgt_variant = 'shade'`) for pre-dawn/night, indoor, or radiation-missing slots.
- **Piecewise-linear WBGT pace slowdown (`compute_wbgt_pace_penalty_pct()`):** Replaces the Hadley `Temp+Dew` curve with an Ely (2007) / Mantzios (2022)-anchored WBGT curve: `0%` at `<= 15°C`, `+0.25%/°C` for `15–20°C`, `+0.45%/°C` for `20–25°C`, and `+0.70%/°C` above `25°C`, capped at `10%` and dampened up to `EngineConfig.max_heat_dampening_pct` (default `45%`, heuristic cap).
- **Single WBGT HR fallback:** Retires the Hadley `T+DP > 45°C` OR-rule from `force_hr_fallback`; HR fallback triggers strictly when `wbgt_c >= EngineConfig.heat_hr_fallback_wbgt_c` (default `22.3°C`, ACSM `YELLOW` floor, solar-aware).
- **Consistent zone & interval scaling:** Applies `heat_mult` to every pace-targeted zone (`not use_hr`, including `Z1–Z3` in `PACE_ONLY`), restricts `0.5×` intermittent scaling strictly to work bouts `<= 5 min` with recovery `>= 50%` (so `VO2MAX`/`HILL_REPS`/`EASY_STRIDES` get `0.5×` while `THRESHOLD` 3×10–12m and continuous runs get `1.0×`), and defers `ASSESSMENT_6M_MAS`, `ASSESSMENT_3K_CS`, and `CALIBRATION_LTHR_30M` to `EASY_AEROBIC` (`status='DOWNGRADED'`) when `wbgt_c >= 18.3°C` or `pace_penalty_pct > 1.0%`.
- **Ambient weather ingestion:** Rejects wrist-warmed watch `average_temp` / Garmin CSV `"avg temp"` / `"min temp"` (defaulting missing ambient values to `None` for backfill), routes activities within the last 5 days to `/v1/forecast?past_days=7` to bypass ERA5 lag, honors per-activity `start_lat`/`start_lon` when present, and computes duration-weighted mean/max WBGT via `compute_window_wbgt_stats()` over `[start_hour, start_hour + duration_min]`.
- **Acclimation induction floor:** Raised from `18.3°C` to `21.0°C` WBGT in `backend/physiology.py` while retaining the ADR-0001 3-day grace / `-2.5 pp/day` decay kinetics.

## Considered Options

- **Keeping the warm-climate-shifted metric curve and fixed 45% HA dampening with `16.0°C / 10.0°C` wrist fallbacks:** Rejected because shifting the Hadley threshold to `32°C` (`122°F`) under-penalized moderate humidity/heat combinations (`100–122°F`), `temp_c + dew_point_c` alone ignores evaporative cooling limits captured by WBGT, wrist-mounted watch thermistors (`average_temp` / `"avg temp"`) are biased upward by skin temperature, and hardcoding `16.0°C / 10.0°C` defaults masked missing weather data and prevented archive backfill.
- **Applying 100% of continuous-run pace penalties to short interval repetitions:** Rejected because brief `WORK` bouts with recovery periods accumulate less core thermal strain than sustained threshold/tempo efforts, so scaling interval pace penalties to 50% avoids over-slowing intermittent speedwork while keeping continuous tempo/long runs at full adjustment.

## Consequences

- `compute_heat_adjustment()` returns `wbgt_c`, `wbgt_band`, `wbgt_variant` (`'solar'`/`'shade'`), `hr_fallback_wbgt_c`, `raw_pace_penalty_pct`, and acclimation-adjusted `pace_penalty_pct`, and sets `level` to the ACSM WBGT band (`GREEN`/`MODERATE`/`YELLOW`/`RED`/`BLACK`); `_pick_best_slot()` and `warmest` rank by WBGT and acclimation-adjusted `pace_penalty_pct` while avoiding `RED` and `BLACK` slots alongside rain.
- `parse_intervals_activity()` and `parse_activities_csv()` leave `temp_c` and `dew_point_c` as `None` unless explicit ambient weather fields are present and in physiological bounds (`-30..55°C` temp, `-30..35°C` dew point), allowing `backfill_activities_ambient_weather()` to populate outdoor runs (last 5d via `/v1/forecast?past_days=7`; older via ERA5 archive) without corrupting Heat Acclimation or Efficiency Factor baselines with wrist-sensor bias.
- **Amendment (2026-12-08):** `maybe_backfill_activities_weather()` defaults to `180` days (CSV import, background focus-sync and morning sync), and manual Intervals.icu sync backfills `max(180, min(365, lookback_days))` days, so outdoor runs up to 365 days old can receive ambient weather.
- `heat_hr_fallback_threshold_c` remains persisted for compatibility only and no longer triggers `force_hr_fallback`; the planner trigger text prints the exact WBGT comparison.
- `ADR-0001` remains preserved for historical context on the 3-day grace / `-2.5 pp/day` decay kinetics, with its dampening and baseline assumptions superseded by this decision.
