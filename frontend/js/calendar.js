import { state, DOW_LABELS, escHtml, showToast, withBusyButton, updateActivePreset, isTreadmillEnabled } from "./state.js";
import { apiFetch } from "./api.js";
import { renderWorkoutStepBar, renderRepDebriefBox } from "./today.js";

export function setCalendarWeeks(w) {
  state.calendarWeeksCount = w;
  updateActivePreset("data-calweeks", w);
  refreshCalendar();
}

export function calBadgeClass(wt) {
  if (wt === "RACE_EXECUTION") return "purple";
  if (wt === "REST") return "green";
  if (wt === "COMPLETED_RUN" || wt === "CROSS_TRAIN") return "green";
  if (wt === "EASY_AEROBIC" || wt === "EASY_STRIDES") return "blue";
  if (wt === "VO2MAX" || wt === "THRESHOLD") return "red";
  return "amber";
}

export function calShortType(wt) {
  const map = {
    COMPLETED_RUN: "DONE",
    CROSS_TRAIN: "X-TRAIN",
    EASY_AEROBIC: "EASY",
    EASY_STRIDES: "STRIDES",
    TEMPO_Z3: "TEMPO",
    HILL_REPS: "HILLS",
    SUSTAINED_CLIMB: "CLIMBS",
    DOWNHILL_CONDITIONING: "DESCENTS",
    B2B_FATIGUE_RUN: "B2B",
    THRESHOLD: "THR",
    VO2MAX: "VO2",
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
    el.style.display = "none";
    return;
  }
  el.style.display = "block";
  el.innerHTML = `
    <div class="weather-strip-5d" aria-label="5-day run-hour weather forecast">
      ${days.map(d => {
        const lvl = String(d.level || "COOL").toUpperCase();
        const cls = (lvl === "HOT" || lvl === "EXTREME") ? "hot" : (lvl === "WARM" ? "warm" : "");
        const bCls = (lvl === "HOT" || lvl === "EXTREME") ? "red" : (lvl === "WARM" ? "amber" : "green");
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

export function renderCalendar(cal) {
  state.lastCalendarData = cal;
  state.calDaysByDate = {};
  if (cal && Array.isArray(cal.weather_forecast_5d)) {
    renderWeatherForecastStrip(cal.weather_forecast_5d);
  }
  const sumEl = document.getElementById("calSummaryGrid");
  const boardEl = document.getElementById("calendarBoard");
  if (!sumEl || !boardEl) return;

  if (!cal || !Array.isArray(cal.weeks) || !cal.weeks.length) {
    sumEl.innerHTML = "";
    boardEl.innerHTML = `<div class="empty-state"><strong>No calendar data available</strong>Sync activities or wellness data to build your training calendar.</div>`;
    return;
  }

  const s = cal.summary || {};
  sumEl.innerHTML = `
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Projected Mileage (${s.projected_weeks ?? 0}W)</div><div class="kpi-val">${s.total_projected_km ?? 0} km</div><div class="kpi-sub">${escHtml(cal.start_date)} &rarr; ${escHtml(cal.end_date)}</div></div>
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Projected Time (${s.projected_weeks ?? 0}W)</div><div class="kpi-val">${escHtml(s.total_projected_time_fmt || "0m")}</div><div class="kpi-sub">${s.total_projected_min ?? 0} total minutes</div></div>
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Avg Weekly Mileage</div><div class="kpi-val">${s.avg_weekly_km ?? 0} km/wk</div><div class="kpi-sub">Current + upcoming weeks</div></div>
    <div class="card" style="margin-bottom:0;"><div class="kpi-label">Avg Weekly Time</div><div class="kpi-val">${escHtml(s.avg_weekly_time_fmt || "0m")}/wk</div><div class="kpi-sub">Estimated running duration</div></div>
  `;

  const headerHtml = `
    <div class="cal-header-row">
      <div class="cal-header-cell">Weekly Totals</div>
      ${DOW_LABELS.map(d => `<div class="cal-header-cell">${d}</div>`).join("")}
    </div>
  `;

  const rowsHtml = cal.weeks.map(wk => {
    const wkCls = wk.is_current_week ? "current-week" : (wk.is_past_week ? "past-week" : "");
    const wkTag = wk.is_current_week
      ? `<span class="badge blue">THIS WEEK</span>`
      : (wk.is_past_week ? `<span class="badge green">LAST WEEK</span>` : `<span class="badge purple">W+${wk.week_index}</span>`);
    const targetLine = wk.target_km ? `Target: ${wk.target_km} km` : "Logged totals";
    const vertLine = wk.target_vert_m ? ` &bull; +${wk.target_vert_m}m` : "";
    const doneLine = (wk.is_current_week && wk.completed_km > 0)
      ? `<div class="kpi-sub" style="color:var(--green);font-weight:600;">Done: ${wk.completed_km} km</div>`
      : "";

    const summaryCard = `
      <div class="cal-week-summary ${wkCls}">
        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;flex-wrap:wrap;margin-bottom:4px;">
            <strong style="font-size:0.8rem;">${escHtml(wk.start_date.slice(5))} &ndash; ${escHtml(wk.end_date.slice(5))}</strong>
            ${wkTag}
          </div>
          <div style="font-size:0.74rem;color:var(--text-soft);font-weight:700;margin-bottom:6px;">${escHtml(wk.phase)}</div>
          <div class="cal-wk-metrics">
            <div class="cal-wk-stat"><div class="val">${wk.estimated_total_km} km</div><div class="lbl">${wk.is_past_week ? "Actual" : "Est."} Dist</div></div>
            <div class="cal-wk-stat"><div class="val">${escHtml(wk.estimated_time_fmt)}</div><div class="lbl">${wk.is_past_week ? "Actual" : "Est."} Time</div></div>
          </div>
        </div>
        <div>
          <div class="kpi-sub">${targetLine}${vertLine}</div>
          <div class="kpi-sub">${wk.run_days_count} run${wk.run_days_count === 1 ? "" : "s"} &bull; ~${wk.estimated_total_tss} TSS</div>
          ${doneLine}
        </div>
      </div>
    `;

    const dayCards = (wk.days || []).map(d => {
      state.calDaysByDate[d.date] = d;
      const clsParts = ["cal-day-card"];
      if (d.is_today) clsParts.push("today");
      if (d.is_past) clsParts.push("past");
      const wtUp = String(d.workout_type || "").toUpperCase();
      if (wtUp === "REST") clsParts.push("rest");
      else if (wtUp === "RACE_EXECUTION" || (d.races && d.races.length)) clsParts.push("race");
      else if (wtUp === "LONG_RUN" || wtUp === "RACE_PACE_LONG" || wtUp === "B2B_FATIGUE_RUN") clsParts.push("type-long");
      else if (wtUp === "THRESHOLD" || wtUp === "VO2MAX" || wtUp === "TEMPO_Z3") clsParts.push("type-quality");
      else if (wtUp === "HILL_REPS" || wtUp === "SUSTAINED_CLIMB" || wtUp === "DOWNHILL_CONDITIONING") clsParts.push("type-hills");
      else clsParts.push("type-easy");
      if (state.selectedCalDate === d.date) clsParts.push("selected");

      const bCls = calBadgeClass(d.workout_type);
      const shortLbl = calShortType(d.workout_type);
      const metricsHtml = d.workout_type === "REST"
        ? `<div class="cal-day-metrics"><span class="time-chip">Rest &bull; 0 km</span></div>`
        : `<div class="cal-day-metrics"><span>${d.estimated_km} km</span><span class="time-chip">&bull; ${escHtml(d.duration_fmt)}</span></div>`;
      const raceChip = (d.races && d.races.length)
        ? `<div style="margin-top:2px;"><span class="badge purple">${escHtml(d.races[0].priority)}-Race: ${escHtml(d.races[0].name)}</span></div>`
        : "";
      const swapChip = d.is_date_override
        ? `<span class="badge amber" style="font-size:0.62rem;padding:1px 5px;">SWAPPED</span>`
        : "";
      const doneTag = d.workout_type === "COMPLETED_RUN" ? "DONE" : shortLbl;

      return `
        <div class="${clsParts.join(" ")}" data-cal-date="${escHtml(d.date)}">
          <div>
            <div class="cal-day-top">
              <strong><span class="cal-dow-mobile">${escHtml(d.weekday)}</span>${escHtml(d.date.slice(5))}</strong>
              <span class="badge ${bCls}">${d.is_today ? "TODAY • " : ""}${escHtml(doneTag)}</span>
            </div>
            <div class="cal-day-title" style="margin-top:5px;">${escHtml(d.title)} ${swapChip}</div>
            ${raceChip}
          </div>
          <div>
            ${metricsHtml}
            <div class="cal-day-sub" style="margin-top:3px;">${escHtml(d.summary)}</div>
          </div>
        </div>
      `;
    }).join("");

    return `<div class="cal-week-row">${summaryCard}${dayCards}</div>`;
  }).join("");

  boardEl.innerHTML = headerHtml + rowsHtml;
}

export function inspectCalendarDay(dateIso) {
  const day = state.calDaysByDate[dateIso];
  const el = document.getElementById("calDayDetail");
  if (!day || !el) return;
  state.selectedCalDate = dateIso;
  if (state.lastCalendarData) renderCalendar(state.lastCalendarData);

  const bCls = calBadgeClass(day.workout_type);
  const stepBarHtml = (!day.is_past && day.workout_type !== "REST" && Array.isArray(day.steps) && day.steps.length)
    ? renderWorkoutStepBar(day.steps)
    : "";
  const syntaxHtml = day.intervals_icu_syntax
    ? `<div style="display:flex;justify-content:space-between;align-items:center;margin-top:8px;">
         <span class="kpi-label">Intervals.icu Structured Workout Syntax</span>
         <button type="button" class="secondary sm" onclick="copySyntax('calIcuSyntaxBox')">Copy Syntax</button>
       </div>
       <pre id="calIcuSyntaxBox" class="mono">${escHtml(day.intervals_icu_syntax)}</pre>`
    : "";
  const swapActionBtn = !day.is_past
    ? `<button type="button" class="secondary sm" data-fill-swap="${escHtml(day.date)}">Use in Swap</button>`
    : "";

  el.style.display = "block";
  el.innerHTML = `
    <h3>
      <span>${escHtml(day.weekday)} ${escHtml(day.date)} &mdash; ${escHtml(day.title)}</span>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
        <span class="badge ${bCls}">${escHtml(day.workout_type)}</span>
        <span class="badge blue">${day.estimated_km} km &bull; ${escHtml(day.duration_fmt)} &bull; ~${day.estimated_tss} TSS</span>
        ${swapActionBtn}
        <button type="button" class="secondary sm" onclick="closeCalendarDayDetail()">Close</button>
      </div>
    </h3>
    <p style="margin:0 0 6px;">${escHtml(day.summary)}</p>
    ${stepBarHtml}
    <div class="kpi-sub">${escHtml(day.note || "")}${day.logged_today_km ? ` &bull; Logged today: ${day.logged_today_km} km (${day.logged_today_min}m)` : ""}</div>
    ${day.rep_debrief ? renderRepDebriefBox(day.rep_debrief, day.date || "", null, { compact: true }) : ""}
    ${syntaxHtml}
  `;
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
  const showPastEl = document.getElementById("calShowPast");
  const pastWeeks = (showPastEl && showPastEl.checked) ? 1 : 0;
  try {
    const data = await apiFetch(`/api/calendar?weeks=${state.calendarWeeksCount}&past_weeks=${pastWeeks}&planned_type=${planned}&modality=${modality}&indoor_treadmill=${tm}`);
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
