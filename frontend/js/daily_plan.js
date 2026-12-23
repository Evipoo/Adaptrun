// Preview of the daily allowance plan (docs/daily-load-allowance-design.md).
// Hidden until the engine is switched: open the app once with ?daily_plan=1 to show it on this device, ?daily_plan=0 to hide it.
import { escHtml, showToast } from "./state.js";
import { apiFetch } from "./api.js";
import { pushTodayToIntervals } from "./today.js";

const KEY = "adaptrun.dailyPlanPreview";
const KINDS = { EASY: "Easy run", LONG: "Long run", HARD: "Hard session", REST: "Rest", RACE: "Race", DONE: "Done" };
const SHORT = { EASY: "Easy", LONG: "Long", HARD: "Hard", REST: "Rest", RACE: "Race", DONE: "Done" };
const REASONS = [["ILLNESS", "Ill"], ["INJURY", "Injured"], ["REST", "Needed rest"], ["BUSY", "Busy"], ["SKIPPED", "Skip question"]];

export function dailyPlanEnabled() {
  const flag = new URLSearchParams(window.location.search).get("daily_plan");
  try {
    if (flag === "1") localStorage.setItem(KEY, "1");
    if (flag === "0") localStorage.removeItem(KEY);
    return localStorage.getItem(KEY) === "1";
  } catch {
    return flag === "1";
  }
}

const km = v => (Math.round(v * 10) / 10).toString();
const parse = iso => new Date(`${iso}T12:00:00`);
const weekday = iso => parse(iso).toLocaleDateString(undefined, { weekday: "long" });
const shortDay = iso => parse(iso).toLocaleDateString(undefined, { weekday: "short" });
const shortDate = iso => parse(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });

function panel(id, tab, before) {
  let el = document.getElementById(id);
  if (!el) {
    el = document.createElement("div");
    el.id = id;
    el.className = "card dp-card";
    const ref = before && document.querySelector(before);
    if (ref) ref.after(el); else document.getElementById(tab).prepend(el);
  }
  return el;
}

// While running by this plan, the other plan's card is folded away so only one plan reads as "today".
function foldCurrentPlan(following, card) {
  const hero = document.getElementById("heroTodayCard");
  let fold = document.getElementById("dailyPlanOther");
  if (following && !fold) {
    fold = document.createElement("details");
    fold.id = "dailyPlanOther";
    fold.className = "card dp-card";
    fold.innerHTML = "<summary>What the current engine would have set</summary>";
    hero.before(fold);
    fold.append(hero);
  } else if (!following && fold) {
    fold.replaceWith(hero);
    fold = null;
  }
  if (following) fold.before(card); else hero.after(card);
}

async function saveSetting(body) {
  try {
    await apiFetch("/api/system/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    await refreshDailyPlan();
    return true;
  } catch (err) {
    showToast(`Could not save the setting: ${err.message}`, true);
    return false;
  }
}

function limitText(day) {
  if (day.limit_km == null || day.kind === "DONE" || day.kind === "RACE") return "";
  return day.limit_km > 0 ? `Most you should run today: ${km(day.limit_km)} km.` : "Your safety limits say rest today.";
}

function renderToday(data) {
  const { days, allowance: a, lighter_days: lighter } = data.plan;
  const day = days[0];
  const missed = data.missed_days.slice(-1)[0];
  const ask = missed ? `
    <div class="dp-ask" role="group" aria-label="Missed run">
      <strong>You missed ${escHtml(weekday(missed))}'s run. Why?</strong>
      <div class="dp-chips">${REASONS.map(([v, t]) => `<button type="button" class="secondary sm" data-dp-reason="${v}" data-dp-day="${missed}">${t}</button>`).join("")}</div>
    </div>` : "";
  const size = day.km > 0 ? `<div class="dp-big">${km(day.km)} km</div><div>about ${day.minutes} min</div>` : `<div class="dp-big">Rest</div>`;
  const perKm = a.load_per_km;
  const following = data.settings.follow_daily_plan;
  const saved = a.balance >= 0
    ? `You have about ${km(a.balance / perKm)} km of easy running available, and gain about ${km(a.refill_today / perKm)} km a day.`
    : `Recent running has used about ${km(-a.balance / perKm)} km more than your allowance. You gain about ${km(a.refill_today / perKm)} km a day.`;
  const el = panel("dailyPlanToday", "today", "#heroTodayCard");
  el.innerHTML = `
    <h3><span>New daily plan <span class="badge blue">Trial</span></span></h3>
    <p class="dp-note">${following ? "You are running by this plan. The morning sync sends it to your watch." : "Your current plan above is the one sent to your watch."}</p>
    ${ask}
    ${day.kind === "REST" ? "" : `<div>${KINDS[day.kind]}</div>`}
    ${size}
    <p>${escHtml(day.reason)}${lighter > 1 ? ` Lighter for the next ${lighter} days.` : ""}</p>
    ${data.today_workout && day.km > 0 ? `<p>${escHtml(data.today_workout.summary)}</p>` : ""}
    <div class="dp-settings">
      <label class="toggle-pill"><input type="checkbox" id="dpFollow" ${following ? "checked" : ""}/><span>Run by this plan</span></label>
      ${following ? `<button type="button" class="secondary sm" id="dpPush">Send to watch now</button>` : ""}
    </div>
    <details><summary>Why this run</summary>
      <p>${saved}</p>
      ${day.kind === "DONE" ? "" : `<p>${limitText(day)} Injury risk after this day: ${Math.round(day.risk_pct)}%, limit ${Math.round(a.risk_ceiling_pct)}%.</p>`}
    </details>
    <div class="dp-next">${days.slice(1, 5).map(d => `<div><span>${shortDay(d.date)}</span><b>${d.km > 0 ? km(d.km) : "–"}</b><span>${SHORT[d.kind]}</span></div>`).join("")}</div>`;
  foldCurrentPlan(following, el);
  el.querySelector("#dpPush")?.addEventListener("click", pushTodayToIntervals);
  el.querySelector("#dpFollow").addEventListener("change", async e => {
    const on = e.target.checked;
    if (await saveSetting({ follow_daily_plan: on })) {
      showToast(on ? "Running by the new plan. Press Send to watch now to replace today's workout." : "Back to the current plan. Press Push to Intervals.icu to replace today's workout.");
    }
  });
  el.querySelectorAll("[data-dp-reason]").forEach(b => b.addEventListener("click", async () => {
    try {
      await apiFetch("/api/daily-plan/missed-day", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day: b.dataset.dpDay, reason: b.dataset.dpReason }),
      });
      await refreshDailyPlan();
    } catch (err) {
      showToast(`Could not save the reason: ${err.message}`, true);
    }
  }));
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

function renderPlan(data) {
  const { need, forecast } = data.plan;
  const c = data.comparison;
  const warnings = need?.outlook?.warnings || [];
  const el = panel("dailyPlanRange", "plan");
  const rows = c.days.slice(-14).reverse().map(d => `<tr>
    <td>${shortDay(d.day)} ${shortDate(d.day)}</td>
    <td>${d.current ? (d.current.km > 0 ? `${km(d.current.km)} km` : "Rest") : "–"}</td>
    <td>${!d.new ? "–" : d.new.km > 0 ? `${km(d.new.km)} km` : "Rest"}</td>
    <td>${d.ran_km > 0 ? `${km(d.ran_km)} km` : "–"}</td></tr>`).join("");
  el.innerHTML = `
    <h3><span>New daily plan: likely weeks <span class="badge blue">Trial</span></span></h3>
    <p>${need ? `For ${escHtml(need.race)}: peak week about ${Math.round(need.peak_week_km)} km, longest run about ${Math.round(need.long_run_km)} km.${need.confidence === "LOW" ? " There is little evidence for this distance, so treat these as rough." : ""}` : "No race within 24 weeks."}</p>
    ${warnings.map(w => `<p class="dp-warn">${escHtml(w)}</p>`).join("")}
    ${rangeChart(forecast, need && need.peak_week_km)}
    <p class="dp-note">Top of the band: you run everything planned. Bottom: you run 85% of easy distance and build half as fast. Exact distances cover the next 14 days only.</p>
    <div class="dp-settings">
      <label class="toggle-pill"><input type="checkbox" id="dpFixed" ${data.settings.plan_keep_two_days_fixed ? "checked" : ""}/><span>Keep today and tomorrow fixed</span></label>
      <label>Without a race <select id="dpNoRace"><option value="MAINTAIN">Maintain</option><option value="BUILD">Build</option></select></label>
    </div>
    <details><summary>Compare with your current plan (${c.days_recorded} of ${c.trial_days} days${c.problem_count ? `, ${c.problem_count} limit problems` : ""})</summary>
      <div class="table-wrap"><table><thead><tr><th>Day</th><th>Current</th><th>New</th><th>You ran</th></tr></thead><tbody>${rows}</tbody></table></div>
    </details>`;
  const noRace = el.querySelector("#dpNoRace");
  noRace.value = data.settings.no_race_goal;
  el.querySelector("#dpFixed").addEventListener("change", e => saveSetting({ plan_keep_two_days_fixed: e.target.checked }));
  noRace.addEventListener("change", () => saveSetting({ no_race_goal: noRace.value }));
}

const followsPlan = dashboard => Boolean(dashboard?.system?.follow_daily_plan);

export async function refreshDailyPlan(dashboard = null) {
  // Someone running by this plan must see it on every device, whatever the preview switch says there.
  if (!dailyPlanEnabled() && !document.getElementById("dailyPlanToday") && !followsPlan(dashboard)) return;
  addRaceFields();
  try {
    const data = await apiFetch("/api/daily-plan");
    renderToday(data);
    renderPlan(data);
  } catch (err) {
    panel("dailyPlanToday", "today", "#heroTodayCard").innerHTML = `<h3>New daily plan</h3><p>Could not load it: ${escHtml(err.message)}</p>`;
  }
}

// --- Race form -----------------------------------------------------------------------------------------------

function addRaceFields() {
  const grid = document.querySelector(".race-form-grid");
  if (!grid || document.getElementById("raceAmbition")) return;
  grid.insertAdjacentHTML("beforeend", `
    <div class="form-group"><label for="raceAmbition">Ambition</label>
      <select id="raceAmbition"><option value="FINISH">Finish well</option><option value="STRONG" selected>Run strongly</option><option value="TIME">Chase a time</option></select></div>
    <div class="form-group" id="raceGoalGroup"><label for="raceGoalTime">Goal time (h:mm)</label><input id="raceGoalTime" placeholder="Optional" inputmode="numeric"/></div>
    <div class="form-group span-2" id="raceNeed" aria-live="polite"></div>`);
  ["raceAmbition", "raceGoalTime", "raceDist", "racePeakKm"].forEach(id => document.getElementById(id)?.addEventListener("change", showNeed));
  showNeed();
}

function goalMinutes() {
  const raw = (document.getElementById("raceGoalTime")?.value || "").trim();
  if (!raw) return null;
  const m = raw.match(/^(\d{1,2}):([0-5]\d)$/);
  if (!m) throw new Error("Enter the goal time as hours and minutes, for example 3:45.");
  return Number(m[1]) * 60 + Number(m[2]);
}

async function showNeed() {
  const out = document.getElementById("raceNeed");
  const distance = parseFloat(document.getElementById("raceDist").value);
  if (!out || !(distance > 0)) return;
  try {
    const q = new URLSearchParams({ distance_km: distance, ambition: document.getElementById("raceAmbition").value });
    const goal = goalMinutes();
    const peak = parseFloat(document.getElementById("racePeakKm").value);
    if (goal) q.set("goal_time_min", goal);
    if (peak) q.set("target_peak_km", peak);
    const n = await apiFetch(`/api/race-need?${q}`);
    document.getElementById("raceGoalGroup").style.display = n.goal_time_used ? "" : "none";
    out.textContent = `New daily plan builds to about ${Math.round(n.peak_km)} km a week, with a longest run of about ${Math.round(n.long_km)} km.`;
  } catch (err) {
    out.textContent = err.message;
  }
}

/** Extra race fields to send. Empty while the preview is off, so saved values are left alone. */
export function dailyPlanRaceFields() {
  const ambition = document.getElementById("raceAmbition");
  return ambition ? { ambition: ambition.value, goal_time_min: goalMinutes() } : {};
}

export function fillDailyPlanRaceFields(race) {
  const ambition = document.getElementById("raceAmbition");
  if (!ambition) return;
  ambition.value = race?.ambition || "STRONG";
  const t = Math.round(race?.goal_time_min || 0);
  document.getElementById("raceGoalTime").value = t ? `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}` : "";
  showNeed();
}
