# Archived Research & Calibration Scripts

These scripts are frozen and archived for historical provenance only. They are **not** run in CI, are **not** imported by `backend/` or `tests/`, and are **not** required to run AdaptRun.

Why each script was archived (Split 7, Option A):

- **`calibrate_busso_priors.py`** — Fitted Busso (2003) variable dose-response parameters and Emig–Peltonen (2020) `gamma_l` against GoldenCheetah OpenData. Archived because:
  1. Busso time constants (`tau_1`, `tau_2`, `tau_3`) are structurally unidentifiable from observational HR/pace series with no controlled taper/performance trials.
  2. Emig–Peltonen `gamma_l` estimation from p85 training speeds had systematic `+14.8%` bias relative to race performances, and the fitted weekly-volume slope was positive and had to be manually overridden to negative.
  3. Requires undeclared `numpy` and `scipy` dependencies outside AdaptRun's pure-stdlib runtime contract.
  4. `backend/macrocycle_optimizer.py` and `backend/priors/busso_emig_priors.json` were removed in S3 (Split 3A).
- **`fetch_goldencheetah.py`** — ETL helper for the GoldenCheetah OpenData archive used only by `calibrate_busso_priors.py`. No curated running-only dataset is committed or maintained in this repo.
- **`train_injury_priors.py`** — Offline IRLS logistic fit on the Lövdal et al. (2021) dataset. Archived because the exported `backend/priors/injury_risk_priors.json` is honestly an evidence-informed heuristic (manual rescaling, lower-bound clamps, sign overrides on `consecutive_hard_days` and `subjective_distress_score`, and `vol_ramp_ratio_7d` vs runtime `vol_ramp_2w_ratio`). Patched to include `chronic_capacity_ratio` and `is_calibrated: false` so an archived re-run cannot break `load_injury_risk_priors()`.
- **`fetch_lovdal.py`** — DataverseNL download helper used only by `train_injury_priors.py`.

Active tooling in `research/`:

- `research/replay_daily_plan.py` — Morning-by-morning replay harness using `backend.plan_checks.plan_problems`.
