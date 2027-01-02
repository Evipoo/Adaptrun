import { state, escHtml, showToast, withBusyButton, updateActivePreset, isTreadmillEnabled, heatBandMeta } from "./state.js";
import { apiFetch } from "./api.js";
import { renderWorkoutStepBar, renderRepDebriefBox } from "./today.js";

// ---------------------------------------------------------------------------
// Mobile layout (<= 640px): Rolling (yesterday + today + 7 days) or Block (one row per week).
// Desktop renders the Botanical 8-column matrix (radial week ring + 7 day tiles).
// ---------------------------------------------------------------------------
export const CAL_MOBILE_QUERY = "(max-width: 640px)";
const CAL_MODE_KEY = "runbug.calMobileMode";
const ROLLING_WEEKS = 2;
const ROLLING_PAST_WEEKS = 1;

function readStoredMode() {
  try {
    return localStorage.getItem(CAL_MODE_KEY) === "block" ? "block" : "rolling";
  } catch (_) {
    return "rolling";
  }
}

const calLayout = {
  mql: null,
  mode: readStoredMode(),
  blockWeeks: 4,
  blockFocusWeek: null,
};

export const calUi = {
  mode: "browse", // "browse" | "inspect" | "swap"
  filter: "all", // "all" | "key" | "long" | "easy"
  showWeather: true,
  rangeMenuOpen: false,
  swapA: null,
  swapB: null,
};

// Single registry for workout classes, badges, labels, colors, and filter categories.
const SHORT_TYPE_TAGS = {
  COMPLETED_RUN: "DONE",
  CROSS_TRAIN: "X-TRAIN",
  EASY_AEROBIC: "EASY",
  EASY_STRIDES: "STRIDES",
  MEDIUM_LONG_RUN: "MLR",
  TEMPO_Z3: "TEMPO",
  HILL_REPS: "HILLS",
  SUSTAINED_CLIMB: "CLIMBS",
  DOWNHILL_CONDITIONING: "DESCENTS",
  B2B_FATIGUE_RUN: "B2B",
  THRESHOLD: "THR",
  VO2MAX: "VO2",
  ASSESSMENT_6M_MAS: "6m TEST",
  ASSESSMENT_3K_CS: "3.2k TEST",
  LONG_RUN: "LONG",
  RACE_PACE_LONG: "RP LONG",
  RACE_EXECUTION: "RACE",
  REST: "REST",
};

const WORKOUT_VISUALS = {
  COMPLETED_RUN: { cls: "done", badge: "green", tag: SHORT_TYPE_TAGS.COMPLETED_RUN, color: "var(--s-done)", cat: "easy" },
  CROSS_TRAIN: { cls: "done", badge: "green", tag: SHORT_TYPE_TAGS.CROSS_TRAIN, color: "var(--s-done)", cat: "easy" },
  REST: { cls: "rest", badge: "green", tag: SHORT_TYPE_TAGS.REST, color: "var(--s-muted)", cat: "rest" },
  RACE_EXECUTION: { cls: "race", badge: "purple", tag: SHORT_TYPE_TAGS.RACE_EXECUTION, color: "var(--s-race)", cat: "key" },
  LONG_RUN: { cls: "type-long", badge: "amber", tag: SHORT_TYPE_TAGS.LONG_RUN, color: "var(--s-long)", cat: "long" },
  RACE_PACE_LONG: { cls: "type-long", badge: "amber", tag: SHORT_TYPE_TAGS.RACE_PACE_LONG, color: "var(--s-long)", cat: "long" },
  B2B_FATIGUE_RUN: { cls: "type-long", badge: "amber", tag: SHORT_TYPE_TAGS.B2B_FATIGUE_RUN, color: "var(--s-long)", cat: "long" },
  MEDIUM_LONG_RUN: { cls: "type-long", badge: "blue", tag: SHORT_TYPE_TAGS.MEDIUM_LONG_RUN, color: "var(--s-long)", cat: "long" },
  HILL_REPS: { cls: "type-hills", badge: "amber", tag: SHORT_TYPE_TAGS.HILL_REPS, color: "var(--s-hills)", cat: "key" },
  SUSTAINED_CLIMB: { cls: "type-hills", badge: "amber", tag: SHORT_TYPE_TAGS.SUSTAINED_CLIMB, color: "var(--s-hills)", cat: "key" },
  DOWNHILL_CONDITIONING: { cls: "type-hills", badge: "amber", tag: SHORT_TYPE_TAGS.DOWNHILL_CONDITIONING, color: "var(--s-hills)", cat: "key" },
  THRESHOLD: { cls: "type-quality", badge: "red", tag: SHORT_TYPE_TAGS.THRESHOLD, color: "var(--s-accent)", cat: "key" },
  VO2MAX: { cls: "type-quality", badge: "red", tag: SHORT_TYPE_TAGS.VO2MAX, color: "var(--s-accent)", cat: "key" },
  TEMPO_Z3: { cls: "type-quality", badge: "amber", tag: SHORT_TYPE_TAGS.TEMPO_Z3, color: "var(--s-accent)", cat: "key" },
  ASSESSMENT_6M_MAS: { cls: "type-quality", badge: "red", tag: SHORT_TYPE_TAGS.ASSESSMENT_6M_MAS, color: "var(--s-accent)", cat: "key" },
  ASSESSMENT_3K_CS: { cls: "type-quality", badge: "red", tag: SHORT_TYPE_TAGS.ASSESSMENT_3K_CS, color: "var(--s-accent)", cat: "key" },
  EASY_AEROBIC: { cls: "type-easy", badge: "blue", tag: SHORT_TYPE_TAGS.EASY_AEROBIC, color: "var(--s-easy)", cat: "easy" },
  EASY_STRIDES: { cls: "type-easy", badge: "blue", tag: SHORT_TYPE_TAGS.EASY_STRIDES, color: "var(--s-easy)", cat: "easy" },
};

const DEFAULT_VISUAL = { cls: "type-easy", badge: "amber", tag: "EASY", color: "var(--s-easy)", cat: "easy" };

function resolveWorkoutVisual(d) {
  const wtUp = String(d?.workout_type || "").toUpperCase();
  if (wtUp === "RACE_EXECUTION" || (d?.races && d.races.length)) return WORKOUT_VISUALS.RACE_EXECUTION;
  // tests/test_pyramidal_build_and_mlr.py asserts this literal check in calendar.js.
  if (wtUp === "MEDIUM_LONG_RUN") return WORKOUT_VISUALS.MEDIUM_LONG_RUN;
  return WORKOUT_VISUALS[wtUp] || DEFAULT_VISUAL;
}

function matchesFilter(d) {
  if (calUi.filter === "all") return true;
  const vis = resolveWorkoutVisual(d);
  if (calUi.filter === "key") return vis.cat === "key" || vis.cat === "long";
  return vis.cat === calUi.filter;
}

function weatherByDateMap(cal) {
  const map = {};
  const wxList = (cal && Array.isArray(cal.weather_forecast_7d) && cal.weather_forecast_7d.length)
    ? cal.weather_forecast_7d
    : ((cal && Array.isArray(cal.weather_forecast_5d)) ? cal.weather_forecast_5d : []);
  wxList.forEach(w => { if (w && w.date) map[w.date] = w; });
  return map;
}

export function isCalendarMobile() {
  return !!(calLayout.mql && calLayout.mql.matches);
}

function activeWeeksCount() {
  return isCalendarMobile() ? calLayout.blockWeeks : state.calendarWeeksCount;
}

function syncRangeMenuUi() {
  const trigger = document.getElementById("calRangeTrigger");
  const menu = document.getElementById("calRangeMenu");
  const open = !isCalendarMobile() && calUi.rangeMenuOpen;
  if (trigger) trigger.setAttribute("aria-expanded", open ? "true" : "false");
  if (menu) menu.classList.toggle("open", open);
}

function syncFilterBarUi() {
  document.querySelectorAll("[data-cal-filter]").forEach(btn => {
    const on = btn.getAttribute("data-cal-filter") === calUi.filter;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function syncWeatherOverlayUi() {
  const el = document.getElementById("calWeatherOverlay");
  if (el) el.checked = !!calUi.showWeather;
}

function syncSwapPairSummary() {
  const pairEl = document.getElementById("calSwapPairSummary");
  if (!pairEl) return;
  const aTxt = calUi.swapA ? `A: ${calUi.swapA.slice(5)}` : "Click Day A";
  const bTxt = calUi.swapB ? `B: ${calUi.swapB.slice(5)}` : "Click Day B";
  const suffix = calUi.swapA && calUi.swapB ? " · Click Swap Days" : "";
  pairEl.textContent = `${aTxt} ⇄ ${bTxt}${suffix}`;
}

function syncSwapControlsUi({ writeInputs = false } = {}) {
  const panel = document.getElementById("calendar");
  const swapBar = document.getElementById("calSwapBar");
  const deskBtn = document.querySelector('[data-toggle-cal-drawer="swap"]');
  const heatDrawer = document.getElementById("calHeatDrawer");
  const heatBtn = document.querySelector('[data-toggle-cal-drawer="heat"]');
  const isSwap = calUi.mode === "swap";
  if (panel && !isCalendarMobile()) panel.classList.toggle("cal-swap-open", isSwap);
  if (swapBar && !isCalendarMobile()) swapBar.classList.toggle("is-closed", !isSwap);
  if (isSwap && heatDrawer) {
    heatDrawer.classList.add("is-closed");
    if (heatBtn) heatBtn.classList.remove("active");
  }
  if (deskBtn) {
    deskBtn.classList.toggle("active", isSwap);
    deskBtn.setAttribute("aria-pressed", isSwap ? "true" : "false");
    deskBtn.textContent = isSwap ? "⇄ Exit Swap Mode" : "⇄ Direct Swap Mode";
  }
  if (writeInputs) {
    const aEl = document.getElementById("swapDateA");
    const bEl = document.getElementById("swapDateB");
    if (aEl) aEl.value = calUi.swapA || "";
    if (bEl) bEl.value = calUi.swapB || "";
  }
  syncSwapPairSummary();
}

export function toggleCalendarRangeMenu(forceOpen) {
  if (isCalendarMobile()) return;
  calUi.rangeMenuOpen = typeof forceOpen === "boolean" ? forceOpen : !calUi.rangeMenuOpen;
  syncRangeMenuUi();
}

export function closeCalendarRangeMenu() {
  if (!calUi.rangeMenuOpen) return;
  calUi.rangeMenuOpen = false;
  syncRangeMenuUi();
}

export function setCalendarFilter(filterKey) {
  calUi.filter = ["all", "key", "long", "easy"].includes(filterKey) ? filterKey : "all";
  calUi.rangeMenuOpen = false;
  syncRangeMenuUi();
  syncFilterBarUi();
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
}

export function setCalendarWeatherOverlay(on) {
  calUi.showWeather = !!on;
  syncWeatherOverlayUi();
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
}

export function enterDirectSwapMode(dateA = null) {
  state.selectedCalDate = null;
  calUi.mode = "swap";
  calUi.rangeMenuOpen = false;
  calUi.swapA = dateA || null;
  calUi.swapB = null;
  syncRangeMenuUi();
  syncSwapControlsUi({ writeInputs: true });
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
}

export function exitDirectSwapMode({ rerender = true } = {}) {
  const wasSwap = calUi.mode === "swap";
  calUi.mode = state.selectedCalDate && !isCalendarMobile() ? "inspect" : "browse";
  calUi.swapA = null;
  calUi.swapB = null;
  syncSwapControlsUi({ writeInputs: false });
  if (rerender && wasSwap && state.lastCalendarData) renderCalendar(state.lastCalendarData);
}

export function syncSwapInputsToUi() {
  const aEl = document.getElementById("swapDateA");
  const bEl = document.getElementById("swapDateB");
  calUi.swapA = (aEl && aEl.value) ? aEl.value : null;
  calUi.swapB = (bEl && bEl.value) ? bEl.value : null;
  syncSwapPairSummary();
  if (!isCalendarMobile() && calUi.mode === "swap" && state.lastCalendarData) {
    renderCalendar(state.lastCalendarData);
  }
}

export function setCalendarWeeks(w) {
  if (isCalendarMobile()) {
    calLayout.blockWeeks = w;
    calLayout.blockFocusWeek = null;
  } else {
    state.calendarWeeksCount = w;
    calUi.rangeMenuOpen = false;
    syncRangeMenuUi();
  }
  updateActivePreset("data-calweeks", w);
  refreshCalendar();
}

export function setCalendarMobileMode(mode) {
  calLayout.mode = mode === "block" ? "block" : "rolling";
  calLayout.blockFocusWeek = null;
  state.selectedCalDate = null;
  try { localStorage.setItem(CAL_MODE_KEY, calLayout.mode); } catch (_) { /* private mode */ }
  applyCalendarLayoutClasses();
  renderFromCacheOrRefetch();
}

export function toggleSwapForm(forceOpen) {
  const panel = document.getElementById("calendar");
  const btn = document.getElementById("calSwapToggle");
  if (!panel) return;
  const open = typeof forceOpen === "boolean" ? forceOpen : !panel.classList.contains("cal-swap-open");
  panel.classList.toggle("cal-swap-open", open);
  const swapBar = document.getElementById("calSwapBar");
  if (swapBar) swapBar.classList.toggle("is-closed", !open);
  if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
}

function applyCalendarLayoutClasses() {
  const panel = document.getElementById("calendar");
  if (!panel) return;
  const mobile = isCalendarMobile();
  panel.classList.toggle("cal-mobile", mobile);
  panel.classList.toggle("cal-rolling", mobile && calLayout.mode === "rolling");
  panel.classList.toggle("cal-block", mobile && calLayout.mode === "block");
  document.querySelectorAll("[data-calmode]").forEach(el => {
    const on = el.getAttribute("data-calmode") === calLayout.mode;
    el.classList.toggle("active", on);
    el.setAttribute("aria-pressed", on ? "true" : "false");
  });
  updateActivePreset("data-calweeks", activeWeeksCount());
  syncRangeMenuUi();
  syncFilterBarUi();
  syncWeatherOverlayUi();
}

function wantedFetchParams() {
  const showPastEl = document.getElementById("calShowPast");
  const showPast = (showPastEl && showPastEl.checked) ? 1 : 0;
  if (isCalendarMobile() && calLayout.mode === "rolling") {
    return { weeks: ROLLING_WEEKS, pastWeeks: ROLLING_PAST_WEEKS };
  }
  return { weeks: activeWeeksCount(), pastWeeks: showPast };
}

function cacheCovers(cal, want) {
  if (!cal || !Array.isArray(cal.weeks)) return false;
  const haveWeeks = Number(cal.weeks_requested);
  const havePast = Number(cal.past_weeks);
  if (isCalendarMobile() && calLayout.mode === "rolling") {
    return haveWeeks >= want.weeks && havePast >= want.pastWeeks;
  }
  return haveWeeks === want.weeks && havePast === want.pastWeeks;
}

function renderFromCacheOrRefetch() {
  const cal = state.lastCalendarData;
  if (cal && cacheCovers(cal, wantedFetchParams())) {
    renderCalendar(cal);
  } else if (cal) {
    renderCalendar(cal);
    refreshCalendar();
  }
}

export function initCalendarLayout() {
  if (!window.matchMedia) return;
  calLayout.mql = window.matchMedia(CAL_MOBILE_QUERY);
  const onChange = () => {
    state.selectedCalDate = null;
    calUi.rangeMenuOpen = false;
    calUi.mode = "browse";
    calUi.swapA = null;
    calUi.swapB = null;
    const panel = document.getElementById("calendar");
    if (panel) panel.classList.remove("cal-swap-open");
    const swapBar = document.getElementById("calSwapBar");
    if (swapBar) swapBar.classList.add("is-closed");
    const swapToggle = document.getElementById("calSwapToggle");
    if (swapToggle) swapToggle.setAttribute("aria-expanded", "false");
    const mount = document.getElementById("calSlideoverMount");
    if (mount) mount.innerHTML = "";
    syncSwapControlsUi({ writeInputs: false });
    applyCalendarLayoutClasses();
    renderFromCacheOrRefetch();
  };
  if (calLayout.mql.addEventListener) calLayout.mql.addEventListener("change", onChange);
  else if (calLayout.mql.addListener) calLayout.mql.addListener(onChange);
  applyCalendarLayoutClasses();
}

// ---------------------------------------------------------------------------
// Calendar view model & shared visual helpers
// ---------------------------------------------------------------------------
function dayTypeClass(d) {
  return resolveWorkoutVisual(d).cls;
}

function weatherFlag(w) {
  if (!w) return null;
  const hb = heatBandMeta(w.level);
  const parts = [];
  if (w.is_heavy_rain_or_storm) parts.push("Storm/rain");
  else if (w.is_rainy) parts.push(`Rain ${Math.round(w.precip_prob || 0)}%`);
  if (w.is_strong_wind) parts.push(`Wind ${Math.round(w.wind_kph || 0)} km/h`);
  if (hb.moderate || hb.severe) parts.push(`${hb.lvl[0]}${hb.lvl.slice(1).toLowerCase()} ${w.temp_c}°C`);
  if (!parts.length) return null;
  const severe = !!w.is_heavy_rain_or_storm || hb.severe;
  return { label: parts.join(", "), severe };
}

function wxIconSvg(kind) {
  if (kind === "storm") {
    return `<svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 9.5a3 3 0 01.4-5.96A4.2 4.2 0 0112.5 5a2.6 2.6 0 01.2 5.1" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M8.5 8.5L6.7 12h2.2l-1.3 3" fill="none" stroke="#f5d46b" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  }
  if (kind === "rain") {
    return `<svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.8 9.2a2.8 2.8 0 01.3-5.6A4 4 0 0112 5a2.4 2.4 0 01.2 4.7" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M5.5 11.5l-.8 2.2M8.5 11.5l-.8 2.2M11.5 11.5l-.8 2.2" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>`;
  }
  if (kind === "heat") {
    return `<svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="3" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M8 2v1.6M8 12.4V14M2 8h1.6M12.4 8H14M3.8 3.8l1.1 1.1M11.1 11.1l1.1 1.1M12.2 3.8l-1.1 1.1M4.9 11.1l-1.1 1.1" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>`;
  }
  return `<svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="3.2" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M8 2.2v1.3M8 12.5v1.3M2.2 8h1.3M12.5 8h1.3" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>`;
}

function wxBadgeHtml(w, compact = false) {
  if (!w) return "";
  const hb = heatBandMeta(w.level);
  const tempVal = w.temp_c != null ? Math.round(Number(w.temp_c)) : null;
  const tempStr = w.temp_c != null ? `${w.temp_c}°C` : "";
  if (w.is_heavy_rain_or_storm) {
    return `<span class="bm-wx-chip extreme">${wxIconSvg("storm")}<span>${compact ? (tempVal != null ? `${tempVal}°` : "Storm") : `Storm${tempStr ? ` · ${tempStr}` : ""}`}</span></span>`;
  }
  if (w.is_rainy) {
    const pct = Math.round(w.precip_prob || 0);
    return `<span class="bm-wx-chip rain">${wxIconSvg("rain")}<span>${compact ? `${pct}%` : `Rain ${pct}%${tempStr ? ` · ${tempStr}` : ""}`}</span></span>`;
  }
  if (hb.severe || hb.moderate) {
    const cls = hb.severe ? "extreme" : "hot";
    const lbl = hb.severe ? "Extreme" : "Hot";
    return `<span class="bm-wx-chip ${cls}">${wxIconSvg("heat")}<span>${compact ? (tempVal != null ? `${tempVal}°` : lbl) : `${lbl}${tempStr ? ` ${tempStr}` : ""}`}</span></span>`;
  }
  if (w.is_strong_wind) {
    const kph = Math.round(w.wind_kph || 0);
    return `<span class="bm-wx-chip">${wxIconSvg("clear")}<span>${compact ? `${kph}k` : `Wind ${kph} km/h`}</span></span>`;
  }
  return `<span class="bm-wx-chip">${wxIconSvg("clear")}<span>${compact ? (tempVal != null ? `${tempVal}°` : "Clear") : `Cool${tempStr ? ` ${tempStr}` : ""}`}</span></span>`;
}

function renderMiniStepSilhouette(d, w = 106, h = 16) {
  const steps = Array.isArray(d.steps) && d.steps.length ? d.steps : null;
  const vis = resolveWorkoutVisual(d);
  if (!steps) {
    if (vis.cls === "rest") {
      return `<svg class="bm-mini-sil" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true"><line x1="2" y1="${h - 4}" x2="${w - 2}" y2="${h - 4}" stroke="var(--s-line)" stroke-width="1.5" stroke-dasharray="3 3"/></svg>`;
    }
    const barH = vis.cls === "type-long" ? 11 : (vis.cls === "type-quality" || vis.cls === "type-hills" || vis.cls === "race") ? 13 : 8;
    return `<svg class="bm-mini-sil" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true"><rect x="1" y="${h - barH - 1}" width="${w - 2}" height="${barH}" rx="2.5" fill="${vis.color}" fill-opacity="0.28" stroke="${vis.color}" stroke-width="1"/></svg>`;
  }
  const tot = steps.reduce((acc, s) => acc + Math.max(1, Number(s.duration_sec || 60)), 0);
  const zH = { Z5: 15, Z4: 13, Z3: 10, Z2: 7, Z1: 5, Z0: 3 };
  const zC = { Z5: "var(--s-accent)", Z4: "var(--s-accent)", Z3: "var(--s-long)", Z2: "var(--s-easy)", Z1: "var(--s-done)", Z0: "var(--s-muted)" };
  let x = 1;
  const rects = steps.map(s => {
    const z = String(s.zone || "Z2").toUpperCase();
    const bw = Math.max(3.5, ((Number(s.duration_sec || 60) / tot) * (w - 2)) - 1.5);
    const bh = zH[z] || 8;
    const col = zC[z] || vis.color;
    const out = `<rect x="${x.toFixed(1)}" y="${(h - bh - 0.5).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh}" rx="1.6" fill="${col}" fill-opacity="0.45" stroke="${col}" stroke-width="0.9"/>`;
    x += bw + 1.5;
    return out;
  }).join("");
  return `<svg class="bm-mini-sil" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" aria-hidden="true">${rects}</svg>`;
}

export function toDayRow(d, weatherByDate) {
  const vis = resolveWorkoutVisual(d);
  const isRest = vis.cls === "rest";
  const isDone = vis.cls === "done" || !!d.is_completed;
  const race = (d.races && d.races.length) ? d.races[0] : null;
  return {
    kind: "day",
    date: d.date,
    weekday: d.weekday,
    shortDate: String(d.date || "").slice(5),
    isToday: !!d.is_today,
    isPast: !!d.is_past,
    isDone,
    isRest,
    typeClass: dayTypeClass(d),
    badgeClass: calBadgeClass(d.workout_type),
    badgeLabel: isDone ? "DONE" : dayLabel(d),
    title: plainTitle(d),
    km: d.estimated_km,
    duration: d.duration_fmt,
    race: race ? { name: race.name, priority: race.priority } : null,
    swapped: !!d.is_date_override,
    exact: d.is_exact,
    weather: weatherFlag(weatherByDate[d.date]),
  };
}

const plainTitle = d => String(d.title || "").replace(/ [\d.]+ km$/, "");

function dayLabel(d) {
  return !d.is_exact && d.workout_type === "THRESHOLD" ? "HARD" : calShortType(d.workout_type);
}

function weekKm(wk) {
  return wk.low_km != null && wk.low_km !== wk.estimated_total_km ? `${wk.low_km}–${wk.estimated_total_km}` : wk.estimated_total_km;
}

function weekTag(wk) {
  return wk.is_current_week ? "This Week" : (wk.is_past_week ? "Last Week" : `Week +${wk.week_index}`);
}

function toWeekRow(wk) {
  return {
    kind: "week",
    startDate: wk.start_date,
    range: `${String(wk.start_date).slice(5)} – ${String(wk.end_date).slice(5)}`,
    tag: wk.is_current_week ? "THIS WEEK" : (wk.is_past_week ? "LAST WEEK" : `W+${wk.week_index}`),
    tagClass: wk.is_current_week ? "blue" : (wk.is_past_week ? "green" : "purple"),
    isCurrent: !!wk.is_current_week,
    isPast: !!wk.is_past_week,
    phase: wk.phase || "",
    km: weekKm(wk),
    time: wk.estimated_time_fmt,
    actual: !!wk.is_past_week,
    runs: wk.run_days_count,
  };
}

export function buildCalendarViewModel(cal, { mode = "rolling", focusWeek = null } = {}) {
  const weeks = (cal && Array.isArray(cal.weeks)) ? cal.weeks : [];
  const weatherByDate = weatherByDateMap(cal);
  const allDays = weeks.flatMap(wk => wk.days || []);
  const cur = weeks.find(wk => wk.is_current_week);
  const summary = cur ? {
    km: cur.estimated_total_km,
    time: cur.estimated_time_fmt,
    doneKm: cur.completed_km > 0 ? cur.completed_km : null,
  } : null;

  const todayIdx = allDays.findIndex(d => d.is_today);
  const rollingDates = todayIdx >= 0
    ? allDays.slice(Math.max(0, todayIdx - 1), todayIdx + 8).map(d => d.date)
    : [];

  if (mode === "block" && focusWeek) {
    const wk = weeks.find(w => w.start_date === focusWeek);
    if (wk) return { summary, mode, focusWeek: toWeekRow(wk), rows: (wk.days || []).map(d => toDayRow(d, weatherByDate)) };
  }
  if (mode === "block") {
    return {
      summary,
      mode,
      rows: weeks.map(wk => ({
        ...toWeekRow(wk),
        overlapsRolling: (wk.days || []).some(d => rollingDates.includes(d.date)),
      })),
    };
  }
  const rows = todayIdx >= 0
    ? allDays.slice(Math.max(0, todayIdx - 1), todayIdx + 8).map(d => toDayRow(d, weatherByDate))
    : [];
  return { summary, mode, rows };
}

// ---------------------------------------------------------------------------
// Mobile rendering
// ---------------------------------------------------------------------------
function renderDayRowHtml(r, expanded, detailHtml) {
  const cls = ["cal-row", r.typeClass];
  if (r.isToday) cls.push("today");
  if (r.isPast) cls.push("past");
  if (r.isDone) cls.push("done");
  if (r.isRest) cls.push("rest");
  if (expanded) cls.push("expanded");
  const detailId = `calRowDetail-${r.date}`;
  const markers = [
    r.race ? `<span class="badge purple cal-row-mark">${escHtml(r.race.priority)}-Race: ${escHtml(r.race.name)}</span>` : "",
    r.swapped ? `<span class="badge amber cal-row-mark">SWAPPED</span>` : "",
    r.weather ? `<span class="badge ${r.weather.severe ? "red" : "amber"} cal-row-mark cal-row-weather" title="${escHtml(r.weather.label)}">${escHtml(r.weather.label)}</span>` : "",
  ].join("");
  const metrics = r.isRest || !r.exact
    ? ""
    : `<span class="cal-row-metrics"><span class="cal-row-km">${escHtml(r.km)} km</span><span class="cal-row-dur">${escHtml(r.duration)}</span></span>`;
  return `
    <li class="cal-row-item">
      <button type="button" class="${cls.join(" ")}" data-cal-date="${escHtml(r.date)}" aria-expanded="${expanded ? "true" : "false"}" aria-controls="${detailId}">
        <span class="cal-row-date"><span class="cal-row-dow">${escHtml(r.weekday)}</span><span class="cal-row-md">${escHtml(r.shortDate)}</span></span>
        <span class="cal-row-main">
          <span class="cal-row-head"><span class="badge ${r.badgeClass} cal-row-type">${r.isToday ? "TODAY • " : ""}${escHtml(r.badgeLabel)}</span>${r.isRest ? "" : `<span class="cal-row-title">${escHtml(r.title)}</span>`}</span>
          ${markers ? `<span class="cal-row-marks">${markers}</span>` : ""}
        </span>
        ${metrics}
      </button>
      ${expanded ? `<div class="cal-row-detail" id="${detailId}">${detailHtml}</div>` : ""}
    </li>
  `;
}

function renderWeekRowHtml(r) {
  const cls = ["cal-week-line"];
  if (r.isCurrent) cls.push("current");
  if (r.isPast) cls.push("past");
  return `
    <li class="cal-row-item cal-week-item">
      <button type="button" class="${cls.join(" ")}" data-cal-week="${escHtml(r.startDate)}">
        <span class="cal-row-date"><span class="cal-row-md">${escHtml(r.range)}</span><span class="badge ${r.tagClass}">${escHtml(r.tag)}</span></span>
        <span class="cal-row-main"><span class="cal-week-phase">${escHtml(r.phase)}</span><span class="cal-week-runs">${escHtml(r.runs)} run${r.runs === 1 ? "" : "s"}</span></span>
        <span class="cal-row-metrics"><span class="cal-row-km">${escHtml(r.km)} km</span><span class="cal-row-dur">${r.actual ? "" : "~"}${escHtml(r.time)}</span></span>
      </button>
    </li>
  `;
}

function renderMobileCalendar(cal, boardEl) {
  const vm = buildCalendarViewModel(cal, { mode: calLayout.mode, focusWeek: calLayout.blockFocusWeek });
  const sumEl = document.getElementById("calMobileSummary");
  if (sumEl) {
    sumEl.innerHTML = vm.summary
      ? `<strong>This week</strong> ${escHtml(vm.summary.km)} km &bull; ${escHtml(vm.summary.time)} planned${vm.summary.doneKm != null ? ` &bull; <span class="cal-sum-done">${escHtml(vm.summary.doneKm)} km done</span>` : ""}`
      : "";
  }
  if (!vm.rows.length) {
    boardEl.innerHTML = `<div class="empty-state"><strong>No days to show</strong>The calendar response did not include today.</div>`;
    return;
  }
  const rowsHtml = vm.rows.map(r => {
    if (r.kind === "week") return renderWeekRowHtml(r);
    const expanded = state.selectedCalDate === r.date;
    const day = state.calDaysByDate[r.date];
    return renderDayRowHtml(r, expanded, expanded && day ? calendarDayDetailHtml(day, { inline: true }) : "");
  }).join("");
  const backHtml = vm.focusWeek
    ? `<div class="cal-focus-head"><button type="button" class="secondary sm" data-cal-week-back>&larr; All weeks</button><span><strong>${escHtml(vm.focusWeek.range)}</strong> &bull; ${escHtml(vm.focusWeek.phase)}</span></div>`
    : "";
  const listCls = vm.mode === "block" && !vm.focusWeek ? "cal-list cal-list-weeks" : "cal-list cal-list-days";
  boardEl.innerHTML = `${backHtml}<ul class="${listCls}">${rowsHtml}</ul>`;
}

export function openCalendarWeek(startDate) {
  const vm = buildCalendarViewModel(state.lastCalendarData, { mode: "block" });
  const row = vm.rows.find(r => r.startDate === startDate);
  if (!row) return;
  if (row.overlapsRolling) {
    setCalendarMobileMode("rolling");
    return;
  }
  calLayout.blockFocusWeek = startDate;
  state.selectedCalDate = null;
  renderCalendar(state.lastCalendarData);
}

export function closeCalendarWeek() {
  calLayout.blockFocusWeek = null;
  state.selectedCalDate = null;
  renderCalendar(state.lastCalendarData);
}

export function calBadgeClass(wt) {
  const vis = WORKOUT_VISUALS[String(wt || "").toUpperCase()];
  return vis ? vis.badge : DEFAULT_VISUAL.badge;
}

export function calShortType(wt) {
  const key = String(wt || "").toUpperCase();
  return SHORT_TYPE_TAGS[key] || wt;
}

export function renderSwapStatus(dateOverrides) {
  const ov = dateOverrides || state.currentDateOverrides || {};
  const keys = Object.keys(ov);
  const clearBtn = document.getElementById("clearSwapsBtn");
  const badge = document.getElementById("swapOverridesBadge");
  if (clearBtn) clearBtn.style.display = keys.length ? "inline-flex" : "none";
  const countEl = document.getElementById("calSwapCount");
  const resetMobile = document.getElementById("calSwapResetMobile");
  if (countEl) {
    countEl.textContent = `${keys.length} active`;
    countEl.style.display = keys.length ? "inline-flex" : "none";
  }
  if (resetMobile) resetMobile.style.display = keys.length ? "inline-flex" : "none";
  if (badge) {
    badge.innerHTML = keys.length
      ? `<strong>${keys.length} active ad-hoc swap override(s):</strong> ${keys.sort().map(k => `${escHtml(k)} (${escHtml(ov[k].role.replace("PIN_", ""))})`).join(", ")}`
      : "Swaps move the two days' planned workouts once without altering your permanent weekly template.";
  }
}

export function renderWeatherForecastStrip(days) {
  const el = document.getElementById("weatherForecastStrip");
  if (!el) return;
  if (!Array.isArray(days) || !days.length) {
    el.innerHTML = `<div class="sw-pad kpi-sub">No 5-day weather forecast available. Enable Open-Meteo in System.</div>`;
    return;
  }
  el.innerHTML = `
    <div class="sw-wx-grid5" aria-label="5-day run-hour weather forecast">
      ${days.slice(0, 5).map(d => {
        const hb = heatBandMeta(d.level);
        const penTxt = d.force_hr_fallback ? "HR CAP" : (Number(d.pace_penalty_pct || 0) > 0 ? `+${d.pace_penalty_pct}%` : "COOL");
        const iconKind = d.is_heavy_rain_or_storm ? "storm" : (d.is_rainy ? "rain" : (hb.severe || hb.moderate ? "heat" : "clear"));
        const toneCls = d.is_heavy_rain_or_storm ? "is-storm" : (d.is_rainy ? "is-rain" : (hb.severe ? "is-storm" : (hb.moderate ? "is-hot" : "")));
        const flag = d.is_heavy_rain_or_storm ? "STORM/RAIN" : (d.is_rainy ? `RAIN ${Math.round(d.precip_prob || 0)}%` : (d.is_strong_wind ? `WIND ${Math.round(d.wind_kph || 0)}K` : ""));
        return `
          <div class="sw-wx-cell ${toneCls}">
            <div class="mono bm-wx-cell-head">
              <strong>${escHtml(d.weekday)} ${escHtml(String(d.date || "").slice(5))}</strong>
              <span class="bm-wx-icon">${wxIconSvg(iconKind)}</span>
            </div>
            <div class="mono bm-wx-temp">${escHtml(d.temp_c)}&deg;C <span class="bm-wx-dew">Dew ${escHtml(d.dew_point_c)}&deg;</span></div>
            <div class="mono bm-wx-meta">${String(d.hour ?? 6).padStart(2, "0")}:00 &middot; ${penTxt}${d.wbgt_c != null ? ` &middot; WBGT ${escHtml(d.wbgt_c)}&deg;` : ""}</div>
            ${flag ? `<div class="bm-wx-flag mono">${escHtml(flag)}</div>` : `<div class="bm-wx-flag is-muted mono">${escHtml(hb.lvl)}</div>`}
          </div>
        `;
      }).join("")}
    </div>
  `;
}

function slideOverHtml(day, weatherByDate) {
  const vis = resolveWorkoutVisual(day);
  const wx = weatherByDate[day.date];
  const hasSteps = !day.is_past && vis.cls !== "rest" && Array.isArray(day.steps) && day.steps.length;
  const syntaxId = `calIcuSyntaxBox-${day.date}`;
  const isDone = vis.cls === "done" || !!day.is_completed;
  const tag = isDone ? "DONE" : dayLabel(day);
  const wxDetails = [];
  if (wx) {
    if (wx.temp_c != null) wxDetails.push(`${wx.temp_c}°C`);
    if (wx.wbgt_c != null) wxDetails.push(`WBGT ${wx.wbgt_c}°`);
    else if (wx.dew_point_c != null) wxDetails.push(`Dew ${wx.dew_point_c}°`);
    if (wx.force_hr_fallback) wxDetails.push("HR cap");
    else if (Number(wx.pace_penalty_pct || 0) > 0) wxDetails.push(`+${wx.pace_penalty_pct}% pace`);
  }
  return `
    <div class="bm-slideover-backdrop" data-cal-close-slideover>
      <aside class="lc-inrow-drawer bm-slideover" id="calDayDetail" role="dialog" aria-modal="true" aria-labelledby="calSlideoverTitle">
        <div class="bm-so-head">
          <div class="bm-so-meta mono">
            <span>${escHtml(day.weekday)} &middot; ${escHtml(day.date)}</span>
            <span class="bm-badge ${vis.cls}">${escHtml(tag)}</span>
          </div>
          <button type="button" class="bm-ghost-btn bm-so-close" data-cal-close-btn aria-label="Close session inspector">Close &times;</button>
        </div>

        <h2 class="bm-so-title" id="calSlideoverTitle">${escHtml(day.title || "")}</h2>

        <div class="bm-so-metrics mono">
          ${day.is_exact
            ? `${escHtml(day.estimated_km)} km &middot; ${escHtml(day.duration_fmt)}${day.estimated_tss != null ? ` &middot; ~${escHtml(day.estimated_tss)} TSS` : ""}`
            : "Projected Range"}
        </div>

        ${wx ? `
          <div class="bm-so-wx-card">
            <div>
              <div class="bm-so-kicker mono">Run-Hour Weather Briefing</div>
              <div class="mono bm-so-wx-vals">${escHtml(wxDetails.join(" · "))}</div>
            </div>
            ${wxBadgeHtml(wx, false)}
          </div>
        ` : ""}

        ${hasSteps
          ? `<div class="bm-so-step-box">${renderWorkoutStepBar(day.steps)}</div>`
          : `<div class="bm-so-note-card"><div class="bm-so-kicker mono">Session Overview</div><p>${escHtml(day.summary || day.note || "Recovery / logged activity.")}</p></div>`}

        ${(day.note || day.summary || day.logged_today_km) ? `
          <div class="bm-so-notes">
            <div class="bm-so-kicker mono">Coach Notes</div>
            <p>${escHtml(day.note || day.summary || "")}${day.logged_today_km ? ` &bull; Logged: ${escHtml(day.logged_today_km)} km (${escHtml(day.logged_today_min)}m)` : ""}</p>
          </div>
        ` : ""}

        ${day.rep_debrief ? renderRepDebriefBox(day.rep_debrief, day.date || "", null, { compact: true }) : ""}

        ${day.intervals_icu_syntax ? `
          <div class="bm-so-syntax">
            <div class="bm-so-kicker mono">Intervals.icu Workout Syntax</div>
            <pre id="${escHtml(syntaxId)}" class="sw-syntax-pre mono">${escHtml(day.intervals_icu_syntax)}</pre>
          </div>
        ` : ""}

        <div class="bm-so-footer">
          ${!day.is_past ? `<button type="button" class="bm-btn-amber" data-fill-swap="${escHtml(day.date)}">&#8644; Swap This Day</button>` : ""}
          ${day.intervals_icu_syntax ? `<button type="button" class="bm-ghost-btn" onclick="copySyntax('${escHtml(syntaxId)}')">Copy Syntax</button>` : ""}
          <button type="button" class="bm-ghost-btn" data-cal-close-btn>Close</button>
        </div>
      </aside>
    </div>
  `;
}

function renderDesktopMatrix(cal, boardEl) {
  const weatherByDate = weatherByDateMap(cal);
  const firstDate = String(cal.weeks[0]?.start_date || "").slice(5);
  const lastDate = String(cal.weeks[cal.weeks.length - 1]?.end_date || "").slice(5);
  const rangeLbl = document.getElementById("calRangeLabel");
  const rangeWk = document.getElementById("calRangeWeeks");
  if (rangeLbl) rangeLbl.textContent = firstDate && lastDate ? `${firstDate} – ${lastDate}` : "Calendar Window";
  if (rangeWk) rangeWk.textContent = `${activeWeeksCount()}W`;

  const s = cal.summary || {};
  const sumEl = document.getElementById("calSummaryGrid");
  if (sumEl) {
    sumEl.innerHTML = `
      <div class="bm-stat-pill"><div class="lb-kpi-lbl">Projected (${s.projected_weeks ?? 0}W)</div><div class="bm-stat-val mono">${escHtml(s.total_projected_km ?? 0)} km</div></div>
      <div class="bm-stat-pill"><div class="lb-kpi-lbl">Total Time</div><div class="bm-stat-val mono">${escHtml(s.total_projected_time_fmt || "0m")}</div></div>
      <div class="bm-stat-pill"><div class="lb-kpi-lbl">Weekly Avg</div><div class="bm-stat-val bm-stat-sm mono">${escHtml(s.avg_weekly_km ?? 0)} km/wk</div></div>
      <div class="bm-stat-pill"><div class="lb-kpi-lbl">Avg Duration</div><div class="bm-stat-val bm-stat-sm mono">${escHtml(s.avg_weekly_time_fmt || "0m")}/wk</div></div>
    `;
  }

  const maxWk = Math.max(40, ...cal.weeks.map(wk => Number(wk.estimated_total_km || 0)));
  const r = 24;
  const circ = 2 * Math.PI * r;
  const innerR = r - 6;
  const innerCirc = 2 * Math.PI * innerR;

  const dowHead = `
    <div class="bm-dow-head" aria-hidden="true">
      <div class="bm-dow-lbl bm-dow-ring">WEEK RING</div>
      ${["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"].map(lbl => `<div class="bm-dow-lbl">${lbl}</div>`).join("")}
    </div>
  `;

  const weeksHtml = cal.weeks.map(wk => {
    const wkEst = Number(wk.estimated_total_km || 0);
    const pct = Math.min(1, wkEst / maxWk);
    const donePct = wk.is_past_week ? 1 : (wk.completed_km && wkEst > 0 ? Math.min(1, Number(wk.completed_km) / wkEst) : 0);
    const wkTitle = weekTag(wk);
    const ringText = `${String(wkEst).replace(/\.0$/, "")}k`;
    const isRange = wk.low_km != null && wk.low_km !== wk.estimated_total_km;
    const rangeTitle = `${wkTitle} (${wk.start_date.slice(5)}–${wk.end_date.slice(5)}): ${weekKm(wk)} km${wk.phase ? ` · ${wk.phase}` : ""}`;

    const dayCells = (wk.days || []).map(d => {
      const wtUp = String(d.workout_type || "").toUpperCase();
      const vis = resolveWorkoutVisual(d);
      const wx = weatherByDate[d.date];
      const isDone = wtUp === "COMPLETED_RUN" || (!!d.is_completed && wtUp !== "REST" && wtUp !== "CROSS_TRAIN");
      const isA = calUi.mode === "swap" && calUi.swapA === d.date;
      const isB = calUi.mode === "swap" && calUi.swapB === d.date;
      const isSel = calUi.mode === "inspect" && state.selectedCalDate === d.date;
      const cls = ["cal-day-card", "sw-day-cell", "bm-tile", vis.cls];
      if (d.is_today) cls.push("today");
      if (d.is_past) cls.push("past");
      if (isDone && vis.cls !== "done") cls.push("done");
      if (isSel) cls.push("selected");
      if (isA) cls.push("bm-swap-a");
      if (isB) cls.push("bm-swap-b");
      if (!matchesFilter(d)) cls.push("bm-dimmed");

      const tag = wtUp === "COMPLETED_RUN" ? "DONE" : dayLabel(d);
      const topRight = isA
        ? `<span class="bm-badge type-long">SWAP A</span>`
        : isB
          ? `<span class="bm-badge done">SWAP B</span>`
          : (calUi.showWeather && wx
            ? wxBadgeHtml(wx, true)
            : `<span class="bm-badge ${vis.cls}">${d.is_today ? "TODAY" : escHtml(tag)}</span>`);

      const subBadges = [
        d.is_date_override ? `<span class="bm-micro-tag">SWP</span>` : "",
        d.races && d.races.length ? `<span class="bm-micro-tag is-race">${escHtml(d.races[0].priority)}-RACE</span>` : "",
      ].filter(Boolean).join("");

      const metricLeft = !d.is_exact ? "Range" : (vis.cls === "rest" ? "Rest" : `${d.estimated_km} km`);
      const metricRight = d.is_exact && vis.cls !== "rest" ? escHtml(d.duration_fmt || "") : "";

      return `
        <button type="button" class="${cls.join(" ")}" data-cal-date="${escHtml(d.date)}" aria-pressed="${isSel || isA || isB ? "true" : "false"}">
          <div class="bm-tile-top-group">
            <div class="bm-tile-head">
              <span class="bm-day-num mono${d.is_today ? " is-today" : ""}">${escHtml(String(d.date || "").slice(8))}${d.is_today ? `<span class="bm-today-dot" aria-label="Today">T</span>` : ""}</span>
              ${topRight}
            </div>
            <div class="bm-tile-title">${escHtml(plainTitle(d))}</div>
            ${subBadges ? `<div class="bm-tile-tags">${subBadges}</div>` : ""}
          </div>
          <div class="bm-tile-foot">
            ${d.is_exact && vis.cls !== "rest" ? renderMiniStepSilhouette(d, 106, 16) : ""}
            <div class="bm-tile-metrics mono">
              <span>${escHtml(metricLeft)}</span>
              <span>${metricRight}</span>
            </div>
          </div>
        </button>
      `;
    }).join("");

    return `
      <section class="lc-week-sheet bm-week-row" id="calWeek-${escHtml(wk.start_date)}">
        <div class="bm-ring-cell${wk.is_current_week ? " cur" : ""}" title="${escHtml(rangeTitle)}">
          <svg class="bm-ring-svg" width="60" height="60" viewBox="0 0 60 60" aria-label="${escHtml(rangeTitle)}">
            <circle cx="30" cy="30" r="${r}" fill="none" stroke="var(--s-line)" stroke-width="4.5" />
            <circle cx="30" cy="30" r="${r}" fill="none" stroke="${wk.is_current_week ? "var(--s-accent)" : "var(--s-easy)"}" stroke-width="4.5" stroke-dasharray="${(pct * circ).toFixed(1)} ${circ.toFixed(1)}" stroke-linecap="round" transform="rotate(-90 30 30)" />
            ${donePct > 0 ? `<circle cx="30" cy="30" r="${innerR}" fill="none" stroke="var(--s-done)" stroke-width="2.5" stroke-dasharray="${(donePct * innerCirc).toFixed(1)} ${innerCirc.toFixed(1)}" stroke-linecap="round" transform="rotate(-90 30 30)" />` : ""}
            <text x="30" y="34" text-anchor="middle" font-size="11.5" font-family="var(--font-mono)" font-weight="700" fill="var(--s-ink)">${escHtml(ringText)}</text>
          </svg>
          <div class="bm-ring-meta">
            <div class="bm-ring-lbl mono${wk.is_current_week ? " is-cur" : ""}">${escHtml(wkTitle)}</div>
            <div class="bm-ring-sub mono">${escHtml(String(wk.run_days_count ?? 0))}r &middot; ${escHtml(wk.estimated_time_fmt || "0m")}${isRange ? ` &middot; ${escHtml(weekKm(wk))}k` : ""}</div>
          </div>
        </div>
        <div class="lc-7col bm-7col">${dayCells}</div>
      </section>
    `;
  }).join("");

  boardEl.innerHTML = `${dowHead}<div class="bm-weeks-list">${weeksHtml}</div>`;

  const mount = document.getElementById("calSlideoverMount");
  if (mount) {
    const selDay = calUi.mode === "inspect" && state.selectedCalDate ? state.calDaysByDate[state.selectedCalDate] : null;
    mount.innerHTML = selDay ? slideOverHtml(selDay, weatherByDate) : "";
  }
  syncRangeMenuUi();
  syncFilterBarUi();
  syncWeatherOverlayUi();
  syncSwapControlsUi({ writeInputs: false });
}

export function renderCalendar(cal) {
  state.lastCalendarData = cal;
  state.calDaysByDate = {};
  const calWx = cal && (Array.isArray(cal.weather_forecast_7d) && cal.weather_forecast_7d.length ? cal.weather_forecast_7d : cal.weather_forecast_5d);
  if (calWx && Array.isArray(calWx)) renderWeatherForecastStrip(calWx);

  const sumEl = document.getElementById("calSummaryGrid");
  const boardEl = document.getElementById("calendarBoard");
  const mount = document.getElementById("calSlideoverMount");
  if (!sumEl || !boardEl) return;

  if (!cal || !Array.isArray(cal.weeks) || !cal.weeks.length) {
    sumEl.innerHTML = "";
    if (mount) mount.innerHTML = "";
    const mSum = document.getElementById("calMobileSummary");
    if (mSum) mSum.innerHTML = "";
    boardEl.innerHTML = `<div class="sw-pad empty-state"><strong>No calendar data available</strong>Sync activities or wellness data to build your training calendar.</div>`;
    return;
  }

  cal.weeks.forEach(wk => (wk.days || []).forEach(d => { state.calDaysByDate[d.date] = d; }));
  if (isCalendarMobile()) {
    if (mount) mount.innerHTML = "";
    renderMobileCalendar(cal, boardEl);
    return;
  }
  renderDesktopMatrix(cal, boardEl);
}

export function calendarDayDetailHtml(day, { inline = false } = {}) {
  const bCls = calBadgeClass(day.workout_type);
  const stepBarHtml = (!day.is_past && day.workout_type !== "REST" && Array.isArray(day.steps) && day.steps.length)
    ? renderWorkoutStepBar(day.steps)
    : "";
  const syntaxId = inline ? `calIcuSyntaxBox-${day.date}` : "calIcuSyntaxBox";
  const syntaxHtml = day.intervals_icu_syntax
    ? `<div style="display:flex;justify-content:space-between;align-items:center;margin-top:8px;">
         <span class="kpi-label">Intervals.icu Structured Workout Syntax</span>
         <button type="button" class="secondary sm" onclick="copySyntax('${escHtml(syntaxId)}')">Copy Syntax</button>
       </div>
       <pre id="${escHtml(syntaxId)}" class="mono">${escHtml(day.intervals_icu_syntax)}</pre>`
    : "";
  const swapActionBtn = !day.is_past
    ? `<button type="button" class="secondary sm" data-fill-swap="${escHtml(day.date)}">Use in Swap</button>`
    : "";
  const closeBtn = inline ? "" : `<button type="button" class="secondary sm" onclick="closeCalendarDayDetail()">Close</button>`;
  const sizeBadge = day.is_exact
    ? `<span class="badge blue">${escHtml(day.estimated_km)} km &bull; ${escHtml(day.duration_fmt)} &bull; ~${escHtml(day.estimated_tss)} TSS</span>`
    : "";
  const heading = inline
    ? `<div class="cal-row-detail-head">
         <span class="badge ${bCls}">${escHtml(day.workout_type)}</span>
         ${sizeBadge}
         ${swapActionBtn}
       </div>`
    : `<h3>
      <span>${escHtml(day.weekday)} ${escHtml(day.date)} &mdash; ${escHtml(day.title)}</span>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
        <span class="badge ${bCls}">${escHtml(day.workout_type)}</span>
        ${sizeBadge}
        ${swapActionBtn}
        ${closeBtn}
      </div>
    </h3>`;
  return `
    ${heading}
    <p style="margin:0 0 6px;">${escHtml(day.summary)}</p>
    ${stepBarHtml}
    <div class="kpi-sub">${escHtml(day.note || "")}${day.logged_today_km ? ` &bull; Logged today: ${escHtml(day.logged_today_km)} km (${escHtml(day.logged_today_min)}m)` : ""}</div>
    ${day.rep_debrief ? renderRepDebriefBox(day.rep_debrief, day.date || "", null, { compact: true }) : ""}
    ${syntaxHtml}
  `;
}

export function inspectCalendarDay(dateIso) {
  const day = state.calDaysByDate[dateIso];
  if (!day) return;
  if (isCalendarMobile()) {
    state.selectedCalDate = state.selectedCalDate === dateIso ? null : dateIso;
    if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
    const btn = document.querySelector(`#calendarBoard [data-cal-date="${CSS.escape(dateIso)}"]`);
    if (btn) btn.focus({ preventScroll: true });
    return;
  }

  calUi.rangeMenuOpen = false;
  if (calUi.mode === "swap") {
    if (!calUi.swapA || (calUi.swapA && calUi.swapB)) {
      calUi.swapA = dateIso;
      calUi.swapB = null;
    } else if (calUi.swapA !== dateIso) {
      calUi.swapB = dateIso;
    }
    syncSwapControlsUi({ writeInputs: true });
    if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
    return;
  }

  calUi.mode = "inspect";
  state.selectedCalDate = dateIso;
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
}

export function closeCalendarDayDetail() {
  state.selectedCalDate = null;
  if (calUi.mode === "inspect") calUi.mode = "browse";
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
}

let calReqSeq = 0;

export async function refreshCalendar() {
  const reqId = ++calReqSeq;
  const planned = document.getElementById("plannedSelect").value;
  const modality = document.getElementById("modalitySelect").value;
  const tm = isTreadmillEnabled() ? "true" : "false";
  const { weeks, pastWeeks } = wantedFetchParams();
  try {
    const data = await apiFetch(`/api/calendar?weeks=${weeks}&past_weeks=${pastWeeks}&planned_type=${planned}&modality=${modality}&indoor_treadmill=${tm}`);
    if (reqId !== calReqSeq) return;
    renderCalendar(data);
  } catch (err) {
    if (reqId !== calReqSeq) return;
    const boardEl = document.getElementById("calendarBoard");
    if (boardEl) boardEl.innerHTML = `<div class="empty-state"><strong>Unable to load Calendar</strong>${escHtml(err.message)}</div>`;
  }
}

export async function swapScheduleDays() {
  return withBusyButton(async () => {
    const aEl = document.getElementById("swapDateA");
    const bEl = document.getElementById("swapDateB");
    const dateA = aEl ? aEl.value : "";
    const dateB = bEl ? bEl.value : "";
    if (!dateA || !dateB) return showToast("Select both dates to swap.", true);
    if (dateA === dateB) return showToast("Choose two distinct dates.", true);
    try {
      const json = await apiFetch("/api/schedule/swap-days", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ date_a: dateA, date_b: dateB }),
      });
      state.currentDateOverrides = json.date_overrides || {};
      renderSwapStatus(state.currentDateOverrides);
      calUi.mode = "browse";
      calUi.swapA = null;
      calUi.swapB = null;
      if (isCalendarMobile()) toggleSwapForm(false);
      else syncSwapControlsUi({ writeInputs: false });
      showToast(`Swapped ${dateA} ↔ ${dateB} (this week only).`);
      await state.onRefreshDashboard();
      await refreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Swap failed: ${err.message}`, true);
    }
  });
}

export async function clearDateOverrides() {
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/schedule/date-overrides", { method: "DELETE" });
      state.currentDateOverrides = {};
      calUi.swapA = null;
      calUi.swapB = null;
      syncSwapControlsUi({ writeInputs: true });
      renderSwapStatus({});
      showToast("Cleared ad-hoc schedule swaps.");
      await state.onRefreshDashboard();
      await refreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Reset failed: ${err.message}`, true);
    }
  });
}
