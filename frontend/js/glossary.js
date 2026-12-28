// AdaptRun Glossary & Accessible Info-Indicator Popover Controller
import { escHtml } from "./state.js";

export const GLOSSARY = {
  ctl: {
    title: "Fitness (CTL)",
    body: "Chronic Training Load — your long-term aerobic fitness built from roughly the last 6 weeks of training.",
    cue: "Good: steady +3 to +6/wk · Watch out: rapid jumps raise fatigue risk",
  },
  atl: {
    title: "Fatigue (ATL)",
    body: "Acute Training Load — your short-term fatigue accumulated over roughly the last 7 days of training.",
    cue: "Good: rises during hard blocks · Watch out: should drop on recovery & taper weeks",
  },
  tsb: {
    title: "Form (TSB)",
    body: "Training Stress Balance — your freshness, calculated as Fitness minus Fatigue.",
    cue: "Good: -10 to -25 training, +5 to +20 race fresh · Watch out: below -30 is deep fatigue",
  },
  sys_acwr: {
    title: "Cardio Load Ratio (ACWR)",
    body: "Acute:Chronic Workload Ratio — compares your last 7 days of cardio training load to your 28-day average.",
    cue: "Good: 0.8–1.3 · Watch out: >1.5 raises overload and injury risk",
  },
  mech_acwr: {
    title: "Leg Impact Ratio (Mech ACWR)",
    body: "Compares your last 7 days of running impact (distance and hills) to your prior 3-week baseline.",
    cue: "Good: 0.8–1.3 · Watch out: >1.5 means a sharp spike in lower-body pounding",
  },
  pahr: {
    title: "Cardiac Drift (Pa:Hr)",
    body: "Measures how much your heart rate climbs relative to your pace during a steady aerobic run.",
    cue: "Good: <5% shows strong aerobic durability · Watch out: >5–7% flags fatigue, heat, or running too fast",
  },
  ef: {
    title: "Aerobic Efficiency (EF)",
    body: "Speed divided by heart rate on steady Zone-2 runs — how much pace you get per heartbeat.",
    cue: "Good: trending upward over weeks means you're getting fitter at the same effort",
  },
  cs: {
    title: "Critical Speed (CS)",
    body: "The fastest pace you can sustain aerobically for roughly 30–40 minutes before fatigue builds rapidly.",
    cue: "Anchors your threshold pace and race-time predictions",
  },
  d_prime: {
    title: "Anaerobic Reserve (D')",
    body: "Your finite anaerobic energy reserve above Critical Speed, measured in meters.",
    cue: "Higher D' helps short surges, hills & 5K kicks · Marathons rely more on CS & durability",
  },
  lt1: {
    title: "Aerobic Threshold (LT1)",
    body: "The upper heart-rate ceiling of truly easy, conversational Zone-2 aerobic running.",
    cue: "Good: stay at or below LT1 on easy days to build endurance without extra fatigue",
  },
  lt2: {
    title: "Lactate Threshold (LT2 / LTHR)",
    body: "The sustainable heart-rate ceiling of hard threshold running (top of Zone 4).",
    cue: "Anchors your tempo, threshold, and VO2max heart-rate zones",
  },
  injury_risk: {
    title: "Overload Risk Index",
    body: "Heuristic 0–100 overload index (uncalibrated — not a clinical injury probability), combining single-session spikes, monotony & intensity clustering, and biometrics (HRV, RHR, sleep, Pa:Hr).",
    cue: "Low (green): train as planned · Elevated (amber): downgrade hard/long runs · High (red): rest & recover",
  },
  risk_tolerance: {
    title: "Risk Tolerance",
    body: "Sets how fast your running can grow, and the daily Overload Risk Index thresholds for Caution/Rest (Very Low 22/42 through Very High 40/70). Hard safety stops (injury/illness tags, critical HRV, severe sleep loss) always apply.",
    cue: "Lower if injury-prone or returning from break · Normal suits most consistent runners",
  },
  progression_memory: {
    title: "Block Progression Memory",
    body: "Tracks your rolling 28-day quality execution per workout family (Threshold, VO2max, Tempo, Hills). Clean sessions smoothly step up (+12%); faded, cut-short, or high-drift runs consolidate (-10%) instead of jumping at fixed CTL cutoffs.",
    cue: "Coordinated with any opt-in Rep-Split TSS trim so volume is never double-cut",
  },
  bottleneck_profile: {
    title: "v_m vs. E_l Bottleneck Profile",
    body: "Combines 90-day steady cardiac drift (Pa:Hr), heat-adjusted aerobic efficiency (EF), and recent volume relative to your race distance to detect whether endurance (E_l) or aerobic speed/power (v_m) is your limiting axis.",
    cue: "Applies gentle bounded nudges in workout selection while keeping hard safety gates unchanged",
  },
  assessment_freshness: {
    title: "Assessment Freshness (6m MAS & 3.2k CS)",
    body: "Tracks how recently you logged a hard short (2.5–8m -> v_m / MAS) or sustained (10–35m -> CS / E_l) effort. When stale (>45d) with an established base and GREEN readiness, the plan can schedule one assessment every 28+ days (opt-out in Lab).",
    cue: "Automatically blocked during Taper, Recovery, heatwaves, or within 14d of an A/B race",
  },
  emig_endurance: {
    title: "Emig–Peltonen (2020) Endurance Factor (E_l)",
    body: "Quantifies aerobic durability (E_l = exp(0.1 / γ_l)) from sustained running volume, cardiac drift (Pa:Hr), aerobic base (CTL), and taper freshness. Higher E_l reflects flatter speed decay at longer race durations.",
    cue: "Critical Speed remains anchored (0% speculative CTL→CS gain); E_l captures endurance readiness alongside static taper projections",
  },
  allowance: {
    title: "Running Allowance",
    body: "Like a bank balance for running. It fills a little every day, each run spends from it, and hard running costs 1.5 times as much per km. It holds at most three days' worth. Running more than planned slows the refill, and so do poor sleep and HRV.",
    cue: "Grows slowly when you train as planned · A planning heuristic, not a measured quantity",
  },
  volume_efficiency: {
    title: "Volume per Unit Risk (km / Risk)",
    body: "How much running each risk level would have allowed per point of Overload Risk Index, when tested on your own history.",
    cue: "Higher means more running for the same risk index",
  },
  wbgt: {
    title: "WBGT (Heat Stress)",
    body: "Wet-Bulb Globe Temperature — combines heat, humidity, and sun into one feels-like stress score for runners.",
    cue: "Under 18°C is cool · Above 22.3°C slows pace and raises heart rate, triggering HR caps automatically",
  },
  weather_grade: {
    title: "Runability Score (0–100)",
    body: "Rates each hour for outdoor running by subtracting bounded penalties for WBGT heat/cold, direct sun, wind gusts, and rain from a 100-point baseline. Extreme wind, heavy rain/storm, heat, or cold flags cap the score.",
    cue: "80+ Great · 62–79 Good · 42–61 Tough · <42 Extreme",
  },
};

export function infoTip(termKey, ariaLabel = "") {
  const entry = GLOSSARY[termKey];
  if (!entry) return "";
  const label = ariaLabel || `Explain ${entry.title}`;
  return `<button type="button" class="info-tip-btn" data-term="${escHtml(termKey)}" aria-label="${escHtml(label)}" aria-expanded="false">i</button>`;
}

let _initialized = false;
let _popoverEl = null;
let _activeBtn = null;
let _pinned = false;
let _hoverTimer = null;
let _closeTimer = null;

function _ensurePopover() {
  if (_popoverEl && document.body.contains(_popoverEl)) return _popoverEl;
  const el = document.createElement("div");
  el.id = "infoPopover";
  el.className = "info-popover";
  el.setAttribute("role", "tooltip");
  el.hidden = true;
  document.body.appendChild(el);
  _popoverEl = el;
  return el;
}

function _clearTimers() {
  if (_hoverTimer) { clearTimeout(_hoverTimer); _hoverTimer = null; }
  if (_closeTimer) { clearTimeout(_closeTimer); _closeTimer = null; }
}

function _positionPopover(btn, pop) {
  const rect = btn.getBoundingClientRect();
  const margin = 12;
  const gap = 8;

  // Measure offscreen while visible
  pop.style.left = "0px";
  pop.style.top = "0px";
  const popRect = pop.getBoundingClientRect();
  const vw = window.innerWidth || document.documentElement.clientWidth || 390;
  const vh = window.innerHeight || document.documentElement.clientHeight || 844;

  let left = rect.left + rect.width / 2 - popRect.width / 2;
  left = Math.max(margin, Math.min(left, vw - popRect.width - margin));

  let top = rect.top - popRect.height - gap;
  let placement = "top";
  if (top < margin) {
    top = rect.bottom + gap;
    placement = "bottom";
    if (top + popRect.height > vh - margin) {
      top = Math.max(margin, vh - popRect.height - margin);
    }
  }

  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
  pop.setAttribute("data-placement", placement);
}

export function hideInfoPopover() {
  _clearTimers();
  if (_activeBtn) {
    _activeBtn.setAttribute("aria-expanded", "false");
    _activeBtn.removeAttribute("aria-describedby");
    _activeBtn = null;
  }
  _pinned = false;
  if (_popoverEl) {
    _popoverEl.hidden = true;
    _popoverEl.removeAttribute("data-term");
  }
}

export function showInfoPopover(btn, { pin = false } = {}) {
  if (!btn) return;
  const termKey = btn.getAttribute("data-term");
  const entry = GLOSSARY[termKey];
  if (!entry) return;

  _clearTimers();
  if (_activeBtn && _activeBtn !== btn) {
    _activeBtn.setAttribute("aria-expanded", "false");
    _activeBtn.removeAttribute("aria-describedby");
  }

  const pop = _ensurePopover();
  pop.innerHTML = `
    <div class="info-popover-title">${escHtml(entry.title)}</div>
    <p class="info-popover-body">${escHtml(entry.body)}</p>
    <div class="info-popover-cue">${escHtml(entry.cue)}</div>
  `;
  pop.setAttribute("data-term", termKey);
  pop.hidden = false;

  _activeBtn = btn;
  _pinned = pin;
  btn.setAttribute("aria-expanded", "true");
  btn.setAttribute("aria-describedby", pop.id);

  _positionPopover(btn, pop);
}

function _scheduleClose() {
  if (_pinned) return;
  _clearTimers();
  _closeTimer = setTimeout(() => {
    if (!_pinned) hideInfoPopover();
  }, 140);
}

export function initInfoTooltips() {
  if (_initialized) return;
  _initialized = true;
  const pop = _ensurePopover();

  pop.addEventListener("mouseenter", () => _clearTimers());
  pop.addEventListener("mouseleave", () => _scheduleClose());

  // Click / mobile tap: toggle pinned state & prevent <summary> toggle
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".info-tip-btn");
    if (btn) {
      ev.preventDefault();
      ev.stopPropagation();
      if (_activeBtn === btn && _pinned) {
        hideInfoPopover();
      } else {
        showInfoPopover(btn, { pin: true });
      }
      return;
    }
    if (_activeBtn && !ev.target.closest("#infoPopover")) {
      hideInfoPopover();
    }
  }, true);

  // Desktop hover (pointerenter/leave via mouseover/mouseout delegation)
  document.addEventListener("mouseover", (ev) => {
    const btn = ev.target.closest(".info-tip-btn");
    if (!btn || (ev.relatedTarget && btn.contains(ev.relatedTarget))) return;
    if (_pinned && _activeBtn === btn) return;
    _clearTimers();
    _hoverTimer = setTimeout(() => {
      if (!_pinned) showInfoPopover(btn, { pin: false });
    }, 90);
  });

  document.addEventListener("mouseout", (ev) => {
    const btn = ev.target.closest(".info-tip-btn");
    if (!btn || (ev.relatedTarget && (btn.contains(ev.relatedTarget) || pop.contains(ev.relatedTarget)))) return;
    _scheduleClose();
  });

  // Keyboard focus & Escape dismissal
  document.addEventListener("focusin", (ev) => {
    const btn = ev.target.closest(".info-tip-btn");
    if (!btn) return;
    showInfoPopover(btn, { pin: false });
  });

  document.addEventListener("focusout", (ev) => {
    const btn = ev.target.closest(".info-tip-btn");
    if (!btn) return;
    if (ev.relatedTarget && pop.contains(ev.relatedTarget)) return;
    if (!_pinned) hideInfoPopover();
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && _activeBtn) {
      const prev = _activeBtn;
      hideInfoPopover();
      if (document.activeElement === prev) prev.blur();
    }
  });

  // Reposition or close on scroll/resize
  const repositionIfOpen = () => {
    if (_activeBtn && _popoverEl && !_popoverEl.hidden) {
      if (!document.body.contains(_activeBtn)) {
        hideInfoPopover();
        return;
      }
      _positionPopover(_activeBtn, _popoverEl);
    }
  };
  window.addEventListener("resize", repositionIfOpen, { passive: true });
  window.addEventListener("scroll", repositionIfOpen, { passive: true, capture: true });
}
