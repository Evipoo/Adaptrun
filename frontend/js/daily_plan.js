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

function renderToday(plan) {
  const { days, allowance: a, lighter_days: lighter } = plan;
  const day = days[0];
  const strainNotice = formatSustainedStrainNotice(plan);
  const missed = plan.missed_days.slice(-1)[0];
  const ask = missed ? `
    <div class="dp-ask" role="group" aria-label="Missed run">
      <strong>You missed ${escHtml(weekday(missed))}'s run. Why?</strong>
      <div class="dp-chips">${REASONS.map(([v, t]) => `<button type="button" class="secondary sm" data-dp-reason="${v}">${t}</button>`).join("")}</div>
    </div>` : "";
  const perKm = a.load_per_km;
  const saved = a.balance >= 0
    ? `You have about ${km(a.balance / perKm)} km of easy running available, and gain about ${km(a.refill_today / perKm)} km a day.`
    : `Recent running has used about ${km(-a.balance / perKm)} km more than your allowance. You gain about ${km(a.refill_today / perKm)} km a day.`;
  const el = document.getElementById("dailyPlanToday");
  el.style.display = "";
  el.innerHTML = `
    <h3><span>Your running allowance ${infoTip("allowance")}</span></h3>
    ${ask}
    ${strainNotice ? `<p class="dp-warn" data-strain-sustained><strong>${escHtml(strainNotice.title)}:</strong> ${escHtml(strainNotice.text)}</p>` : `<p>${escHtml(day.reason)}${lighter > 1 ? ` Lighter for the next ${lighter} days.` : ""}</p>`}
    <p>${saved}</p>
    ${day.kind === "DONE" ? "" : `<p>${limitText(day)} Overload Risk Index after this day: ${Math.round(day.risk_pct)}/100 (limit ${Math.round(a.risk_ceiling_pct)}).</p>`}
    <div class="dp-next">${days.slice(1, 5).map(d => `<div><span>${shortDay(d.date)}</span><b>${d.km > 0 ? `${km(d.km)} km` : "–"}</b><span>${SHORT[d.kind]}</span></div>`).join("")}</div>`;
  el.querySelectorAll("[data-dp-reason]").forEach(b => b.addEventListener("click", () =>
    save("/api/daily-plan/missed-day", { day: missed, reason: b.dataset.dpReason })));
}

function rangeChart(weeks, need) {
  const W = 640, H = 220, L = 34, R = 10, T = 22, B = 26;
  const top = Math.max(10, need || 0, ...weeks.map(w => w.high_km)) * 1.08;
  const x = i => L + (i * (W - L - R)) / Math.max(1, weeks.length - 1);
  const y = v => H - B - (v * (H - T - B)) / top;
  const step = top > 80 ? 25 : top > 40 ? 20 : 10;
  const ticks = Array.from({ length: Math.floor(top / step) + 1 }, (_, i) => i * step);
  const band = [...weeks.map((w, i) => `${x(i)},${y(w.high_km)}`), ...weeks.map((w, i) => `${x(i)},${y(w.low_km)}`).reverse()].join(" ");
  const every = Math.ceil(weeks.length / 6);
  return `<svg class="dp-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Likely weekly distance, from ${weeks[0].low_km}–${weeks[0].high_km} km this week">
    ${ticks.map(v => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="dp-grid"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`).join("")}
    <polygon points="${band}" class="dp-band"/>
    ${need ? `<line x1="${L}" x2="${W - R}" y1="${y(need)}" y2="${y(need)}" class="dp-need"/><text x="${L + 4}" y="${y(need) - 6}">Race peak ${Math.round(need)} km</text>` : ""}
    ${weeks.map((w, i) => i % every === 0 && i < weeks.length - every / 2 ? `<text x="${x(i)}" y="${H - 8}" text-anchor="${i ? "middle" : "start"}">${shortDate(w.week_start)}</text>` : "").join("")}
  </svg>`;
}

function renderPlan(plan) {
  const { need, settings } = plan;
  const weeks = plan.forecast.slice(0, plan.forecast_weeks);
  const el = document.getElementById("dailyPlanRange");
  el.style.display = "";
  el.innerHTML = `
    <h3><span>Likely weeks</span></h3>
    <p>${need ? `For ${escHtml(need.race)}: peak week about ${Math.round(need.peak_week_km)} km, longest run about ${Math.round(need.long_run_km)} km.${need.confidence === "LOW" ? " There is little evidence for this distance, so treat these as rough." : ""}` : `No race within ${plan.forecast_weeks} weeks.`}</p>
    ${(need?.outlook?.warnings || []).map(w => `<p class="dp-warn">${escHtml(w)}</p>`).join("")}
    ${rangeChart(weeks, need && need.peak_week_km)}
    <p class="dp-note">Top of the band: you run everything planned. Bottom: you run 85% of easy distance and build half as fast. Exact distances cover the next 14 days only.</p>
    <div class="dp-settings">
      <label class="toggle-pill"><input type="checkbox" id="dpFixed" ${settings.plan_keep_two_days_fixed ? "checked" : ""}/><span>Keep today and tomorrow fixed</span></label>
      <label>Without a race <select id="dpNoRace"><option value="MAINTAIN">Maintain</option><option value="BUILD">Build</option></select></label>
    </div>`;
  const noRace = el.querySelector("#dpNoRace");
  noRace.value = settings.no_race_goal;
  el.querySelector("#dpFixed").addEventListener("change", e => saveSetting({ plan_keep_two_days_fixed: e.target.checked }));
  noRace.addEventListener("change", () => saveSetting({ no_race_goal: noRace.value }));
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
