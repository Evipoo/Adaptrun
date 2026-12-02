import { state, localIsoDate, escHtml, showToast, withBusyButton, updateActivePreset, isTreadmillEnabled } from "./state.js";
import { apiFetch } from "./api.js";

const checkedStretchIds = new Set();
const activeAltStretchIds = new Set();

function resolveStretchDisplay(st) {
  if (st && st.alternative && activeAltStretchIds.has(st.id)) {
    return {
      isAlt: true,
      name: st.alternative.name,
      cue: st.alternative.cue,
      otherName: st.name,
      otherCue: st.cue,
      whenToUse: st.alternative.when_to_use || "",
    };
  }
  return {
    isAlt: false,
    name: st ? st.name : "",
    cue: st ? st.cue : "",
    otherName: (st && st.alternative) ? st.alternative.name : "",
    otherCue: (st && st.alternative) ? st.alternative.cue : "",
    whenToUse: (st && st.alternative) ? (st.alternative.when_to_use || "") : "",
  };
}

const timer = {
  active: false,
  paused: false,
  soundEnabled: true,
  segments: [],
  segIdx: 0,
  remainingSec: 0,
  intervalId: null,
};

function playChime(freq = 660, durMs = 160) {
  if (!timer.soundEnabled) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + durMs / 1000);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + durMs / 1000);
    setTimeout(() => { try { ctx.close(); } catch (_) {} }, durMs + 100);
  } catch (_) {}
}

function fmtClock(sec) {
  const s = Math.max(0, Math.round(Number(sec || 0)));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function buildTimerSegments(stretches) {
  const segs = [];
  (stretches || []).forEach((st, idx) => {
    if (st.bilateral) {
      segs.push({ stretchIdx: idx, stretch: st, side: "Left Side", totalSec: st.sec_per_side });
      segs.push({ stretchIdx: idx, stretch: st, side: "Right Side", totalSec: st.sec_per_side });
    } else {
      segs.push({ stretchIdx: idx, stretch: st, side: "Hold / Flow", totalSec: st.total_sec });
    }
  });
  return segs;
}

function renderTimerCard() {
  const el = document.getElementById("mobilityTimerCard");
  if (!el) return;
  if (!timer.active || !timer.segments.length) {
    el.style.display = "none";
    return;
  }
  const seg = timer.segments[timer.segIdx];
  const disp = resolveStretchDisplay(seg.stretch);
  const fracRem = seg.totalSec > 0 ? Math.min(1, Math.max(0, timer.remainingSec / seg.totalSec)) : 0;
  const pct = (1 - fracRem) * 100;
  const ringR = 54;
  const ringCirc = 2 * Math.PI * ringR;
  const ringOffset = +(ringCirc * (1 - fracRem)).toFixed(1);
  el.style.display = "block";
  el.innerHTML = `
    <div class="mobility-timer-layout">
      <div class="breathing-ring-wrap${timer.paused ? " is-paused" : ""}" aria-label="Guided countdown timer with breathing halo">
        <div class="breathing-halo"></div>
        <svg class="mobility-ring-svg" viewBox="0 0 132 132" aria-hidden="true">
          <circle class="mr-track" cx="66" cy="66" r="${ringR}"></circle>
          <circle class="mr-fill" cx="66" cy="66" r="${ringR}" stroke-dasharray="${ringCirc.toFixed(1)}" stroke-dashoffset="${ringOffset}"></circle>
        </svg>
        <div class="mobility-ring-center">
          <div class="mobility-clock">${fmtClock(timer.remainingSec)}</div>
          <div class="breathing-cue">${timer.paused ? "PAUSED" : "INHALE · EXHALE"}</div>
        </div>
      </div>
      <div style="flex:1 1 300px;min-width:0;">
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:5px;">
          <span class="badge green">Step ${timer.segIdx + 1} / ${timer.segments.length}</span>
          <span class="badge purple">${escHtml(seg.side)}</span>
          <span class="badge blue">${escHtml(seg.stretch.target_area)}</span>
          ${disp.isAlt ? `<span class="badge amber">Alternative Active</span>` : ""}
        </div>
        <h3 style="margin:2px 0 6px;font-size:1.2rem;">${escHtml(disp.name)}</h3>
        <div class="mobility-progress-track"><div class="mobility-progress-fill" style="width:${pct.toFixed(1)}%;"></div></div>
        <p class="stretch-cue" style="margin-bottom:12px;">${escHtml(disp.cue)}</p>
        <div class="mobility-actions">
          <button type="button" class="hero-cta" onclick="toggleMobilityTimerPause()">${timer.paused ? "Resume" : "Pause"}</button>
          <button type="button" class="secondary sm" onclick="stepMobilityTimer(-1)">Prev</button>
          <button type="button" class="secondary sm" onclick="stepMobilityTimer(1)">Next</button>
          ${seg.stretch.alternative ? `<button type="button" class="secondary sm" onclick="toggleStretchAlt('${escHtml(seg.stretch.id)}')">${disp.isAlt ? "Use Primary" : "Swap Alt"}</button>` : ""}
          <button type="button" class="secondary sm" onclick="toggleMobilitySound()">Chime: ${timer.soundEnabled ? "ON" : "OFF"}</button>
          <button type="button" class="danger sm" onclick="stopMobilityTimer()">Stop Timer</button>
        </div>
      </div>
    </div>
  `;
}

function highlightActiveStretchCard() {
  const activeStretchIdx = (timer.active && timer.segments[timer.segIdx]) ? timer.segments[timer.segIdx].stretchIdx : -1;
  document.querySelectorAll(".stretch-card[data-stretch-idx]").forEach(card => {
    const idx = parseInt(card.getAttribute("data-stretch-idx"), 10);
    card.classList.toggle("active-timer", idx === activeStretchIdx);
  });
}

function tickTimer() {
  if (!timer.active || timer.paused) return;
  timer.remainingSec -= 1;
  if (timer.remainingSec <= 0) {
    const curSeg = timer.segments[timer.segIdx];
    const nextSeg = timer.segments[timer.segIdx + 1];
    if (curSeg && (!nextSeg || nextSeg.stretchIdx !== curSeg.stretchIdx)) {
      checkedStretchIds.add(curSeg.stretch.id);
      const cb = document.querySelector(`[data-stretch-check="${curSeg.stretch.id}"]`);
      if (cb) {
        cb.checked = true;
        const card = cb.closest(".stretch-card");
        if (card) card.classList.add("checked");
      }
    }
    if (timer.segIdx + 1 < timer.segments.length) {
      timer.segIdx += 1;
      timer.remainingSec = timer.segments[timer.segIdx].totalSec;
      playChime(nextSeg && curSeg && nextSeg.stretchIdx === curSeg.stretchIdx ? 580 : 740, 180);
      renderTimerCard();
      highlightActiveStretchCard();
    } else {
      playChime(880, 260);
      stopMobilityTimer();
      showToast("Daily running stretches complete! Marking today done.");
      const plan = state.lastMobilityData;
      if (plan && !(plan.streak && plan.streak.completed_today)) {
        toggleMobilityCompletedToday(true);
      }
    }
    return;
  }
  renderTimerCard();
}

export function startMobilityTimer(stretchIdx = 0) {
  const plan = state.lastMobilityData;
  if (!plan || !Array.isArray(plan.stretches) || !plan.stretches.length) return;
  stopMobilityTimer();
  timer.segments = buildTimerSegments(plan.stretches);
  const startSeg = timer.segments.findIndex(s => s.stretchIdx === Number(stretchIdx));
  timer.segIdx = startSeg >= 0 ? startSeg : 0;
  timer.remainingSec = timer.segments[timer.segIdx].totalSec;
  timer.active = true;
  timer.paused = false;
  playChime(660, 140);
  renderTimerCard();
  highlightActiveStretchCard();
  timer.intervalId = setInterval(tickTimer, 1000);
  const card = document.getElementById("mobilityTimerCard");
  if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

export function toggleMobilityTimerPause() {
  if (!timer.active) return;
  timer.paused = !timer.paused;
  renderTimerCard();
}

export function stepMobilityTimer(delta) {
  if (!timer.active || !timer.segments.length) return;
  const next = Math.max(0, Math.min(timer.segments.length - 1, timer.segIdx + Number(delta || 0)));
  timer.segIdx = next;
  timer.remainingSec = timer.segments[timer.segIdx].totalSec;
  playChime(620, 120);
  renderTimerCard();
  highlightActiveStretchCard();
}

export function toggleMobilitySound() {
  timer.soundEnabled = !timer.soundEnabled;
  if (timer.soundEnabled) playChime(660, 110);
  renderTimerCard();
}

export function stopMobilityTimer() {
  if (timer.intervalId) {
    clearInterval(timer.intervalId);
    timer.intervalId = null;
  }
  timer.active = false;
  timer.paused = false;
  renderTimerCard();
  highlightActiveStretchCard();
}

export function toggleStretchCheck(stretchId) {
  if (!stretchId) return;
  if (checkedStretchIds.has(stretchId)) {
    checkedStretchIds.delete(stretchId);
  } else {
    checkedStretchIds.add(stretchId);
  }
  const card = document.querySelector(`.stretch-card[data-stretch-id="${stretchId}"]`);
  if (card) card.classList.toggle("checked", checkedStretchIds.has(stretchId));
}

export function toggleStretchAlt(stretchId) {
  if (!stretchId) return;
  if (activeAltStretchIds.has(stretchId)) {
    activeAltStretchIds.delete(stretchId);
  } else {
    activeAltStretchIds.add(stretchId);
  }
  if (state.lastMobilityData) renderMobility(state.lastMobilityData);
  if (timer.active) renderTimerCard();
}

export function renderMobility(plan) {
  if (!plan) return;
  state.lastMobilityData = plan;
  updateActivePreset("data-mobmode", plan.mode || state.mobilityMode);
  updateActivePreset("data-mobmin", plan.target_minutes || state.mobilityMinutes);

  const badgeEl = document.getElementById("mobilityFocusBadge");
  if (badgeEl) {
    badgeEl.innerText = `${plan.focus_badge || "DAILY"} • ~${plan.estimated_total_min ?? plan.target_minutes}m`;
    badgeEl.className = `badge ${plan.mode === "pre_run" ? "blue" : "green"}`;
  }

  const streak = plan.streak || {};
  const doneToday = !!streak.completed_today;
  const sumEl = document.getElementById("mobilityHeaderSummary");
  if (sumEl) {
    sumEl.innerHTML = `
      <div style="flex:1 1 380px;">
        <div style="font-size:1.05rem;font-weight:800;color:var(--cream);margin-bottom:4px;">${escHtml(plan.focus_title || "Daily Running Stretches")}</div>
        <div class="kpi-sub" style="margin-bottom:6px;">${escHtml(plan.rationale || "")}</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <span class="badge blue">Context: ${escHtml(plan.workout_context || "DAILY")}</span>
          <span class="badge purple">Streak: ${streak.streak_days ?? 0}d</span>
          <span class="badge green">Last 7d: ${streak.completed_last_7d ?? 0}/7</span>
          <span class="kpi-sub">${escHtml(plan.safety_note || "")}</span>
        </div>
      </div>
      <div class="mobility-actions">
        <button type="button" class="hero-cta" onclick="startMobilityTimer(0)">Start Guided Timer (~${plan.estimated_total_min ?? 8}m)</button>
        <button type="button" class="${doneToday ? "secondary active" : "secondary"}" onclick="toggleMobilityCompletedToday()">${doneToday ? "✓ Completed Today" : "Mark Today Complete"}</button>
      </div>
    `;
  }

  const nigEl = document.getElementById("mobilityNiggleBanner");
  if (nigEl) {
    const nigs = Array.isArray(plan.niggle_alerts) ? plan.niggle_alerts : [];
    if (nigs.length) {
      nigEl.style.display = "block";
      nigEl.innerHTML = `<strong>Targeted Niggle Focus:</strong> Detected recent notes for ${nigs.map(n => `<strong>${escHtml(n.area)}</strong> (${escHtml(n.source_date)})`).join(", ")}. Matching stretches are pinned first below — keep tension mild and pain-free.`;
    } else {
      nigEl.style.display = "none";
    }
  }

  const gridEl = document.getElementById("mobilityCardsGrid");
  if (!gridEl) return;
  const items = Array.isArray(plan.stretches) ? plan.stretches : [];
  if (!items.length) {
    gridEl.innerHTML = `<div class="empty-state"><strong>No mobility drills available</strong></div>`;
    return;
  }

  gridEl.innerHTML = items.map((st, idx) => {
    const isChecked = checkedStretchIds.has(st.id) || doneToday;
    const disp = resolveStretchDisplay(st);
    const cls = [
      "stretch-card",
      st.priority ? "priority" : "",
      isChecked ? "checked" : "",
      disp.isAlt ? "using-alt" : "",
    ].filter(Boolean).join(" ");
    const altHtml = st.alternative ? `
      <details class="stretch-alt-box">
        <summary class="stretch-alt-summary">
          <span><strong>${disp.isAlt ? "Primary Option" : "Same-Muscle Alternative"}:</strong> ${escHtml(disp.otherName)}</span>
          <button type="button" class="secondary sm stretch-alt-swap-btn" data-swap-stretch-alt="${escHtml(st.id)}">${disp.isAlt ? "Use Primary" : "Swap In"}</button>
        </summary>
        <div class="stretch-alt-body">
          <div style="margin-bottom:4px;">${escHtml(disp.otherCue)}</div>
          ${disp.whenToUse ? `<div class="kpi-sub">${escHtml(disp.whenToUse)}</div>` : ""}
        </div>
      </details>
    ` : "";
    return `
      <div class="${cls}" data-stretch-idx="${idx}" data-stretch-id="${escHtml(st.id)}">
        <div>
          <div class="stretch-card-head">
            <label class="stretch-check-label">
              <input type="checkbox" data-stretch-check="${escHtml(st.id)}" ${isChecked ? "checked" : ""} onchange="toggleStretchCheck('${escHtml(st.id)}')" />
              <span>${idx + 1}. ${escHtml(disp.name)}</span>
            </label>
            <span class="badge blue mono" style="white-space:nowrap;">${escHtml(st.duration_label)}</span>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin:7px 0 8px;">
            <span class="badge green">${escHtml(st.target_area)}</span>
            ${disp.isAlt ? `<span class="badge purple">Alternative</span>` : ""}
            ${st.priority ? `<span class="badge amber">Niggle Priority</span>` : ""}
          </div>
          <p class="stretch-cue">${escHtml(disp.cue)}</p>
        </div>
        <div>
          <div class="stretch-why"><strong>Why today:</strong> ${escHtml(st.why)}</div>
          ${altHtml}
          <div style="display:flex;justify-content:flex-end;margin-top:8px;">
            <button type="button" class="secondary sm" onclick="startMobilityTimer(${idx})">Start Timer Here</button>
          </div>
        </div>
      </div>
    `;
  }).join("");
  highlightActiveStretchCard();
}

export function renderStrengthPrehab(plan) {
  if (!plan) return;
  state.lastStrengthData = plan;
  if (state.mobilityMode !== "strength") return;
  stopMobilityTimer();
  updateActivePreset("data-mobmode", "strength");
  document.querySelectorAll("[data-mobmin]").forEach(el => { el.style.display = "none"; });

  const badgeEl = document.getElementById("mobilityFocusBadge");
  if (badgeEl) {
    badgeEl.innerText = `STRENGTH • ${plan.completed_this_week ?? 0}/${plan.target_sessions_per_week ?? 2} This Week`;
    badgeEl.className = `badge ${plan.lift_safe_today ? "green" : "amber"}`;
  }
  const nigEl = document.getElementById("mobilityNiggleBanner");
  if (nigEl) nigEl.style.display = "none";

  const doneToday = !!plan.completed_today;
  const sumEl = document.getElementById("mobilityHeaderSummary");
  if (sumEl) {
    sumEl.innerHTML = `
      <div style="flex:1 1 380px;">
        <div style="font-size:1.05rem;font-weight:800;color:var(--cream);margin-bottom:4px;">${escHtml(plan.phase_label)} (~${plan.estimated_minutes}m)</div>
        <div class="kpi-sub" style="margin-bottom:6px;">${escHtml(plan.timing_note)}</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <span class="badge blue">Phase: ${escHtml(plan.macrocycle_phase || "Build")}</span>
          <span class="badge purple">Recommended Days: ${escHtml((plan.recommended_days || []).join(", ") || "Paused")}</span>
          <span class="badge ${plan.lift_safe_today ? "green" : "amber"}">${plan.lift_safe_today ? "Safe to Lift Today" : "Keep Legs Fresh Today"}</span>
        </div>
      </div>
      <div class="mobility-actions">
        <button type="button" class="${doneToday ? "secondary active" : "hero-cta"}" onclick="toggleStrengthCompletedToday()">${doneToday ? "✓ Logged Strength Today" : "Mark Strength Done Today"}</button>
      </div>
    `;
  }

  const gridEl = document.getElementById("mobilityCardsGrid");
  if (!gridEl) return;
  const exs = Array.isArray(plan.exercises) ? plan.exercises : [];
  gridEl.innerHTML = exs.map((ex, idx) => `
    <div class="stretch-card ${doneToday ? "checked" : ""}">
      <div>
        <div class="stretch-card-head">
          <strong style="color:var(--cream);font-size:0.96rem;">${idx + 1}. ${escHtml(ex.name)}</strong>
          <span class="badge purple mono" style="white-space:nowrap;">${escHtml(ex.prescription)}</span>
        </div>
        <div style="margin:7px 0 8px;"><span class="badge green">${escHtml(ex.target_area)}</span></div>
        <p class="stretch-cue">${escHtml(ex.cue)}</p>
      </div>
      <div class="stretch-why"><strong>Runner benefit:</strong> ${escHtml(ex.benefit)}</div>
    </div>
  `).join("");
}

export async function toggleStrengthCompletedToday() {
  const curDone = !!(state.lastStrengthData && state.lastStrengthData.completed_today);
  return withBusyButton(async () => {
    try {
      const json = await apiFetch("/api/strength/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day: localIsoDate(0), completed: !curDone }),
      });
      if (json.strength_prehab) {
        state.lastStrengthData = json.strength_prehab;
        renderStrengthPrehab(json.strength_prehab);
      }
      showToast(!curDone ? "Strength & prehab session logged for today." : "Today's strength check-in unmarked.");
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to update strength log: ${err.message}`, true);
    }
  });
}

let mobilityReqSeq = 0;

export async function refreshMobility() {
  const reqId = ++mobilityReqSeq;
  const reqMode = state.mobilityMode;
  if (reqMode === "strength") {
    try {
      const data = await apiFetch("/api/strength");
      if (reqId !== mobilityReqSeq || state.mobilityMode !== "strength") return;
      renderStrengthPrehab(data);
    } catch (err) {
      if (reqId !== mobilityReqSeq || state.mobilityMode !== "strength") return;
      const gridEl = document.getElementById("mobilityCardsGrid");
      if (gridEl) gridEl.innerHTML = `<div class="empty-state"><strong>Unable to load Strength &amp; Prehab</strong>${escHtml(err.message)}</div>`;
    }
    return;
  }
  document.querySelectorAll("[data-mobmin]").forEach(el => { el.style.display = ""; });
  const planned = document.getElementById("plannedSelect").value;
  const modality = document.getElementById("modalitySelect").value;
  const tm = isTreadmillEnabled() ? "true" : "false";
  try {
    const data = await apiFetch(
      `/api/mobility?mode=${encodeURIComponent(reqMode)}&minutes=${state.mobilityMinutes}&planned_type=${planned}&modality=${modality}&indoor_treadmill=${tm}`
    );
    if (reqId !== mobilityReqSeq || state.mobilityMode === "strength") return;
    stopMobilityTimer();
    renderMobility(data);
  } catch (err) {
    if (reqId !== mobilityReqSeq || state.mobilityMode === "strength") return;
    const gridEl = document.getElementById("mobilityCardsGrid");
    if (gridEl) gridEl.innerHTML = `<div class="empty-state"><strong>Unable to load Daily Stretches</strong>${escHtml(err.message)}</div>`;
  }
}

export function setMobilityMode(mode) {
  if (mode === "strength") {
    state.mobilityMode = "strength";
    updateActivePreset("data-mobmode", "strength");
    if (state.lastStrengthData) renderStrengthPrehab(state.lastStrengthData);
    else refreshMobility();
    return;
  }
  document.querySelectorAll("[data-mobmin]").forEach(el => { el.style.display = ""; });
  state.mobilityMode = mode === "pre_run" ? "pre_run" : "post_run";
  if (state.mobilityMode === "pre_run" && state.mobilityMinutes > 5) {
    state.mobilityMinutes = 5;
  }
  updateActivePreset("data-mobmode", state.mobilityMode);
  updateActivePreset("data-mobmin", state.mobilityMinutes);
  refreshMobility();
}

export function setMobilityMinutes(mins) {
  state.mobilityMinutes = Math.max(5, Math.min(10, parseInt(mins, 10) || 8));
  updateActivePreset("data-mobmin", state.mobilityMinutes);
  refreshMobility();
}

export async function toggleMobilityCompletedToday(forceValue = null) {
  const curDone = !!(state.lastMobilityData && state.lastMobilityData.streak && state.lastMobilityData.streak.completed_today);
  const nextVal = forceValue !== null ? !!forceValue : !curDone;
  return withBusyButton(async () => {
    try {
      const json = await apiFetch("/api/mobility/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ day: localIsoDate(0), completed: nextVal }),
      });
      if (state.lastMobilityData) {
        state.lastMobilityData.streak = json.streak;
        renderMobility(state.lastMobilityData);
      }
      showToast(nextVal ? `Mobility logged! Streak: ${json.streak.streak_days}d.` : "Today's mobility completion unmarked.");
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to update mobility log: ${err.message}`, true);
    }
  });
}
