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
  acwr_floor: {
    title: "ACWR Floor",
    body: "A minimum baseline used when returning from time off so small comeback runs don't trigger false overload alerts.",
    cue: "Active during low-volume comebacks · Turns off automatically as base fitness builds",
  },
  hrv_z: {
    title: "HRV Z-Score",
    body: "How today's Heart Rate Variability compares to your personal 60-day normal, in standard deviations.",
    cue: "Good: near 0 or positive · Watch out: below -1.0 suggests stress or incomplete recovery",
  },
  hrv_cv: {
    title: "HRV CV%",
    body: "How much your daily HRV has bounced around over the last 7 days (coefficient of variation).",
    cue: "Good: low & steady (<5–6%) · Watch out: big swings often flag accumulating stress or illness",
  },
  rhr_z: {
    title: "RHR Z-Score",
    body: "How your morning Resting Heart Rate compares to your personal 60-day normal.",
    cue: "Good: near 0 or negative · Watch out: above +1.0 often flags fatigue, heat stress, or illness",
  },
  pahr: {
    title: "Cardiac Drift (Pa:Hr)",
    body: "Measures how much your heart rate climbs relative to your pace during a steady aerobic run.",
    cue: "Good: <5% shows strong aerobic durability · Watch out: >5–7% flags fatigue, heat, or running too fast",
  },
  rtss: {
    title: "Running Stress (rTSS)",
    body: "Running Training Stress Score — a single number combining how long and how hard a run was.",
    cue: "Typical: ~30–60 for easy runs · ~80–150+ for long runs or hard workouts",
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
  wbgt: {
    title: "Heat Stress (WBGT)",
    body: "Wet-Bulb Globe Temperature — combines air heat, humidity, and sun into one runner heat-stress score.",
    cue: "Good: <18°C cool · Watch out: >22°C slows pace & raises HR (AdaptRun auto-scales targets)",
  },
  monotony: {
    title: "Monotony / Strain",
    body: "Measures whether every day's training load looks the same instead of alternating hard and easy days.",
    cue: "Good: varied hard/easy days keep monotony low · Watch out: flat daily load raises overtraining risk",
  },
  injury_risk: {
    title: "7-Day Injury Risk",
    body: "Estimated probability (0–100%) of overload or overuse injury over the next 7 days, combining single-session spikes (Frandsen 2025), monotony & intensity clustering (Lövdal 2021), and biometrics (HRV, RHR, sleep, Pa:Hr).",
    cue: "Low (green): train as planned · Elevated (amber): downgrade hard/long runs · High (red): rest & recover",
  },
  risk_tolerance: {
    title: "Risk Tolerance",
    body: "Sets how much load can build up before the plan adds recovery, and the daily injury-risk levels for Caution/Rest (Very Low 22%/42% through Very High 40%/70%). Hard safety stops (injury/illness tags, critical HRV, severe sleep loss) always apply.",
    cue: "Lower if injury-prone or returning from break · Normal suits most consistent runners",
  },
  build_rate: {
    title: "Build Rate",
    body: "The largest step up in weekly volume the plan can take in a build week. It does not limit how fast your Fitness (CTL) score rises. A faster rate builds recovery debt sooner, and Risk Tolerance decides when that debt triggers recovery.",
    cue: "Raising it at Normal tolerance often adds recovery days rather than a higher peak",
  },
  horizon_optimizer: {
    title: "Rolling Horizon Optimizer",
    body: "Chained 7-day beam-search planner that looks up to 14 days ahead to jointly balance training stimulus, 7-day WBGT/storm forecasts, recovery spacing, and injury risk — keeping Today, Calendar, and Intervals.icu in sync.",
    cue: "Automatically re-optimizes whenever your logged runs, readiness, or weather forecast change",
  },
  soft_pin_shift: {
    title: "Soft-Flexible Pin Shift",
    body: "Your pinned Speedwork and Long Run days stay anchored under normal weather and low risk. When RED/BLACK WBGT heat, heavy storms, ≥3°C cooler relief, or elevated injury risk hit a pinned day, AdaptRun may shift it to an eligible AUTO day in the same week.",
    cue: "SHIFTED marks automatic horizon moves · SWAPPED marks manual one-off date overrides",
  },
  progression_memory: {
    title: "Block Progression Memory",
    body: "Tracks your rolling 28-day quality execution per workout family (Threshold, VO2max, Tempo, Hills). Clean sessions smoothly step up (+12%); faded, cut-short, or high-drift runs consolidate (-10%) instead of jumping at fixed CTL cutoffs.",
    cue: "Coordinated with any opt-in Rep-Split TSS trim so volume is never double-cut",
  },
  d_prime_sizing: {
    title: "Skiba D' (W'bal) Interval Sizing",
    body: "Uses your empirically fitted Critical Speed (CS) and anaerobic reserve (D') to size VO2max (3–5m) and Hill Repeat (45–75s) durations and recovery jogs around ~50% D' depletion.",
    cue: "Diesel (low D') runners get shorter reps & slightly longer floats · High D' runners get longer reps",
  },
  bottleneck_profile: {
    title: "v_m vs. E_l Bottleneck Profile",
    body: "Combines 90-day steady cardiac drift (Pa:Hr), heat-adjusted aerobic efficiency (EF), and recent volume relative to your race distance to detect whether endurance (E_l) or aerobic speed/power (v_m) is your limiting axis.",
    cue: "Applies gentle bounded nudges in workout selection while keeping hard safety gates unchanged",
  },
  assessment_freshness: {
    title: "Assessment Freshness (6m MAS & 3.2k CS)",
    body: "Tracks how recently you logged a hard short (2.5–8m -> v_m / MAS) or sustained (10–35m -> CS / E_l) effort. When stale (>45d) with an established base and GREEN readiness, the horizon optimizer can schedule one assessment every 28+ days (opt-out in Lab).",
    cue: "Automatically blocked during Taper, Deload, Recovery, heatwaves, or within 14d of an A/B race",
  },
  busso_model: {
    title: "Busso (2003) Fatigue-Gain Model",
    body: "Nonlinear variable dose-response model calibrated on 1,021 GoldenCheetah OpenData runners (192,560 runs). Unlike flat-multiplier Banister models, fatigue gain (k₂) rises under sustained heavy training and relaxes during recovery weeks.",
    cue: "Used for taper depth and race-day projections. It does not set build steps or recovery weeks",
  },
  emig_endurance: {
    title: "Emig–Peltonen (2020) Endurance Factor (E_l)",
    body: "Quantifies aerobic durability (E_l = exp(0.1 / γ_l)) from sustained running volume, cardiac drift (Pa:Hr), aerobic base (CTL), and taper freshness. Higher E_l reflects flatter speed decay at longer race durations.",
    cue: "Critical Speed remains strictly anchored (0% speculative CTL→CS gain); E_l captures endurance readiness",
  },
  recovery_debt: {
    title: "Recovery Debt",
    body: "Rises when your last 7 days of running load exceed the load you are used to, and fades over about two weeks. When it passes your limit, or strain persists, volume drops to 72–84% until the debt is repaid. There is no fixed number of build weeks.",
    cue: "A planning heuristic, not a measured quantity. A lower risk tolerance sets a lower limit, so recovery comes sooner",
  },
  adaptive_taper: {
    title: "Adaptive Taper",
    body: "Coordinate-search optimizer sets progressive 2w/3w tapers targeting ≥95% intensity-preserved fitness retention (Mujika & Padilla 2003).",
    cue: "Taper weeks keep their own volume; recovery periods never start inside them",
  },
  risk_budget: {
    title: "Risk Budget & Headroom",
    body: "Inverts your selected risk tolerance into a controllable load log-odds budget after subtracting today's HRV, RHR, sleep, soreness, and neuromuscular stress.",
    cue: "Positive logit headroom allows safe volume progression; ≤0.15 logit signals a tight budget—keep easy runs controlled",
  },
  volume_efficiency: {
    title: "Volume per Unit Risk (km / Risk)",
    body: "Measures how much safe running volume you accumulate per unit of 7-day injury probability. Maximized by flat Z1–Z2/MLR volume, varied daily load (monotony ≤1.50), ≤18% high-intensity share, and single-session distances inside the Frandsen cap.",
    cue: "Higher km / Risk means more aerobic base built for the same injury budget",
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
