# Implementation Plan: UI Progressive Disclosure & Jargon Info Indicators (V1)

Source spec: `docs/ui-progressive-disclosure-spec.md`

## Overview

Reduce default visual density on AdaptRun's daily/core tabs (`Today`, `Calendar`, `Plan`) by wrapping secondary sections in native `<details class="section-drawer">` elements that always reset to collapsed on reload, while introducing a zero-dependency inline info-indicator (`ⓘ`) and floating popover system (`frontend/js/glossary.js`) for 18 physiology terms across all tabs. No backend changes or third-party dependencies are required.

## Architecture Decisions

1. **Native `<details class="section-drawer">` with zero `localStorage` persistence:** Reuses the browser's built-in accessible disclosure primitive and AdaptRun's existing `.quick-drawer` visual tokens while guaranteeing every reload starts clean and collapsed.
2. **Chart.js resize-on-open hook:** `loadChart` and `bioChart` live inside `#todayChartsDrawer`. A `toggle` listener on `#todayChartsDrawer` calls `resize()` (or re-renders from cached dashboard state if needed) when `open === true` so Chart.js never renders at `0×0` inside a hidden container.
3. **Single floating `#infoPopover` on `document.body`:** Delegated event handling in `frontend/js/glossary.js` renders one reusable tooltip popover anchored via `getBoundingClientRect()` with top/bottom flip and horizontal viewport clamping (`12px` margin). This prevents clipping inside `.card` / `.table-wrap` / `<details>` containers and works reliably at 390px mobile width.
4. **Summary click isolation:** Clicking `.info-tip-btn` inside a `<summary>` calls `event.preventDefault(); event.stopPropagation();` so tapping `ⓘ` on mobile/desktop explains the term without toggling the parent `<details>`.
5. **Preserve all existing DOM IDs and palette tokens:** Existing IDs (`#kpiGrid`, `#heroTodayCard`, `#lastExecutionStrip`, `#loadChart`, `#bioChart`, `#scheduleGrid`, `#macroChart`, `#calendarBoard`, `#racesTable`) and CSS variables tested by `tests/test_v591_ui_aesthetics.py` and `tests/test_mobile_calendar_browser.py` remain untouched.

## Dependency Graph

```
Task 1: Glossary module, floating popover & shared drawer CSS
   │
   ├──► Task 2: Today & Calendar collapsible drawers + Chart.js resize-on-open
   ├──► Task 3: Plan collapsible drawers + dynamic race-count summary
   ├──► Task 4: Info indicators on Today, Calendar & Plan
   └──► Task 5: Info indicators on Lab, HR Zones & System
           │
           ▼
   Task 6: Static + Playwright browser tests & SW cache bump
```

## Task List

### Phase 1: Foundation
- [ ] Task 1: Create `frontend/js/glossary.js`, floating `#infoPopover` controller, and shared `.section-drawer` / `.info-tip-btn` CSS

### Checkpoint: Foundation
- [ ] Existing UI & browser tests pass (`pytest tests/test_v591_ui_aesthetics.py tests/test_mobile_calendar_browser.py -q --tb=short`)
- [ ] Popover opens on hover, focus, and tap; closes on `Escape` and outside click

### Phase 2: Progressive Disclosure Drawers
- [ ] Task 2: Collapse Today trend charts (`#todayChartsDrawer`) with Chart.js resize-on-open and Calendar weather strip (`#calWeatherDrawer`)
- [ ] Task 3: Collapse secondary Plan cards behind `<details class="section-drawer">` with dynamic Race Manager count badge

### Checkpoint: Progressive Disclosure
- [ ] Today shows Hero, Last Execution Strip, Week Progress, and 4 KPI cards; Trend Charts start collapsed and render cleanly on expand
- [ ] Plan shows Next 7 Days Preview and 104-Week Macrocycle; remaining 6 sections start collapsed
- [ ] Calendar board remains visible; 5-day weather strip starts collapsed
- [ ] Reloading resets every drawer to collapsed

### Phase 3: Jargon Info Indicators
- [ ] Task 4: Wire `ⓘ` info indicators across Today, Calendar, and Plan
- [ ] Task 5: Wire `ⓘ` info indicators across Lab, HR Zones, and System

### Phase 4: Verification & Polish
- [ ] Task 6: Add static + Playwright desktop/mobile regression tests (`tests/test_ui_progressive_disclosure.py`) and bump `frontend/sw.js` cache version

### Checkpoint: Complete
- [ ] All acceptance criteria in `docs/ui-progressive-disclosure-spec.md` verified
- [ ] Full `pytest -q --tb=short` passes with zero regressions
- [ ] Ready for review

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Chart.js renders `0×0` inside closed `<details>` on Today | High | Listen for `toggle` on `#todayChartsDrawer` and call `state.loadChart?.resize()` / `state.bioChart?.resize()` (or re-render via `renderLoadAndBioCharts(state.lastDashboardData)` if canvas width is 0) |
| Clicking `ⓘ` inside a `<summary>` accidentally opens/closes the drawer | Med | In `glossary.js` click handler, call `e.preventDefault()` and `e.stopPropagation()` whenever the target is `.info-tip-btn` |
| Tooltip clips off-screen on 390px mobile or inside overflow-hidden cards | Med | Mount `#infoPopover` on `document.body` with fixed/absolute viewport coordinates clamped to `[12px, innerWidth - width - 12px]` |
| Breaking existing static assertions in `test_v591_ui_aesthetics.py` or Playwright checks in `test_mobile_calendar_browser.py` | High | Keep all existing element IDs, palette tokens, and calendar mobile toggle structure intact; run both test files at every checkpoint |
| Stale cached JS/CSS in PWA service worker | Low | Bump `CACHE_NAME` in `frontend/sw.js` and add `./js/glossary.js` to precached assets if `sw.js` lists individual JS files |

## Open Questions

None — all open questions were resolved in `docs/ui-progressive-disclosure-spec.md`.
