# Stretches Section Rework — Design Document

This design specifies a full rework of AdaptRun's Stretches tab (`#mobility`) across all three modes — Post-Run / Daily, Pre-Run Dynamic, and Strength & Prehab — to make daily mobility routines easier to follow, customize, and execute hands-free. Every one of the 42 drills (25 primary movements and 17 same-muscle alternatives; originally 44 before `legs_up_breathing` was removed on 2026-12-27) receives a dedicated, theme-matched inline SVG pose diagram with highlighted target muscles and directional cues, shown both in stretch card headers and enlarged (with automatic Left/Right mirroring) inside an upgraded guided session that supports inline and fullscreen focus modes, transition countdowns, optional spoken voice cues, keyboard shortcuts, and screen Wake Lock. On-the-fly body-area focus chips, an inline Add/Swap stretch picker, tappable strength set-tracker pills with an optional rest timer, a 14-day completion strip, and backend-persisted preferences in `cfg` complete the rework.

## Terms

- **Stretch card**: The UI card displaying a single stretch or drill, its diagram, form cues, target muscle, and alternative swap. *Avoid: tile, exercise row.*
- **Guided session**: The active timed walkthrough that steps through each stretch and side with countdowns, diagrams, and audio/visual cues. *Avoid: timer card, player.*

## Why

The user wants to rework the Stretches section to make it easier to use during real pre-run, post-run, and strength/prehab sessions, add practical usability features that reduce friction on the floor, and add clear visual diagrams showing how to perform every stretch.

## Locked decisions

### Scope of modes in the Stretches tab (Q1)

**Decision: Cover all three modes — Post-Run / Daily, Pre-Run Dynamic, and Strength & Prehab (44 total drills) with a unified card layout and diagrams across the whole tab.**

| Option | User experience | Technical correctness | Risk | Cost |
| --- | --- | --- | --- | --- |
| A. Post-Run / Daily and Pre-Run Dynamic only (36 total drills with alternatives; leave Strength & Prehab untouched) | mixed | good | good | good |
| **B. All three modes — Post-Run, Pre-Run, and Strength & Prehab (44 total drills; unified card layout and diagrams across the whole tab)** | **good** | **good** | **mixed** | **good** |
| C. Post-Run / Daily stretches only (24 total stretches; narrowest scope focused on daily recovery) | poor | good | good | good |

**Why chosen and trade-offs:** Covering all three modes keeps the Stretches tab visually coherent so switching to Strength & Prehab never drops the runner back into legacy text-only cards, while adding only 8 exercises on top of the 36 stretches. Its weakest axis is risk: Strength & Prehab is rep-based rather than hold-timer based, so the implementation must use rep/set tracking rather than forcing a hold countdown onto strength sets (resolved in Q7).

- **Option A rejected:** Leaves Strength & Prehab visually inconsistent with the rest of the tab.
- **Option C rejected:** Leaves both Pre-Run Dynamic warmups and Strength & Prehab without diagrams or UX upgrades.

### Diagram style and rendering format (Q2)

**Decision: Custom clean inline SVG pose illustrations — minimalist runner figures with highlighted target muscles, directional arrows, and theme-matched strokes.**

| Option | User experience | Technical correctness | Risk | Cost |
| --- | --- | --- | --- | --- |
| **A. Custom clean SVG pose illustrations — minimalist runner figures with highlighted target muscles, directional arrows, and theme-matched strokes (instant load, crisp at any size)** | **good** | **good** | **good** | **good** |
| B. Generated static raster illustrations (WebP/PNG) stored locally under `frontend/assets/stretches/` | good | mixed | mixed | mixed |
| C. Animated SVG diagrams — 2-frame or keyframed SVG motion for dynamic drills and static holds | good | mixed | mixed | good |

**Why chosen and trade-offs:** Custom inline SVGs match AdaptRun's dark theme CSS variables natively, load instantaneously with zero external asset requests, stay razor-sharp across desktop and mobile displays, and allow clean color-highlighting of the target muscle group, directional arrows, and automatic horizontal mirroring for Left/Right sides. It is best or tied on every axis; it trades away the anatomical shading of raster art (B) and continuous motion loops (C) in favor of clarity, zero asset bloat, and maintainability in a zero-build vanilla ES-module frontend.

- **Option B rejected:** Adds binary asset weight, cannot dynamically adapt to theme tokens or cleanly highlight muscle regions without regenerating images, and is harder to iterate on.
- **Option C rejected:** Adds keyframe animation authoring and maintenance complexity across 44 poses while providing marginal benefit for static holds.

### On-the-fly routine customization and body-area targeting (Q6)

**Decision: Quick body-area focus chips (`Auto`, `Calves & Achilles`, `Hips & Quads`, `Hamstrings`, `Glutes & ITB`, `Feet & Ankles`) plus an inline Add / Swap Stretch picker drawing from the full library for today's session.**

| Option | User experience | Technical correctness | Risk | Cost |
| --- | --- | --- | --- | --- |
| **A. Quick body-area focus chips + an inline Add / Swap Stretch picker from the full library for today's session** | **good** | **good** | **good** | **good** |
| B. Full routine builder — drag-and-drop reorder, add/remove stretches, and save multiple named custom routines | mixed | mixed | mixed | good |
| C. Quick body-area focus chips only — 1-tap override of today's target area, keeping only each stretch's built-in primary/alternative swap | mixed | good | good | good |

**Why chosen and trade-offs:** One-tap body-area focus chips solve the most common need ("my calves are tight today") in a single click without waiting for a `[niggle]` log, while a lightweight inline Add / Swap picker lets the runner pull in any stretch from the library for the current session without the UI and storage complexity of managing saved custom routine templates. It is best or tied on every axis.

- **Option B rejected:** Over-engineers routine CRUD and drag-and-drop management that runners rarely maintain once daily auto-tailoring exists.
- **Option C rejected:** Prevents adding or swapping in an arbitrary stretch from the library when a runner wants a specific movement not in the auto-generated set.

### Persistence of mobility preferences (Q8)

**Decision: Persist mobility preferences in backend SQLite settings (`cfg`) via a dedicated `/api/mobility/prefs` endpoint, alongside the existing `cfg.mobility_completed_dates`.**

| Option | User experience | Technical correctness | Risk | Cost |
| --- | --- | --- | --- | --- |
| **A. Backend SQLite settings (`cfg` via a small `/api/mobility/prefs` endpoint) — syncs preferred swaps and timer settings across desktop and phone on the network** | **good** | **good** | **mixed** | **good** |
| B. Browser `localStorage` only — zero backend changes and instant saves, but preferences stay per-device/per-browser | mixed | good | good | good |

**Why chosen and trade-offs:** Runners commonly check AdaptRun on desktop and open it on a phone on the floor to stretch; storing mobility preferences (preferred primary/alternative swaps, voice cues on/off, chime on/off, transition seconds, hold-time scaling) in `cfg` keeps everything synchronized across devices. Its weakest axis is risk: adding a persisted preferences dictionary to `config.py` requires backward-compatible defaults when loading older SQLite databases.

- **Option B rejected:** Forces the runner to reconfigure preferred alternative swaps and audio settings separately on desktop and mobile browsers.

## Routine choices

- **Usability feature bundle (Q3):** Include (A) hands-free guided session (transition countdowns, optional Web Speech API voice cues, Space/Arrow keyboard shortcuts, Screen Wake Lock), (B) on-the-fly routine customization (body-area focus chips + Add/Swap library picker), and (C) saved preferences & a 14-day visual completion strip. Exclude Today tab quick-launch card (D) to keep the Today tab uncluttered.
- **Diagram placement & mirroring (Q4):** Render a visible inline SVG diagram header on every stretch card (keeping form cues and "Why today" visible below) plus a large hero diagram inside the guided session that automatically mirrors horizontally (`scaleX(-1)`) when switching between Left Side and Right Side.
- **Guided session presentation (Q5):** Render the guided session as an inline panel by default above the stretch grid, with a 1-click **Focus / Fullscreen** toggle that expands the same component into a distraction-free floor-readable overlay with an "Up Next" preview.
- **Strength & Prehab interaction (Q7):** Give all 8 Strength & Prehab cards dedicated SVG diagrams and tappable set-tracker pills (`Set 1` / `Set 2` / `Set 3` derived from the exercise prescription) that optionally trigger a configurable rest countdown (`rest_sec` validated to `15–120s`, default `45s`) when checked off, alongside the existing Mark Strength Done button.
- **Diagram coverage for alternatives (Q9):** Author a distinct, anatomically accurate SVG pose diagram for all 44 drills (all 26 primary movements and all 18 same-muscle alternatives) so swapping to an alternative updates the visual pose to match.
- **Default audio & transition settings (Q10):** Initialize new `cfg` mobility preferences to a **5-second** Get Ready / Switch Sides transition countdown, **Chimes ON**, and **Spoken Voice Cues OFF** (opt-in so it never speaks unexpectedly in a quiet room), with every toggle 1-click adjustable during a session.

## Verified facts

- `backend/mobility.py` defines three drill libraries: `POST_RUN_LIBRARY` (11 stretches, each with a `same-muscle alternative` = 22 total, after removing `legs_up_breathing` on 2026-12-27), `PRE_RUN_DYNAMIC_LIBRARY` (6 drills, each with an `alternative` = 12 total), and `STRENGTH_EXERCISES` (8 rep-based exercises, no alternatives) — 42 total drills.
- `backend/main.py` exposes `GET /api/mobility`, `POST /api/mobility/complete`, `POST /api/mobility/prefs`, `GET /api/strength`, and `POST /api/strength/complete`. `GET /api/mobility` applies `hold_scale` (`0.75–1.50`, rejecting `NaN`/booleans) to `estimated_total_sec`/`estimated_total_min` without double-scaling individual stretches, and `normalize_mobility_prefs()` validates `preferred_alts` against real drill IDs and bounds `rest_sec` to `15–120s`.
- **Key-scoped UI prefs & cache isolation (2026-12-25):** UI-only settings such as `mobility_prefs` are saved via `database.save_setting_key()` / `ENGINE_KEYS` diffing in `save_settings()`, so toggling mobility prefs never bumps `_ENGINE_VERSION` or evicts the engine-state LRU cache (`_STATE_CACHE`). Mobility/strength GET endpoints do not persist daily plans (`persist_plan=False`).
- `POST /api/mobility/complete` and `POST /api/strength/complete` reject future completion dates with HTTP 400; `heavy_strength_yesterday` reordering is skipped when an explicit body-area `focus_area != 'auto'` is selected.
- `cfg.mobility_completed_dates` is already persisted in SQLite retaining the last 90 days of ISO completion dates, so the 14-day visual streak strip requires no new database table or migration.
- `frontend/js/mobility.js`, `frontend/js/stretch_diagrams.js`, and `frontend/js/stretch_figure.js` implement the shipped inline SVG diagrams (all 42 drills), guided session timer (inline & fullscreen, Web Audio chimes, optional Web Speech cues, keyboard shortcuts, Wake Lock), body-area focus chips, Add/Swap library picker, strength set-tracker pills with rest timer, and 14-day completion strip.
- `frontend/index.html` houses the Stretches tab in `<section id="mobility" class="tab-panel">` with mode presets (`post_run`, `pre_run`, `strength`) and duration presets (`5`, `8`, `10` min).

## Risks

- **Backward compatibility of `cfg` persistence:** Adding `mobility_prefs` to `backend/config.py` must default cleanly when loading existing SQLite settings rows that lack the key, and validate incoming payloads on `POST /api/mobility/prefs`.
- **Browser API availability for hands-free features:** `navigator.wakeLock` (Screen Wake Lock API) and `window.speechSynthesis` (Web Speech API) are unavailable or restricted in some browsers/contexts (e.g., non-HTTPS LAN origins or headless browsers); both must degrade gracefully without breaking the guided session timer.
- **SVG visual clarity across 44 poses:** Hand-crafting 44 distinct poses requires a consistent coordinate system, shared figure/limb helpers, clear floor/wall/bench reference lines, and distinct muscle-highlight colors so every pose is immediately readable at both card-header size and fullscreen size.
- **State interaction between auto-tailoring and session customization:** Switching modes (`post_run` / `pre_run`), durations (`5m` / `8m` / `10m`), or body-area focus chips should cleanly reset or reconcile ad-hoc session additions/removals without losing saved primary/alternative swap preferences.

## Deferred

None — all branches of the rework were decided during the interview.

## Open threads

None.
