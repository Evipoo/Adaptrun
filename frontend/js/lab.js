import { state, escHtml, showToast, withBusyButton, isTreadmillEnabled } from "./state.js";
import { apiFetch } from "./api.js";
import { statusMeta, renderWorkoutStepBar } from "./today.js";
import { infoTip } from "./glossary.js";

let simDebounceTimer = null;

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

export function renderSandboxAdaptation(ad) {
  const sm = statusMeta(ad);
  const stepBarHtml = (ad.adapted_type !== "REST" && Array.isArray(ad.workout.steps) && ad.workout.steps.length)
    ? renderWorkoutStepBar(ad.workout.steps)
    : "";
  document.getElementById("simAdaptationCard").innerHTML = `
    <h3>
      <span>Simulated Workout: ${escHtml(ad.workout.title)}</span>
      <span class="badge ${sm.badgeCls}">${sm.label} (${ad.status}) &bull; ${ad.strain_points ?? 0} Pts</span>
    </h3>
    <p style="margin-top:0;">${escHtml(ad.workout.summary)}</p>
    ${stepBarHtml}
    <ul class="trigger-list">${ad.triggers.map(t => `<li>${escHtml(t)}</li>`).join("")}</ul>
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <span class="kpi-label">Simulated Intervals.icu Syntax</span>
      <button type="button" class="secondary sm" onclick="copySyntax('simIcuSyntaxBox')">Copy Syntax</button>
    </div>
    <pre id="simIcuSyntaxBox" class="mono">${escHtml(ad.workout.intervals_icu_syntax)}</pre>
  `;
}

export function syncSliders(hz, hcv, rz, slp, sa, ma, pahr) {
  document.getElementById("simHrvZ").value = hz; document.getElementById("simHrvZVal").innerText = hz;
  document.getElementById("simHrvCv").value = hcv; document.getElementById("simHrvCvVal").innerText = `${hcv}%`;
  document.getElementById("simRhrZ").value = rz; document.getElementById("simRhrZVal").innerText = rz;
  document.getElementById("simSleep").value = slp; document.getElementById("simSleepVal").innerText = `${slp}h`;
  document.getElementById("simSysAcwr").value = sa; document.getElementById("simSysAcwrVal").innerText = sa;
  document.getElementById("simMechAcwr").value = ma; document.getElementById("simMechAcwrVal").innerText = ma;
  document.getElementById("simPaHr").value = pahr; document.getElementById("simPaHrVal").innerText = `${pahr}%`;
}

export async function runSimulation() {
  const payload = {
    hrv_z: parseFloat(document.getElementById("simHrvZ").value),
    hrv_cv: parseFloat(document.getElementById("simHrvCv").value),
    rhr_z: parseFloat(document.getElementById("simRhrZ").value),
    sleep_hours: parseFloat(document.getElementById("simSleep").value),
    sys_acwr: parseFloat(document.getElementById("simSysAcwr").value),
    mech_acwr: parseFloat(document.getElementById("simMechAcwr").value),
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
      state.latestActual.pa_hr_valid_pct ?? 2.5
    );
  } else if (name === "hrv_crash") syncSliders(-2.1, 9.5, 1.9, 6.0, 1.10, 1.05, 4.0);
  else if (name === "overload") syncSliders(-0.6, 4.5, 0.5, 7.2, 1.42, 1.58, 3.5);
  else if (name === "sleep_debt") syncSliders(-0.4, 4.0, 0.6, 4.0, 1.05, 1.00, 3.0);
  else if (name === "decoupling") syncSliders(0.1, 3.0, 0.2, 7.5, 1.05, 1.00, 6.8);
  runSimulation();
}

export function updateSimSliderLabels() {
  document.getElementById("simHrvZVal").innerText = document.getElementById("simHrvZ").value;
  document.getElementById("simHrvCvVal").innerText = `${document.getElementById("simHrvCv").value}%`;
  document.getElementById("simRhrZVal").innerText = document.getElementById("simRhrZ").value;
  document.getElementById("simSleepVal").innerText = `${document.getElementById("simSleep").value}h`;
  document.getElementById("simSysAcwrVal").innerText = document.getElementById("simSysAcwr").value;
  document.getElementById("simMechAcwrVal").innerText = document.getElementById("simMechAcwr").value;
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
    };
    try {
      await apiFetch("/api/calibration", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      if (statusEl) statusEl.innerText = `Saved calibration (τ1=${payload.tau1_fitness}d, τ2=${payload.tau2_fatigue}d, sys/mech floor=${payload.metabolic_chronic_floor}/${payload.mechanical_chronic_floor}).`;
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
  ["simHrvZ", "simHrvCv", "simRhrZ", "simSleep", "simSysAcwr", "simMechAcwr", "simPaHr", "simCtl", "simTempC", "simDewC"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("input", debouncedRunSimulation);
  });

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
      const payload = {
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
        state.lastRecommendedThresholds = r.thresholds;
        const foldRows = (wf && wf.folds && wf.folds.length) ? `
          <div class="table-wrap" style="margin-top:12px;">
            <table>
              <tr><th>Fold</th><th>Train Window</th><th>Test Window (OOS)</th><th>In-Sample F1 / FPR</th><th>Out-of-Sample F1 / FPR</th><th>Learned Thresholds</th></tr>
              ${wf.folds.map(f => `<tr><td>#${f.fold}</td><td>${f.train_range}</td><td>${f.test_range}</td><td>${f.in_sample_f1} / ${(f.in_sample_fpr * 100).toFixed(1)}%</td><td><strong>${f.out_of_sample_f1}</strong> / ${(f.out_of_sample_fpr * 100).toFixed(1)}%</td><td class="kpi-sub">HRV Z:${f.learned_thresholds.hrv_z_downgrade} | CV:${f.learned_thresholds.hrv_cv_alert}% | RHR Z:${f.learned_thresholds.rhr_z_alert ?? "-"} | ACWR:${f.learned_thresholds.acwr_caution}</td></tr>`).join("")}
            </table>
          </div>` : "";
        resEl.innerHTML = `
          <div class="grid-4" style="margin-top:14px;">
            <div class="card"><div class="kpi-label">Current Ruleset F1</div><div class="kpi-val">${c.f1_score}</div><div class="kpi-sub">Prec: ${c.precision} | Recall: ${c.recall} | FPR: ${(c.false_positive_rate * 100).toFixed(1)}%</div></div>
            <div class="card"><div class="kpi-label">Walk-Forward In-Sample</div><div class="kpi-val">${wf ? wf.in_sample_mean_f1 : "-"}</div><div class="kpi-sub">${wf ? wf.num_folds : 0} folds | Mean FPR: ${wf ? (wf.in_sample_mean_fpr * 100).toFixed(1) : 0}%</div></div>
            <div class="card"><div class="kpi-label">Out-of-Sample (OOS) F1</div><div class="kpi-val" style="color:var(--green)">${wf ? wf.out_of_sample_f1 : r.f1_score}</div><div class="kpi-sub">OOS FPR: ${wf ? (wf.out_of_sample_fpr * 100).toFixed(1) : 0}% | Overfit Gap: ${wf ? wf.overfitting_gap_f1 : 0}</div></div>
            <div class="card">
              <div class="kpi-label">Recommended Thresholds</div>
              <div class="kpi-val" style="font-size:0.95rem;">HRV Z: ${r.thresholds.hrv_z_downgrade} | CV: ${r.thresholds.hrv_cv_alert}%<br/>RHR Z: ${r.thresholds.rhr_z_alert ?? "-"} | ACWR: ${r.thresholds.acwr_caution}</div>
              <button type="button" class="sm" style="margin-top:6px;" onclick="applyRecommendedThresholds()">Apply &amp; Persist to SQLite</button>
            </div>
          </div>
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
