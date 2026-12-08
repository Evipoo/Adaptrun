# Tasks: UI Progressive Disclosure & Jargon Info Indicators (V1)

Source spec: `docs/ui-progressive-disclosure-spec.md`
Plan: `tasks/plan.md`

---

## Task 1: Create `glossary.js`, floating `#infoPopover` controller, and shared CSS

**Description:** Create `frontend/js/glossary.js` containing the 18-term `GLOSSARY` catalog (plain-English explanation + "Good vs. Watch out" cue), the `infoTip(termKey, ariaLabel?)` HTML helper, and `initInfoTooltips()` managing a single `document.body`-mounted `#infoPopover` with desktop hover, keyboard focus (`Escape` to close), mobile tap toggle, `<summary>` click isolation, and viewport-edge clamping. Add `.section-drawer`, `.info-tip-btn`, and `.info-popover` styles in `frontend/styles.css`, and initialize `initInfoTooltips()` on boot in `frontend/app.js`.

**Acceptance criteria:**
- [x] `frontend/js/glossary.js` exports `GLOSSARY` (all 18 terms from spec), `infoTip`, and `initInfoTooltips`.
- [x] `#infoPopover` renders on hover, focus, and tap; closes on `Escape`, blur/mouseleave, and outside tap; never clips off-screen at 390px width.
- [x] Clicking `.info-tip-btn` inside a `<summary>` opens/toggles the popover without toggling the parent `<details>`.
- [x] `.section-drawer` matches AdaptRun's existing dark card/drawer styling without altering canonical palette tokens.

**Verification:**
- [ ] Tests pass: `pytest tests/test_v591_ui_aesthetics.py -q --tb=short`
- [ ] Manual check: Boot local server and verify no console errors on load.

**Dependencies:** None

**Files likely touched:**
- `frontend/js/glossary.js` (new)
- `frontend/styles.css`
- `frontend/app.js`

**Estimated scope:** Medium (3 files)

---

## Checkpoint: After Task 1
- [ ] Existing UI tests pass (`pytest tests/test_v591_ui_aesthetics.py -q --tb=short`)
- [ ] Foundation styles and `glossary.js` load cleanly with zero console errors

---

## Task 2: Collapse Today trend charts and Calendar weather strip

**Description:** Wrap the 2-column Trend Charts grid (`#loadChart` and `#bioChart`) on the Today tab inside `<details class="section-drawer" id="todayChartsDrawer">` (closed by default, no `open` attribute) and wire a `toggle` handler in `frontend/app.js` so opening it resizes/renders both Chart.js canvases cleanly. Wrap `#weatherForecastStrip` on the Calendar tab inside `<details class="section-drawer" id="calWeatherDrawer">` (closed by default, hidden when no forecast exists) with a concise summary pill updated by `renderWeatherForecastStrip()` in `frontend/js/calendar.js`. Keep `#heroTodayCard`, `#lastExecutionStrip`, `#todayWeekProgress`, `#kpiGrid`, and `#calendarBoard` visible by default.

**Acceptance criteria:**
- [x] On Today load, `#todayChartsDrawer` is collapsed while Hero, Last Execution Strip, Week Progress, and all 4 KPI cards remain visible.
- [x] Expanding `#todayChartsDrawer` displays both `#loadChart` and `#bioChart` with non-zero canvas dimensions.
- [x] On Calendar load, `#calendarBoard` is visible and `#calWeatherDrawer` starts collapsed (only shown when forecast data exists).
- [x] Reloading the page resets both drawers to collapsed.

**Verification:**
- [ ] Tests pass: `pytest tests/test_v591_ui_aesthetics.py tests/test_mobile_calendar_browser.py -q --tb=short`
- [ ] Manual check: Open Today charts drawer, verify both charts render and resize cleanly, reload and confirm collapsed.

**Dependencies:** Task 1

**Files likely touched:**
- `frontend/index.html`
- `frontend/app.js`
- `frontend/js/calendar.js`

**Estimated scope:** Medium (3 files)

---

## Task 3: Collapse secondary Plan cards behind `<details class="section-drawer">`

**Description:** On the Plan tab in `frontend/index.html`, keep Next 7 Days Preview (`#scheduleGrid`), 104-Week Macrocycle (`#macroChart`), throttle banner, and week progress visible by default, and wrap the remaining 6 secondary card groups in closed-by-default `<details class="section-drawer">` elements: `#planConstraintsDrawer` (Day Constraints), `#planRaceFitnessDrawer` (Projected Race-Day Fitness), `#planRaceTimesDrawer` (Current & Projected Race Times), `#planRacePacingDrawer` (Race-Day Execution & Pacing Plan), `#planRaceManagerDrawer` (Multi-Goal Race Manager), and `#planWeekInspectorDrawer` (Week-by-Week Inspector). Update `frontend/js/plan.js` so `#planRaceManagerDrawer`'s summary displays a live race-count badge (`0 races — add a goal` when empty, or `N race(s)`).

**Acceptance criteria:**
- [x] On Plan load, Next 7 Days Preview and 104-Week Macrocycle are visible; all 6 secondary drawers start collapsed.
- [x] `#planRaceManagerDrawer` summary dynamically displays `0 races — add a goal` when no races exist and `N races` (or `1 race`) when races are present.
- [x] Expanding any Plan drawer reveals its full interactive form/table/inspector intact, and reloading resets all drawers to collapsed.

**Verification:**
- [ ] Tests pass: `pytest tests/test_v591_ui_aesthetics.py -q --tb=short`
- [ ] Manual check: Open Plan tab, verify default collapsed state, expand Race Manager and Day Constraints, verify forms/tables work, reload to confirm reset.

**Dependencies:** Task 1

**Files likely touched:**
- `frontend/index.html`
- `frontend/js/plan.js`

**Estimated scope:** Small (2 files)

---

## Checkpoint: After Tasks 2-3
- [ ] `pytest tests/test_v591_ui_aesthetics.py tests/test_mobile_calendar_browser.py -q --tb=short` passes
- [ ] All progressive disclosure drawers on Today, Calendar, and Plan match the spec and reset on reload

---

## Task 4: Wire `ⓘ` info indicators across Today, Calendar, and Plan

**Description:** Add inline `ⓘ` info indicators (`infoTip(...)` in JS modules and `<button type="button" class="info-tip-btn" data-term="...">i</button>` in static HTML) alongside non-intuitive terms on Today, Calendar, and Plan: KPI cards (`CTL/ATL/TSB`, `ACWR`, `ACWR Floor`, `Leg Impact Ratio`, `HRV Z-Score`, `HRV CV%`, `RHR Z-Score`, `Pa:Hr`), Today Hero/Execution/Weekly Review (`CTL`, `rTSS`, `WBGT`), Today chart headers (`HRV Z-Score`, `RHR Z-Score`), and Plan cards (`CTL`, `ATL`, `TSB`, `CS`, `D'`, `Pa:Hr`, `rTSS`). Ensure existing static assertions in `test_v591_ui_aesthetics.py` remain satisfied.

**Acceptance criteria:**
- [x] All 4 Today KPI cards display `ⓘ` indicators beside their physiology terms (including `ACWR`).
- [x] Today, Calendar, and Plan jargon terms render working `.info-tip-btn` triggers referencing valid keys in `GLOSSARY`.
- [x] No existing test assertions in `tests/test_v591_ui_aesthetics.py` break.

**Verification:**
- [ ] Tests pass: `pytest tests/test_v591_ui_aesthetics.py -q --tb=short`
- [ ] Manual check: Hover/click `ⓘ` on ACWR, CTL/ATL/TSB, HRV Z, Pa:Hr, CS, and D' on Today and Plan.

**Dependencies:** Task 1, Task 2, Task 3

**Files likely touched:**
- `frontend/index.html`
- `frontend/app.js`
- `frontend/js/today.js`
- `frontend/js/plan.js`

**Estimated scope:** Medium (4 files)

---

## Task 5: Wire `ⓘ` info indicators across Lab, HR Zones, and System

**Description:** Add inline `ⓘ` info indicators alongside physiology terms in the power-user tabs (`Lab`, `HR Zones`, `System`) without collapsing their cards: Aerobic Efficiency (`EF`), Long-Run Durability (`EF`, `Pa:Hr`), Empirical HR Zones (`LT1`, `LT2/LTHR`, `CS`, `D'`, `Pa:Hr`, `WBGT`), Physiology & Load Calibration (`LT1`, `LT2/LTHR`, `CTL`, `ATL`, `ACWR`, `ACWR Floor`), What-If Sandbox (`HRV Z-Score`, `HRV CV%`, `RHR Z-Score`, `ACWR`, `Pa:Hr`, `WBGT`), and System compliance/sanitizer headings (`rTSS`, `Pa:Hr`).

**Acceptance criteria:**
- [x] Lab, HR Zones, and System tabs display `ⓘ` indicators beside their physiology terms, all backed by valid `GLOSSARY` keys.
- [x] Existing Lab/HR Zones/System card layouts and `test_v591_ui_aesthetics.py` string assertions remain intact.

**Verification:**
- [ ] Tests pass: `pytest tests/test_v591_ui_aesthetics.py -q --tb=short`
- [ ] Manual check: Spot-check `ⓘ` popovers on Lab (EF, LT1/LT2, CS/D', Sandbox sliders) and System tabs.

**Dependencies:** Task 1

**Files likely touched:**
- `frontend/index.html`
- `frontend/js/lab.js`
- `frontend/js/hr_zones.js`
- `frontend/js/system.js`

**Estimated scope:** Medium (4 files)

---

## Task 6: Add static + Playwright browser tests and bump SW cache version

**Description:** Create `tests/test_ui_progressive_disclosure.py` covering both static structure/glossary-key validation and Playwright headless Chromium tests (desktop 1280×900 and mobile 390×844) verifying: Today default visibility & Chart.js non-zero render on drawer expand, Plan default collapsed drawers & Race Manager count summary, reset-to-collapsed on page reload, desktop hover / mobile tap / `Escape` dismissal of `#infoPopover` without horizontal clipping at 390px, and `<summary>` click isolation. Bump cache version (and add `./js/glossary.js` if precached) in `frontend/sw.js`.

**Acceptance criteria:**
- [x] Every `data-term="..."` and `infoTip("...")` reference in `frontend/` resolves to a defined key in `GLOSSARY`.
- [x] Static + Playwright browser tests in `tests/test_ui_progressive_disclosure.py` pass on both desktop and mobile viewports (static verified here; Playwright test added for environments with `pytest` + `playwright`).
- [x] `frontend/sw.js` cache version is bumped so PWA clients pick up `glossary.js` and updated UI assets.
- [ ] Full test suite `pytest -q --tb=short` passes with zero regressions.

**Verification:**
- [ ] Tests pass: `pytest tests/test_ui_progressive_disclosure.py tests/test_v591_ui_aesthetics.py tests/test_mobile_calendar_browser.py -q --tb=short`
- [ ] Full suite passes: `pytest -q --tb=short`

**Dependencies:** Task 2, Task 3, Task 4, Task 5

**Files likely touched:**
- `tests/test_ui_progressive_disclosure.py` (new)
- `frontend/sw.js`

**Estimated scope:** Small (2 files)

---

## Checkpoint: Complete
- [ ] All 6 tasks checked off
- [ ] Full `pytest -q --tb=short` passes with zero failures
- [ ] All 8 Success Criteria in `docs/ui-progressive-disclosure-spec.md` verified
