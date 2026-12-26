// Shared client state, formatters, escaping, stacked toast notifications & busy-button helper

export const FOCUS_SYNC_COOLDOWN_MS = 300000;
export const DOW_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
export const ROLE_OPTIONS = [
  ["AUTO", "Auto (Engine Decides)"],
  ["PIN_LONG_RUN", "Pin: Long Run"],
  ["PIN_SPEEDWORK", "Pin: Speedwork"],
  ["PIN_EASY", "Pin: Easy"],
  ["UNAVAILABLE", "Unavailable (Rest)"],
];
export const SHOE_ROLE_OPTIONS = [
  ["DAILY", "Daily Trainer"],
  ["TEMPO", "Tempo / Speed"],
  ["LONG_RACE", "Long / Race"],
  ["TRAIL", "Trail"],
];

export const state = {
  loadChart: null,
  bioChart: null,
  macroChart: null,
  efChart: null,
  currentDays: 90,
  currentHorizon: 52,
  calendarWeeksCount: 4,
  lastCalendarData: null,
  lastMobilityData: null,
  lastStrengthData: null,
  lastSplitBand: null,
  raceOutlooks: [],
  selectedRaceId: null,
  mobilityMode: "post_run",
  mobilityMinutes: 8,
  mobilityFocusArea: "auto",
  mobilityPrefs: {
    preferred_alts: [],
    sound_enabled: true,
    voice_enabled: false,
    transition_sec: 5,
    hold_scale: 1.0,
    rest_sec: 45,
  },
  mobilityLibraryCache: {},
  lastSystemLogsLoaded: false,
  calDaysByDate: {},
  selectedCalDate: null,
  latestActual: null,
  lastPeriodization: null,
  lastRaces: [],
  editingRaceId: null,
  lastRecommendedThresholds: null,
  lastCalibrationSuggestions: null,
  currentDayConstraints: {},
  currentDateOverrides: {},
  hasIntervalsApiKey: false,
  modalityHydrated: false,
  focusSyncInFlight: false,
  lastFocusSyncAttemptMs: 0,
  // Registered callbacks set by app.js to break circular imports cleanly
  onRefreshDashboard: async () => {},
  onRefreshCalendar: async () => {},
  onRefreshSystemLogs: async () => {},
};

export function localIsoDate(offsetDays = 0) {
  const dt = new Date(Date.now() + offsetDays * 86400000);
  return dt.toLocaleDateString("en-CA");
}

export function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function isTreadmillEnabled() {
  const el = document.getElementById("indoorTreadmillToggle");
  return !!(el && el.checked);
}

export function showToast(message, isError = false) {
  const container = document.getElementById("toastBanner");
  if (!container) return;
  const item = document.createElement("div");
  item.className = `toast-item${isError ? " error" : ""}`;
  item.textContent = String(message || "");
  container.appendChild(item);
  while (container.children.length > 4) {
    container.removeChild(container.firstChild);
  }
  setTimeout(() => {
    item.style.opacity = "0";
    item.style.transition = "opacity 0.2s";
    setTimeout(() => { if (item.parentNode) item.parentNode.removeChild(item); }, 220);
  }, 4200);
}

export async function withBusyButton(fn, explicitBtn = null) {
  const evTarget = (typeof window !== "undefined" && window.event && window.event.currentTarget) ? window.event.currentTarget : null;
  const activeEl = document.activeElement && document.activeElement.tagName === "BUTTON" ? document.activeElement : null;
  const btn = explicitBtn || (evTarget && evTarget.tagName === "BUTTON" ? evTarget : activeEl);
  if (btn && btn.classList) {
    if (btn.disabled && btn.classList.contains("is-busy")) return;
    btn.disabled = true;
    btn.classList.add("is-busy");
  }
  try {
    return await fn();
  } finally {
    if (btn && btn.classList) {
      btn.disabled = false;
      btn.classList.remove("is-busy");
    }
  }
}

export function updateActivePreset(attrName, activeVal) {
  document.querySelectorAll(`[${attrName}]`).forEach(el => {
    el.classList.toggle("active", String(el.getAttribute(attrName)) === String(activeVal));
  });
}

export function updateOverridePill() {
  const sel = document.getElementById("plannedSelect");
  const pill = document.getElementById("overrideActivePill");
  if (sel && pill) pill.style.display = sel.value !== "AUTO" ? "inline-flex" : "none";
  const tmPill = document.getElementById("treadmillActivePill");
  if (tmPill) tmPill.style.display = isTreadmillEnabled() ? "inline-flex" : "none";
}

export function suggestExpectedRpe(adaptedType) {
  const wt = String(adaptedType || "").toUpperCase();
  if (wt === "REST") return 1.0;
  if (wt.startsWith("EASY_")) return 3.5;
  if (wt === "MEDIUM_LONG_RUN") return 5.0;
  if (wt === "LONG_RUN" || wt === "B2B_FATIGUE_RUN") return 6.0;
  if (wt === "DOWNHILL_CONDITIONING") return 6.5;
  if (wt === "TEMPO_Z3" || wt === "SUSTAINED_CLIMB" || wt === "RACE_PACE_LONG") return 7.0;
  if (wt === "THRESHOLD" || wt === "HILL_REPS") return 8.0;
  if (wt === "VO2MAX" || wt === "RACE_EXECUTION" || wt === "ASSESSMENT_6M_MAS" || wt === "ASSESSMENT_3K_CS") return 9.0;
  return 6.0;
}

export function renderWeekProgressBar(wp) {
  if (!wp || !wp.target_km) return "";
  const comp = Number(wp.completed_km || 0).toFixed(1);
  const tgt = Number(wp.target_km || 0).toFixed(1);
  const rem = Number(wp.remaining_km || 0).toFixed(1);
  const pct = Math.max(0, Math.min(200, Number(wp.pct_complete || 0)));
  const fillW = Math.min(100, pct);
  const vertPart = (wp.target_vert_m && wp.target_vert_m > 0)
    ? ` &bull; Vert: +${wp.completed_vert_m ?? 0} / +${wp.target_vert_m}m`
    : "";
  return `
    <div class="week-progress-wrap">
      <div class="week-progress-header">
        <strong>This Week: ${comp} / ${tgt} km (${Math.round(pct)}%)${vertPart}</strong>
        <span class="kpi-sub">Remaining: ${rem} km &bull; ${wp.remaining_run_days ?? 0} runnable day(s) left</span>
      </div>
      <div class="week-progress-track"><div class="week-progress-fill" style="width:${fillW}%;"></div></div>
    </div>
  `;
}

export function setChartVisibility(canvasId, emptyId, hasData, emptyHtml = "") {
  const canvas = document.getElementById(canvasId);
  const empty = document.getElementById(emptyId);
  if (!canvas || !empty) return;
  if (hasData) {
    empty.style.display = "none";
    canvas.style.display = "block";
  } else {
    canvas.style.display = "none";
    empty.className = "empty-state";
    empty.style.display = "block";
    empty.innerHTML = emptyHtml || "<strong>No data yet</strong>Sync Intervals.icu or upload CSV files to populate this chart.";
  }
}

export function heatBandMeta(level) {
  const lvl = String(level || "GREEN").toUpperCase();
  const severe = lvl === "RED" || lvl === "BLACK" || lvl === "HOT" || lvl === "EXTREME";
  const moderate = lvl === "MODERATE" || lvl === "YELLOW" || lvl === "WARM";
  const barCls = (lvl === "RED" || lvl === "BLACK" || lvl === "EXTREME")
    ? "extreme"
    : ((lvl === "YELLOW" || lvl === "HOT")
      ? "hot"
      : ((lvl === "MODERATE" || lvl === "WARM") ? "warm" : "cool"));
  return {
    lvl,
    severe,
    moderate,
    chipCls: severe ? "hot" : (moderate ? "warm" : ""),
    badgeCls: severe ? "red" : (moderate ? "amber" : "green"),
    barCls,
  };
}
