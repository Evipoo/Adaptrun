# AdaptRun Engine — Physiology & Model Evidence Audit

- **Audit date:** 2026-12-06
- **Audited commit:** `b61ac80` (`main`)
- **Scope:** Historical point-in-time evidence audit of physiological, readiness, load, environmental, pacing, and race-prediction math in `backend/` (line numbers replaced with symbol names on 2026-12-25; see `docs/adr/0003..0012` for subsequent remediations, including solar WBGT, uncoupled HRV/RHR baselines, Overload Risk Index, weekly vert/loss caps, 24h strength boolean, CS inverse-time OLS, unified `gpx_pacing.py:grade_pace_multiplier()`, and `backend/post_race.py`).
- **Evidence rubric:** Every constant and formula is rated **Literature** (peer-reviewed basis), **Convention** (citable coaching/industry standard), **N=1-calibratable** (self-calibrates from athlete data), or **Invented** (unreferenced heuristic), plus **Mis-cited** / **Bug** flags where code contradicts its own citation or upstream schema.
- **Empirical datasets used (kept outside repo):**
  - Intervals.icu API (`2024-02-01` → `2026-12-06`): 459 activities (358 runs, 78 strength), 1,040 wellness days (125 HRV days from `2026-07-04`, 446 sleep days), 90d & 365d running pace curves, athlete profile (`LTHR 178`, `MaxHR 202`, `RHR 53`, `68.7 kg`).
  - Garmin Connect export (`Activities.csv`, `2024-02-01` → `2026-11-21`): confirmed 11 all-out races across 5K (3), 10K (2), HM (3), and Marathon (3× Knysna Forest Marathon).
  - Open-Meteo Historical Weather API (`archive-api.open-meteo.com`, Gqeberha / Nelson Mandela Bay `-33.9608, 25.6022`, `2024-02-01` → `2026-12-05`): 24,936 hourly rows of ambient `temperature_2m`, `dew_point_2m`, and `relative_humidity_2m` (357 matched outdoor runs).

---

## Executive Summary

Across all 8 models, the core frameworks (Coggan PMC EWMA, 7-day rolling HRV vs 60-day baseline, 2-parameter hyperbolic Critical Speed, Joe Friel LTHR zones, Karvonen `%HRR`, Daanen −2.5%/day **Heat Acclimation** decay, Naismith/Scarf elevation equivalence, Riegel/Vickers-Vertosick race scaling) have legitimate roots. However, empirical replay on 2.8 years of real training data exposed **three high-impact bugs** and **five structural prescription/safety mismatches**:

1. **Confirmed safety bug — Intervals.icu `injury=1` ("None") triggers hard RED `INJURY` + 7d Return-to-Run Gate** (`backend/intervals_client.py:parse_intervals_wellness_row()`): Intervals.icu uses a 1–4 scale (`1=None`, `2=Niggle`, `3=Poor`, `4=Injured`). Treating any `val > 0` as active forced **6 false RED overrides** and **27 false Return-to-Run days (17.3% of the HRV window)**.
2. **Confirmed math bug — HRV CV% computed on raw RMSSD instead of `ln(RMSSD)`** (`backend/physiology.py:compute_daily_metrics()`): Literature CV% (Flatt & Esco 2015, 2016) uses `ln(RMSSD)` (healthy 2–6%). On raw RMSSD, athlete median 7d CV is **9.7%** (42.9% of HRV days `>=10%`; fired **18.6% of HRV window**), vs **`ln(RMSSD)` CV median 2.5%, max 5.0%** (`0% >= 10%`).
3. **Confirmed data-source bug — Garmin wrist sensor (`average_temp`) corrupts Heat Acclimation & `heat_adj_ef`** (`backend/intervals_client.py:parse_intervals_activity()`): `average_weather_temp` is `None` on 358/358 runs, so the parser falls back to Garmin's skin-warmed wrist sensor (`+5.4 °C` median bias vs Open-Meteo) + hardcoded `dew_point_c = 10.0 °C`. Result: **59.0% winter Heat Acclimation** (true ambient: **3.1%**) and **86.0% spring Heat Acclimation** (true ambient: **21.5%**).
4. **Systemic ACWR as a hard RED `REST_OVERRIDE`** (`backend/planner.py:evaluate_daily_gates()`): ACWR is mathematically coupled and empirically refuted as an injury predictor (Lolli et al. 2019; Impellizzeri et al. 2020; Frandsen et al. 2025). Fired **9 hard RED rest days** in 156 days — including days with positive HRV Z (`+1.07`), low RHR Z (`−1.53`), and 8.6h sleep.
5. **Noisy rolling 7d volume-ramp cap (`+12%` / `+5 km` floor) vs missing single-session spike guard** (`backend/physiology.py:compute_daily_metrics()`): Fired on **30.8% of all days** (320/1,040) and **33–36% of both comebacks** (a single 5.05 km comeback jog tripped it for 4 straight days). Buist et al. (2008), Nielsen et al. (2014), and Frandsen et al. (2025, N=5,205) show week-to-week 10–12% caps do not predict injury; **single-session spikes `>10%` above the 30-day longest run** do (HRR 1.64–2.28).
6. **Heat Stress double-counting & ADR-0001 conflict** (`backend/weather.py:compute_heat_adjustment()`, `docs/adr/0001-heat-acclimation-kinetics-and-dampening.md`): Stacking 45% **Heat Acclimation** dampening on top of a `+22 °F`-shifted Hadley curve double-counts warm-climate adaptation. Settled framing (Q7): **true Hadley pace curve dampened by Heat Acclimation** + **ACSM WBGT risk bands** for warnings/levels (empirically validated on 357 Gqeberha runs: 63.3% Green, 33.9% Moderate, 2.8% Yellow, 0% shade Red/Black).
7. **Critical Speed bucket left-edge selection bias** (`backend/physiology.py:fit_critical_speed_model()`): Picking `max(eff_speed_ms)` per bucket always picks the shortest duration at each bucket's left edge (`2.6 / 6.2 / 15.2 min`) and mixes decayed 365d with undecayed 90d points, compressing `D'` to `93.7 m`.
8. **Race predictor stacked durability terms failed Q11 validation** (`backend/periodization.py:predict_race_times()`): Across 11 confirmed races, removing `(ctl-50)*0.0005`, `(pahr-4.0)*0.009`, and `(55-km)*0.0008` **reduced** overall MAE (`8.2 → 7.9 min`) and Marathon MAE (`16.2 → 14.8 min`). Ruling: replace with Vickers & Vertosick (2016) published regression equation.

---

## Model 1 — Banister / PMC Load Model (CTL, ATL, TSB)

**Validation stance (Q16):** Literature-only (no dense race/time-trial performance series; individual Banister time constants are poorly identifiable and collinear per Hellard et al. 2006).

### Constants & Formulas

| Item & Location | Value | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| EWMA decay kernel (`backend/physiology.py:compute_daily_metrics()`, `periodization.py:project_race_day_fitness_and_times()`) | `alpha = 1 - exp(-1/tau)` | Literature / Convention | Prescription & Display | Discrete first-order filter from Calvert et al. (1976) & Morton, Fitz-Clarke & Banister (1990), normalized in Coggan's PMC (Clarke & Skiba 2013). | Keep. |
| `tau1_fitness`, `tau2_fatigue` (`backend/config.py:EngineConfig` (`tau1_fitness`, `tau2_fatigue`)) | `42.0 d`, `7.0 d` (labelled *"Banister individualized"*) | **Mis-cited** (actually Convention) | Prescription & Safety | Morton, Fitz-Clarke & Banister (1990) used `τ1=45 d, τ2=15 d` with fitted gain weights `k1, k2`. Unweighted `42/7` is Coggan's PMC convention. Hellard et al. (2006) showed wide 95% CIs (`τ1`: 17–59 d, `τ2`: 6–32 d) & collinearity; Busso (2003) showed time-varying fatigue decay. | **1.1:** Keep `42/7` (already configurable); relabel as Coggan PMC convention and document Hellard/Busso caveats (`ready-for-agent`). |
| Fallback GAP rTSS (`backend/sanitizer.py:compute_gap_tss()`) | `(dur/60) * clamp(IF,0.5,1.25)^2 * 100` | Convention | Prescription | TrainingPeaks/Coggan rTSS formula (simplified using mean GAP rather than NGP). | Keep. |
| _(Removed)_ `max_ctl_ramp_per_week` (`backend/config.py`) | `+6.0 CTL/week` (removed by ADR-0012) | Historical | Removed | Replaced by the daily load allowance engine (`backend/allowance.py`, `backend/daily_plan.py`). | Historical record only. |
| Race-day TSB freshness bands (`backend/periodization.py:project_race_day_fitness_and_times()`) | `+10..+25` Optimal, `>25` Very Fresh, `0..10` Mildly Fresh, `<0` Fatigued | Convention | Display-only | TrainingPeaks PMC race-form convention. | Keep. |
| Personal `tss_per_km` (`backend/periodization.py:estimate_tss_per_km()`) | 60d median, fallback `6.8`, clamp `[4.5, 11.0]` | N=1-calibratable | Planning | Self-calibrates; bounds match `(pace_h/km) * IF^2 * 100`. | Keep. |
| End-of-day TSB (`backend/physiology.py:compute_daily_metrics()`) | `tsb = ctl_today - atl_today` | **Convention deviation** | Display-only | Coggan PMC defines today's TSB as `CTL_yesterday - ATL_yesterday` (pre-workout freshness). Race-day sim stops at `d < race_date`, so race TSB is pre-race. | **1.2:** Document discrepancy; align to `ctl_prev - atl_prev` (`ready-for-agent`). |
| 14-day initial EWMA seed (`backend/physiology.py:compute_daily_metrics()`) | Mean TSS of first 14 days | **Invented** | Cold-start only | Decays to `<5%` after ~126 days (14d lookahead at `t=0`). | **1.3:** Keep and document as numerical initialization heuristic. |
| CTL → workout volume scaling & step cutoffs (`backend/planner.py:_build_structured_workout_core()`) | `ctl_factor = 0.72 + ((clamp(ctl,20,95)-20)/75)*0.60`; cutoffs at CTL `50, 55, 60` | **Invented** | **Prescription-affecting** | No literature maps universal multi-sport CTL cutoffs to running interval rep counts; `ctl` includes cycling/swim/strength TSS. | **1.4:** Dedicated prescription issue (`ready-for-human`): document as heuristic, consider decoupling running scaling from multi-sport `ctl` and/or exposing bounds as config. |
| Race-day sim CTL → CS & Pa:Hr gain coefficients (`backend/periodization.py:project_race_day_fitness_and_times()`) | `+0.075%` CS/CTL (cap `1.5%`); `-0.03%` Pa:Hr/CTL (cap `-0.8%`, floor `2.0%`) | **Invented** | Display-only | No basis for universal CS/Pa:Hr gain per CTL; Banister `k1` is poorly identifiable (Hellard 2006). | **1.5:** Remove speculative CTL → CS/Pa:Hr gain projections from simulator while retaining volume-only Vickers & Vertosick race comparison rows alongside projected CTL/ATL/TSB (`ready-for-human`). |

---

## Model 2 — HRV z/CV, RHR, Sleep, Subjective, ACWR & Injury Flags

### Empirical Replay Sanity Check (Q16)

Replaying `backend/intervals_client.py`, `sanitizer.py`, `physiology.py`, and `selector.py` across full history (`2024-02-01` → `2026-12-06`, N=1,040d) and the HRV window (`2026-07-04` → `2026-12-06`, N=156d, 125 HRV readings):

- **HRV window severity split:** **72 Green (46.2%) · 63 Amber (40.4%) · 21 Red (13.5%)** — 53.8% of days degraded.
- **Trigger frequencies in HRV window (N=156d):**
  - `vol_ramp_exceeded`: 53d (34.0%) — *Model 3*
  - `hrv_cv_alert (>=10% & z<0)`: **29d (18.6%)** *(raw RMSSD CV median = 9.7%; 42.9% of all HRV days `>=10%` vs `ln(RMSSD)` CV median 2.5%, max 5.0%, `0% >= 10%`)*
  - `rtr_gate_active`: **27d (17.3%)** *(100% triggered by `injury=1/2` parser bug)*
  - `mech_acwr_danger (>=1.50)`: 19d (12.2%) *(floor active 41.0% of HRV window / 52.1% full history)*
  - `heavy_strength_yesterday`: 16d (10.3%) — *Model 5*
  - `sys_acwr_caution (>=1.35)`: 15d (9.6%) *(floor active 50.6% of HRV window / 53.2% full history)*
  - `hrv_z_downgrade (<= -1.2)`: 14d (9.0%) · `hrv_z_rest (<= -1.8)`: 3d (1.9% Red)
  - `sys_acwr_danger (>=1.50)`: **9d (5.8% Red)** *(e.g. `2026-09-24/25`: HRV Z `+1.07/+0.18`, RHR Z `−1.53/−1.36`, sleep `8.6h`, yet forced Red)*
  - `rhr_z_alert (>=1.5)`: 9d (5.8%)
  - `state_tag:INJURY`: **6d (3.8% Red)** *(4 days `injury=1`, 2 days `injury=2`; ran 8.6–11.6 km on 4 of those 6 days)*
  - `subjective_distress (>=4)`: 4d (2.6%) · `sleep_downgrade (<5.5h)`: 3d (1.9%) · `sleep_rest (<=4.5h)`: 1d (0.6% Red) · `cardiac_cost_elevated`: 1d (0.6%) · `pa_hr_alert`: 0d (Intervals.icu returned 0 `decoupling` values across 358 runs).

### Constants & Formulas

| Item & Location | Value / Behavior | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| Intervals.icu `injury` / `sickness` parser (`backend/intervals_client.py:parse_intervals_wellness_row()`) | `val > 0` → `INJURY` / `ILLNESS` | **Bug** | **Safety gate (Red + 7–14d RTR)** | Intervals.icu wellness uses a 1–4 scale (`1=None/Healthy`, `2=Niggle`, `3=Poor`, `4=Injured`). Caused 6 false Red days & 27 false RTR days. | **2.1:** Dedicated safety issue (`ready-for-agent`): only map `>= 3` (or `>= 4` Red, `3` Amber caution); verify/apply same rule to `sickness`. |
| HRV CV% (`backend/physiology.py:compute_daily_metrics()`, `backend/config.py:EngineConfig`, `backend/planner.py:evaluate_daily_gates()`) | `stdev(raw_7d)/mean(raw_7d)*100 >= 10.0%` | **Mis-implemented Literature** | **Prescription (`+1` strain pt)** | Flatt & Esco (2015, 2016) compute CV% on `ln(RMSSD)` (typical healthy 2–6%). Raw RMSSD CV median on athlete data is 9.7% vs `ln(RMSSD)` CV median 2.5% (max 5.0%). | **2.2:** Dedicated prescription issue (`ready-for-human`): switch HRV CV% to `ln(RMSSD)` and re-anchor threshold (e.g., `6%` or individual SWC/z-score of `lnRMSSD_CV`). |
| HRV Z & RHR Z (`backend/physiology.py:compute_daily_metrics()`, `config.py:EngineConfig`) | Un-logged RMSSD; SD of overlapping 7d rolling means; `-1.2 / -1.8`, RHR `+1.5`, SD floors `1.5 ms` / `0.8 bpm` | **Mis-cited / Invented** | **Safety & Prescription** | Plews et al. (2013) & Buchheit (2014) log-transform RMSSD (`lnRMSSD`) and compare 7d rolling mean against `±0.5 × SD_daily` (SWC). SD of overlapping 7d means is autocorrelated and shrinks SD by **2.01×** (`3.23` vs `6.49 ms`), accidentally placing `-1.2/-1.8` near `-0.60/-0.90 SD_daily`. | **2.3:** Dedicated prescription issue (`ready-for-human`): migrate HRV Z to `ln(RMSSD)` 7d mean vs 60d **daily** SD with Plews/Buchheit SWC-anchored configurable defaults. |
| Systemic ACWR (`backend/config.py:EngineConfig`, `physiology.py:compute_daily_metrics()`, `planner.py:evaluate_daily_gates()`) | Coupled EWMA `ATL / max(CTL, 20.0)`; `1.35` Amber / `1.50` **RED** | **Contested Literature + Invented floor** | **Safety gate (Red override)** | Origin: Gabbett (2016), Williams et al. (2017). Refuted by Lolli et al. (2019), Impellizzeri et al. (2020), and Frandsen et al. (2025). Fired 9 false Red overrides in HRV window. | **2.4:** Dedicated safety/prescription issue (`ready-for-human`): remove Systemic ACWR as a hard RED override (demote to at most Amber `+1` or replace with absolute load-ramp guardrails); document `floor=20` as heuristic. |
| Mechanical Load, Mech ACWR (`1.50`), Vert/Loss ACWR (`1.35/1.45`) & floors (`18.0`, `35.7 m/d`) (`backend/sanitizer.py`, `physiology.py:compute_daily_metrics()`, `selector.py`) | `km*4.5`, `(loss/100)*6.5*grade_mult`, speed `1.35/1.18/1.08`, strength `0.50*nm`, floors `18.0` / `35.7` | **Invented** | **Prescription-affecting** | Uncoupled 7d/21d avoids Lolli coupling, but all weights, floors (`35.7 = 250 m/wk`), and ACWR ratios have no biomechanical/injury literature backing. | **2.5:** Dedicated prescription issue (`ready-for-human`): document as musculoskeletal heuristics, expose thresholds as config, or simplify to weekly km + weekly vert/descent ramp caps. |
| Sleep thresholds (`backend/config.py:EngineConfig`, `planner.py:evaluate_daily_gates()`) | `< 5.5h` Amber, `<= 4.5h` Red | **Invented safety margin** | Safety & Prescription | Walsh et al. (2021) recommend 7–9h; Milewski et al. (2014) link `<8h` chronic sleep to 1.7× injury risk in adolescents. Exact cutoffs heuristic; fired cleanly (`0.5% / 0.5%`). | **2.6:** Keep (already configurable); document as conservative safety margin (Q5). |
| Pa:Hr steady-state decoupling (`backend/config.py:EngineConfig`, `planner.py:evaluate_daily_gates()`) | `> 5.0%` over last 3d | Convention | Prescription (`+1` strain pt) | Joe Friel / TrainingPeaks aerobic decoupling convention (configurable). | Keep. |
| Cardiac Cost Drift fallback (`backend/physiology.py:compute_daily_metrics()`, `planner.py:evaluate_daily_gates()`) | `hr_load / pace_load >= 1.22×` 60d median (min 10 runs) | **Invented** | Prescription (`+1` strain pt) | Echoes HR-to-speed efficiency (Buchheit 2014), but `1.22×` is uncalibrated, hardcoded, and unadjusted for **Heat Stress**. Fired 3× in 1,040d (0.3%). | **2.7:** Expose as config, document as heuristic, note heat confound (`ready-for-human`). |
| Additive strain points & subjective distress (`backend/planner.py:evaluate_daily_gates()`) | `>=1` Amber, `>=3` Red, load cap `2`, subjective `>=4` | **Invented** | Safety & Prescription | Heuristic multi-domain aggregation; subjective `>=4` matches Intervals.icu worst tier (fired 0.4%). | **2.8:** Document as heuristic aggregation rule; re-check calibration after 2.1–2.4 fixes. |
| Return-to-Run & Post-Race Recovery Gates (`backend/post_race.py` (moved from `physiology.py`)) | RTR `7d/14d` at `50%/75%`; Post-race `7d/10d/14d` (`>=40/50/66 km`) at `0%/45%/70%` | **Invented safety margins** | Safety & Prescription | No universal literature formula (post-marathon recovery varies 1–3 weeks). | **2.9:** Keep & label explicitly as deliberate safety margins (Q5), once 2.1 stops false RTR triggers. Post-race rules now live in `backend/post_race.py`, with a 14-day hold on hard sessions (ADR-0010). |

---

## Model 3 — Volume-Ramp Cap & Adaptive Deload

### Empirical Comeback Replay (Q16)

- **Full history (`1,040d`):** `vol_ramp_exceeded` fired on **320/1,040 days (30.8%)** — **194/320 (60.6%)** occurred when `prev_7d < 15 km` (103 at 15–35 km; only 23 at `>= 35 km`).
- **Comeback 1 (`Feb–Mar 2025`, 61.6 → 131.1 km/mo, 64d):** fired **21/64 days (32.8%)**, including rest days triggered by rolling-7d phase shifts (e.g., `2025-02-04`: 0 km run day, `7d=19.5 km` vs `prev7d=4.4 km`).
- **Comeback 2 (`Aug–Sep 2026`, 17.5 → 89.1 km/mo, 76d):** fired **27/76 days (35.5%)**. The very first comeback jog (`2026-08-23`, `5.05 km` vs `prev7d=0.0`, `allowed=5.0`) tripped `vol_ramp_exceeded` for **4 consecutive days (`Aug 23–26`)**.
- **Adaptive deload (`compute_adaptive_deload_status`):** recommended overriding into a Deload Week on **45/156 days (28.8%)** of the HRV window (**153/1,010 days = 15.1%** full history), driven by raw `HRV CV >= 10%` (41/45), `ACWR >= 1.35` (40/45), `HRV Z <= -0.8` (35/45), and `RHR Z >= +0.8` (33/45).

### Constants & Formulas

| Item & Location | Value / Behavior | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| 3:1 build/deload cycle & `0.78×` cutback (`backend/season.py` (replaced legacy 3:1 cycle; see ADR-0008/ADR-0012)) | Every 4th week at `78%` volume | Convention | Planning | Standard coaching wave-loading convention. | ~~Keep.~~ Superseded by ADR-0008: recovery starts from recovery debt or observed strain, not a week count. |
| Weekly volume ramp cap (`backend/config.py:EngineConfig`, `physiology.py:compute_daily_metrics()`, `planner.py:evaluate_daily_gates()`) | Rolling 7d vs prev 7d `> max(ref*1.12, ref+5.0)` + rebound exemption (`cand_ref>=15, prev>=0.45*ref, min>=0.35*ref`) | **Convention + Invented guards** | **Prescription (`+1` strain pt)** | Buist et al. (2008 GRONORUN RCT): 10% rule gave no injury reduction (20.8% vs 20.3%, p=0.90). Nielsen et al. (2014): 10–30% 2-week jumps did not increase risk vs `<10%`; only **`>30%` over 2 weeks** raised risk. **Frandsen et al. (2025, N=5,205 *BJSM*)**: no link between week-to-week ratio and injury; injury risk was driven by **single-session spikes `>10%` above the 30-day longest run** (HRR 1.64 for +10–30%, 2.28 for >+100%). | **3.1:** Dedicated prescription issue (`ready-for-human`): (a) replace noisy rolling 7d-vs-prev-7d with 2-week / calendar-week comparison + low-volume floor (`20–25 km/wk`) or 20–30% 2-week cap; (b) add evidence-backed **single-session long-run spike guard** (`>10–15%` above 30d max run, Frandsen 2025). |
| Adaptive deload triggers (`backend/physiology.py:compute_adaptive_deload_status()`, `selector.py`) | `streak >= 4` of ANY of `HRV Z <= -0.8`, `RHR Z >= +0.8`, `HRV CV >= 10%`, `ACWR >= 1.35`, `sleep < 5.5h` | **Invented** | **Prescription (blocks all quality & long runs)** | Fired 28.8% of HRV window. `-0.8` on 2× shrunk SD is `~ -0.40 SD_daily` (inside Plews/Buchheit `±0.5 SD` normal noise), ORed with broken raw HRV CV & contested ACWR. | **3.2:** Dedicated prescription issue (`ready-for-human`): align triggers with fixed `ln(RMSSD)` SWC & daily readiness thresholds, remove `ACWR >= 1.35` from streak, require multi-signal or true-threshold persistence, expose streak length as config. |
| Macrocycle silent ramp clamp (`backend/season.py` / `backend/allowance.py` (superseded by ADR-0012)) | `min(0.08, cfg.max_volume_ramp_pct)`, clamped `[0.05, 0.085]` | **Invented** | Planning | Silently ignores configured `max_volume_ramp_pct > 8.5%`. | **3.3:** Honor `cfg.max_volume_ramp_pct` or expose separate `macrocycle_ramp_pct` config (`ready-for-agent`). |
| Deload detection & B-race/qualifier multipliers (`backend/season.py` (`POST_RACE_SHARES_BY_WEEKS`, `TAPER_SHARES`)) | `45–85%` of prior 2w mean; multipliers `0.72, 0.78, 0.45, 0.55, 0.62, 0.68, 0.92` | **Invented** | Planning | Coaching heuristics; acceptable as conservative taper/recovery margins (Q5). | **3.4:** Document as planning heuristics. |
| Compliance auto-throttle (`backend/physiology.py:compute_compliance_summary()`) | `avg_compliance_14d < 75%` or `easy_creep_pct_14d > 15%` (`>=3` scored runs); HR proxy `+2/+6 bpm` → `16%/25%` | **Invented** | Planning (holds mileage flat unless `warn_only`) | Concept echoes polarized easy-day discipline; exact `75% / 15%` cutoffs are invented. | **3.5:** Document as coaching heuristic; expose `75% / 15%` as config (`ready-for-human`). |

---

## Model 4 — **Heat Stress** & **Heat Acclimation**

> _Contradicts [ADR-0001](../adr/0001-heat-acclimation-kinetics-and-dampening.md) (**Heat Acclimation** kinetics and pace-penalty dampening), worth reopening because (a) anchoring `0% HA` to the warm-climate-shifted Hadley curve double-counts adaptation once dampening is applied (resolved by Q7), (b) the `45%` dampening cap is not supported by the cited Daanen 2018 / Tyler 2016 papers, and (c) `average_temp` fallback feeds body-heat-biased wrist temperatures into **Heat Acclimation**._

### Empirical Check on Gqeberha Runs (Q17 — Open-Meteo Archive `2024-02-01 → 2026-12-05`, N = 357 outdoor runs)

- **Wrist sensor vs ambient temperature:** `average_weather_temp` is `None` on **358/358** runs; Garmin's wrist `average_temp` exceeds true ambient `temperature_2m` by **`+5.4 °C` median (`+5.6 °C` mean; p10 `+3.3 °C`, p90 `+8.7 °C`)**.
  - **Heat Acclimation distortion:** Winter `2025-07-04` = **59.0% `PARTIAL`** (watch) vs **3.1% `UNACCLIMATED`** (ambient); Spring `2026-11-20` = **86.0% `ACCLIMATED`** (watch) vs **21.5% `BUILDING`** (ambient).
- **N=1 detrended Efficiency Factor vs true ambient `T + DP` (`N = 292` steady runs `>= 25 min`, relative to ±30d peer median):**
  - `T+DP < 25 °C` (`<=109 °F`, n=33): mean ΔEF `+0.98%`
  - `T+DP 25–32 °C` (`109–122 °F`, n=77): mean ΔEF `+1.05%` (median `+0.47%`)
  - `T+DP 32–39 °C` (`122–134 °F`, n=111): mean ΔEF `+1.11%` (median `+0.51%`)
  - **`T+DP >= 39 °C` (`>=134 °F`, n=69): median ΔEF `−1.42%`, mean ΔEF `−1.89%`** (slope `−0.174%` EF per `+1 °C` above `25 °C`).
  - At `T+DP = 42 °C` (`140 °F`), **true Hadley** (`3.0%` unacclimated → `~1.8–2.3%` partially acclimated) aligns with empirical `−1.9%`, whereas the shifted curve + 45% dampening double-counts down to `1.34%`.
- **ACSM WBGT (shade estimate via Stull 2011) across 357 runs:** `GREEN (<18.3 °C)` = **226 (63.3%)**, `MODERATE (18.3–22.2 °C)` = **121 (33.9%)**, `YELLOW (22.3–25.6 °C)` = **10 (2.8%)**, `RED/BLACK` = **0** (sunny outdoor WBGT adds ~1–3 °C solar load). Empirically validates **Q7**.

### Constants & Formulas

| Item & Location | Value / Behavior | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| **Heat Acclimation** decay rate (`backend/physiology.py:compute_heat_acclimation()`) | `-2.5%/day` | Literature | Prescription | Daanen, Racinais & Périard (2018): ~2.5%/day loss in HR and core temperature adaptations. | Keep. |
| Keeping HR fallback & hydration/sodium un-dampened (`docs/adr/0001-*.md`) | Anchored to raw **Heat Stress** | Literature | Safety | Racinais et al. (2015) & Tyler et al. (2016): acclimated athletes sweat earlier and more. | Keep. |
| Target Q7 risk bands: ACSM WBGT (`<18.3 / 18.3–22.2 / 22.3–25.6 / 25.7–27.8 / >=27.8 °C`) + Stull (2011) / Lemke & Kjellstrom (2012) | Target design (not yet implemented) | Literature | Safety & Display | Armstrong et al. (2007), Roberts et al. (2023), Stull (2011), Lemke & Kjellstrom (2012). | Implement under Q7 issue (4.2). |
| Watch-sensor `average_temp` + hardcoded `dew_point_c = 10.0` fallback (`backend/intervals_client.py:parse_intervals_activity()`, `backend/physiology.py:compute_heat_acclimation()`) | `+5.4 °C` median bias fed into **Heat Acclimation** & `heat_adj_ef` | **Bug** | **Prescription & Display** | Empirically verified on 357 Gqeberha runs vs Open-Meteo archive. | **4.1:** Dedicated prescription issue (`ready-for-human`): never feed wrist `average_temp` into **Heat Acclimation** / `heat_adj_ef`; backfill ambient `T` & `DP` from Open-Meteo archive (or require true weather metadata) and treat missing weather as `None`. |
| Shifted Hadley curve (`<=32 °C` / `122 °F` = 0%) + double-count (`backend/weather.py:compute_heat_adjustment()`, `ADR-0001`) | Shifted `+22 °F` vs Hadley; docstring calls it *"Evidence-based"* | **Mis-cited + Double-count** | **Prescription & Safety** | True Hadley starts at `100 °F` (`20 °C` sum) and is a coaching convention. Ely et al. (2007) show marathon slowdown begins around ~10–15 °C WBGT. | **4.2:** Dedicated prescription issue (`ready-for-human`, supersedes ADR-0001): switch pace slowdown to **true Hadley thresholds** dampened by **Heat Acclimation**, and switch warning levels to **ACSM WBGT risk bands** estimated from `T + DP` (Q7). |
| `45%` max **Heat Acclimation** dampening cap (`backend/weather.py:compute_heat_adjustment()`, `physiology.py:compute_heat_acclimation()`, `ADR-0003`) | `0.45 * (ha / 100)` | **Mis-cited / Invented** | Prescription | Daanen (2018) & Tyler (2016) do not derive a 45% reduction of Hadley pace penalty. | **4.3:** Keep as configurable heuristic (`max_heat_dampening_pct`) once paired with unshifted Hadley; remove mis-citation to Daanen/Tyler (bundle with 4.2). |
| **Heat Acclimation** induction multipliers & thresholds (`backend/physiology.py:compute_heat_acclimation()`) | `>=30m`, `h_sum>=34°C` or `T>=22&sum>=32°C`; `+10%*dur_f*{0.6,1.0,1.15}`, cap `15%/d`, 3d grace | **Invented parameterization** | Prescription | Overall timescale (~7–14d of 60–90m exposures) matches Racinais (2015) / Tyler (2016) / Daanen (2018); exact multipliers are invented. | **4.4:** Document as heuristic parameterization; re-anchor **Heat Exposure** cutoff to WBGT / unshifted Hadley under Q7 (bundle with 4.2). |
| Full continuous penalty on Z4–Z5 intervals + `heat_hr_fallback_threshold_c = 45.0` (`backend/planner.py:build_structured_workout()`, `config.py:EngineConfig.heat_hr_fallback_wbgt_c`) | 100% penalty on intervals; HR fallback at `T+DP > 45 °C` | **Convention deviation / Invented** | Prescription & Safety | Hadley explicitly recommends **50%** of continuous slowdown on interval repeats. `45 °C` cutoff is heuristic (already configurable). | **4.5:** Consider `0.5×` penalty on short intervals and aligning HR fallback to ACSM WBGT (e.g., `>= 25.6 °C` Red band) under Q7 (bundle with 4.2). |
| **Condition Advisory** wind/rain cutoffs (`backend/weather.py:evaluate_condition_advisory()`) | Rain `>=0.5 mm/h` or `>=60%`; Heavy `>=2.5 mm/h` or (`>=80%` & `>=1.0 mm/h`) or WMO `>=95`; Wind `>=28 / 40 km/h` | **Invented** (WMO `>=95` standard) | Display-only | Operational heuristics; non-destructive. | **4.6:** Keep and document as operational heuristics. |

---

## Model 5 — Strength Neuromuscular Threshold

**Empirical check (`N = 78` strength sessions):** **78/78 (100%)** classified as lower-body strength (names are generic `"Strength"` / `"* Weight Training"` `>= 25 min`); only **1/78** had an RPE logged (others defaulted to `RPE=6.0`, median NM load `58.2`). Fired `heavy_strength_yesterday` **58× full history / 16× HRV window (10.3%)**.

| Item & Location | Value / Behavior | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| 24h protection of quality runs after heavy lower-body resistance training (`backend/planner.py:evaluate_daily_gates()`) | `+1` strain point before quality runs | Literature (concept) | Prescription | Doma, Deakin & Bentley (2017): single bouts of lower-body resistance training impair running economy/performance for 24–48h. | Keep concept. |
| Strength NM load formula & dynamic threshold (`backend/sanitizer.py` / `backend/physiology.py` (now 24h boolean strength check)) | `dur * 0.75 * clamp(rpe/6,0.6,1.6) * {1.25,0.35}`; threshold `0.85 * median(90d)` clamped `[18, 75]`, fallback `30.0` | **Invented + N=1-calibratable** | Prescription | Without RPE, NM load collapses to `0.9375 * duration`; numeric weights and `0.85 * median` are invented. | **5.1:** Document as heuristic; expose threshold/multiplier or opt-out toggle (`ready-for-human`). |
| Generic `"Strength"` `>= 25 min` defaults to lower-body (`backend/sanitizer.py:is_lower_body_strength_session()`) | Untagged strength `>=25m` → `is_lower_body_strength = True` | **Invented heuristic** | Prescription | Classified 78/78 sessions as lower-body regardless of actual body split; Doma (2017) impairment is lower-body specific. | **5.2:** Document keyword rule (`upper`/`core` excludes) or add `assume_generic_strength_is_lower_body` config (`ready-for-human`). |

---

## Model 6 — Critical Speed / D′, LTHR & Training Zones

**Empirical check:**
- **CS / D′ (with `pace_curves.json`):** `HYPERBOLIC_2P` → `CS = 5:00/km (3.335 m/s)`, **`D' = 93.7 m`** from `2.6 min` (`365d` decayed `0.973`), `6.2 min` (`90d` undecayed `1.0`), `15.2 min` (`365d` decayed `0.973`). Activities-only fallback gave `5:21/km`, `D' = 180.0 m`.
- **LTHR:** Intervals.icu profile = **`178 bpm`** (`MaxHR 202`, `RHR 53`); AdaptRun auto-LTHR = **`180 bpm`** (`+2 bpm`).

| Item & Location | Value / Behavior | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| 2-parameter hyperbolic model `D(t) = CS·t + D'` (`backend/physiology.py:fit_critical_speed_model()`) | OLS fit across 2.5–35 min efforts | Literature | Prescription & Display | Hughson, Orok & Staudt (1984); Poole et al. (2016); Jones & Vanhatalo (2017). | Keep core model; fix point selection (6.1). |
| Friel LTHR 5-zone HR boundaries (`backend/hr_zones.py:build_zones_for_model()`) | `84 / 89 / 94 / 99%` LTHR | Convention | Prescription | Matches Joe Friel running LTHR zones (`<85 / 85–89 / 90–94 / 95–99 / 100%+`). | Keep. |
| Karvonen `%HRR` & `%MaxHR` zone models (`backend/hr_zones.py:build_zones_for_model()`) | `RHR + pct*(MaxHR-RHR)`; `60/70/80/90%` | Literature (`%HRR`) / Convention (`%MaxHR`) | Prescription | Karvonen et al. (1957); Swain et al. (1994). | Keep. |
| CS bucket left-edge selection bias & mixed-window decay (`backend/physiology.py:fit_critical_speed_model()`) | Picks `max(eff_speed_ms)` in `[2.5–6]`, `(6–15)`, `[15–35]` min; mixes 90d (`age=45`) & 365d (`age=180`) curves | **Implementation flaw + Invented decay** | **Prescription (sets all pace zones & race anchor)** | Always grabbed bucket left edges (`2.6 / 6.2 / 15.2 min`), ignoring 20–30 min efforts, and mixed two decays on one curve → artificially low `D' = 93.7 m` (typical ~150–250 m; Jones & Vanhatalo 2017). | **6.1:** Dedicated prescription issue (`ready-for-human`): fit CS/D′ within a single consistent window (`90d` first, fallback `365d`) across multiple points spanning 3–20+ min rather than `max(speed)` per bucket. |
| CS fitting guardrails & fallbacks (`backend/physiology.py:fit_critical_speed_model()`) | Decay `0.0003/d` (floor `0.88`); ratio `<=1.55×`; 2-pt `D'` cap `320 m` (3-pt `500 m`); `R^2>=0.98`; fallback `0.98 * best_long` (no `0.85 * short` floor); default `D'=180 m` | **Invented** | Prescription | `D'` physiological range ~100–300 m makes `320 m` reasonable; numerical fitting heuristics updated in F3. | **6.2:** Document as numerical fitting heuristics (bundle with 6.1). |
| CS-based 5-zone pace multipliers (`backend/physiology.py:estimate_lthr_and_zones()`) | `Z1: 1.28–1.45×`, `Z2: 1.15–1.27×`, `Z3: 1.06–1.14×`, `Z4: 0.98–1.05×`, `Z5: 0.86–0.97×` of CS pace | **Invented / Minor mismatch** | **Prescription** | CS sits at the heavy/severe boundary (~102–105% of LT2/MLSS; Poole 2016, Jones & Vanhatalo 2017), so `0.98×` CS pace puts top of Z4 ("Lactate Threshold") above CS into the severe domain. | **6.3:** Document as heuristic; consider shifting Z4 slightly slower (e.g., `1.00–1.07×`) or relabelling Z4 upper bound as CS (`ready-for-human`). |
| Auto-LTHR blend weights & HRR anchors (`backend/physiology.py:estimate_lthr_and_zones()`) | `45%` peak `>=20m` avg HR + `25%` median fastest 15% + `30%` `88% HRR`; floor `80% HRR` | **Invented** | Prescription (fallback only) | Accurate on athlete data (`180` vs `178 bpm`), but weights are heuristic. | **6.4:** Keep as fallback heuristic (already overridden when Intervals.icu/manual LTHR is locked); document weights. |

---

## Model 7 — GPX Grade Pacing Model (Display-Only)

Comparison of `_grade_pace_multiplier` (`backend/gpx_pacing.py:grade_pace_multiplier()`) vs Minetti et al. (2002) $C_r(i)/C_r(0)$:
- Uphills: `+3%` `1.20×` vs `1.17×` (+2.2%); `+5%` `1.36×` vs `1.30×` (+4.5%); **`+10%` `1.86×` vs `1.66×` (+12.2%)**; **`+15%` `2.50×` vs `2.06×` (+21.3%)**; **`+20%` `3.28×` vs `2.50×` (+31.1%)**.
- Downhills: `1 + 2.4g` hits the `0.92×` floor at **`−3.33%`** (flatlines `−3.3% → −8%`), then brakes to `1.018×` at `−15%` (vs Minetti metabolic `0.51×`, Strava empirical HR GAP bottoming `~0.88×` around `−9%` to `−12%`).

| Item & Location | Value / Behavior | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| Uphill curve `1 + 5.8g + 28g^2` labelled *"Simplified Minetti/GAP metabolic cost"* (`backend/gpx_pacing.py:grade_pace_multiplier()`) | 12–31% steeper than Minetti at `+10–20%` | **Mis-cited / Invented** | Display-only (split-band redistribution) | Minetti et al. (2002): $C_r(i) = 155.4i^5 - 30.4i^4 - 43.3i^3 + 46.3i^2 + 19.5i + 3.6$; Strava empirical HR GAP (2017) is shallower still. | **7.1:** Replace uphill branch with Minetti (2002) polynomial (or Strava-aligned empirical curve) per Q5 (`ready-for-agent`). |
| Downhill curve `max(0.92, 1 + 2.4g)` + braking (`backend/gpx_pacing.py:grade_pace_multiplier()`) | Flatlines `−3.3% → −8%` at `0.92×`; brakes below `−8%` | **Invented safety margin** | Display-only | Explicit quad-protection choice (valid per Q5 if not cited as Minetti metabolic cost). | **7.2:** Relabel explicitly as quad-protection pacing heuristic; smooth slope (`1 + 1.0g` reaching `0.92×` at `−8%`) (`ready-for-agent`). |
| GPX `steep_climb_extra_km` (`>=6%` → `0.35 km/100m`, cap `15%`) + 1 km net-grade averaging (`backend/gpx_pacing.py:parse_gpx_course()`, `periodization.py:predict_race_times()`) | Stacked atop `0.8 km/100m`; 1 km net grade cancels rolling hills | **Invented** | Display-only | No literature basis for `1.15 km/100m` stacked climb penalty. | **7.3:** Remove or replace with direct segment-wise Minetti energy integration over sub-km GPX segments (`ready-for-human`). |

---

## Model 8 — Race Predictor & Aerobic Efficiency (EF) Trend (Display-Only)

### Empirical Head-to-Head Validation on 11 Confirmed All-Out Races (Q11 / Q15)

Evaluated strictly causally on `race_date - 1` across `2024-02-17 → 2026-07-04` (3× 5K, 2× 10K, 3× HM, 3× Knysna Forest Marathon):

| Bucket | n | Riegel 1.06 (flat, 6w best) | Riegel 1.06 + Elev (`0.8 km/100m`) | **AdaptRun Full** | **AdaptRun Ablated** *(zero CTL/vol/Pa:Hr)* |
|---|---:|---:|---:|---:|---:|
| **All races** | 11 | 18.6 min (11.2%) | 10.2 min (10.9%) | 8.2 min (7.7%) | **7.9 min (7.7%)** |
| **5K** | 3 | **2.2 min (8.9%)** | 3.6 min (14.7%) | 3.4 min (13.5%) | 3.4 min (13.7%) |
| **10K** | 2 | 6.8 min (14.6%) | 8.8 min (18.8%) | **0.9 min (2.0%)** | 1.0 min (2.1%) |
| **HM** | 3 | **4.3 min (3.5%)** | 7.0 min (5.9%) | 9.9 min (7.9%) | 10.1 min (8.2%) |
| **Marathon (3× Knysna)** | 3 | 57.2 min (18.7%, bias −18.7%) | 20.9 min (6.8%, bias −6.8%) | 16.2 min (5.4%, bias +3.0%) | **14.8 min (4.9%, bias −3.6%)** |

- **Q11 pass/fail verdict:** Stacked durability terms **failed** — removing them lowered overall MAE (`8.2 → 7.9 min`) and Marathon MAE (`16.2 → 14.8 min`).
- **Why AdaptRun beat flat Riegel 1.06 on Marathons:** entirely due to elevation equivalence (`0.8 km/100m`, Scarf 2007) and a steeper recreational marathon exponent (`1.11` vs `1.06`, Vickers & Vertosick 2016).
- **Re-validation plan (Q15):** Re-run the causal validation script after **Knysna Head Marathon (2027-02-12)** and **Two Oceans Ultra Marathon (2027-04-04)** once race results are synced to Intervals.icu.

### Constants & Formulas

| Item & Location | Value / Behavior | Rating | Impact | Evidence / Verification | Approved Ruling |
|---|---|---|---|---|---|
| Riegel scaling & steeper marathon exponent (`1.07` HM, `1.11` Marathon) (`backend/periodization.py:predict_race_times()`) | Power-law extrapolation | Literature | Display-only | Riegel (1981); Vickers & Vertosick (2016, N=2,303). | Keep / supersede marathon adjustment with Vickers & Vertosick (8.1). |
| Linear climb equivalence `0.8 km / 100 m` (`backend/periodization.py:predict_race_times()`) | `1:8` climb-to-flat ratio | Literature / Convention | Display-only | Naismith's rule validated by Scarf (2007: `1:8` males, `1:10` females on fell courses; `1:4.4` road relays). | Keep. |
| Hyperbolic `<= 10 km` anchor `t(D) = (D - D') / CS` (`backend/periodization.py:predict_race_times()`) | 2P CS equation | Literature | Display-only | Hughson (1984), Poole (2016), Jones & Vanhatalo (2017). | Keep (benefits from 6.1 CS fix). |
| Efficiency Factor `EF = speed (m/min) / avg_hr` (`backend/physiology.py:compute_aerobic_efficiency_trend()`) | Aerobic efficiency | Convention | Display-only | Joe Friel / TrainingPeaks convention. | Keep. |
| Stacked durability coefficients & clamps (`backend/periodization.py:predict_race_times()`) | `(ctl-50)*0.0005`, `(pahr-4.0)*0.009`, `(55-km)*0.0008` + clamps & `ctl*1.4/1.5` | **Invented (Failed Q11)** | Display-only | Failed Q11 ablation (`8.2 → 7.9m` overall, `16.2 → 14.8m` Marathon). | **8.1:** **Replace with the published Vickers & Vertosick (2016, `10.1186/s13102-016-0052-y`, Additional File 1) regression equation** (1-race + weekly mileage velocity model / 2-race + weekly mileage exponent model) (`ready-for-human`). |
| Asymmetric road-downhill (`0.25`), eccentric fade (`0.35`), trail (`1.04×`), ultra exponent (`1.12 + up to 0.075`) (`backend/periodization.py:predict_race_times()`) | Hardcoded ultra & trail modifiers | **Invented** | Display-only | Unvalidated (no ultra races in history yet). | **8.2:** Keep labelled as unvalidated heuristics; re-test after Feb & Apr 2027 races (`ready-for-human`). |
| Race pacing plan half-splits & HR ceilings (`backend/periodization.py:build_race_pacing_plan()`) | `±1–2.5%` splits, `Z2_max / Z3 / Z4_min` HR ceilings | **Invented** | Display-only | Coaching heuristics. | **8.3:** Document as coaching heuristics. |
| EF Trend gating & `±1.5%` threshold (`backend/physiology.py:compute_aerobic_efficiency_trend()`) | `>=25m`, `Z2_min-5..Z2_max+3`, `>=3` runs/half, `±1.5%` | **Invented** | Display-only | Display signal-to-noise heuristic. | **8.4:** Document as display heuristic. |
| `_heat_adjust_ef` (`backend/physiology.py:_heat_adjust_ef()`) | Uses shifted Hadley + wrist-sensor `temp_c` + `dp=10 °C` | **Corrupted by 4.1 & 4.2** | Display-only | Inherits `+5.4 °C` watch-sensor bias and shifted curve. | **8.5:** Resolves automatically with 4.1 & 4.2; cross-link in Model 8 issue. |

---

## Proposed GitHub Issues Plan (Q8 & Q14 — Historical; Superseded by ADR-0003..0012 & Dec 2026 Remediations)

> [!NOTE]
> The issue table below is preserved as the original `2026-12-06` audit snapshot. Its safety, readiness, heat, Critical Speed, GPX, and race-predictor items (`S1–S11`, `M1–M8`) have since been addressed or superseded by [ADR-0003](../adr/0003-true-hadley-wbgt-heat-model.md) (solar outdoor WBGT), [ADR-0004](../adr/0004-probabilistic-injury-risk-model.md) (Overload Risk Index & weekly caps), [ADR-0008](../adr/0008-need-triggered-recovery-replaces-3-1-cycle.md), [ADR-0010](../adr/0010-shared-post-race-recovery-and-hard-session-hold.md), [ADR-0012](../adr/0012-daily-load-allowance-replaces-weekly-targets.md), and the 2026-12-25/26 remediation passes. Treat the rows below as historical provenance rather than an open backlog.

Per **Q8** (one checklist issue per model **plus** a dedicated issue for each item touching daily prescription or a safety gate) and **Q14** (created only after sign-off of this report):

### Dedicated Safety & Prescription Issues

| # | Proposed Title | Label | Audit Items |
|---|---|---|---|
| **S1** | `fix(wellness): Intervals.icu injury=1 ("None") and sickness=1 falsely trigger hard RED break and Return-to-Run Gate` | `ready-for-agent` | 2.1 |
| **S2** | `fix(readiness): compute HRV CV% on ln(RMSSD) instead of raw RMSSD` | `ready-for-human` | 2.2 |
| **S3** | `feat(readiness): migrate HRV Z-score to ln(RMSSD) vs 60d daily SD (Plews/Buchheit SWC)` | `ready-for-human` | 2.3 |
| **S4** | `refactor(readiness): remove Systemic ACWR as a hard RED rest override` | `ready-for-human` | 2.4 |
| **S5** | `refactor(readiness): review invented Mechanical/Vert/Loss ACWR weights, floors, and blocking gates` | `ready-for-human` | 2.5 |
| **S6** | `feat(load): replace noisy rolling 7d volume-ramp cap and add Frandsen (2025) single-session long-run spike guard` | `ready-for-human` | 3.1 |
| **S7** | `fix(readiness): recalibrate Adaptive Deload 4-day streak triggers (remove ACWR and -0.8 sub-SWC noise)` | `ready-for-human` | 3.2 |
| **S8** | `fix(heat): stop feeding Garmin wrist average_temp and hardcoded 10°C dew point into Heat Acclimation and heat_adj_ef` | `ready-for-human` | 4.1, 8.5 |
| **S9** | `feat(heat): switch Heat Stress pace penalty to true Hadley + Heat Acclimation dampening and warnings to ACSM WBGT (supersedes ADR-0001)` | `ready-for-human` | 4.2, 4.3, 4.4, 4.5 |
| **S10** | `refactor(planner): decouple daily workout duration/rep scaling from multi-sport CTL cutoffs` | `ready-for-human` | 1.4 |
| **S11** | `fix(cs): eliminate Critical Speed bucket left-edge selection bias and mixed-window decay distortion` | `ready-for-human` | 6.1, 6.2 |

### Per-Model Audit Checklist Issues

| # | Proposed Title | Label | Audit Items |
|---|---|---|---|
| **M1** | `docs(audit): Model 1 — Banister / Coggan PMC CTL/ATL/TSB constants checklist` | `ready-for-agent` | 1.1, 1.2, 1.3, 1.5 *(links S10)* |
| **M2** | `docs(audit): Model 2 — HRV, RHR, Sleep, Cardiac Cost, Strain & RTR constants checklist` | `ready-for-human` | 2.6, 2.7, 2.8, 2.9 *(links S1–S5)* |
| **M3** | `docs(audit): Model 3 — Volume-ramp, macrocycle ramp clamp, deload & compliance throttle checklist` | `ready-for-agent` | 3.3, 3.4, 3.5 *(links S6, S7)* |
| **M4** | `docs(audit): Model 4 — Heat Stress, Heat Acclimation & Condition Advisory checklist` | `ready-for-human` | 4.6 *(links S8, S9)* |
| **M5** | `docs(audit): Model 5 — Strength neuromuscular load & generic lower-body classification checklist` | `ready-for-human` | 5.1, 5.2 |
| **M6** | `docs(audit): Model 6 — Critical Speed pace zones & Auto-LTHR fallback checklist` | `ready-for-human` | 6.3, 6.4 *(links S11)* |
| **M7** | `refactor(gpx): replace mis-cited Minetti uphill curve, smooth quad-protection downhill, and remove stacked steep_climb_extra_km` | `ready-for-agent` | 7.1, 7.2, 7.3 |
| **M8** | `feat(race-predictor): replace failed durability terms with Vickers & Vertosick (2016) regression and track EF/ultra heuristics` | `ready-for-human` | 8.1, 8.2, 8.3, 8.4, 8.5 |

---

## Verified Bibliography (Q10)

All citations verified against primary bibliographic records/abstracts via web search (`abstract-only` where full PDF was not read):

1. **Armstrong, L. E., Casa, D. J., Millard-Stafford, M., Moran, D. S., Pyne, S. W., & Roberts, W. O. (2007).** American College of Sports Medicine position stand: Exertional heat illness during training and competition. *Medicine & Science in Sports & Exercise*, 39(3), 556–572. [DOI: 10.1249/MSS.0b013e31802fa199](https://doi.org/10.1249/MSS.0b013e31802fa199) *(abstract-only)*
2. **Banister, E. W., Calvert, T. W., Savage, M. V., & Bach, T. M. (1975).** A systems model of training for athletic performance. *Australian Journal of Sports Medicine*, 7(3), 57–61. *(abstract-only)*
3. **Buchheit, M. (2014).** Monitoring training status with HR measures: do all roads lead to Rome? *Frontiers in Physiology*, 5, 73. [DOI: 10.3389/fphys.2014.00073](https://doi.org/10.3389/fphys.2014.00073) *(abstract-only)*
4. **Buist, I., Bredeweg, S. W., van Mechelen, W., Lemmink, K. A. P. M., Pepping, G.-J., & Diercks, R. L. (2008).** No effect of a graded training program on the number of running-related injuries in novice runners: a randomized controlled trial (GRONORUN). *American Journal of Sports Medicine*, 36(1), 33–39. [DOI: 10.1177/0363546507307505](https://doi.org/10.1177/0363546507307505) *(abstract-only)*
5. **Busso, T. (2003).** Variable dose-response relationship between exercise training and performance. *Medicine & Science in Sports & Exercise*, 35(7), 1188–1195. [DOI: 10.1249/01.MSS.0000074465.13621.37](https://doi.org/10.1249/01.MSS.0000074465.13621.37) *(abstract-only)*
6. **Calvert, T. W., Banister, E. W., Savage, M. V., & Bach, T. M. (1976).** A systems model of the effects of training on physical performance. *IEEE Transactions on Systems, Man, and Cybernetics*, SMC-6(2), 94–102. [DOI: 10.1109/TSMC.1976.5409179](https://doi.org/10.1109/TSMC.1976.5409179) *(abstract-only)*
7. **Clarke, D. C., & Skiba, P. F. (2013).** Rationale and resources for teaching the mathematical modeling of athletic training and performance. *Advances in Physiology Education*, 37(2), 134–152. [DOI: 10.1152/advan.00078.2011](https://doi.org/10.1152/advan.00078.2011) *(abstract-only)*
8. **Daanen, H. A. M., Racinais, S., & Périard, J. D. (2018).** Heat acclimation decay and re-induction: a systematic review and meta-analysis. *Sports Medicine*, 48(2), 409–430. [DOI: 10.1007/s40279-017-0808-x](https://doi.org/10.1007/s40279-017-0808-x) *(abstract-only)*
9. **Doma, K., Deakin, G. B., & Bentley, D. J. (2017).** Implications of impaired endurance performance following single bouts of resistance training: an alternate concurrent training perspective. *Sports Medicine*, 47(11), 2187–2200. [DOI: 10.1007/s40279-017-0758-3](https://doi.org/10.1007/s40279-017-0758-3) *(abstract-only)*
10. **Ely, M. R., Cheuvront, S. N., Roberts, W. O., & Montain, S. J. (2007).** Impact of weather on marathon-running performance. *Medicine & Science in Sports & Exercise*, 39(3), 487–493. [DOI: 10.1249/mss.0b013e31802d3aba](https://doi.org/10.1249/mss.0b013e31802d3aba) *(abstract-only)*
11. **Flatt, A. A., & Esco, M. R. (2015).** Smartphone-derived heart-rate variability and training load in a women's soccer team. *International Journal of Sports Physiology and Performance*, 10(8), 994–1000. [DOI: 10.1123/ijspp.2014-0556](https://doi.org/10.1123/ijspp.2014-0556) *(abstract-only)*
12. **Flatt, A. A., & Esco, M. R. (2016).** Evaluating individual training adaptation with smartphone-derived heart rate variability in a collegiate female soccer team. *Journal of Strength and Conditioning Research*, 30(2), 378–385. [DOI: 10.1519/JSC.0000000000001273](https://doi.org/10.1519/JSC.0000000000001273) *(abstract-only)*
13. **Frandsen, J. S. B., Hulme, A., Parner, E. T., et al. (2025).** How much running is too much? Identifying high-risk running sessions in a 5200-person cohort study. *British Journal of Sports Medicine*, 59(17), 1203–1210. [DOI: 10.1136/bjsports-2024-109380](https://doi.org/10.1136/bjsports-2024-109380) *(abstract-only)*
14. **Gabbett, T. J. (2016).** The training—injury prevention paradox: should athletes be training smarter and harder? *British Journal of Sports Medicine*, 50(5), 273–280. [DOI: 10.1136/bjsports-2015-095788](https://doi.org/10.1136/bjsports-2015-095788) *(abstract-only)*
15. **Hellard, P., Avalos, M., Lacoste, L., Barale, F., Chatard, J.-C., & Millet, G. P. (2006).** Assessing the limitations of the Banister model in monitoring training. *Journal of Sports Sciences*, 24(5), 509–520. [DOI: 10.1080/02640410500244697](https://doi.org/10.1080/02640410500244697) *(abstract-only)*
16. **Hughson, R. L., Orok, C. J., & Staudt, L. E. (1984).** A high velocity treadmill running test to assess endurance running potential. *International Journal of Sports Medicine*, 5(1), 23–25. [DOI: 10.1055/s-2008-1025875](https://doi.org/10.1055/s-2008-1025875) *(abstract-only)*
17. **Impellizzeri, F. M., Tenan, M. S., Kempton, T., Novak, A., & Coutts, A. J. (2020).** Acute:chronic workload ratio: conceptual issues and fundamental pitfalls. *International Journal of Sports Physiology and Performance*, 15(6), 907–913. [DOI: 10.1123/ijspp.2019-0864](https://doi.org/10.1123/ijspp.2019-0864) *(abstract-only)*
18. **Jones, A. M., & Vanhatalo, A. (2017).** The 'critical power' concept: applications to sports performance with a focus on intermittent high-intensity exercise. *Sports Medicine*, 47(Suppl 1), 65–78. [DOI: 10.1007/s40279-017-0688-0](https://doi.org/10.1007/s40279-017-0688-0) *(abstract-only)*
19. **Karvonen, M. J., Kentala, E., & Mustala, O. (1957).** The effects of training on heart rate: a longitudinal study. *Annales Medicinae Experimentalis et Biologiae Fenniae*, 35(3), 307–315. PMID: `13470504` *(abstract-only)*
20. **Lemke, B., & Kjellstrom, T. (2012).** Calculating workplace WBGT from meteorological data: a tool for climate change assessment. *Industrial Health*, 50(4), 267–278. [DOI: 10.2486/indhealth.MS1352](https://doi.org/10.2486/indhealth.MS1352) *(abstract-only)*
21. **Lolli, L., Batterham, A. M., Hawkins, R., et al. (2019).** Mathematical coupling causes spurious correlation within the conventional acute-to-chronic workload ratio calculations. *British Journal of Sports Medicine*, 53(15), 921–922. [DOI: 10.1136/bjsports-2017-098110](https://doi.org/10.1136/bjsports-2017-098110) *(abstract-only)*
22. **Milewski, M. D., Skaggs, D. L., Bishop, G. A., et al. (2014).** Chronic lack of sleep is associated with increased sports injuries in adolescent athletes. *Journal of Pediatric Orthopaedics*, 34(2), 129–133. [DOI: 10.1097/BPO.0000000000000151](https://doi.org/10.1097/BPO.0000000000000151) *(abstract-only)*
23. **Minetti, A. E., Moia, C., Roi, G. S., Susta, D., & Ferretti, G. (2002).** Energy cost of walking and running at extreme uphill and downhill slopes. *Journal of Applied Physiology*, 93(3), 1039–1046. [DOI: 10.1152/japplphysiol.01177.2001](https://doi.org/10.1152/japplphysiol.01177.2001) *(abstract-only)*
24. **Morton, R. H., Fitz-Clarke, J. R., & Banister, E. W. (1990).** Modeling human performance in running. *Journal of Applied Physiology*, 69(3), 1171–1177. [DOI: 10.1152/jappl.1990.69.3.1171](https://doi.org/10.1152/jappl.1990.69.3.1171) *(abstract-only)*
25. **Nielsen, R. Ø., Parner, E. T., Nohr, E. A., Sørensen, H., Lind, M., & Rasmussen, S. (2014).** Excessive progression in weekly running distance and risk of running-related injuries: an association which varies according to type of injury. *Journal of Orthopaedic & Sports Physical Therapy*, 44(10), 739–747. [DOI: 10.2519/jospt.2014.5164](https://doi.org/10.2519/jospt.2014.5164) *(abstract-only)*
26. **Plews, D. J., Laursen, P. B., Stanley, J., Kilding, A. E., & Buchheit, M. (2013).** Training adaptation and heart rate variability in elite endurance athletes: opening the door to effective monitoring. *Sports Medicine*, 43(9), 773–781. [DOI: 10.1007/s40279-013-0071-8](https://doi.org/10.1007/s40279-013-0071-8) *(abstract-only)*
27. **Poole, D. C., Burnley, M., Vanhatalo, A., Rossiter, H. B., & Jones, A. M. (2016).** Critical power: an important fatigue threshold in exercise physiology. *Medicine & Science in Sports & Exercise*, 48(11), 2320–2334. [DOI: 10.1249/MSS.0000000000000939](https://doi.org/10.1249/MSS.0000000000000939) *(abstract-only)*
28. **Racinais, S., Alonso, J. M., Coutts, A. J., et al. (2015).** Consensus recommendations on training and competing in the heat. *British Journal of Sports Medicine*, 49(18), 1164–1173. [DOI: 10.1136/bjsports-2015-094915](https://doi.org/10.1136/bjsports-2015-094915) *(abstract-only)*
29. **Riegel, P. S. (1981).** Athletic records and human endurance. *American Scientist*, 69(3), 285–290. *(abstract-only)*
30. **Roberts, W. O., Armstrong, L. E., Sawka, M. N., Yeargin, S. W., Heled, Y., & O'Connor, F. G. (2023).** ACSM expert consensus statement on exertional heat illness: recognition, management, and return to activity. *Current Sports Medicine Reports*, 22(4), 134–149. [DOI: 10.1249/JSR.0000000000001058](https://doi.org/10.1249/JSR.0000000000001058) *(abstract-only)*
31. **Scarf, P. (2007).** Route choice in mountain navigation, Naismith's rule, and the equivalence of distance and climb. *Journal of Sports Sciences*, 25(6), 719–726. [DOI: 10.1080/02640410600874906](https://doi.org/10.1080/02640410600874906) *(abstract-only)*
32. **Stull, R. (2011).** Wet-bulb temperature from relative humidity and air temperature. *Journal of Applied Meteorology and Climatology*, 50(11), 2267–2269. [DOI: 10.1175/JAMC-D-11-0143.1](https://doi.org/10.1175/JAMC-D-11-0143.1) *(abstract-only)*
33. **Swain, D. P., Abernathy, K. S., Smith, C. S., Lee, S. J., & Bunn, S. A. (1994).** Target heart rates for the development of cardiorespiratory fitness. *Medicine & Science in Sports & Exercise*, 26(1), 112–116. [DOI: 10.1249/00005768-199401000-00019](https://doi.org/10.1249/00005768-199401000-00019) *(abstract-only)*
34. **Tyler, C. J., Reeve, T., Hodges, G. J., & Cheung, S. S. (2016).** The effects of heat adaptation on physiology, perception and exercise performance in the heat: a meta-analysis. *Sports Medicine*, 46(11), 1699–1724. [DOI: 10.1007/s40279-016-0538-5](https://doi.org/10.1007/s40279-016-0538-5) *(abstract-only)*
35. **Vickers, A. J., & Vertosick, E. A. (2016).** An empirical study of race times in recreational endurance runners. *BMC Sports Science, Medicine and Rehabilitation*, 8, 26. [DOI: 10.1186/s13102-016-0052-y](https://doi.org/10.1186/s13102-016-0052-y) *(abstract-only)*
36. **Walsh, N. P., Halson, S. L., Sargent, C., et al. (2021).** Sleep and the athlete: narrative review and 2021 expert consensus recommendations. *British Journal of Sports Medicine*, 55(7), 356–368. [DOI: 10.1136/bjsports-2020-102025](https://doi.org/10.1136/bjsports-2020-102025) *(abstract-only)*
37. **Williams, S., West, S., Cross, M. J., & Stokes, K. A. (2017).** Better way to determine the acute:chronic workload ratio? *British Journal of Sports Medicine*, 51(3), 209–210. [DOI: 10.1136/bjsports-2016-096589](https://doi.org/10.1136/bjsports-2016-096589) *(abstract-only)*
