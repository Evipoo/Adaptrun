// AdaptRun Engine v5.12.0 — ES Module Entrypoint & Coordinator
import {
  state, FOCUS_SYNC_COOLDOWN_MS, localIsoDate, escHtml, showToast,
  updateActivePreset, updateOverridePill, suggestExpectedRpe,
  renderWeekProgressBar, setChartVisibility, isTreadmillEnabled,
} from "./js/state.js";
import { apiFetch, copySyntax, downloadDbBackup } from "./js/api.js";
import { infoTip, initInfoTooltips } from "./js/glossary.js";
import { renderLoadAndBioCharts, renderMacroChart, renderEfTrend } from "./js/charts.js";
import {
  renderHeroToday, renderOnboardingBanner, renderLastExecutionStrip, renderRaceWeekCountdown, renderWeeklyReview, openRpeForDate,
  pushTodayToIntervals, recordTodayRx, moveTodayToTomorrow, enableTreadmillQuick, applyQualityTssModifier, clearQualityTssModifier,
  logRpeFeedback, saveStateTag, clearRtrGateEarly, restoreRtrGate,
} from "./js/today.js";
import {
  setCalendarWeeks, renderCalendar, renderWeatherForecastStrip, inspectCalendarDay, closeCalendarDayDetail,
  refreshCalendar, swapScheduleDays, clearDateOverrides,
  initCalendarLayout, setCalendarMobileMode, toggleSwapForm, openCalendarWeek, closeCalendarWeek, isCalendarMobile,
} from "./js/calendar.js";
import {
  renderWeeklyConfig, onDowRoleChange, onDowMaxChange, saveWeeklySchedule,
  renderSchedule, inspectWeek, renderRacePredictions, renderRaceDayProjection,
  renderRacePacingPlan, uploadRaceGpx, clearRaceGpx, printRacePaceBand,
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
  saveCalibration, applySuggestedFloors, applyRecommendedThresholds, initLabListeners, updateRiskToleranceHint,
} from "./js/lab.js";
import {
  renderLabHrZonesSection, renderCalibrationPromptBanner,
  applyZoneProposal, dismissZoneProposal, syncZonesToIntervals,
  logHrTestAnchor, deleteHrTestAnchor,
  scheduleCalibrationTest, cancelCalibrationTest, dismissCalibrationPrompt,
} from "./js/hr_zones.js";
import {
  renderShoeMileage, updateShoeRole, renderBackupStatus, restoreBackup, importDbBackup,
  refreshSystemLogs, saveSystemSettings, testWebhook, testWeeklyDigest, runSyncNow, triggerBackupNow,
  testIntervals, syncIntervals, uploadPatchCsv, uploadActivitiesCsv,
  dismissGap, dismissAllGaps,
} from "./js/system.js";

// Register PWA Service Worker
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  });
}

// Initialize date defaults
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

let dashReqSeq = 0;

async function refreshDashboard() {
  const reqId = ++dashReqSeq;
  const modality = document.getElementById("modalitySelect").value;
  const planned = document.getElementById("plannedSelect").value;
  const tm = isTreadmillEnabled() ? "true" : "false";
  let data;
  try {
    data = await apiFetch(`/api/dashboard?planned_type=${planned}&modality=${modality}&days=${state.currentDays}&horizon_weeks=${state.currentHorizon}&indoor_treadmill=${tm}`);
  } catch (err) {
    if (reqId !== dashReqSeq) return;
    const errTarget = document.getElementById("heroTodayBody") || document.getElementById("heroTodayCard");
    if (errTarget) errTarget.innerHTML = `
      <div class="empty-state"><strong>Unable to load Today's Plan</strong>${escHtml(err.message)}. Check Sync, Data &amp; System or sync your data.</div>
    `;
    const kpiEl = document.getElementById("kpiGrid");
    if (kpiEl) kpiEl.innerHTML = `<div class="empty-state" style="grid-column:1/-1;"><strong>Metrics unavailable</strong>${escHtml(err.message)}</div>`;
    const schedEl = document.getElementById("scheduleGrid");
    if (schedEl) schedEl.innerHTML = `<div class="empty-state" style="grid-column:1/-1;"><strong>14-day schedule unavailable</strong>Waiting for backend data.</div>`;
    setChartVisibility("loadChart", "loadChartEmpty", false, "<strong>Chart unavailable</strong>Waiting for backend data.");
    setChartVisibility("bioChart", "bioChartEmpty", false, "<strong>Chart unavailable</strong>Waiting for backend data.");
    setChartVisibility("macroChart", "macroChartEmpty", false, "<strong>Chart unavailable</strong>Waiting for backend data.");
    return;
  }
  if (reqId !== dashReqSeq) return;

  const l = data.latest;
  state.latestActual = l;
  state.lastPeriodization = data.periodization;

  document.getElementById("phaseBadge").innerText = `Phase: ${data.periodization.active_phase}`;
  const gapBadge = document.getElementById("gapBadge");
  gapBadge.innerText = data.gaps.length ? `⚠ ${data.gaps.length} Gaps` : "✓ Clean";
  gapBadge.className = `badge ${data.gaps.length ? "amber" : "green"}`;

  if (data.system) {
    state.hasIntervalsApiKey = !!data.system.intervals_api_key_set;
    const setIfIdle = (id, val, isCheck = false) => {
      const el = document.getElementById(id);
      if (!el || document.activeElement === el) return;
      if (isCheck) el.checked = !!val;
      else el.value = val;
    };
    if (!state.modalityHydrated && data.system.training_modality) {
      const modEl = document.getElementById("modalitySelect");
      const persistedMod = data.system.training_modality;
      state.modalityHydrated = true;
      if (modEl && modEl.value !== persistedMod) {
        modEl.value = persistedMod;
        return refreshDashboard();
      }
    }
    setIfIdle("sysAthleteId", data.system.intervals_athlete_id || "");
    setIfIdle("sysSyncHour", data.system.auto_sync_hour ?? 5);
    setIfIdle("sysWeatherEnabled", data.system.weather_enabled, true);
    setIfIdle("sysLat", data.system.weather_lat ?? 0);
    setIfIdle("sysLon", data.system.weather_lon ?? 0);
    setIfIdle("sysHeatThresh", data.system.heat_hr_fallback_threshold_c ?? 45);
    setIfIdle("sysRunHour", data.system.preferred_run_hour ?? 6);
    setIfIdle("sysPushHorizon", String(data.system.push_horizon_days ?? 1));
    setIfIdle("sysSyncRaces", data.system.sync_intervals_races, true);
    setIfIdle("sysFuelingCues", data.system.enable_fueling_cues, true);
    setIfIdle("sysShoeAlerts", data.system.enable_shoe_alerts, true);
    setIfIdle("sysComplianceWarnOnly", data.system.compliance_throttle_warn_only, true);
    setIfIdle("sysShoeAlertKm", data.system.shoe_alert_km ?? 600);
    setIfIdle("sysBodyWeightKg", data.system.body_weight_kg ?? 70);
    setIfIdle("sysMaxWeeklyRunHours", data.system.max_weekly_run_hours ?? "");
    setIfIdle("sysWeeklyDigest", data.system.enable_weekly_digest_webhook, true);
    renderBackupStatus(data.system.backup_status);
    document.getElementById("sysApiKey").placeholder = data.system.intervals_api_key_set
      ? "Saved in SQLite (leave blank to keep)"
      : "Enter Intervals.icu API Key";
    const whEl = document.getElementById("sysWebhookUrl");
    if (whEl) {
      whEl.placeholder = data.system.notification_webhook_set
        ? "Saved in SQLite (leave blank to keep)"
        : "https://ntfy.sh/your-topic (optional)";
    }
    const credSum = document.getElementById("syncCredsSummary");
    if (credSum) {
      const aidDisp = data.system.intervals_athlete_id || "0 (auto)";
      credSum.innerHTML = data.system.intervals_api_key_set
        ? `Connected Athlete: <strong>${escHtml(aidDisp)}</strong> &bull; API Key saved in Settings`
        : `Connected Athlete: <strong>Not configured</strong> &mdash; save your Athlete ID &amp; API Key in Settings below.`;
    }
    const repEl = document.getElementById("icuReplaceSeed");
    if (repEl) repEl.checked = !!data.system.has_only_seed_data;
  }

  const sc = data.scheduler;
  document.getElementById("schedBadge").innerText = sc.running ? `Sync ${String(sc.auto_sync_hour).padStart(2, "0")}:00` : "Sync Off";

  const deloadEl = document.getElementById("deloadBanner");
  if (data.adaptive_deload && data.adaptive_deload.recommended) {
    deloadEl.style.display = "block";
    const r7 = data.adaptive_deload.rolling_7d_risk_pct != null ? ` • 7d Avg Risk ${data.adaptive_deload.rolling_7d_risk_pct}% vs ${Math.round(data.adaptive_deload.caution_threshold_pct ?? 30)}%` : "";
    deloadEl.innerHTML = `<strong>⚠ Adaptive Deload Recommended (${data.adaptive_deload.consecutive_strain_days} consecutive elevated days${r7}):</strong> ${escHtml(data.adaptive_deload.reasons.join(" • "))}. Consider cutting volume 25–35% this week.`;
  } else {
    deloadEl.style.display = "none";
  }

  if (data.thresholds) {
    const btTolEl = document.getElementById("btRiskTolerance");
    if (btTolEl) btTolEl.value = data.thresholds.risk_tolerance || (data.calibration && data.calibration.risk_tolerance) || "NORMAL";
    document.getElementById("btHrvZ").value = data.thresholds.hrv_z_downgrade;
    document.getElementById("btHrvCv").value = data.thresholds.hrv_cv_alert;
    const btRhrEl = document.getElementById("btRhrZ");
    if (btRhrEl) btRhrEl.value = data.thresholds.rhr_z_alert ?? 1.5;
    document.getElementById("btAcwr").value = data.thresholds.acwr_caution;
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

  const pahrDisplay = l.pa_hr_valid_pct != null ? `${l.pa_hr_valid_pct}%` : "Gated";
  const vert7 = Math.round(l.vert_7d_m || 0);
  const loss7 = Math.round(l.loss_7d_m || 0);
  const acwrCaut = Number((data.thresholds && data.thresholds.acwr_caution) ?? 1.35);
  const acwrDang = Number((data.thresholds && data.thresholds.acwr_danger) ?? 1.50);
  const sysVal = Number(l.sys_acwr ?? 1.0);
  const mechVal = Number(l.mech_acwr ?? 1.0);
  const tsbVal = Number(l.tsb ?? 0);
  const hrvZVal = Number(l.hrv_z ?? 0);
  const sleepVal = l.sleep_hours != null ? Number(l.sleep_hours) : null;

  const tsbTone = tsbVal >= -15 ? "kpi-ok" : (tsbVal >= -28 ? "kpi-warn" : "kpi-bad");
  const sysTone = sysVal >= acwrDang ? "kpi-bad" : (sysVal >= acwrCaut ? "kpi-warn" : "kpi-ok");
  const mechTone = mechVal >= acwrDang ? "kpi-bad" : (mechVal >= acwrCaut ? "kpi-warn" : "kpi-ok");
  const bioTone = (hrvZVal <= -1.8 || (sleepVal != null && sleepVal < 5.5)) ? "kpi-bad" : ((hrvZVal <= -1.1 || (sleepVal != null && sleepVal < 6.5)) ? "kpi-warn" : "kpi-ok");

  const renderArcDial = (val, min, max, sweetLo, sweetHi, tone, tagTxt) => {
    const r = 30;
    const cx = 42, cy = 40;
    const semi = Math.PI * r; // ~94.25
    const clamp01 = (x) => Math.max(0.02, Math.min(0.98, (x - min) / Math.max(0.001, max - min)));
    const fVal = clamp01(val);
    const fLo = clamp01(sweetLo);
    const fHi = clamp01(sweetHi);
    const sweetLen = Math.max(4, (fHi - fLo) * semi);
    const sweetOff = -fLo * semi;
    const valLen = fVal * semi;
    const theta = Math.PI * (1 - fVal);
    const nx = (cx + r * Math.cos(theta)).toFixed(1);
    const ny = (cy - r * Math.sin(theta)).toFixed(1);
    return `
      <div class="kpi-dial ${tone}" aria-hidden="true">
        <svg viewBox="0 0 84 48">
          <path class="kd-track" d="M 12 40 A 30 30 0 0 1 72 40"></path>
          <path class="kd-sweet" d="M 12 40 A 30 30 0 0 1 72 40" stroke-dasharray="${sweetLen.toFixed(1)} 200" stroke-dashoffset="${sweetOff.toFixed(1)}"></path>
          <path class="kd-fill" d="M 12 40 A 30 30 0 0 1 72 40" stroke-dasharray="${valLen.toFixed(1)} 200"></path>
          <circle class="kd-dot" cx="${nx}" cy="${ny}" r="3.6"></circle>
        </svg>
        <span class="kd-tag mono">${escHtml(tagTxt)}</span>
      </div>
    `;
  };

  document.getElementById("kpiGrid").innerHTML = `
    <div class="card kpi-card ${tsbTone}" style="--card-i:0;">
      <div class="kpi-head-row">
        <div>
          <div class="kpi-label">Fitness / Fatigue / Form ${infoTip("ctl", "Explain Fitness (CTL)")}</div>
          <div class="kpi-val">${l.ctl} <span class="kpi-sep">/</span> ${l.atl} <span class="kpi-sep">/</span> ${l.tsb}</div>
        </div>
        ${renderArcDial(tsbVal, -35, 25, -15, 12, tsbTone, `TSB ${tsbVal >= 0 ? "+" : ""}${tsbVal}`)}
      </div>
      <div class="kpi-sub">CTL ${infoTip("ctl")} / ATL ${infoTip("atl")} / TSB ${infoTip("tsb")} (Run + Ride + Strength)</div>
    </div>
    <div class="card kpi-card ${sysTone}" style="--card-i:1;">
      <div class="kpi-head-row">
        <div>
          <div class="kpi-label">Cardio Load Ratio (ACWR) ${infoTip("sys_acwr")}</div>
          <div class="kpi-val">${l.sys_acwr}</div>
        </div>
        ${renderArcDial(sysVal, 0.4, 1.8, 0.8, acwrCaut, sysTone, "ACWR")}
      </div>
      <div class="kpi-sub">Floor${infoTip("acwr_floor")}: ${l.sys_floor_active ? "ACTIVE" : "OFF"} &bull; 7d CTL Ramp: ${l.ctl_ramp_7d}</div>
    </div>
    <div class="card kpi-card ${mechTone}" style="--card-i:2;">
      <div class="kpi-head-row">
        <div>
          <div class="kpi-label">Leg Impact Ratio ${infoTip("mech_acwr")}</div>
          <div class="kpi-val">${l.mech_acwr}</div>
        </div>
        ${renderArcDial(mechVal, 0.4, 1.8, 0.8, acwrCaut, mechTone, "IMPACT")}
      </div>
      <div class="kpi-sub">7d: ${l.vol_7d_km} km &bull; +${vert7}m / -${loss7}m &bull; Loss: ${l.loss_acwr ?? "-"}</div>
    </div>
    <div class="card kpi-card ${bioTone}" style="--card-i:3;">
      <div class="kpi-head-row">
        <div>
          <div class="kpi-label">HRV Z ${infoTip("hrv_z")} / CV% ${infoTip("hrv_cv")} / Sleep</div>
          <div class="kpi-val">${l.hrv_z} <span class="kpi-sep">/</span> ${l.hrv_cv}%</div>
        </div>
        ${renderArcDial(sleepVal != null ? sleepVal : 7.0, 4.0, 9.5, 7.0, 9.0, bioTone, sleepVal != null ? `${sleepVal}h` : "SLEEP")}
      </div>
      <div class="kpi-sub">RHR Z${infoTip("rhr_z")}: ${l.rhr_z} &bull; Sleep: ${l.sleep_hours ?? "-"}h &bull; Pa:Hr${infoTip("pahr")}: ${pahrDisplay}</div>
    </div>
  `;

  renderOnboardingBanner(data.system, data.races, data.weekly_config && data.weekly_config.day_constraints);
  renderRaceWeekCountdown(data.race_week_countdown);
  renderCalibrationPromptBanner(data.calibration_prompt);
  renderHeroToday(data.adaptation, data.scheduler, data.system, data.shoe_mileage, data.recommended_shoe, data.weather, data.heat_acclimation, data.active_quality_tss_modifier);
  renderLastExecutionStrip(data.last_execution, data.active_quality_tss_modifier);
  renderWeeklyReview(data.weekly_review);
  renderWeatherForecastStrip((data.weather && Array.isArray(data.weather.forecast_5d)) ? data.weather.forecast_5d : []);
  updateActivePreset("data-viewport", state.currentDays);
  updateActivePreset("data-horizon", state.currentHorizon);
  const wpHtml = renderWeekProgressBar(data.week_progress || (data.state_vector && data.state_vector.week_progress));
  const tWp = document.getElementById("todayWeekProgress"); if (tWp) tWp.innerHTML = wpHtml;
  const pWp = document.getElementById("planWeekProgress"); if (pWp) pWp.innerHTML = wpHtml;
  const ptEl = document.getElementById("planThrottleBanner");
  if (ptEl) {
    if (data.adherence && (data.adherence.compliance_throttle || data.adherence.compliance_warning) && data.adherence.coaching_cue) {
      ptEl.style.display = "block";
      ptEl.innerHTML = `<strong>⚠ ${escHtml(data.adherence.coaching_cue)}</strong>`;
    } else {
      ptEl.style.display = "none";
    }
  }
  renderSandboxAdaptation(data.adaptation);
  renderWeeklyConfig(data.weekly_config);
  renderSchedule(data.schedule_14d);
  renderRacePredictions(data.race_predictions);
  renderRaceDayProjection(data.race_day_projection);
  renderRacePacingPlan(data.race_pacing_plan, data.race_split_band);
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

  state.lastDashboardData = data;
  renderLoadAndBioCharts(data);
  renderEfTrend(data.ef_trend, data.series || []);

  const pWeeks = (data.periodization && data.periodization.weeks) ? data.periodization.weeks : [];
  const mmEl = document.getElementById("macroMetaLine");
  if (mmEl && data.periodization) {
    const anchorTag = data.periodization.starting_anchor_source === "MANUAL_OVERRIDE"
      ? ' <span class="badge blue">Manual</span>'
      : data.periodization.starting_anchor_source === "SINGLE_WEEK_RETURN"
        ? ' <span class="badge amber" title="Single missed week detected: Week 1 anchored at 85% of pre-break volume, restoring 100% in Week 2">Return Step-In</span>'
        : "";
    const timeCapTag = data.periodization.time_ceiling_capped && data.periodization.max_weekly_run_hours
      ? ` &bull; <span class="badge blue" title="${escHtml(data.periodization.time_ceiling_note || "")}">Time Cap: ${data.periodization.max_weekly_run_hours}h/wk (${data.periodization.weekly_time_budget_km ?? "-"} km)</span>`
      : "";
    mmEl.innerHTML = `Anchored to <strong>${data.periodization.starting_weekly_km ?? "-"} km/wk</strong>${anchorTag}${data.periodization.historical_peak_km ? ` (365d Best: ${data.periodization.historical_peak_km} km/wk)` : ""} &bull; Peak Projected: <strong>${data.periodization.peak_projected_km ?? "-"} km/wk</strong>${data.periodization.peak_projected_vert_m ? ` &bull; Peak Vert: <strong>+${data.periodization.peak_projected_vert_m}m/wk</strong>` : ""} &bull; Ramp Cap: <strong>+${data.periodization.effective_ramp_cap_pct ?? 8}%/wk</strong> (CTL${infoTip("ctl")} +${data.periodization.max_ctl_ramp_per_week ?? 6}/wk) &bull; Load Cost: <strong>${data.periodization.tss_per_km ?? 6.8} rTSS/km</strong>${infoTip("rtss")}${timeCapTag}${data.periodization.compliance_throttle ? ' &bull; <span class="badge amber">Ramp Held (Throttle)</span>' : ""}`;
  }
  const feasEl = document.getElementById("macroFeasibilityBanner");
  if (feasEl && data.periodization && data.periodization.peak_feasibility) {
    const pf = data.periodization.peak_feasibility;
    const msgs = [];
    if (!pf.feasible && pf.warning) msgs.push(`<strong>⚠ Goal Peak Feasibility:</strong> ${escHtml(pf.warning)}`);
    if (pf.override_guardrail_note) msgs.push(`<strong>Note:</strong> ${escHtml(pf.override_guardrail_note)}`);
    if (msgs.length) {
      feasEl.style.display = "block";
      feasEl.innerHTML = msgs.join("<br/>");
    } else {
      feasEl.style.display = "none";
    }
  }
  renderMacroChart(data, inspectWeek);
  if (pWeeks.length) {
    document.getElementById("weekStrip").innerHTML = pWeeks.map((w, i) => `
      <div class="week-tile" onclick="inspectWeek(${i})">
        <strong>W${w.week_num}</strong> <span class="kpi-sub">${w.start_date.slice(5)}</span><br/>
        <div style="color:var(--text-soft);font-weight:600;">${escHtml(w.phase)}</div>
        <div>${w.target_km} km</div>
      </div>
    `).join("");
    inspectWeek(0);
  }

  state.lastRaces = data.races || [];
  const raceCountBadge = document.getElementById("planRaceCountBadge");
  if (raceCountBadge) {
    const n = state.lastRaces.length;
    raceCountBadge.textContent = n === 0 ? "0 races — add a goal" : `${n} race${n === 1 ? "" : "s"}`;
  }
  document.getElementById("racesTable").innerHTML = state.lastRaces.length ? `
    <tr><th>Priority</th><th>Race</th><th>Date</th><th>Dist / Vert</th><th>Peak km/wk</th><th>Terrain</th><th></th></tr>
    ${state.lastRaces.map(r => `<tr><td><span class="badge ${r.priority === "A" ? "purple" : "blue"}">${escHtml(r.priority)}</span>${r.is_qualifier ? ' <span class="badge amber">Qualifier</span>' : ""}</td><td>${escHtml(r.name)}</td><td class="mono">${escHtml(r.race_date)}</td><td>${r.distance_km} km${(r.elevation_gain_m || r.elevation_loss_m) ? ` (+${Math.round(r.elevation_gain_m || 0)}m / -${Math.round(r.elevation_loss_m ?? r.elevation_gain_m ?? 0)}m)` : ""}</td><td>${r.target_peak_km ? `${r.target_peak_km} km` : "Auto"}</td><td><span class="badge ${(r.terrain || "ROAD") === "TRAIL" ? "amber" : "blue"}">${escHtml(r.terrain || "ROAD")}</span></td><td style="white-space:nowrap;display:flex;gap:6px;"><button type="button" class="secondary sm" data-edit-race="${escHtml(r.race_id)}">Edit</button><button type="button" class="danger sm" data-del-race="${escHtml(r.race_id)}">Delete</button></td></tr>`).join("")}
  ` : `<tr><td colspan="7"><div class="empty-state"><strong>No race goals added</strong>Add an A, B, or C race above to build your macrocycle.</div></td></tr>`;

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
  const ctlRampVal = c.max_ctl_ramp_per_week ?? 6.0;
  const ctlRampEl = document.getElementById("calCtlRamp");
  if (ctlRampEl) { ctlRampEl.value = ctlRampVal; document.getElementById("calCtlRampVal").innerText = `+${Number(ctlRampVal).toFixed(1)}/wk`; }
  const startOvEl = document.getElementById("calStartKmOverride");
  if (startOvEl) startOvEl.value = c.starting_weekly_km_override ?? 0;
  document.getElementById("calSleepMin").value = c.sleep_downgrade_hours; document.getElementById("calSleepMinVal").innerText = `${c.sleep_downgrade_hours}h`;
  const calTolEl = document.getElementById("calRiskTolerance");
  if (calTolEl) {
    calTolEl.value = c.risk_tolerance || "NORMAL";
    updateRiskToleranceHint();
  }
  const calAutoAssEl = document.getElementById("calAutoAssessments");
  if (calAutoAssEl) calAutoAssEl.checked = c.auto_schedule_assessments !== false;
  state.lastCalibrationSuggestions = data.calibration_suggestions || null;
  const csBox = document.getElementById("calSuggestionsBox");
  if (csBox) {
    const cs = state.lastCalibrationSuggestions;
    if (cs && cs.available) {
      csBox.style.display = "block";
      const parts = [];
      if (cs.sys_floor_deviates || cs.mech_floor_deviates) {
        parts.push(`Floors ${cs.suggested_metabolic_chronic_floor}/${cs.suggested_mechanical_chronic_floor}`);
      }
      if (cs.ctl_ramp_deviates) {
        parts.push(`Ramp +${Number(cs.suggested_max_ctl_ramp_per_week).toFixed(1)}/wk`);
      }
      const applyBtnHtml = cs.has_suggestions
        ? `<button type="button" class="secondary sm" onclick="applySuggestedFloors()">Apply N=1 Suggestions (${parts.join(" &bull; ")})</button>`
        : `<span class="badge green">Calibrated to your N=1 history</span>`;
      csBox.innerHTML = `
        <strong>N=1 Personal Calibration (${cs.healthy_days_analyzed} injury-free days)</strong>
        <div class="kpi-sub" style="margin-top:3px;">Based on your last 90 injury-free days (median CTL ${cs.median_90d_ctl ?? "-"}, median impact ${cs.median_90d_mech_load ?? "-"}).</div>
        <ul style="margin:6px 0 8px;padding-left:18px;">${(cs.notes || []).map(n => `<li>${escHtml(n)}</li>`).join("")}</ul>
        ${applyBtnHtml}
      `;
    } else if (cs && cs.notes && cs.notes.length) {
      csBox.style.display = "block";
      csBox.innerHTML = `<span class="kpi-sub">${escHtml(cs.notes[0])}</span>`;
    } else {
      csBox.style.display = "none";
    }
  }

  renderLabHrZonesSection(data.zones, modality, data.state_vector, l, data.system);

  document.getElementById("gapsContainer").innerHTML = data.gaps.length
    ? `
      <div class="gaps-summary-bar">
        <div><span class="badge amber">${data.gaps.length} Gap${data.gaps.length === 1 ? "" : "s"}</span> <span class="kpi-sub">Untagged missing biometric/activity windows</span></div>
        <button type="button" class="secondary sm" onclick="dismissAllGaps()">Dismiss All as Unavailable</button>
      </div>
      <details>
        <summary style="cursor:pointer;font-size:0.8rem;color:var(--accent);font-weight:600;">Inspect &amp; dismiss individual gaps (${data.gaps.length})</summary>
        <div class="gaps-scroll-list">
          ${data.gaps.map(g => `
            <div class="gap-row-item">
              <div><span class="badge amber">${escHtml(g.type)}</span> <strong>${escHtml(g.start_date)} &rarr; ${escHtml(g.end_date)}</strong> (${g.days}d)</div>
              <button type="button" class="secondary sm" data-gap-start="${escHtml(g.start_date)}" data-gap-end="${escHtml(g.end_date)}" data-gap-type="${escHtml(g.type)}">Ignore (No Data)</button>
            </div>
          `).join("")}
        </div>
      </details>
    `
    : `<span class="badge green">CLEAN</span> No untagged biometric or activity gaps detected.`;

  const comp = data.compliance || { audit: [] };
  const compBadge = document.getElementById("compSummaryBadge");
  if (compBadge) compBadge.innerText = comp.avg_score_14d !== null && comp.avg_score_14d !== undefined ? `14d Avg: ${comp.avg_score_14d}% • ${comp.auto_failed_count} Auto-Fails` : "No Prescriptions Recorded Yet";
  document.getElementById("complianceTable").innerHTML = comp.audit.length ? `
    <tr><th>Date</th><th>Score</th><th>Status</th><th>Auto-Fail</th><th>Compliance Reasons</th></tr>
    ${comp.audit.map(cRow => `<tr><td class="mono">${cRow.date}</td><td><strong>${cRow.compliance_score}%</strong></td><td><span class="badge ${cRow.auto_failed_workout ? "red" : (cRow.compliance_score >= 80 ? "green" : "amber")}">${cRow.status}</span></td><td>${cRow.auto_failed_workout ? "YES" : "NO"}</td><td class="kpi-sub">${escHtml((cRow.reasons || []).join(" "))}</td></tr>`).join("")}
  ` : `<tr><td colspan="5"><div class="empty-state"><strong>No scored prescriptions yet</strong>Push today's workout to Intervals.icu or click "Lock Prescription" on the Today tab to start automated compliance tracking.</div></td></tr>`;

  document.getElementById("sanitizerTable").innerHTML = data.sanitizer_audit.length ? `
    <tr><th>Date</th><th>Sport</th><th>Activity</th><th>Raw &rarr; Sanitized TSS</th><th>Mech Load</th><th>Sanitizer Notes</th></tr>
    ${data.sanitizer_audit.map(a => `<tr><td class="mono">${escHtml(a.activity_date)}</td><td>${escHtml(a.sport_type)}</td><td>${escHtml(a.name)}</td><td>${a.raw_tss ?? "-"} &rarr; <strong>${a.sanitized_tss}</strong></td><td>${a.mechanical_load}</td><td class="kpi-sub">${escHtml((a.sanitizer_notes || []).join(" "))}</td></tr>`).join("")}
  ` : `<tr><td colspan="6"><div class="empty-state"><strong>No sanitizer flags</strong>All recent activities passed HR cadence-lock, GPS speed, and Pa:Hr checks cleanly.</div></td></tr>`;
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
      const note = res.new_activities > 0
        ? `Synced ${res.new_activities} new activity from Intervals.icu.`
        : "Synced latest activity & wellness updates from Intervals.icu.";
      showToast(note);
    }
  } catch (_) {
    // Silent fail on background focus sync
  } finally {
    state.focusSyncInFlight = false;
  }
}

// Register shared callbacks for sub-modules
state.onRefreshDashboard = async () => {
  await refreshDashboard();
  const calPanel = document.getElementById("calendar");
  if (calPanel && calPanel.classList.contains("active")) {
    refreshCalendar();
  } else {
    state.lastCalendarData = null;
  }
};
state.onRefreshCalendar = refreshCalendar;
state.onRefreshSystemLogs = refreshSystemLogs;

// Bind global handlers for HTML inline attributes
Object.assign(window, {
  switchTab,
  setViewport,
  setHorizon,
  setCalendarWeeks,
  setCalendarMobileMode,
  toggleSwapForm,
  refreshCalendar,
  inspectCalendarDay,
  closeCalendarDayDetail,
  swapScheduleDays,
  clearDateOverrides,
  copySyntax,
  downloadDbBackup,
  switchTab,
  pushTodayToIntervals,
  recordTodayRx,
  moveTodayToTomorrow,
  enableTreadmillQuick,
  applyQualityTssModifier,
  clearQualityTssModifier,
  openRpeForDate,
  logRpeFeedback,
  saveStateTag,
  clearRtrGateEarly,
  restoreRtrGate,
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

// Wire navigation, delegated clicks, cursor rim-glow, and reactive inputs
document.querySelectorAll(".tab-btn").forEach(btn => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

// Subtle cursor-tracking spotlight on cards (desktop fine pointers only, rAF-throttled)
if (window.matchMedia && window.matchMedia("(pointer: fine) and (prefers-reduced-motion: no-preference)").matches) {
  let glowRaf = 0;
  let lastEv = null;
  document.addEventListener("pointermove", (ev) => {
    lastEv = ev;
    if (glowRaf) return;
    glowRaf = window.requestAnimationFrame(() => {
      glowRaf = 0;
      const e = lastEv;
      if (!e || !e.target || typeof e.target.closest !== "function") return;
      const card = e.target.closest(".card, .hero-card, .stretch-card, .cal-day-card");
      if (!card) return;
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${Math.round(e.clientX - rect.left)}px`);
      card.style.setProperty("--my", `${Math.round(e.clientY - rect.top)}px`);
    });
  }, { passive: true });
}

document.addEventListener("click", (ev) => {
  const calCard = ev.target.closest("[data-cal-date]");
  if (calCard) {
    inspectCalendarDay(calCard.getAttribute("data-cal-date"));
    return;
  }
  if (ev.target.closest("[data-cal-week-back]")) {
    closeCalendarWeek();
    return;
  }
  const calWeek = ev.target.closest("[data-cal-week]");
  if (calWeek) {
    openCalendarWeek(calWeek.getAttribute("data-cal-week"));
    return;
  }
  const fillSwap = ev.target.closest("[data-fill-swap]");
  if (fillSwap) {
    const dStr = fillSwap.getAttribute("data-fill-swap");
    if (isCalendarMobile()) toggleSwapForm(true);
    const aEl = document.getElementById("swapDateA");
    if (aEl) { aEl.value = dStr; aEl.focus(); }
    showToast(`Swap Date A set to ${dStr}. Choose Swap With (B) and click Swap Days.`);
    return;
  }
  const editBtn = ev.target.closest("[data-edit-race]");
  if (editBtn) {
    editRace(editBtn.getAttribute("data-edit-race"));
    return;
  }
  const delBtn = ev.target.closest("[data-del-race]");
  if (delBtn) {
    deleteRace(delBtn.getAttribute("data-del-race"));
    return;
  }
  const gapBtn = ev.target.closest("[data-gap-start]");
  if (gapBtn) {
    dismissGap(
      gapBtn.getAttribute("data-gap-start"),
      gapBtn.getAttribute("data-gap-end"),
      gapBtn.getAttribute("data-gap-type"),
    );
    return;
  }
  const restoreBtn = ev.target.closest("[data-restore-backup]");
  if (restoreBtn) {
    restoreBackup(restoreBtn.getAttribute("data-restore-backup"));
    return;
  }
  const gpxUp = ev.target.closest("[data-upload-gpx]");
  if (gpxUp) {
    uploadRaceGpx(gpxUp.getAttribute("data-upload-gpx"));
    return;
  }
  const swapAltBtn = ev.target.closest("[data-swap-stretch-alt]");
  if (swapAltBtn) {
    ev.preventDefault();
    ev.stopPropagation();
    toggleStretchAlt(swapAltBtn.getAttribute("data-swap-stretch-alt"));
    return;
  }
  const gpxClr = ev.target.closest("[data-clear-gpx]");
  if (gpxClr) {
    clearRaceGpx(gpxClr.getAttribute("data-clear-gpx"));
  }
});

document.addEventListener("change", (ev) => {
  const shoeSel = ev.target.closest("[data-shoe-role-id]");
  if (shoeSel) {
    updateShoeRole(shoeSel.getAttribute("data-shoe-role-id"), shoeSel.value);
  }
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") triggerFocusSync();
});
window.addEventListener("focus", () => triggerFocusSync());

document.getElementById("modalitySelect").addEventListener("change", async (ev) => {
  const newMod = ev.target.value;
  try {
    await apiFetch("/api/system/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ training_modality: newMod }),
    });
  } catch (err) {
    showToast(`Failed to save modality preference: ${err.message}`, true);
  }
  refreshDashboard();
  if (state.lastCalendarData) refreshCalendar();
});
document.getElementById("plannedSelect").addEventListener("change", () => {
  updateOverridePill();
  refreshDashboard();
  if (state.lastCalendarData) refreshCalendar();
});
const tmToggle = document.getElementById("indoorTreadmillToggle");
if (tmToggle) {
  tmToggle.addEventListener("change", () => {
    updateOverridePill();
    refreshDashboard();
    if (state.lastCalendarData) refreshCalendar();
  });
}

const todayChartsDrawer = document.getElementById("todayChartsDrawer");
if (todayChartsDrawer) {
  todayChartsDrawer.addEventListener("toggle", () => {
    if (!todayChartsDrawer.open) return;
    requestAnimationFrame(() => {
      const loadCanvas = document.getElementById("loadChart");
      const bioCanvas = document.getElementById("bioChart");
      const needsRerender = (!state.loadChart || !state.bioChart || (loadCanvas && loadCanvas.clientWidth === 0) || (bioCanvas && bioCanvas.clientWidth === 0));
      if (needsRerender && state.lastDashboardData) {
        renderLoadAndBioCharts(state.lastDashboardData);
      } else {
        if (state.loadChart) state.loadChart.resize();
        if (state.bioChart) state.bioChart.resize();
      }
    });
  });
}

initLabListeners();
initInfoTooltips();
updateOverridePill();
refreshDashboard().then(() => triggerFocusSync());
