// RunBug Engine v5.13.0 — ES Module Entrypoint & Coordinator
import {
  state, FOCUS_SYNC_COOLDOWN_MS, localIsoDate, escHtml, showToast,
  updateActivePreset, updateOverridePill, suggestExpectedRpe,
  setChartVisibility, isTreadmillEnabled,
} from "./js/state.js";
import { apiFetch, copySyntax, downloadDbBackup, signOut } from "./js/api.js";
import { initInfoTooltips } from "./js/glossary.js";
import { renderLoadAndBioCharts, renderEfTrend } from "./js/charts.js";
import { renderTodayWeatherBand } from "./js/weather_curve.js";
import {
  renderHeroToday, renderTodayVitals, renderTodaySpecMatrix, renderTodayInspector,
  renderOnboardingBanner, renderRaceWeekCountdown, openRpeForDate,
  pushTodayToIntervals, recordTodayRx, moveTodayToTomorrow, enableTreadmillQuick,
  applyQualityTssModifier, clearQualityTssModifier,
  logRpeFeedback, saveStateTag, clearRtrGateEarly, restoreRtrGate,
} from "./js/today.js";
import {
  setCalendarWeeks, renderCalendar, renderWeatherForecastStrip, inspectCalendarDay, closeCalendarDayDetail,
  refreshCalendar, swapScheduleDays, clearDateOverrides,
  initCalendarLayout, setCalendarMobileMode, toggleSwapForm, openCalendarWeek, closeCalendarWeek, isCalendarMobile,
  calUi, toggleCalendarRangeMenu, closeCalendarRangeMenu, setCalendarFilter, setCalendarWeatherOverlay,
  enterDirectSwapMode, exitDirectSwapMode, syncSwapInputsToUi,
} from "./js/calendar.js";
import {
  renderWeeklyConfig, onDowRoleChange, onDowMaxChange, saveWeeklySchedule,
  renderSeasonSvg, inspectWeek, renderRacePredictions, renderRaceOutlooks,
  selectRace, uploadRaceGpx, clearRaceGpx, printRacePaceBand,
  editRace, cancelEditRace, addRace, deleteRace,
} from "./js/plan.js";
import {
  renderMobility, renderStrengthPrehab, refreshMobility, setMobilityMode, setMobilityMinutes, setMobilityFocusArea,
  startMobilityTimer, toggleMobilityTimerPause, stepMobilityTimer, toggleMobilityFullscreen,
  toggleMobilitySound, toggleMobilityVoice, cycleMobilityTransition, cycleMobilityHoldScale,
  stopMobilityTimer, toggleStretchCheck, toggleStretchAlt, removeStretchFromSession,
  openMobilityLibraryPicker, closeMobilityLibraryPicker, filterMobilityLibrary, applyLibraryStretchPick,
  toggleStrengthSet, toggleStrengthRestPause, adjustStrengthRest, cycleStrengthRestDefault, stopStrengthRestTimer,
  toggleMobilityCompletedToday, toggleStrengthCompletedToday,
} from "./js/mobility.js";
import {
  renderSandboxAdaptation, renderDurabilityLog, renderNigglePatterns, renderPhase3Diagnostics, syncSliders, runSimulation, applyPreset,
  saveCalibration, applySuggestedFloors, applyRecommendedThresholds, initLabListeners,
} from "./js/lab.js";
import { refreshPlanPreview, renderRiskTolerance } from "./js/risk_settings.js";
import { initRaceNeed, renderDailyPlan } from "./js/daily_plan.js";
import {
  renderLabHrZonesSection, renderCalibrationPromptBanner,
  applyZoneProposal, dismissZoneProposal, syncZonesToIntervals,
  logHrTestAnchor, deleteHrTestAnchor,
  scheduleCalibrationTest, cancelCalibrationTest, dismissCalibrationPrompt,
} from "./js/hr_zones.js";
import {
  renderShoeMileage, updateShoeRole, restoreBackup, importDbBackup,
  refreshSystemLogs, renderFilteredSystemLogs, saveSystemSettings, testWebhook, testWeeklyDigest, runSyncNow, triggerBackupNow,
  testIntervals, syncIntervals, uploadPatchCsv, uploadActivitiesCsv,
  dismissGap, dismissAllGaps,
} from "./js/system.js";

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { updateViaCache: "none" }).catch(() => {});
  });
}

const todayIso = localIsoDate(0);
const rpeDateEl = document.getElementById("rpeDate");
if (rpeDateEl) rpeDateEl.value = todayIso;
const tagDateEl = document.getElementById("tagDate");
if (tagDateEl) tagDateEl.value = todayIso;
const swapAEl = document.getElementById("swapDateA");
if (swapAEl && !swapAEl.value) swapAEl.value = todayIso;
const swapBEl = document.getElementById("swapDateB");
if (swapBEl && !swapBEl.value) swapBEl.value = localIsoDate(1);
const raceDateInput = document.getElementById("raceDate");
if (raceDateInput && !raceDateInput.value) raceDateInput.value = localIsoDate(112);

initCalendarLayout();

function switchTab(tabId) {
  document.querySelectorAll(".tab-btn, .tab-panel").forEach(el => el.classList.remove("active"));
  const btn = document.querySelector(`.tab-btn[data-tab="${tabId}"]`);
  if (btn) btn.classList.add("active");
  const panel = document.getElementById(tabId);
  if (panel) panel.classList.add("active");
  if (tabId === "lab") refreshPlanPreview();
  if (tabId === "calendar" && !state.lastCalendarData) refreshCalendar();
  if (tabId === "mobility" && !state.lastMobilityData) refreshMobility();
  if (tabId === "system" && !state.lastSystemLogsLoaded) refreshSystemLogs();
}

function setViewport(days) {
  state.currentDays = days;
  updateActivePreset("data-viewport", days);
  refreshDashboard();
}

function setHorizon(w) {
  state.currentHorizon = w;
  updateActivePreset("data-horizon", w);
  refreshDashboard();
}

function setTodayInspector(tabKey) {
  const btns = document.querySelectorAll("[data-today-tab]");
  const panels = document.querySelectorAll("[data-today-panel]");
  const collapseBtn = document.querySelector("[data-today-collapse]");
  const open = tabKey !== null;
  btns.forEach(b => b.classList.toggle("active", open && b.getAttribute("data-today-tab") === tabKey));
  panels.forEach(p => { p.hidden = !open || p.getAttribute("data-today-panel") !== tabKey; });
  if (collapseBtn) {
    collapseBtn.setAttribute("aria-expanded", open ? "true" : "false");
    collapseBtn.innerHTML = open ? "Collapse &#9652;" : "Expand &#9662;";
  }
  if (tabKey === "charts") {
    requestAnimationFrame(() => {
      const loadCanvas = document.getElementById("loadChart");
      const bioCanvas = document.getElementById("bioChart");
      if ((!state.loadChart || !state.bioChart || (loadCanvas && loadCanvas.clientWidth === 0) || (bioCanvas && bioCanvas.clientWidth === 0)) && state.lastDashboardData) {
        renderLoadAndBioCharts(state.lastDashboardData);
      } else {
        if (state.loadChart) state.loadChart.resize();
        if (state.bioChart) state.bioChart.resize();
      }
    });
  }
}

let dashReqSeq = 0;

async function refreshDashboard() {
  const reqId = ++dashReqSeq;
  const modalityEl = document.getElementById("modalitySelect");
  const plannedEl = document.getElementById("plannedSelect");
  const modality = modalityEl ? modalityEl.value : "HYBRID";
  const planned = plannedEl ? plannedEl.value : "AUTO";
  const tm = isTreadmillEnabled() ? "true" : "false";
  let data;
  try {
    data = await apiFetch(`/api/dashboard?planned_type=${planned}&modality=${modality}&days=${state.currentDays}&horizon_weeks=${state.currentHorizon}&indoor_treadmill=${tm}`);
  } catch (err) {
    if (reqId !== dashReqSeq) return;
    const heroEl = document.getElementById("heroTodayCard");
    if (heroEl) heroEl.innerHTML = `<div class="sw-hero-left"><div class="empty-state"><strong>Unable to load Today&apos;s Plan</strong>${escHtml(err.message)}. Check System to sync your data.</div></div>`;
    const vitalsEl = document.getElementById("todayVitalsRow");
    if (vitalsEl) vitalsEl.innerHTML = "";
    setChartVisibility("loadChart", "loadChartEmpty", false, "<strong>Chart unavailable</strong>Waiting for backend data.");
    setChartVisibility("bioChart", "bioChartEmpty", false, "<strong>Chart unavailable</strong>Waiting for backend data.");
    return;
  }
  if (reqId !== dashReqSeq) return;

  try {
    try {
      renderDailyPlan(data.daily_plan);
    } catch (err) {
      console.error("Failed to render daily plan preferences:", err);
    }
    const l = data.latest;
  state.latestActual = l;
  state.lastPeriodization = data.periodization;
  state.lastDashboardData = data;

  const phaseEl = document.getElementById("phaseBadge");
  if (phaseEl) phaseEl.innerText = String((data.periodization && data.periodization.active_phase) || "Build");
  const gapBadge = document.getElementById("gapBadge");
  if (gapBadge) {
    const gc = Array.isArray(data.gaps) ? data.gaps.length : 0;
    gapBadge.style.display = gc > 0 ? "" : "none";
    gapBadge.innerText = `${gc} gap${gc === 1 ? "" : "s"}`;
  }

  if (data.system) {
    state.hasIntervalsApiKey = !!data.system.intervals_api_key_set;
    const setIfIdle = (id, val, isCheck = false) => {
      const el = document.getElementById(id);
      if (!el || document.activeElement === el) return;
      if (isCheck) el.checked = !!val;
      else el.value = val;
    };
    if (!state.modalityHydrated && data.system.training_modality && modalityEl) {
      const persistedMod = data.system.training_modality;
      state.modalityHydrated = true;
      if (modalityEl.value !== persistedMod) {
        modalityEl.value = persistedMod;
        return refreshDashboard();
      }
    }
    setIfIdle("sysAthleteId", data.system.intervals_athlete_id || "");
    setIfIdle("sysSyncHour", data.system.auto_sync_hour ?? 5);
    setIfIdle("sysWeatherEnabled", data.system.weather_enabled, true);
    setIfIdle("sysLat", data.system.weather_lat ?? 0);
    setIfIdle("sysLon", data.system.weather_lon ?? 0);
    setIfIdle("sysHeatThresh", data.system.heat_hr_fallback_wbgt_c ?? 22.3);
    setIfIdle("sysRunHour", data.system.preferred_run_hour ?? 6);
    setIfIdle("sysPushHorizon", String(data.system.push_horizon_days ?? 1));
    setIfIdle("sysSyncRaces", data.system.sync_intervals_races, true);
    setIfIdle("sysFuelingCues", data.system.enable_fueling_cues, true);
    setIfIdle("sysShoeAlerts", data.system.enable_shoe_alerts, true);
    setIfIdle("sysShoeAlertKm", data.system.shoe_alert_km ?? 600);
    setIfIdle("sysBodyWeightKg", data.system.body_weight_kg ?? 70);
    setIfIdle("sysMaxWeeklyRunHours", data.system.max_weekly_run_hours ?? "");
    setIfIdle("sysWeeklyDigest", data.system.enable_weekly_digest_webhook, true);
    const keyEl = document.getElementById("sysApiKey");
    if (keyEl) keyEl.placeholder = data.system.intervals_api_key_set ? "•••••••• saved" : "Paste Intervals.icu API Key";
    const credsEl = document.getElementById("syncCredsSummary");
    if (credsEl) {
      const ath = data.system.intervals_athlete_id ? escHtml(data.system.intervals_athlete_id) : "UNSET";
      const last = data.scheduler && data.scheduler.last_run_at ? escHtml(String(data.scheduler.last_run_at).slice(0, 16)) : "NEVER";
      const gapTxt = (data.gaps && data.gaps.length) ? `<span style="color:var(--s-warn);">${data.gaps.length} GAPS</span>` : `<span style="color:var(--s-done);">0 GAPS</span>`;
      credsEl.innerHTML = `CONNECTED: <strong>${ath}</strong> &middot; LAST SYNC: <strong>${last}</strong> &middot; ${gapTxt}`;
    }
    const signOutBtn = document.getElementById("signOutBtn");
    if (signOutBtn) signOutBtn.style.display = data.system.auth_enabled ? "" : "none";
  }

  syncSliders(l.hrv_z, l.hrv_cv, l.rhr_z, l.sleep_hours ?? 7.5, l.sys_acwr, l.mech_acwr, l.pa_hr_valid_pct ?? 2.5, l.recent_spike_ratio ?? 1.0, l.foster_monotony_7d ?? 1.2);

  const rpeExpEl = document.getElementById("rpeExpected");
  if (rpeExpEl && data.adaptation) {
    const rpeTargetType = (data.adaptation.locked_prescription && data.adaptation.locked_prescription.workout_type)
      || (data.last_execution && data.last_execution.prescribed_type)
      || data.adaptation.adapted_type;
    rpeExpEl.value = suggestExpectedRpe(rpeTargetType);
  }

  const adToday = data.adaptation || {};
  const isRaceWk = !!(data.race_week_countdown && data.race_week_countdown.active);
  document.body.dataset.readiness = isRaceWk
    ? "race"
    : ((adToday.status === "COMPLETED_TODAY" || adToday.severity === 0) ? "go" : (adToday.severity === 1 ? "caution" : "rest"));

  renderOnboardingBanner(data.system, data.races);
  renderRaceWeekCountdown(data.race_week_countdown);
  renderCalibrationPromptBanner(data.calibration_prompt);
  renderHeroToday(data.adaptation, data.scheduler, data.system, data.shoe_mileage, data.recommended_shoe, data.weather, data.heat_acclimation, data.active_quality_tss_modifier, l, data.races, data.daily_plan, data.gaps);
  renderTodayVitals(data.vitals_distributions, l);
  renderTodayWeatherBand(data.weather);
  renderTodaySpecMatrix(data);
  renderTodayInspector(data);
  renderFieldbookMargin(data);
  renderWeatherForecastStrip((data.weather && Array.isArray(data.weather.forecast_5d)) ? data.weather.forecast_5d : []);
  updateActivePreset("data-viewport", state.currentDays);
  updateActivePreset("data-horizon", state.currentHorizon);

  const ptEl = document.getElementById("planThrottleBanner");
  if (ptEl) {
    if (data.adherence && data.adherence.coaching_cue) {
      ptEl.style.display = "block";
      ptEl.innerHTML = `<strong>&#9888; ${escHtml(data.adherence.coaching_cue)}</strong>`;
    } else {
      ptEl.style.display = "none";
    }
  }

  renderSandboxAdaptation(data.adaptation);
  renderWeeklyConfig(data.weekly_config);
  renderRacePredictions(data.race_predictions);
  renderRaceOutlooks(data.race_outlooks);
  renderShoeMileage(data.shoe_mileage);
  renderDurabilityLog(data.durability_log);
  renderNigglePatterns(data.niggle_patterns);
  renderPhase3Diagnostics(data.bottleneck_profile, data.assessment_readiness, data.progression_memory, data.zones);

  if (data.strength_prehab) {
    state.lastStrengthData = data.strength_prehab;
    if (state.mobilityMode === "strength") renderStrengthPrehab(data.strength_prehab);
  }
  if (state.mobilityMode !== "strength") {
    if (data.daily_mobility && state.mobilityMode === "post_run" && state.mobilityMinutes === 8) {
      renderMobility(data.daily_mobility);
    } else if (state.lastMobilityData) {
      refreshMobility();
    }
  }

  // Only render Chart.js canvases if the Today charts pane is currently visible
  const chartsPane = document.querySelector('[data-today-panel="charts"]');
  if (chartsPane && !chartsPane.hidden) {
    renderLoadAndBioCharts(data);
  }
  renderEfTrend(data.ef_trend, data.series || []);

  const pWeeks = (data.periodization && data.periodization.weeks) ? data.periodization.weeks : [];
  renderSeasonSvg(data.periodization, state.selectedSeasonWeekIdx ?? 0);
  if (pWeeks.length) {
    const idx = Math.min(state.selectedSeasonWeekIdx ?? 0, pWeeks.length - 1);
    inspectWeek(idx);
  }

  state.lastRaces = data.races || [];
  const raceCountBadge = document.getElementById("planRaceCountBadge");
  if (raceCountBadge) raceCountBadge.textContent = String(state.lastRaces.length);
  const racesTbl = document.getElementById("racesTable");
  if (racesTbl) {
    racesTbl.innerHTML = state.lastRaces.length ? `
      <tr><th>Pri</th><th>Race</th><th>Date</th><th>Dist / Vert</th><th>Peak</th><th>Terrain</th><th></th></tr>
      ${state.lastRaces.map(r => `<tr><td class="mono" style="color:${r.priority === "A" ? "var(--s-accent)" : "var(--s-ink)"};font-weight:800;">${escHtml(r.priority)}${r.is_qualifier ? "&middot;Q" : ""}</td><td>${escHtml(r.name)}</td><td class="mono">${escHtml(r.race_date)}</td><td class="mono">${r.distance_km}K${r.elevation_gain_m ? ` &middot; +${Math.round(r.elevation_gain_m)}m` : ""}</td><td class="mono">${r.target_peak_km ? `${r.target_peak_km}K` : "Auto"}</td><td class="mono">${escHtml(r.terrain || "ROAD")}</td><td style="white-space:nowrap;display:flex;gap:10px;"><button type="button" class="sw-text-act" data-edit-race="${escHtml(r.race_id)}">Edit</button><button type="button" class="sw-text-act" style="color:var(--s-accent);" data-del-race="${escHtml(r.race_id)}">Remove</button></td></tr>`).join("")}
    ` : `<tr><td colspan="7"><div class="empty-state"><strong>No race goals added</strong>Click + Add Race above to build your season.</div></td></tr>`;
  }

  const c = data.calibration;
  document.getElementById("calTau1").value = c.tau1_fitness; document.getElementById("calTau1Val").innerText = `${c.tau1_fitness}d`;
  document.getElementById("calTau2").value = c.tau2_fatigue; document.getElementById("calTau2Val").innerText = `${c.tau2_fatigue}d`;
  document.getElementById("calMaxHr").value = c.max_hr_default; document.getElementById("calMaxHrVal").innerText = c.max_hr_default;
  const lt1OverEl = document.getElementById("calLt1Override");
  if (lt1OverEl) lt1OverEl.value = c.lt1_override_bpm ?? 0;
  document.getElementById("calLthrOverride").value = c.lthr_override_bpm ?? 0;
  document.getElementById("calHrZoneModel").value = c.hr_zone_model || "EMPIRICAL_LT1_LT2";
  document.getElementById("calSysFloor").value = c.metabolic_chronic_floor; document.getElementById("calSysFloorVal").innerText = c.metabolic_chronic_floor;
  document.getElementById("calMechFloor").value = c.mechanical_chronic_floor ?? 18; document.getElementById("calMechFloorVal").innerText = c.mechanical_chronic_floor ?? 18;
  document.getElementById("calSleepMin").value = c.sleep_downgrade_hours; document.getElementById("calSleepMinVal").innerText = `${c.sleep_downgrade_hours}h`;
  renderRiskTolerance(c.risk_tolerance);
  const calAutoAssEl = document.getElementById("calAutoAssessments");
  if (calAutoAssEl) calAutoAssEl.checked = c.auto_schedule_assessments !== false;

  state.lastCalibrationSuggestions = data.calibration_suggestions || null;
  const csBox = document.getElementById("calSuggestionsBox");
  if (csBox) {
    const cs = state.lastCalibrationSuggestions;
    if (cs && cs.available) {
      csBox.style.display = "block";
      const parts = [];
      if (cs.sys_floor_deviates || cs.mech_floor_deviates) parts.push(`Floors ${cs.suggested_metabolic_chronic_floor}/${cs.suggested_mechanical_chronic_floor}`);
      const applyBtnHtml = cs.has_suggestions
        ? `<button type="button" class="sw-btn-line" onclick="applySuggestedFloors()">Apply N=1 Suggestions (${parts.join(" &bull; ")})</button>`
        : `<span class="badge green">Calibrated to N=1 history</span>`;
      csBox.innerHTML = `<strong>N=1 Calibration (${cs.healthy_days_analyzed} injury-free days)</strong><div class="kpi-sub" style="margin:3px 0 6px;">Median CTL ${cs.median_90d_ctl ?? "-"} &middot; Impact ${cs.median_90d_mech_load ?? "-"}</div>${applyBtnHtml}`;
    } else {
      csBox.style.display = "none";
    }
  }

  renderLabHrZonesSection(data.zones, modality, data.state_vector, l, data.system);

  const railBaseEl = document.getElementById("labRailBaselines");
  if (railBaseEl) {
    const z = data.zones || {};
    const lt1 = z.lt1_bpm ?? (z.empirical && z.empirical.lt1_bpm) ?? null;
    const lt2 = z.lthr_bpm ?? z.lt2_bpm ?? (z.empirical && z.empirical.lt2_bpm) ?? null;
    const ef = data.ef_trend || {};
    const efRaw = ef.recent_median_ef ?? ef.latest_ef ?? ef.mean_90d ?? ef.early_median_ef ?? null;
    const efLatest = efRaw != null ? Number(efRaw).toFixed(3) : "—";
    const riskTol = String(c.risk_tolerance || "NORMAL").toUpperCase();
    railBaseEl.innerHTML = `
      <div class="sw-kicker" style="margin-bottom:4px;">Live Baselines</div>
      <div style="display:flex;justify-content:space-between;"><span style="color:var(--s-muted);">LT1 / LT2</span><strong>${lt1 ?? "—"} / ${lt2 ?? "—"}</strong></div>
      <div style="display:flex;justify-content:space-between;"><span style="color:var(--s-muted);">EF 90D</span><strong style="color:var(--s-done);">${escHtml(efLatest)}</strong></div>
      <div style="display:flex;justify-content:space-between;"><span style="color:var(--s-muted);">RISK</span><strong>${escHtml(riskTol)}</strong></div>
    `;
  }

  const gapsEl = document.getElementById("gapsContainer");
  if (gapsEl) {
    gapsEl.innerHTML = data.gaps.length
      ? `<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:6px;"><span class="badge amber">${data.gaps.length} GAP${data.gaps.length === 1 ? "" : "S"} DETECTED</span><button type="button" class="sw-text-act" onclick="dismissAllGaps()">Dismiss All</button></div>`
      : `<div class="mono" style="font-size:12px;color:var(--s-done);">NO WELLNESS OR ACTIVITY GAPS DETECTED</div>`;
  }

  const comp = data.compliance || { audit: [] };
  const compBadge = document.getElementById("compSummaryBadge");
  if (compBadge) compBadge.innerText = comp.avg_score_14d != null ? `(${comp.avg_score_14d}%)` : "";
  const compTbl = document.getElementById("complianceTable");
  if (compTbl) {
    compTbl.innerHTML = comp.audit.length ? `
      <tr><th>Date</th><th>Score</th><th>Status</th><th>Auto-Fail</th><th>Reasons</th></tr>
      ${comp.audit.map(cRow => `<tr><td class="mono">${cRow.date}</td><td class="mono"><strong>${cRow.compliance_score}%</strong></td><td><span class="badge ${cRow.auto_failed_workout ? "red" : (cRow.compliance_score >= 80 ? "green" : "amber")}">${cRow.status}</span></td><td class="mono">${cRow.auto_failed_workout ? "YES" : "NO"}</td><td class="kpi-sub">${escHtml((cRow.reasons || []).join(" "))}</td></tr>`).join("")}
    ` : `<tr><td colspan="5"><div class="empty-state"><strong>No scored prescriptions yet</strong></div></td></tr>`;
  }

  const sanTbl = document.getElementById("sanitizerTable");
  if (sanTbl) {
    sanTbl.innerHTML = data.sanitizer_audit.length ? `
      <tr><th>Date</th><th>Sport</th><th>Activity</th><th>Raw &rarr; Sanitized TSS</th><th>Mech</th><th>Notes</th></tr>
      ${data.sanitizer_audit.map(a => `<tr><td class="mono">${escHtml(a.activity_date)}</td><td>${escHtml(a.sport_type)}</td><td>${escHtml(a.name)}</td><td class="mono">${a.raw_tss ?? "-"} &rarr; <strong>${a.sanitized_tss}</strong></td><td class="mono">${a.mechanical_load}</td><td class="kpi-sub">${escHtml((a.sanitizer_notes || []).join(" "))}</td></tr>`).join("")}
    ` : `<tr><td colspan="6"><div class="empty-state"><strong>No sanitizer flags</strong></div></td></tr>`;
  }
  } catch (err) {
    console.error("Dashboard render failed:", err);
    const heroEl = document.getElementById("heroTodayCard");
    if (heroEl) heroEl.innerHTML = `<div class="sw-hero-left"><div class="empty-state"><strong>Unable to render Today&apos;s Plan</strong>${escHtml(err.message)}. Try a hard refresh (Ctrl+Shift+R) to clear cached assets.</div></div>`;
  }
}

async function triggerFocusSync() {
  if (!state.hasIntervalsApiKey || state.focusSyncInFlight) return;
  const nowMs = Date.now();
  if ((nowMs - state.lastFocusSyncAttemptMs) < FOCUS_SYNC_COOLDOWN_MS) return;
  state.focusSyncInFlight = true;
  state.lastFocusSyncAttemptMs = nowMs;
  try {
    const res = await apiFetch("/api/intervals/focus-sync?lookback_days=3", { method: "POST" });
    if (res && res.status === "SYNCED" && res.changed) {
      await refreshDashboard();
      if (state.lastCalendarData) refreshCalendar();
      if (state.lastSystemLogsLoaded) refreshSystemLogs();
      showToast(res.new_activities > 0 ? `Synced ${res.new_activities} new activity.` : "Synced latest updates from Intervals.icu.");
    }
  } catch (_) {
    // silent fail
  } finally {
    state.focusSyncInFlight = false;
  }
}

state.onRefreshDashboard = async () => {
  await refreshDashboard();
  const calPanel = document.getElementById("calendar");
  if (calPanel && calPanel.classList.contains("active")) refreshCalendar();
  else state.lastCalendarData = null;
};
state.onRefreshCalendar = refreshCalendar;
state.onRefreshSystemLogs = refreshSystemLogs;

Object.assign(window, {
  switchTab,
  setViewport,
  setHorizon,
  copySyntax,
  downloadDbBackup,
  signOut,
  openRpeForDate,
  pushTodayToIntervals,
  recordTodayRx,
  moveTodayToTomorrow,
  enableTreadmillQuick,
  applyQualityTssModifier,
  clearQualityTssModifier,
  logRpeFeedback,
  saveStateTag,
  clearRtrGateEarly,
  restoreRtrGate,
  setCalendarWeeks,
  setCalendarMobileMode,
  toggleSwapForm,
  inspectCalendarDay,
  closeCalendarDayDetail,
  refreshCalendar,
  swapScheduleDays,
  clearDateOverrides,
  onDowRoleChange,
  onDowMaxChange,
  saveWeeklySchedule,
  inspectWeek,
  editRace,
  cancelEditRace,
  addRace,
  deleteRace,
  uploadRaceGpx,
  clearRaceGpx,
  printRacePaceBand,
  setMobilityMode,
  setMobilityMinutes,
  setMobilityFocusArea,
  startMobilityTimer,
  toggleMobilityTimerPause,
  stepMobilityTimer,
  toggleMobilityFullscreen,
  toggleMobilitySound,
  toggleMobilityVoice,
  cycleMobilityTransition,
  cycleMobilityHoldScale,
  stopMobilityTimer,
  toggleStretchCheck,
  toggleStretchAlt,
  removeStretchFromSession,
  openMobilityLibraryPicker,
  closeMobilityLibraryPicker,
  filterMobilityLibrary,
  applyLibraryStretchPick,
  toggleStrengthSet,
  toggleStrengthRestPause,
  adjustStrengthRest,
  cycleStrengthRestDefault,
  stopStrengthRestTimer,
  toggleMobilityCompletedToday,
  toggleStrengthCompletedToday,
  refreshDashboard,
  applyPreset,
  saveCalibration,
  applySuggestedFloors,
  applyRecommendedThresholds,
  applyZoneProposal,
  dismissZoneProposal,
  syncZonesToIntervals,
  logHrTestAnchor,
  deleteHrTestAnchor,
  scheduleCalibrationTest,
  cancelCalibrationTest,
  dismissCalibrationPrompt,
  refreshSystemLogs,
  saveSystemSettings,
  testWebhook,
  testWeeklyDigest,
  runSyncNow,
  triggerBackupNow,
  restoreBackup,
  importDbBackup,
  testIntervals,
  syncIntervals,
  uploadPatchCsv,
  uploadActivitiesCsv,
  dismissGap,
  dismissAllGaps,
});

// Wire navigation & delegated clicks/keys
document.querySelectorAll(".tab-btn").forEach(btn => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

function selectSegmentStep(segEl) {
  const wrap = segEl.closest(".step-bar-wrap");
  if (!wrap) return;
  wrap.querySelectorAll(".seg-hit").forEach(g => {
    const isAct = g === segEl;
    g.classList.toggle("is-active", isAct);
    const fill = g.querySelector(".seg-fill");
    const cap = g.querySelector(".seg-cap");
    const mark = g.querySelector(".seg-active-mark");
    const lbl = g.querySelector("text");
    if (fill) fill.setAttribute("fill-opacity", isAct ? "0.34" : "0.14");
    if (cap) cap.setAttribute("stroke-width", isAct ? "3" : "2");
    if (mark) mark.style.opacity = isAct ? "1" : "0";
    if (lbl) lbl.setAttribute("fill", isAct ? "var(--s-ink)" : "var(--s-muted)");
  });
  const setOut = (k, v) => {
    const el = wrap.querySelector(`[data-seg-out="${k}"]`);
    if (el && v != null) el.textContent = v;
  };
  setOut("stage", String(segEl.getAttribute("data-stage") || "").toUpperCase());
  setOut("dur", segEl.getAttribute("data-dur"));
  setOut("target", segEl.getAttribute("data-target"));
  setOut("zone", segEl.getAttribute("data-zone"));
  setOut("cue", segEl.getAttribute("data-cue"));
}

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    if (ev.defaultPrevented) return;
    if (calUi.rangeMenuOpen) {
      closeCalendarRangeMenu();
      return;
    }
    if (!isCalendarMobile() && calUi.mode === "inspect") {
      closeCalendarDayDetail();
    }
    return;
  }
  if (ev.key !== "Enter" && ev.key !== " ") return;
  const segEl = ev.target.closest && ev.target.closest(".sw-seg-svg [data-step-idx]");
  if (segEl) { ev.preventDefault(); selectSegmentStep(segEl); return; }
  const wkNode = ev.target.closest && ev.target.closest("[data-scroll-week]");
  if (wkNode) {
    ev.preventDefault();
    const target = document.getElementById(`calWeek-${wkNode.getAttribute("data-scroll-week")}`);
    if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  const sDot = ev.target.closest && ev.target.closest("[data-season-week]");
  if (sDot) { ev.preventDefault(); inspectWeek(Number(sDot.getAttribute("data-season-week"))); }
});

document.addEventListener("click", (ev) => {
  if (calUi.rangeMenuOpen && !ev.target.closest(".bm-range-wrap")) {
    closeCalendarRangeMenu();
  }
  const segEl = ev.target.closest(".sw-seg-svg [data-step-idx]");
  if (segEl) { selectSegmentStep(segEl); return; }

  const todayTab = ev.target.closest("[data-today-tab]");
  if (todayTab) {
    const key = todayTab.getAttribute("data-today-tab");
    const isAct = todayTab.classList.contains("active");
    setTodayInspector(isAct ? null : key);
    return;
  }
  if (ev.target.closest("[data-today-collapse]")) {
    const anyActive = document.querySelector("[data-today-tab].active");
    setTodayInspector(anyActive ? null : "why");
    return;
  }

  const rpePick = ev.target.closest("[data-rpe-pick]");
  if (rpePick) {
    const val = rpePick.getAttribute("data-rpe-pick");
    const hid = document.getElementById("rpeActual");
    if (hid) hid.value = val;
    document.querySelectorAll("[data-rpe-pick]").forEach(b => b.classList.toggle("active", b === rpePick));
    return;
  }
  const tagPick = ev.target.closest("[data-tag-pick]");
  if (tagPick) {
    const val = tagPick.getAttribute("data-tag-pick");
    const hid = document.getElementById("tagValue");
    if (hid) hid.value = val;
    document.querySelectorAll("[data-tag-pick]").forEach(b => b.classList.toggle("active", b === tagPick));
    return;
  }

  if (ev.target.closest('[data-action="quick-sync"]')) { runSyncNow(); return; }

  if (ev.target.closest("[data-cal-range-toggle]")) {
    toggleCalendarRangeMenu();
    return;
  }

  const calFilterBtn = ev.target.closest("[data-cal-filter]");
  if (calFilterBtn) {
    setCalendarFilter(calFilterBtn.getAttribute("data-cal-filter"));
    return;
  }

  if (ev.target.closest("[data-cal-swap-cancel]")) {
    exitDirectSwapMode();
    return;
  }

  if (ev.target.closest("[data-cal-close-btn]") || (ev.target.matches("[data-cal-close-slideover]") && !ev.target.closest("#calDayDetail"))) {
    closeCalendarDayDetail();
    return;
  }

  const calDrawerBtn = ev.target.closest("[data-toggle-cal-drawer]");
  if (calDrawerBtn) {
    const which = calDrawerBtn.getAttribute("data-toggle-cal-drawer");
    closeCalendarRangeMenu();
    if (which === "swap") {
      if (calUi.mode === "swap") exitDirectSwapMode();
      else enterDirectSwapMode(null);
      return;
    }
    const heatDrawer = document.getElementById("calHeatDrawer");
    if (heatDrawer) {
      const opening = heatDrawer.classList.contains("is-closed");
      if (calUi.mode === "swap") exitDirectSwapMode();
      heatDrawer.classList.toggle("is-closed", !opening);
      calDrawerBtn.classList.toggle("active", opening);
    }
    return;
  }

  const scrollWk = ev.target.closest("[data-scroll-week]");
  if (scrollWk) {
    const target = document.getElementById(`calWeek-${scrollWk.getAttribute("data-scroll-week")}`);
    if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }

  const seasonDot = ev.target.closest("[data-season-week]");
  if (seasonDot) { inspectWeek(Number(seasonDot.getAttribute("data-season-week"))); return; }

  const planTab = ev.target.closest("[data-plan-tab]");
  if (planTab) {
    const key = planTab.getAttribute("data-plan-tab");
    document.querySelectorAll("[data-plan-tab]").forEach(b => b.classList.toggle("active", b === planTab));
    document.querySelectorAll(".plan-pane[data-plan-panel]").forEach(p => p.classList.toggle("active", p.getAttribute("data-plan-panel") === key));
    const raceBar = document.getElementById("raceBar");
    if (raceBar) raceBar.hidden = key !== "strategy" && key !== "fitness";
    return;
  }

  const raceTab = ev.target.closest("[data-race-tab]");
  if (raceTab) {
    selectRace(raceTab.getAttribute("data-race-tab"));
    document.querySelector("[data-race-tab].active")?.focus();  // the tabs were redrawn
    return;
  }

  if (ev.target.closest('[data-action="toggle-race-form"]')) {
    const fw = document.getElementById("planRaceFormWrap");
    if (fw) {
      if (state.editingRaceId) {
        cancelEditRace();
        fw.style.display = "block";
      } else {
        fw.style.display = fw.style.display === "none" ? "block" : "none";
      }
    }
    return;
  }

  const labBtn = ev.target.closest("[data-lab-pane]");
  if (labBtn) {
    const pane = labBtn.getAttribute("data-lab-pane");
    document.querySelectorAll(".lab-rail-btn").forEach(b => b.classList.toggle("active", b === labBtn));
    document.querySelectorAll(".lab-pane[data-lab-panel]").forEach(p => p.classList.toggle("active", p.getAttribute("data-lab-panel") === pane));
    if (pane === "calibration") refreshPlanPreview();
    return;
  }

  const efHit = ev.target.closest("[data-ef-idx]");
  if (efHit) {
    const host = efHit.closest("#efSvgSection");
    if (!host) return;
    host.querySelectorAll(".ef-hit").forEach(g => {
      const isSel = g === efHit;
      const ring = g.querySelector(".ef-ring");
      const dot = g.querySelector(".ef-dot");
      if (ring) ring.style.opacity = isSel ? "1" : "0";
      if (dot) { dot.setAttribute("r", isSel ? "4.8" : "3.2"); dot.setAttribute("fill", isSel ? "var(--s-accent)" : "var(--s-done)"); }
    });
    const setEf = (k, v) => { const el = host.querySelector(`[data-ef-out="${k}"]`); if (el && v != null) el.textContent = v; };
    setEf("date", efHit.getAttribute("data-ef-date"));
    setEf("val", efHit.getAttribute("data-ef-val"));
    setEf("pahr", efHit.getAttribute("data-ef-pahr"));
    setEf("hr", efHit.getAttribute("data-ef-hr"));
    return;
  }

  const logFilterBtn = ev.target.closest("[data-sys-log-filter]");
  if (logFilterBtn) {
    const lvl = logFilterBtn.getAttribute("data-sys-log-filter");
    document.querySelectorAll("[data-sys-log-filter]").forEach(b => b.classList.toggle("active", b === logFilterBtn));
    renderFilteredSystemLogs(lvl);
    return;
  }

  const calCard = ev.target.closest("[data-cal-date]");
  if (calCard) { inspectCalendarDay(calCard.getAttribute("data-cal-date")); return; }
  if (ev.target.closest("[data-cal-week-back]")) { closeCalendarWeek(); return; }
  const calWeek = ev.target.closest("[data-cal-week]");
  if (calWeek) { openCalendarWeek(calWeek.getAttribute("data-cal-week")); return; }
  const fillSwap = ev.target.closest("[data-fill-swap]");
  if (fillSwap) {
    const dStr = fillSwap.getAttribute("data-fill-swap");
    if (isCalendarMobile()) {
      toggleSwapForm(true);
      const aEl = document.getElementById("swapDateA");
      if (aEl) { aEl.value = dStr; aEl.focus(); }
      showToast(`Swap Day A set to ${dStr}. Choose B and click Swap Days.`);
    } else {
      enterDirectSwapMode(dStr);
      showToast(`Swap Day A set to ${dStr}. Click a second day tile to set B.`);
    }
    return;
  }
  const editBtn = ev.target.closest("[data-edit-race]");
  if (editBtn) { editRace(editBtn.getAttribute("data-edit-race")); return; }
  const delBtn = ev.target.closest("[data-del-race]");
  if (delBtn) { deleteRace(delBtn.getAttribute("data-del-race")); return; }
  const gapBtn = ev.target.closest("[data-gap-start]");
  if (gapBtn) {
    dismissGap(gapBtn.getAttribute("data-gap-start"), gapBtn.getAttribute("data-gap-end"), gapBtn.getAttribute("data-gap-type"));
    return;
  }
  const restoreBtn = ev.target.closest("[data-restore-backup]");
  if (restoreBtn) { restoreBackup(restoreBtn.getAttribute("data-restore-backup")); return; }
  const gpxUp = ev.target.closest("[data-upload-gpx]");
  if (gpxUp) { uploadRaceGpx(gpxUp.getAttribute("data-upload-gpx")); return; }
  const swapAltBtn = ev.target.closest("[data-swap-stretch-alt]");
  if (swapAltBtn) {
    ev.preventDefault(); ev.stopPropagation();
    toggleStretchAlt(swapAltBtn.getAttribute("data-swap-stretch-alt"));
    return;
  }
  const gpxClr = ev.target.closest("[data-clear-gpx]");
  if (gpxClr) { clearRaceGpx(gpxClr.getAttribute("data-clear-gpx")); }
});

document.addEventListener("change", (ev) => {
  if (ev.target.matches("[data-cal-wx-toggle]")) {
    setCalendarWeatherOverlay(ev.target.checked);
    return;
  }
  if (ev.target.id === "swapDateA" || ev.target.id === "swapDateB") {
    syncSwapInputsToUi();
    return;
  }
  const shoeSel = ev.target.closest("[data-shoe-role-id]");
  if (shoeSel) updateShoeRole(shoeSel.getAttribute("data-shoe-role-id"), shoeSel.value);
});

document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") triggerFocusSync(); });
window.addEventListener("focus", () => triggerFocusSync());

document.getElementById("modalitySelect")?.addEventListener("change", async (ev) => {
  try {
    await apiFetch("/api/system/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ training_modality: ev.target.value }),
    });
  } catch (err) {
    showToast(`Failed to save modality preference: ${err.message}`, true);
  }
  refreshDashboard();
  if (state.lastCalendarData) refreshCalendar();
});
document.getElementById("plannedSelect")?.addEventListener("change", () => {
  updateOverridePill();
  refreshDashboard();
  if (state.lastCalendarData) refreshCalendar();
});
document.getElementById("indoorTreadmillToggle")?.addEventListener("change", () => {
  updateOverridePill();
  refreshDashboard();
  if (state.lastCalendarData) refreshCalendar();
});

function renderFieldbookMargin(data) {
  const ad = data.adaptation || {};
  const ir = ad.injury_risk || {};
  const stamp = document.getElementById("marginReadinessStamp");
  if (stamp) {
    const statusWord = ad.status === "COMPLETED_TODAY"
      ? "DONE"
      : (ad.severity === 0 ? "GO" : (ad.severity === 1 ? "CAUTION" : "REST"));
    const tone = ad.status === "COMPLETED_TODAY" || ad.severity === 0 ? "go" : (ad.severity === 1 ? "caution" : "rest");
    const riskPct = ir.risk_pct != null ? `${Math.round(Number(ir.risk_pct))}/100 risk` : (ir.band || "Ready");
    stamp.setAttribute("data-tone", tone);
    stamp.innerHTML = `<span class="fb-ms-k">Readiness</span><strong class="fb-ms-v">${escHtml(statusWord)}</strong><small class="fb-ms-s">${escHtml(riskPct)}</small>`;
  }

  const wxNote = document.getElementById("marginWeatherNote");
  const canopyCue = document.getElementById("canopyWeatherCue");
  const dc = data.weather && data.weather.day_curve;
  if (dc && Array.isArray(dc.slots) && dc.slots.length) {
    const sr = Math.floor(dc.sunrise_hour ?? 6);
    const ss = Math.floor(dc.sunset_hour ?? 20);
    const daylight = dc.slots.filter(s => s.hour >= sr && s.hour <= ss - 1);
    let best = null;
    for (let i = 0; i <= daylight.length - 3; i++) {
      const win = daylight.slice(i, i + 3);
      const avg = Math.round(win.reduce((a, b) => a + (b.score ?? 0), 0) / win.length);
      if (!best || avg > best.avg + 1) best = { start: win[0].hour, end: win[win.length - 1].hour + 1, avg };
    }
    const pad = h => `${String(Math.min(24, h)).padStart(2, "0")}:00`;
    const cur = dc.slots.find(s => s.hour === dc.now_hour) || dc.slots[0];
    const winLabel = best ? `${pad(best.start)}–${pad(best.end)}` : (cur ? cur.hour_fmt : "—");
    if (wxNote) {
      wxNote.innerHTML = `<em>Best daylight</em><strong>${escHtml(winLabel)}</strong><span>Now ${Number(cur.wbgt_c ?? cur.temp_c ?? 0).toFixed(1)}&deg;C WBGT &middot; ${escHtml(cur.summary_text || cur.tier || "Check curve")}</span>`;
    }
    if (canopyCue) {
      canopyCue.style.display = "";
      canopyCue.innerHTML = `Best light <strong>${escHtml(winLabel)}</strong> &middot; ${Number(cur.wbgt_c ?? cur.temp_c ?? 0).toFixed(1)}&deg;C WBGT`;
    }
  } else {
    if (wxNote) wxNote.innerHTML = `<em>Best daylight</em><strong>Weather off</strong><span>Enable Open-Meteo in System for live runability.</span>`;
    if (canopyCue) canopyCue.style.display = "none";
  }

  const coachEl = document.getElementById("marginCoachNote");
  if (coachEl) {
    const trig = (Array.isArray(ad.triggers) && ad.triggers[0]) || (ad.selection_rationale && ad.selection_rationale.summary) || "Follow today's effort cues and keep easy days relaxed.";
    coachEl.innerHTML = `<em>Field note</em><span>${escHtml(trig)}</span>`;
  }

  const wp = data.week_progress || (ad && ad.week_progress);
  const wkNote = document.getElementById("marginWeekNote");
  if (wkNote && wp) {
    const done = Number(wp.completed_km || 0).toFixed(1);
    const tgt = Number(wp.target_km || 0).toFixed(0);
    const pct = Math.max(0, Math.min(100, Math.round(Number(wp.pct_complete || 0))));
    wkNote.innerHTML = `<em>Week progress</em><strong>${done} / ${tgt} km (${pct}%)</strong><div class="fb-mini-bar"><i id="marginWeekBar" style="width:${pct}%"></i></div>`;
  }
}

initLabListeners();
initRaceNeed();
initInfoTooltips();
updateOverridePill();
refreshDashboard().then(() => triggerFocusSync());
