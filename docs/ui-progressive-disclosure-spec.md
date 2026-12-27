# Spec: UI Progressive Disclosure & Jargon Info Indicators — V1

> [!NOTE]
> **Status:** Shipped (updated 2026-12-27). The `<details class="section-drawer">` pattern and `frontend/js/glossary.js` singleton popover remain the canonical UI conventions across all 6 tabs. Several V1 cards listed below were later retired or evolved by ADR-0012 and `v5.13.0` (`#weeklyReviewCard`, `Low-Impact Substitute`, compliance throttle banner, and macrocycle tables were replaced by the Daily Plan, Likely Weeks, Risk Settings, Vitals Distributions, and per-race projection tabs).

## Objective

Reduce default visual density across AdaptRun's daily/core tabs (`Today`, `Calendar`, `Plan`) by hiding secondary data behind collapsed-by-default dropdowns, and add accessible hover/tap info indicators (`ⓘ`) beside non-intuitive running physiology terms across all tabs.

**Users:**
- **Primary:** The athlete (repo owner) opening AdaptRun daily before/after a run who wants a fast, uncluttered briefing without a wall of charts and settings.
- **Secondary:** Friends shared the app who do not know physiology acronyms (`ACWR`, `CTL/ATL/TSB`, `HRV Z-Score`, `CS/D'`, `Pa:Hr`, `LT1/LT2`, `rTSS`, `EF`) and need plain-English guidance on what a number means and whether it is good or a warning sign.

**Core Goals:**
1. Keep the most actionable daily information visible immediately on load, while keeping every existing metric, chart, and form one click away.
2. Reset all collapsible dropdowns to their default collapsed state on every page reload so the interface stays clean over time.
3. Provide a consistent, zero-dependency, mobile- and keyboard-friendly info indicator system backed by a single glossary module.

---

## Tech Stack

- **Frontend:** Vanilla ES modules (`frontend/app.js`, `frontend/js/*.js`), semantic HTML5 (`<details>`/`<summary>`, `<button>`), custom CSS (`frontend/styles.css`), Chart.js (vendored in `frontend/vendor/`). Zero new third-party dependencies.
- **Backend:** FastAPI + SQLite (`backend/`). **No backend changes required.**
- **Testing:** `pytest` (static HTML/CSS/JS assertions + Playwright headless Chromium browser tests in `tests/`).

---

## Commands

```bash
# Run local server
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1

# Scoped UI regression tests
pytest tests/test_v591_ui_aesthetics.py tests/test_mobile_calendar_browser.py -q --tb=short

# New feature tests (to be added during implementation)
pytest tests/test_ui_progressive_disclosure.py -q --tb=short

# Full test suite (required before finishing)
pytest -q --tb=short
```

---

## Project Structure

```
frontend/
  index.html              → Tab shells, collapsible <details class="section-drawer"> wrappers, static info triggers
  styles.css              → .section-drawer, .info-tip-btn, and .info-popover styles (preserving palette tokens)
  app.js                  → KPI cards (#kpiGrid), global popover/tooltip init, Chart.js resize on drawer open
  js/
    glossary.js           → Single source of truth for jargon terms, infoTip(key) helper, and popover controller
    today.js              → Today hero card, execution strip, vitals distributions (adds infoTip calls)
    calendar.js           → Calendar view & weather strip drawer (adds infoTip calls)
    plan.js               → Race projection tabs, pacing & race manager drawers (adds infoTip calls)
    daily_plan.js         → Daily plan, missed-run prompt & likely weeks (adds infoTip calls)
    risk_settings.js      → Risk tolerance selector & plan preview
    hr_zones.js           → Empirical LT1/LT2 zones & CS/D' summary (adds infoTip calls)
    lab.js                → Aerobic efficiency, durability log, backtester, sandbox (adds infoTip calls)
    system.js             → Compliance audit & sanitizer logs (adds infoTip calls)
  sw.js                   → Service worker cache version bump if static assets are precached
tests/
  test_ui_progressive_disclosure.py → Static + Playwright desktop/mobile tests for dropdowns and tooltips
docs/
  ui-progressive-disclosure-spec.md → This specification
```

---

## Functional Design

### 1. Progressive Disclosure (Collapsible Dropdowns)

All collapsible sections use native `<details class="section-drawer">` elements (matching the existing `.quick-drawer` / `.session-options` visual language in `frontend/styles.css`) without the `open` attribute. State is **never** persisted to `localStorage`; reloading the page always returns to the clean collapsed defaults.

#### Tab 1: `Today` (`#today`)
| Element | Default State | Notes |
|---|---|---|
| Onboarding / Race Week / Calibration banners | **Visible** (when active) | Conditional alerts stay visible |
| Hero Today Card (`#heroTodayCard`) | **Visible** | Internal sub-drawers (`Session Options`, `Why & Gates`, `Low-Impact Substitute`, `Intervals.icu Syntax`, `Score Breakdown`) remain collapsed by default as today |
| Last Execution Strip (`#lastExecutionStrip`) | **Visible** (when present) | Remains expanded as today (adds inline `ⓘ` on `rTSS` if present) |
| Weekly Review Card (`#weeklyReviewCard`) | **Collapsed** | Already a `<details class="quick-drawer">` |
| Week Progress Bar (`#todayWeekProgress`) | **Visible** | Compact horizontal progress summary |
| 4 KPI Cards (`#kpiGrid`) | **Visible** | Explicitly kept visible at a glance; enhanced with per-term `ⓘ` indicators |
| Post-Run RPE & Daily State Tag drawers | **Collapsed** | Already `<details class="quick-drawer">` |
| Trend Charts (`Fitness, Fatigue & 7d Running Impact` + `Autonomic Biometric Trends`) | **Collapsed** | Wrapped in a `<details class="section-drawer" id="todayChartsDrawer">` with summary `"Performance & Biometric Trend Charts (Fitness, Fatigue, HRV & RHR)"`. Opening the drawer triggers `chart.resize()` (or deferred render) on `loadChart` and `bioChart` so Chart.js never renders at `0×0`. |

#### Tab 2: `Calendar` (`#calendar`)
| Element | Default State | Notes |
|---|---|---|
| Training Calendar Board (`#calendarBoard`) + week/mode controls | **Visible** | Core purpose of the tab; desktop grid and mobile Rolling/Block modes remain intact |
| 5-Day Weather & Heat Forecast Strip (`#weatherForecastStrip`) | **Collapsed** (when present) | Wrapped in `<details class="section-drawer" id="calWeatherDrawer">` with summary showing today's quick temp/heat badge; expands to show full 5-day forecast strip |
| Swap Status Strip (`#swapStatusStrip`) | **Visible** (when active) | Only shown when a swap is active |

#### Tab 3: `Plan` (`#plan`)
| Element | Default State | Notes |
|---|---|---|
| Plan Throttle Banner & Week Progress (`#planThrottleBanner`, `#planWeekProgress`) | **Visible** | Compact status context |
| Next 7 Days Preview (`#scheduleGrid`) | **Visible** | Immediate upcoming training |
| 104-Week Macrocycle Volume & Phase Projection (`#macroChart`) | **Visible** | Primary long-range plan visual |
| Flexible Day Constraints & Per-Day Time Caps | **Collapsed** | `<details class="section-drawer" id="planConstraintsDrawer">` |
| Projected Race-Day Fitness (CTL / ATL / Form) | **Collapsed** | `<details class="section-drawer" id="planRaceFitnessDrawer">` |
| Predicted Race Times (Current & Projected) | **Collapsed** | `<details class="section-drawer" id="planRaceTimesDrawer">` grouping the 2-column race time tables |
| Race-Day Execution & Pacing Plan | **Collapsed** | `<details class="section-drawer" id="planRacePacingDrawer">` |
| Multi-Goal Race Manager (A / B / C) | **Collapsed** | `<details class="section-drawer" id="planRaceManagerDrawer">` (summary displays race count badge, e.g. `2 races` or `0 races — add a goal`) |
| Week-by-Week Inspector | **Collapsed** | `<details class="section-drawer" id="planWeekInspectorDrawer">` |

#### Tabs 4–6: `Mobility`, `Lab`, `System`
- **No new forced collapsing** of top-level cards (existing `<details>` like `Advanced Load Model` and `Evidence & Lab/Field Test Log` stay as they are).
- **Info indicators (`ⓘ`) ARE added** alongside all physiology jargon across these tabs.

---

### 2. Info Indicators & Tooltip Popover System

#### Component Architecture (`frontend/js/glossary.js`)
- Export `GLOSSARY` (map of `termKey -> { title, body, cue }`) and `infoTip(termKey, labelOverride?)` returning an inline `<button>` HTML string:
  ```html
  <button type="button" class="info-tip-btn" data-term="acwr" aria-label="Explain ACWR" aria-expanded="false">i</button>
  ```
- Export `initInfoTooltips()` (called once on app boot in `frontend/app.js`) that attaches delegated listeners on `document` and manages a single floating `<div id="infoPopover" role="tooltip" hidden>` appended to `document.body`.
- **Why a `document.body` singleton popover:** Prevents clipping inside `.card`, `.table-wrap`, or `<details>` containers with `overflow: hidden` / `overflow-x: auto`, and allows dynamic viewport-edge clamping on 390px mobile screens.

#### Interaction Rules
- **Desktop hover:** `mouseenter` / `mouseover` on `.info-tip-btn` opens the popover after a ~100ms delay (or immediately on click); leaving both button and popover closes it.
- **Mobile / Touch & Click:** Tapping `.info-tip-btn` toggles the popover open/closed. Tapping anywhere outside closes it.
- **Inside `<summary>`:** Clicking `.info-tip-btn` calls `e.preventDefault(); e.stopPropagation();` so tapping `ⓘ` in a collapsed drawer header explains the term without toggling the `<details>` open/closed.
- **Keyboard Accessibility:** Tabbing to `.info-tip-btn` opens the popover on `focus`; pressing `Escape` or blurring closes it. `aria-expanded` and `aria-describedby` update dynamically.
- **Positioning:** Anchored above the trigger by default; automatically flips below if near the top of the viewport, and clamps horizontally within `12px` of the left/right viewport edges (max-width `min(300px, calc(100vw - 24px))`).

#### Glossary Catalog (V1 Terms)
Every entry follows the format: **Title**, **1–2 sentence plain-English explanation**, and a **Good vs. Watch out** cue (no formulas).

| Key | Displayed Term | Explanation + Cue |
|---|---|---|
| `ctl` | `CTL` (Fitness) | Your long-term aerobic fitness, built from roughly the last 6 weeks of training load. **Cue:** Rising steadily (+3 to +6/wk) is healthy; rapid jumps raise fatigue risk. |
| `atl` | `ATL` (Fatigue) | Your short-term fatigue from roughly the last 7 days of training. **Cue:** Spikes after hard blocks or long runs; should drop during recovery and taper weeks. |
| `tsb` | `TSB` (Form) | Your freshness — Fitness minus Fatigue. **Cue:** Around -10 to -25 is productive training; +5 to +20 is fresh/peaked for race day; below -30 signals deep fatigue. |
| `sys_acwr` | `ACWR` (Cardio Load Ratio) | Acute:Chronic Workload Ratio — compares your last 7 days of cardio load to your 28-day average. **Cue:** ~0.8–1.3 is the sweet spot; above 1.5 raises overload and injury risk. |
| `mech_acwr` | `Leg Impact Ratio` (Mech ACWR) | Compares your last 7 days of running impact (distance + hills) to your prior 3-week baseline. **Cue:** ~0.8–1.3 is steady; above 1.5 means your legs are absorbing a sharp spike in pounding. |
| `acwr_floor` | `ACWR Floor` | A minimum baseline used when returning from time off so small comeback runs don't trigger false overload warnings. **Cue:** Active during low-volume/comeback periods; turns off automatically once base fitness builds. |
| `hrv_z` | `HRV Z-Score` | How today's Heart Rate Variability compares to your personal 60-day normal, measured in standard deviations. **Cue:** Near 0 or positive means well recovered; below -1.0 suggests nervous system stress or poor recovery. |
| `hrv_cv` | `HRV CV%` | How much your daily HRV has bounced around over the last 7 days. **Cue:** Low and steady (<5–6%) means stable adaptation; high swings often signal accumulating stress or illness. |
| `rhr_z` | `RHR Z-Score` | How your morning Resting Heart Rate compares to your 60-day normal. **Cue:** Near 0 or negative is good; above +1.0 often flags fatigue, poor sleep, heat stress, or oncoming illness. |
| `pahr` | `Pa:Hr` (Cardiac Drift) | Measures how much your heart rate climbs relative to your pace during a steady run. **Cue:** Under 5% shows strong aerobic durability; above 5–7% suggests fatigue, heat strain, or running above your aerobic threshold. |
| `rtss` | `rTSS` | Running Training Stress Score — a single number combining how long and how hard a run was. **Cue:** Easy runs are typically ~30–60; hard workouts or long runs are ~80–150+. |
| `ef` | `EF` (Aerobic Efficiency) | Speed divided by heart rate on steady aerobic runs — how much pace you get per heartbeat. **Cue:** Trending upward over weeks means you're getting fitter at the same effort. |
| `cs` | `Critical Speed (CS)` | The fastest running pace you can sustain aerobically for roughly 30–40 minutes before fatigue builds rapidly. **Cue:** Used to anchor your threshold and race-time predictions. |
| `d_prime` | `D'` (D-Prime) | Your finite anaerobic energy reserve above Critical Speed, measured in meters. **Cue:** Higher D' helps with short surges, hills, and 5K kicks; marathoners rely more on CS and durability. |
| `lt1` | `LT1` (Aerobic Threshold) | The upper heart-rate ceiling of truly easy, conversational Zone 2 running. **Cue:** Staying at or below LT1 on easy days builds endurance without excess fatigue. |
| `lt2` | `LT2 / LTHR` | Lactate Threshold Heart Rate — the sustainable ceiling of hard threshold running (top of Zone 4). **Cue:** Anchors your tempo, threshold, and VO2max heart-rate zones. |
| `wbgt` | `WBGT` (Heat Stress) | Wet-Bulb Globe Temperature — combines heat, humidity, and sun into one feels-like stress score for runners. **Cue:** Under 18°C is cool; above 22°C slows pace and raises heart rate, so AdaptRun scales targets automatically. |
| `monotony` | `Monotony / Strain` | Measures whether every day's training load looks the same instead of alternating hard and easy days. **Cue:** Varying easy and hard days keeps monotony low and cuts overtraining risk. |

---

## Code Style

Follow AdaptRun's existing vanilla ES-module and CSS custom-property conventions (`--bg`, `--card`, `--card-elevated`, `--accent`, `--accent-mid`, `--muted`, `--text`, `--cream`).

Example pattern for `frontend/js/glossary.js`:
```js
import { escHtml } from "./state.js";

export const GLOSSARY = {
  sys_acwr: {
    title: "Cardio Load Ratio (ACWR)",
    body: "Compares your last 7 days of cardio training load to your 28-day average.",
    cue: "Good: 0.8–1.3 · Watch out: >1.5 raises overload risk",
  },
  // ...
};

export function infoTip(termKey, ariaLabel = "") {
  const entry = GLOSSARY[termKey];
  if (!entry) return "";
  const label = ariaLabel || `Explain ${entry.title}`;
  return `<button type="button" class="info-tip-btn" data-term="${escHtml(termKey)}" aria-label="${escHtml(label)}" aria-expanded="false">i</button>`;
}
```

---

## Testing Strategy

1. **Static Structure & Regression Tests (`tests/test_ui_progressive_disclosure.py`):**
   - Verify all target `<details class="section-drawer">` wrappers exist in `frontend/index.html` and do **not** have the `open` attribute by default.
   - Verify `#kpiGrid`, `#heroTodayCard`, `#todayWeekProgress`, `#scheduleGrid`, `#macroChart`, and `#calendarBoard` remain visible (not wrapped inside closed `<details>`).
   - Verify `frontend/js/glossary.js` exports `GLOSSARY`, `infoTip`, and `initInfoTooltips`, and every `data-term="..."` / `infoTip("...")` reference resolves to a valid key in `GLOSSARY`.
   - Keep `tests/test_v591_ui_aesthetics.py` passing without weakening any existing assertions.

2. **Browser Tests (Playwright, `pytest.mark.browser`, desktop 1280×900 & mobile 390×844):**
   - Load Today: assert `#heroTodayCard` and `#kpiGrid` (4 KPI cards) are visible, `#todayChartsDrawer` is collapsed, and expanding `#todayChartsDrawer` renders non-zero-sized `<canvas>` charts.
   - Reload page after opening a drawer: assert the drawer resets to collapsed.
   - Load Plan: assert Next 7 Days Preview and 104-Week Macrocycle are visible, while Day Constraints, Race Fitness, Race Times, Race Pacing, Race Manager, and Week Inspector are collapsed.
   - Desktop hover & mobile tap on `.info-tip-btn` (including ACWR on Today): assert `#infoPopover` becomes visible, stays within viewport bounds (no horizontal clipping at 390px), and closes on `Escape` / outside tap.
   - Tap `.info-tip-btn` inside a `<summary>`: assert popover opens without toggling the parent `<details>`.

---

## Boundaries

- **Always:**
  - Run scoped tests (`pytest tests/test_ui_progressive_disclosure.py tests/test_v591_ui_aesthetics.py tests/test_mobile_calendar_browser.py -q --tb=short`) and full `pytest -q --tb=short` before finishing.
  - Preserve all canonical CSS palette tokens and existing element IDs (`#kpiGrid`, `#loadChart`, `#bioChart`, `#scheduleGrid`, `#macroChart`, `#calendarBoard`, etc.) so JS hooks and existing tests do not break.
  - Keep `aria-label`, keyboard focus (`:focus-visible`), and `Escape` dismissal working for all info indicators.
- **Ask first:**
  - Any backend API changes or new dependencies.
  - Removing or hiding any data that was explicitly marked visible above (e.g., the 4 KPI cards).
  - Changing the service worker caching strategy beyond bumping the cache version string.
- **Never:**
  - Edit `frontend/vendor/`.
  - Remove or weaken existing tests to make the suite pass.
  - Persist dropdown open/closed state in `localStorage`.

---

## Success Criteria

1. On initial load of `Today`, `#heroTodayCard`, `#lastExecutionStrip` (when present), `#todayWeekProgress`, and all 4 `#kpiGrid` cards are visible, while `#todayChartsDrawer` (Fitness/Fatigue + HRV/RHR charts), `#rpeDrawer`, `#stateTagDrawer`, and `#weeklyReviewCard` are collapsed.
2. Expanding `#todayChartsDrawer` displays both Chart.js canvases with non-zero width and height and interactive tooltips.
3. On initial load of `Plan`, Next 7 Days Preview and 104-Week Macrocycle are visible; the remaining 6 secondary card groups are collapsed behind `<details class="section-drawer">`.
4. On initial load of `Calendar`, the calendar board is visible; the 5-day weather forecast strip (when present) is collapsed behind a drawer.
5. Reloading the page resets every `<details>` dropdown to collapsed.
6. Every jargon term listed in the Glossary Catalog that appears in the UI has an adjacent `.info-tip-btn` that displays a 1–2 sentence plain-English explanation + "Good / Watch out" cue on desktop hover, keyboard focus, and mobile tap, without clipping off-screen at 390px width.
7. Clicking an `.info-tip-btn` inside a `<summary>` opens the tooltip without toggling the parent `<details>`.
8. Full `pytest` suite passes with zero regressions.

---

## Out of Scope (Deferred)

- **Persisting drawer open/closed preferences in `localStorage`** — deferred to keep every visit clean by default.
- **Collapsing power-user `Lab` and `System` tabs** — deferred; these tabs are already opt-in deep-dive views (they only receive jargon tooltips in V1).
- **Dynamic personalized tooltip values** (e.g., showing the user's own computed 60-day HRV baseline inside the tooltip) — deferred to V2 to keep V1 static, fast, and backend-free.
- **Full interactive Glossary modal/page with mathematical formulas** — deferred; V1 focuses on inline, plain-English explanations.
- **Backend changes or visual theme redesign** — explicitly out of scope.

---

## Open Questions

None — all open questions resolved:
1. `#lastExecutionStrip` on Today remains **expanded** by default.
2. `Multi-Goal Race Manager` on Plan stays **collapsed** by default with a race-count summary (`0 races — add a goal` when empty, or `N races`).
