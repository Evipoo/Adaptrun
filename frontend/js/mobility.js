import { state, localIsoDate, escHtml, showToast, withBusyButton, updateActivePreset, isTreadmillEnabled } from "./state.js";
import { apiFetch } from "./api.js";

const checkedStretchIds = new Set();
const activeAltStretchIds = new Set();
const strengthSetsDone = new Map(); // exId -> Set<number>

let prefsHydrated = false;
let libraryPickerState = {
  open: false,
  swapIdx: null, // null = Add mode, number = Swap at index
  filterText: "",
};

function getPrefs() {
  if (!state.mobilityPrefs) {
    state.mobilityPrefs = {
      preferred_alts: [],
      sound_enabled: true,
      voice_enabled: false,
      transition_sec: 5,
      hold_scale: 1.0,
      rest_sec: 45,
    };
  }
  return state.mobilityPrefs;
}

function hydratePrefsFromPayload(prefs) {
  if (!prefs || typeof prefs !== "object") return;
  const merged = {
    preferred_alts: Array.isArray(prefs.preferred_alts) ? [...prefs.preferred_alts] : [],
    sound_enabled: prefs.sound_enabled !== undefined ? !!prefs.sound_enabled : true,
    voice_enabled: prefs.voice_enabled !== undefined ? !!prefs.voice_enabled : false,
    transition_sec: Number.isFinite(Number(prefs.transition_sec)) ? Number(prefs.transition_sec) : 5,
    hold_scale: Number.isFinite(Number(prefs.hold_scale)) ? Number(prefs.hold_scale) : 1.0,
    rest_sec: Number.isFinite(Number(prefs.rest_sec)) ? Number(prefs.rest_sec) : 45,
  };
  state.mobilityPrefs = merged;
  timer.soundEnabled = merged.sound_enabled;
  timer.voiceEnabled = merged.voice_enabled;
  timer.transitionSec = merged.transition_sec;
  timer.holdScale = merged.hold_scale;
  strengthRest.defaultSec = merged.rest_sec;
  if (!prefsHydrated) {
    activeAltStretchIds.clear();
    merged.preferred_alts.forEach(id => activeAltStretchIds.add(id));
    prefsHydrated = true;
  }
}

async function saveMobilityPrefs(partial) {
  const cur = getPrefs();
  Object.assign(cur, partial);
  try {
    const res = await apiFetch("/api/mobility/prefs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(partial),
    });
    if (res && res.prefs) {
      state.mobilityPrefs = res.prefs;
    }
  } catch (_) {
    // Non-blocking: UI already updated optimistically
  }
}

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

function scaledSec(rawSec) {
  const scale = Number(getPrefs().hold_scale || 1.0);
  return Math.max(15, Math.round((Number(rawSec || 30) * scale) / 5) * 5);
}

function formatStretchDurationLabel(st) {
  const perSide = scaledSec(st.sec_per_side || st.total_sec || 30);
  return st.bilateral ? `${perSide}s / side` : `${perSide}s`;
}

// ---------------------------------------------------------------------------
// GUIDED SESSION TIMER (Inline + Fullscreen Focus, Transitions, Voice, WakeLock)
// ---------------------------------------------------------------------------
const timer = {
  active: false,
  paused: false,
  fullscreen: false,
  inTransition: false,
  transitionLabel: "",
  soundEnabled: true,
  voiceEnabled: false,
  transitionSec: 5,
  holdScale: 1.0,
  segments: [],
  segIdx: 0,
  remainingSec: 0,
  phaseTotalSec: 0,
  intervalId: null,
  wakeLock: null,
};

async function acquireWakeLock() {
  if (!navigator.wakeLock || typeof navigator.wakeLock.request !== "function") return;
  try {
    if (timer.wakeLock) return;
    timer.wakeLock = await navigator.wakeLock.request("screen");
    timer.wakeLock.addEventListener("release", () => { timer.wakeLock = null; });
  } catch (_) {
    timer.wakeLock = null;
  }
}

async function releaseWakeLock() {
  try {
    if (timer.wakeLock) {
      await timer.wakeLock.release();
      timer.wakeLock = null;
    }
  } catch (_) {
    timer.wakeLock = null;
  }
}

function speakCue(text) {
  if (!timer.voiceEnabled || !text) return;
  try {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(String(text));
    utter.rate = 1.0;
    utter.pitch = 1.0;
    window.speechSynthesis.speak(utter);
  } catch (_) {}
}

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
    const sec = scaledSec(st.sec_per_side || st.total_sec || 30);
    if (st.bilateral) {
      segs.push({ stretchIdx: idx, stretch: st, side: "Left Side", mirror: false, totalSec: sec });
      segs.push({ stretchIdx: idx, stretch: st, side: "Right Side", mirror: true, totalSec: sec });
    } else {
      segs.push({ stretchIdx: idx, stretch: st, side: "Hold / Flow", mirror: false, totalSec: sec });
    }
  });
  return segs;
}

function beginSegment(idx, withTransition = false, transitionLabel = "Get Ready") {
  timer.segIdx = idx;
  const seg = timer.segments[idx];
  if (!seg) return;
  const disp = resolveStretchDisplay(seg.stretch);
  if (withTransition && timer.transitionSec > 0) {
    timer.inTransition = true;
    timer.transitionLabel = transitionLabel;
    timer.remainingSec = timer.transitionSec;
    timer.phaseTotalSec = timer.transitionSec;
    playChime(520, 140);
    speakCue(`${transitionLabel}: ${disp.name}, ${seg.side}`);
  } else {
    timer.inTransition = false;
    timer.transitionLabel = "";
    timer.remainingSec = seg.totalSec;
    timer.phaseTotalSec = seg.totalSec;
    playChime(660, 160);
    speakCue(`Begin ${disp.name}, ${seg.side}`);
  }
  renderTimerCard();
  highlightActiveStretchCard();
}

function renderTimerCard() {
  const el = document.getElementById("mobilityTimerCard");
  if (!el) return;
  if (!timer.active || !timer.segments.length) {
    el.style.display = "none";
    el.classList.remove("is-fullscreen", "is-transition");
    document.body.style.overflow = "";
    return;
  }
  const seg = timer.segments[timer.segIdx];
  const nextSeg = timer.segments[timer.segIdx + 1] || null;
  const disp = resolveStretchDisplay(seg.stretch);
  const nextDisp = nextSeg ? resolveStretchDisplay(nextSeg.stretch) : null;

  const phaseTotal = Math.max(1, timer.phaseTotalSec || seg.totalSec);
  const fracRem = Math.min(1, Math.max(0, timer.remainingSec / phaseTotal));
  const pct = (1 - fracRem) * 100;

  el.style.display = "block";
  el.classList.toggle("is-fullscreen", timer.fullscreen);
  el.classList.toggle("is-transition", timer.inTransition);
  document.body.style.overflow = timer.fullscreen ? "hidden" : "";

  const voiceSupported = typeof window !== "undefined" && ("speechSynthesis" in window);

  el.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:14px;">
      <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;">
        <div>
          <div class="sw-kicker">${String(timer.segIdx + 1).padStart(2, "0")} / ${String(timer.segments.length).padStart(2, "0")} &middot; ${escHtml(seg.stretch.target_area)} &middot; ${escHtml(seg.side)}${timer.inTransition ? ` &middot; ${escHtml(timer.transitionLabel)}` : ""}</div>
          <h2 style="font-size:${timer.fullscreen ? "32px" : "22px"};font-weight:800;text-transform:uppercase;letter-spacing:-0.015em;margin:3px 0 0;">${escHtml(disp.name)}</h2>
        </div>
        ${seg.stretch.alternative ? `<button type="button" class="sw-text-act" onclick="toggleStretchAlt('${escHtml(seg.stretch.id)}')">${disp.isAlt ? "Use Primary &harr;" : "Use Alt &harr;"}</button>` : ""}
      </div>
      <div class="stage-pose-split">
        <div style="min-width:${timer.fullscreen ? "220px" : "180px"};">
          <div class="mobility-clock">${fmtClock(timer.remainingSec)}</div>
          <div class="timer-track"><div class="timer-fill" style="width:${pct.toFixed(1)}%;"></div></div>
        </div>
        <div style="border-left:1px solid var(--s-line);padding-left:20px;display:flex;flex-direction:column;gap:6px;">
          <div style="font-size:${timer.fullscreen ? "17px" : "14px"};color:var(--s-ink);line-height:1.5;">${escHtml(disp.cue)}</div>
          <div class="mono" style="font-size:11px;color:var(--s-muted);">${timer.paused ? "PAUSED" : "HOLD & BREATHE"} &middot; UP NEXT: ${nextSeg ? `${escHtml(nextDisp.name)} (${escHtml(nextSeg.side)}, ${nextSeg.totalSec}s)` : "Routine Complete"}</div>
        </div>
      </div>
      <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding-top:10px;border-top:1px solid var(--s-line);">
        <div style="display:flex;flex-wrap:wrap;gap:8px;">
          <button type="button" class="sw-cta" onclick="toggleMobilityTimerPause()">${timer.paused ? "Resume" : "Pause"}</button>
          <button type="button" class="sw-btn-line" onclick="stepMobilityTimer(-1)">&larr; Prev</button>
          <button type="button" class="sw-btn-line" onclick="stepMobilityTimer(1)">${timer.inTransition ? "Skip Wait" : "Next &rarr;"}</button>
          <button type="button" class="sw-btn-line" onclick="toggleMobilityFullscreen()">${timer.fullscreen ? "Exit Focus" : "Focus Fullscreen"}</button>
          <button type="button" class="danger sm" onclick="stopMobilityTimer()">Stop</button>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;">
          <button type="button" class="sw-text-act" onclick="toggleMobilitySound()">Chime ${timer.soundEnabled ? "ON" : "OFF"}</button>
          ${voiceSupported ? `<button type="button" class="sw-text-act" onclick="toggleMobilityVoice()">Voice ${timer.voiceEnabled ? "ON" : "OFF"}</button>` : ""}
          <button type="button" class="sw-text-act" onclick="cycleMobilityTransition()">Wait ${timer.transitionSec}s</button>
          <button type="button" class="sw-text-act" onclick="cycleMobilityHoldScale()">Hold ${timer.holdScale}&times;</button>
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
    if (timer.inTransition) {
      beginSegment(timer.segIdx, false);
      return;
    }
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
      const sameStretch = !!(nextSeg && curSeg && nextSeg.stretchIdx === curSeg.stretchIdx);
      const label = sameStretch ? "Switch Sides" : "Next Stretch";
      beginSegment(timer.segIdx + 1, timer.transitionSec > 0, label);
    } else {
      playChime(880, 260);
      speakCue("Daily running stretches complete. Great work.");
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
  const prefs = getPrefs();
  timer.soundEnabled = !!prefs.sound_enabled;
  timer.voiceEnabled = !!prefs.voice_enabled;
  timer.transitionSec = Number(prefs.transition_sec ?? 5);
  timer.holdScale = Number(prefs.hold_scale ?? 1.0);
  timer.segments = buildTimerSegments(plan.stretches);
  const startSeg = timer.segments.findIndex(s => s.stretchIdx === Number(stretchIdx));
  const idx = startSeg >= 0 ? startSeg : 0;
  timer.active = true;
  timer.paused = false;
  timer.fullscreen = false;
  acquireWakeLock();
  beginSegment(idx, timer.transitionSec > 0, "Get Ready");
  timer.intervalId = setInterval(tickTimer, 1000);
  const card = document.getElementById("mobilityTimerCard");
  if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

export function toggleMobilityTimerPause() {
  if (!timer.active) return;
  timer.paused = !timer.paused;
  if (timer.paused) releaseWakeLock();
  else acquireWakeLock();
  renderTimerCard();
}

export function stepMobilityTimer(delta) {
  if (!timer.active || !timer.segments.length) return;
  if (delta > 0 && timer.inTransition) {
    beginSegment(timer.segIdx, false);
    return;
  }
  const next = Math.max(0, Math.min(timer.segments.length - 1, timer.segIdx + Number(delta || 0)));
  beginSegment(next, false);
}

export function toggleMobilityFullscreen() {
  if (!timer.active) return;
  timer.fullscreen = !timer.fullscreen;
  renderTimerCard();
}

export function toggleMobilitySound() {
  timer.soundEnabled = !timer.soundEnabled;
  if (timer.soundEnabled) playChime(660, 110);
  saveMobilityPrefs({ sound_enabled: timer.soundEnabled });
  renderTimerCard();
}

export function toggleMobilityVoice() {
  timer.voiceEnabled = !timer.voiceEnabled;
  if (timer.voiceEnabled) speakCue("Voice cues enabled");
  saveMobilityPrefs({ voice_enabled: timer.voiceEnabled });
  renderTimerCard();
}

export function cycleMobilityTransition() {
  const options = [0, 5, 8];
  const curIdx = options.indexOf(timer.transitionSec);
  timer.transitionSec = options[(curIdx + 1) % options.length];
  saveMobilityPrefs({ transition_sec: timer.transitionSec });
  renderTimerCard();
}

export function cycleMobilityHoldScale() {
  const options = [0.75, 1.0, 1.25];
  const curIdx = options.indexOf(Number(timer.holdScale));
  timer.holdScale = options[(curIdx + 1) % options.length];
  saveMobilityPrefs({ hold_scale: timer.holdScale });
  if (state.lastMobilityData) {
    if (timer.active) {
      const curStretchIdx = timer.segments[timer.segIdx] ? timer.segments[timer.segIdx].stretchIdx : 0;
      timer.segments = buildTimerSegments(state.lastMobilityData.stretches);
      const nextIdx = Math.min(timer.segIdx, timer.segments.length - 1);
      timer.segIdx = nextIdx >= 0 ? nextIdx : 0;
      if (!timer.inTransition && timer.segments[timer.segIdx]) {
        timer.phaseTotalSec = timer.segments[timer.segIdx].totalSec;
        timer.remainingSec = Math.min(timer.remainingSec, timer.phaseTotalSec);
      }
      renderTimerCard();
    }
    renderMobility(state.lastMobilityData);
  }
}

export function stopMobilityTimer() {
  if (timer.intervalId) {
    clearInterval(timer.intervalId);
    timer.intervalId = null;
  }
  timer.active = false;
  timer.paused = false;
  timer.fullscreen = false;
  timer.inTransition = false;
  releaseWakeLock();
  try {
    if (typeof window !== "undefined" && ("speechSynthesis" in window)) {
      window.speechSynthesis.cancel();
    }
  } catch (_) {}
  renderTimerCard();
  highlightActiveStretchCard();
}

// Keyboard shortcuts for active guided session
if (typeof document !== "undefined") {
  document.addEventListener("keydown", (e) => {
    if (!timer.active) return;
    const tag = (e.target && e.target.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (e.key === " " || e.code === "Space") {
      e.preventDefault();
      toggleMobilityTimerPause();
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      stepMobilityTimer(1);
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      stepMobilityTimer(-1);
    } else if (e.key === "f" || e.key === "F") {
      e.preventDefault();
      toggleMobilityFullscreen();
    } else if (e.key === "Escape" && timer.fullscreen) {
      e.preventDefault();
      toggleMobilityFullscreen();
    }
  });
}

// ---------------------------------------------------------------------------
// STRETCH CARDS, 14-DAY STREAK STRIP, FOCUS CHIPS & LIBRARY PICKER
// ---------------------------------------------------------------------------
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
  saveMobilityPrefs({ preferred_alts: Array.from(activeAltStretchIds) });
  if (state.lastMobilityData) renderMobility(state.lastMobilityData);
  if (timer.active) renderTimerCard();
}

function renderStreakStripHtml(streak) {
  const recentSet = new Set(Array.isArray(streak && streak.recent_dates) ? streak.recent_dates : []);
  const cells = [];
  for (let offset = -13; offset <= 0; offset += 1) {
    const iso = localIsoDate(offset);
    const done = recentSet.has(iso);
    const isToday = offset === 0;
    const cls = ["streak-sq", "streak-day-cell", done ? "done" : "", isToday ? "today" : ""].filter(Boolean).join(" ");
    cells.push(`<div class="${cls}" title="${iso}${done ? " — completed" : ""}"></div>`);
  }
  return `<div class="streak-strip" aria-label="14-day mobility completion history">${cells.join("")}</div>`;
}

function recomputePlanTotals(plan) {
  if (!plan || !Array.isArray(plan.stretches)) return;
  let totalSec = 0;
  plan.stretches.forEach(st => {
    const per = scaledSec(st.sec_per_side || st.total_sec || 30);
    totalSec += st.bilateral ? per * 2 : per;
  });
  plan.estimated_total_sec = totalSec;
  plan.estimated_total_min = Math.round((totalSec / 60) * 10) / 10;
}

export function removeStretchFromSession(idx) {
  const plan = state.lastMobilityData;
  if (!plan || !Array.isArray(plan.stretches) || plan.stretches.length <= 1) {
    showToast("Keep at least 1 stretch in the routine.", true);
    return;
  }
  plan.stretches.splice(Number(idx), 1);
  recomputePlanTotals(plan);
  if (timer.active) stopMobilityTimer();
  renderMobility(plan);
}

export async function openMobilityLibraryPicker(swapIdx = null) {
  const mode = state.mobilityMode === "pre_run" ? "pre_run" : "post_run";
  libraryPickerState = { open: true, swapIdx: swapIdx === null || swapIdx === undefined ? null : Number(swapIdx), filterText: "" };
  const drawer = document.getElementById("mobilityLibraryDrawer");
  if (!drawer) return;
  drawer.style.display = "block";
  drawer.innerHTML = `<div class="kpi-sub">Loading stretch library...</div>`;
  try {
    if (!state.mobilityLibraryCache[mode]) {
      const res = await apiFetch(`/api/mobility/library?mode=${encodeURIComponent(mode)}`);
      state.mobilityLibraryCache[mode] = Array.isArray(res && res.items) ? res.items : [];
    }
    renderLibraryPicker();
    drawer.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    drawer.innerHTML = `<div class="empty-state"><strong>Unable to load library</strong>${escHtml(err.message)}</div>`;
  }
}

export function closeMobilityLibraryPicker() {
  libraryPickerState.open = false;
  const drawer = document.getElementById("mobilityLibraryDrawer");
  if (drawer) drawer.style.display = "none";
}

export function filterMobilityLibrary(val) {
  libraryPickerState.filterText = String(val || "").trim().toLowerCase();
  renderLibraryPicker();
}

export function applyLibraryStretchPick(stretchId) {
  const plan = state.lastMobilityData;
  const mode = state.mobilityMode === "pre_run" ? "pre_run" : "post_run";
  const lib = state.mobilityLibraryCache[mode] || [];
  const chosen = lib.find(it => it.id === stretchId);
  if (!plan || !chosen) return;
  const copy = JSON.parse(JSON.stringify(chosen));
  if (libraryPickerState.swapIdx !== null && libraryPickerState.swapIdx >= 0 && libraryPickerState.swapIdx < plan.stretches.length) {
    plan.stretches[libraryPickerState.swapIdx] = copy;
    showToast(`Swapped in: ${copy.name}`);
  } else {
    plan.stretches.push(copy);
    showToast(`Added to routine: ${copy.name}`);
  }
  recomputePlanTotals(plan);
  if (timer.active) stopMobilityTimer();
  closeMobilityLibraryPicker();
  renderMobility(plan);
}

function renderLibraryPicker() {
  const drawer = document.getElementById("mobilityLibraryDrawer");
  if (!drawer || !libraryPickerState.open) return;
  const mode = state.mobilityMode === "pre_run" ? "pre_run" : "post_run";
  const lib = state.mobilityLibraryCache[mode] || [];
  const q = libraryPickerState.filterText;
  const filtered = q
    ? lib.filter(it => `${it.name} ${it.target_area}`.toLowerCase().includes(q))
    : lib;
  const activeIds = new Set((state.lastMobilityData && state.lastMobilityData.stretches || []).map(s => s.id));
  const heading = libraryPickerState.swapIdx !== null
    ? `Swap Stretch #${libraryPickerState.swapIdx + 1} from Library`
    : "Add a Stretch from the Full Library";

  drawer.innerHTML = `
    <div class="mobility-library-head">
      <div>
        <strong style="color:var(--cream);font-size:0.96rem;">${escHtml(heading)}</strong>
        <span class="kpi-sub" style="margin-left:8px;">(${filtered.length} drills)</span>
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <input type="search" aria-label="Filter stretch library" placeholder="Filter by muscle or name..." value="${escHtml(libraryPickerState.filterText)}" oninput="filterMobilityLibrary(this.value)" style="min-width:190px;" />
        <button type="button" class="secondary sm" onclick="closeMobilityLibraryPicker()">Close</button>
      </div>
    </div>
    <div class="picker-grid">
      ${filtered.map(it => {
        const inPlan = activeIds.has(it.id);
        const isAlt = !!(it.alternative && activeAltStretchIds.has(it.id));
        const name = isAlt ? it.alternative.name : it.name;
        return `
          <div class="picker-item">
            <div style="font-weight:700;color:var(--cream);font-size:0.86rem;line-height:1.25;">${escHtml(name)}</div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <span class="badge green">${escHtml(it.target_area)}</span>
              <span class="badge blue mono">${escHtml(formatStretchDurationLabel(it))}</span>
            </div>
            <button type="button" class="secondary sm" style="margin-top:auto;" onclick="applyLibraryStretchPick('${escHtml(it.id)}')">
              ${libraryPickerState.swapIdx !== null ? "Swap In" : (inPlan ? "Add Again" : "+ Add to Routine")}
            </button>
          </div>
        `;
      }).join("")}
    </div>
  `;
}

export function renderMobility(plan) {
  if (!plan) return;
  if (plan.prefs) hydratePrefsFromPayload(plan.prefs);
  state.lastMobilityData = plan;
  recomputePlanTotals(plan);
  updateActivePreset("data-mobmode", plan.mode || state.mobilityMode);
  updateActivePreset("data-mobmin", plan.target_minutes || state.mobilityMinutes);
  updateActivePreset("data-mobfocus", plan.focus_area || state.mobilityFocusArea);

  const focusChipsEl = document.getElementById("mobilityFocusChips");
  if (focusChipsEl) {
    focusChipsEl.style.display = (plan.mode === "post_run") ? "flex" : "none";
  }
  stopStrengthRestTimer();

  const badgeEl = document.getElementById("mobilityFocusBadge");
  if (badgeEl) {
    badgeEl.innerText = `${plan.focus_badge || "DAILY"} • ~${plan.estimated_total_min ?? plan.target_minutes}m`;
    badgeEl.className = `badge ${plan.mode === "pre_run" ? "blue" : "green"}`;
  }

  const streak = plan.streak || {};
  const doneToday = !!streak.completed_today;
  const sumEl = document.getElementById("mobilityHeaderSummary");
  const topDoneBtn = document.getElementById("mobilityCompleteTopBtn");
  if (topDoneBtn) {
    topDoneBtn.textContent = doneToday ? "Routine Done ✓" : "Mark Complete";
    topDoneBtn.classList.toggle("active", doneToday);
    topDoneBtn.onclick = () => toggleMobilityCompletedToday();
  }
  if (sumEl) {
    sumEl.innerHTML = `
      <div>
        <div class="sw-kicker">TAILORED TO: <span id="mobilityFocusBadge">${escHtml(plan.focus_badge || "DAILY")} &middot; ~${plan.estimated_total_min ?? plan.target_minutes}M</span></div>
        <div style="font-size:20px;font-weight:800;text-transform:uppercase;margin:2px 0;">${escHtml(plan.focus_title || "Daily Running Stretches")}</div>
        <div style="font-size:13px;color:var(--s-muted);">${escHtml(plan.rationale || "")}</div>
      </div>
      <div style="display:flex;flex-wrap:wrap;align-items:center;gap:18px;">
        <div style="width:170px;">
          <div style="display:flex;justify-content:space-between;font-size:11px;" class="mono">
            <span style="color:var(--s-muted);">14-DAY STREAK</span>
            <strong style="color:${doneToday ? "var(--s-done)" : "var(--s-ink)"};">${streak.completed_last_14d ?? streak.completed_last_7d ?? 0}/14</strong>
          </div>
          ${renderStreakStripHtml(streak)}
        </div>
        <button type="button" class="sw-cta" onclick="startMobilityTimer(0)">Start Guided Session &#9654;</button>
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
      <div class="lc-spec-card ${cls}" data-stretch-idx="${idx}" data-stretch-id="${escHtml(st.id)}">
        <div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline;">
          <span class="mono" style="font-size:11px;color:var(--s-muted);">${String(idx + 1).padStart(2, "0")} &middot; ${escHtml(String(st.target_area || "").toUpperCase())}${disp.isAlt ? " &middot; ALT" : ""}${st.priority ? " &middot; PRIORITY" : ""}</span>
          <span class="mono" style="font-size:11px;font-weight:700;color:var(--s-ink);white-space:nowrap;">${escHtml(formatStretchDurationLabel(st))} &middot; ${st.bilateral ? "L/R" : "HOLD"}</span>
        </div>
        <label class="stretch-check-label">
          <input type="checkbox" data-stretch-check="${escHtml(st.id)}" ${isChecked ? "checked" : ""} onchange="toggleStretchCheck('${escHtml(st.id)}')" />
          <span>${escHtml(disp.name)}</span>
        </label>
        <div style="font-size:13px;color:var(--s-ink-soft);line-height:1.48;">${escHtml(disp.cue)}</div>
        <div style="font-size:12px;color:var(--s-muted);">Why: ${escHtml(st.why)}</div>
        ${altHtml}
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:14px;padding-top:6px;margin-top:auto;">
          <button type="button" class="sw-text-act" onclick="startMobilityTimer(${idx})">Time This &#9654;</button>
          <button type="button" class="sw-text-act" onclick="openMobilityLibraryPicker(${idx})">Swap</button>
          <button type="button" class="sw-text-act" onclick="removeStretchFromSession(${idx})" aria-label="Remove ${escHtml(disp.name)} from session">Remove</button>
        </div>
      </div>
    `;
  }).join("");
  highlightActiveStretchCard();
}

// ---------------------------------------------------------------------------
// STRENGTH & PREHAB: DIAGRAMS, SET-TRACKER PILLS & OPTIONAL REST TIMER
// ---------------------------------------------------------------------------
const strengthRest = {
  active: false,
  paused: false,
  defaultSec: 45,
  remainingSec: 0,
  label: "",
  intervalId: null,
};

function parseSetCount(prescription) {
  const m = String(prescription || "").match(/(\d+)\s*[×xX]/);
  if (!m) return 2;
  return Math.max(1, Math.min(5, parseInt(m[1], 10) || 2));
}

function renderStrengthRestBar() {
  const el = document.getElementById("strengthRestBar");
  if (!el) return;
  if (!strengthRest.active) {
    el.style.display = "none";
    return;
  }
  el.style.display = "flex";
  el.innerHTML = `
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
      <span class="badge purple">Rest Timer</span>
      <span class="strength-rest-clock">${fmtClock(strengthRest.remainingSec)}</span>
      <span class="kpi-sub">${escHtml(strengthRest.label)}</span>
    </div>
    <div class="mobility-actions">
      <button type="button" class="secondary sm" onclick="toggleStrengthRestPause()">${strengthRest.paused ? "Resume" : "Pause"}</button>
      <button type="button" class="secondary sm" onclick="adjustStrengthRest(15)">+15s</button>
      <button type="button" class="secondary sm" onclick="cycleStrengthRestDefault()">Default: ${strengthRest.defaultSec}s</button>
      <button type="button" class="danger sm" onclick="stopStrengthRestTimer()">Skip</button>
    </div>
  `;
}

function startStrengthRestTimer(exName, setNum) {
  stopStrengthRestTimer();
  strengthRest.defaultSec = Number(getPrefs().rest_sec || 45);
  strengthRest.remainingSec = strengthRest.defaultSec;
  strengthRest.label = `After ${exName} — Set ${setNum}`;
  strengthRest.active = true;
  strengthRest.paused = false;
  renderStrengthRestBar();
  strengthRest.intervalId = setInterval(() => {
    if (!strengthRest.active || strengthRest.paused) return;
    strengthRest.remainingSec -= 1;
    if (strengthRest.remainingSec <= 0) {
      playChime(780, 220);
      stopStrengthRestTimer();
      showToast("Rest complete — ready for your next set!");
      return;
    }
    renderStrengthRestBar();
  }, 1000);
}

export function toggleStrengthRestPause() {
  if (!strengthRest.active) return;
  strengthRest.paused = !strengthRest.paused;
  renderStrengthRestBar();
}

export function adjustStrengthRest(deltaSec) {
  if (!strengthRest.active) return;
  strengthRest.remainingSec = Math.max(5, strengthRest.remainingSec + Number(deltaSec || 0));
  renderStrengthRestBar();
}

export function cycleStrengthRestDefault() {
  const options = [30, 45, 60];
  const curIdx = options.indexOf(strengthRest.defaultSec);
  strengthRest.defaultSec = options[(curIdx + 1) % options.length];
  saveMobilityPrefs({ rest_sec: strengthRest.defaultSec });
  renderStrengthRestBar();
}

export function stopStrengthRestTimer() {
  if (strengthRest.intervalId) {
    clearInterval(strengthRest.intervalId);
    strengthRest.intervalId = null;
  }
  strengthRest.active = false;
  strengthRest.paused = false;
  renderStrengthRestBar();
}

export function toggleStrengthSet(exId, setNum, exName) {
  if (!exId) return;
  if (!strengthSetsDone.has(exId)) strengthSetsDone.set(exId, new Set());
  const setObj = strengthSetsDone.get(exId);
  const num = Number(setNum);
  const turningOn = !setObj.has(num);
  if (turningOn) {
    setObj.add(num);
    startStrengthRestTimer(exName || "Exercise", num);
  } else {
    setObj.delete(num);
  }
  if (state.lastStrengthData) renderStrengthPrehab(state.lastStrengthData);
}

export function renderStrengthPrehab(plan) {
  if (!plan) return;
  if (plan.prefs) hydratePrefsFromPayload(plan.prefs);
  state.lastStrengthData = plan;
  if (state.mobilityMode !== "strength") return;
  stopMobilityTimer();
  closeMobilityLibraryPicker();
  updateActivePreset("data-mobmode", "strength");
  document.querySelectorAll("[data-mobmin]").forEach(el => { el.style.display = "none"; });
  const focusChipsEl = document.getElementById("mobilityFocusChips");
  if (focusChipsEl) focusChipsEl.style.display = "none";

  const badgeEl = document.getElementById("mobilityFocusBadge");
  if (badgeEl) {
    badgeEl.innerText = `STRENGTH • ${plan.completed_this_week ?? 0}/${plan.target_sessions_per_week ?? 2} This Week`;
    badgeEl.className = `badge ${plan.lift_safe_today ? "green" : "amber"}`;
  }
  const nigEl = document.getElementById("mobilityNiggleBanner");
  if (nigEl) nigEl.style.display = "none";

  const doneToday = !!plan.completed_today;
  const sumEl = document.getElementById("mobilityHeaderSummary");
  const topDoneBtn = document.getElementById("mobilityCompleteTopBtn");
  if (topDoneBtn) {
    topDoneBtn.textContent = doneToday ? "Strength Done ✓" : "Mark Complete";
    topDoneBtn.classList.toggle("active", doneToday);
    topDoneBtn.onclick = () => toggleStrengthCompletedToday();
  }
  if (sumEl) {
    sumEl.innerHTML = `
      <div>
        <div class="sw-kicker">TAILORED TO: <span id="mobilityFocusBadge">STRENGTH &middot; ${plan.completed_this_week ?? 0}/${plan.target_sessions_per_week ?? 2} THIS WK</span></div>
        <div style="font-size:20px;font-weight:800;text-transform:uppercase;margin:2px 0;">${escHtml(plan.phase_label)} (~${plan.estimated_minutes}m)</div>
        <div style="font-size:13px;color:var(--s-muted);">${escHtml(plan.timing_note)}</div>
      </div>
      <button type="button" class="sw-cta" onclick="toggleStrengthCompletedToday()">${doneToday ? "Logged Strength ✓" : "Mark Strength Done"}</button>
    `;
  }

  const gridEl = document.getElementById("mobilityCardsGrid");
  if (!gridEl) return;
  const exs = Array.isArray(plan.exercises) ? plan.exercises : [];
  gridEl.innerHTML = exs.map((ex, idx) => {
    const numSets = parseSetCount(ex.prescription);
    const doneSet = strengthSetsDone.get(ex.id) || new Set();
    const allSetsDone = doneToday || (doneSet.size >= numSets);
    const pills = [];
    for (let s = 1; s <= numSets; s += 1) {
      const isDone = doneToday || doneSet.has(s);
      pills.push(
        `<button type="button" class="strength-set-pill${isDone ? " done" : ""}" aria-pressed="${isDone ? "true" : "false"}" onclick="toggleStrengthSet('${escHtml(ex.id)}', ${s}, '${escHtml(ex.name).replace(/'/g, "\\'")}')">${isDone ? "✓ " : ""}Set ${s}</button>`
      );
    }
    return `
      <div class="lc-spec-card stretch-card ${allSetsDone ? "checked" : ""}" data-strength-id="${escHtml(ex.id)}">
        <div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline;">
          <span class="mono" style="font-size:11px;color:var(--s-muted);">${String(idx + 1).padStart(2, "0")} &middot; ${escHtml(String(ex.target_area || "").toUpperCase())}</span>
          <span class="mono" style="font-size:11px;font-weight:700;color:var(--s-ink);">${escHtml(ex.prescription)}</span>
        </div>
        <div style="font-size:16px;font-weight:700;color:var(--s-ink);">${escHtml(ex.name)}</div>
        <div style="font-size:13px;color:var(--s-ink-soft);line-height:1.48;">${escHtml(ex.cue)}</div>
        <div class="set-row" role="group" aria-label="Set tracker for ${escHtml(ex.name)}">${pills.join("")}</div>
        <div style="font-size:12px;color:var(--s-muted);margin-top:auto;">Why: ${escHtml(ex.benefit)}</div>
      </div>
    `;
  }).join("");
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

// ---------------------------------------------------------------------------
// DATA FETCHING & MODE / DURATION / FOCUS SWITCHING
// ---------------------------------------------------------------------------
let mobilityReqSeq = 0;

export async function refreshMobility() {
  const reqId = ++mobilityReqSeq;
  const reqMode = state.mobilityMode;
  closeMobilityLibraryPicker();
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
  const focus = encodeURIComponent(state.mobilityFocusArea || "auto");
  try {
    const data = await apiFetch(
      `/api/mobility?mode=${encodeURIComponent(reqMode)}&minutes=${state.mobilityMinutes}&planned_type=${planned}&modality=${modality}&indoor_treadmill=${tm}&focus_area=${focus}`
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

export function setMobilityFocusArea(area) {
  state.mobilityFocusArea = String(area || "auto");
  updateActivePreset("data-mobfocus", state.mobilityFocusArea);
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
