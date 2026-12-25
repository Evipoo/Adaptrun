import { state, DOW_LABELS, ROLE_OPTIONS, escHtml, showToast, withBusyButton } from "./state.js";
import { fillRaceNeedFields, raceNeedFields } from "./daily_plan.js";
import { apiFetch } from "./api.js";
import { renderSwapStatus } from "./calendar.js";
import { infoTip } from "./glossary.js";

export function renderWeeklyConfig(wCfg) {
  if (!wCfg) return;
  const raw = wCfg.day_constraints || {};
  state.currentDayConstraints = {};
  state.currentDateOverrides = wCfg.date_overrides || {};
  renderSwapStatus(state.currentDateOverrides);
  const grid = document.getElementById("weeklyScheduleGrid");
  if (!grid) return;
  grid.innerHTML = DOW_LABELS.map((lbl, idx) => {
    const k = String(idx);
    const entry = raw[k] || { role: "AUTO", max_duration_min: idx < 5 ? 75 : 150 };
    state.currentDayConstraints[k] = { role: entry.role || "AUTO", max_duration_min: entry.max_duration_min ?? 75 };
    const optsHtml = ROLE_OPTIONS.map(([val, text]) =>
      `<option value="${val}" ${val === state.currentDayConstraints[k].role ? "selected" : ""}>${text}</option>`
    ).join("");
    const isUnavail = state.currentDayConstraints[k].role === "UNAVAILABLE";
    return `
      <div class="sw-dow-row">
        <strong class="mono" style="font-size:12px;">${lbl.toUpperCase()}</strong>
        <select data-dow="${idx}" onchange="onDowRoleChange(${idx}, this.value)">${optsHtml}</select>
        <input type="number" id="dowMaxMin_${idx}" min="0" max="240" step="5" value="${isUnavail ? 0 : state.currentDayConstraints[k].max_duration_min}" ${isUnavail ? "disabled" : ""} aria-label="${lbl} max minutes" onchange="onDowMaxChange(${idx}, this.value)" />
      </div>
    `;
  }).join("");
}

export function onDowRoleChange(dowIdx, roleVal) {
  const k = String(dowIdx);
  if (!state.currentDayConstraints[k]) state.currentDayConstraints[k] = { role: "AUTO", max_duration_min: 75 };
  state.currentDayConstraints[k].role = roleVal;
  const inp = document.getElementById(`dowMaxMin_${dowIdx}`);
  if (roleVal === "UNAVAILABLE") {
    state.currentDayConstraints[k].max_duration_min = 0;
    if (inp) { inp.value = 0; inp.disabled = true; }
  } else {
    if (state.currentDayConstraints[k].max_duration_min <= 0) {
      state.currentDayConstraints[k].max_duration_min = roleVal === "PIN_LONG_RUN" ? 150 : 75;
    }
    if (inp) { inp.value = state.currentDayConstraints[k].max_duration_min; inp.disabled = false; }
  }
}

export function onDowMaxChange(dowIdx, minVal) {
  const k = String(dowIdx);
  if (!state.currentDayConstraints[k]) state.currentDayConstraints[k] = { role: "AUTO", max_duration_min: 75 };
  state.currentDayConstraints[k].max_duration_min = Math.max(0, Math.min(240, parseInt(minVal, 10) || 0));
}

export async function saveWeeklySchedule() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("weeklyScheduleStatus");
    try {
      await apiFetch("/api/schedule/weekly", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day_constraints: state.currentDayConstraints }),
      });
      if (statusEl) statusEl.innerText = "Saved flexible day constraints & per-day time caps to SQLite.";
      showToast("Day constraints saved & 14-day schedule recalculated.");
      await state.onRefreshDashboard();
      state.onRefreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Error: ${err.message}`;
      showToast(`Constraint save failed: ${err.message}`, true);
    }
  });
}

export function renderSchedule(list) {
  const grid = document.getElementById("scheduleGrid");
  if (!grid) return;
  if (!list || !list.length) {
    grid.innerHTML = `<div class="empty-state"><strong>No 7-day preview available</strong>Sync workout history or add wellness records to generate your adaptive plan.</div>`;
    return;
  }
  const preview7 = list.slice(0, 7);
  grid.innerHTML = preview7.map(d => {
    const cls = d.day_offset === 0 ? "today" : "";
    const bCls = d.workout_type === "RACE_EXECUTION" ? "purple" : ((d.workout_type === "REST" || d.workout_type === "COMPLETED_RUN") ? "green" : ((d.workout_type.startsWith("EASY") || d.workout_type === "MEDIUM_LONG_RUN") ? "blue" : "amber"));
    return `
      <div class="day-card ${cls}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;flex-wrap:wrap;margin-bottom:6px;">
          <strong>${d.weekday} ${d.date.slice(5)}</strong>
          <span class="badge ${bCls}">${d.workout_type}</span>
          ${d.day_role && d.day_role !== "AUTO" ? `<span class="badge purple">${d.day_role.replace("PIN_", "")}</span>` : ""}
          ${d.is_date_override ? `<span class="badge amber">SWAPPED</span>` : ""}
        </div>
        <div style="font-weight:700;font-size:0.9rem;margin-bottom:4px;">${escHtml(d.title)}</div>
        <div class="kpi-sub" style="margin-bottom:6px;">${escHtml(d.summary)}</div>
        <div style="font-size:0.74rem;color:var(--text-soft);">${escHtml(d.note)}</div>
      </div>
    `;
  }).join("");
}

export function renderSeasonSvg(periodization, selectedIdx = 0) {
  const el = document.getElementById("planSeasonSvg");
  if (!el) return;
  const weeks = (periodization && Array.isArray(periodization.weeks)) ? periodization.weeks : [];
  if (!weeks.length) {
    el.innerHTML = `<div class="empty-state"><strong>No season projection yet</strong>Add a race goal in 03 Race Goals to build your season curve.</div>`;
    return;
  }
  const selIdx = Math.max(0, Math.min(selectedIdx, weeks.length - 1));
  const w = 760, h = 186;
  const padL = 36, padR = 18, phaseY = 2, phaseH = 20, topY = 38, baseY = 152;
  const plotW = w - padL - padR;
  const plotH = baseY - topY;
  const vals = weeks.flatMap(wk => [Number(wk.low_km ?? wk.target_km ?? 0), Number(wk.target_km ?? 0)]);
  const minV = Math.max(0, Math.floor((Math.min(...vals) - 8) / 10) * 10);
  const maxV = Math.ceil((Math.max(20, ...vals) + 10) / 10) * 10;
  const span = Math.max(10, maxV - minV);
  const yFor = v => baseY - ((v - minV) / span) * plotH;
  const xFor = i => weeks.length === 1 ? padL + plotW / 2 : padL + (i * plotW) / (weeks.length - 1);

  const phaseRuns = [];
  weeks.forEach((wk, i) => {
    const ph = String(wk.phase || "BUILD").toUpperCase();
    const prev = phaseRuns[phaseRuns.length - 1];
    if (prev && prev.phase === ph) prev.end = i;
    else phaseRuns.push({ phase: ph, start: i, end: i });
  });
  let lastPhaseLblEnd = -999;
  const phaseStrip = phaseRuns.map((pr, idx) => {
    const x1 = xFor(pr.start), x2 = xFor(pr.end);
    const segW = Math.max(4, x2 - x1);
    const midX = (x1 + x2) / 2;
    const isRace = pr.phase.includes("RACE") && !pr.phase.includes("POST");
    const isPeak = pr.phase.includes("PEAK");
    const shortPh = pr.phase
      .replace("GENERAL PREP", "BASE")
      .replace("POST-RACE RECOVERY", "REC")
      .replace("POST-RACE", "REC")
      .replace("RECOVERY", "REC")
      .replace("SPECIFIC", "SPEC")
      .replace("TAPER", "TPR")
      .slice(0, 7);
    const lblHalfW = shortPh.length * 3.2 + 4;
    const canLabel = segW >= 26 && (midX - lblHalfW) > lastPhaseLblEnd;
    if (canLabel) lastPhaseLblEnd = midX + lblHalfW;
    return `${idx > 0 ? `<line x1="${x1.toFixed(1)}" y1="${phaseY}" x2="${x1.toFixed(1)}" y2="${baseY}" stroke="var(--s-line-soft)" stroke-width="1" />` : ""}`
      + `<rect x="${x1.toFixed(1)}" y="${phaseY}" width="${segW.toFixed(1)}" height="${phaseH}" fill="${isRace ? "var(--s-accent)" : isPeak ? "var(--s-long)" : "var(--s-line-soft)"}" fill-opacity="${isRace ? "0.28" : isPeak ? "0.20" : "0.55"}" />`
      + `${canLabel ? `<text x="${midX.toFixed(1)}" y="${phaseY + 14}" text-anchor="middle" font-size="10" font-family="var(--font-mono)" font-weight="${isRace || isPeak ? "700" : "400"}" fill="${isRace ? "var(--s-accent)" : "var(--s-muted)"}">${escHtml(shortPh)}</text>` : ""}`;
  }).join("");

  const step = span > 60 ? 20 : 10;
  const gStart = Math.ceil(minV / step) * step;
  const guides = [];
  for (let v = gStart; v <= maxV; v += step) {
    if (v === minV || v === maxV) continue;
    guides.push(`<line x1="${padL - 6}" y1="${yFor(v).toFixed(1)}" x2="${w - padR + 4}" y2="${yFor(v).toFixed(1)}" stroke="var(--s-line-soft)" stroke-width="1" />`
      + `<text x="0" y="${(yFor(v) + 4).toFixed(1)}" font-size="10" font-family="var(--font-mono)" fill="var(--s-muted)">${v}</text>`);
  }

  const pts = weeks.map((wk, i) => {
    const hi = Number(wk.target_km ?? 0);
    const lo = wk.low_km != null ? Number(wk.low_km) : hi;
    return { wk, i, x: xFor(i), lo, hi, mid: wk.low_km != null ? (lo + hi) / 2 : hi };
  });
  const bandTop = pts.map(p => `${p.x.toFixed(1)},${yFor(p.hi).toFixed(1)}`).join(" ");
  const bandBot = [...pts].reverse().map(p => `${p.x.toFixed(1)},${yFor(p.lo).toFixed(1)}`).join(" ");
  const lineSegs = pts.slice(0, -1).map((p, i) => {
    const n = pts[i + 1];
    const dashed = p.wk.low_km != null || n.wk.low_km != null;
    return `<line x1="${p.x.toFixed(1)}" y1="${yFor(p.mid).toFixed(1)}" x2="${n.x.toFixed(1)}" y2="${yFor(n.mid).toFixed(1)}" stroke="var(--s-ink)" stroke-width="1.8" stroke-opacity="${dashed ? "0.78" : "1"}"${dashed ? ' stroke-dasharray="4 3"' : ""} />`;
  }).join("");

  const every = Math.max(1, Math.round(weeks.length / 7));
  const hitHalf = Math.max(6, Math.min(18, (weeks.length > 1 ? plotW / (weeks.length - 1) : 24) / 2));
  const dots = pts.map(p => {
    const wk = p.wk;
    const cy = yFor(p.mid);
    const isSel = p.i === selIdx;
    const isNow = p.i === 0;
    const races = Array.isArray(wk.races) ? wk.races : [];
    const isRaceA = races.some(r => r.priority === "A");
    const isRaceBC = !isRaceA && races.length > 0;
    const stroke = isRaceA || isNow ? "var(--s-accent)" : (wk.plan_mode === "recovery" ? "var(--s-done)" : "var(--s-ink)");
    const fill = wk.low_km != null && !isRaceA && !isRaceBC ? "var(--s-bg)" : stroke;
    const r = isRaceA ? 5.5 : (isNow ? 4.8 : (isRaceBC ? 4.2 : 3.0));
    const showLbl = p.i === 0 || p.i === weeks.length - 1 || p.i % every === 0 || isRaceA;
    return `<g class="wk-hit" data-season-week="${p.i}" role="button" tabindex="0" aria-label="Week ${wk.week_num} ${escHtml(wk.phase)} ${p.hi} km">
      <rect x="${(p.x - hitHalf).toFixed(1)}" y="${topY - 6}" width="${(hitHalf * 2).toFixed(1)}" height="${baseY - topY + 6}" fill="transparent" />
      <circle cx="${p.x.toFixed(1)}" cy="${cy.toFixed(1)}" r="12" fill="transparent" />
      ${isSel ? `<line x1="${p.x.toFixed(1)}" y1="${topY - 6}" x2="${p.x.toFixed(1)}" y2="${baseY}" stroke="var(--s-accent)" stroke-width="1" stroke-dasharray="2 2" stroke-opacity="0.7" />` : ""}
      ${isSel ? `<circle cx="${p.x.toFixed(1)}" cy="${cy.toFixed(1)}" r="9" fill="none" stroke="var(--s-accent)" stroke-width="1.5" />` : ""}
      <circle cx="${p.x.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r}" fill="${fill}" stroke="${stroke}" stroke-width="1.8" />
      ${isRaceA ? `<text x="${p.x.toFixed(1)}" y="${Math.max(14, cy - 12).toFixed(1)}" text-anchor="middle" font-size="11" font-family="var(--font-mono)" font-weight="700" fill="var(--s-accent)">A&#9733;</text>` : ""}
      ${isRaceBC ? `<text x="${p.x.toFixed(1)}" y="${Math.max(14, cy - 10).toFixed(1)}" text-anchor="middle" font-size="10" font-family="var(--font-mono)" fill="var(--s-ink)">${escHtml(races[0].priority)}</text>` : ""}
    </g>${showLbl ? `<text x="${p.x.toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="10" font-family="var(--font-mono)" fill="${isSel || isNow ? "var(--s-ink)" : "var(--s-muted)"}">W${wk.week_num}</text>` : ""}`;
  }).join("");

  el.innerHTML = `<svg class="sw-season-svg" viewBox="0 0 ${w} ${h}" aria-label="Season weekly volume line and dot chart">
    ${phaseStrip}
    ${guides.join("")}
    <polygon points="${bandTop} ${bandBot}" fill="var(--s-band)" />
    <line x1="${padL - 6}" y1="${baseY}" x2="${w - padR + 4}" y2="${baseY}" stroke="var(--s-line-strong)" stroke-width="1" />
    ${lineSegs}
    ${dots}
  </svg>`;
}

export function inspectWeek(idx) {
  if (!state.lastPeriodization || !state.lastPeriodization.weeks.length) return;
  const w = state.lastPeriodization.weeks[idx];
  if (!w) return;
  state.selectedSeasonWeekIdx = idx;
  renderSeasonSvg(state.lastPeriodization, idx);
  const range = w.low_km != null && w.low_km !== w.target_km ? `${w.low_km}–${w.target_km}` : w.target_km;
  const readoutEl = document.getElementById("planWeekReadout");
  if (readoutEl) {
    const p = state.lastPeriodization;
    const cap = p.max_weekly_run_hours && p.weekly_time_budget_km != null ? ` &middot; CAP ${p.max_weekly_run_hours}H (${p.weekly_time_budget_km} KM)` : "";
    const rTag = w.races && w.races.length ? ` &middot; <strong style="color:var(--s-accent);">${escHtml(w.races[0].priority)}-RACE: ${escHtml(w.races[0].name)}</strong>` : "";
    readoutEl.innerHTML = `<div><strong>WK ${w.week_num} (${escHtml(w.start_date)})</strong> &middot; <span style="font-weight:700;color:var(--s-ink-soft);">${escHtml(String(w.phase || "").toUpperCase())}</span> &middot; <strong>${range} KM</strong>${w.target_vert_m ? ` &middot; +${w.target_vert_m}M` : ""} &middot; ~${w.target_tss} rTSS${cap}${rTag}</div><div style="color:var(--s-muted);">${escHtml(w.key_sessions || w.focus || "")}</div>`;
  }
}

export function renderRacePredictions(preds) {
  const tbl = document.getElementById("racePredictionsTable");
  if (!tbl) return;
  if (!preds || !preds.length) {
    tbl.innerHTML = `<tr><td><div class="empty-state"><strong>No race predictions available</strong></div></td></tr>`;
    return;
  }
  tbl.innerHTML = `
    <tr><th>Distance</th><th>Projected Time</th><th>Projected Pace</th><th>Durability Adj</th><th>Pace (sec/km)</th></tr>
    ${preds.map(p => {
      const da = Number(p.durability_adj_exp || 0);
      const daBadge = da === 0 ? '<span class="kpi-sub">Baseline</span>' : `<span class="badge ${da < 0 ? "green" : "amber"}">${da > 0 ? "+" : ""}${da.toFixed(3)} exp</span>`;
      return `<tr><td><strong>${escHtml(p.event)}</strong></td><td><span class="badge blue mono">${escHtml(p.predicted_time)}</span></td><td class="mono">${escHtml(p.predicted_pace)}</td><td>${daBadge}</td><td class="kpi-sub mono">${p.pace_sec_km}s</td></tr>`;
    }).join("")}
  `;
}

export function renderRaceDayProjection(proj) {
  const fitEl = document.getElementById("raceDayFitnessContent");
  const fitBadge = document.getElementById("raceDayFitnessBadge");
  const timesTbl = document.getElementById("raceDayTimesTable");
  const timesMeta = document.getElementById("raceDayTimesMeta");
  const timesBadge = document.getElementById("raceDayTimesBadge");
  const heroEl = document.getElementById("planRaceHero");
  if (heroEl) {
    if (!proj) {
      heroEl.innerHTML = `<div><div class="kpi-label">Next A-Race Target</div><div class="kpi-sub" style="margin-top:8px;">Add an A-Race in Race Goals to project finish time, CTL build, and taper form.</div></div>`;
    } else {
      const hs85 = proj.realistic_85 || {};
      const hs100 = proj.ceiling_100 || {};
      const marRow = (proj.comparison_rows || []).find(r => /marathon|ultra|race/i.test(r.event)) || (proj.comparison_rows || [])[0];
      const ceilTime = marRow ? marRow.ceiling_100_time : `${proj.weeks_to_race}w`;
      const realTime = marRow ? marRow.realistic_85_time : "—";
      const tsbTone = hs100.taper_status === "OPTIMAL_FRESH" ? "var(--green)" : (hs100.taper_status === "FATIGUED" ? "var(--accent)" : "var(--amber)");
      heroEl.innerHTML = `
        <div>
          <div class="kpi-label">Next A-Race &middot; D-${escHtml(proj.days_to_race)}</div>
          <div style="font-size:22px;font-weight:800;text-transform:uppercase;letter-spacing:-0.015em;margin-top:6px;">${escHtml(proj.race_name)}</div>
          <div class="mono" style="font-size:12px;color:var(--muted);margin-top:2px;">${escHtml(proj.race_date)} &middot; ${escHtml(proj.weeks_to_race)}w out</div>
          <div class="plan-race-hero-time">${escHtml(ceilTime)}</div>
          <div class="mono" style="font-size:12px;color:var(--text-soft);">100% CEILING &middot; 85% ${escHtml(realTime)}</div>
        </div>
        <div class="mono" style="border-top:1px solid var(--border);padding-top:12px;display:flex;flex-direction:column;gap:5px;font-size:12px;">
          <div style="display:flex;justify-content:space-between;"><span style="color:var(--muted);">CTL BUILD</span><strong>${escHtml(proj.current_ctl)} &rarr; ${escHtml(hs100.peak_ctl)} &rarr; ${escHtml(hs100.race_day_ctl)}</strong></div>
          <div style="display:flex;justify-content:space-between;"><span style="color:var(--muted);">TAPER FORM</span><strong style="color:${tsbTone};">${hs100.race_day_tsb >= 0 ? "+" : ""}${escHtml(hs100.race_day_tsb)} TSB</strong></div>
          <div style="display:flex;justify-content:space-between;"><span style="color:var(--muted);">PEAK 4WK</span><strong>${escHtml(hs85.peak_4wk_km)}/${escHtml(hs100.peak_4wk_km)} KM/WK</strong></div>
        </div>
      `;
    }
  }
  if (!fitEl || !timesTbl) return;
  if (!proj) {
    if (fitBadge) { fitBadge.className = "badge blue"; fitBadge.innerText = "No Upcoming A-Race"; }
    fitEl.className = "empty-state";
    fitEl.innerHTML = "<strong>No upcoming A-Race</strong>Add an A-race below to simulate race-day CTL, ATL, and Taper Form (TSB).";
    timesTbl.innerHTML = `<tr><td><div class="empty-state"><strong>No A-race projection yet</strong>Add an upcoming A-race to project race-day times at 85% and 100% compliance.</div></td></tr>`;
    return;
  }
  const s85 = proj.realistic_85 || {};
  const s100 = proj.ceiling_100 || {};
  const tsbLabel = (st) => st === "OPTIMAL_FRESH" ? "Optimal Taper (+10 to +25)" : (st === "VERY_FRESH" ? "Very Fresh (>+25)" : (st === "MILDLY_FRESH" ? "Mildly Fresh (0 to +9)" : "Fatigued (<0)"));
  const tsbCls = (st) => st === "OPTIMAL_FRESH" ? "green" : (st === "FATIGUED" ? "red" : "amber");
  if (fitBadge) {
    fitBadge.className = `badge ${tsbCls(s100.taper_status)}`;
    fitBadge.innerText = `${proj.race_name} • ${proj.weeks_to_race}w out`;
  }
  const xtNote = proj.carried_daily_cross_train_tss > 0 ? ` • Includes ${proj.carried_daily_cross_train_tss} TSS/d avg cross-training` : "";
  const hasBussoProj = s85.busso_performance_index != null || s100.busso_performance_index != null;
  const fmtSignedPct = (v) => `${Number(v || 0) >= 0 ? "+" : ""}${Number(v || 0).toFixed(1)}%`;
  const bussoStripHtml = hasBussoProj ? `
    <div class="sw-busso-strip">
      <div class="busso-proj-item">
        <div class="kpi-label">Busso Readiness (85%) ${infoTip("busso_model")}</div>
        <div class="mono"><strong>${fmtSignedPct(s85.busso_readiness_delta_pct)}</strong> <span class="kpi-sub">(p<sub>T</sub> ${Number(s85.busso_performance_index || 0).toFixed(1)}, k₂ ${Number(s85.busso_fatigue_gain_k2 || 1).toFixed(2)}×)</span></div>
      </div>
      <div class="busso-proj-item">
        <div class="kpi-label">Busso Readiness (100%)</div>
        <div class="mono"><strong>${fmtSignedPct(s100.busso_readiness_delta_pct)}</strong> <span class="kpi-sub">(p<sub>T</sub> ${Number(s100.busso_performance_index || 0).toFixed(1)}, k₂ ${Number(s100.busso_fatigue_gain_k2 || 1).toFixed(2)}×)</span></div>
      </div>
      <div class="busso-proj-item">
        <div class="kpi-label">Emig–Peltonen E<sub>l</sub> ${infoTip("emig_endurance")}</div>
        <div class="mono"><strong>${s85.emig_endurance_el != null ? Number(s85.emig_endurance_el).toFixed(3) : "-"}</strong> / <strong>${s100.emig_endurance_el != null ? Number(s100.emig_endurance_el).toFixed(3) : "-"}</strong> <span class="kpi-sub">(85%/100%)</span></div>
      </div>
    </div>
  ` : "";
  fitEl.className = "";
  fitEl.innerHTML = `
    <div class="kpi-sub" style="margin-bottom:10px;">Forward Coggan PMC EWMA simulation to <strong>${escHtml(proj.race_date)}</strong> (${proj.days_to_race}d)${xtNote}. Pre-taper Peak CTL &amp; Peak 4-week volume drive race-day time projections.</div>
    <div class="sw-grid-3" style="margin-bottom:0;gap:14px;">
      <div><div class="kpi-label">Current CTL ${infoTip("ctl")} / Form ${infoTip("tsb")}</div><div class="mono" style="font-size:20px;font-weight:800;margin:4px 0 2px;">${proj.current_ctl} / ${proj.current_tsb >= 0 ? "+" : ""}${proj.current_tsb}</div><div class="kpi-sub">Today's baseline fitness &amp; TSB</div></div>
      <div><div class="kpi-label">85% Realistic Peak &rarr; Race CTL</div><div class="mono" style="font-size:20px;font-weight:800;margin:4px 0 2px;">${s85.peak_ctl} &rarr; ${s85.race_day_ctl}</div><div class="kpi-sub">Build ${s85.ctl_build_delta >= 0 ? "+" : ""}${s85.ctl_build_delta} CTL &bull; Race TSB ${s85.race_day_tsb >= 0 ? "+" : ""}${s85.race_day_tsb}</div></div>
      <div><div class="kpi-label">100% Ceiling Peak &rarr; Race CTL</div><div class="mono" style="font-size:20px;font-weight:800;margin:4px 0 2px;">${s100.peak_ctl} &rarr; ${s100.race_day_ctl}</div><div class="kpi-sub">Build ${s100.ctl_build_delta >= 0 ? "+" : ""}${s100.ctl_build_delta} CTL &bull; Race ATL ${infoTip("atl")} ${s100.race_day_atl}</div></div>
      <div><div class="kpi-label">Race-Day Taper Form (100%) ${infoTip("tsb")}</div><div class="mono" style="font-size:20px;font-weight:800;margin:4px 0 2px;">${s100.race_day_tsb >= 0 ? "+" : ""}${s100.race_day_tsb} TSB</div><div class="kpi-sub"><span class="badge ${tsbCls(s100.taper_status)}">${tsbLabel(s100.taper_status)}</span></div></div>
    </div>
    ${bussoStripHtml}
  `;

  const csPaceFmt = proj.current_cs_pace_fmt || s85.projected_cs_pace_fmt || s100.projected_cs_pace_fmt || "-";
  if (timesBadge) {
    timesBadge.innerText = `Peak CTL ${s85.peak_ctl}/${s100.peak_ctl} • ${s85.peak_4wk_km}/${s100.peak_4wk_km} km/wk`;
  }
  if (timesMeta) {
    timesMeta.innerHTML = `CS anchored${infoTip("cs")} <span class="mono">${escHtml(csPaceFmt)}</span> (0% speculative gain) &bull; <strong>85% Realistic:</strong> Peak CTL ${s85.peak_ctl}, ${s85.peak_4wk_km} km/wk &bull; <strong>100% Ceiling:</strong> Peak CTL ${s100.peak_ctl}, ${s100.peak_4wk_km} km/wk`;
  }
  const rows = proj.comparison_rows || [];
  timesTbl.innerHTML = `
    <tr><th>Distance</th><th>85% Realistic</th><th>100% Ceiling</th><th>Pace (100%)</th></tr>
    ${rows.map(r => {
      const d85 = r.realistic_85_delta_sec < 0 ? `<span class="badge green">${escHtml(r.realistic_85_delta_fmt)}</span>` : `<span class="kpi-sub">${escHtml(r.realistic_85_delta_fmt)}</span>`;
      const d100 = r.ceiling_100_delta_sec < 0 ? `<span class="badge green">${escHtml(r.ceiling_100_delta_fmt)}</span>` : `<span class="kpi-sub">${escHtml(r.ceiling_100_delta_fmt)}</span>`;
      return `<tr><td><strong>${escHtml(r.event)}</strong></td><td><strong class="mono">${escHtml(r.realistic_85_time)}</strong> ${d85}</td><td><span class="badge blue mono">${escHtml(r.ceiling_100_time)}</span> ${d100}</td><td class="kpi-sub mono">${escHtml(r.ceiling_100_pace)}</td></tr>`;
    }).join("")}
  `;
}

export function renderRacePacingPlan(plan, splitBand = null) {
  const contentEl = document.getElementById("racePacingContent");
  const badgeEl = document.getElementById("racePacingBadge");
  if (!contentEl) return;
  if (!plan) {
    state.lastSplitBand = null;
    if (badgeEl) { badgeEl.className = "badge blue"; badgeEl.innerText = "No >= 21.1 km A-Race"; }
    contentEl.className = "empty-state";
    contentEl.innerHTML = "<strong>No upcoming &ge; 21.1 km A-Race</strong>Add an A-race below to generate asymmetric split pacing, HR ceilings, fueling plan, GPX splits, and medal/seeding bands.";
    return;
  }
  state.lastSplitBand = splitBand;
  if (badgeEl) {
    badgeEl.className = "badge purple";
    badgeEl.innerText = `${plan.course_profile} • ${plan.distance_km} km`;
  }
  const mc = plan.medal_context || {};
  const seedingPart = mc.seeding_batch ? ` &bull; Comrades Seeding: <strong>${escHtml(mc.seeding_batch)}</strong>` : "";
  const nextBandPart = mc.next_faster_band
    ? `Next band: <strong>${escHtml(mc.next_faster_band.name)}</strong> (&lt;${escHtml(mc.next_faster_band.cutoff)})`
    : "Top projected medal/seeding tier";
  const elevPart = (plan.elevation_gain_m || plan.elevation_loss_m)
    ? ` (+${plan.elevation_gain_m}m / -${plan.elevation_loss_m}m)`
    : "";
  const fp = plan.fueling_plan || null;
  const fuelingHtml = fp ? `
    <div style="border-top:1px solid var(--s-line);padding-top:14px;margin-top:14px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>Race-Day Fueling &amp; Hydration Plan (${fp.est_duration_hr}h est.)</strong>
        <span class="badge ${fp.heat_adjusted ? "amber" : "green"}">${fp.heat_adjusted ? `Heat-Adjusted (${fp.weather_temp_c}°C)` : "Standard Climate"}</span>
      </div>
      <div class="fueling-grid">
        <div class="fuel-stat"><div class="fuel-stat-lbl">Carbs / hr</div><div class="fuel-stat-val mono">${escHtml(fp.carbs_g_per_hr)} g</div></div>
        <div class="fuel-stat"><div class="fuel-stat-lbl">Total Carbs / Gels</div><div class="fuel-stat-val mono">${fp.total_carbs_g}g (~${fp.est_gels_25g}×25g)</div></div>
        <div class="fuel-stat"><div class="fuel-stat-lbl">Fluids / hr</div><div class="fuel-stat-val mono">${escHtml(fp.fluid_ml_per_hr)} ml (~${fp.total_fluid_l}L)</div></div>
        <div class="fuel-stat"><div class="fuel-stat-lbl">Sodium / hr</div><div class="fuel-stat-val mono">${escHtml(fp.sodium_mg_per_hr)} mg</div></div>
      </div>
      <ul class="trigger-list" style="margin:6px 0 0;">${(fp.cues || []).map(c => `<li>${escHtml(c)}</li>`).join("")}</ul>
    </div>
  ` : "";

  const hasGpx = !!(splitBand && splitBand.source === "GPX_COURSE");
  const splits = (splitBand && Array.isArray(splitBand.splits)) ? splitBand.splits : [];
  const gpxSummaryLine = (hasGpx && splitBand.gpx_summary)
    ? `<div class="kpi-sub" style="margin:4px 0 8px;">GPX Loaded: <strong>${escHtml(splitBand.gpx_filename || "course.gpx")}</strong> (${splitBand.gpx_summary.distance_km} km, +${splitBand.gpx_summary.elevation_gain_m}m / -${splitBand.gpx_summary.elevation_loss_m}m)${splitBand.gpx_summary.top_climbs && splitBand.gpx_summary.top_climbs.length ? ` &bull; Key Climbs: ${splitBand.gpx_summary.top_climbs.map(c => `km ${c.km} (+${c.gain_m}m)`).join(", ")}` : ""}</div>`
    : `<div class="kpi-sub" style="margin:4px 0 8px;">Using course-profile splits (${escHtml(plan.course_profile)}). Upload the race <code>.gpx</code> file for true elevation-adjusted km-by-km GAP splits.</div>`;

  const splitBandHtml = splits.length ? `
    <div style="border-top:1px solid var(--s-line);padding-top:14px;margin-top:14px;">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
        <strong>Race Pace &amp; Fueling Split Band <span class="badge ${hasGpx ? "green" : "blue"}">${hasGpx ? "GPX GAP Splits" : "Course-Profile Splits"}</span></strong>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
          <input type="file" id="raceGpxInput" accept=".gpx,application/gpx+xml" style="max-width:220px;" />
          <button type="button" class="secondary sm" data-upload-gpx="${escHtml(plan.race_id)}">Upload GPX</button>
          ${hasGpx ? `<button type="button" class="danger sm" data-clear-gpx="${escHtml(plan.race_id)}">Clear GPX</button>` : ""}
          <button type="button" class="sm" onclick="printRacePaceBand()">Print / Save Wristband</button>
        </div>
      </div>
      ${gpxSummaryLine}
      <div class="table-wrap">
        <table>
          <tr><th>Segment</th><th>Target Pace</th><th>Split</th><th>Cumulative</th><th>HR Cap</th><th>Terrain</th><th>Fueling Checkpoint</th></tr>
          ${splits.map(s => `<tr>
            <td class="mono"><strong>${escHtml(s.label)}</strong></td>
            <td class="mono">${escHtml(s.target_pace_fmt)}</td>
            <td class="mono kpi-sub">${escHtml(s.split_time_fmt)}</td>
            <td class="mono"><strong>${escHtml(s.cumulative_time_fmt)}</strong></td>
            <td class="mono">&le; ${s.hr_ceiling_bpm}</td>
            <td class="kpi-sub">${escHtml(s.terrain_tag)}</td>
            <td>${escHtml(s.fuel_cue)}</td>
          </tr>`).join("")}
        </table>
      </div>
    </div>
  ` : "";

  const haWarnHtml = plan.heat_acclimation_warning
    ? `<div class="cond-advisory-banner" style="margin:10px 0;"><div><strong>&#9888; Heat Acclimation Alert:</strong> ${escHtml(plan.heat_acclimation_warning)}</div></div>`
    : "";

  contentEl.className = "";
  contentEl.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
      <div><strong>${escHtml(plan.race_name)}</strong> (${escHtml(plan.race_date)})${elevPart} &mdash; <span class="kpi-sub">${escHtml(plan.strategy_label)}</span></div>
      <span class="badge green">${escHtml(mc.category || "Target")}: ${escHtml(mc.projected_band || plan.predicted_time)}</span>
    </div>
    <div style="display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;border-top:1px solid var(--s-line);border-bottom:1px solid var(--s-line);padding:14px 0;margin-bottom:14px;">
      <div><div class="kpi-label">Projected Finish</div><div class="mono" style="font-size:22px;font-weight:800;margin:4px 0 2px;">${escHtml(plan.predicted_time)}</div><div class="kpi-sub mono">Avg ${escHtml(plan.avg_pace_fmt)}</div></div>
      <div><div class="kpi-label">First Half Target</div><div class="mono" style="font-size:22px;font-weight:800;margin:4px 0 2px;">${escHtml(plan.first_half.target_pace_fmt)}</div><div class="kpi-sub">HR Ceiling &le; ${plan.first_half.hr_ceiling_bpm} bpm</div></div>
      <div><div class="kpi-label">Second Half Target</div><div class="mono" style="font-size:22px;font-weight:800;margin:4px 0 2px;">${escHtml(plan.second_half.target_pace_fmt)}</div><div class="kpi-sub">HR Ceiling &le; ${plan.second_half.hr_ceiling_bpm} bpm</div></div>
      <div><div class="kpi-label">${escHtml(mc.category || "Medal / Seeding")}</div><div class="mono" style="font-size:16px;font-weight:700;margin:6px 0 2px;">${escHtml(mc.projected_band || "-")}</div><div class="kpi-sub">${nextBandPart}${seedingPart}</div></div>
    </div>
    <ul class="trigger-list" style="margin-bottom:0;">${(plan.execution_cues || []).map(c => `<li>${escHtml(c)}</li>`).join("")}</ul>
    ${haWarnHtml}
    ${fuelingHtml}
    ${splitBandHtml}
  `;
}

export async function uploadRaceGpx(raceId) {
  return withBusyButton(async () => {
    const inp = document.getElementById("raceGpxInput");
    const file = inp && inp.files ? inp.files[0] : null;
    if (!file) return showToast("Select a .gpx file first.", true);
    const fd = new FormData();
    fd.append("file", file);
    try {
      const json = await apiFetch(`/api/races/${encodeURIComponent(raceId)}/gpx`, { method: "POST", body: fd });
      showToast(`GPX loaded: ${json.course.distance_km} km (+${json.course.elevation_gain_m}m / -${json.course.elevation_loss_m}m).`);
      await state.onRefreshDashboard();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`GPX upload failed: ${err.message}`, true);
    }
  });
}

export async function clearRaceGpx(raceId) {
  if (!window.confirm("Remove the uploaded GPX course profile for this race?")) return;
  try {
    await apiFetch(`/api/races/${encodeURIComponent(raceId)}/gpx`, { method: "DELETE" });
    showToast("GPX course removed.");
    await state.onRefreshDashboard();
  } catch (err) {
    showToast(`Failed to remove GPX: ${err.message}`, true);
  }
}

export function printRacePaceBand() {
  const sb = state.lastSplitBand;
  if (!sb || !Array.isArray(sb.splits) || !sb.splits.length) {
    return showToast("No race split band available to print.", true);
  }
  const win = window.open("", "_blank", "width=540,height=780");
  if (!win) return showToast("Pop-up blocked — allow pop-ups to print the pace wristband.", true);
  const rows = sb.splits.map(s => `
    <tr>
      <td><strong>${escHtml(s.label)}</strong></td>
      <td>${escHtml(s.target_pace_fmt)}</td>
      <td><strong>${escHtml(s.cumulative_time_fmt)}</strong></td>
      <td>&le;${s.hr_ceiling_bpm}</td>
      <td>${escHtml(s.fuel_cue)}</td>
    </tr>
  `).join("");
  win.document.write(`<!DOCTYPE html><html><head><meta charset="utf-8"><title>${escHtml(sb.race_name)} Pace Band</title>
    <style>
      body{font-family:ui-monospace,Menlo,Consolas,monospace;margin:16px;color:#111;}
      .band{max-width:360px;border:2px dashed #333;padding:10px;border-radius:6px;}
      h2{margin:0 0 4px;font-size:14px;}
      .sub{font-size:11px;margin-bottom:8px;color:#444;}
      table{width:100%;border-collapse:collapse;font-size:11px;}
      th,td{border-bottom:1px solid #ccc;padding:4px 3px;text-align:left;}
      th{background:#eee;}
      @media print{.no-print{display:none;}}
    </style></head><body>
    <div class="band">
      <h2>${escHtml(sb.race_name)} (${sb.distance_km} km)</h2>
      <div class="sub">Goal: ${escHtml(sb.predicted_time)} • ${escHtml(sb.race_date)} • ${sb.source === "GPX_COURSE" ? "GPX GAP Splits" : "Course Splits"}</div>
      <table><tr><th>KM</th><th>Pace</th><th>Cumul</th><th>HR</th><th>Fuel</th></tr>${rows}</table>
    </div>
    <p class="no-print"><button id="printBandBtn" type="button" style="margin-top:12px;padding:6px 14px;">Print / Save as PDF</button></p>
    </body></html>`);
  win.document.close();
  const printBtn = win.document.getElementById("printBandBtn");
  if (printBtn) printBtn.addEventListener("click", () => win.print());
}

export function editRace(id) {
  const r = state.lastRaces.find(item => item.race_id === id);
  if (!r) return;
  state.editingRaceId = id;
  document.getElementById("raceName").value = r.name || "";
  document.getElementById("raceDate").value = r.race_date || "";
  document.getElementById("raceDist").value = r.distance_km ?? 42.2;
  const elevEl = document.getElementById("raceElev"); if (elevEl) elevEl.value = r.elevation_gain_m ?? 0;
  const lossEl = document.getElementById("raceElevLoss"); if (lossEl) lossEl.value = r.elevation_loss_m != null ? r.elevation_loss_m : "";
  const peakEl = document.getElementById("racePeakKm"); if (peakEl) peakEl.value = r.target_peak_km != null ? r.target_peak_km : "";
  const terrEl = document.getElementById("raceTerrain"); if (terrEl) terrEl.value = (r.terrain || "ROAD").toUpperCase();
  document.getElementById("racePriority").value = (r.priority || "A").toUpperCase();
  const qualEl = document.getElementById("raceIsQualifier"); if (qualEl) qualEl.checked = !!r.is_qualifier;
  fillRaceNeedFields(r);
  const subBtn = document.getElementById("raceSubmitBtn"); if (subBtn) subBtn.innerText = "Save Race Changes";
  const canBtn = document.getElementById("raceCancelBtn"); if (canBtn) canBtn.style.display = "inline-flex";
  const statusEl = document.getElementById("raceStatus");
  if (statusEl) statusEl.innerText = `Editing race: ${r.name} (${r.race_date}).`;
}

export function cancelEditRace() {
  state.editingRaceId = null;
  document.getElementById("raceName").value = "";
  const lossEl = document.getElementById("raceElevLoss"); if (lossEl) lossEl.value = "";
  const peakEl = document.getElementById("racePeakKm"); if (peakEl) peakEl.value = "";
  const qualEl = document.getElementById("raceIsQualifier"); if (qualEl) qualEl.checked = false;
  fillRaceNeedFields(null);
  const subBtn = document.getElementById("raceSubmitBtn"); if (subBtn) subBtn.innerText = "Add Race";
  const canBtn = document.getElementById("raceCancelBtn"); if (canBtn) canBtn.style.display = "none";
  const statusEl = document.getElementById("raceStatus");
  if (statusEl) statusEl.innerText = "Add A, B, or C races to automatically generate macrocycles and tapers.";
}

export async function addRace() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("raceStatus");
    const name = document.getElementById("raceName").value.trim();
    const race_date = document.getElementById("raceDate").value;
    const distance_km = parseFloat(document.getElementById("raceDist").value);
    const elevation_gain_m = parseFloat((document.getElementById("raceElev") || {}).value) || 0.0;
    const rawLossVal = (document.getElementById("raceElevLoss") || {}).value;
    const elevation_loss_m = (rawLossVal !== undefined && String(rawLossVal).trim() !== "") ? (parseFloat(rawLossVal) || 0.0) : null;
    const rawPeakVal = (document.getElementById("racePeakKm") || {}).value;
    const target_peak_km = (rawPeakVal !== undefined && String(rawPeakVal).trim() !== "") ? (parseFloat(rawPeakVal) || null) : null;
    const terrain = ((document.getElementById("raceTerrain") || {}).value || "ROAD").toUpperCase();
    const priority = document.getElementById("racePriority").value;
    const is_qualifier = !!((document.getElementById("raceIsQualifier") || {}).checked);

    if (!name) {
      if (statusEl) statusEl.innerText = "Enter a race name first.";
      return showToast("Enter a race name first.", true);
    }
    if (!race_date) {
      if (statusEl) statusEl.innerText = "Select a race date first.";
      return showToast("Select a race date first.", true);
    }
    if (!Number.isFinite(distance_km) || distance_km <= 0) {
      if (statusEl) statusEl.innerText = "Enter a valid positive distance (km).";
      return showToast("Enter a valid positive distance (km).", true);
    }

    const isEditing = Boolean(state.editingRaceId);
    const url = isEditing ? `/api/races/${encodeURIComponent(state.editingRaceId)}` : "/api/races";
    const method = isEditing ? "PUT" : "POST";
    try {
      const json = await apiFetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, race_date, distance_km, priority, elevation_gain_m, elevation_loss_m, terrain, target_peak_km, is_qualifier, ...raceNeedFields() }),
      });
      cancelEditRace();
      const verb = isEditing ? "Updated" : "Added";
      if (statusEl) statusEl.innerText = `${verb} ${json.race.priority}-Race: ${json.race.name} (${json.race.race_date}, ${json.race.distance_km} km).`;
      showToast(`${verb} ${json.race.priority}-Race: ${json.race.name}`);
      await state.onRefreshDashboard();
      if (state.lastCalendarData) state.onRefreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Failed to save race: ${err.message}`;
      showToast(`Save race failed: ${err.message}`, true);
    }
  });
}

export async function deleteRace(id) {
  const target = state.lastRaces.find(r => r.race_id === id);
  const label = target ? `${target.name} (${target.race_date})` : id;
  if (!window.confirm(`Delete race goal "${label}"?`)) return;
  const statusEl = document.getElementById("raceStatus");
  try {
    await apiFetch(`/api/races/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (state.editingRaceId === id) cancelEditRace();
    if (statusEl) statusEl.innerText = `Deleted race (${label}).`;
    showToast("Race deleted.");
    await state.onRefreshDashboard();
    if (state.lastCalendarData) state.onRefreshCalendar();
    if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
  } catch (err) {
    if (statusEl) statusEl.innerText = `Failed to delete race: ${err.message}`;
    showToast(`Delete race failed: ${err.message}`, true);
  }
}
