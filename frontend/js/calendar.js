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
  if (!el) return;
  if (!Array.isArray(days) || !days.length) {
    el.innerHTML = `<div class="sw-pad kpi-sub">No 5-day weather forecast available. Enable Open-Meteo in 06 System.</div>`;
    return;
  }
  el.innerHTML = `
    <div class="sw-wx-grid5" aria-label="5-day run-hour weather forecast">
      ${days.slice(0, 5).map(d => {
        const hb = heatBandMeta(d.level);
        const penTxt = d.force_hr_fallback ? "HR CAP" : (Number(d.pace_penalty_pct || 0) > 0 ? `+${d.pace_penalty_pct}%` : "COOL");
        const flag = d.is_heavy_rain_or_storm ? "STORM/RAIN" : (d.is_rainy ? `RAIN ${Math.round(d.precip_prob || 0)}%` : (d.is_strong_wind ? `WIND ${Math.round(d.wind_kph || 0)}K` : ""));
        return `
          <div class="sw-wx-cell">
            <div class="mono" style="display:flex;justify-content:space-between;gap:4px;margin-bottom:4px;">
              <strong>${escHtml(d.weekday)} ${escHtml(String(d.date || "").slice(5))}</strong>
              <span style="color:${hb.severe || hb.moderate ? "var(--s-warn)" : "var(--s-muted)"};">${escHtml(hb.lvl)}</span>
            </div>
            <div class="mono" style="font-size:14px;font-weight:700;">${d.temp_c}&deg;C <span style="font-size:11px;color:var(--s-muted);font-weight:400;">/ Dew ${d.dew_point_c}&deg;</span></div>
            <div class="mono" style="color:var(--s-muted);font-size:11px;margin-top:2px;">${String(d.hour ?? 6).padStart(2, "0")}:00 &middot; ${penTxt}</div>
            ${flag ? `<div class="mono" style="color:var(--s-warn);font-size:11px;margin-top:3px;">${escHtml(flag)}</div>` : ""}
          </div>
        `;
      }).join("")}
    </div>
  `;
}

function renderBlockWaveSvg(weeks) {
  const waveEl = document.getElementById("calBlockWave");
  if (!waveEl) return;
  if (!Array.isArray(weeks) || !weeks.length) { waveEl.innerHTML = ""; return; }

  const w = 580, h = 108;
  const padL = 36, padR = 32, topY = 24, baseY = 82;
  const plotW = w - padL - padR;
  const plotH = baseY - topY;

  const vals = weeks.map(wk => {
    const hi = Number(wk.estimated_total_km ?? wk.estimated_km ?? wk.completed_km ?? 0);
    const lo = wk.low_km != null ? Number(wk.low_km) : hi;
    const isRange = wk.low_km != null && hi > lo;
    const mid = isRange ? (lo + hi) / 2 : hi;
    return { mid, lo, hi, isRange };
  });
  const allVals = vals.flatMap(v => v.isRange ? [v.lo, v.hi] : [v.hi]);
  const minV = Math.max(0, Math.floor((Math.min(...allVals) - 6) / 5) * 5);
  const maxV = Math.ceil((Math.max(10, ...allVals) + 6) / 5) * 5;
  const span = maxV - minV || 1;
  const midV = Math.round((minV + maxV) / 2);
  const xFor = i => weeks.length === 1 ? padL + plotW / 2 : padL + (i * plotW) / (weeks.length - 1);
  const yFor = v => baseY - ((v - minV) / span) * plotH;

  const guides = [maxV, midV, minV].map(val => {
    const y = yFor(val);
    return `<line x1="${padL - 6}" y1="${y.toFixed(1)}" x2="${w - padR + 10}" y2="${y.toFixed(1)}" stroke="var(--s-line-soft)" stroke-width="1" />`
      + `<text x="0" y="${(y + 4).toFixed(1)}" font-size="11" font-family="var(--font-mono)" fill="var(--s-muted)">${val}</text>`;
  }).join("");

  const pts = weeks.map((wk, i) => ({
    wk,
    x: xFor(i),
    y: yFor(vals[i].mid),
    yLo: yFor(vals[i].lo),
    yHi: yFor(vals[i].hi),
    isRange: vals[i].isRange,
    hasRace: (wk.days || []).some(d => d.races && d.races.length),
  }));
  const linePath = pts.map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const areaPath = `${pts[0].x.toFixed(1)},${baseY} ${linePath} ${pts[pts.length - 1].x.toFixed(1)},${baseY}`;

  const segs = pts.slice(0, -1).map((p, i) => {
    const n = pts[i + 1];
    const dashed = (!p.wk.is_exact && !p.wk.is_past_week) || (!n.wk.is_exact && !n.wk.is_past_week);
    return `<line x1="${p.x.toFixed(1)}" y1="${p.y.toFixed(1)}" x2="${n.x.toFixed(1)}" y2="${n.y.toFixed(1)}" stroke="var(--s-ink)" stroke-width="1.8" stroke-opacity="${dashed ? "0.65" : "0.92"}"${dashed ? ' stroke-dasharray="4 3"' : ""} />`;
  }).join("");

  const nodes = pts.map(p => {
    const wk = p.wk;
    const stroke = wk.is_current_week ? "var(--s-accent)" : wk.is_past_week ? "var(--s-done)" : "var(--s-ink)";
    const fill = p.isRange ? "var(--s-bg)" : stroke;
    const r = wk.is_current_week ? 5.2 : 4.0;
    const lblY = Math.max(12, (p.isRange ? p.yHi : p.y) - 9);
    const axisLbl = wk.is_past_week ? "LAST" : wk.is_current_week ? "NOW" : `W+${wk.week_index}`;
    const whisker = p.isRange
      ? `<line x1="${p.x.toFixed(1)}" y1="${p.yHi.toFixed(1)}" x2="${p.x.toFixed(1)}" y2="${p.yLo.toFixed(1)}" stroke="var(--s-seg-mid)" stroke-width="1.5" />`
      + `<line x1="${(p.x - 4).toFixed(1)}" y1="${p.yHi.toFixed(1)}" x2="${(p.x + 4).toFixed(1)}" y2="${p.yHi.toFixed(1)}" stroke="var(--s-seg-mid)" stroke-width="1.5" />`
      + `<line x1="${(p.x - 4).toFixed(1)}" y1="${p.yLo.toFixed(1)}" x2="${(p.x + 4).toFixed(1)}" y2="${p.yLo.toFixed(1)}" stroke="var(--s-seg-mid)" stroke-width="1.5" />`
      : "";
    return `<g class="seg-hit" data-scroll-week="${escHtml(wk.start_date)}" role="button" tabindex="0" aria-label="${escHtml(axisLbl)} ${escHtml(weekKm(wk))} km" style="cursor:pointer;">
      <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="16" fill="transparent" />
      ${whisker}
      ${wk.is_current_week ? `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="9.5" fill="none" stroke="var(--s-accent)" stroke-opacity="0.45" stroke-width="1.5" />` : ""}
      <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${r}" fill="${fill}" stroke="${stroke}" stroke-width="1.8" />
      <text x="${p.x.toFixed(1)}" y="${lblY.toFixed(1)}" text-anchor="middle" font-size="11" font-family="var(--font-mono)" fill="${wk.is_current_week ? "var(--s-accent)" : "var(--s-ink)"}" font-weight="${wk.is_current_week ? "700" : "400"}">${escHtml(weekKm(wk))}K${p.hasRace ? " ★" : ""}</text>
      <text x="${p.x.toFixed(1)}" y="${h - 4}" text-anchor="middle" font-size="11" font-family="var(--font-mono)" fill="${wk.is_current_week ? "var(--s-accent)" : "var(--s-muted)"}" font-weight="${wk.is_current_week ? "700" : "400"}">${escHtml(axisLbl)}</text>
    </g>`;
  }).join("");

  waveEl.innerHTML = `
    <div class="mono" style="font-size:11px;color:var(--s-muted);margin-bottom:6px;display:flex;justify-content:space-between;">
      <span>BLOCK VOLUME WAVE (CLICK WEEK TO JUMP)</span>
      <span>&#9733; RACE</span>
    </div>
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;" aria-label="Block weekly mileage line and dot graph">
      ${guides}
      <polygon points="${areaPath}" fill="var(--s-ink)" fill-opacity="0.06" />
      <line x1="${padL - 6}" y1="${baseY}" x2="${w - padR + 10}" y2="${baseY}" stroke="var(--s-line-strong)" stroke-width="1" />
      ${segs}
      ${nodes}
    </svg>
  `;
}

function inRowDrawerHtml(day) {
  const hasSteps = !day.is_past && day.workout_type !== "REST" && Array.isArray(day.steps) && day.steps.length;
  const syntaxId = `calIcuSyntaxBox-${day.date}`;
  const wtUp = String(day.workout_type || "").toUpperCase();
  const typeCls = wtUp === "COMPLETED_RUN" ? "type-text-done" : (wtUp === "REST" ? "type-text-rest" : ((wtUp === "THRESHOLD" || wtUp === "VO2MAX" || wtUp === "TEMPO_Z3") ? "type-text-quality" : ((wtUp.includes("LONG") || wtUp.includes("HILL") || wtUp.includes("CLIMB")) ? "type-text-long" : (wtUp === "RACE_EXECUTION" ? "type-text-race" : "type-text-easy"))));
  return `
    <div class="lc-inrow-drawer" id="calDayDetail">
      <div class="lc-inrow-left">
        <div class="mono" style="font-size:12px;color:var(--s-muted);margin-bottom:8px;">
          ${escHtml(day.weekday)} ${escHtml(day.date.slice(5))} &middot; <strong class="${typeCls}">${escHtml(dayLabel(day))}</strong> &middot; ${escHtml(String(day.title || "").toUpperCase())}
        </div>
        ${hasSteps ? renderWorkoutStepBar(day.steps) : `<p style="margin:0;font-size:13px;color:var(--s-ink-soft);">${escHtml(day.summary || day.note || "")}</p>`}
      </div>
      <div class="lc-inrow-right">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <span class="mono" style="font-size:11px;font-weight:700;color:var(--s-muted);">DETAIL &amp; ACTIONS</span>
          <button type="button" class="sw-text-act" onclick="closeCalendarDayDetail()">Close &times;</button>
        </div>
        <p style="margin:0;font-size:13px;color:var(--s-ink-soft);">${escHtml(day.note || day.summary || "")}${day.logged_today_km ? ` &bull; Logged: ${day.logged_today_km} km (${day.logged_today_min}m)` : ""}</p>
        ${day.rep_debrief ? renderRepDebriefBox(day.rep_debrief, day.date || "", null, { compact: true }) : ""}
        ${day.intervals_icu_syntax ? `<pre id="${escHtml(syntaxId)}" class="sw-syntax-pre mono">${escHtml(day.intervals_icu_syntax)}</pre>` : ""}
        <div style="display:flex;flex-wrap:wrap;gap:14px;">
          ${day.intervals_icu_syntax ? `<button type="button" class="sw-text-act" onclick="copySyntax('${escHtml(syntaxId)}')">Copy Syntax &#8599;</button>` : ""}
          ${!day.is_past ? `<button type="button" class="sw-text-act" data-fill-swap="${escHtml(day.date)}">Use in Swap &#8644;</button>` : ""}
        </div>
      </div>
    </div>
  `;
}

export function renderCalendar(cal) {
  state.lastCalendarData = cal;
  state.calDaysByDate = {};
  const calWx = cal && (Array.isArray(cal.weather_forecast_7d) && cal.weather_forecast_7d.length ? cal.weather_forecast_7d : cal.weather_forecast_5d);
  if (calWx && Array.isArray(calWx)) renderWeatherForecastStrip(calWx);

  const sumEl = document.getElementById("calSummaryGrid");
  const boardEl = document.getElementById("calendarBoard");
  const waveEl = document.getElementById("calBlockWave");
  if (!sumEl || !boardEl) return;

  if (!cal || !Array.isArray(cal.weeks) || !cal.weeks.length) {
    sumEl.innerHTML = "";
    if (waveEl) waveEl.innerHTML = "";
    const mSum = document.getElementById("calMobileSummary");
    if (mSum) mSum.innerHTML = "";
    boardEl.innerHTML = `<div class="sw-pad empty-state"><strong>No calendar data available</strong>Sync activities or wellness data to build your training calendar.</div>`;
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
    <div><div class="lb-kpi-lbl">Projected (${s.projected_weeks ?? 0}W)</div><div class="mono" style="font-size:24px;font-weight:800;">${s.total_projected_km ?? 0} km</div></div>
    <div><div class="lb-kpi-lbl">Total Time</div><div class="mono" style="font-size:24px;font-weight:800;">${escHtml(s.total_projected_time_fmt || "0m")}</div></div>
    <div><div class="lb-kpi-lbl">Weekly Avg</div><div class="mono" style="font-size:18px;font-weight:700;">${s.avg_weekly_km ?? 0} km/wk</div></div>
    <div><div class="lb-kpi-lbl">Avg Duration</div><div class="mono" style="font-size:18px;font-weight:700;">${escHtml(s.avg_weekly_time_fmt || "0m")}/wk</div></div>
  `;

  const maxDayKm = Math.max(12, ...cal.weeks.flatMap(wk => (wk.days || []).map(d => Number(d.estimated_km || 0))));

  boardEl.innerHTML = cal.weeks.map(wk => {
    const wkLabel = wk.is_current_week ? "THIS WEEK" : (wk.is_past_week ? "LAST WEEK" : `W+${wk.week_index}`);
    const selDay = (wk.days || []).find(d => d.date === state.selectedCalDate);

    const headHtml = `
      <div class="lc-week-head${wk.is_current_week ? " is-current" : ""}">
        <div style="display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;">
          <strong style="color:${wk.is_current_week ? "var(--s-accent)" : (wk.is_past_week ? "var(--s-done)" : "var(--s-ink)")};">${wkLabel}</strong>
          <span>${escHtml(wk.start_date.slice(5))} &ndash; ${escHtml(wk.end_date.slice(5))}</span>
          <span style="color:var(--s-ink-soft);">${escHtml(String(wk.phase || "").toUpperCase())}</span>
        </div>
        <div style="display:flex;flex-wrap:wrap;align-items:baseline;gap:12px;color:var(--s-muted);">
          <strong style="color:var(--s-ink);">${escHtml(weekKm(wk))} KM${wk.is_current_week && wk.completed_km > 0 ? ` (${wk.completed_km}K DONE)` : ""}</strong>
          <span>${escHtml(wk.estimated_time_fmt)}</span>
          <span>${wk.run_days_count} RUN${wk.run_days_count === 1 ? "" : "S"}</span>
          <span>~${wk.estimated_total_tss} TSS</span>
          ${wk.target_vert_m ? `<span>+${wk.target_vert_m}M</span>` : ""}
        </div>
      </div>
    `;

    const dayCells = (wk.days || []).map(d => {
      const wtUp = String(d.workout_type || "").toUpperCase();
      const cls = ["cal-day-card", "sw-day-cell"];
      if (d.is_today) cls.push("today");
      if (d.is_past) cls.push("past");
      if (wtUp === "COMPLETED_RUN") cls.push("done");
      else if (wtUp === "REST") cls.push("rest");
      else if (wtUp === "RACE_EXECUTION" || (d.races && d.races.length)) cls.push("race");
      else if (wtUp === "LONG_RUN" || wtUp === "RACE_PACE_LONG" || wtUp === "B2B_FATIGUE_RUN" || wtUp === "MEDIUM_LONG_RUN") cls.push("type-long");
      else if (wtUp === "THRESHOLD" || wtUp === "VO2MAX" || wtUp === "TEMPO_Z3" || wtUp === "ASSESSMENT_6M_MAS" || wtUp === "ASSESSMENT_3K_CS") cls.push("type-quality");
      else if (wtUp === "HILL_REPS" || wtUp === "SUSTAINED_CLIMB" || wtUp === "DOWNHILL_CONDITIONING") cls.push("type-hills");
      else cls.push("type-easy");
      if (state.selectedCalDate === d.date) cls.push("selected");

      const kmVal = Number(d.estimated_km || 0);
      const barPct = kmVal > 0 ? Math.min(100, Math.max(8, Math.round((kmVal / maxDayKm) * 100))) : 0;
      const tag = wtUp === "COMPLETED_RUN" ? "DONE" : dayLabel(d);
      const tCls = wtUp === "COMPLETED_RUN" ? "type-text-done" : (wtUp === "REST" ? "type-text-rest" : ((cls.includes("type-quality")) ? "type-text-quality" : (cls.includes("type-long") || cls.includes("type-hills") ? "type-text-long" : (cls.includes("race") ? "type-text-race" : "type-text-easy"))));
      const metricLine = !d.is_exact ? "RANGE" : (wtUp === "REST" ? "0K" : `${d.estimated_km}K &middot; ${escHtml(d.duration_fmt)}`);
      return `
        <div class="${cls.join(" ")}" data-cal-date="${escHtml(d.date)}">
          <div>
            <div class="cal-day-top">
              <span style="color:var(--s-muted);">${escHtml(String(d.weekday || "").toUpperCase().slice(0, 3))} ${escHtml(d.date.slice(5))}</span>
              <span class="${tCls}" style="font-weight:700;">${d.is_today ? "TODAY" : escHtml(tag)}</span>
            </div>
            <div class="cal-day-title" style="margin-top:5px;">${escHtml(plainTitle(d))}${d.is_date_override ? ` <span style="color:var(--s-accent);font-size:10px;">SWP</span>` : ""}</div>
            ${d.races && d.races.length ? `<div class="mono" style="font-size:10px;color:var(--s-accent);margin-top:2px;">${escHtml(d.races[0].priority)}-RACE</div>` : ""}
          </div>
          <div>
            <div class="cal-day-metrics">${metricLine}</div>
            ${d.is_exact ? `<div class="cal-day-kmbar"><div style="width:${barPct}%;"></div></div>` : ""}
          </div>
        </div>
      `;
    }).join("");

    return `<section class="lc-week-sheet" id="calWeek-${escHtml(wk.start_date)}">${headHtml}<div class="lc-7col">${dayCells}</div>${selDay ? inRowDrawerHtml(selDay) : ""}</section>`;
  }).join("");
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
  state.selectedCalDate = state.selectedCalDate === dateIso ? null : dateIso;
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);
  if (isCalendarMobile()) {
    const btn = document.querySelector(`#calendarBoard [data-cal-date="${CSS.escape(dateIso)}"]`);
    if (btn) btn.focus({ preventScroll: true });
  }
}

export function closeCalendarDayDetail() {
  state.selectedCalDate = null;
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
