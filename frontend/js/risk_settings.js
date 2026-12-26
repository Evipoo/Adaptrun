// Lab > Calibration > Risk & Progression: risk tolerance and what it does to the plan.

import { escHtml } from "./state.js";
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

export function savedRiskTolerance() {
  return saved || getRiskTolerance();
}

const isDirty = () => !!saved && getRiskTolerance() !== saved;

function setRiskTolerance(value) {
  const radio = document.querySelector(`input[name="calRiskTolerance"][value="${value}"]`);
  if (radio) radio.checked = true;
  updateLabels();
}

function updateLabels() {
  const [caution, rest] = DAILY_LIMITS[getRiskTolerance()];
  byId("calRiskToleranceHint").innerText =
    `How fast your running can grow. Also sets daily warnings: caution at ${caution}/100 Overload Risk Index, rest at ${rest}/100.`;
  const dirty = isDirty();
  byId("buildUndoBtn").disabled = !dirty;
  const badge = byId("calSaveState");
  badge.innerText = dirty ? "Unsaved changes" : "Saved";
  badge.className = `badge ${dirty ? "amber" : "green"}`;
}

/** Loads the saved setting after a dashboard refresh. */
export function renderRiskTolerance(value) {
  saved = value || "NORMAL";
  setRiskTolerance(saved);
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
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ risk_tolerance: getRiskTolerance() }),
    });
    if (mine === requestNum) box.innerHTML = previewHtml(data.proposed, data.saved);
  } catch (err) {
    if (mine === requestNum) box.innerHTML = `<div class="cal-field-hint">Plan preview unavailable: ${escHtml(err.message)}</div>`;
  } finally {
    if (mine === requestNum) box.removeAttribute("aria-busy");
  }
}

function previewHtml(now, before) {
  const stat = (label, key, note) => {
    const d = Math.round((now[key] - before[key]) * 10) / 10;
    const vs = !isDirty() ? note : d === 0 ? "same as saved" : `${d > 0 ? "+" : "−"}${Math.abs(d)} vs saved`;
    return `<div><span>${label}</span><strong>${now[key].toFixed(1)} <small>km</small></strong><em>${vs}</em></div>`;
  };
  return `<div class="bp-stats">
    ${stat("Next 7 days", "next_7_days_km", "planned")}
    ${stat("Likely peak week", "peak_week_km", "if you run everything")}
    ${stat("Longest run", "longest_run_km", "before race day")}
  </div>`;
}

export function initRiskListeners(onToleranceChange) {
  const changed = () => { updateLabels(); refreshPlanPreview(); onToleranceChange(); };
  byId("calRiskTolerance").addEventListener("change", changed);
  byId("buildUndoBtn").addEventListener("click", () => {
    if (!isDirty()) return;
    setRiskTolerance(saved);
    changed();
  });
}
