import { state, escHtml, showToast, withBusyButton, isTreadmillEnabled } from "./state.js";
import { apiFetch } from "./api.js";
import { statusMeta, renderWorkoutStepBar } from "./today.js";
import { infoTip } from "./glossary.js";

let simDebounceTimer = null;

export function renderPhase3Diagnostics(bp, ar, pm, zones) {
  const el = document.getElementById("phase3DiagnosticsContent");
  if (!el) return;
  const bKey = (bp && bp.bottleneck) || "INSUFFICIENT_DATA";
  const bLabel = (bp && bp.label) || "Insufficient Data";
  const bCls = bKey === "ENDURANCE_LIMITED" ? "amber" : (bKey === "SPEED_LIMITED" ? "blue" : (bKey === "BALANCED" ? "green" : "purple"));
  const bReasons = (bp && Array.isArray(bp.reasons) && bp.reasons.length) ? bp.reasons.join(" • ") : "";

  const shortAge = ar && ar.short_age_days != null ? `${ar.short_age_days}d` : "None";
  const longAge = ar && ar.long_age_days != null ? `${ar.long_age_days}d` : "None";
  const sCls = ar && ar.short_stale ? "amber" : "green";
  const lCls = ar && ar.long_stale ? "amber" : "green";
  const arStatus = !ar ? "" : (ar.due ? `<span class="badge amber">Due: ${escHtml(ar.recommended_type === "ASSESSMENT_6M_MAS" ? "6m MAS" : "3.2k CS")}</span>` : (!ar.auto_enabled ? `<span class="badge purple">Auto-off</span>` : `<span class="badge green">${escHtml(ar.blocked_reason || "Fresh")}</span>`));
  const dpTxt = zones && zones.cs_model === "HYPERBOLIC_2P" && zones.d_prime_m != null ? `D' ${Math.round(zones.d_prime_m)}m` : "D' Uncalibrated";

  const fams = (pm && pm.families) || {};
  const famLabels = { THRESHOLD: "THR", VO2MAX: "VO2", TEMPO_Z3: "TMP", HILL_REPS: "HILL" };
  const famPills = Object.keys(famLabels).map(k => {
    const f = fams[k] || { status: "BASELINE", scale: 1.0 };
    const st = String(f.status || "BASELINE").toUpperCase();
    const cls = st === "STEP_UP" ? "green" : (st === "CONSOLIDATE" ? "amber" : (st === "HOLD" ? "blue" : ""));
    const delta = st === "STEP_UP" ? "↑+12%" : (st === "CONSOLIDATE" ? "↓-10%" : (st === "HOLD" ? "→0%" : "BASE"));
    return `<span class="badge ${cls}" title="${escHtml(f.rationale || st)}">${famLabels[k]} ${delta}</span>`;
  }).join(" ");

  el.innerHTML = `
    <div class="p3-diag-grid">
      <div>
        <div class="kpi-label">Bottleneck Axis ${infoTip("bottleneck_profile")}</div>
        <div style="margin-top:4px;"><span class="badge ${bCls}">${escHtml(bLabel)}</span></div>
        ${bReasons ? `<div class="kpi-sub" style="margin-top:4px;">${escHtml(bReasons)}</div>` : ""}
      </div>
      <div>
        <div class="kpi-label">Model Freshness ${infoTip("assessment_freshness")}</div>
        <div class="p3-pill-row">
          <span class="badge ${sCls}">Short 6m: ${escHtml(shortAge)}</span>
          <span class="badge ${lCls}">Long 3.2k: ${escHtml(longAge)}</span>
          <span class="badge blue">${escHtml(dpTxt)}</span>
          ${arStatus}
        </div>
      </div>
      <div>
        <div class="kpi-label">28d Progression Memory ${infoTip("progression_memory")}</div>
        <div class="p3-pill-row">${famPills}</div>
      </div>
    </div>
  `;
}

export function renderDurabilityLog(rows) {
  const tbl = document.getElementById("durabilityLogTable");
  if (!tbl) return;
  if (!Array.isArray(rows) || !rows.length) {
    tbl.innerHTML = `<tr><td colspan="7"><div class="empty-state"><strong>No steady runs &ge;45m logged yet</strong>Sync steady aerobic or long runs to inspect per-run EF, Pa:Hr drift, heat, and vert.</div></td></tr>`;
    return;
  }
  tbl.innerHTML = `
    <tr><th>Date</th><th>Run</th><th>Dist / Pace</th><th>Avg HR</th><th>EF ${infoTip("ef")}</th><th>Pa:Hr ${infoTip("pahr")}</th><th>Vert / Temp</th></tr>
    ${rows.map(r => {
      const pCls = r.drift_status === "ROCK_SOLID" ? "green" : (r.drift_status === "STEADY" ? "blue" : (r.drift_status === "DRIFT" ? "amber" : "purple"));
      const pTxt = r.pa_hr_pct != null ? `${r.pa_hr_pct}%` : "Gated";
      const vt = `${r.elev_gain_m ? `+${r.elev_gain_m}m` : "Flat"}${r.temp_c != null ? ` • ${r.temp_c}°C` : ""}`;
      return `<tr>
        <td class="mono" style="white-space:nowrap;">${escHtml(r.date)}</td>
        <td><strong>${escHtml(r.name)}</strong></td>
        <td class="mono">${r.distance_km} km <span class="kpi-sub">(${escHtml(r.pace_fmt)})</span></td>
        <td class="mono">${r.avg_hr ?? "-"}</td>
        <td class="mono">${r.ef ?? "-"}${r.heat_adj_ef && r.ef && Math.abs(r.heat_adj_ef - r.ef) >= 0.005 ? ` <span class="kpi-sub" title="Heat-adjusted EF">(${r.heat_adj_ef})</span>` : ""}</td>
        <td><span class="badge ${pCls} mono">${pTxt}</span></td>
        <td class="kpi-sub mono">${escHtml(vt)}</td>
      </tr>`;
    }).join("")}
  `;
}

export function renderNigglePatterns(np) {
  const el = document.getElementById("nigglePatternsContent");
  if (!el) return;
  if (!np || !np.total_events) {
    el.className = "empty-state";
    el.innerHTML = "<strong>No niggle or injury patterns logged</strong>Log post-run niggle notes or injury flags on Today to detect recurring volume, downhill, or shoe triggers.";
    return;
  }
  el.className = "";
  const pats = Array.isArray(np.patterns) ? np.patterns : [];
  const recents = Array.isArray(np.recent_events) ? np.recent_events.slice(0, 6) : [];
  el.innerHTML = `
    <div class="kpi-sub" style="margin-bottom:8px;">Analyzed <strong>${np.total_events}</strong> logged niggle/injury event(s) vs. your 180d median volume (${np.baseline_median_vol_7d_km} km/7d).</div>
    ${pats.map(p => `
      <div class="niggle-pattern-item">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:3px;">
          <strong>${escHtml(p.area)}</strong>
          <span class="badge ${p.count >= 2 ? "amber" : "blue"}">${p.count}× &bull; Latest ${escHtml(p.latest_date)}</span>
        </div>
        <div class="kpi-sub">${escHtml(p.insight)}</div>
      </div>
    `).join("")}
    ${recents.length ? `<details style="margin-top:8px;"><summary style="cursor:pointer;font-size:0.78rem;color:var(--accent);font-weight:600;">Recent Niggle Log (${recents.length})</summary>
      <div class="table-wrap" style="margin-top:6px;"><table>
        <tr><th>Date</th><th>Note</th><th>7d km</th><th>Mech / Loss</th><th>Shoe</th></tr>
        ${recents.map(e => `<tr><td class="mono">${escHtml(e.date)}</td><td>${escHtml(e.note)}</td><td class="mono">${e.vol_7d_km}</td><td class="mono">${e.mech_acwr} / ${e.loss_acwr}</td><td class="kpi-sub">${escHtml(e.shoe_name || "-")}</td></tr>`).join("")}
      </table></div></details>` : ""}
  `;
}

const RISK_TOLERANCE_HINTS = {
  VERY_LOW: "Very Low (0.75×): Caution at 22% risk, Rest at 42% risk.",
  LOW: "Low (0.88×): Caution at 26% risk, Rest at 48% risk.",
  NORMAL: "Normal (1.00×): Caution at 30% risk, Rest at 55% risk.",
  HIGH: "High (1.12×): Caution at 35% risk, Rest at 62% risk.",
  VERY_HIGH: "Very High (1.25×): Caution at 40% risk, Rest at 70% risk.",
};

export function updateRiskToleranceHint() {
  const sel = document.getElementById("calRiskTolerance");
  const hint = document.getElementById("calRiskToleranceHint");
  if (!sel || !hint) return;
  hint.innerText = RISK_TOLERANCE_HINTS[sel.value] || RISK_TOLERANCE_HINTS.NORMAL;
}

export function renderSandboxAdaptation(ad) {
  const sm = statusMeta(ad);
  const ir = ad.injury_risk || {};
  const riskPct = Number(ir.risk_pct ?? 0);
  const band = String(ir.band || "LOW").toUpperCase();
  const topDrivers = (Array.isArray(ir.drivers) ? ir.drivers : []).slice(0, 4);
  const driversHtml = topDrivers.length
    ? `<div class="risk-driver-list" style="margin:6px 0 8px;">${topDrivers.map(d => {
        const dp = Number(d.delta_pct || 0);
        const cls = dp >= 0 ? (dp >= 10 ? "pos-high" : "pos") : "neg";
        const barW = Math.min(100, Math.max(6, Math.round(Math.abs(dp) * 3.5)));
        return `<div class="risk-driver-row"><div class="risk-driver-meta"><strong>${escHtml(d.label)}</strong> <span class="kpi-sub">${escHtml(d.detail || "")}</span></div><div class="risk-driver-bar-wrap"><div class="risk-driver-bar-track"><div class="risk-driver-bar ${cls}" style="width:${barW}%;"></div></div><span class="mono risk-driver-val ${cls}">${dp >= 0 ? "+" : ""}${dp.toFixed(1)}%</span></div></div>`;
      }).join("")}</div>`
    : "";
  const stepBarHtml = (ad.adapted_type !== "REST" && Array.isArray(ad.workout.steps) && ad.workout.steps.length)
    ? renderWorkoutStepBar(ad.workout.steps)
    : "";
  document.getElementById("simAdaptationCard").innerHTML = `
    <h3>
      <span>Simulated Workout: ${escHtml(ad.workout.title)}</span>
      <span class="badge ${sm.badgeCls}">${sm.label} (${ad.status}) &bull; ${riskPct.toFixed(1)}% Risk (${escHtml(band)})</span>
    </h3>
    <p style="margin-top:0;">${escHtml(ad.workout.summary)}</p>
    ${driversHtml}
    ${stepBarHtml}
    <ul class="trigger-list">${ad.triggers.map(t => `<li>${escHtml(t)}</li>`).join("")}</ul>
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <span class="kpi-label">Simulated Intervals.icu Syntax</span>
      <button type="button" class="secondary sm" onclick="copySyntax('simIcuSyntaxBox')">Copy Syntax</button>
    </div>
    <pre id="simIcuSyntaxBox" class="mono">${escHtml(ad.workout.intervals_icu_syntax)}</pre>
  `;
}

export function syncSliders(hz, hcv, rz, slp, sa, ma, pahr, spike = 1.0, mono = 1.2) {
  document.getElementById("simHrvZ").value = hz; document.getElementById("simHrvZVal").innerText = hz;
  document.getElementById("simHrvCv").value = hcv; document.getElementById("simHrvCvVal").innerText = `${hcv}%`;
  document.getElementById("simRhrZ").value = rz; document.getElementById("simRhrZVal").innerText = rz;
  document.getElementById("simSleep").value = slp; document.getElementById("simSleepVal").innerText = `${slp}h`;
  document.getElementById("simSysAcwr").value = sa; document.getElementById("simSysAcwrVal").innerText = sa;
  document.getElementById("simMechAcwr").value = ma; document.getElementById("simMechAcwrVal").innerText = ma;
  document.getElementById("simPaHr").value = pahr; document.getElementById("simPaHrVal").innerText = `${pahr}%`;
  const spEl = document.getElementById("simSpikeRatio");
  if (spEl) { spEl.value = spike; document.getElementById("simSpikeRatioVal").innerText = `${Number(spike).toFixed(2)}x`; }
  const moEl = document.getElementById("simMonotony");
  if (moEl) { moEl.value = mono; document.getElementById("simMonotonyVal").innerText = Number(mono).toFixed(1); }
}

export async function runSimulation() {
  const spEl = document.getElementById("simSpikeRatio");
  const moEl = document.getElementById("simMonotony");
  const tolEl = document.getElementById("calRiskTolerance");
  const payload = {
    hrv_z: parseFloat(document.getElementById("simHrvZ").value),
    hrv_cv: parseFloat(document.getElementById("simHrvCv").value),
    rhr_z: parseFloat(document.getElementById("simRhrZ").value),
    sleep_hours: parseFloat(document.getElementById("simSleep").value),
    sys_acwr: parseFloat(document.getElementById("simSysAcwr").value),
    mech_acwr: parseFloat(document.getElementById("simMechAcwr").value),
    single_session_spike_ratio: spEl ? parseFloat(spEl.value) : 1.0,
    foster_monotony_7d: moEl ? parseFloat(moEl.value) : 1.2,
    risk_tolerance: tolEl ? tolEl.value : "NORMAL",
    pa_hr_valid_pct: parseFloat(document.getElementById("simPaHr").value),
    current_ctl: parseFloat(document.getElementById("simCtl").value),
    macrocycle_phase: document.getElementById("simPhase").value,
    target_race_distance_km: parseFloat(document.getElementById("simRaceDist").value),
    heavy_strength_yesterday: document.getElementById("simStrengthYest").checked,
    temp_c: parseFloat(document.getElementById("simTempC").value),
    dew_point_c: parseFloat(document.getElementById("simDewC").value),
    planned_type: document.getElementById("plannedSelect").value,
    modality: document.getElementById("modalitySelect").value,
    indoor_treadmill: isTreadmillEnabled(),
  };
  document.getElementById("simHrvZVal").innerText = payload.hrv_z;
  document.getElementById("simHrvCvVal").innerText = `${payload.hrv_cv}%`;
  document.getElementById("simRhrZVal").innerText = payload.rhr_z;
  document.getElementById("simSleepVal").innerText = `${payload.sleep_hours}h`;
  document.getElementById("simSysAcwrVal").innerText = payload.sys_acwr;
  document.getElementById("simMechAcwrVal").innerText = payload.mech_acwr;
  if (spEl) document.getElementById("simSpikeRatioVal").innerText = `${payload.single_session_spike_ratio.toFixed(2)}x`;
  if (moEl) document.getElementById("simMonotonyVal").innerText = payload.foster_monotony_7d.toFixed(1);
  document.getElementById("simPaHrVal").innerText = `${payload.pa_hr_valid_pct}%`;
  document.getElementById("simCtlVal").innerText = payload.current_ctl;
  document.getElementById("simTempCVal").innerText = `${payload.temp_c}°C`;
  document.getElementById("simDewCVal").innerText = `${payload.dew_point_c}°C`;

  try {
    const data = await apiFetch("/api/simulate", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    renderSandboxAdaptation(data.adaptation);
  } catch (err) {
    showToast(`Simulation error: ${err.message}`, true);
  }
}

export function applyPreset(name) {
  if (name === "normal" && state.latestActual) {
    syncSliders(
      state.latestActual.hrv_z,
      state.latestActual.hrv_cv,
      state.latestActual.rhr_z,
      state.latestActual.sleep_hours ?? 7.5,
      state.latestActual.sys_acwr,
      state.latestActual.mech_acwr,
      state.latestActual.pa_hr_valid_pct ?? 2.5,
      state.latestActual.recent_spike_ratio ?? 1.0,
      state.latestActual.foster_monotony_7d ?? 1.2
    );
  } else if (name === "hrv_crash") syncSliders(-2.1, 9.5, 1.9, 6.0, 1.10, 1.05, 4.0, 1.0, 1.2);
  else if (name === "overload") syncSliders(-0.6, 4.5, 0.5, 7.2, 1.42, 1.58, 3.5, 1.6, 2.5);
  else if (name === "sleep_debt") syncSliders(-0.4, 4.0, 0.6, 4.0, 1.05, 1.00, 3.0, 1.0, 1.2);
  else if (name === "decoupling") syncSliders(0.1, 3.0, 0.2, 7.5, 1.05, 1.00, 6.8, 1.0, 1.2);
  runSimulation();
}

export function updateSimSliderLabels() {
  document.getElementById("simHrvZVal").innerText = document.getElementById("simHrvZ").value;
  document.getElementById("simHrvCvVal").innerText = `${document.getElementById("simHrvCv").value}%`;
  document.getElementById("simRhrZVal").innerText = document.getElementById("simRhrZ").value;
  document.getElementById("simSleepVal").innerText = `${document.getElementById("simSleep").value}h`;
  document.getElementById("simSysAcwrVal").innerText = document.getElementById("simSysAcwr").value;
  document.getElementById("simMechAcwrVal").innerText = document.getElementById("simMechAcwr").value;
  const spEl = document.getElementById("simSpikeRatio");
  if (spEl) document.getElementById("simSpikeRatioVal").innerText = `${Number(spEl.value).toFixed(2)}x`;
  const moEl = document.getElementById("simMonotony");
  if (moEl) document.getElementById("simMonotonyVal").innerText = Number(moEl.value).toFixed(1);
  document.getElementById("simPaHrVal").innerText = `${document.getElementById("simPaHr").value}%`;
  document.getElementById("simCtlVal").innerText = document.getElementById("simCtl").value;
  document.getElementById("simTempCVal").innerText = `${document.getElementById("simTempC").value}°C`;
  document.getElementById("simDewCVal").innerText = `${document.getElementById("simDewC").value}°C`;
}

export function debouncedRunSimulation() {
  updateSimSliderLabels();
  if (simDebounceTimer) clearTimeout(simDebounceTimer);
  simDebounceTimer = setTimeout(() => runSimulation(), 180);
}

export async function saveCalibration() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("calStatus");
    const tolEl = document.getElementById("calRiskTolerance");
    const payload = {
      tau1_fitness: parseFloat(document.getElementById("calTau1").value),
      tau2_fatigue: parseFloat(document.getElementById("calTau2").value),
      max_hr_default: parseInt(document.getElementById("calMaxHr").value, 10),
      lt1_override_bpm: parseInt((document.getElementById("calLt1Override") || {}).value, 10) || 0,
      lthr_override_bpm: parseInt(document.getElementById("calLthrOverride").value, 10) || 0,
      hr_zone_model: document.getElementById("calHrZoneModel").value,
      metabolic_chronic_floor: parseFloat(document.getElementById("calSysFloor").value),
      mechanical_chronic_floor: parseFloat(document.getElementById("calMechFloor").value),
      max_ctl_ramp_per_week: parseFloat((document.getElementById("calCtlRamp") || {}).value) || 6.0,
      starting_weekly_km_override: parseFloat((document.getElementById("calStartKmOverride") || {}).value) || 0.0,
      sleep_downgrade_hours: parseFloat(document.getElementById("calSleepMin").value),
      risk_tolerance: tolEl ? tolEl.value : "NORMAL",
      auto_schedule_assessments: (() => {
        const el = document.getElementById("calAutoAssessments");
        return el ? !!el.checked : true;
      })(),
    };
    try {
      await apiFetch("/api/calibration", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      if (statusEl) statusEl.innerText = `Saved calibration (risk=${payload.risk_tolerance}, τ1=${payload.tau1_fitness}d, τ2=${payload.tau2_fatigue}d, sys/mech floor=${payload.metabolic_chronic_floor}/${payload.mechanical_chronic_floor}).`;
      showToast("Calibration saved to SQLite & engine recalculated.");
      state.onRefreshDashboard();
      state.onRefreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Error saving calibration: ${err.message}`;
      showToast(`Calibration error: ${err.message}`, true);
    }
  });
}

export async function applySuggestedFloors() {
  if (!state.lastCalibrationSuggestions || !state.lastCalibrationSuggestions.available) {
    return showToast("No empirical calibration suggestions available yet.", true);
  }
  const cs = state.lastCalibrationSuggestions;
  if (cs.sys_floor_deviates) {
    document.getElementById("calSysFloor").value = Math.min(35, Math.max(10, Math.round(cs.suggested_metabolic_chronic_floor)));
    document.getElementById("calSysFloorVal").innerText = document.getElementById("calSysFloor").value;
  }
  if (cs.mech_floor_deviates) {
    document.getElementById("calMechFloor").value = Math.min(35, Math.max(10, Math.round(cs.suggested_mechanical_chronic_floor)));
    document.getElementById("calMechFloorVal").innerText = document.getElementById("calMechFloor").value;
  }
  if (cs.ctl_ramp_deviates && document.getElementById("calCtlRamp")) {
    const clampedRamp = Math.min(10.0, Math.max(2.5, Math.round(cs.suggested_max_ctl_ramp_per_week * 2) / 2));
    document.getElementById("calCtlRamp").value = clampedRamp;
    document.getElementById("calCtlRampVal").innerText = `+${clampedRamp.toFixed(1)}/wk`;
  }
  await saveCalibration();
}

export async function applyRecommendedThresholds() {
  if (!state.lastRecommendedThresholds) return showToast("Run a backtest first.", true);
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/thresholds", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(state.lastRecommendedThresholds),
      });
      showToast("Recommended thresholds persisted to SQLite and applied.");
      state.onRefreshDashboard();
      state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to apply thresholds: ${err.message}`, true);
    }
  });
}

export function initLabListeners() {
  ["simHrvZ", "simHrvCv", "simRhrZ", "simSleep", "simSysAcwr", "simMechAcwr", "simSpikeRatio", "simMonotony", "simPaHr", "simCtl", "simTempC", "simDewC"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("input", debouncedRunSimulation);
  });

  const calTolEl = document.getElementById("calRiskTolerance");
  if (calTolEl) calTolEl.addEventListener("change", () => { updateRiskToleranceHint(); runSimulation(); });

  ["calTau1", "calTau2", "calMaxHr", "calSysFloor", "calMechFloor", "calCtlRamp", "calSleepMin"].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", e => {
      if (id === "calCtlRamp") {
        document.getElementById(id + "Val").innerText = `+${Number(e.target.value).toFixed(1)}/wk`;
        return;
      }
      const suffix = (id === "calTau1" || id === "calTau2") ? "d" : (id === "calSleepMin" ? "h" : "");
      document.getElementById(id + "Val").innerText = e.target.value + suffix;
    });
  });

  ["simPhase", "simRaceDist", "simStrengthYest"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("change", runSimulation);
  });

  const btBtn = document.getElementById("runBacktestBtn");
  if (btBtn) {
    btBtn.addEventListener("click", () => withBusyButton(async () => {
      const resEl = document.getElementById("backtestResults");
      resEl.className = "";
      resEl.innerHTML = `<div class="skeleton skeleton-line tall"></div><div class="skeleton skeleton-line"></div>`;
      const btRhrEl = document.getElementById("btRhrZ");
      const btHrvZVal = parseFloat(document.getElementById("btHrvZ").value);
      const btHrvCvVal = parseFloat(document.getElementById("btHrvCv").value);
      const btRhrVal = btRhrEl ? parseFloat(btRhrEl.value) : NaN;
      const btTolEl = document.getElementById("btRiskTolerance");
      const payload = {
        risk_tolerance: btTolEl ? btTolEl.value : "NORMAL",
        hrv_z_downgrade: Number.isFinite(btHrvZVal) ? btHrvZVal : -0.75,
        hrv_cv_alert: Number.isFinite(btHrvCvVal) ? btHrvCvVal : 6.0,
        rhr_z_alert: Number.isFinite(btRhrVal) ? btRhrVal : 1.0,
        acwr_caution: parseFloat(document.getElementById("btAcwr").value),
        lead_window_days: parseInt(document.getElementById("btLead").value, 10) || 3,
        train_window_days: parseInt(document.getElementById("btTrainDays").value, 10) || 180,
        test_window_days: parseInt(document.getElementById("btTestDays").value, 10) || 90,
        step_days: parseInt(document.getElementById("btTestDays").value, 10) || 90,
        run_grid_search: true,
        walk_forward: true,
      };
      try {
        const bt = await apiFetch("/api/backtest", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        const c = bt.current_ruleset, r = bt.recommended_ruleset, wf = bt.walk_forward;
        const sweep = Array.isArray(bt.tolerance_sweep) ? bt.tolerance_sweep : [];
        state.lastRecommendedThresholds = {
          risk_tolerance: r.risk_tolerance || "NORMAL",
          hrv_z_downgrade: payload.hrv_z_downgrade,
          hrv_cv_alert: payload.hrv_cv_alert,
          rhr_z_alert: payload.rhr_z_alert,
          acwr_caution: payload.acwr_caution,
        };
        const aucStr = (v) => (v != null && Number.isFinite(Number(v))) ? Number(v).toFixed(3) : "—";
        const brierStr = (v) => (v != null && Number.isFinite(Number(v))) ? Number(v).toFixed(4) : "—";
        const sweepRows = sweep.length ? `
          <div class="table-wrap" style="margin-top:12px;">
            <table>
              <tr><th>Risk Tolerance</th><th>Caution / Rest</th><th>ROC-AUC</th><th>Brier</th><th>F1</th><th>Precision / Recall</th><th>FPR</th></tr>
              ${sweep.map(s => `<tr><td><strong>${escHtml(s.risk_tolerance_label || s.risk_tolerance)}</strong>${s.risk_tolerance === r.risk_tolerance ? ' <span class="badge green">Rec</span>' : ""}</td><td class="mono">${Math.round(s.caution_threshold_pct)}% / ${Math.round(s.rest_threshold_pct)}%</td><td class="mono">${aucStr(s.roc_auc)}</td><td class="mono">${brierStr(s.brier_score)}</td><td class="mono"><strong>${s.f1_score}</strong></td><td class="mono">${s.precision} / ${s.recall}</td><td class="mono">${(s.false_positive_rate * 100).toFixed(1)}%</td></tr>`).join("")}
            </table>
          </div>` : "";
        const foldRows = (wf && wf.folds && wf.folds.length) ? `
          <div class="table-wrap" style="margin-top:12px;">
            <table>
              <tr><th>Fold</th><th>Train Window</th><th>Test Window (OOS)</th><th>In-Sample F1 / FPR</th><th>OOS F1 / FPR</th><th>OOS AUC / Brier</th><th>Learned Tolerance</th></tr>
              ${wf.folds.map(f => `<tr><td>#${f.fold}</td><td>${f.train_range}</td><td>${f.test_range}</td><td>${f.in_sample_f1} / ${(f.in_sample_fpr * 100).toFixed(1)}%</td><td><strong>${f.out_of_sample_f1}</strong> / ${(f.out_of_sample_fpr * 100).toFixed(1)}%</td><td class="mono">${aucStr(f.out_of_sample_roc_auc)} / ${brierStr(f.out_of_sample_brier_score)}</td><td><span class="badge blue">${escHtml(f.learned_risk_tolerance || "NORMAL")}</span></td></tr>`).join("")}
            </table>
          </div>` : "";
        resEl.innerHTML = `
          <div class="grid-4" style="margin-top:14px;">
            <div class="card"><div class="kpi-label">OOS ROC-AUC / Brier</div><div class="kpi-val">${aucStr(wf ? wf.oos_roc_auc : c.roc_auc)}</div><div class="kpi-sub">Brier: ${brierStr(wf ? wf.oos_brier_score : c.brier_score)} &bull; Current: ${escHtml(c.risk_tolerance_label || c.risk_tolerance)}</div></div>
            <div class="card"><div class="kpi-label">Walk-Forward In-Sample</div><div class="kpi-val">${wf ? wf.in_sample_mean_f1 : "-"}</div><div class="kpi-sub">${wf ? wf.num_folds : 0} folds | Mean FPR: ${wf ? (wf.in_sample_mean_fpr * 100).toFixed(1) : 0}%</div></div>
            <div class="card"><div class="kpi-label">Out-of-Sample (OOS) F1</div><div class="kpi-val" style="color:var(--green)">${wf ? wf.out_of_sample_f1 : r.f1_score}</div><div class="kpi-sub">OOS FPR: ${wf ? (wf.out_of_sample_fpr * 100).toFixed(1) : 0}% | Overfit Gap: ${wf ? wf.overfitting_gap_f1 : 0}</div></div>
            <div class="card">
              <div class="kpi-label">Recommended Tolerance</div>
              <div class="kpi-val" style="font-size:1.05rem;">${escHtml(r.risk_tolerance_label || r.risk_tolerance)}</div>
              <div class="kpi-sub">Caution ${Math.round(r.caution_threshold_pct)}% / Rest ${Math.round(r.rest_threshold_pct)}%</div>
              <button type="button" class="sm" style="margin-top:6px;" onclick="applyRecommendedThresholds()">Apply Recommended Tolerance</button>
            </div>
          </div>
          ${sweepRows}
          ${foldRows}
        `;
        showToast(`Walk-forward CV completed (${wf ? wf.num_folds : 0} folds).`);
      } catch (err) {
        resEl.className = "empty-state";
        resEl.innerHTML = `<strong>Backtest failed</strong>${escHtml(err.message)}`;
        showToast(`Backtest error: ${err.message}`, true);
      }
    }, btBtn));
  }
}
