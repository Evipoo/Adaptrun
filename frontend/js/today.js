import { state, localIsoDate, escHtml, showToast, withBusyButton, updateOverridePill, isTreadmillEnabled, heatBandMeta } from "./state.js";
import { apiFetch } from "./api.js";
import { infoTip } from "./glossary.js";
import { formatSustainedStrainNotice } from "./daily_plan.js";

export function statusMeta(ad) {
  if (ad.status === "COMPLETED_TODAY") return { label: "DONE", pill: "go", cardCls: "status-go", badgeCls: "green", color: "var(--s-done)" };
  if (ad.severity === 0) return { label: "GO", pill: "go", cardCls: "status-go", badgeCls: "green", color: "var(--s-ink)" };
  if (ad.severity === 1) return { label: "CAUTION", pill: "caution", cardCls: "status-caution", badgeCls: "amber", color: "var(--s-warn)" };
  return { label: "REST", pill: "rest", cardCls: "status-rest", badgeCls: "red", color: "var(--s-accent)" };
}

function shortStageLabel(stage, widthPx) {
  const clean = String(stage || "").replace(/\s*\(\d+\/\d+\)\s*$/, "").trim();
  const upper = clean.toUpperCase();
  if (widthPx >= upper.length * 7.5 + 10) return upper;
  const abbrevMap = [
    ["WARM", "WU"],
    ["COOL", "CD"],
    ["RECOV", "REC"],
    ["FLOAT", "FLT"],
    ["ACTIV", "STR"],
    ["STRID", "STR"],
    ["THRESH", "LT2"],
    ["TEMPO", "TMP"],
    ["VO2", "VO2"],
    ["INTERV", "INT"],
    ["LONG", "LONG"],
    ["EASY", "EASY"],
    ["WALK", "WALK"],
    ["MOBIL", "MOB"],
    ["HILL", "HILL"],
    ["PROG", "PROG"],
    ["REST", "REST"],
  ];
  for (const [prefix, short] of abbrevMap) {
    if (upper.startsWith(prefix)) return widthPx >= short.length * 7 + 8 ? short : "";
  }
  const first = upper.split(/\s+/)[0] || "";
  return (first && widthPx >= first.length * 7 + 8) ? first : "";
}

export function renderWorkoutStepBar(steps) {
  if (!Array.isArray(steps) || !steps.length) return "";
  const totalSec = steps.reduce((acc, s) => acc + Math.max(1, Number(s.duration_sec || 0)), 0);
  if (totalSec <= 0) return "";
  const w = 680, h = 144;
  const axisX = 34, plotW = w - axisX - 4, topY = 24, baseY = 118;
  const gap = steps.length > 8 ? 2 : 3;

  const yForZone = (z) => {
    if (z === "Z5") return 26;
    if (z === "Z4") return 34;
    if (z === "Z3") return 56;
    if (z === "Z2") return 70;
    if (z === "Z1") return 92;
    return 102;
  };
  const colForZone = (z) => {
    if (z === "Z4" || z === "Z5") return "var(--s-seg-high)";
    if (z === "Z3") return "var(--s-seg-mid)";
    if (z === "Z0") return "var(--s-seg-rest)";
    return "var(--s-seg-low)";
  };

  let defaultIdx = steps.findIndex(s => /^Z[3-5]$/i.test(String(s.zone || "")));
  if (defaultIdx < 0) defaultIdx = 0;

  const parsedSteps = steps.map((s) => {
    const durS = Math.max(1, Number(s.duration_sec || 0));
    const z = String(s.zone || "Z2").toUpperCase();
    const zKey = /^Z[0-5]$/.test(z) ? z : "Z2";
    const durLbl = durS >= 60 ? `${+(durS / 60).toFixed(1)}m` : `${durS}s`;
    const repBit = s.rep_index ? ` (${s.rep_index}/${s.rep_total})` : "";
    return {
      durS,
      zKey,
      durLbl,
      stage: `${s.label || "Segment"}${repBit}`,
      target: s.target || zKey,
      cue: s.cue || s.description || `Hold ${s.target || zKey} effort smoothly.`,
    };
  });

  const guides = [
    { label: "Z4", y: 34 },
    { label: "Z2", y: 70 },
    { label: "Z1", y: 92 },
  ].map(g =>
    `<line x1="${axisX}" y1="${g.y}" x2="${w - 4}" y2="${g.y}" stroke="var(--s-line-soft)" stroke-width="1" stroke-dasharray="3 3" />`
    + `<text x="0" y="${g.y + 4}" font-size="11" font-family="var(--font-mono)" fill="var(--s-muted)">${g.label}</text>`
  ).join("");

  let cx = axisX;
  const bars = parsedSteps.map((ps, idx) => {
    const rawW = (ps.durS / totalSec) * plotW;
    const bw = Math.max(16, rawW - gap);
    const x = cx;
    cx += rawW;
    const y = yForZone(ps.zKey);
    const bh = baseY - y;
    const fill = colForZone(ps.zKey);
    const isAct = idx === defaultIdx;
    const shortLbl = bw > 30 ? shortStageLabel(ps.stage, bw) : "";
    const tip = `${ps.stage}: ${ps.durLbl} @ ${ps.target}`;
    return `<g class="seg-hit${isAct ? " is-active" : ""}" data-step-idx="${idx}" data-stage="${escHtml(ps.stage)}" data-dur="${escHtml(ps.durLbl)}" data-target="${escHtml(ps.target)}" data-zone="${escHtml(ps.zKey)}" data-cue="${escHtml(ps.cue)}" role="button" tabindex="0" aria-label="${escHtml(tip)}">
      <rect x="${x.toFixed(1)}" y="${topY}" width="${bw.toFixed(1)}" height="${baseY - topY}" fill="transparent" />
      <rect class="seg-fill" x="${x.toFixed(1)}" y="${y}" width="${bw.toFixed(1)}" height="${bh}" fill="${fill}" fill-opacity="${isAct ? "0.34" : "0.14"}" />
      <line class="seg-cap" x1="${x.toFixed(1)}" y1="${y}" x2="${(x + bw).toFixed(1)}" y2="${y}" stroke="${fill}" stroke-width="${isAct ? "3" : "2"}" />
      <line class="seg-active-mark" x1="${x.toFixed(1)}" y1="${topY - 6}" x2="${(x + bw).toFixed(1)}" y2="${topY - 6}" stroke="var(--s-accent)" stroke-width="3" style="opacity:${isAct ? "1" : "0"};" />
      ${shortLbl ? `<text x="${(x + bw / 2).toFixed(1)}" y="${h - 6}" text-anchor="middle" font-size="11" font-family="var(--font-mono)" fill="${isAct ? "var(--s-ink)" : "var(--s-muted)"}">${escHtml(shortLbl)}</text>` : ""}
    </g>`;
  }).join("");

  const act = parsedSteps[defaultIdx];
  return `
    <div class="sw-graph-frame step-bar-wrap" aria-label="Workout intensity step profile">
      <div class="sw-graph-meta">
        <span class="sw-kicker">Run Segment Profile</span>
        <span class="mono" style="font-size:11px;color:var(--s-muted);">${Math.round(totalSec / 60)}m &middot; ${steps.length} segment${steps.length === 1 ? "" : "s"} &middot; Click any block</span>
      </div>
      <svg class="sw-seg-svg" viewBox="0 0 ${w} ${h}" aria-label="Interactive run segment intensity graph">
        ${guides}
        <line x1="${axisX}" y1="${baseY}" x2="${w - 4}" y2="${baseY}" stroke="var(--s-line-strong)" stroke-width="1" />
        ${bars}
      </svg>
      <div class="sw-seg-readout">
        <div class="sw-seg-readout-left mono">
          <strong data-seg-out="stage" style="color:var(--s-ink);">${escHtml(act.stage.toUpperCase())}</strong>
          <span style="color:var(--s-muted);">&middot;</span>
          <span data-seg-out="dur">${escHtml(act.durLbl)}</span>
          <span style="color:var(--s-muted);">&middot;</span>
          <span class="seg-pace" data-seg-out="target">${escHtml(act.target)}</span>
          <span style="color:var(--s-muted);">&middot;</span>
          <span data-seg-out="zone">${escHtml(act.zKey)}</span>
        </div>
        <div class="sw-seg-cue" data-seg-out="cue">${escHtml(act.cue)}</div>
      </div>
    </div>
  `;
}

function svgSparkline(values, stroke) {
  if (!Array.isArray(values) || values.length < 2) {
    return `<svg viewBox="0 0 64 18" width="64" height="18" aria-hidden="true"><line x1="2" y1="9" x2="62" y2="9" stroke="var(--s-line)" stroke-width="1" stroke-dasharray="2 2"/></svg>`;
  }
  const w = 64, h = 18;
  const nums = values.map(Number).filter(Number.isFinite);
  if (nums.length < 2) return `<svg viewBox="0 0 64 18" width="64" height="18" aria-hidden="true"></svg>`;
  const min = Math.min(...nums);
  const max = Math.max(...nums);
  const range = max - min || 1;
  const pts = nums.map((v, i) => {
    const x = 2 + (i * (w - 4)) / (nums.length - 1);
    const y = 3 + (1 - (v - min) / range) * (h - 6);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  return `<svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" style="display:block;" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="${stroke}" stroke-width="1.6" /></svg>`;
}

export function renderRaceWeekCountdown(rw) {
  const el = document.getElementById("raceWeekCountdownCard");
  if (!el) return;
  if (!rw || !rw.active) { el.style.display = "none"; return; }
  el.style.display = "block";
  const ms = Array.isArray(rw.milestones) ? rw.milestones : [];
  el.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;">
      <strong>RACE WEEK &middot; ${escHtml(rw.race_name)} (${escHtml(rw.race_date)})</strong>
      <span class="mono" style="color:var(--s-accent);font-weight:700;">D-${escHtml(rw.days_to_race ?? 0)}</span>
    </div>
    ${ms.length ? `<div class="milestone-grid">${ms.map(m => `<div class="milestone-item${m.done ? " done" : ""}"><strong>${escHtml(m.label)}</strong><div class="kpi-sub">${escHtml(m.detail || "")}</div></div>`).join("")}</div>` : ""}
  `;
}

export function renderWeeklyReview() {
  // Weekly review summary is folded into Calendar / Today spec matrix for minimalism.
}

export function renderOnboardingBanner(systemInfo, races) {
  const el = document.getElementById("onboardingBanner");
  if (!el) return;
  const isSeed = !!(systemInfo && systemInfo.has_only_seed_data);
  const hasKey = !!(systemInfo && systemInfo.intervals_api_key_set);
  const hasRace = Array.isArray(races) && races.length > 0;
  if (!isSeed && hasKey && hasRace) { el.style.display = "none"; return; }
  const missing = [];
  if (!hasKey) missing.push("Intervals.icu API key (06 System)");
  if (!hasRace) missing.push("goal race (03 Plan)");
  el.style.display = "block";
  el.innerHTML = isSeed
    ? `<strong>Demo Data Active:</strong> Connect your ${escHtml(missing.length ? missing.join(" and ") : "Intervals.icu account (06 System)")} for live prescriptions and projections.`
    : `<strong>Setup:</strong> Configure your ${escHtml(missing.join(" and "))} for live prescriptions and projections.`;
}

export function renderRepDebriefBox(d, sourceDate = "", activeQualityMod = null, { compact = false } = {}) {
  if (!d || !d.verdict) return "";
  const verdict = String(d.verdict).toUpperCase();
  const note = d.coaching_note || d.label || verdict;
  const modActive = !!(activeQualityMod && activeQualityMod.active);
  const canAdjust = d.suggested_action === "ADJUST_QUALITY_TSS" && Number(d.suggested_tss_scale) > 0 && Number(d.suggested_tss_scale) < 1;
  const scaleVal = canAdjust ? Number(d.suggested_tss_scale) : 0.85;
  const pctRed = canAdjust ? Number(d.suggested_pct_reduction ?? Math.round((1 - scaleVal) * 100)) : 0;
  const labelArg = escHtml(String(d.label || "Rep fade debrief").replace(/'/g, "\\'"));
  const applyBtn = (canAdjust && !modActive && !compact)
    ? ` <button type="button" class="sw-text-act" onclick="applyQualityTssModifier(${scaleVal}, '${escHtml(sourceDate)}', '${labelArg}')">Trim next quality -${escHtml(pctRed)}%</button>`
    : "";
  const clearBtn = (modActive && !compact)
    ? ` <button type="button" class="sw-text-act" onclick="clearQualityTssModifier()">Clear -${escHtml(activeQualityMod.pct_reduction)}% trim</button>`
    : "";
  return `<div class="sw-debrief-strip mono"><strong>DEBRIEF:</strong> ${escHtml(note)}${applyBtn}${clearBtn}</div>`;
}

export function renderLastExecutionStrip() {
  // Integrated into Today's Week & 4-Day Horizon / Why inspector to match mockup density.
}

export function openRpeForDate(dateIso) {
  const dEl = document.getElementById("rpeDate");
  if (dEl && dateIso) dEl.value = dateIso;
  const tabBtn = document.querySelector('[data-today-tab="log"]');
  if (tabBtn) tabBtn.click();
}

export function renderHeroToday(ad, schedulerInfo = null, systemInfo = null, shoeMileage = null, recommendedShoe = null, weatherInfo = null, heatAcclimation = null, activeQualityMod = null, latestMetrics = null, races = null, dailyPlan = null, gaps = null) {
  const heroEl = document.getElementById("heroTodayCard");
  if (!heroEl || !ad) return;

  const sm = statusMeta(ad);
  const isDoneToday = ad.status === "COMPLETED_TODAY";
  const ir = ad.injury_risk || {};
  const riskPct = Number(ir.risk_pct ?? 0);
  const score = isDoneToday ? 100 : (ir.hard_override ? 0 : Math.round(Math.max(0, 100 - riskPct)));
  const durMin = Math.round(Number((ad.workout && ad.workout.duration_min) || ad.duration_min || 0));
  const distKm = ad.distance_km != null && Number(ad.distance_km) > 0 ? Number(ad.distance_km).toFixed(1) : "0.0";
  const todayDate = localIsoDate(0);
  const syncTxt = schedulerInfo && schedulerInfo.last_run_at ? `SYNCED ${String(schedulerInfo.last_run_at).slice(11, 16)}` : "LOCAL";
  const gapList = Array.isArray(gaps) ? gaps : ((systemInfo && Array.isArray(systemInfo.gaps)) ? systemInfo.gaps : []);
  const gapCount = gapList.length;

  const steps = (!isDoneToday && ad.adapted_type !== "REST" && ad.workout && Array.isArray(ad.workout.steps) && ad.workout.steps.length)
    ? ad.workout.steps
    : [
        { label: "Easy Walk", duration_sec: 1200, zone: "Z0", target: "Relaxed", cue: "Sunlight and light blood flow; keep HR under 105 bpm." },
        { label: "Mobility Flow", duration_sec: 900, zone: "Z0", target: "Calm", cue: "Calves, ankle dorsiflexion, hip flexors, thoracic opener." },
      ];
  const stepBarHtml = renderWorkoutStepBar(steps);

  const aRace = Array.isArray(races) ? (races.find(r => r.priority === "A") || races[0]) : null;
  let raceTxt = "NO GOAL RACE";
  if (aRace) {
    const cleanName = String(aRace.name || "Goal Race").replace(/\s*\([^)]*\)\s*$/, "").trim().toUpperCase();
    const shortName = cleanName.length > 20 ? `${cleanName.slice(0, 19).trim()}…` : cleanName;
    const dOut = aRace.days_to_race != null
      ? aRace.days_to_race
      : (aRace.race_date ? Math.max(0, Math.round((new Date(`${aRace.race_date}T12:00:00`) - new Date(`${todayDate}T12:00:00`)) / 86400000)) : null);
    raceTxt = `${shortName}${dOut != null ? ` · D-${dOut}` : ""}`;
  }
  const dpToday = dailyPlan && Array.isArray(dailyPlan.days) ? dailyPlan.days[0] : null;
  const allowanceTxt = dpToday && dpToday.km != null
    ? `${Number(dpToday.km).toFixed(1)} KM CAP`
    : (ad.distance_km ? `${distKm} KM` : "REST CAP");
  const lm = latestMetrics || {};
  const hrvOk = lm.hrv_status ? lm.hrv_status === "OK" : lm.hrv_z != null;
  const rhrOk = lm.rhr_status ? lm.rhr_status === "OK" : lm.rhr_z != null;
  const vitalsParts = [];
  if (hrvOk && lm.hrv_z != null) vitalsParts.push(`HRV Z ${Number(lm.hrv_z).toFixed(1)}`);
  if (rhrOk && lm.rhr_z != null) vitalsParts.push(`RHR Z ${Number(lm.rhr_z).toFixed(1)}`);
  if (lm.sleep_hours != null) vitalsParts.push(`${lm.sleep_hours}h`);
  const hasReadinessVitals = (hrvOk && lm.hrv_z != null) || (rhrOk && lm.rhr_z != null);
  const vitalsTxt = hasReadinessVitals
    ? vitalsParts.join(" · ")
    : (lm.sleep_hours != null ? `No readiness data · ${lm.sleep_hours}h` : "No readiness data");

  const strainNotice = !isDoneToday ? formatSustainedStrainNotice(dailyPlan) : null;
  const strainHtml = strainNotice
    ? `<div class="sw-debrief-strip" data-strain-sustained style="border-left-color:var(--s-warn);margin-top:10px;"><strong>${escHtml(strainNotice.title.toUpperCase())}:</strong> ${escHtml(strainNotice.text)}</div>`
    : "";

  const hasKey = !!(systemInfo && systemInfo.intervals_api_key_set);
  const verdictText = isDoneToday
    ? "Session logged today. Recovery metrics and tomorrow's allowance will refresh after sync."
    : ((ad.selection_rationale && ad.selection_rationale.summary) || ad.workout.summary || "");

  const rtrActive = !!(ad.rtr_gate && ad.rtr_gate.active);
  const rtrCleared = !!(systemInfo && systemInfo.rtr_cleared_date);
  const rtrClearBtn = (rtrActive && !isDoneToday)
    ? `<button type="button" class="sw-text-act" onclick="clearRtrGateEarly()">Clear RTR Gate</button>`
    : (rtrCleared ? `<button type="button" class="sw-text-act" onclick="restoreRtrGate()">Restore RTR</button>` : "");

  heroEl.innerHTML = `
    <div class="sw-hero-left">
      <div class="sw-kicker">${escHtml(todayDate)} &middot; ${durMin} MIN &middot; ${escHtml(syncTxt)}${gapCount ? ` &middot; ${gapCount} GAPS` : ""}${activeQualityMod && activeQualityMod.active ? ` &middot; -${escHtml(activeQualityMod.pct_reduction)}% TSS TRIM` : ""}</div>
      <div class="sw-hero-headline">
        <div class="sw-giant-km">${escHtml(distKm)}<span class="sw-giant-unit">KM</span></div>
        <div class="sw-title-block">
          <h1 class="sw-workout-title">${escHtml((ad.workout && ad.workout.title) || "Daily Session")}</h1>
          <div class="sw-workout-sub">${escHtml((ad.workout && ad.workout.summary) || "")}</div>
        </div>
      </div>
      ${stepBarHtml}
      <div class="sw-actions">
        ${!isDoneToday && hasKey ? `<button type="button" class="sw-cta" onclick="pushTodayToIntervals()">Push to Intervals.icu &#8599;</button>` : `<button type="button" class="sw-cta" onclick="recordTodayRx()">Lock Prescription</button>`}
        ${!isDoneToday ? `<button type="button" class="sw-text-act" onclick="moveTodayToTomorrow()">Swap Tomorrow</button>` : ""}
        ${recommendedShoe ? `<span class="mono" style="font-size:11px;color:var(--s-muted);">SHOE: ${escHtml(recommendedShoe.name)}</span>` : ""}
        ${rtrClearBtn}
      </div>
    </div>
    <div class="sw-hero-right">
      <div>
        <div class="sw-kicker">Readiness Index</div>
        <div class="sw-readiness-row">
          <span class="sw-readiness-num" style="color:${sm.color};">${isDoneToday ? "OK" : (ir.hard_override ? "!" : score)}</span>
          <span class="sw-readiness-lbl" style="color:${sm.color};">${escHtml(sm.label)}</span>
        </div>
        <p class="sw-verdict">${escHtml(verdictText)}</p>
        ${strainHtml}
      </div>
      <div class="sw-right-spec">
        <div class="sw-right-spec-row mono"><span style="color:var(--s-muted);">TARGET</span><strong>${escHtml(raceTxt)}</strong></div>
        <div class="sw-right-spec-row mono"><span style="color:var(--s-muted);">ALLOWANCE</span><strong>${escHtml(allowanceTxt)}</strong></div>
        <div class="sw-right-spec-row mono"><span style="color:var(--s-muted);">VITALS</span><span>${escHtml(vitalsTxt)}</span></div>
      </div>
    </div>
  `;

  const syntaxEl = document.getElementById("heroIcuSyntaxBox");
  if (syntaxEl) {
    syntaxEl.textContent = (ad.workout && ad.workout.intervals_icu_syntax) || "No structured Intervals.icu syntax for today.";
  }
}

function vitalStatusMeta(key, v) {
  if (!v || v.z == null) {
    if (key === "sleep" && v && v.today != null) {
      if (v.rest_value != null && v.today < v.rest_value) return { color: "var(--s-accent)", tag: "CRITICAL" };
      if (v.warn_value != null && v.today < v.warn_value) return { color: "var(--s-warn)", tag: "SHORT" };
    }
    const tag = v && v.status === "NO_TODAY"
      ? "NO LOG"
      : (v && v.status === "INSUFFICIENT_7D" ? "NEED 7D" : "BASELINE");
    return { color: "var(--s-muted)", tag };
  }
  const z = Number(v.z);
  if (key === "hrv") {
    if (v.rest_z != null && z <= Number(v.rest_z)) return { color: "var(--s-accent)", tag: "REST TAIL" };
    if (v.warn_z != null && z <= Number(v.warn_z)) return { color: "var(--s-warn)", tag: "LOW TAIL" };
    return { color: z >= 0 ? "var(--s-done)" : "var(--s-ink)", tag: "IN RANGE" };
  }
  if (key === "rhr") {
    if (v.warn_z != null && z >= Number(v.warn_z) + 0.75) return { color: "var(--s-accent)", tag: "HIGH TAIL" };
    if (v.warn_z != null && z >= Number(v.warn_z)) return { color: "var(--s-warn)", tag: "ELEVATED" };
    return { color: z <= 0 ? "var(--s-done)" : "var(--s-ink)", tag: "IN RANGE" };
  }
  // sleep
  if (v.today != null && v.rest_value != null && Number(v.today) < Number(v.rest_value)) {
    return { color: "var(--s-accent)", tag: "CRITICAL" };
  }
  if (v.today != null && v.warn_value != null && Number(v.today) < Number(v.warn_value)) {
    return { color: "var(--s-warn)", tag: "SHORT" };
  }
  return { color: z >= 0 ? "var(--s-done)" : "var(--s-ink)", tag: "IN RANGE" };
}

function ordinalSuffix(n) {
  const v = Math.abs(Math.round(Number(n)));
  const mod100 = v % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${v}TH`;
  switch (v % 10) {
    case 1: return `${v}ST`;
    case 2: return `${v}ND`;
    case 3: return `${v}RD`;
    default: return `${v}TH`;
  }
}

function fmtVitalNum(val, key) {
  if (val == null || !Number.isFinite(Number(val))) return "—";
  const n = Number(val);
  if (key === "sleep") return `${n.toFixed(1)}H`;
  if (key === "hrv") return `${Math.round(n)} MS`;
  return `${Number.isInteger(n) ? n : n.toFixed(1)} BPM`;
}

function renderVitalNormalSvg(key, title, v, statusColor) {
  const w = 320, h = 82;
  const zMin = -3.0, zMax = 3.0;
  const padL = 14, padR = 14, plotW = w - padL - padR;
  const topY = 12, baseY = 62, plotH = baseY - topY;
  const xOf = (z) => padL + ((z - zMin) / (zMax - zMin)) * plotW;
  const pdf = (z) => Math.exp(-0.5 * z * z);
  const yOf = (z) => baseY - pdf(z) * plotH;

  const curvePts = [];
  for (let i = 0; i <= 60; i++) {
    const z = zMin + (i / 60) * (zMax - zMin);
    curvePts.push(`${xOf(z).toFixed(1)},${yOf(z).toFixed(1)}`);
  }
  const curvePoly = curvePts.join(" ");

  const hasBaseline = !!(v && Array.isArray(v.ticks) && v.ticks.length === 5);
  if (!hasBaseline) {
    const bn = (v && v.baseline_n) || 0;
    const minB = (v && v.min_baseline_n) || (key === "sleep" ? 7 : 14);
    const label = `${title} personal baseline pending (${bn}/${minB} days)`;
    return `<svg class="sw-vital-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="${escHtml(label)}">
      <title>${escHtml(label)}</title>
      <polyline points="${curvePoly}" fill="none" stroke="var(--s-muted)" stroke-width="1.2" stroke-dasharray="3 3" opacity="0.35" />
      <line x1="${padL}" y1="${baseY}" x2="${w - padR}" y2="${baseY}" stroke="var(--s-line-strong)" stroke-width="1" />
      <text x="${(w / 2).toFixed(1)}" y="${(baseY - 16).toFixed(1)}" text-anchor="middle" font-size="10" font-family="var(--font-mono)" fill="var(--s-muted)">BASELINE ${bn}/${minB}D</text>
    </svg>`;
  }

  const areaPolygon = (zA, zB) => {
    const a = Math.max(zMin, Math.min(zMax, Number(zA)));
    const b = Math.max(zMin, Math.min(zMax, Number(zB)));
    if (b - a < 0.02) return "";
    const steps = Math.max(24, Math.ceil(((b - a) / (zMax - zMin)) * 60));
    const pts = [`${xOf(a).toFixed(1)},${baseY}`];
    for (let i = 0; i <= steps; i++) {
      const z = a + (i / steps) * (b - a);
      pts.push(`${xOf(z).toFixed(1)},${yOf(z).toFixed(1)}`);
    }
    pts.push(`${xOf(b).toFixed(1)},${baseY}`);
    return pts.join(" ");
  };

  // 1. Subtle 12-bin empirical histogram behind the curve
  const bins = Array.isArray(v.bins) ? v.bins : [];
  const binW = (zMax - zMin) / 12;
  const histSvg = bins.length === 12
    ? bins.map((b, i) => {
        const bh = Math.max(0, Math.min(1.05, Number(b || 0)) * plotH);
        if (bh <= 0.5) return "";
        const x1 = xOf(zMin + i * binW) + 0.8;
        const bw = Math.max(1, xOf(zMin + (i + 1) * binW) - xOf(zMin + i * binW) - 1.6);
        return `<rect x="${x1.toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" fill="var(--s-ink)" fill-opacity="0.08" />`;
      }).join("")
    : "";

  // 2. Shaded curve regions
  const warnZ = v.warn_z != null ? Number(v.warn_z) : null;
  const restZ = v.rest_z != null ? Number(v.rest_z) : null;
  const shadeParts = [];
  if (v.direction === "lower_better") {
    const normPts = areaPolygon(zMin, warnZ != null ? Math.min(zMax, warnZ) : zMax);
    if (normPts) shadeParts.push(`<polygon points="${normPts}" fill="var(--s-seg-mid)" fill-opacity="0.14" />`);
    if (warnZ != null) {
      const warnPts = areaPolygon(warnZ, zMax);
      if (warnPts) shadeParts.push(`<polygon points="${warnPts}" fill="var(--s-warn)" fill-opacity="0.24" />`);
    }
  } else {
    const normPts = areaPolygon(warnZ != null ? Math.max(zMin, warnZ) : zMin, zMax);
    if (normPts) shadeParts.push(`<polygon points="${normPts}" fill="var(--s-seg-mid)" fill-opacity="0.14" />`);
    if (warnZ != null) {
      const warnStart = restZ != null ? Math.max(zMin, restZ) : zMin;
      const warnPts = areaPolygon(warnStart, warnZ);
      if (warnPts) shadeParts.push(`<polygon points="${warnPts}" fill="var(--s-warn)" fill-opacity="0.22" />`);
    }
    if (restZ != null) {
      const restPts = areaPolygon(zMin, restZ);
      if (restPts) shadeParts.push(`<polygon points="${restPts}" fill="var(--s-accent)" fill-opacity="0.26" />`);
    }
  }

  // 3. Dashed vertical threshold lines
  const threshParts = [];
  if (warnZ != null && warnZ >= -2.92 && warnZ <= 2.92) {
    const tx = xOf(warnZ).toFixed(1);
    threshParts.push(`<line x1="${tx}" y1="${topY}" x2="${tx}" y2="${baseY}" stroke="var(--s-warn)" stroke-width="1" stroke-dasharray="2.5 2.5" opacity="0.85" />`);
  }
  if (restZ != null && restZ >= -2.92 && restZ <= 2.92) {
    const tx = xOf(restZ).toFixed(1);
    threshParts.push(`<line x1="${tx}" y1="${topY}" x2="${tx}" y2="${baseY}" stroke="var(--s-accent)" stroke-width="1" stroke-dasharray="2.5 2.5" opacity="0.85" />`);
  }

  // 4. Mean guide & x-axis ticks
  const meanX = xOf(0).toFixed(1);
  const ticksSvg = [-2, -1, 0, 1, 2].map((k, idx) => {
    const tx = xOf(k).toFixed(1);
    const rawTick = v.ticks[idx];
    const lbl = k === 0 ? `μ ${rawTick}` : `${rawTick}`;
    const col = k === 0 ? "var(--s-ink-soft)" : "var(--s-muted)";
    return `<line x1="${tx}" y1="${baseY}" x2="${tx}" y2="${baseY + 3}" stroke="var(--s-line-strong)" stroke-width="1" opacity="${k === 0 ? "1" : "0.55"}" />`
      + `<text x="${tx}" y="76" text-anchor="middle" font-size="9.5" font-family="var(--font-mono)" fill="${col}">${escHtml(lbl)}</text>`;
  }).join("");

  // 5. Optional hollow secondary dot for today's single-day value (HRV / RHR)
  let todayDotSvg = "";
  if ((key === "hrv" || key === "rhr") && v.today_z != null && v.z != null && Math.abs(Number(v.today_z) - Number(v.z)) >= 0.08) {
    const tzc = Math.max(-2.92, Math.min(2.92, Number(v.today_z)));
    todayDotSvg = `<circle cx="${xOf(tzc).toFixed(1)}" cy="${yOf(tzc).toFixed(1)}" r="2.6" fill="var(--s-bg)" stroke="var(--s-ink-soft)" stroke-width="1.3" opacity="0.85" />`;
  }

  // 6. Primary position marker
  let markerSvg = "";
  if (v.z != null) {
    const rawZ = Number(v.z);
    const zc = Math.max(-2.92, Math.min(2.92, rawZ));
    const mx = xOf(zc);
    const my = yOf(zc);
    let arrowSvg = "";
    if (rawZ < -2.92) {
      arrowSvg = `<text x="${(mx - 6).toFixed(1)}" y="${(my + 3.5).toFixed(1)}" text-anchor="end" font-size="11" font-family="var(--font-mono)" fill="${statusColor}">‹</text>`;
    } else if (rawZ > 2.92) {
      arrowSvg = `<text x="${(mx + 6).toFixed(1)}" y="${(my + 3.5).toFixed(1)}" text-anchor="start" font-size="11" font-family="var(--font-mono)" fill="${statusColor}">›</text>`;
    }
    markerSvg = `<line x1="${mx.toFixed(1)}" y1="${baseY}" x2="${mx.toFixed(1)}" y2="${my.toFixed(1)}" stroke="${statusColor}" stroke-width="1.8" />`
      + `<circle cx="${mx.toFixed(1)}" cy="${my.toFixed(1)}" r="4.2" fill="${statusColor}" stroke="var(--s-bg)" stroke-width="1.5" />`
      + arrowSvg;
  }

  const ariaZ = v.z != null ? `${Number(v.z) >= 0 ? "+" : ""}${Number(v.z).toFixed(1)} SD` : "no current Z-score";
  const ariaPct = v.percentile != null ? `, ${ordinalSuffix(v.percentile).toLowerCase()} percentile` : "";
  const ariaLbl = `${title} personal normal distribution: ${ariaZ}${ariaPct} versus 60-day mean ${v.baseline_mean ?? "—"} ${v.unit || ""}`;

  return `<svg class="sw-vital-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="${escHtml(ariaLbl)}">
    <title>${escHtml(ariaLbl)}</title>
    ${histSvg}
    ${shadeParts.join("")}
    ${threshParts.join("")}
    <line x1="${meanX}" y1="${topY}" x2="${meanX}" y2="${baseY}" stroke="var(--s-ink)" stroke-width="1" stroke-dasharray="2 3" opacity="0.28" />
    <polyline points="${curvePoly}" fill="none" stroke="var(--s-ink-soft)" stroke-width="1.5" />
    <line x1="${padL}" y1="${baseY}" x2="${w - padR}" y2="${baseY}" stroke="var(--s-line-strong)" stroke-width="1" />
    ${ticksSvg}
    ${todayDotSvg}
    ${markerSvg}
  </svg>`;
}

export function renderTodayVitals(vitalsDist, latestMetrics = null) {
  const el = document.getElementById("todayVitalsRow");
  if (!el) return;
  const dist = vitalsDist || {};
  const lm = latestMetrics || {};

  const cards = [
    { key: "hrv", title: "HRV", kicker: "HRV · 7D AVG", v: dist.hrv || null },
    { key: "rhr", title: "Resting HR", kicker: "RESTING HR · 7D AVG", v: dist.rhr || null },
    { key: "sleep", title: "Sleep", kicker: "SLEEP · LAST NIGHT", v: dist.sleep || null },
  ];

  el.innerHTML = cards.map(({ key, title, kicker, v }) => {
    const sm = vitalStatusMeta(key, v);
    const fallbackVal = key === "sleep" ? lm.sleep_hours : (key === "hrv" ? lm.hrv_7d_mean : lm.rhr);
    const primaryVal = (v && v.current != null) ? v.current : (v && v.today != null ? v.today : fallbackVal);
    const primaryTxt = fmtVitalNum(primaryVal, key);
    const zTxt = (v && v.z != null)
      ? `${Number(v.z) >= 0 ? "+" : ""}${Number(v.z).toFixed(1)}σ`
      : sm.tag;

    let footLeft = "";
    if (key === "hrv" || key === "rhr") {
      const todayBit = v && v.today != null ? `TODAY ${fmtVitalNum(v.today, key)}` : "NO LOG TODAY";
      const muBit = v && v.baseline_mean != null ? ` · μ ${fmtVitalNum(v.baseline_mean, key)}` : "";
      footLeft = `${todayBit}${muBit}`;
    } else {
      const minBit = v && v.warn_value != null ? `MIN ${Number(v.warn_value).toFixed(1)}H` : "SLEEP";
      const muBit = v && v.baseline_mean != null
        ? ` · μ ${Number(v.baseline_mean).toFixed(1)}H${v.baseline_sd != null ? ` ± ${Number(v.baseline_sd).toFixed(1)}H` : ""}`
        : "";
      footLeft = `${minBit}${muBit}`;
    }

    let footRight = "";
    if (v && v.percentile != null) {
      footRight = `${ordinalSuffix(v.percentile)} %ILE`;
    } else if (v && v.status === "NO_TODAY") {
      footRight = "NO LOG TODAY";
    } else if (v && v.baseline_n != null && v.min_baseline_n != null && v.baseline_n < v.min_baseline_n) {
      footRight = `NEED ${v.min_baseline_n}D`;
    } else if (v && v.baseline_n) {
      footRight = `N=${v.baseline_n}`;
    }

    return `
      <div class="sw-vital-cell" data-vital="${escHtml(key)}">
        <div class="sw-vital-head">
          <span class="sw-kicker">${escHtml(kicker)}</span>
          <span class="sw-vital-val mono">
            <strong>${escHtml(primaryTxt)}</strong>
            <span class="sw-vital-z" style="color:${sm.color};">${escHtml(zTxt)}</span>
          </span>
        </div>
        ${renderVitalNormalSvg(key, title, v, sm.color)}
        <div class="sw-vital-foot mono">
          <span>${escHtml(footLeft)}</span>
          <span>${escHtml(footRight)}</span>
        </div>
      </div>
    `;
  }).join("");
}

function selectHeatSlots(weatherInfo) {
  const hw = weatherInfo && (weatherInfo.heat_window || weatherInfo.morning_window);
  if (!hw || !Array.isArray(hw.slots) || !hw.slots.length) return [];
  const targets = [6, 9, 12, 17, 20];
  const picked = [];
  for (const hr of targets) {
    const match = hw.slots.reduce((best, s) =>
      Math.abs(Number(s.hour) - hr) < Math.abs(Number(best.hour) - hr) ? s : best
    , hw.slots[0]);
    if (match && !picked.some(p => p.hour === match.hour)) picked.push(match);
  }
  return picked.slice(0, 5);
}

export function renderTodaySpecMatrix(data) {
  const el = document.getElementById("todaySpecMatrix");
  if (!el || !data) return;
  const l = data.latest || data.latest_metrics || {};
  const series = Array.isArray(data.series) ? data.series.slice(-7) : [];
  const wp = data.week_progress || (data.state_vector && data.state_vector.week_progress) || {};
  const wkDone = Math.round(Number(wp.completed_km ?? l.vol_7d_km ?? 0));
  const wkTarget = Math.round(Number(wp.target_km ?? 0));

  const ctlSpark = series.map(d => d.ctl).filter(v => v != null);
  const acwrSpark = series.map(d => d.sys_acwr).filter(v => v != null);
  const mechSpark = series.map(d => d.mech_acwr).filter(v => v != null);
  const volSpark = series.map(d => d.vol_7d_km).filter(v => v != null);

  // Col 2: Interactive 5-bar Heat & Window
  const slots = selectHeatSlots(data.weather);
  const hw = data.weather && (data.weather.heat_window || data.weather.morning_window);
  let wxHtml = `<div class="sw-col-head"><span>Heat &amp; Window</span><span>OFF</span></div><div class="kpi-sub">Enable Open-Meteo weather in 06 System for hourly WBGT heat windows.</div>`;
  if (slots.length) {
    const maxW = Math.max(...slots.map(s => Number(s.wbgt_c ?? s.temp_c ?? 20)));
    const minW = Math.min(...slots.map(s => Number(s.wbgt_c ?? s.temp_c ?? 10))) - 2.2;
    const span = Math.max(2, maxW - minW);
    const active = slots[0];
    const bestWin = hw && hw.best_morning ? hw.best_morning.hour_fmt : (hw && hw.scan_range ? hw.scan_range : `${String(active.hour).padStart(2, "0")}:00`);
    const fmtTax = (s) => s.force_hr_fallback ? "HR CAP" : (Number(s.pace_penalty_pct || 0) > 0 ? `+${s.pace_penalty_pct}%` : "0.0%");
    const fmtNote = (s) => {
      const hb = heatBandMeta(s.level);
      const cond = s.is_heavy_rain_or_storm ? "Storm/rain advisory." : (s.is_rainy ? `Rain ${Math.round(s.precip_prob || 0)}%.` : (s.is_strong_wind ? `Wind ${Math.round(s.wind_kph || 0)} km/h.` : hb.lvl));
      return `${s.temp_c}°C / Dew ${s.dew_point_c}°C · ${cond}`;
    };
    wxHtml = `
      <div class="sw-col-head"><span>Heat &amp; Window</span><span>${escHtml(bestWin)}</span></div>
      <div class="sw-wx-kv mono" data-wx-kv>
        <div><span style="color:var(--s-muted);">TEMP</span> <strong data-wx-out="temp">${escHtml(Math.round(Number(active.temp_c)))}&deg;C</strong></div>
        <div><span style="color:var(--s-muted);">WBGT</span> <strong data-wx-out="wbgt">${escHtml(active.wbgt_c != null ? `${active.wbgt_c}°C` : "—")}</strong></div>
        <div><span style="color:var(--s-muted);">DEW</span> <strong data-wx-out="dew">${escHtml(Math.round(Number(active.dew_point_c)))}&deg;C</strong></div>
        <div><span style="color:var(--s-muted);">TAX</span> <strong data-wx-out="tax">${escHtml(fmtTax(active))}</strong></div>
      </div>
      <div class="sw-bars" role="group" aria-label="Hourly heat bars">
        ${slots.map((s, idx) => {
          const val = Number(s.wbgt_c ?? s.temp_c ?? 15);
          const pct = Math.max(22, Math.round(((val - minW) / span) * 100));
          const isAct = idx === 0;
          return `<button type="button" class="sw-bar-btn" data-wx-slot="${idx}" data-wx-time="${escHtml(String(s.hour).padStart(2, "0") + ":00")}" data-wx-temp="${escHtml(Math.round(Number(s.temp_c)) + "°C")}" data-wx-wbgt="${escHtml(s.wbgt_c != null ? s.wbgt_c + "°C" : "—")}" data-wx-dew="${escHtml(Math.round(Number(s.dew_point_c)) + "°C")}" data-wx-tax="${escHtml(fmtTax(s))}" data-wx-note="${escHtml(fmtNote(s))}" aria-label="${escHtml(s.hour_fmt || s.hour + ":00")}">
            <div class="sw-bar-col" style="height:${pct}%;background:${isAct ? "var(--s-accent)" : "var(--s-ink)"};opacity:${isAct ? "1" : "0.72"};"></div>
            <span class="mono" style="font-size:11px;color:${isAct ? "var(--s-ink)" : "var(--s-muted)"};font-weight:${isAct ? "700" : "400"};">${String(s.hour).padStart(2, "0")}h</span>
          </button>`;
        }).join("")}
      </div>
      <div class="sw-wx-note"><strong class="mono" data-wx-out="time">${String(active.hour).padStart(2, "0")}:00</strong> &middot; <span data-wx-out="note">${escHtml(fmtNote(active))}</span></div>
    `;
  }

  // Col 3: Week & 4-Day Horizon
  const dpDays = (data.daily_plan && Array.isArray(data.daily_plan.days)) ? data.daily_plan.days : [];
  const sched = Array.isArray(data.schedule_14d) ? data.schedule_14d : [];
  const ahead = dpDays.length
    ? dpDays.slice(0, 4).map((d, idx) => ({
        day: new Date(`${d.date}T12:00:00`).toLocaleDateString("en", { weekday: "short" }).toUpperCase(),
        km: Number(d.km || 0),
        session: sched[idx] ? sched[idx].title : (d.kind || "Plan"),
      }))
    : sched.slice(0, 4).map(d => ({
        day: String(d.weekday || "").toUpperCase().slice(0, 3),
        km: Number(d.estimated_km || d.distance_km || 0),
        session: d.title || d.workout_type || "Run",
      }));
  const maxKm = Math.max(10, ...ahead.map(a => a.km));
  const recentRuns = series.filter(d => Number(d.run_km || d.distance_km || 0) > 0).slice(-3);
  const pastStripHtml = recentRuns.length
    ? recentRuns.map(r => `<span>${new Date(`${r.date}T12:00:00`).toLocaleDateString("en", { weekday: "short" }).toUpperCase()} ${Math.round(Number(r.run_km || r.distance_km || 0))}K &#10003;</span>`).join("")
    : `<span>${wkDone}K logged this week</span>`;

  el.innerHTML = `
    <div class="sw-col">
      <div class="sw-col-head"><span>Physiology Matrix</span><span>7D</span></div>
      <div class="sw-matrix-row">
        <span>CTL / TSB ${infoTip("ctl")}</span>
        ${svgSparkline(ctlSpark, "var(--s-ink)")}
        <strong class="mono">${escHtml(l.ctl ?? "—")} / ${escHtml(l.tsb ?? "—")}</strong>
      </div>
      <div class="sw-matrix-row">
        <span>ACWR ${infoTip("sys_acwr")}</span>
        ${svgSparkline(acwrSpark, "var(--s-ink)")}
        <strong class="mono">${escHtml(l.sys_acwr ?? "—")}</strong>
      </div>
      <div class="sw-matrix-row">
        <span>Leg Impact ${infoTip("mech_acwr")}</span>
        ${svgSparkline(mechSpark, "var(--s-accent)")}
        <strong class="mono">${escHtml(l.mech_acwr ?? "—")}</strong>
      </div>
      <div class="sw-matrix-row">
        <span>Week Volume ${infoTip("allowance")}</span>
        ${svgSparkline(volSpark, "var(--s-done)")}
        <strong class="mono">${wkDone}${wkTarget > 0 ? `/${wkTarget}K` : "K"}</strong>
      </div>
    </div>
    <div class="sw-col">${wxHtml}</div>
    <div class="sw-col">
      <div class="sw-col-head"><span>Week &amp; 4-Day Horizon</span><span>KM</span></div>
      <div class="sw-past-strip mono">${pastStripHtml}</div>
      ${ahead.map((day, idx) => `
        <div class="sw-horizon-row">
          <span class="mono" style="font-weight:${idx === 0 ? "700" : "400"};color:${idx === 0 ? "var(--s-ink)" : "var(--s-muted)"};">${escHtml(day.day)}</span>
          <span class="mono">${day.km > 0 ? `${day.km.toFixed(0)}K` : "—"}</span>
          <div style="display:flex;align-items:center;gap:8px;min-width:0;">
            <div style="height:6px;width:${Math.round((day.km / maxKm) * 58)}%;min-width:${day.km > 0 ? 4 : 0}px;background:${idx === 0 ? "var(--s-accent)" : "var(--s-ink)"};flex-shrink:0;"></div>
            <span style="color:var(--s-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escHtml(day.session)}</span>
          </div>
        </div>
      `).join("")}
    </div>
  `;
}

export function renderTodayInspector(data) {
  const whyEl = document.getElementById("todayWhyContent");
  if (whyEl && data && data.adaptation) {
    const ad = data.adaptation;
    const ir = ad.injury_risk || {};
    const riskPct = Number(ir.risk_pct ?? 0);
    const riskBand = String(ir.band || "LOW").toUpperCase();
    const strainNotice = formatSustainedStrainNotice(data.daily_plan);
    const strainNoticeHtml = strainNotice
      ? `<div class="sw-debrief-strip" data-strain-sustained style="border-left-color:var(--s-warn);margin-bottom:10px;"><strong>${escHtml(strainNotice.title)}:</strong> ${escHtml(strainNotice.text)}${strainNotice.reasons.length ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">${strainNotice.reasons.map(r => `<span class="badge amber">${escHtml(r)}</span>`).join("")}</div>` : ""}</div>`
      : "";
    const triggers = Array.isArray(ad.triggers) ? ad.triggers : [];
    const drivers = Array.isArray(ir.drivers) ? ir.drivers.slice(0, 5) : [];
    const debriefHtml = data.last_execution && data.last_execution.rep_debrief
      ? renderRepDebriefBox(data.last_execution.rep_debrief, data.last_execution.date || "", data.active_quality_tss_modifier)
      : "";
    whyEl.innerHTML = `
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:22px;">
        <div>
          <div class="sw-kicker" style="margin-bottom:6px;">Coach Rationale &middot; Overload Risk Index: ${Math.round(riskPct)} (${escHtml(riskBand)}) ${infoTip("injury_risk")}</div>
          ${strainNoticeHtml}
          <p style="margin:0 0 10px;color:var(--s-ink-soft);line-height:1.55;">${escHtml((ad.selection_rationale && ad.selection_rationale.summary) || ad.workout.summary || "")}</p>
          ${debriefHtml}
          ${drivers.map(d => {
            const dp = Number(d.delta_pct || 0);
            const cls = dp >= 10 ? "pos-high" : (dp >= 0 ? "pos" : "");
            const w = Math.min(100, Math.max(8, Math.round(Math.abs(dp) * 3.5)));
            return `<div class="risk-driver-row"><span>${escHtml(d.label)}</span><span class="risk-driver-bar-wrap"><span class="risk-driver-bar-track"><span class="risk-driver-bar ${cls}" style="display:block;width:${w}%;"></span></span><strong class="mono">${dp >= 0 ? "+" : ""}${dp.toFixed(1)}</strong></span></div>`;
          }).join("")}
        </div>
        <div>
          <div class="sw-kicker" style="margin-bottom:6px;">Gates &amp; Triggers (${triggers.length})</div>
          ${triggers.length ? triggers.map(t => `<div style="padding:5px 0;border-bottom:1px solid var(--s-line-soft);font-size:12px;color:var(--s-ink-soft);">${escHtml(t)}</div>`).join("") : `<div class="kpi-sub">All readiness gates clear today.</div>`}
        </div>
      </div>
    `;
  }

  const rpeRow = document.getElementById("rpeButtonsRow");
  if (rpeRow && !rpeRow.children.length) {
    const cur = parseInt((document.getElementById("rpeActual") || {}).value || "5", 10);
    rpeRow.innerHTML = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(n =>
      `<button type="button" class="sw-rpe-btn${n === cur ? " active" : ""}" data-rpe-pick="${n}">${n}</button>`
    ).join("");
  }
  const tagRow = document.getElementById("stateTagButtonsRow");
  if (tagRow && !tagRow.children.length) {
    const tags = [["NORMAL", "Normal"], ["ILLNESS", "Ill"], ["INJURY", "Injury"], ["TRAVEL", "Travel"], ["NO_DATA", "No Data"]];
    const cur = (document.getElementById("tagValue") || {}).value || "NORMAL";
    tagRow.innerHTML = tags.map(([val, lbl]) =>
      `<button type="button" class="sw-tag-btn${val === cur ? " active" : ""}" data-tag-pick="${val}">${lbl}</button>`
    ).join("");
  }
}

export async function pushTodayToIntervals() {
  return withBusyButton(async () => {
    const planned = document.getElementById("plannedSelect").value;
    const modality = document.getElementById("modalitySelect").value;
    const tm = isTreadmillEnabled() ? "true" : "false";
    try {
      const json = await apiFetch(`/api/intervals/push-today?planned_type=${planned}&modality=${modality}&indoor_treadmill=${tm}`, { method: "POST" });
      showToast(`${json.action || "Pushed"} to Intervals.icu: ${json.workout.title}`);
    } catch (err) {
      showToast(`Push skipped: ${err.message}`, true);
    } finally {
      state.onRefreshSystemLogs();
    }
  });
}

export async function recordTodayRx() {
  return withBusyButton(async () => {
    const planned = document.getElementById("plannedSelect").value;
    const modality = document.getElementById("modalitySelect").value;
    const tm = isTreadmillEnabled() ? "true" : "false";
    try {
      const json = await apiFetch(`/api/prescriptions/record-today?planned_type=${planned}&modality=${modality}&indoor_treadmill=${tm}`, { method: "POST" });
      showToast(`Prescription locked: ${json.prescription.title}`);
      await state.onRefreshDashboard();
      state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to lock prescription: ${err.message}`, true);
    }
  });
}

export async function moveTodayToTomorrow() {
  return withBusyButton(async () => {
    const dateA = localIsoDate(0);
    const dateB = localIsoDate(1);
    if (!window.confirm(`Swap today (${dateA}) with tomorrow (${dateB}) for this week only?`)) return;
    try {
      await apiFetch("/api/schedule/swap-days", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ date_a: dateA, date_b: dateB }),
      });
      showToast(`Swapped ${dateA} ↔ ${dateB} (this week only).`);
      await state.onRefreshDashboard();
      if (state.lastCalendarData) state.onRefreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Swap failed: ${err.message}`, true);
    }
  });
}

export async function enableTreadmillQuick() {
  const tmToggle = document.getElementById("indoorTreadmillToggle");
  if (tmToggle) tmToggle.checked = true;
  updateOverridePill();
  showToast("Switched Today's prescription to Indoor Treadmill Mode.");
  await state.onRefreshDashboard();
  if (state.lastCalendarData) state.onRefreshCalendar();
}

export async function applyQualityTssModifier(scale, sourceDate, reason) {
  return withBusyButton(async () => {
    try {
      const json = await apiFetch("/api/quality-tss-modifier", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          scale: Number(scale),
          source_date: String(sourceDate || ""),
          reason: String(reason || "Rep-split overreach adjustment"),
        }),
      });
      const pct = json && json.modifier ? json.modifier.pct_reduction : Math.round((1 - Number(scale)) * 100);
      showToast(`Applied one-shot -${pct}% Target TSS adjustment for next quality session.`);
      await state.onRefreshDashboard();
      if (state.lastCalendarData) state.onRefreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to apply Quality TSS adjustment: ${err.message}`, true);
    }
  });
}

export async function clearQualityTssModifier() {
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/quality-tss-modifier", { method: "DELETE" });
      showToast("Cleared one-shot Quality Load Adjustment.");
      await state.onRefreshDashboard();
      if (state.lastCalendarData) state.onRefreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to clear Quality TSS adjustment: ${err.message}`, true);
    }
  });
}

export async function logRpeFeedback() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("rpeStatus");
    const day = document.getElementById("rpeDate").value;
    if (!day) {
      if (statusEl) statusEl.innerText = "Select a valid date first.";
      return showToast("Select a valid date for RPE check-in.", true);
    }
    const payload = {
      day,
      rpe: parseFloat(document.getElementById("rpeActual").value) || 6.0,
      expected_rpe: parseFloat(document.getElementById("rpeExpected").value) || 6.0,
      failed_workout: document.getElementById("rpeFailed").checked,
      injury_flag: document.getElementById("rpeInjury").checked,
      niggle_notes: document.getElementById("rpeNotes").value.trim(),
    };
    try {
      const json = await apiFetch("/api/log-rpe", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      if (statusEl) statusEl.innerText = `Saved RPE feedback for ${json.date}.`;
      showToast(`RPE check-in saved for ${json.date}.`);
      state.onRefreshDashboard();
      state.onRefreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Error saving RPE: ${err.message}`;
      showToast(`RPE error: ${err.message}`, true);
    }
  });
}

export async function saveStateTag() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("tagStatus");
    const day = document.getElementById("tagDate").value;
    if (!day) {
      if (statusEl) statusEl.innerText = "Select a valid date first.";
      return showToast("Select a valid date for state tag.", true);
    }
    const payload = {
      day,
      state_tag: document.getElementById("tagValue").value,
      notes: document.getElementById("tagNotes").value.trim(),
    };
    try {
      const json = await apiFetch("/api/state-tag", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      if (statusEl) statusEl.innerText = `Applied state tag ${json.state_tag} to ${json.day}.`;
      showToast(`State tag ${json.state_tag} applied to ${json.day}.`);
      state.onRefreshDashboard();
      state.onRefreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Error updating state tag: ${err.message}`;
      showToast(`State tag error: ${err.message}`, true);
    }
  });
}

export async function clearRtrGateEarly() {
  if (!window.confirm("End the Return-to-Run Gate early? Normal intensity and volume rules will resume today.")) return;
  return withBusyButton(async () => {
    try {
      const json = await apiFetch("/api/rtr-gate/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_date: localIsoDate(0), restore: false }),
      });
      showToast(`Return-to-Run Gate removed early (effective ${json.rtr_cleared_date}).`);
      await state.onRefreshDashboard();
      if (state.lastCalendarData) state.onRefreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to remove RTR Gate: ${err.message}`, true);
    }
  });
}

export async function restoreRtrGate() {
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/rtr-gate/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ restore: true }),
      });
      showToast("Return-to-Run Gate restored.");
      await state.onRefreshDashboard();
      if (state.lastCalendarData) state.onRefreshCalendar();
      if (state.lastSystemLogsLoaded) state.onRefreshSystemLogs();
    } catch (err) {
      showToast(`Failed to restore RTR Gate: ${err.message}`, true);
    }
  });
}
