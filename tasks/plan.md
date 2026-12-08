# Implementation Plan: Stretches Section Rework

Source spec: `docs/stretches-rework-design.md`

## Overview

Rework AdaptRun's Stretches tab (`#mobility`) across all three modes — **Post-Run / Daily**, **Pre-Run Dynamic**, and **Strength & Prehab** — so daily mobility routines are visual, customizable, and hands-free on the floor. Every one of the 44 drills (26 primary movements and 18 same-muscle alternatives) receives a dedicated, theme-matched inline SVG pose diagram with highlighted target muscles and directional cues. The rework adds a 14-day visual streak strip, body-area focus chips, an inline Add/Swap stretch picker, an upgraded guided session (inline by default with 1-click Focus/Fullscreen overlay, L/R diagram mirroring, 5s transition countdowns, opt-in Web Speech API cues, keyboard shortcuts, and Screen Wake Lock), tappable Strength set-tracker pills with an optional rest countdown, and backend-persisted mobility preferences in `cfg`.

## Architecture Decisions

1. **All 3 modes unified (44 distinct inline SVGs):** Author one modular ES file (`frontend/js/stretch_diagrams.js`) using shared dark-theme SVG primitives (floor/wall/bench references, stylized runner figure, glowing target-muscle highlight layer, directional arrows, and horizontal mirroring for Left/Right sides) covering all 26 primary drills and all 18 same-muscle alternatives with zero external image requests or build steps.
2. **Backend-persisted preferences in `cfg`:** Store `mobility_prefs` (preferred alternative swaps, chime on/off, voice cues on/off, transition seconds, hold-time scale, strength rest seconds) in `backend/config.py` alongside existing `mobility_completed_dates`, exposed via `GET/POST /api/mobility/prefs` with backward-compatible defaults so desktop and phone stay in sync over LAN.
3. **Inline guided session + CSS Focus/Fullscreen overlay:** Keep one guided session renderer in `frontend/js/mobility.js` that defaults to an inline panel above the grid and toggles into a distraction-free fullscreen overlay via a CSS class (plus optional `Escape` / `F` shortcut), avoiding duplicated timer state.
4. **Rep-native Strength & Prehab tracking:** Rather than forcing rep-based strength exercises into a hold timer, parse each exercise's prescription into tappable set pills (`Set 1` / `Set 2` / `Set 3`) that optionally start a lightweight 45–60s rest countdown.
5. **Graceful degradation for browser APIs:** Guard `navigator.wakeLock` and `window.speechSynthesis` so unsupported browsers or non-HTTPS LAN origins never throw or block the guided session timer.

## Dependency Graph

```
Task 1: Backend mobility_prefs (config + /api/mobility/prefs)
   │
   ├──► Task 2: Backend focus_area override & full library endpoint
   │       │
   │       ├──► Task 5: Reworked stretch cards, focus chips, 14d strip & pref sync
   │       │       │
   │       │       ├──► Task 6: Inline Add / Swap stretch library picker
   │       │       ├──► Task 7: Hands-free guided session (inline + fullscreen, voice, Wake Lock)
   │       │       └──► Task 8: Strength & Prehab diagrams, set pills & rest timer
   │       │               │
Task 3: SVG diagram engine + 24 Post-Run diagrams (parallel with Tasks 1-2)
   │                        │
   └──► Task 4: 12 Pre-Run + 8 Strength SVG diagrams
                            │
                            ▼
                  Task 9: Regression & Playwright tests + SW cache bump
```

## Task List

### Phase 1: Backend Foundation
- [x] Task 1: Add `mobility_prefs` persistence in `backend/config.py` and `/api/mobility/prefs` endpoints in `backend/main.py`
- [x] Task 2: Add `focus_area` targeting and full drill library metadata in `backend/mobility.py` and `backend/main.py`

### Checkpoint: Backend Foundation
- [x] `pytest tests/test_v570_features.py tests/test_api_integration.py -q --tb=short` passes
- [x] Preferences persist across reloads with safe defaults on legacy SQLite settings

### Phase 2: Inline SVG Diagram Library (44 Drills)
- [x] Task 3: Build `frontend/js/stretch_diagrams.js` primitives and all 24 Post-Run SVG diagrams (12 primary + 12 alternative)
- [x] Task 4: Add all 12 Pre-Run Dynamic and 8 Strength & Prehab SVG diagrams plus registry lookup helper

### Checkpoint: Diagram Coverage
- [x] All 44 drill keys (26 primary + 18 alternative) resolve to unique, valid inline SVG markup with mirror support

### Phase 3: Reworked Cards, Focus Chips & Customization
- [x] Task 5: Rework Stretch cards with SVG headers, 14-day completion strip, body-area focus chips, and synced alt-swap preferences
- [x] Task 6: Add inline Add / Swap Stretch library picker for on-the-fly session customization

### Checkpoint: Cards & Customization
- [x] Cards display accurate SVGs and swap SVGs when toggling alternatives
- [x] Body-area focus chips re-tailor the routine in 1 click; Add/Swap picker modifies today's session cleanly

### Phase 4: Hands-Free Guided Session & Strength Tracker
- [x] Task 7: Upgrade Guided Session with mirrored hero SVG, 5s transition countdown, Up Next preview, Focus/Fullscreen toggle, opt-in voice cues, keyboard shortcuts, and Wake Lock
- [x] Task 8: Upgrade Strength & Prehab cards with SVG diagrams, tappable set-tracker pills, and optional 45–60s rest countdown

### Checkpoint: Guided Session & Strength
- [x] Guided session runs end-to-end in both inline and fullscreen modes with L/R mirroring and transitions
- [x] Strength set pills track sets and trigger optional rest countdown cleanly

### Phase 5: Verification & Polish
- [x] Task 9: Add `tests/test_stretches_rework.py` (API, diagram coverage, UI/Playwright checks) and update `frontend/sw.js` precache

### Checkpoint: Complete
- [x] All acceptance criteria in `docs/stretches-rework-design.md` verified
- [x] Full `pytest -q --tb=short` passes with zero regressions
- [x] Ready for review

## Risks and Mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Legacy SQLite `settings` rows lack `mobility_prefs` | High | Merge loaded JSON over `DEFAULT_MOBILITY_PREFS` in `config.py` and clamp/sanitize numeric bounds (`transition_sec`, `hold_scale`, `rest_sec`) |
| `navigator.wakeLock` or `speechSynthesis` unavailable on non-HTTPS LAN or headless browsers | Med | Wrap both in feature detection + `try/catch`, hide or disable unsupported toggles gracefully without interrupting the countdown |
| Visual clutter or unreadable poses across 44 hand-authored SVGs | High | Enforce a shared `viewBox="0 0 220 130"` coordinate system, clean floor/wall guides, high-contrast muscle highlight accent, and directional arrows |
| Ad-hoc session edits conflicting with mode/duration/focus switches | Med | Keep session additions/removals in transient UI state that resets cleanly on mode/duration/focus change while preserving backend `preferred_alts` |
| Stale cached JS/CSS in PWA service worker | Low | Add `/static/js/stretch_diagrams.js` to `STATIC_ASSETS` and bump `CACHE_NAME` in `frontend/sw.js` |

## Parallelization Opportunities

- **Tasks 3–4** (frontend SVG diagram module `frontend/js/stretch_diagrams.js`) have zero runtime dependency on **Tasks 1–2** (backend prefs and focus API) and can be built in parallel.
- **Tasks 6, 7, and 8** can be implemented sequentially or in parallel once Task 5 establishes the reworked card layout and state wiring in `frontend/js/mobility.js`.

## Open Questions

None — all design decisions were locked in `docs/stretches-rework-design.md`.
