# Data-Driven LTHR and Heart Rate Zones — Design Document

> [!NOTE]
> **Implementation update (2026-12-28):** The live implementation in `backend/hr_zones.py`, `backend/physiology.py`, and `frontend/js/hr_zones.js` supersedes early design details below: (1) **3-Domain / 5-Zone Carving**: Zones anchor strictly on the two physiological turnpoints (`D1 Moderate <= LT1`, `D2 Heavy LT1–LT2`, `D3 Severe > LT2`), bisecting Domain 2 evenly (`Z3` lower half, `Z4` upper half up to `LT2`, replacing the legacy `0.35` split), tagging every zone dict with `domain` / `domain_name`, and unifying the minimum LT1–LT2 gap clamp to `MIN_LT1_LT2_GAP_BPM` (`7`); (2) **Pa:Hr Decoupling & LT1 Window**: `compute_stream_pa_hr_decoupling` trims `600 s` warmup / `180 s` cooldown, rejects internal pauses `> 120 s`, 60s-smoothed GAP CV `> 18%`, positive splits `> +4%`, or collapse `< -15%`, and reports half-split GAP EF ratio (`EF_RATIO`); `estimate_candidate_lt1` rejects non-steady workout names, tightens the stream elevation cap to `30 m/km`, prefers a 90d primary window when `>= 5` clean runs exist (180d fallback, then Tier 2A/2B), solves Theil-Sen `Pa:Hr(HR) = 5.0%` with bracket-edge fallback when well-conditioned, and raises the downward LT1 proposal cap to `10 bpm` (still propose-and-confirm); (3) **LT2 & Sustained Max HR**: Fresh 90d maximal efforts always take Tier-2 precedence without 365d veto, stream-backed CS maximality uses peak GAP speed over `dur_sec <= 1800 s`, and `compute_sustained_max_hr` enforces a 365d lookback and `>=` tie precedence for empirical peaks; (4) **GAP-Stream CS & Contiguous Two-Anchor Pace Zones**: `fit_critical_speed_model` cascades `90d -> 180d -> 365d` using GAP stream efforts (`180–1800 s`), upper concave hull in `(t, d)`, `d(t) = CS*t + D'` OLS (`SE(CS) <= 3%`, `r2_vt >= 0.70`, separate `d_prime_reliable`), and `D'=180m` prior subtraction fallback; `estimate_lthr_and_zones` derives contiguous pace bands from `v_LT2 = 0.96 * CS` and empirical `v_LT1` (`0.80 * v_LT2` cold-start fallback).

AdaptRun will replace its current single-threshold heuristic blend and upstream profile overwrite with an N=1 empirical two-threshold heart rate engine (`EMPIRICAL_LT1_LT2`) that derives both **LT1** (aerobic threshold, Z2 ceiling) and **LT2** (lactate threshold / LTHR, Z4 ceiling) from the athlete's own Intervals.icu **HR Curves** and locally cached per-activity HR/velocity/grade streams. Active zones will carve the 5 training zones around those two personal thresholds (keeping Z4 as a tight ~35% upper band up to **LT2**), derive Max HR from sustained `>= 15s` peaks rather than single-second optical spikes, gate **LT1** estimation to cool/moderate (`WBGT < 22.3°C`) steady `>= 45m` runs using internally computed **Pa:Hr Decoupling**, surface meaningful shifts (`>= 2 bpm`) through a propose-and-confirm diff card with supporting anchor runs, optionally push confirmed **LT2** and custom 5-zone boundaries back to Intervals.icu `sportSettings`, and offer confidence-triggered opt-in calibration test swaps when anchors go stale or unbracketed.

## Terms

- **LT1**: The lower aerobic lactate turnpoint marking the ceiling of easy aerobic running (top of Z2), where blood lactate first rises sustainably above resting baseline. _Avoid_: fat burn zone, aerobic zone.
- **LT2**: The upper lactate threshold heart rate (LTHR / maximal lactate steady state, top of Z4) above which blood lactate accumulates continuously. _Avoid_: anaerobic threshold, max sustainable HR.
- **HR Curve**: An athlete's peak sustained average heart rate across durations (e.g., 5m, 20m, 30m, 60m) computed from second-by-second activity telemetry. _Avoid_: max HR, whole-run avg HR.
- **Pa:Hr Decoupling**: Percentage drop in aerobic efficiency (grade-adjusted speed divided by heart rate) from the first half to the second half of a steady-state run after warmup; values below 5% indicate effort at or below **LT1**. _Avoid_: HR drift score, cardiac fatigue index.

*(Uses existing project terms from `GLOSSARY.md`: **Heat Stress**, **Work Rep**, **Rep-Split Debrief**.)*

## Why

The athlete wants to rework AdaptRun's lactate threshold and heart rate zones so they are calculated directly from their own training data rather than relying on hardcoded population-average percentage formulas, a blended whole-run-average + Karvonen heuristic, or silent overwrites from Intervals.icu's athlete profile settings.

## Locked decisions

### 1. Derive both personal LT1 and LT2 to anchor the 5 HR zones

**Decision:** Derive both **LT1** (Z2 ceiling) and **LT2** (LTHR / Z4 ceiling) empirically from personal data, anchoring all 5 zones to those two personal thresholds instead of fixed population percentages.

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. Derive both LT1 (Z2 ceiling) and LT2 (LTHR / Z4 ceiling) empirically from personal data** | **good** | **good** | **mixed** | **good** |
| B. Derive LT2 (LTHR) only and keep fixed percentage zone models (`FRIEL_LTHR`, `KARVONEN_HRR`, `PCT_MAX_HR`) | good | mixed | good | good |
| C. Derive all 5 HR zones by mapping Critical Speed pace zones onto the observed steady-state HR-vs-pace curve | mixed | mixed | poor | mixed |

**Trade-off and why rejected options lost:** Anchoring to both **LT1** and **LT2** captures the two genuine physiological turnpoints in endurance running and prevents a fixed Friel ratio (such as 89% LTHR for Z2 max) from placing easy runs 5–10 bpm too high or too low when aerobic durability shifts independently of lactate threshold. Its weakest axis is risk: **LT1** is noisier to infer from field data than **LT2**, so it requires clean stream/weather filtering and graceful cold-start fallback rather than blind estimation. Option B lost because it leaves Z2 locked to population-average `%LTHR` ratios even after fixing **LT2**. Option C lost because coupling every HR zone directly to Critical Speed pace zones inherits **Heat Stress**, cardiac drift, terrain/GAP errors, and sparse mid-zone sample noise, risking silent corruption of easy-run compliance and EF gating.

### 2. Ingest Intervals.icu HR Curves plus cached selective per-activity streams

**Decision:** Fetch Intervals.icu **HR Curves** (`GET /athlete/{id}/hr-curves`, analogous to existing `pace-curves`) **and** cache selective per-activity HR, velocity, and grade streams (`GET /activity/{id}/streams`) in SQLite for qualifying runs.

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| A. Intervals.icu HR Curves + synced activity summaries and `work_reps` only | good | mixed | good | good |
| **B. HR Curves + cached selective per-activity HR and pace/grade streams (`GET /activity/{id}/streams`)** | **good** | **good** | **mixed** | **mixed** |
| C. Synced SQLite activity summaries only (no new Intervals.icu endpoints) | good | poor | mixed | good |
| D. Dedicated field/lab test log in AdaptRun as primary anchor, with HR Curves as fallback | mixed | good | good | good |

**Trade-off and why rejected options lost:** Combining **HR Curves** with cached per-activity streams unlocks sustained-window HR free of warmup/cooldown dilution, enables AdaptRun to compute **Pa:Hr Decoupling** internally (fixing the empty upstream `decoupling` field), supports sustained `>= 15s` Max HR spike scrubbing, and allows local time-in-zones recomputation against AdaptRun's active zones. Its weakest axes are risk and cost: fetching per-activity streams adds Intervals.icu API calls during initial backfill (requiring rate-limit handling and incremental SQLite caching) and adds stream-parsing surface area. Option A lost because without streams or upstream decoupling values, **LT1** cannot be measured from steady-state cardiac drift. Option C lost because whole-run `avg_hr` dilutes threshold efforts with warmups, cooldowns, and rests, and `pa_hr_decoupling` was empty on 358/358 synced runs. Option D lost because requiring formal manual testing as the primary path adds recurring user burden when regular training telemetry already covers most blocks (periodic test runs are still supported as an opt-in complement in Decision 9).

### 3. AdaptRun is the source of truth for zones and keeps Intervals.icu aligned

**Decision:** Make AdaptRun the authoritative owner of HR zones — stop Intervals.icu sync from overwriting `lthr_override_bpm`, recompute local time-in-zones from cached streams against AdaptRun's active zones, and align Intervals.icu outbound on confirmation.

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. AdaptRun owns zones & aligns Intervals.icu (stop sync overwrite, local TiZ from streams, align outbound)** | **good** | **good** | **mixed** | **good** |
| B. AdaptRun owns zones locally only (Intervals.icu `sportSettings` read-only; push symbolic `Z1–Z5 HR` tokens) | mixed | mixed | good | good |
| C. Keep Intervals.icu profile LTHR as default on sync and expose AdaptRun calculation as an opt-in mode | mixed | mixed | good | good |

**Trade-off and why rejected options lost:** Owning zones in AdaptRun and aligning Intervals.icu eliminates split-brain drift where AdaptRun prescribes one Z2 bpm range while Garmin watch alerts and Intervals.icu's `icu_hr_zone_times` grade against stale Intervals.icu zones. Its weakest axis is risk: modifying external Intervals.icu `sportSettings` affects the athlete's external account and watch profiles, so outbound writes must be explicit and confirmation-gated rather than silent. Option B lost because leaving Intervals.icu decoupled forces manual copying of bpm boundaries or tolerates mismatched watch targets and fallback compliance metrics. Option C lost because it preserves the existing sync-overwrite trap by default instead of calculating zones from the athlete's own data out of the box.

### 4. Carve the 5 HR zones with a narrow threshold Z4 (upper ~35% of LT1–LT2 gap)

**Decision:** Anchor Z2 max at **LT1** and Z4 max at **LT2**, placing Z1 below `~90% × LT1`, Z3 across the lower ~65% of the `LT1..LT2` gap, Z4 across the upper ~35% of the `LT1..LT2` gap up to **LT2** (with a minimum-width guardrail of at least `5 bpm` for Z4 when the `LT1–LT2` gap is narrow), and Z5 strictly above **LT2** up to sustained `MaxHR`.

Concretely, for integer `lt1`, `lt2` (`lt2 > lt1`), and `max_hr`:
- `z1_max = round(lt1 * 0.90)` (clamped so Z2 has at least `6 bpm` width and stays above `rhr_base`)
- `z2_min = z1_max + 1`, `z2_max = lt1`
- `gap = lt2 - lt1`; `z4_width = max(5, round(gap * 0.35))` (clamped to `<= gap - 2` so Z3 retains at least `2 bpm`)
- `z3_min = lt1 + 1`, `z3_max = lt2 - z4_width`
- `z4_min = z3_max + 1`, `z4_max = lt2`
- `z5_min = lt2 + 1`, `z5_max = max(max_hr_used, lt2 + 5)`

Example with `LT1 = 152`, `LT2 = 178`, `MaxHR = 202`: Z1 `0–137`, Z2 `138–152`, Z3 `153–169`, Z4 `170–178` (9 bpm), Z5 `179–202`.

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. Narrow threshold Z4 (upper ~35% of LT1–LT2 gap up to LT2; Z1 `< ~90% LT1`, Z2 up to LT1, Z3 lower ~65%, Z5 `> LT2`)** | **good** | **good** | **good** | **good** |
| B. Equal 50/50 split of the LT1–LT2 gap (Z3 lower half, Z4 upper half up to LT2) | good | mixed | good | good |
| C. LT2 straddles Z4 (`LT2 - 6` to `LT2 + 2 bpm`), Z2 capped at LT1, Z3 fills `LT1+1 .. Z4_min-1` | mixed | mixed | mixed | good |

**Trade-off and why rejected options lost:** Option A is best or tied on every axis: it maps the 3 physiological intensity domains cleanly onto AdaptRun's 5-zone schema (Domain 1 = Z1–Z2 below **LT1**, Domain 2 = Z3–Z4 between **LT1** and **LT2**, Domain 3 = Z5 above **LT2**) while keeping Z4 a realistic ~8–10 bpm lactate-threshold band and giving Z3 proper room for steady tempo/marathon effort. The only edge case is a compressed `LT1–LT2` gap (`< 15 bpm`), handled by the `>= 5 bpm` Z4 width guardrail. Option B lost because a 50/50 split stretches Z4 down too low into marathon/tempo territory (e.g., 166 bpm at LTHR 178). Option C lost because pushing `Z4_max` above **LT2** shifts the Z4/Z5 boundary into the severe domain and diverges from Friel/Intervals.icu's convention of placing LTHR at the top of Z4.

### 5. Push updated LT2 and custom 5-zone boundaries to Intervals.icu `sportSettings` on confirmation

**Decision:** When the athlete explicitly confirms a zone update and chooses to sync outbound, push updated **LT2** (`lthr`) and the custom 5-zone HR boundaries (`hr_zones`) to Intervals.icu `sportSettings` (`PUT /athlete/{id}/sport-settings/{id}` for the Run sport-settings entry), and keep emitting clean symbolic `Z1–Z5 HR` tokens in pushed workout descriptions.

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. Push updated LT2 and custom 5-zone HR boundaries to Intervals.icu `sportSettings` on confirmation; keep `Z1–Z5 HR` tokens** | **good** | **good** | **mixed** | **good** |
| B. Keep Intervals.icu `sportSettings` read-only; emit explicit `min-max bpm HR` ranges in pushed workouts | mixed | mixed | good | good |
| C. Support `sportSettings` sync on confirmation and fall back to explicit `min-max bpm HR` whenever Intervals.icu differs | good | good | mixed | good |

**Trade-off and why rejected options lost:** Updating Intervals.icu `sportSettings` on explicit confirmation keeps AdaptRun, Intervals.icu charts, Garmin watch zone gauges, and symbolic `Z1–Z5 HR` workout targets locked to one identical 5-zone definition with a single workout-formatting code path. Its weakest axis is risk: writing to an external account's `sportSettings` alters how Intervals.icu displays historical zone charts if accepted unintentionally and requires API write permission (failure must surface a clear non-fatal warning without breaking local zone saves). Option B lost because Intervals.icu's own charts and watch zone gauges stay out of sync with AdaptRun's bpm ranges. Option C lost because maintaining two workout-serialization paths (`Z2 HR` vs `min-max bpm HR`) adds complexity when explicit confirmation sync already solves alignment cleanly.

### 6. Propose-and-confirm governance for zone updates

**Decision:** Recompute candidate **LT1**, **LT2**, and `MaxHR` automatically on sync, but keep confirmed active zones locked until the athlete approves a proposed update. Unconfirmed zones are guarded so they cannot auto-lower `> 3 bpm` from their prior baseline or from `LOW`-confidence / `WARM_STABLE`-only candidates. Surface a pending update proposal only when the candidate shifts by `>= 2 bpm` on **LT1** or **LT2** (with `HIGH` or `MEDIUM` confidence, or upon completion of a logged formal test), displaying the old-vs-proposed bpm diff and supporting anchor runs with **Apply**, **Apply & Sync to Intervals.icu**, and **Dismiss** actions.

- **Downward proposal guardrails (2026-12-25):** `LOWER_BOUND` and warm-only pools can never lower active LT1 (lowering LT1 requires `>= 2` cool drift runs at/below `active_lt1 - 2` or a formal test, capped at `5 bpm` per proposal). Lowering active LT2 requires `>= 2` independent maximal efforts or a formal test. Lowering Max HR requires `>= 2` robust near-maximal 365d peaks within `6 bpm` of each other (never auto-overwriting confirmed Max HR).

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. Propose-and-confirm (`>= 2 bpm` threshold, diff + supporting runs, explicit Apply / Apply & Sync)** | **good** | **good** | **good** | **good** |
| B. Auto-apply silently with smoothing/hysteresis (e.g., max `±2 bpm` per update) | mixed | mixed | poor | good |
| C. Auto-apply locally inside AdaptRun with smoothing; manual click to push to Intervals.icu | mixed | mixed | mixed | good |

**Trade-off and why rejected options lost:** Propose-and-confirm is best on every axis here: it prevents a hot week, illness recovery, or noisy optical HR run from silently shifting training targets mid-block, aligns with AdaptRun's existing N=1 calibration pattern (`Apply N=1 Suggestions` and opt-in **Rep-Split Debrief** actions), and pairs naturally with explicit Intervals.icu `sportSettings` confirmation. The only minor friction is one confirmation click when fitness genuinely shifts. Options B and C lost because silent local mutation lets strap artifacts or temporary fatigue alter prescriptions and compliance before the athlete can inspect the evidence, and Option C additionally introduces split-brain drift between AdaptRun and Intervals.icu between pushes.

### 7. Calculate LT2 (LTHR) via a sustained-effort hierarchy

**Decision:** Compute candidate **LT2** via a strict physiological hierarchy (replacing the legacy 45/25/30 whole-run + Karvonen blend):
1. **Recent formal test (`<= 90d`):** A completed 30-min LTHR field test (average HR of the final 20 minutes from cached stream, or logged value) or a logged lab blood-lactate test anchor (`confidence = HIGH`).
2. **90-day HR Curve sustained peak (with maximality gate, 2026-12-25):** `max(0.95 × peak_20m_hr, 0.98 × peak_30m_hr, 1.00 × peak_60m_hr)` drawn from Intervals.icu 90-day running **HR Curve** (and/or computed directly from cached non-cadence-locked running streams over the last 90 days, checking both left-trim and right-trim windows). Confidence is `HIGH` when passing the **maximality gate** (race/test tag, SE-passing CS pace `>= 0.97*(CS+D'/t)`, or `>= 0.90 × max_hr_used`); sub-maximal 90d peaks fall back to `STALE` / `LOW`.
3. **365-day HR Curve fallback (`STALE`):** When no qualifying continuous `>= 20m` hard effort exists within 90 days, fall back to the 365-day **HR Curve** peak (marked `STALE` / `LOW` confidence, which feeds the opt-in calibration test prompt in Decision 9).
4. **Cold-start fallback:** Only when no HR Curve or sustained runs exist at all, fall back to `rhr_base + 0.88 × (max_hr_used - rhr_base)` (`LOW` confidence).

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. Sustained-effort hierarchy (formal 30m/lab test > 90d HR Curve `20/30/60m` peak scrubbed of cadence lock > 365d fallback flagged `STALE`)** | **good** | **good** | **mixed** | **good** |
| B. Option A plus cruise-interval stream fallback (`>= 6m` threshold `work_reps` discarding first 2m HR kinetics lag) | good | mixed | mixed | good |
| C. HR-at-Critical-Speed lookup (median stream HR at `1.00–1.05× CS` pace) | mixed | mixed | poor | good |

**Trade-off and why rejected options lost:** Anchoring **LT2** purely to continuous sustained peak HR matches Friel and Intervals.icu's validated methodology, stays immune to GPS/pace/CS errors and rest-interval distortion, and produces clear provenance in the UI (e.g., `"178 bpm = 95% of 20m peak 187 bpm on 10K"`). Its weakest axis is risk: during a 90+ day easy base block without a continuous 20m+ hard effort, **LT2** goes stale until a race or opt-in calibration test refreshes it. Option B lost because shorter cruise reps (e.g., 4×8m with jog recoveries) introduce incomplete cardiac drift and **Heat Stress** confounding that vary widely across sessions. Option C lost because tying **LT2** directly to fitted Critical Speed propagates CS estimation noise and warm-weather HR elevation straight into LTHR.

### 8. Estimate LT1 (Z2 ceiling) via internal Pa:Hr Decoupling ceiling from steady streams

**Decision (updated 2026-12-25, Split 5 Option B):** Compute **Pa:Hr Decoupling** internally from cached streams on qualifying steady runs (`>= 45 min`, cool/moderate weather, non-interval, non-cadence-locked):
1. Trim warmup/cooldown in moving time (skipping stationary/dropout samples without dropping valid post-pause segments) and apply centered 60s smoothing.
2. Compute grade-adjusted speed (`GAP m/s` using `backend/gpx_pacing.py:grade_pace_multiplier()` / `_minetti_gap_multiplier()`, aligned across `hr_zones.py` and `gpx_pacing.py`).
3. Fit weighted OLS regression `HR = b0 + b1 * GAP + b2 * t_norm` and report `pa_hr_pct = 100 * b2 / mean_hr` (falling back to `mean_hr_2 - mean_hr_1` only on constant-pace/collinear segments). Streamless Intervals.icu-supplied decoupling is capped at `MEDIUM` LT1 weight.
4. Place candidate **LT1** via the **bracket-edge estimator**: midpoint of `top_stable` (mean of top-2 robust cool stable HRs below `drift_floor`) and `drift_floor` (mean of lowest-2 non-outlier upper drift HRs). **`WARM_STABLE` (`WBGT >= 22.3°C`) runs are excluded from `edge_stable` whenever cool stable runs exist.** When no drift runs bracket the ceiling, `LOWER_BOUND` uses the mean of the top-2 robust stable HRs and is strictly upward-only in proposal governance.
5. Clamp **LT1** to the physiological guardrail `[0.78 × LT2, 0.90 × LT2]`.
6. **Bracketing & confidence check:** Require `>= 3` qualifying steady runs in the 180-day window (else fall back to Friel 89% **LT2** with `LOW` / cold-start badge). If qualifying runs exist with `< 5%` drift but *no* higher-HR steady runs exist with `>= 5%` drift to bracket the upper ceiling, report `LOWER_BOUND` (`MEDIUM` confidence) rather than overstating certainty, and feed the opt-in AeT Drift Test prompt (Decision 9).

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. Internal Pa:Hr Decoupling ceiling from steady `>= 45m` cool runs (10m warmup trim, `< 5%` drift boundary, `78–90% LT2` guardrail, `LOWER_BOUND` flag when unbracketed)** | **good** | **good** | **mixed** | **good** |
| B. HR-vs-GAP piecewise-linear deflection curve across pooled 2-minute stream bins | mixed | poor | poor | good |
| C. Hybrid Pa:Hr Decoupling + steady-run RPE (`<= 4` vs `>= 6`) ceiling | good | mixed | mixed | good |

**Trade-off and why rejected options lost:** Operationalizing the Friel / Uphill Athlete aerobic-threshold drift test across cached steady `>= 45m` runs gives a physiologically grounded, inspectable per-run **LT1** signal without fragile curve fitting. Its weakest axis is risk: if the athlete runs every steady aerobic run well below **LT1**, `< 5%` drift only proves a lower bound — which is explicitly mitigated by the `LOWER_BOUND` flag and opt-in AeT Drift Test prompt. Option B lost because HR-vs-speed is frequently linear across **LT1** in endurance runners and noisy across days, making automated breakpoint fits prone to hallucinated turnpoints. Option C lost because subjective RPE is sparse and conflates muscular fatigue/soreness with metabolic **LT1**.

### 9. Confidence-triggered opt-in prompts for periodic LTHR and AeT calibration tests

**Decision:** Do not auto-insert time trials on a fixed calendar cadence; instead, surface a confidence-triggered opt-in prompt on Today and Lab when **LT2** is stale (`> 90 days` since last qualifying `>= 20m` hard effort or formal test) or **LT1** is `LOWER_BOUND`/unbracketed for `> 90 days`, gated strictly to healthy `GREEN` readiness outside Taper, Deload, Return-to-Run, Post-Race Recovery, and Race Week. Accepting offers a one-click swap of the next eligible session:
- **30m LTHR Field Test** (replaces next speedwork/threshold slot): `15m Z1–Z2 warmup → 30m sustained max-even effort (last 20m avg HR = LT2) → 10m cooldown`.
- **60m AeT Drift Test** (replaces next steady aerobic/long-run slot): `15m Z1 warmup → 60m flat steady effort pinned near candidate LT1 HR → 5m cooldown`.

Tag both prescriptions and pushed Intervals.icu titles cleanly (e.g., `[AdaptRun] 30m LTHR Calibration Test`, `[AdaptRun] 60m AeT Drift Test`) so post-sync recognition automatically promotes the completed activity to a formal test anchor.

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. Confidence-triggered opt-in prompt (stale `> 90d` or unbracketed LT1, Green readiness outside Taper/Deload/Race week; one-click swap)** | **good** | **good** | **good** | **good** |
| B. Auto-schedule inside `selector.py` on a fixed 8–12 week cadence whenever no recent race refreshed anchors | mixed | good | mixed | good |
| C. Manual on-demand button in Lab only, with no automatic staleness prompts | mixed | mixed | good | good |

**Trade-off and why rejected options lost:** Confidence-triggered opt-in prompts are best on every axis: they skip unnecessary testing whenever races or threshold blocks keep anchors fresh, never ambush the athlete with an all-out 30-min effort during fatigue or taper, and close the 90-day easy-base blind spot. The only minor cost is clicking Accept when ready to schedule the swap. Option B lost because unasked all-out time trials carry real fatigue/injury cost and disrupt planned weeks. Option C lost because silent staleness lets zones drift unnoticed across long base phases.

### 10. 180-day SQLite stream cache, WBGT `< 22.3°C` LT1 gating, and sustained `>= 15s` Max HR

**Decision:** Store fetched per-activity streams (downsampled/compact JSON arrays for `time`, `heartrate`, `velocity_smooth`, `grade_smooth`) in a dedicated SQLite `activity_streams` table covering qualifying runs from the last **180 days**, backfilled incrementally on sync in rate-limited batches (caching negative/unavailable markers so runs without streams are never re-fetched). Apply explicit data-quality gates:
- **LT1 eligibility:** `sport_type in VALID_RUN_SPORTS`, `duration_min >= 45.0`, `not is_interval_or_race`, `not cadence_lock_flagged`, `not gps_spike_flagged`, GAP-adjusted ascent `<= 25 m/km` (`<= 40 m/km` with grade/GAP stream), and ambient **WBGT `< 22.3°C`** (`GREEN` or `MODERATE` for full drift/stable edge eligibility; `WARM_STABLE` runs at `22.3–27.8°C` are excluded from the stable edge whenever cool stable runs exist and cannot propose LT1 shifts on their own).
- **LT2 & HR Curve eligibility:** Exclude `cadence_lock_flagged` activities and stream windows containing HR dropouts or cadence-lock bursts; HR-only anchor paths use `_is_hr_unreliable_gps()` so runs with isolated 1s speed spikes are preserved.
- **Sustained Max HR:** Derive `max_hr_used` from the highest sustained `>= 15s` rolling-average HR across clean cached streams (or Intervals.icu 15s–30s HR Curve peak), treating `cfg.max_hr_default` strictly as a prior (never forcing confirmed Max HR back up to `max_hr_default`).

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. 180-day SQLite stream cache (rate-limited incremental backfill), LT1 gated to `WBGT < 22.3°C` & `<= 25 m/km`, sustained `>= 15s` Max HR** | **good** | **good** | **good** | **good** |
| B. Strict cool-only gating (`WBGT < 18.3°C` GREEN only) with a 365-day stream cache | mixed | mixed | mixed | mixed |
| C. 90-day stream cache with no weather exclusion (rely on pace heat-dampening) | good | poor | poor | good |

**Trade-off and why rejected options lost:** Option A is best on every axis: a 180-day SQLite cache keeps initial backfill modest (~60–80 qualifying runs fetched once and reused indefinitely), `WBGT < 22.3°C` filters genuine heat-drift runs while retaining ~97% of runs in temperate/coastal climates (verified at 97.2% in Gqeberha), and sustained `>= 15s` Max HR eliminates single-second optical spikes. The only minor trade-off is that during an extended heatwave where every run exceeds `22.3°C` WBGT, **LT1** pauses new proposals rather than drifting downward. Option B lost because excluding ACSM `MODERATE` runs drops ~37% of annual data and forces a 365-day window that mixes stale fitness with higher backfill cost. Option C lost because heat elevates HR and **Pa:Hr Decoupling** directly even when pace is dampened, corrupting **LT1**.

### 11. `EMPIRICAL_LT1_LT2` as default with independent LT1/LT2 overrides and legacy fallbacks

**Decision:** Make `EMPIRICAL_LT1_LT2` the default `hr_zone_model`, add independent manual/lab override fields (`lt1_override_bpm`, `lthr_override_bpm`, plus a structured "Log Lab/Field Test" entry storing test date, type, LT1, and/or LT2), and retain `FRIEL_LTHR`, `KARVONEN_HRR`, and `PCT_MAX_HR` as selectable fallback models in Lab Calibration. On cold-start accounts (`< 3` qualifying steady `>= 45m` runs for **LT1**), automatically fall back to Friel's 89% **LT2** for Z2 max with a `COLD_START` / `LOW` confidence badge until enough steady streams accumulate.

| Option | User experience | Technical correctness | Risk | Cost |
|---|---|---|---|---|
| **A. `EMPIRICAL_LT1_LT2` default + independent LT1/LT2 manual & lab overrides + legacy models selectable & cold-start Friel fallback** | **good** | **good** | **good** | **good** |
| B. Remove the 3 legacy zone models from the UI and use `EMPIRICAL_LT1_LT2` exclusively | good | mixed | mixed | good |
| C. Keep `FRIEL_LTHR` as default and add `EMPIRICAL_LT1_LT2` as an opt-in 4th dropdown choice | mixed | mixed | good | good |

**Trade-off and why rejected options lost:** Option A is best on every axis: athletes get the empirical two-threshold engine out of the box, can independently pin **LT1** and/or **LT2** from a blood-lactate lab test while leaving the other threshold data-driven, get clean cold-start behavior on sparse accounts, and preserve full backward compatibility with existing saved configs and unit/integration tests for `FRIEL_LTHR`, `KARVONEN_HRR`, and `PCT_MAX_HR`. Option B lost because removing legacy models breaks existing configurations/tests and removes a useful escape hatch. Option C lost because hiding the rework behind an opt-in dropdown leaves default users on fixed Friel percentages.

## Routine choices

- **Lab Zones UI & evidence transparency (Q12 → A):** Update `#lthrSummary` in `#lab` (`frontend/index.html` / `frontend/app.js`) to display both **LT1** and **LT2** with confidence and anchor-age badges, render an inline **Pending Zone Update** diff card (**Apply**, **Apply & Sync to Intervals.icu**, **Dismiss**) and an inline opt-in calibration test prompt banner when applicable, and tuck the supporting anchor runs (top **HR Curve** sustained efforts and steady **Pa:Hr Decoupling** runs with date, duration, avg HR, drift %, and WBGT) inside a collapsible `<details>` **Evidence & Anchors** drawer so Lab remains scannable day-to-day.

## Verified facts

- **Current LTHR & zone implementation (`backend/physiology.py:1344-1482`):** `estimate_lthr_and_zones` currently locks to `cfg.lthr_override_bpm` whenever `> 0`, otherwise blends 45% peak whole-run `avg_hr` (`>= 20m`), 25% median `avg_hr` of the fastest 15% of runs (`>= 20m`), and 30% Karvonen 88% HRR (floored at 80% HRR), then applies fixed `FRIEL_LTHR` (84/89/94/99% LTHR), `KARVONEN_HRR` (60/70/80/90% HRR), or `PCT_MAX_HR` (60/70/80/90% MaxHR).
- **Single-second Max HR vulnerability (`backend/physiology.py:1379`):** `observed_max = max([a.max_hr for a in valid_runs if a.max_hr] + [float(cfg.max_hr_default)])` takes an unfiltered maximum over activity `max_hr`, allowing isolated 1-second optical HR spikes to inflate `max_hr_used`.
- **Upstream sync overwrite (`backend/main.py:1701-1704`):** Every Intervals.icu sync overwrites `cfg.lthr_override_bpm` and sets `cfg.lthr_source = "INTERVALS_ICU"` whenever `sportSettings` contains an `lthr` value and `cfg.lthr_source != "MANUAL"`, bypassing AdaptRun's `AUTO` engine completely.
- **Missing upstream decoupling (`docs/audit/physiology-evidence.md:68`):** Across 358 synced Intervals.icu runs (`2024-02-01` → `2026-12-06`), Intervals.icu returned zero `decoupling` values, making local stream-based **Pa:Hr Decoupling** computation necessary for **LT1**.
- **Existing pace-curve pattern (`backend/intervals_client.py:459-540, 632-638` & `backend/database.py:75-83`):** AdaptRun already fetches and persists 90d/365d running pace curves (`GET /athlete/{id}/pace-curves?type=Run&curves=90d,365d` → `pace_curves` SQLite table), providing an exact architectural template for `hr_curves` and `activity_streams`.
- **Existing ACSM WBGT utilities (`backend/weather.py:81-120`):** `compute_wbgt_shade_c` and `classify_acsm_wbgt_band` (`GREEN < 18.3°C`, `MODERATE 18.3–22.3°C`, `YELLOW 22.3–25.7°C`, `RED 25.7–27.8°C`, `BLACK >= 27.8°C`) are already implemented; empirical audit across 357 Gqeberha runs showed 63.3% `GREEN`, 33.9% `MODERATE` (97.2% `< 22.3°C`), and 2.8% `YELLOW`.
- **Downstream zone consumers:** `backend/planner.py:801-825` emits `Z1–Z5 HR` tokens to Intervals.icu and bpm ranges in UI summaries; `backend/physiology.py:139-203` (`evaluate_workout_compliance`) grades intensity discipline primarily from `time_in_zones_min` (falling back to `z_map["Z2"]["hr_max"]`); `backend/physiology.py:1723-1745` (`compute_aerobic_efficiency_trend`) gates Zone-2 EF to `[Z2_min - 5, Z2_max + 3]`; `backend/periodization.py:565-637` uses `Z2_max / Z3 / Z4_min` for race pacing HR ceilings.

## Risks

- **Intervals.icu `sportSettings` write endpoint & permissions:** `PUT /athlete/{id}/sport-settings/{id}` requires verifying exact Intervals.icu v1 payload shape (e.g., whether `hr_zones` expects 5 upper bounds or 7 Friel sub-zones, and whether `hr_zone_names` must match array length) and handling HTTP 401/403/422 gracefully without losing local confirmed zones.
- **Intervals.icu rate limiting during initial 180-day stream backfill:** Fetching streams for ~60–80 runs in a single sync could hit HTTP 429; backfill must cap streams fetched per sync call (e.g., newest 15–20 missing qualifying runs per sync with polite pacing and full retry-after handling) until the 180-day window is populated.
- **Unbracketed LT1 in conservative runners:** Athletes who rarely run steady `>= 45m` efforts above Z2 will repeatedly see `LOWER_BOUND` confidence until they run a marathon-pace steady block or accept a 60m AeT Drift Test; UI copy must clearly distinguish "lower bound verified" from "broken estimate."
- **Optical HR artifacts inside streams:** Short mid-run cadence-lock bursts or chest-strap dropout spikes on otherwise valid runs can distort both 20m peak HR and half-split **Pa:Hr Decoupling**; stream sanitization must filter out-of-range HR (`< 60` or `> 230` bpm), sudden impossible jumps, and high-cadence lock segments before aggregation.
- **GAP calculation consistency:** Internal stream **Pa:Hr Decoupling** should use the same Minetti/GAP grade-cost curve as `backend/gpx_pacing.py` (or Intervals.icu's `gap` stream if returned by `/streams`) so hilly steady runs aren't falsely flagged for drift.

## Deferred

None — every branch of the design tree was resolved during the interview.

## Open threads

None — the single discussion thread (on Q2, asking whether periodic calibration test runs would improve the HR-curves + streams design) led directly to Decision 9 and was fully resolved there.
