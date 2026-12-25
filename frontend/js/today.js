import { state, localIsoDate, escHtml, showToast, withBusyButton, updateOverridePill, isTreadmillEnabled, heatBandMeta } from "./state.js";
import { apiFetch } from "./api.js";
import { infoTip } from "./glossary.js";

export function statusMeta(ad) {
  if (ad.status === "COMPLETED_TODAY") return { label: "DONE", pill: "go", cardCls: "status-go", badgeCls: "green" };
  if (ad.severity === 0) return { label: "GO", pill: "go", cardCls: "status-go", badgeCls: "green" };
  if (ad.severity === 1) return { label: "CAUTION", pill: "caution", cardCls: "status-caution", badgeCls: "amber" };
  return { label: "REST", pill: "rest", cardCls: "status-rest", badgeCls: "red" };
}

export function renderWorkoutStepBar(steps) {
  if (!Array.isArray(steps) || !steps.length) return "";
  const totalSec = steps.reduce((acc, s) => acc + Math.max(1, Number(s.duration_sec || 0)), 0);
  if (totalSec <= 0) return "";
  const zoneTotals = {};
  const w = 680, h = 136;
  const axisX = 32, plotW = w - axisX - 4, topY = 20, baseY = 112;
  const gap = steps.length > 8 ? 2 : 3;

  const yForZone = (z) => {
    if (z === "Z5") return 24;
    if (z === "Z4") return 34;
    if (z === "Z3") return 56;
    if (z === "Z2") return 74;
    return 92;
  };
  const colForZone = (z) => {
    if (z === "Z4" || z === "Z5") return "var(--seg-high)";
    if (z === "Z3") return "var(--seg-mid)";
    return "var(--seg-low)";
  };

  let defaultIdx = steps.findIndex(s => /^Z[3-5]$/i.test(String(s.zone || "")));
  if (defaultIdx < 0) defaultIdx = 0;

  const parsedSteps = steps.map((s) => {
    const durS = Math.max(1, Number(s.duration_sec || 0));
    const z = String(s.zone || "Z2").toUpperCase();
    const zKey = /^Z[1-5]$/.test(z) ? z : "Z2";
    zoneTotals[zKey] = (zoneTotals[zKey] || 0) + durS;
    const durLbl = durS >= 60 ? `${+(durS / 60).toFixed(1)}m` : `${durS}s`;
    const repBit = s.rep_index ? ` (${s.rep_index}/${s.rep_total})` : "";
    return {
      durS,
      zKey,
      durLbl,
      stage: `${s.label || "Segment"}${repBit}`,
      target: s.target || zKey,
    };
  });

  const guides = [
    { label: "Z4", y: 34 },
    { label: "Z2", y: 74 },
    { label: "Z1", y: 92 },
  ].map(g =>
    `<line x1="${axisX}" y1="${g.y}" x2="${w - 4}" y2="${g.y}" stroke="var(--border-soft)" stroke-width="1" stroke-dasharray="3 3" />`
    + `<text x="0" y="${g.y + 4}" font-size="11" font-family="var(--font-mono)" fill="var(--muted)">${g.label}</text>`
  ).join("");

  const shortStageLabel = (stage, widthPx) => {
    const clean = String(stage || "").replace(/\s*\(\d+\/\d+\)\s*$/, "").trim();
    const upper = clean.toUpperCase();
    if (widthPx >= upper.length * 7.5 + 10) return upper;
    const first = upper.split(/\s+/)[0] || "";
    const abbrevMap = [
      ["WARM", "WARM"],
      ["COOL", "COOL"],
      ["RECOV", "REC"],
      ["ACTIV", "STRIDE"],
      ["STRID", "STRIDE"],
      ["THRESH", "LT2"],
      ["TEMPO", "TEMPO"],
      ["VO2", "VO2"],
      ["INTERV", "INT"],
      ["LONG", "LONG"],
      ["EASY", "EASY"],
      ["HILL", "HILL"],
      ["PROG", "PROG"],
      ["REST", "REST"],
    ];
    for (const [prefix, short] of abbrevMap) {
      if (upper.startsWith(prefix)) {
        return widthPx >= short.length * 7 + 8 ? short : "";
      }
    }
    return (first && widthPx >= first.length * 7 + 8) ? first : "";
  };

  let cx = axisX;
  const bars = parsedSteps.map((ps, idx) => {
    const rawW = (ps.durS / totalSec) * plotW;
    const bw = Math.max(10, rawW - gap);
    const x = cx;
    cx += rawW;
    const y = yForZone(ps.zKey);
    const bh = baseY - y;
    const fill = colForZone(ps.zKey);
    const isAct = idx === defaultIdx;
    const shortLbl = bw > 34 ? shortStageLabel(ps.stage, bw) : "";
    const tip = `${ps.stage}: ${ps.durLbl} @ ${ps.target}`;
    return `<g class="seg-hit${isAct ? " is-active" : ""}" data-step-idx="${idx}" data-stage="${escHtml(ps.stage)}" data-dur="${escHtml(ps.durLbl)}" data-target="${escHtml(ps.target)}" data-zone="${escHtml(ps.zKey)}" role="button" tabindex="0" aria-label="${escHtml(tip)}">
      <rect x="${x.toFixed(1)}" y="${topY}" width="${bw.toFixed(1)}" height="${baseY - topY}" fill="transparent" />
      <rect class="seg-fill" x="${x.toFixed(1)}" y="${y}" width="${bw.toFixed(1)}" height="${bh}" fill="${fill}" fill-opacity="${isAct ? "0.38" : "0.16"}" />
      <line class="seg-cap" x1="${x.toFixed(1)}" y1="${y}" x2="${(x + bw).toFixed(1)}" y2="${y}" stroke="${fill}" stroke-width="${isAct ? "3" : "2"}" />
      <line class="seg-active-mark" x1="${x.toFixed(1)}" y1="${topY - 6}" x2="${(x + bw).toFixed(1)}" y2="${topY - 6}" stroke="var(--accent)" stroke-width="3" style="opacity:${isAct ? "1" : "0"};" />
      ${shortLbl ? `<text x="${(x + bw / 2).toFixed(1)}" y="${h - 6}" text-anchor="middle" font-size="11" font-family="var(--font-mono)" fill="${isAct ? "var(--text)" : "var(--muted)"}">${escHtml(shortLbl)}</text>` : ""}
    </g>`;
  }).join("");

  const act = parsedSteps[defaultIdx];
  const legendOrder = ["Z1", "Z2", "Z3", "Z4", "Z5"].filter(z => zoneTotals[z] > 0);
  const legendHtml = legendOrder.map(z => {
    const m = Math.round(zoneTotals[z] / 60);
    const lbl = m >= 1 ? `${m}m` : `${zoneTotals[z]}s`;
    return `<span class="step-legend-item"><span class="step-dot ${z.toLowerCase()}"></span>${z} ${lbl}</span>`;
  }).join("");

  return `
    <div class="step-bar-wrap" aria-label="Workout intensity step profile">
      <div class="step-bar-header">
        <strong>Run Segment Profile</strong>
        <span class="mono">${Math.round(totalSec / 60)}m total &bull; ${steps.length} segment${steps.length === 1 ? "" : "s"} &bull; Click any block</span>
      </div>
      <svg class="sw-seg-svg" viewBox="0 0 ${w} ${h}" aria-label="Interactive run segment intensity graph">
        ${guides}
        <line x1="${axisX}" y1="${baseY}" x2="${w - 4}" y2="${baseY}" stroke="var(--border-strong)" stroke-width="1" />
        ${bars}
      </svg>
      <div class="sw-seg-readout">
        <span><strong data-seg-out="stage">${escHtml(act.stage.toUpperCase())}</strong> &middot; <span data-seg-out="dur">${escHtml(act.durLbl)}</span> &middot; <span class="seg-pace" data-seg-out="target">${escHtml(act.target)}</span> &middot; <span data-seg-out="zone">${escHtml(act.zKey)}</span></span>
        <span style="color:var(--muted);">Segment readout</span>
      </div>
      <div class="step-legend">${legendHtml}</div>
    </div>
  `;
}

export function renderRaceWeekCountdown(rw) {
  const el = document.getElementById("raceWeekCountdownCard");
  if (!el) return;
  if (!rw || !rw.active) {
    el.style.display = "none";
    return;
  }
  el.style.display = "block";
  const ms = Array.isArray(rw.milestones) ? rw.milestones : [];
  const dOut = Number(rw.days_to_race ?? 0);
  const bibNum = dOut === 0 ? "GO!" : `T-${String(dOut).padStart(2, "0")}`;
  const bibSub = dOut === 0 ? "RACE DAY" : (dOut === 1 ? "DAY OUT" : "DAYS OUT");
  el.innerHTML = `
    <div class="countdown-card race-bib-card">
      <div class="race-bib-stub">
        <span class="race-bib-kicker">A-RACE BIB</span>
        <div class="race-bib-num">${escHtml(bibNum)}</div>
        <span class="race-bib-sub">${escHtml(bibSub)}</span>
        <div class="race-bib-dist mono">${rw.distance_km} KM</div>
      </div>
      <div class="race-bib-main">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <div>
            <span class="badge purple">RACE-WEEK COUNTDOWN</span>
            <strong class="race-bib-title">${escHtml(rw.race_name)} <span class="kpi-sub mono">(${escHtml(rw.race_date)})</span></strong>
          </div>
          <span class="badge green mono">Carb-Load (${rw.carb_load_days}d): ${escHtml(rw.carb_load_g_per_day)} g/day</span>
        </div>
        <div class="kpi-sub" style="margin-top:6px;color:var(--cream);">${escHtml(rw.today_headline)}</div>
        <div class="milestone-list">
          ${ms.map(m => `
            <div class="milestone-item ${m.is_today ? "active" : (m.done ? "done" : "")}">
              <strong>${m.done ? "✓ " : ""}${escHtml(m.label)}</strong>
              <div class="kpi-sub" style="margin-top:3px;">${escHtml(m.detail)}</div>
            </div>
          `).join("")}
        </div>
      </div>
    </div>
  `;
}

export function renderWeeklyReview(rev) {
  const el = document.getElementById("weeklyReviewCard");
  if (!el) return;
  if (!rev) {
    el.style.display = "none";
    return;
  }
  const tid = rev.tid || {};
  const deltaStr = rev.km_delta != null ? ` (${rev.km_delta >= 0 ? "+" : ""}${rev.km_delta} km vs prior wk)` : "";
  const ctlSign = Number(rev.ctl_delta || 0) >= 0 ? "+" : "";
  const compDisp = rev.avg_compliance_pct != null ? `${rev.avg_compliance_pct}%` : "—";
  el.style.display = "block";
  el.innerHTML = `
    <details class="quick-drawer" style="margin-bottom:14px;">
      <summary>
        <span>Last Week in Review (${escHtml(rev.week_start)} &ndash; ${escHtml(rev.week_end)}) <span class="badge blue mono">${rev.actual_km} km &bull; ${rev.run_days} runs</span> <span class="badge ${Number(rev.ctl_delta) >= 0 ? "green" : "amber"} mono">CTL ${ctlSign}${rev.ctl_delta}</span></span>
      </summary>
      <div class="quick-drawer-body">
        <div class="weekly-review-grid">
          <div class="fuel-stat"><div class="fuel-stat-lbl">Run Volume</div><div class="fuel-stat-val mono">${rev.actual_km} km</div><div class="kpi-sub">${rev.run_days} run days${escHtml(deltaStr)}</div></div>
          <div class="fuel-stat"><div class="fuel-stat-lbl">80/20 Intensity Split</div><div class="fuel-stat-val mono">${Math.round(tid.low_pct ?? 100)}/${Math.round(tid.mod_pct ?? 0)}/${Math.round(tid.high_pct ?? 0)}%</div><div class="kpi-sub">Easy / Mod / Hard</div></div>
          <div class="fuel-stat"><div class="fuel-stat-lbl">Vert / Compliance</div><div class="fuel-stat-val mono">+${rev.actual_vert_m}m &bull; ${compDisp}</div><div class="kpi-sub">-${rev.actual_loss_m}m descent &bull; ${rev.actual_tss} TSS</div></div>
          <div class="fuel-stat"><div class="fuel-stat-lbl">Fitness (CTL) ${infoTip("ctl")}</div><div class="fuel-stat-val mono">${rev.ctl_start} &rarr; ${rev.ctl_end}</div><div class="kpi-sub">Delta: ${ctlSign}${rev.ctl_delta} CTL</div></div>
        </div>
        <div class="kpi-sub" style="margin-top:6px;"><strong>Highlight:</strong> ${escHtml(rev.highlight)} &bull; <strong>Coach Takeaway:</strong> ${escHtml(rev.takeaway)}</div>
      </div>
    </details>
  `;
}

export function renderOnboardingBanner(systemInfo, races, dayConstraints) {
  const el = document.getElementById("onboardingBanner");
  if (!el) return;
  const actCnt = Number((systemInfo && systemInfo.total_activities_count) ?? 1);
  const isColdOrSeed = actCnt === 0 || !!(systemInfo && systemInfo.has_only_seed_data);
  if (!isColdOrSeed) {
    el.style.display = "none";
    return;
  }
  const step1Done = !!(systemInfo && systemInfo.intervals_api_key_set && actCnt > 0 && !systemInfo.has_only_seed_data);
  const step2Done = Array.isArray(races) && races.length > 0 && !systemInfo.has_only_seed_data;
  const step3Done = Object.values(dayConstraints || {}).some(d => d && d.role === "PIN_LONG_RUN");
  const titleTxt = actCnt === 0 ? "Welcome to AdaptRun — Quick 3-Step Setup" : "Demo Seed Data Active — Ready to Connect Your Training";
  el.style.display = "block";
  el.innerHTML = `
    <div class="onboarding-card">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong>${titleTxt}</strong>
        <span class="badge blue">Getting Started</span>
      </div>
      <div class="onboarding-steps">
        <div class="onboarding-step ${step1Done ? "done" : ""}">
          <strong>1. Connect History</strong>
          <div class="kpi-sub" style="margin:4px 0 8px;">Link Intervals.icu or import Activities/Wellness CSVs.</div>
          <button type="button" class="secondary sm" onclick="switchTab('system')">Open Sync &amp; Data</button>
        </div>
        <div class="onboarding-step ${step2Done ? "done" : ""}">
          <strong>2. Add Goal Race</strong>
          <div class="kpi-sub" style="margin:4px 0 8px;">Add an A-Race to unlock macrocycle taper &amp; pacing plans.</div>
          <button type="button" class="secondary sm" onclick="switchTab('plan')">Open Plan &amp; Races</button>
        </div>
        <div class="onboarding-step ${step3Done ? "done" : ""}">
          <strong>3. Pin Your Long Run</strong>
          <div class="kpi-sub" style="margin:4px 0 8px;">Pin your weekend Long Run &amp; weekday duration caps.</div>
          <button type="button" class="secondary sm" onclick="switchTab('plan')">Configure Week</button>
        </div>
      </div>
    </div>
  `;
}

export function renderRepDebriefBox(d, sourceDate = "", activeQualityMod = null, { compact = false } = {}) {
  if (!d || !Array.isArray(d.reps) || !d.reps.length) return "";
  const v = String(d.verdict || "EVEN_EXECUTION").toUpperCase();
  const badgeCls = v === "SEVERE_OVERREACH"
    ? "red"
    : ((v === "MODERATE_OVERREACH" || v === "MILD_OVERREACH" || v === "UNDER_PACED") ? "amber" : "green");
  const fadeVal = Number(d.fade_pct ?? 0);
  const fadeSign = fadeVal > 0 ? `+${fadeVal}` : `${fadeVal}`;
  const chipsHtml = d.reps.map(r => {
    const hrPart = r.avg_hr != null ? ` • ${r.avg_hr}bpm` : "";
    return `<span class="rep-chip mono">#${r.rep} ${escHtml(r.dur_fmt)} &bull; ${escHtml(r.pace_fmt)}${hrPart}</span>`;
  }).join("");

  let actionHtml = "";
  if (!compact) {
    const modMatches = activeQualityMod && (!sourceDate || activeQualityMod.source_date === sourceDate);
    if (modMatches) {
      actionHtml = `
        <div class="rep-debrief-actions">
          <span class="badge amber">Next Quality TSS Adjusted (-${activeQualityMod.pct_reduction}% TSS)</span>
          <button type="button" class="secondary sm" onclick="clearQualityTssModifier()">Undo Adjustment</button>
        </div>
      `;
    } else if (d.suggested_action === "ADJUST_QUALITY_TSS" && d.suggested_tss_scale) {
      const reasonArg = `${d.label || v} (${fadeSign}% fade)`;
      actionHtml = `
        <div class="rep-debrief-actions">
          <button type="button" class="secondary sm" onclick="applyQualityTssModifier(${d.suggested_tss_scale}, '${escHtml(sourceDate)}', '${escHtml(reasonArg)}')">Adjust Next Quality TSS (-${d.suggested_pct_reduction}%)</button>
        </div>
      `;
    } else if (d.suggested_action === "REVIEW_CALIBRATION") {
      actionHtml = `
        <div class="rep-debrief-actions">
          <button type="button" class="secondary sm" onclick="switchTab('lab')">Review Pace/HR Calibration</button>
        </div>
      `;
    }
  }

  return `
    <div class="rep-debrief-box">
      <div class="rep-debrief-head">
        <strong>Rep-Split Debrief <span class="kpi-sub mono">(${d.rep_count} reps &bull; ${escHtml(d.metric_basis || "GAP")})</span></strong>
        <span class="badge ${badgeCls}">${escHtml(d.label || v)} (${fadeSign}%)</span>
      </div>
      <div class="rep-chip-row">${chipsHtml}</div>
      ${d.coaching_note ? `<div class="kpi-sub" style="margin-top:4px;">${escHtml(d.coaching_note)}</div>` : ""}
      ${actionHtml}
    </div>
  `;
}

export function renderLastExecutionStrip(execInfo, activeQualityMod = null) {
  const el = document.getElementById("lastExecutionStrip");
  if (!el) return;
  if (!execInfo || !execInfo.headline) {
    el.style.display = "none";
    return;
  }
  const sc = execInfo.compliance_score;
  const cls = sc != null ? (sc >= 80 ? "good" : "warn") : "";
  const dayLbl = execInfo.days_ago === 0 ? "Today's Execution" : (execInfo.days_ago === 1 ? "Yesterday's Execution" : `Recent Execution (${execInfo.date})`);
  const paceBit = execInfo.actual_pace_fmt ? ` &bull; Pace <span class="mono">${escHtml(execInfo.actual_pace_fmt)}</span>` : "";
  const badgeHtml = sc != null
    ? `<span class="badge ${sc >= 80 ? "green" : "amber"}">${sc}% ${escHtml(execInfo.compliance_status || "")}</span>`
    : `<span class="badge blue">${execInfo.actual_tss ?? 0} rTSS ${infoTip("rtss")}</span>`;
  const debriefHtml = execInfo.rep_debrief
    ? renderRepDebriefBox(execInfo.rep_debrief, execInfo.date || "", activeQualityMod)
    : "";
  el.style.display = "block";
  el.innerHTML = `
    <div class="exec-strip ${cls}">
      <div>
        <strong>${escHtml(dayLbl)}:</strong> ${escHtml(execInfo.headline)}${paceBit}
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        ${badgeHtml}
        ${!execInfo.rpe_logged ? `<button type="button" class="secondary sm" onclick="openRpeForDate('${escHtml(execInfo.date)}')">Log RPE</button>` : `<span class="badge green">RPE Logged</span>`}
      </div>
    </div>
    ${debriefHtml}
  `;
  // Auto-expand Post-Run RPE drawer when today's run is logged without RPE
  const rpeDrawer = document.getElementById("rpeDrawer");
  if (rpeDrawer && execInfo.days_ago === 0 && !execInfo.rpe_logged) {
    rpeDrawer.open = true;
  }
}

export function openRpeForDate(dateIso) {
  const dEl = document.getElementById("rpeDate");
  if (dEl && dateIso) dEl.value = dateIso;
  const drawer = document.getElementById("rpeDrawer");
  if (drawer) {
    drawer.open = true;
    drawer.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

export function renderHeroToday(ad, schedulerInfo = null, systemInfo = null, shoeMileage = null, recommendedShoe = null, weatherInfo = null, heatAcclimation = null, activeQualityMod = null) {
  const sm = statusMeta(ad);
  const cardEl = document.getElementById("heroTodayCard");
  const bodyEl = document.getElementById("heroTodayBody") || cardEl;
  if (cardEl) cardEl.className = `hero-card ${sm.cardCls}`;
  updateOverridePill();

  const scaling = ad.workout.scaling || {};
  const durMin = ad.workout.duration_min ?? 0;
  const kmPart = ad.distance_km ? `${ad.distance_km} km &bull; ` : "";
  const phaseLbl = scaling.macrocycle_phase || scaling.phase_bucket || "Active";
  const keyMetricText = `${kmPart}${durMin}m &bull; ${escHtml(phaseLbl)}`;

  const rtrClearBtn = (ad.rtr_gate && ad.rtr_gate.active)
    ? `<button type="button" class="secondary sm" onclick="clearRtrGateEarly()">End RTR Gate Early</button>`
    : "";
  const rtrRestoreBtn = (systemInfo && systemInfo.rtr_cleared_date === localIsoDate(0))
    ? `<button type="button" class="secondary sm" onclick="restoreRtrGate()">Restore RTR Gate</button>`
    : "";

  const isDoneToday = ad.status === "COMPLETED_TODAY";
  const ir = ad.injury_risk || {};
  const riskPct = Number(ir.risk_pct ?? 0);
  const bandRaw = String(ir.band || "LOW").toUpperCase();
  const bandLabel = bandRaw === "HIGH" ? "High" : (bandRaw === "ELEVATED" ? "Elevated" : "Low");
  const tolLabel = ir.risk_tolerance_label || "Normal";
  const cautionPct = Number(ir.caution_threshold_pct ?? 30);
  const restPct = Number(ir.rest_threshold_pct ?? 55);

  const metaItems = [];
  if (isDoneToday) {
    metaItems.push(`<span class="hero-meta-item"><strong>${escHtml(ad.modality)}</strong> &bull; Completed</span>`);
  } else {
    metaItems.push(`<span class="hero-meta-item"><strong>${escHtml(ad.modality)}</strong> &bull; ${Math.round(riskPct)}% Risk (${bandLabel})${infoTip("injury_risk")} &bull; Tolerance: ${escHtml(tolLabel)}</span>`);
  }
  if (ad.indoor_treadmill || scaling.indoor_treadmill) {
    metaItems.push(`<span class="hero-meta-item"><strong>Indoor / Treadmill</strong> (Heat Adj Skipped)</span>`);
  }
  if (scaling.current_ctl != null) {
    metaItems.push(`<span class="hero-meta-item">CTL${infoTip("ctl")} <strong>${scaling.current_ctl}</strong> &bull; Target ${scaling.target_race_distance_km ?? "-"}km</span>`);
  }
  if (ad.tid_7d) {
    metaItems.push(`<span class="hero-meta-item">7d TID <strong>${Math.round(ad.tid_7d.low_pct)}% Easy / ${Math.round(ad.tid_7d.high_pct)}% Hard</strong></span>`);
  }
  if (ad.weather_adjustment) {
    const wa = ad.weather_adjustment;
    const heatNote = wa.force_hr_fallback ? "HR Fallback" : (wa.pace_penalty_pct > 0 ? `Heat +${wa.pace_penalty_pct}%` : "Cool");
    const dampBit = wa.acclimation_dampening_pct > 0 ? `, -${Math.round(wa.acclimation_dampening_pct)}% HA dampened` : "";
    const wbgtBit = wa.wbgt_c != null ? ` &bull; WBGT${infoTip("wbgt")} ${wa.wbgt_c}&deg;C` : "";
    metaItems.push(`<span class="hero-meta-item">Weather <strong>${wa.temp_c}&deg;C / Dew ${wa.dew_point_c}&deg;C</strong>${wbgtBit} (${heatNote}${dampBit})</span>`);
  }
  const condAdv = ad.condition_advisory || (weatherInfo && weatherInfo.condition_advisory) || null;
  if (condAdv && condAdv.is_strong_wind) {
    const gustPart = condAdv.wind_gust_kph >= 40 ? ` (gusts ${Math.round(condAdv.wind_gust_kph)})` : "";
    metaItems.push(`<span class="hero-meta-item">Wind <strong>${Math.round(condAdv.wind_kph)} km/h</strong>${gustPart}</span>`);
  } else if (condAdv && condAdv.is_rainy && !condAdv.suggest_treadmill) {
    metaItems.push(`<span class="hero-meta-item">Rain <strong>${condAdv.precip_mm}mm / ${Math.round(condAdv.precip_prob)}%</strong></span>`);
  }
  if (heatAcclimation && (heatAcclimation.acclimation_pct > 0 || (ad.weather_adjustment && ad.weather_adjustment.pace_penalty_pct > 0))) {
    metaItems.push(`<span class="hero-meta-item" title="${escHtml(heatAcclimation.summary || "")}">Heat Acclimation <strong>${Math.round(heatAcclimation.acclimation_pct)}%</strong> (${escHtml(heatAcclimation.status || "")})</span>`);
  }
  if (activeQualityMod) {
    metaItems.push(`<span class="hero-meta-item">Quality Load <strong>-${activeQualityMod.pct_reduction}% TSS</strong> <button type="button" class="secondary sm" style="padding:1px 6px;margin-left:4px;font-size:0.68rem;" onclick="clearQualityTssModifier()">Undo</button></span>`);
  }
  if (recommendedShoe && recommendedShoe.name) {
    metaItems.push(`<span class="hero-meta-item" title="${escHtml(recommendedShoe.reason || "")}">Shoe <strong>${escHtml(recommendedShoe.name)}</strong> (${recommendedShoe.total_km} km)</span>`);
  }
  if (ad.heavy_strength_yesterday) {
    metaItems.push(`<span class="hero-meta-item"><strong>Heavy Strength Yesterday</strong></span>`);
  }
  if (ad.rtr_gate && ad.rtr_gate.active) {
    metaItems.push(`<span class="hero-meta-item"><strong>RTR Gate</strong> Day ${ad.rtr_gate.day}/${ad.rtr_gate.total_days} (${Math.round(ad.rtr_gate.volume_cap_pct * 100)}% Vol)</span>`);
  }
  if (ad.post_race_gate && ad.post_race_gate.active) {
    metaItems.push(`<span class="hero-meta-item"><strong>Post-Race Gate</strong> Day ${ad.post_race_gate.day}/${ad.post_race_gate.total_days} (${Math.round(ad.post_race_gate.volume_cap_pct * 100)}% Vol)</span>`);
  }
  if (schedulerInfo && schedulerInfo.biometrics_pending) {
    metaItems.push(`<span class="hero-meta-item"><strong>Biometrics Pending</strong> (retrying every 30m until 09:00)</span>`);
  }
  if (systemInfo && systemInfo.enable_shoe_alerts && Array.isArray(shoeMileage)) {
    const dueShoes = shoeMileage.filter(s => s && s.needs_replacement);
    if (dueShoes.length) {
      const topShoe = dueShoes[0];
      const extra = dueShoes.length > 1 ? ` (+${dueShoes.length - 1})` : "";
      metaItems.push(`<span class="hero-meta-item"><strong>Midsole Check</strong> ${escHtml(topShoe.name)}: ${topShoe.total_km}/${topShoe.alert_km} km${extra}</span>`);
    }
  }

  if (isDoneToday && ad.compliance && ad.compliance.score != null) {
    metaItems.unshift(`<span class="hero-meta-item">Compliance <strong>${ad.compliance.score}%</strong> (${escHtml(ad.compliance.status || "")})</span>`);
  }
  const lockedRxHtml = (isDoneToday && ad.locked_prescription)
    ? `<details style="margin-top:6px;"><summary style="cursor:pointer;font-size:0.8rem;color:var(--accent);font-weight:600;">View Morning Prescription (${escHtml(ad.locked_prescription.title)})</summary><div class="kpi-sub" style="margin-top:6px;">Type: <strong>${escHtml(ad.locked_prescription.workout_type)}</strong> &bull; Target: ${Math.round(ad.locked_prescription.target_duration_min || 0)}m &bull; Primary Zone: ${escHtml(ad.locked_prescription.target_zone || "-")}</div></details>`
    : "";
  const actionsHtml = isDoneToday
    ? `${rtrClearBtn}${rtrRestoreBtn}`
    : `
        <button type="button" class="hero-cta" onclick="pushTodayToIntervals()">Push to Intervals.icu</button>
        <div class="hero-util-group">
          <button type="button" class="secondary sm" onclick="recordTodayRx()">Lock Rx</button>
          <button type="button" class="secondary sm" onclick="moveTodayToTomorrow()" title="Swap today's schedule role & cap with tomorrow (this week only)">Move</button>
          <button type="button" class="secondary sm" onclick="copySyntax('heroIcuSyntaxBox')">Copy</button>
        </div>
        ${rtrClearBtn}
        ${rtrRestoreBtn}
      `;
  const stepBarHtml = (!isDoneToday && ad.adapted_type !== "REST")
    ? renderWorkoutStepBar(ad.workout.steps)
    : "";

  const hw = weatherInfo && (weatherInfo.heat_window || weatherInfo.morning_window)
    ? (weatherInfo.heat_window || weatherInfo.morning_window)
    : null;
  const ringSub = isDoneToday ? "LOGGED" : (ir.hard_override ? "SAFETY" : `${Math.round(riskPct)}% RISK`);
  const verdictHeadHtml = `
    <div class="hero-verdict-head">
      <div>
        <div class="hero-kicker">Readiness Index</div>
        <div class="hero-verdict-num">${isDoneToday ? "OK" : (ir.hard_override ? "!" : Math.round(Math.max(0, 100 - riskPct)))}</div>
      </div>
      <div style="text-align:right;">
        <div class="hero-verdict-lbl">${sm.label}</div>
        <div class="mono" style="font-size:11px;color:var(--muted);">${escHtml(ringSub)}</div>
      </div>
    </div>
  `;
  let heatAsideHtml = `
    <aside class="hero-heat-aside" aria-label="Readiness Index">
      <div>${verdictHeadHtml}</div>
    </aside>
  `;
  if (!isDoneToday && hw && Array.isArray(hw.slots) && hw.slots.length) {
    const slots = hw.slots;
    const prefHr = hw.preferred_hour;
    const amHr = hw.best_morning ? hw.best_morning.hour : null;
    const pmHr = hw.best_evening ? hw.best_evening.hour : null;
    const keySlots = slots.filter((s, idx) => (s.hour % 2 === 1) || s.hour === prefHr || s.hour === amHr || s.hour === pmHr || idx === 0 || idx === slots.length - 1);
    const maxSum = Math.max(48, ...keySlots.map(s => Number(s.heat_sum_c || 0)));
    const minSum = Math.min(18, ...keySlots.map(s => Number(s.heat_sum_c || 18)));
    const span = Math.max(12, maxSum - minSum);
    const bestPmBadge = hw.best_evening
      ? `<span class="heat-aside-pill pm" title="Best afternoon/evening slot (15:00–21:00)">PM ${escHtml(hw.best_evening.hour_fmt)} (${hw.best_evening.temp_c}&deg;)</span>`
      : "";
    const bestAmBadge = hw.best_morning
      ? `<span class="heat-aside-pill am" title="Best morning slot (05:00–10:00)">AM ${escHtml(hw.best_morning.hour_fmt)} (${hw.best_morning.temp_c}&deg;)</span>`
      : "";
    const barsHtml = keySlots.map((s, idx) => {
      const hb = heatBandMeta(s.level);
      const lvl = hb.lvl;
      const lvlCls = hb.barCls;
      const sumVal = Number(s.heat_sum_c || 0);
      const pct = Math.max(16, Math.min(100, Math.round(((sumVal - minSum) / span) * 100)));
      const isPref = s.hour === prefHr;
      const isPm = s.hour === pmHr;
      const isAm = s.hour === amHr;
      const tag = isPref ? "YOU" : (isPm ? "PM" : (isAm ? "AM" : ""));
      const wTag = s.is_heavy_rain_or_storm ? "Storm" : (s.is_rainy ? "Rain" : (s.is_strong_wind ? "Wind" : ""));
      const wCls = s.is_heavy_rain_or_storm ? "storm" : (s.is_rainy ? "rain" : (s.is_strong_wind ? "wind" : ""));
      const extraCond = [
        s.is_rainy ? `Rain ${s.precip_mm}mm (${Math.round(s.precip_prob || 0)}%)` : "",
        s.is_strong_wind ? `Wind ${Math.round(s.wind_kph || 0)} km/h` : "",
      ].filter(Boolean).join(" • ");
      const wbgtTip = s.wbgt_c != null ? ` • WBGT ${s.wbgt_c}°C` : "";
      const tip = `${s.hour_fmt} • ${s.temp_c}°C / Dew ${s.dew_point_c}°C (Sum ${s.heat_sum_c}°C${wbgtTip}) • ${lvl}${s.pace_penalty_pct > 0 ? ` • +${s.pace_penalty_pct}% pace` : " • 0% penalty"}${extraCond ? ` • ${extraCond}` : ""}`;
      return `
        <div class="heat-bar-row${isPref ? " is-pref" : ""}" title="${escHtml(tip)}">
          <span class="heat-bar-hr mono">${String(s.hour).padStart(2, "0")}h</span>
          <div class="heat-bar-track">
            <div class="heat-bar-fill ${lvlCls}" style="width:${pct}%;--bar-i:${idx};"></div>
          </div>
          <span class="heat-bar-val mono">${Math.round(Number(s.temp_c))}&deg;</span>
          <span class="heat-bar-cond${wTag ? ` active ${wCls}` : ""}">${wTag}</span>
          <span class="heat-bar-mark${tag ? " active" : ""}">${tag}</span>
        </div>
      `;
    }).join("");
    heatAsideHtml = `
      <aside class="hero-heat-aside" aria-label="Full-day hourly weather and heat curve">
        <div>
          ${verdictHeadHtml}
          <div class="heat-aside-head" style="margin-top:14px;">
            <span class="heat-aside-title">Weather &amp; Heat Curve</span>
            <span class="kpi-sub mono" style="font-size:11px;">${escHtml(hw.scan_range || "05:00–21:00")}</span>
          </div>
          <div class="heat-aside-pills" style="margin:6px 0 8px;">${bestPmBadge}${bestAmBadge}</div>
          <div class="heat-bar-chart">${barsHtml}</div>
        </div>
        ${hw.advice ? `<div class="heat-aside-foot" title="${escHtml(hw.advice)}">${escHtml(hw.advice)}</div>` : ""}
      </aside>
    `;
  }

  const xt = ad.cross_train_substitute;
  const xtrainDrawerHtml = (!isDoneToday && xt && xt.recommended)
    ? `<details class="hero-drawer">
         <summary class="hero-drawer-pill xtrain">Low-Impact Substitute &bull; ${xt.duration_min}m (~${xt.estimated_tss} TSS)</summary>
         <div class="xtrain-box">
           <strong>Optional Zero-Impact Aerobic Substitute (${xt.duration_min}m &bull; ~${xt.estimated_tss} TSS &bull; 0 Leg Impact):</strong>
           <div class="kpi-sub" style="margin:3px 0 5px;">${escHtml(xt.reason)}</div>
           <div><strong>Target:</strong> <span class="mono">${escHtml(xt.target_hr_bpm)}</span> &bull; <strong>Modalities:</strong> ${escHtml((xt.options || []).join(" / "))}</div>
         </div>
       </details>`
    : "";

  const riskDrivers = Array.isArray(ir.drivers) ? ir.drivers : [];
  const driverRowsHtml = riskDrivers.length
    ? `<div class="risk-driver-list">${riskDrivers.map(d => {
        const dp = Number(d.delta_pct || 0);
        const cls = dp >= 0 ? (dp >= 10 ? "pos-high" : "pos") : "neg";
        const barW = Math.min(100, Math.max(6, Math.round(Math.abs(dp) * 3.5)));
        return `<div class="risk-driver-row">
          <div class="risk-driver-meta"><strong>${escHtml(d.label)}</strong> <span class="kpi-sub">${escHtml(d.detail || "")}</span></div>
          <div class="risk-driver-bar-wrap">
            <div class="risk-driver-bar-track"><div class="risk-driver-bar ${cls}" style="width:${barW}%;"></div></div>
            <span class="mono risk-driver-val ${cls}">${dp >= 0 ? "+" : ""}${dp.toFixed(1)}%</span>
          </div>
        </div>`;
      }).join("")}</div>`
    : `<div class="kpi-sub" style="margin-top:4px;">No elevated load or biometric drivers active today.</div>`;
  const lb = ir.load_budget || null;
  const remLogit = lb && lb.remaining_load_logit_budget != null ? Number(lb.remaining_load_logit_budget) : null;
  const riskBudgetStripHtml = remLogit != null ? `
    <div class="risk-budget-strip">
      <div class="risk-budget-row">
        <span><strong>Risk Headroom</strong>${infoTip("risk_budget")}: <strong class="mono">${remLogit >= 0 ? "+" : ""}${remLogit.toFixed(2)} logit</strong>${remLogit <= 0.15 ? ' <span class="badge amber">Budget Tight</span>' : ""}</span>
      </div>
    </div>
  ` : "";
  const riskBreakdownHtml = !isDoneToday ? `
    <div class="risk-breakdown-box">
      <div class="risk-breakdown-head">
        <span><strong>Injury Risk:</strong> ${riskPct.toFixed(1)}% (${escHtml(bandRaw)}) ${infoTip("injury_risk")}</span>
        <span class="kpi-sub mono">Budget: &le;${Math.round(cautionPct)}% Caution / &le;${Math.round(restPct)}% Rest (${escHtml(tolLabel)})</span>
      </div>
      ${riskBudgetStripHtml}
      ${ir.hard_override_reason ? `<div style="margin-top:6px;"><span class="badge red">Hard Safety Override</span> <span class="kpi-sub">${escHtml(ir.hard_override_reason)}</span></div>` : ""}
      ${ir.limited_biometrics ? `<div class="kpi-sub" style="margin-top:4px;">Limited biometrics &mdash; using load &amp; cohort priors.</div>` : ""}
      <div class="kpi-label" style="margin:8px 0 4px;">Top Risk Drivers</div>
      ${driverRowsHtml}
    </div>
  ` : "";

  const sc = (ad.workout && ad.workout.scaling) || {};
  const pmInfo = sc.progression_memory;
  const dpInfo = sc.d_prime_sizing;
  const bpInfo = ad.selection_rationale && ad.selection_rationale.bottleneck_profile;
  const bpActive = bpInfo && (bpInfo.bottleneck === "ENDURANCE_LIMITED" || bpInfo.bottleneck === "SPEED_LIMITED");
  const hasProgMeta = !isDoneToday && ((pmInfo && pmInfo.applied) || (dpInfo && dpInfo.applied) || bpActive);
  const progressionMetaHtml = hasProgMeta ? `
    <div class="progression-meta-box">
      <div class="progression-meta-head">
        <span><strong>Progression &amp; Sizing</strong> ${infoTip("progression_memory")}</span>
        ${bpActive ? `<span class="badge blue">${escHtml(bpInfo.label || bpInfo.bottleneck)} ${infoTip("bottleneck_profile")}</span>` : ""}
      </div>
      ${pmInfo && pmInfo.applied ? `<div class="kpi-sub" style="margin-top:4px;"><strong>${escHtml(pmInfo.status)}</strong> (${pmInfo.effective_scale >= 1 ? "+" : ""}${Math.round((Number(pmInfo.effective_scale) - 1) * 100)}% vs baseline)</div>` : ""}
      ${dpInfo && dpInfo.applied ? `<div class="kpi-sub" style="margin-top:3px;"><strong>D' Sizing ${infoTip("d_prime_sizing")}:</strong> ${escHtml(dpInfo.rationale || dpInfo.profile_label)}</div>` : ""}
    </div>
  ` : "";

  const triggerCount = Array.isArray(ad.triggers) ? ad.triggers.length : 0;
  const whyGatesLabel = isDoneToday
    ? `Session Status &amp; Adaptation (${triggerCount})`
    : `Why This Workout &amp; Gates (${triggerCount})`;
  const whyGatesDrawerHtml = `
    <details class="hero-drawer">
      <summary class="hero-drawer-pill">${whyGatesLabel}</summary>
      <div class="hero-drawer-body">
        ${riskBreakdownHtml}
        ${progressionMetaHtml}
        ${ad.selection_rationale ? `<div class="rationale-box" style="margin:0 0 10px;"><strong>${isDoneToday ? "Session Status:" : "Why This Workout:"}</strong> ${escHtml(ad.selection_rationale.summary)}${ad.selection_rationale.why_this_session ? ` ${escHtml(ad.selection_rationale.why_this_session)}` : ""}</div>` : ""}
        <div class="kpi-label" style="margin-bottom:5px;">${isDoneToday ? "Today's Summary &amp; Next-Day Adaptation" : "Trigger Reasons &amp; Physiological Gates"}</div>
        <ul class="trigger-list" style="margin-bottom:0;">${(ad.triggers || []).map(t => `<li>${escHtml(t)}</li>`).join("")}</ul>
      </div>
    </details>
  `;

  const syntaxDrawerHtml = (!isDoneToday && ad.workout.intervals_icu_syntax)
    ? `<details class="hero-drawer">
         <summary class="hero-drawer-pill">Intervals.icu Syntax</summary>
         <div class="hero-drawer-body"><pre id="heroIcuSyntaxBox" class="mono" style="margin:0;">${escHtml(ad.workout.intervals_icu_syntax)}</pre></div>
       </details>`
    : lockedRxHtml;

  const condBannerHtml = (!isDoneToday && condAdv && condAdv.suggest_treadmill && !isTreadmillEnabled())
    ? `<div class="cond-advisory-banner">
         <div><strong>Heavy Rain / Storm Advisory:</strong> ${escHtml(condAdv.advisory_note || "Severe wet weather at run hour.")}</div>
         <button type="button" class="secondary sm" onclick="enableTreadmillQuick()">Switch to Treadmill</button>
       </div>`
    : "";

  const bigKm = ad.distance_km
    ? `<div class="hero-giant-km">${escHtml(ad.distance_km)}<span class="hero-giant-unit">KM</span></div>`
    : `<div class="hero-giant-km">${durMin}<span class="hero-giant-unit">M</span></div>`;

  const mainColHtml = `
    <div class="hero-main-col">
      <div class="hero-kicker">
        <span class="status-pill ${sm.pill}">${sm.label} &bull; ${escHtml(isDoneToday ? "COMPLETED TODAY" : ad.status)}</span>
        <span>&middot;</span>
        <span>${keyMetricText}</span>
      </div>
      <div class="hero-headline-row">
        ${bigKm}
        <div>
          <h2 class="hero-title">${escHtml(ad.workout.title)}</h2>
          <p class="hero-summary">${escHtml(ad.workout.summary)}</p>
        </div>
      </div>
      ${condBannerHtml}
      ${stepBarHtml}
      <div class="hero-actions">${actionsHtml}</div>
      <div class="hero-meta-strip">${metaItems.join("")}</div>
      <div class="hero-drawers-stack">
        ${xtrainDrawerHtml}
        ${whyGatesDrawerHtml}
        ${syntaxDrawerHtml}
      </div>
    </div>
  `;

  bodyEl.innerHTML = heatAsideHtml
    ? `<div class="hero-split-layout">${mainColHtml}${heatAsideHtml}</div>`
    : mainColHtml;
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
  if (tmToggle) {
    tmToggle.checked = true;
  }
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
      if (statusEl) statusEl.innerText = `Saved RPE feedback for ${json.date} (ID: ${json.updated_activity_id}).`;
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
