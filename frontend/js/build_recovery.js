// Lab > Calibration > Build & Recovery: build rate, risk tolerance, starting volume and their plan preview.

import { state, escHtml } from "./state.js";
import { apiFetch } from "./api.js";

const DAILY_LIMITS = { VERY_LOW: [22, 42], LOW: [26, 48], NORMAL: [30, 55], HIGH: [35, 62], VERY_HIGH: [40, 70] };
const byId = id => document.getElementById(id);
let saved = null;
let timer = null;
let requestNum = 0;

export function getRiskTolerance() {
  const el = document.querySelector('input[name="calRiskTolerance"]:checked');
  return el ? el.value : "NORMAL";
}

// The planner scales its base weekly step by this setting / 6.
function buildRatePct(rampPoints) {
  return Math.round((state.baseRampPct ?? 0.08) * (Number(rampPoints) / 6) * 1000) / 10;
}

export function readBuildSettings() {
  return {
    risk_tolerance: getRiskTolerance(),
    max_ctl_ramp_per_week: parseFloat(byId("calCtlRamp").value) || 6.0,
    starting_weekly_km_override: parseFloat(byId("calStartKmOverride").value) || 0.0,
  };
}

export function savedBuildSettings() {
  return saved || readBuildSettings();
}

function isDirty() {
  const now = readBuildSettings();
  return !!saved && Object.keys(now).some(k => now[k] !== saved[k]);
}

function setBuildRate(rampPoints) {
  byId("calCtlRamp").value = rampPoints; // the slider clamps out-of-range values
  updateLabels();
}

function setControls(s) {
  byId("calStartKmOverride").value = s.starting_weekly_km_override;
  const radio = document.querySelector(`input[name="calRiskTolerance"][value="${s.risk_tolerance}"]`);
  if (radio) radio.checked = true;
  setBuildRate(s.max_ctl_ramp_per_week);
}

function updateLabels() {
  const rate = `up to ${buildRatePct(byId("calCtlRamp").value)}% a week`;
  byId("calCtlRampVal").innerText = rate;
  byId("calCtlRamp").setAttribute("aria-valuetext", rate);
  const [caution, rest] = DAILY_LIMITS[getRiskTolerance()];
  byId("calRiskToleranceHint").innerText =
    `How much load can build up before the plan adds recovery. Also sets daily warnings: caution at ${caution}% injury risk, rest at ${rest}%.`;
  const dirty = isDirty();
  byId("buildUndoBtn").disabled = !dirty;
  const badge = byId("calSaveState");
  badge.innerText = dirty ? "Unsaved changes" : "Saved";
  badge.className = `badge ${dirty ? "amber" : "green"}`;
}

/** Loads saved settings after a dashboard refresh. */
export function renderBuildSettings(calibration) {
  state.baseRampPct = calibration.macrocycle_ramp_pct ?? 0.08;
  setControls({
    risk_tolerance: calibration.risk_tolerance || "NORMAL",
    max_ctl_ramp_per_week: calibration.max_ctl_ramp_per_week ?? 6.0,
    starting_weekly_km_override: calibration.starting_weekly_km_override ?? 0,
  });
  saved = readBuildSettings();
  updateLabels();
  refreshPlanPreview();
}

export function refreshPlanPreview() {
  clearTimeout(timer);
  requestNum += 1; // drops any response still in flight
  if (!byId("lab").classList.contains("active")) return; // fetched when the tab opens
  timer = setTimeout(loadPreview, 200);
}

async function loadPreview() {
  const mine = requestNum;
  const box = byId("planPreview");
  box.setAttribute("aria-busy", "true");
  try {
    const data = await apiFetch("/api/plan-preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(readBuildSettings()),
    });
    if (mine === requestNum) box.innerHTML = previewHtml(data.proposed, data.saved, isDirty());
  } catch (err) {
    if (mine === requestNum) box.innerHTML = `<div class="cal-field-hint">Plan preview unavailable: ${escHtml(err.message)}</div>`;
  } finally {
    if (mine === requestNum) box.removeAttribute("aria-busy");
  }
}

function delta(now, before, dirty, whenSaved) {
  if (!dirty) return whenSaved;
  const d = Math.round((now - before) * 10) / 10;
  return d === 0 ? "same as saved" : `${d > 0 ? "+" : "−"}${Math.abs(d)} vs saved`;
}

function explain(p) {
  if (p.build_on_hold) return "Build steps are on hold because of your recent training compliance, so build rate has no effect right now.";
  if (p.time_capped) return "Your weekly time limit caps this plan, so a faster build rate may not raise the peak.";
  if (p.load_triggers_recovery) return "Load builds up enough here to trigger recovery. A faster build rate may add recovery days instead of raising the peak.";
  if (p.recovery_days > 0) return "Recovery here responds to current strain or your own request, not to planned load.";
  return "Load never builds up enough here to trigger recovery, so a higher risk tolerance won't raise the peak.";
}

function shortDate(iso) {
  return new Date(`${iso}T12:00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

function previewHtml(p, s, dirty) {
  const until = p.race_name ? "before race day" : `next ${p.weeks.length} weeks`;
  const top = Math.max(1, ...p.weeks.map(w => w.km), ...s.weeks.map(w => w.km)) * 1.05;
  const pct = km => (km / top * 100).toFixed(1);
  const bars = p.weeks.map((w, i) => `<div title="Week of ${shortDate(w.start_date)}: ${w.km} km (${w.kind})"><b class="bp-${w.kind}" style="height:${pct(w.km)}%"></b>${dirty && s.weeks[i] ? `<s style="bottom:${pct(s.weeks[i].km)}%"></s>` : ""}</div>`).join("");
  const over = Math.round((p.peak_km / p.best_4wk_km - 1) * 100);
  const warning = p.peak_is_stretch
    ? `<p class="bp-warning"><strong>Big jump:</strong> this peak is ${over}% above your best 4-week average in the past year (${p.best_4wk_km} km/wk). This preview doesn't estimate the added injury risk.</p>`
    : "";
  return `
    <div class="bp-stats">
      <div><span>Projected peak</span><strong>${p.peak_km.toFixed(1)} <small>km/wk</small></strong><em>${delta(p.peak_km, s.peak_km, dirty, until)}</em></div>
      <div><span>Recovery days</span><strong>${p.recovery_days}</strong><em>${delta(p.recovery_days, s.recovery_days, dirty, until)}</em></div>
      <div><span>First recovery</span><strong>${p.first_recovery ? shortDate(p.first_recovery) : "None"}</strong><em>forecast</em></div>
    </div>
    <div class="bp-chart" role="img" aria-label="Planned weekly kilometres, ${until}, peaking at ${p.peak_km}">${bars}</div>
    <div class="bp-axis"><span>This week</span><span>${p.race_name ? escHtml(p.race_name) : `Week ${p.weeks.length}`}</span></div>
    <div class="bp-key"><span><i class="bp-build"></i>Build</span><span><i class="bp-recovery"></i>Recovery</span><span><i class="bp-race"></i>Race, taper and post-race</span>${dirty ? '<span><i class="bp-saved"></i>Saved plan</span>' : ""}</div>
    <p class="bp-why">${explain(p)}</p>${warning}`;
}

export function initBuildRecoveryListeners(onToleranceChange) {
  const changed = () => { updateLabels(); refreshPlanPreview(); };
  byId("calCtlRamp").addEventListener("input", changed);
  byId("calStartKmOverride").addEventListener("input", changed);
  byId("calRiskTolerance").addEventListener("change", () => { changed(); onToleranceChange(); });
  byId("buildUndoBtn").addEventListener("click", () => {
    if (!saved) return;
    const toleranceChanged = getRiskTolerance() !== saved.risk_tolerance;
    setControls(saved);
    refreshPlanPreview();
    if (toleranceChanged) onToleranceChange();
  });
}
