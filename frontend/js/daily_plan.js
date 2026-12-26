// Today's allowance and reason, the likely weeks ahead, and what each race asks for (docs/daily-load-allowance-design.md).
import { escHtml, showToast, state } from "./state.js";
import { apiFetch } from "./api.js";
import { infoTip } from "./glossary.js";

const SHORT = { EASY: "Easy", LONG: "Long", HARD: "Hard", REST: "Rest", RACE: "Race", DONE: "Done" };
const REASONS = [["ILLNESS", "Ill"], ["INJURY", "Injured"], ["REST", "Needed rest"], ["BUSY", "Busy"], ["SKIPPED", "Skip question"]];

const km = v => (Math.round(v * 10) / 10).toString();
const parse = iso => new Date(`${iso}T12:00:00`);
const weekday = iso => parse(iso).toLocaleDateString(undefined, { weekday: "long" });
const shortDay = iso => parse(iso).toLocaleDateString(undefined, { weekday: "short" });
const shortDate = iso => parse(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });

async function save(url, body) {
  try {
    await apiFetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    await state.onRefreshDashboard();
  } catch (err) {
    showToast(`Could not save: ${err.message}`, true);
  }
}

const saveSetting = body => save("/api/system/settings", body);

export function formatSustainedStrainNotice(plan) {
  if (!plan) return null;
  const day = Array.isArray(plan.days) ? plan.days[0] : null;
  const reasons = Array.isArray(plan.strain_reasons) ? plan.strain_reasons.filter(Boolean) : [];
  const isSustained = (day && day.code === "STRAIN_SUSTAINED") || reasons.length > 0;
  if (!isSustained) return null;
  const lighter = Number(plan.lighter_days || 0);
  const baseText = (day && day.code === "STRAIN_SUSTAINED" && day.reason)
    ? day.reason
    : (reasons.length ? `Lighter while sustained strain clears. (${reasons.join(", ")})` : "Lighter while sustained strain clears.");
  return {
    title: "Sustained strain",
    text: lighter > 1 ? `${baseText} Lighter for the next ${lighter} days.` : baseText,
    reasons,
    lighterDays: lighter,
  };
}

function limitText(day) {
  if (day.limit_km == null || day.kind === "RACE") return "";
  return day.limit_km > 0 ? `Most you should run today: ${km(day.limit_km)} km.` : "Your safety limits say rest today.";
}

export function renderDailyPlan(plan) {
  if (!plan || !plan.settings) return;
  const fixedEl = document.getElementById("dpFixed");
  const noRaceEl = document.getElementById("dpNoRace");
  if (fixedEl) {
    fixedEl.checked = !!plan.settings.plan_keep_two_days_fixed;
    if (!fixedEl.dataset.dpBound) {
      fixedEl.dataset.dpBound = "1";
      fixedEl.addEventListener("change", e => saveSetting({ plan_keep_two_days_fixed: e.target.checked }));
    }
  }
  if (noRaceEl) {
    noRaceEl.value = plan.settings.no_race_goal || "MAINTAIN";
    if (!noRaceEl.dataset.dpBound) {
      noRaceEl.dataset.dpBound = "1";
      noRaceEl.addEventListener("change", () => saveSetting({ no_race_goal: noRaceEl.value }));
    }
  }
}

// --- Race form -----------------------------------------------------------------------------------------------

export function initRaceNeed() {
  ["raceAmbition", "raceGoalTime", "raceDist", "racePeakKm"].forEach(id => document.getElementById(id).addEventListener("change", showNeed));
  showNeed();
}

function goalMinutes() {
  const raw = (document.getElementById("raceGoalTime").value || "").trim();
  if (!raw) return null;
  const m = raw.match(/^(\d{1,2}):([0-5]\d)$/);
  if (!m) throw new Error("Enter the goal time as hours and minutes, for example 3:45.");
  return Number(m[1]) * 60 + Number(m[2]);
}

async function showNeed() {
  const out = document.getElementById("raceNeed");
  const distance = parseFloat(document.getElementById("raceDist").value);
  if (!(distance > 0)) return;
  try {
    const q = new URLSearchParams({ distance_km: distance, ambition: document.getElementById("raceAmbition").value });
    const goal = goalMinutes();
    const peak = parseFloat(document.getElementById("racePeakKm").value);
    if (goal) q.set("goal_time_min", goal);
    if (peak) q.set("target_peak_km", peak);
    const n = await apiFetch(`/api/race-need?${q}`);
    document.getElementById("raceGoalGroup").style.display = n.goal_time_used ? "" : "none";
    out.textContent = `The plan builds to about ${Math.round(n.peak_km)} km a week, with a longest run of about ${Math.round(n.long_km)} km.`;
  } catch (err) {
    out.textContent = err.message;
  }
}

export function raceNeedFields() {
  return { ambition: document.getElementById("raceAmbition").value, goal_time_min: goalMinutes() };
}

export function fillRaceNeedFields(race) {
  document.getElementById("raceAmbition").value = race?.ambition || "STRONG";
  const t = Math.round(race?.goal_time_min || 0);
  document.getElementById("raceGoalTime").value = t ? `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}` : "";
  showNeed();
}
