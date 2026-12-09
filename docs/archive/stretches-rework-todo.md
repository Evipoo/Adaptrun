# Tasks: Stretches Section Rework

Source plan: `docs/archive/stretches-rework-plan.md` | Source spec: `docs/stretches-rework-design.md`

---

## Task 1: Add `mobility_prefs` persistence and `/api/mobility/prefs` endpoints

**Description:** Add a persisted `mobility_prefs` dictionary to `AthleteConfig` in `backend/config.py` with safe defaults (`preferred_alts: []`, `sound_enabled: true`, `voice_enabled: false`, `transition_sec: 5`, `hold_scale: 1.0`, `rest_sec: 45`), expose `GET /api/mobility/prefs` and `POST /api/mobility/prefs` in `backend/main.py` with input validation/clamping, and include `prefs` in `GET /api/mobility` responses so the frontend hydrates preferences on load.

**Acceptance criteria:**
- [x] `AthleteConfig` loads missing or partial `mobility_prefs` from legacy SQLite settings cleanly using defaults without raising.
- [x] `POST /api/mobility/prefs` validates and clamps `transition_sec` (`0..15`), `hold_scale` (`0.75..1.5`), `rest_sec` (`15..120`), booleans (`sound_enabled`, `voice_enabled`), and `preferred_alts` (list of string IDs), persists to SQLite, and returns the updated prefs.
- [x] `GET /api/mobility` and `GET /api/mobility/prefs` return the persisted preferences object.

**Verification:**
- [x] Tests pass: `pytest tests/test_v570_features.py tests/test_api_integration.py -q --tb=short`
- [x] Manual check: `POST /api/mobility/prefs` persists across a simulated config reload (`export_persisted()` -> `apply_persisted()`).

**Dependencies:** None

**Files likely touched:**
- `backend/config.py`
- `backend/main.py`
- `tests/test_api_integration.py`

**Estimated scope:** Small (3 files)

---

## Task 2: Add `focus_area` targeting and full drill library metadata

**Description:** Extend `build_daily_mobility_plan()` in `backend/mobility.py` to accept an optional `focus_area` (`auto`, `calves`, `hips_quads`, `hamstrings`, `glutes_itb`, `feet_ankles`) that prioritizes matching stretches and updates the plan's focus title/badge, plus add a helper and `GET /api/mobility/library` endpoint (or `library` payload field) returning all Post-Run and Pre-Run drills formatted for the frontend Add/Swap picker.

**Acceptance criteria:**
- [x] `GET /api/mobility?focus_area=calves` (and all 5 non-auto areas) prioritizes matching target-area stretches first and sets `focus_area` in the response while `focus_area=auto` preserves existing auto-tailoring behavior unchanged.
- [x] `GET /api/mobility/library?mode=post_run|pre_run` returns every drill in the requested library with `id`, `name`, `target_area`, `bilateral`, `sec_per_side`, `total_sec`, `duration_label`, `cue`, `benefit`, and `alternative`.
- [x] `compute_mobility_streak()` response includes the 14-day window (`recent_dates`) needed to render the 14-day visual streak strip without extra queries.

**Verification:**
- [x] Tests pass: `pytest tests/test_v570_features.py tests/test_api_integration.py -q --tb=short`
- [x] Manual check: Calling `/api/mobility?focus_area=hamstrings` pins hamstring stretches to the top; `/api/mobility?focus_area=auto` matches baseline output.

**Dependencies:** Task 1

**Files likely touched:**
- `backend/mobility.py`
- `backend/main.py`
- `tests/test_v570_features.py`

**Estimated scope:** Small (3 files)

---

## Checkpoint: After Tasks 1–2 (Backend Foundation)
- [x] `pytest tests/test_v570_features.py tests/test_api_integration.py -q --tb=short` passes
- [x] Legacy config rows load cleanly with default `mobility_prefs`
- [x] Focus-area override and library endpoint return valid JSON

---

## Task 3: Create `frontend/js/stretch_diagrams.js` primitives and 24 Post-Run SVG diagrams

**Description:** Build a zero-dependency ES module `frontend/js/stretch_diagrams.js` with shared dark-theme inline SVG helpers (`viewBox="0 0 220 130"`, floor/wall/bench/step reference geometry, stylized runner limbs/head, glowing target-muscle highlight layer, directional stretch/motion arrows, and `mirror` horizontal flip support) and author distinct, anatomically clear pose diagrams for all 12 Post-Run primary stretches and all 12 Post-Run same-muscle alternatives (24 total).

**Acceptance criteria:**
- [x] `renderStretchDiagram(id, { isAlt, mirror, variant })` returns valid inline `<svg>` markup using AdaptRun CSS variables (`var(--cream)`, `var(--accent)`, `var(--green)`, etc.) and applies horizontal mirroring cleanly when `mirror: true`.
- [x] All 12 `POST_RUN_LIBRARY` primary IDs and all 12 `isAlt: true` variants resolve to 24 distinct, posture-accurate diagrams (e.g., kneeling vs. standing/chair/floor alternatives look clearly different).
- [x] Every diagram includes a highlighted target muscle region and at least one directional cue arrow.

**Verification:**
- [x] Syntax check: `node --check frontend/js/stretch_diagrams.js`
- [x] Manual check: Verify all 24 Post-Run keys return non-empty distinct SVG strings.

**Dependencies:** None (can run in parallel with Tasks 1–2)

**Files likely touched:**
- `frontend/js/stretch_diagrams.js`

**Estimated scope:** Small (1 new file, high content density)

---

## Task 4: Add 12 Pre-Run Dynamic and 8 Strength & Prehab SVG diagrams

**Description:** Complete `frontend/js/stretch_diagrams.js` by authoring distinct pose diagrams for all 6 Pre-Run Dynamic primary drills, all 6 Pre-Run alternatives (12 total), and all 8 Strength & Prehab exercises (8 total), plus a `getAvailableDiagramKeys()` export for automated coverage testing against `backend/mobility.py`.

**Acceptance criteria:**
- [x] All 6 `PRE_RUN_DYNAMIC_LIBRARY` primaries + 6 alternatives and all 8 `STRENGTH_EXERCISES` IDs resolve to distinct, posture-accurate SVGs with directional arrows and highlighted target muscles.
- [x] All 44 drill keys across the entire backend library are covered with zero fallback/placeholder collisions.
- [x] `renderStretchDiagram()` falls back gracefully to a clean generic runner silhouette if an unknown ID is ever passed.

**Verification:**
- [x] Syntax check: `node --check frontend/js/stretch_diagrams.js`
- [x] Automated parity check comparing `backend/mobility.py` IDs against `frontend/js/stretch_diagrams.js` keys confirms 44/44 unique diagrams.

**Dependencies:** Task 3

**Files likely touched:**
- `frontend/js/stretch_diagrams.js`

**Estimated scope:** Small (1 file)

---

## Checkpoint: After Tasks 3–4 (Diagram Coverage)
- [x] `node --check frontend/js/stretch_diagrams.js` succeeds
- [x] 44/44 backend drills (26 primary + 18 alternative) map to unique, valid inline SVGs

---

## Task 5: Rework Stretch cards, 14-day streak strip, focus chips, and synced alt-swap preferences

**Description:** Update the Stretches tab markup, styles, and rendering in `frontend/index.html`, `frontend/js/state.js`, `frontend/js/mobility.js`, and `frontend/styles.css` to display a visible SVG diagram header on every stretch card (updating immediately when swapping primary/alternative), a 14-day visual completion strip in the header summary, 1-click body-area focus chips (`Auto`, `Calves & Achilles`, `Hips & Quads`, `Hamstrings`, `Glutes & ITB`, `Feet & Ankles`), and backend-synced `preferred_alts` via `/api/mobility/prefs`.

**Acceptance criteria:**
- [x] Every Post-Run and Pre-Run stretch card displays its inline SVG diagram header above the cues and updates the SVG immediately when toggling "Swap In" / "Use Primary".
- [x] Toggling a stretch's primary/alternative preference persists via `POST /api/mobility/prefs` and restores automatically on reload.
- [x] The header summary renders a 14-day completion strip from `plan.streak.recent_dates`, and clicking any body-area focus chip reloads `/api/mobility?focus_area=...` with active chip styling.

**Verification:**
- [x] Tests pass: `pytest tests/test_v591_ui_aesthetics.py -q --tb=short`
- [x] Syntax check: `node --check frontend/js/mobility.js frontend/js/state.js frontend/app.js`
- [x] Manual check: Open Stretches tab on desktop and mobile widths; verify cards, diagrams, 14-day strip, focus chips, and alt-swap persistence.

**Dependencies:** Tasks 1, 2, 4

**Files likely touched:**
- `frontend/index.html`
- `frontend/js/state.js`
- `frontend/js/mobility.js`
- `frontend/styles.css`
- `frontend/app.js`

**Estimated scope:** Medium (5 files)

---

## Task 6: Add inline Add / Swap Stretch library picker

**Description:** Add an inline "+ Add Stretch" button and per-card "Swap" / "Remove" controls in `frontend/js/mobility.js` and `frontend/styles.css` backed by `GET /api/mobility/library`, allowing runners to browse the full Post-Run or Pre-Run library (with SVG thumbnails and target-area filter) and swap or add/remove stretches for the current session without disturbing auto-tailoring on mode/duration/focus change.

**Acceptance criteria:**
- [x] Clicking "+ Add Stretch" or a card's "Swap from Library" opens a clean inline drawer/modal listing all library stretches for the current mode with SVG preview, target area, and duration.
- [x] Adding, swapping, or removing a stretch updates the active card list, estimated total duration, and guided session segment queue immediately.
- [x] Switching mode, duration, or body-area focus chip cleanly resets ad-hoc session edits while keeping persisted `preferred_alts` intact.

**Verification:**
- [x] Syntax check: `node --check frontend/js/mobility.js`
- [x] Manual check: Add a stretch, swap an existing stretch, remove a stretch, and verify the guided session reflects the customized order and total time.

**Dependencies:** Task 5

**Files likely touched:**
- `frontend/js/mobility.js`
- `frontend/styles.css`
- `frontend/app.js`

**Estimated scope:** Small (3 files)

---

## Checkpoint: After Tasks 5–6 (Cards & Customization)
- [x] Stretch cards show accurate SVGs and update live on alternative/library swap
- [x] Body-area focus chips and 14-day streak strip work cleanly on desktop and mobile
- [x] Existing UI tests pass (`pytest tests/test_v591_ui_aesthetics.py -q --tb=short`)

---

## Task 7: Upgrade hands-free Guided Session (inline + fullscreen, mirroring, transitions, voice, shortcuts, Wake Lock)

**Description:** Rework the guided session in `frontend/js/mobility.js` and `frontend/styles.css` to include a large hero SVG diagram that automatically mirrors horizontally (`mirror: true`) on Right Side, a configurable transition countdown (default 5s "Get Ready" / "Switch Sides"), an "Up Next" preview strip, a 1-click **Focus / Fullscreen** overlay toggle, opt-in Web Speech API spoken cues (default OFF), hold-time scaling (`0.75×` / `1×` / `1.25×`), keyboard shortcuts (`Space`, `ArrowLeft`, `ArrowRight`, `F`, `Escape`), and Screen Wake Lock with graceful fallback. Audio/transition/scale toggles persist via `POST /api/mobility/prefs`.

**Acceptance criteria:**
- [x] Starting the guided session opens inline by default and toggles cleanly into/out of a distraction-free fullscreen focus overlay with a large hero SVG diagram, breathing countdown ring, and "Up Next" preview.
- [x] Bilateral stretches insert a 5-second (or user-configured) "Switch Sides" transition phase and automatically mirror the hero SVG between Left Side and Right Side.
- [x] Keyboard shortcuts (`Space` pause/resume, `ArrowLeft`/`ArrowRight` prev/next, `F` fullscreen, `Escape` exit fullscreen) work while the session is active, and `speechSynthesis` / `navigator.wakeLock` degrade silently when unavailable.

**Verification:**
- [x] Syntax check: `node --check frontend/js/mobility.js`
- [x] Manual check: Run a full guided session inline and in fullscreen; verify L/R mirroring, 5s transition countdown, chime/voice toggles, and pref persistence across reload.

**Dependencies:** Tasks 1, 4, 5

**Files likely touched:**
- `frontend/js/mobility.js`
- `frontend/styles.css`
- `frontend/app.js`

**Estimated scope:** Medium (3 files)

---

## Task 8: Upgrade Strength & Prehab cards with SVG diagrams, set-tracker pills, and rest countdown

**Description:** Update `renderStrengthPrehab()` in `frontend/js/mobility.js` and styling in `frontend/styles.css` so all 8 Strength & Prehab cards render their dedicated inline SVG diagrams, parse each exercise's `prescription` into tappable set-tracker pills (`Set 1`, `Set 2`, `Set 3`), and optionally trigger a compact configurable rest countdown bar (default 45s, adjustable 30s/45s/60s, with chime + skip) whenever a set is checked off.

**Acceptance criteria:**
- [x] Every Strength & Prehab card renders its dedicated SVG diagram header and tappable set pills matching the number of sets in its `prescription` (e.g., 3 pills for `3 × 8 / side`, 2 pills for `2 × 25s / side`).
- [x] Checking off a set pill highlights the set complete and starts an optional rest countdown bar (with Skip / Pause / +15s controls and chime on completion) without blocking checking other sets.
- [x] Completing all sets updates the card's checked state cleanly and integrates with the existing "Mark Strength Done Today" button.

**Verification:**
- [x] Syntax check: `node --check frontend/js/mobility.js`
- [x] Manual check: Switch to Strength & Prehab mode, verify all 8 diagrams render, tap set pills, and confirm rest countdown runs and clears cleanly.

**Dependencies:** Tasks 1, 4, 5

**Files likely touched:**
- `frontend/js/mobility.js`
- `frontend/styles.css`
- `frontend/app.js`

**Estimated scope:** Small (3 files)

---

## Checkpoint: After Tasks 7–8 (Guided Session & Strength)
- [x] Guided session works end-to-end inline and fullscreen with L/R mirroring, transitions, voice toggle, and keyboard shortcuts
- [x] Strength & Prehab displays all 8 SVG diagrams, tappable set pills, and optional rest countdown

---

## Task 9: Add regression & Playwright tests and update PWA service worker cache

**Description:** Create `tests/test_stretches_rework.py` covering backend preference persistence/validation, `focus_area` targeting, `/api/mobility/library`, 44/44 SVG diagram coverage parity between `backend/mobility.py` and `frontend/js/stretch_diagrams.js`, and Playwright browser verification of cards, SVG rendering, focus chips, guided session inline/fullscreen + L/R mirroring, and Strength set pills. Update `frontend/sw.js` to precache `/static/js/stretch_diagrams.js` and bump `CACHE_NAME`.

**Acceptance criteria:**
- [x] `tests/test_stretches_rework.py` passes all backend unit/API tests, 44-diagram parity checks, and browser UI tests.
- [x] `frontend/sw.js` includes `/static/js/stretch_diagrams.js` in `STATIC_ASSETS` and bumps `CACHE_NAME`.
- [x] Full test suite `pytest -q --tb=short` passes with zero regressions.

**Verification:**
- [x] Scoped test run: `pytest tests/test_stretches_rework.py -q --tb=short`
- [x] Full suite: `pytest -q --tb=short`

**Dependencies:** Tasks 6, 7, 8

**Files likely touched:**
- `tests/test_stretches_rework.py`
- `frontend/sw.js`

**Estimated scope:** Small (2 files)

---

## Checkpoint: Complete
- [x] All acceptance criteria in `docs/stretches-rework-design.md` verified
- [x] Full `pytest -q --tb=short` passes with zero regressions
- [x] Ready for review
