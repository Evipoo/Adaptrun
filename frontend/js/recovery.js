import { state, escHtml, showToast, withBusyButton } from "./state.js";
import { apiFetch } from "./api.js";

const fmtDate = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });

function isoToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function actionButton(action, label, secondary = false) {
  return `<button type="button" class="sm${secondary ? " secondary" : ""}" onclick="respondToPlateau('${action}')">${label}</button>`;
}

function show(el, html) {
  el.innerHTML = html;
  el.style.display = html ? "block" : "none";
}

/* Banner 1: what the plan is doing about recovery right now. */
export function renderRecoveryBanner(data) {
  const el = document.getElementById("deloadBanner");
  if (!el) return;
  const rec = (data.periodization && data.periodization.recovery_status) || {};
  const accepted = data.athlete_recovery;
  const undoable = accepted && isoToday() < accepted.end;
  const undo = undoable ? `<div class="banner-actions">${actionButton("undo", "Undo recovery week", true)}</div>` : "";

  if (rec.active) {
    const cut = Math.round((1 - Number(rec.multiplier)) * 100);
    const until = rec.trigger === "ATHLETE" && undoable ? `until ${escHtml(fmtDate(accepted.end))}` : "until it settles";
    const prolonged = rec.prolonged
      ? " Strain has not settled after two weeks of reduced volume. The plan will not cut further; look for another cause such as sleep, illness or stress."
      : "";
    show(el, `<strong>Recovery day ${rec.day}:</strong> ${escHtml(rec.reason)}. Volume is ${cut}% lower ${until}.${prolonged}${undo}`);
  } else if (undoable) {
    show(el, `<strong>Recovery week starts ${escHtml(fmtDate(accepted.start))}.</strong>${undo}`);
  } else if (data.adaptive_deload && data.adaptive_deload.recommended) {
    show(el, `<strong>Sustained strain detected:</strong> ${escHtml(data.adaptive_deload.reasons.join(" • "))}. This week's volume is already set by your race.`);
  } else {
    show(el, "");
  }
}

/* Banner 2: a suggestion after a long steady stretch. Nothing changes unless the athlete accepts. */
export function renderPlateauNotice(notice) {
  const el = document.getElementById("plateauBanner");
  if (!el) return;
  if (!notice) return show(el, "");
  const weeks = notice.weeks
    .map(w => `Week of ${escHtml(fmtDate(w.start_date))}: ${w.current_km} → <strong>${w.suggested_km} km</strong>`)
    .join("<br/>");
  const spell = Math.floor(notice.days_since_low_load / 7);
  show(el, `
    <strong>${spell} weeks without an easier week.</strong>
    This is a precaution based on time at a steady load, not a detected problem.
    <div style="margin:6px 0;">${notice.days} easier days from ${escHtml(fmtDate(notice.recovery.start))}:<br/>${weeks}</div>
    <div class="banner-actions">${actionButton("accept", "Rebuild to suggested load")}${actionButton("dismiss", "Keep current plan", true)}</div>
  `);
}

const DONE = {
  accept: "Plan rebuilt to the suggested load.",
  dismiss: "Keeping your current plan. Hidden for 2 weeks.",
  undo: "Recovery week undone.",
};

export async function respondToPlateau(action) {
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/recovery/plateau", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action }),
      });
      showToast(DONE[action]);
      await state.onRefreshDashboard();
      if (state.lastCalendarData) await state.onRefreshCalendar();
    } catch (err) {
      showToast(`Could not update recovery: ${err.message}`, true);
    }
  });
}
