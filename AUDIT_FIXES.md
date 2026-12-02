# Audit fixes applied to v5.6.5

| # | Finding | Fix | Regression test |
|---|---------|-----|-----------------|
| 1 | Volume-ramp cap (12%) flagged the rebound week after a planned deload, blocking quality/long runs | `physiology.compute_daily_metrics`: reference volume = max(previous 7d, average week of the prior 21d) | `test_rebound_after_deload_is_not_a_volume_spike`, `test_genuine_volume_spike_is_still_flagged` |
| 2 | Periodization restarted at "build week 1" on every rebuild, so the 3:1 deload never reached the active week | `periodization.estimate_cycle_position` / `pre_deload_baseline_km`: cycle position and rebound volume derived from logged weeks | `test_deload_lands_in_active_week_and_cycle_repeats`, `test_cycle_position_*` |
| 3 | Substring name matching ("5k", "10k", "hill", "race", "speed") classed easy runs as hard when no zone data | `models.name_has` (word-bounded) used in selector, periodization, intervals_client, physiology; easy-named runs skip name heuristics | `test_non_quality_names_*`, `test_quality_names_still_detected`, `test_name_has_is_word_bounded` |
| 4 | Threshold / VO2max / climb / downhill sessions exceeded the day duration cap; hill reps reported a truncated duration | `planner._fit_interval_session` (drops reps, then rep length, then warm-up/cool-down); hill-rep and tempo totals now match the pushed structure | `test_interval_sessions_respect_day_cap`, `test_hill_rep_reported_duration_matches_structure` |
| 5 | One missing wellness row inside an INJURY/ILLNESS block restarted the break (7d instead of 14d RTR) | gaps of <= 3 days between two rows with the same medical tag are bridged | `test_single_missing_day_does_not_shorten_rtr_gate`, `test_long_gap_is_not_bridged` |
| 6 | No authentication; unauthenticated DB download exposes the Intervals.icu API key | optional `ADAPTRUN_AUTH_TOKEN` guard on `/api/*` (Bearer / `X-AdaptRun-Token` / cookie); UI prompts once; compose publishes on 127.0.0.1 by default | `test_api_token_guard` |
| 7 | `Dockerfile` and `.env.example` missing, compose required `.env` | added `Dockerfile`, `.env.example`, `.dockerignore`; `env_file` now optional | `test_docker_packaging_files_present` |

Not changed (medium/low findings from v5.6.5): seed-data merging, missing-biometrics-as-green, max-HR floor, pace targets on climbs, Comrades Wally Hayward band.

---

# Deep Audit Fixes Applied to v5.6.6 (Phases 1–3)

| Phase | Finding | Fix |
|-------|---------|-----|
| 1 | Macrocycle volume stagnated at 100% compliance & spiraled downward at ~82% compliance | `periodization.robust_build_anchor_km()` anchors build weeks using non-deload/2nd-highest completed weeks so deloads inside the 28d window and sporadic missed days never drag down Build W2/W3 |
| 1 | `Post-Race Recovery` and `Post-B-Race Recovery` vanished the morning after race day | `build_periodization_plan()` retains races from the past 3 weeks (`w_idx >= -3`) so post-race recovery phases execute live |
| 1 | Trailing unsynced day / partial row / mixed medical tag during `INJURY`/`ILLNESS` prematurely prescribed running | `physiology.compute_daily_metrics()` bridges any two `MEDICAL_BREAK_TAGS`, bridges partial biometric rows with 0 running, and holds trailing unsynced days (<=3d) in medical rest |
| 1 | Midweek 65m quality workout classified as Long Run, hijacking pinned Saturday Long Run in ultra Peak | `selector._is_long_run_activity()` exempts midweek quality workouts (<95m) and softens the 3–4d recency penalty on `PIN_LONG_RUN` days |
| 1 | Volume-ramp rebound exemption disabled layoff/outlier protection while still flagging qualifier rebounds | `physiology.compute_daily_metrics()` uses 2nd-highest of prior 3–4 weeks gated by no-layoff floor (`vol_prev_7d >= 0.45 * ref` and `min >= 0.35 * ref`) |
| 2 | Duration caps & syntax sums disagreed across `B2B_FATIGUE_RUN`, `RACE_PACE_LONG`, `SUSTAINED_CLIMB`, `THRESHOLD`, `VO2MAX`, `DOWNHILL_CONDITIONING` | `planner._fit_interval_session()` and per-archetype guards strictly enforce `reported == syntax_sum <= cap` for all caps >= 25m; single-source `quality_min` & heat-adjusted pace wired into `PrescriptionRecord`; Taper converts excess budget-met days to `REST` |
| 2 | 1-day push sent mandatory `REST` as `"type": "Run"`; transient `GET` error caused duplicate `POST`; hardcoded `06:00`; no 429/5xx retry | `IntervalsClient.push_daily_workout()` deletes stale events on `REST`, propagates 429/5xx errors, cleans duplicates, respects `preferred_run_hour`, and adds bounded 429/5xx retries |
| 2 | Intensity/zone/CSV/CS edge cases (`Easy Run on Track`, `[0,0,0,0,0]` HR zones, `Z6`/`Z7`, partial zones, `Warmup` strength substring, CSV `0.0` descent/temp, CS worsening on faster 4m effort) | Fixed across `intervals_client.py`, `selector.py`, `sanitizer.py`, and `physiology.py` |
| 3 | Plaintext `intervals_api_key` leaked in downloaded & rolling SQLite backups | `database.create_sqlite_backup(scrub_secrets=True)` strips `intervals_api_key` from backup DB copies; `PRAGMA journal_mode=WAL` moved to `init_db()` |
| 3 | API/Auth/Backtester/Frontend/Ops hardening | Protected `/docs`, `/redoc`, `/openapi.json`, and normalized paths in `api_token_guard`; preserved optional fields & persisted `training_modality` in `/api/system/settings`; preserved `INTERVALS_ICU` `lthr_source` & returned clamped values in `/api/calibration`; synced `acwr_danger`/`hrv_z_rest` in `/api/thresholds`; validated `state_tag`; cold-start empty DB returns 200; removed backtester full-history in-sample fallback; escaped `err.message`, replaced inline `onclick` string interpolation with `data-*` delegation, fixed `0` midnight hour parsing, authenticated backup Blob download, pinned Chart.js & pre-cached in `sw.js` (`v5.6.6`), non-root `Dockerfile`, configurable `TZ`, hardened `update.sh`/`gui-update.sh`/`install-shortcuts.sh`, updated `FEATURES.md` |
