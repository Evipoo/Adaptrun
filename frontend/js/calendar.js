import { state, DOW_LABELS, escHtml, showToast, withBusyButton, updateActivePreset, isTreadmillEnabled, heatBandMeta } from "./state.js";
import { apiFetch } from "./api.js";
import { renderWorkoutStepBar, renderRepDebriefBox } from "./today.js";

// ---------------------------------------------------------------------------
// Mobile layout (<= 640px): Rolling (yesterday + today + 7 days) or Block (one row per week).
// Desktop keeps the Mon–Sun grid below. Layout is chosen in JS because the markup differs.
// ---------------------------------------------------------------------------
export const CAL_MOBILE_QUERY = "(max-width: 640px)";
const CAL_MODE_KEY = "adaptrun.calMobileMode";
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
  blockFocusWeek: null, // start_date of a week drilled into from Block, outside the rolling window
};

export function isCalendarMobile() {
  return !!(calLayout.mql && calLayout.mql.matches);
}

function activeWeeksCount() {
  return isCalendarMobile() ? calLayout.blockWeeks : state.calendarWeeksCount;
}

export function setCalendarWeeks(w) {
  if (isCalendarMobile()) {
    calLayout.blockWeeks = w;
    calLayout.blockFocusWeek = null;
  } else {
    state.calendarWeeksCount = w;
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
}

// What the current layout needs from /api/calendar.
function wantedFetchParams() {
  const showPastEl = document.getElementById("calShowPast");
  const showPast = (showPastEl && showPastEl.checked) ? 1 : 0;
  if (isCalendarMobile() && calLayout.mode === "rolling") {
    return { weeks: ROLLING_WEEKS, pastWeeks: ROLLING_PAST_WEEKS };
  }
  return { weeks: activeWeeksCount(), pastWeeks: showPast };
}

// Rolling only needs yesterday..today+7, so any response with >= 2 forward weeks and
// last week included covers it. Block and desktop need the exact horizon.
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
    renderCalendar(cal); // show something immediately, then fetch the right horizon
    refreshCalendar();
  }
}

export function initCalendarLayout() {
  if (!window.matchMedia) return;
  calLayout.mql = window.matchMedia(CAL_MOBILE_QUERY);
  const onChange = () => {
    state.selectedCalDate = null;
    const detail = document.getElementById("calDayDetail");
    if (detail) detail.style.display = "none";
    applyCalendarLayoutClasses();
    renderFromCacheOrRefetch();
  };
  if (calLayout.mql.addEventListener) calLayout.mql.addEventListener("change", onChange);
  else if (calLayout.mql.addListener) calLayout.mql.addListener(onChange);
  applyCalendarLayoutClasses();
}

// ---------------------------------------------------------------------------
// Calendar view model: response + mode -> rows. Pure; no DOM access.
// ---------------------------------------------------------------------------
function dayTypeClass(d) {
  const wtUp = String(d.workout_type || "").toUpperCase();
  if (wtUp === "REST") return "rest";
  if (wtUp === "RACE_EXECUTION" || (d.races && d.races.length)) return "race";
  if (wtUp === "LONG_RUN" || wtUp === "RACE_PACE_LONG" || wtUp === "B2B_FATIGUE_RUN" || wtUp === "MEDIUM_LONG_RUN") return "type-long";
  if (wtUp === "THRESHOLD" || wtUp === "VO2MAX" || wtUp === "TEMPO_Z3") return "type-quality";
  if (wtUp === "HILL_REPS" || wtUp === "SUSTAINED_CLIMB" || wtUp === "DOWNHILL_CONDITIONING") return "type-hills";
  return "type-easy";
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

export function toDayRow(d, weatherByDate) {
  const wtUp = String(d.workout_type || "").toUpperCase();
  const isRest = wtUp === "REST";
  const isDone = wtUp === "COMPLETED_RUN" || !!d.is_completed;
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

// The watch title ends in the distance, which the calendar already shows beside it.
const plainTitle = d => String(d.title || "").replace(/ [\d.]+ km$/, "");

// Beyond the 14 planned days only the kind of day is known, not which hard session it is.
function dayLabel(d) {
  return !d.is_exact && d.workout_type === "THRESHOLD" ? "HARD" : calShortType(d.workout_type);
}

// Weeks beyond the 14 planned days are a likely range, not a distance.
function weekKm(wk) {
  return wk.low_km != null && wk.low_km !== wk.estimated_total_km ? `${wk.low_km}–${wk.estimated_total_km}` : wk.estimated_total_km;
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
  const weatherByDate = {};
  const wxList = (cal && Array.isArray(cal.weather_forecast_7d) && cal.weather_forecast_7d.length)
    ? cal.weather_forecast_7d
    : ((cal && Array.isArray(cal.weather_forecast_5d)) ? cal.weather_forecast_5d : []);
  wxList.forEach(w => { if (w && w.date) weatherByDate[w.date] = w; });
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
    r.race ? `<span class="badge purple">${escHtml(r.race.priority)}-Race: ${escHtml(r.race.name)}</span>` : "",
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
          <span class="cal-row-head"><span class="badge ${r.badgeClass}">${r.isToday ? "TODAY • " : ""}${escHtml(r.badgeLabel)}</span>${r.isRest ? "" : `<span class="cal-row-title">${escHtml(r.title)}</span>`}</span>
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
    <li class="cal-row-item">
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
  if (wt === "RACE_EXECUTION") return "purple";
  if (wt === "REST") return "green";
  if (wt === "COMPLETED_RUN" || wt === "CROSS_TRAIN") return "green";
  if (wt === "EASY_AEROBIC" || wt === "EASY_STRIDES" || wt === "MEDIUM_LONG_RUN") return "blue";
  if (wt === "VO2MAX" || wt === "THRESHOLD" || wt === "ASSESSMENT_6M_MAS" || wt === "ASSESSMENT_3K_CS") return "red";
  return "amber";
}

export function calShortType(wt) {
  const map = {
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
  return map[wt] || wt;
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
      : "Swaps move a day's pin/cap once without altering your permanent weekly template.";
  }
}

export function renderWeatherForecastStrip(days) {
  const el = document.getElementById("weatherForecastStrip");
  const drawer = document.getElementById("calWeatherDrawer");
  const badge = document.getElementById("calWeatherSummaryBadge");
  if (!el) return;
  if (!Array.isArray(days) || !days.length) {
    el.style.display = "none";
    if (drawer) drawer.style.display = "none";
    return;
  }
  el.style.display = "block";
  if (drawer) drawer.style.display = "";
  if (badge) {
    const first = days[0];
    const hb0 = heatBandMeta(first.level);
    badge.className = `badge ${hb0.badgeCls}`;
    badge.textContent = `${first.temp_c}°C · ${hb0.lvl}`;
  }
  el.innerHTML = `
    <div class="weather-strip-5d" aria-label="5-day run-hour weather forecast">
      ${days.map(d => {
        const hb = heatBandMeta(d.level);
        const lvl = hb.lvl;
        const cls = hb.chipCls;
        const bCls = hb.badgeCls;
        const penTxt = d.force_hr_fallback ? "HR Fallback" : (d.pace_penalty_pct > 0 ? `+${d.pace_penalty_pct}% pace` : "Cool");
        const condTags = [];
        if (d.is_heavy_rain_or_storm) condTags.push(`<span class="badge red" style="font-size:0.64rem;padding:1px 5px;">Storm/Rain</span>`);
        else if (d.is_rainy) condTags.push(`<span class="badge blue" style="font-size:0.64rem;padding:1px 5px;">Rain ${Math.round(d.precip_prob || 0)}%</span>`);
        if (d.is_strong_wind) condTags.push(`<span class="badge amber" style="font-size:0.64rem;padding:1px 5px;">Wind ${Math.round(d.wind_kph || 0)}k</span>`);
        const condRow = condTags.length ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px;">${condTags.join("")}</div>` : "";
        return `
          <div class="weather-day-chip ${cls}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;">
              <strong>${escHtml(d.weekday)} ${escHtml(String(d.date || "").slice(5))}</strong>
              <span class="badge ${bCls}">${escHtml(lvl)}</span>
            </div>
            <div class="mono" style="font-size:0.95rem;font-weight:800;margin:3px 0;">${d.temp_c}&deg;C <span class="kpi-sub">/ Dew ${d.dew_point_c}&deg;C</span></div>
            <div class="kpi-sub">${String(d.hour ?? 6).padStart(2, "0")}:00 &bull; ${penTxt}</div>
            ${condRow}
          </div>
        `;
      }).join("")}
    </div>
  `;
}

function renderBlockWaveSvg(weeks) {
  const waveEl = document.getElementById("calBlockWave");
  if (!waveEl) return;
  if (!Array.isArray(weeks) || !weeks.length) {
    waveEl.innerHTML = "";
    return;
  }

  const w = 960;
  const h = 112;
  const padL = 40;
  const padR = 24;
  const padT = 18;
  const padB = 26;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const vals = weeks.map(wk => {
    const hiRaw = wk.estimated_total_km ?? wk.estimated_km ?? wk.completed_km ?? 0;
    const hi = Number(hiRaw);
    const lo = wk.low_km != null ? Number(wk.low_km) : hi;
    const hasRange = wk.low_km != null && hi > lo;
    const mid = hasRange ? (lo + hi) / 2 : hi;
    return { mid, lo, hi, hasRange };
  });
  const maxKm = Math.max(20, ...vals.map(v => Math.max(v.mid, v.hi))) * 1.12;
  const xFor = (i) => weeks.length === 1 ? padL + plotW / 2 : padL + (i / (weeks.length - 1)) * plotW;
  const yFor = (km) => padT + plotH - (Math.max(0, km) / maxKm) * plotH;

  const gridYs = [0, 0.5, 1].map(f => {
    const km = Math.round(maxKm * f);
    const y = yFor(km);
    return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="var(--border-soft)" stroke-width="1"${f === 0 ? "" : ' stroke-dasharray="3 3"'} />`
      + `<text x="0" y="${(y + 4).toFixed(1)}" font-size="10" font-family="var(--font-mono)" fill="var(--muted)">${km}</text>`;
  }).join("");

  let lineSegs = "";
  for (let i = 0; i < weeks.length - 1; i += 1) {
    const wkA = weeks[i];
    const wkB = weeks[i + 1];
    const x1 = xFor(i).toFixed(1);
    const y1 = yFor(vals[i].mid).toFixed(1);
    const x2 = xFor(i + 1).toFixed(1);
    const y2 = yFor(vals[i + 1].mid).toFixed(1);
    const isDashed = (!wkA.is_exact && !wkA.is_past_week) || (!wkB.is_exact && !wkB.is_past_week);
    lineSegs += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${isDashed ? "var(--muted)" : "var(--text)"}" stroke-width="1.5"${isDashed ? ' stroke-dasharray="4 4"' : ""} />`;
  }

  const pts = weeks.map((wk, i) => {
    const v = vals[i];
    const x = xFor(i);
    const y = yFor(v.mid);
    const isExactOrPast = wk.is_past_week || wk.is_exact;
    const hasRace = (wk.days || []).some(d => d.races && d.races.length);
    const wkLbl = wk.is_current_week ? "NOW" : (wk.is_past_week ? "LAST" : `W+${wk.week_index}`);
    const whisker = v.hasRange
      ? `<line x1="${x.toFixed(1)}" y1="${yFor(v.lo).toFixed(1)}" x2="${x.toFixed(1)}" y2="${yFor(v.hi).toFixed(1)}" stroke="var(--border-strong)" stroke-width="1.5" />`
      + `<line x1="${(x - 4).toFixed(1)}" y1="${yFor(v.lo).toFixed(1)}" x2="${(x + 4).toFixed(1)}" y2="${yFor(v.lo).toFixed(1)}" stroke="var(--border-strong)" stroke-width="1.5" />`
      + `<line x1="${(x - 4).toFixed(1)}" y1="${yFor(v.hi).toFixed(1)}" x2="${(x + 4).toFixed(1)}" y2="${yFor(v.hi).toFixed(1)}" stroke="var(--border-strong)" stroke-width="1.5" />`
      : "";
    const dot = wk.is_current_week
      ? `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="8" fill="none" stroke="var(--accent)" stroke-width="1.5" />`
      + `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4" fill="var(--accent)" />`
      : (wk.is_past_week
        ? `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4" fill="var(--green)" />`
        : (isExactOrPast
          ? `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4" fill="var(--text)" />`
          : `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4" fill="var(--bg)" stroke="var(--text)" stroke-width="1.5" />`));
    const star = hasRace
      ? `<text x="${x.toFixed(1)}" y="${Math.max(10, y - 12).toFixed(1)}" text-anchor="middle" font-size="11" fill="var(--accent)">★</text>`
      : "";
    const valTxt = `${Math.round(v.mid)}`;
    return `<g class="cal-wave-pt" data-scroll-week="${escHtml(wk.start_date)}" role="button" tabindex="0" aria-label="Jump to week ${escHtml(wk.start_date)} (${escHtml(weekKm(wk))} km)" style="cursor:pointer;">
      <rect x="${(x - 22).toFixed(1)}" y="0" width="44" height="${h}" fill="transparent" />
      ${whisker}${dot}${star}
      <text x="${x.toFixed(1)}" y="${Math.max(11, y - (hasRace ? 22 : 10)).toFixed(1)}" text-anchor="middle" font-size="10" font-family="var(--font-mono)" font-weight="${wk.is_current_week ? "700" : "400"}" fill="${wk.is_current_week ? "var(--accent)" : "var(--text-soft)"}">${escHtml(valTxt)}</text>
      <text x="${x.toFixed(1)}" y="${(h - 6).toFixed(1)}" text-anchor="middle" font-size="10" font-family="var(--font-mono)" fill="${wk.is_current_week ? "var(--accent)" : "var(--muted)"}">${escHtml(wkLbl)}</text>
    </g>`;
  }).join("");

  waveEl.innerHTML = `
    <div class="cal-wave-head">
      <span>Block Volume Wave &middot; km / week &middot; Click any node to jump</span>
      <span>Solid = exact / logged &nbsp;&middot;&nbsp; Dashed / hollow = likely range &nbsp;&middot;&nbsp; <span style="color:var(--accent);">●</span> Current &nbsp;&middot;&nbsp; <span style="color:var(--green);">●</span> Past</span>
    </div>
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;overflow:visible;" aria-label="Block volume wave line and dot chart">
      ${gridYs}
      ${lineSegs}
      ${pts}
    </svg>
  `;
}

export function renderCalendar(cal) {
  state.lastCalendarData = cal;
  state.calDaysByDate = {};
  const calWx = cal && (Array.isArray(cal.weather_forecast_7d) && cal.weather_forecast_7d.length ? cal.weather_forecast_7d : cal.weather_forecast_5d);
  if (calWx && Array.isArray(calWx)) {
    renderWeatherForecastStrip(calWx);
  }
  const sumEl = document.getElementById("calSummaryGrid");
  const boardEl = document.getElementById("calendarBoard");
  const waveEl = document.getElementById("calBlockWave");
  if (!sumEl || !boardEl) return;

  if (!cal || !Array.isArray(cal.weeks) || !cal.weeks.length) {
    sumEl.innerHTML = "";
    if (waveEl) waveEl.innerHTML = "";
    const mSum = document.getElementById("calMobileSummary");
    if (mSum) mSum.innerHTML = "";
    boardEl.innerHTML = `<div class="empty-state"><strong>No calendar data available</strong>Sync activities or wellness data to build your training calendar.</div>`;
    return;
  }

  cal.weeks.forEach(wk => (wk.days || []).forEach(d => { state.calDaysByDate[d.date] = d; }));
  if (isCalendarMobile()) {
    if (waveEl) waveEl.innerHTML = "";
    renderMobileCalendar(cal, boardEl);
    return;
  }

  renderBlockWaveSvg(cal.weeks);

  const s = cal.summary || {};
  sumEl.innerHTML = `
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Projected Mileage (${s.projected_weeks ?? 0}W)</div><div class="kpi-val">${s.total_projected_km ?? 0} km</div><div class="kpi-sub">${escHtml(cal.start_date)} &rarr; ${escHtml(cal.end_date)}</div></div>
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Projected Time (${s.projected_weeks ?? 0}W)</div><div class="kpi-val">${escHtml(s.total_projected_time_fmt || "0m")}</div><div class="kpi-sub">${s.total_projected_min ?? 0} total minutes</div></div>
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Avg Weekly Mileage</div><div class="kpi-val">${s.avg_weekly_km ?? 0} km/wk</div><div class="kpi-sub">Current + upcoming weeks</div></div>
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Avg Weekly Time</div><div class="kpi-val">${escHtml(s.avg_weekly_time_fmt || "0m")}/wk</div><div class="kpi-sub">Estimated running duration</div></div>
  `;

  const maxDayKm = Math.max(12, ...cal.weeks.flatMap(wk => (wk.days || []).map(d => Number(d.estimated_km || 0))));

  const headerHtml = `
    <div class="cal-header-row">
      ${DOW_LABELS.map(d => `<div class="cal-header-cell">${d}</div>`).join("")}
    </div>
  `;

  const rowsHtml = cal.weeks.map(wk => {
    const wkCls = wk.is_current_week ? "current-week" : (wk.is_past_week ? "past-week" : "");
    const wkTag = wk.is_current_week
      ? `<span class="badge blue">THIS WEEK</span>`
      : (wk.is_past_week ? `<span class="badge green">LAST WEEK</span>` : `<span class="badge purple">W+${wk.week_index}</span>`);
    const targetLine = wk.is_past_week ? "Logged totals" : (wk.is_exact ? "Planned day by day" : "Likely range");
    const vertLine = wk.target_vert_m ? ` &bull; +${wk.target_vert_m}m` : "";
    const doneLine = (wk.is_current_week && wk.completed_km > 0)
      ? `<span style="color:var(--green);font-weight:700;">DONE ${wk.completed_km} KM</span>`
      : "";

    const sheetHead = `
      <div class="cal-week-sheet-head ${wkCls}">
        <div style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;">
          ${wkTag}
          <strong style="color:var(--text);">${escHtml(wk.start_date.slice(5))} &ndash; ${escHtml(wk.end_date.slice(5))}</strong>
          <span style="color:var(--text-soft);">${escHtml(wk.phase)}</span>
        </div>
        <div style="display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;color:var(--muted);">
          <span><strong style="color:var(--text);">${weekKm(wk)} km</strong> ${wk.is_past_week ? "actual" : "est."}</span>
          <span><strong style="color:var(--text);">${escHtml(wk.estimated_time_fmt)}</strong></span>
          <span>${wk.run_days_count} run${wk.run_days_count === 1 ? "" : "s"} &bull; ~${wk.estimated_total_tss} TSS</span>
          <span>${targetLine}${vertLine}</span>
          ${doneLine}
        </div>
      </div>
    `;

    const dayCards = (wk.days || []).map(d => {
      const clsParts = ["cal-day-card"];
      if (d.is_today) clsParts.push("today");
      if (d.is_past) clsParts.push("past");
      const wtUp = String(d.workout_type || "").toUpperCase();
      if (wtUp === "REST") clsParts.push("rest");
      else if (wtUp === "RACE_EXECUTION" || (d.races && d.races.length)) clsParts.push("race");
      else if (wtUp === "LONG_RUN" || wtUp === "RACE_PACE_LONG" || wtUp === "B2B_FATIGUE_RUN" || wtUp === "MEDIUM_LONG_RUN") clsParts.push("type-long");
      else if (wtUp === "THRESHOLD" || wtUp === "VO2MAX" || wtUp === "TEMPO_Z3" || wtUp === "ASSESSMENT_6M_MAS" || wtUp === "ASSESSMENT_3K_CS") clsParts.push("type-quality");
      else if (wtUp === "HILL_REPS" || wtUp === "SUSTAINED_CLIMB" || wtUp === "DOWNHILL_CONDITIONING") clsParts.push("type-hills");
      else clsParts.push("type-easy");
      if (state.selectedCalDate === d.date) clsParts.push("selected");

      const bCls = calBadgeClass(d.workout_type);
      const kmVal = Number(d.estimated_km || 0);
      const barPct = kmVal > 0 ? Math.min(100, Math.max(8, Math.round((kmVal / maxDayKm) * 100))) : 0;
      const kmBarHtml = d.is_exact ? `<div class="cal-day-kmbar"><div style="width:${barPct}%;"></div></div>` : "";
      const metricsHtml = !d.is_exact
        ? ""
        : d.workout_type === "REST"
        ? `<div class="cal-day-metrics"><span class="time-chip">Rest &bull; 0 km</span></div>`
        : `<div class="cal-day-metrics"><span>${d.estimated_km} km</span><span class="time-chip">&bull; ${escHtml(d.duration_fmt)}</span></div>`;
      const raceChip = (d.races && d.races.length)
        ? `<div style="margin-top:2px;"><span class="badge purple">${escHtml(d.races[0].priority)}-Race: ${escHtml(d.races[0].name)}</span></div>`
        : "";
      const swapChip = d.is_date_override
        ? `<span class="badge amber">SWAPPED</span>`
        : "";
      const doneTag = d.workout_type === "COMPLETED_RUN" ? "DONE" : dayLabel(d);

      return `
        <div class="${clsParts.join(" ")}" data-cal-date="${escHtml(d.date)}">
          <div>
            <div class="cal-day-top">
              <strong><span class="cal-dow-mobile">${escHtml(d.weekday)}</span>${escHtml(d.date.slice(5))}</strong>
              <span class="badge ${bCls}">${d.is_today ? "TODAY • " : ""}${escHtml(doneTag)}</span>
            </div>
            <div class="cal-day-title" style="margin-top:5px;">${escHtml(plainTitle(d))} ${swapChip}</div>
            ${raceChip}
          </div>
          <div>
            ${metricsHtml}
            <div class="cal-day-sub" style="margin-top:3px;">${escHtml(d.summary)}</div>
            ${kmBarHtml}
          </div>
        </div>
      `;
    }).join("");

    return `<section class="cal-week-sheet" id="calWeek-${escHtml(wk.start_date)}">${sheetHead}<div class="cal-7col-grid">${dayCards}</div></section>`;
  }).join("");

  boardEl.innerHTML = headerHtml + rowsHtml;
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
    ? `<span class="badge blue">${day.estimated_km} km &bull; ${escHtml(day.duration_fmt)} &bull; ~${day.estimated_tss} TSS</span>`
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
    <div class="kpi-sub">${escHtml(day.note || "")}${day.logged_today_km ? ` &bull; Logged today: ${day.logged_today_km} km (${day.logged_today_min}m)` : ""}</div>
    ${day.rep_debrief ? renderRepDebriefBox(day.rep_debrief, day.date || "", null, { compact: true }) : ""}
    ${syntaxHtml}
  `;
}

export function inspectCalendarDay(dateIso) {
  const day = state.calDaysByDate[dateIso];
  if (!day) return;
  if (isCalendarMobile()) {
    // Accordion: one open at a time, tap again to collapse.
    state.selectedCalDate = state.selectedCalDate === dateIso ? null : dateIso;
    if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
    const btn = document.querySelector(`#calendarBoard [data-cal-date="${CSS.escape(dateIso)}"]`);
    if (btn) btn.focus({ preventScroll: true });
    return;
  }
  const el = document.getElementById("calDayDetail");
  if (!el) return;
  state.selectedCalDate = dateIso;
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
  el.style.display = "block";
  el.innerHTML = calendarDayDetailHtml(day);
}

export function closeCalendarDayDetail() {
  state.selectedCalDate = null;
  const el = document.getElementById("calDayDetail");
  if (el) el.style.display = "none";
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
