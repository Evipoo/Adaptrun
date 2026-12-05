# Physiology audit — handoff (paused 2026-12-05)

Status: **design-tree grilling in progress, no audit work done, no code changed.**
Resume by answering the open questions (Q15–Q17), confirming shared understanding, then starting the audit.

## Goal

Audit the physiology/model code in `backend/` and check whether its math is evidence-based.

## Settled decisions

| # | Decision | Answer |
|---|----------|--------|
| Q1 | What counts as "evidence-based" | Literature **or** convention with a citable origin **or** N=1-calibratable. Every constant is rated **Literature / Convention / N=1-calibratable / Invented**. Audit targets *Invented* and *mis-cited*. |
| Q2 | Scope | All models, ordered by impact: prescription/safety gates first (Banister CTL/ATL, HRV z, ACWR, volume-ramp cap, heat penalty), display-only last (race predictor, EF trend). |
| Q3 | Deliverable | Report at `docs/audit/physiology-evidence.md` + GitHub issues. **No code changes this pass.** |
| Q4 | Validate against own data | Yes. |
| Q5 | Unsupported constants | Case by case. Default: prescription/safety-affecting → expose as config + document as heuristic, or N=1 calibrate; display-only → remove/replace with literature value. Deliberate conservatism (e.g. downhill quad-protection cap) OK if labelled as a safety margin. |
| Q6 | Data source | Originally DB backup; **superseded** — user chose Intervals.icu API. Recompute engine metrics by running the repo's own code on API data. |
| Q7 | Heat model framing | Pace penalty = **true Hadley thresholds**, dampened by acclimation. Warnings/levels = **ACSM WBGT risk bands** (WBGT estimated from temp + dew point). Replaces the warm-climate offset. Report decision only, not implemented. |
| Q8 | Issue granularity | One issue per model (checklist of constants) **plus** a separate issue for anything touching daily prescription or a safety gate. Labels: `ready-for-human` (judgement), `ready-for-agent` (mechanical). |
| Q9 | "Explain before including" | Each *Invented* / *mis-cited* constant gets an entry (location, value, effect, best evidence / nearest literature value, proposed action), shown to the user in chat **per model** for a ruling before it enters the report or an issue. Literature/Convention items go straight in with citations. |
| Q10 | Citation standard | Every citation verified against the source with DOI/link; abstract-only verification stated explicitly. |
| Q11 | Race predictor pass/fail | Baseline = Riegel (1.06) from best effort in the 6 weeks pre-race; compare mean absolute error per distance; if the full model doesn't beat the baseline, its extra terms are unjustified. (See Q15 — only one race exists.) |
| Q12 | Small-sample stance | HRV/ACWR gates: descriptive only. Banister taus: fit on older data, test on the most recent months. (See Q16 — superseded by data reality.) |
| Q13 | Paper access | Wanted direct PubMed/Crossref access. **User declined** creating a new environment with those hosts → use the **web-fetch agent**; paywalled = abstract-only, stated. Do not re-propose that environment. |
| Q14 | Who files issues | Claude creates them via `gh api`, **only after the user signs off the final report**. |

## Open questions (answer these first tomorrow)

**Q15 — Race predictor has one race (Knysna forest marathon, 2026-07-04).**
(a) literature-only, marked unvalidated · (b) use training pace-curve bests as proxy races (circular: CS/D′ are fitted from those same efforts) · (c) **recommended:** (a) + a re-runnable validation script to run after Knysna (Feb 2027) and Two Oceans (Apr 2027).

**Q16 — Replace the validation plan (amends Q12).** Recommended:
- HRV/ACWR gates: no injury episodes inside the HRV window → replay the engine and report how often each gate fires (a sanity check, not a validation).
- Banister taus: no performance series → literature audit only (individual taus vary and are poorly identifiable; Hellard et al. 2006 — to verify).
- Volume-ramp cap: replay the two comebacks (Feb→Mar 2025, 62→131 km/month; Aug→Sep 2026, 18→89 km/month) and check what the cap did.

**Q17 — Heat model empirical check.** Needs historical temp + dew point from `archive-api.open-meteo.com` (currently blocked).
(a) **recommended:** add that single host to the Default environment's allowed hosts (approval prompt) · (b) literature-only.

## Facts established

### Model inventory (where the math lives)
- Banister CTL/ATL: `backend/physiology.py:381` (also `periodization.py:1034, 2073, 2438`); τ1=42, τ2=7 in `backend/config.py:203-204`
- HRV z / CV gates, ACWR: `backend/config.py:215-220` (−1.2 / −1.8 / 10% CV; ACWR 1.35 / 1.50)
- Critical Speed / D′ fit: `backend/physiology.py:865`
- LTHR & zones: `backend/physiology.py:1200`
- Race predictor: `backend/periodization.py:385`
- Heat penalty: `backend/weather.py:78`; heat acclimation: `backend/physiology.py:2189`; ADR-0001
- GPX grade multiplier: `backend/gpx_pacing.py:36`
- Volume-ramp cap, deload: `backend/physiology.py` (`compute_daily_metrics`, `compute_adaptive_deload_status`); `AUDIT_FIXES.md`
- Strength NM threshold: `backend/physiology.py:21, 32`

### Preliminary findings (not yet ruled on — go through Q9 process)
1. **Race predictor stacked coefficients look invented:** `(ctl-50)*0.0005`, `(pahr-4.0)*0.009`, `(55-km)*0.0008` and their clamps; exponents 1.07/1.11 are near Riegel.
2. **Hadley table shifted:** penalty starts at a T+DP sum of 32 °C (≈122 °F); Hadley starts around 100 °F. Hadley is itself a coaching heuristic, not peer-reviewed. The shift was added because South African training triggered EXTREME every day — Q7 resolves this differently.
3. **Possible double-count:** ADR-0001 acclimation dampening (v5.10) probably came after the offset; a warm-climate runner gets a shifted curve **and** up to 45% dampening. The 45% cap isn't supported by the cited Daanen 2018 / Tyler 2016 (those support the decay rates).
4. **GPX grade curve steeper than published curves:** +10% grade → 1.86× pace vs Minetti ≈1.66× energy cost (Strava GAP lower still). The downhill shape is an explicit quad-protection choice, not metabolic.
5. **ACWR is contested** (Impellizzeri, Lolli et al.) — "evidence-based ACWR thresholds" may be the wrong target.
6. **Possible bug — injury flag scale:** `backend/intervals_client.py:362` `_is_wellness_flag_active` treats any value `> 0` as active. If Intervals.icu's injury scale has 1 = "None", logging "no injury" forces an INJURY medical break. The user's data has `injury=1` on four days while running continued. **Verify the Intervals.icu scale before filing.** If real → its own safety issue (Q8).

### Data access
- Intervals.icu credential saved on the **Default** environment (proxy-injected Basic auth; username `API_KEY`). Works: `curl https://intervals.icu/api/v1/athlete/0`.
- Pulled data lived in the session scratchpad (`.../scratchpad/icu/`), which **will not survive** — re-pull with:
  ```
  B=https://intervals.icu/api/v1/athlete/0
  curl -s "$B/activities?oldest=2024-12-01&newest=2026-12-05" -o activities.json
  curl -s "$B/wellness?oldest=2024-12-01&newest=2026-12-05" -o wellness.json
  curl -s "$B/events?oldest=2024-12-01&newest=2027-06-01&category=RACE_A,RACE_B,RACE_C" -o races.json
  ```
  Keep it outside the repo; never commit it.
- Data shape: 220 runs (Dec 2024–Dec 2026; layoff Aug 2025–Feb 2026); 1 completed race; HRV only from 2026-07-04 (124 days); 6 subjective injury/soreness/fatigue entries, all from 2026-10-27; no ambient weather (only the watch's temperature sensor, biased by body heat).
- Network: pubmed/doi/crossref and `archive-api.open-meteo.com` are blocked in this environment.

## Next steps after resuming
1. Answer Q15–Q17; confirm shared understanding.
2. Re-pull the data (above).
3. Audit model by model in Q2 order; present Invented/mis-cited entries per model for ruling (Q9).
4. Write `docs/audit/physiology-evidence.md`; user signs off; file issues (Q8, Q14).
