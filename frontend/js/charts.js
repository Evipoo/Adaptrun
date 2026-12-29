import { state, escHtml, setChartVisibility } from "./state.js";

function readChartTheme() {
  const cs = (typeof window !== "undefined" && typeof getComputedStyle === "function" && document.documentElement)
    ? getComputedStyle(document.documentElement)
    : null;
  const tok = (name, fallback) => {
    const val = cs ? cs.getPropertyValue(name).trim() : "";
    return val || fallback;
  };
  return {
    bg: tok("--s-bg", "#0d1510"),
    panel: tok("--s-panel", "#16221b"),
    ink: tok("--s-ink", "#efede4"),
    inkSoft: tok("--s-ink-soft", "#cfd8ce"),
    muted: tok("--s-muted", "#a6b7aa"),
    line: tok("--s-line", "#304437"),
    accent: tok("--s-accent", "#e2934b"),
    done: tok("--s-done", "#5cc9a7"),
    good: tok("--s-good", "#84cf90"),
    long: tok("--s-long", "#f2c652"),
    extreme: tok("--s-extreme", "#db5e52"),
    rain: tok("--s-rain", "#66b8f0"),
    fontSans: tok("--font-sans", "'Space Grotesk', system-ui, sans-serif"),
    fontMono: tok("--font-mono", "'JetBrains Mono', ui-monospace, monospace"),
    radius: Math.max(4, parseInt(tok("--r-sm", "6"), 10) || 6),
  };
}

const CHART_FONT_SANS = "'Space Grotesk', system-ui, sans-serif";
const CHART_FONT_MONO = "'JetBrains Mono', ui-monospace, monospace";
if (typeof Chart !== "undefined" && Chart.defaults && Chart.defaults.font) {
  Chart.defaults.font.family = CHART_FONT_SANS;
}

function drawCanvasPillLabel(c, text, x, y, textColor) {
  const th = readChartTheme();
  c.save();
  c.font = `600 10px ${th.fontMono}`;
  const padX = 6;
  const h = 16;
  const w = c.measureText(text).width + padX * 2;
  const rx = x;
  const ry = y - h + 3;
  const r = 4;
  c.fillStyle = th.bg;
  c.strokeStyle = th.line;
  c.lineWidth = 1;
  c.beginPath();
  c.roundRect ? c.roundRect(rx, ry, w, h, r) : c.rect(rx, ry, w, h);
  c.fill();
  c.stroke();
  c.fillStyle = textColor;
  c.fillText(text, rx + padX, y);
  c.restore();
}

function sharedTooltip(th) {
  return {
    backgroundColor: th.panel,
    titleColor: th.ink,
    bodyColor: th.inkSoft,
    borderColor: th.line,
    borderWidth: 1,
    padding: 10,
    cornerRadius: th.radius,
    displayColors: true,
  };
}

function makeVerticalGradient(ctx, topColor, bottomColor) {
  const h = (ctx && ctx.canvas && ctx.canvas.clientHeight) ? ctx.canvas.clientHeight : 240;
  const g = ctx.createLinearGradient(0, 0, 0, Math.max(120, h));
  g.addColorStop(0, topColor);
  g.addColorStop(1, bottomColor);
  return g;
}

export function renderLoadAndBioCharts(data) {
  const rawSeries = data.series || [];
  let pts = rawSeries;
  const dsBadge = document.getElementById("loadChartDownsampleBadge");
  if (pts.length === 0) {
    if (dsBadge) dsBadge.style.display = "none";
    setChartVisibility("loadChart", "loadChartEmpty", false);
    setChartVisibility("bioChart", "bioChartEmpty", false);
    return;
  }

  setChartVisibility("loadChart", "loadChartEmpty", true);
  setChartVisibility("bioChart", "bioChartEmpty", true);
  const isDownsampled = pts.length > 180;
  if (dsBadge) dsBadge.style.display = isDownsampled ? "inline-flex" : "none";
  if (isDownsampled) {
    const avgOpt = (arr, k) => {
      const vals = arr.map(x => x[k]).filter(v => v != null && Number.isFinite(Number(v))).map(Number);
      return vals.length ? +(vals.reduce((a, b) => a + b, 0) / vals.length).toFixed(1) : null;
    };
    const weekly = [];
    for (let i = 0; i < pts.length; i += 7) {
      const chunk = pts.slice(i, i + 7);
      weekly.push({
        date: chunk[chunk.length - 1].date,
        ctl: +(chunk.reduce((s, x) => s + x.ctl, 0) / chunk.length).toFixed(1),
        atl: +(chunk.reduce((s, x) => s + x.atl, 0) / chunk.length).toFixed(1),
        tsb: +(chunk.reduce((s, x) => s + (x.tsb ?? 0), 0) / chunk.length).toFixed(1),
        sys_acwr: +(chunk.reduce((s, x) => s + (x.sys_acwr ?? 1), 0) / chunk.length).toFixed(2),
        mech_acwr: +(chunk.reduce((s, x) => s + (x.mech_acwr ?? 1), 0) / chunk.length).toFixed(2),
        mech_acute_7d: +(chunk.reduce((s, x) => s + (x.mech_acute_7d ?? x.mechanical_load ?? 0), 0) / chunk.length).toFixed(1),
        mechanical_load: +(chunk.reduce((s, x) => s + x.mechanical_load, 0) / chunk.length).toFixed(1),
        hrv_z: +(chunk.reduce((s, x) => s + x.hrv_z, 0) / chunk.length).toFixed(2),
        rhr_z: +(chunk.reduce((s, x) => s + x.rhr_z, 0) / chunk.length).toFixed(2),
        hrv_rmssd: avgOpt(chunk, "hrv_rmssd"),
        rhr: avgOpt(chunk, "rhr"),
        sleep_hours: avgOpt(chunk, "sleep_hours"),
      });
    }
    pts = weekly;
  }

  const acwrCaution = Number((data.thresholds && data.thresholds.acwr_caution) ?? 1.35);
  const acwrCeilingPts = pts.map(d => +(Math.max(Number(d.ctl || 0), Number((data.calibration && data.calibration.metabolic_chronic_floor) || 20)) * acwrCaution).toFixed(1));

  const th = readChartTheme();
  const chartGrid = `${th.line}cc`;
  const ctx = document.getElementById("loadChart").getContext("2d");
  if (state.loadChart) state.loadChart.destroy();
  const ctlGrad = makeVerticalGradient(ctx, "rgba(102, 184, 240, 0.24)", "rgba(102, 184, 240, 0.01)");
  state.loadChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: pts.map(d => d.date.slice(5)),
      datasets: [
        {
          label: "Fitness (CTL)",
          data: pts.map(d => d.ctl),
          borderColor: th.rain,
          backgroundColor: ctlGrad,
          fill: true,
          borderWidth: 2.4,
          tension: 0.28,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
        {
          label: "Fatigue (ATL)",
          data: pts.map(d => d.atl),
          borderColor: th.accent,
          borderWidth: 2.0,
          tension: 0.28,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
        {
          label: "7d Rolling Mech Load",
          data: pts.map(d => d.mech_acute_7d ?? d.mechanical_load),
          borderColor: th.done,
          borderWidth: 1.8,
          borderDash: [5, 4],
          tension: 0.25,
          pointRadius: 0,
          pointHoverRadius: 3,
        },
        {
          label: `ACWR Caution Ceiling (${acwrCaution}×)`,
          data: acwrCeilingPts,
          borderColor: "rgba(219, 94, 82, 0.55)",
          borderWidth: 1.2,
          borderDash: [3, 4],
          tension: 0.25,
          pointRadius: 0,
          pointHoverRadius: 0,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top", align: "start", labels: { color: th.ink, usePointStyle: true, boxWidth: 8, padding: 12, font: { size: 11, weight: "600" } } },
        tooltip: {
          ...sharedTooltip(th),
          callbacks: {
            title: (items) => (items && items.length && pts[items[0].dataIndex]) ? pts[items[0].dataIndex].date : "",
            afterBody: (items) => {
              if (!items || !items.length) return "";
              const pt = pts[items[0].dataIndex];
              if (!pt) return "";
              return [`Form (TSB): ${pt.tsb ?? "-"}`, `Sys ACWR: ${pt.sys_acwr ?? "-"} | Mech ACWR: ${pt.mech_acwr ?? "-"}`];
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: th.muted, maxTicksLimit: 8, font: { size: 11 } } },
        y: {
          beginAtZero: true,
          grid: { color: chartGrid },
          ticks: { color: th.muted, font: { family: th.fontMono, size: 11 } },
          title: { display: true, text: "Load / TSS", color: th.muted, font: { size: 11, weight: "600" } },
        },
      },
    },
  });

  const hrvLowThresh = Number((data.thresholds && data.thresholds.hrv_z_downgrade) ?? -0.75);
  const rhrHighThresh = Number((data.thresholds && data.thresholds.rhr_z_alert) ?? 1.0);
  const normalBandPlugin = {
    id: "normalCorridorBand",
    beforeDatasetsDraw(chart) {
      const { ctx: c, chartArea, scales } = chart;
      if (!chartArea || !scales.y) return;
      const yTop = scales.y.getPixelForValue(rhrHighThresh);
      const yBot = scales.y.getPixelForValue(hrvLowThresh);
      const yZero = scales.y.getPixelForValue(0);
      c.save();
      c.fillStyle = "rgba(92, 201, 167, 0.10)";
      c.fillRect(chartArea.left, Math.max(chartArea.top, yTop), chartArea.right - chartArea.left, Math.min(chartArea.bottom, yBot) - Math.max(chartArea.top, yTop));
      const drawDash = (yPx, col) => {
        if (yPx < chartArea.top || yPx > chartArea.bottom) return;
        c.strokeStyle = col;
        c.lineWidth = 1;
        c.setLineDash([4, 4]);
        c.beginPath();
        c.moveTo(chartArea.left, yPx);
        c.lineTo(chartArea.right, yPx);
        c.stroke();
      };
      drawDash(yZero, "rgba(239, 237, 228, 0.24)");
      drawDash(yBot, th.done);
      drawDash(yTop, th.extreme);
      c.restore();
    },
    afterDatasetsDraw(chart) {
      const { ctx: c, chartArea, scales } = chart;
      if (!chartArea || !scales.y) return;
      const drawTag = (yPx, col, label) => {
        if (!label || yPx < chartArea.top + 12 || yPx > chartArea.bottom) return;
        c.save();
        c.font = `600 10px ${th.fontMono}`;
        const pillW = c.measureText(label).width + 12;
        drawCanvasPillLabel(c, label, Math.max(chartArea.left + 2, chartArea.right - pillW - 4), yPx - 4, col);
        c.restore();
      };
      drawTag(scales.y.getPixelForValue(hrvLowThresh), th.done, `HRV ${hrvLowThresh}`);
      drawTag(scales.y.getPixelForValue(rhrHighThresh), th.extreme, `RHR +${rhrHighThresh}`);
    },
  };

  const bCtx = document.getElementById("bioChart").getContext("2d");
  if (state.bioChart) state.bioChart.destroy();
  state.bioChart = new Chart(bCtx, {
    type: "line",
    data: {
      labels: pts.map(d => d.date.slice(5)),
      datasets: [
        {
          label: "HRV Z-Score (7d vs 60d)",
          data: pts.map(d => d.hrv_z),
          borderColor: th.done,
          borderWidth: 2.2,
          tension: 0.28,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
        {
          label: "RHR Z-Score (7d vs 60d)",
          data: pts.map(d => d.rhr_z),
          borderColor: th.extreme,
          borderWidth: 2.0,
          tension: 0.28,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
      ],
    },
    plugins: [normalBandPlugin],
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top", align: "start", labels: { color: th.ink, usePointStyle: true, boxWidth: 8, padding: 14, font: { size: 11, weight: "600" } } },
        tooltip: {
          ...sharedTooltip(th),
          callbacks: {
            title: (items) => (items && items.length && pts[items[0].dataIndex]) ? pts[items[0].dataIndex].date : "",
            afterBody: (items) => {
              if (!items || !items.length) return "";
              const pt = pts[items[0].dataIndex];
              if (!pt) return "";
              return [
                `HRV: ${pt.hrv_rmssd != null ? `${pt.hrv_rmssd} ms` : "-"} | RHR: ${pt.rhr != null ? `${pt.rhr} bpm` : "-"}`,
                `Sleep: ${pt.sleep_hours != null ? `${pt.sleep_hours} h` : "-"}`,
              ];
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: th.muted, maxTicksLimit: 8, font: { size: 11 } } },
        y: {
          suggestedMin: -2.0,
          suggestedMax: 2.0,
          grid: { color: chartGrid },
          ticks: { color: th.muted, font: { family: th.fontMono, size: 11 } },
          title: { display: true, text: `Z-Score (SD) • Band ${hrvLowThresh} to +${rhrHighThresh}`, color: th.muted, font: { size: 11, weight: "600" } },
        },
      },
    },
  });
}

export function renderMacroChart(data, onInspectWeek) {
  const th = readChartTheme();
  const chartGrid = `${th.line}cc`;
  const pWeeks = (data.periodization && data.periodization.weeks) ? data.periodization.weeks : [];
  const phaseColors = {
    Build: th.done,
    Peak: th.long,
    Taper: th.rain,
    Race: th.accent,
    Recovery: th.line,
  };
  const legEl = document.getElementById("macroPhaseLegend");
  if (legEl) {
    legEl.innerHTML = Object.entries(phaseColors).map(([lbl, col]) =>
      `<span class="phase-swatch-item"><span class="phase-swatch" style="background:${col};"></span>${lbl}</span>`
    ).join("");
  }
  if (!pWeeks.length) {
    setChartVisibility("macroChart", "macroChartEmpty", false, "<strong>No periodization weeks</strong>Add a race goal below to project your macrocycle.");
    const ws = document.getElementById("weekStrip");
    if (ws) ws.innerHTML = `<div class="empty-state"><strong>No weeks scheduled</strong></div>`;
    return;
  }

  setChartVisibility("macroChart", "macroChartEmpty", true);
  const mCtx = document.getElementById("macroChart").getContext("2d");
  if (state.macroChart) state.macroChart.destroy();
  const hasVertSeries = pWeeks.some(w => (w.target_vert_m || 0) > 0);
  const isDownhillTarget = data.periodization && data.periodization.target_race_course_profile === "DOWNHILL" && pWeeks.some(w => (w.target_loss_m || 0) > 0);
  const monthNames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const wkLabels = pWeeks.map(w => {
    const mIdx = parseInt(String(w.start_date || "").slice(5, 7), 10) - 1;
    const mon = (mIdx >= 0 && mIdx < 12) ? monthNames[mIdx] : "";
    return mon ? `W${w.week_num} (${mon})` : `W${w.week_num}`;
  });

  const macroDatasets = [{
    type: "bar",
    label: "Likely Volume (km)",
    yAxisID: "y",
    data: pWeeks.map(w => w.target_km),
    backgroundColor: pWeeks.map(w =>
      w.phase.includes("Race Week") ? phaseColors.Race :
      w.phase.includes("Taper") ? phaseColors.Taper :
      w.phase.includes("Recovery") ? phaseColors.Recovery :
      w.phase.includes("Peak") ? phaseColors.Peak : phaseColors.Build
    ),
    borderRadius: 5,
    maxBarThickness: 28,
  }];
  if (hasVertSeries) {
    macroDatasets.push({
      type: "line",
      label: "Target Vert Gain (m)",
      yAxisID: "yVert",
      data: pWeeks.map(w => w.target_vert_m || 0),
      borderColor: "#ebebd8",
      borderWidth: 2,
      borderDash: [4, 3],
      tension: 0.25,
      pointRadius: 2,
      pointBackgroundColor: "#ebebd8",
    });
  }
  if (isDownhillTarget) {
    macroDatasets.push({
      type: "line",
      label: "Target Descent (-m)",
      yAxisID: "yVert",
      data: pWeeks.map(w => w.target_loss_m || 0),
      borderColor: "#8db5a8",
      borderWidth: 2,
      borderDash: [6, 4],
      tension: 0.25,
      pointRadius: 2,
      pointBackgroundColor: "#8db5a8",
    });
  }

  // Vertical markers for Today (W1) and A/B Race Weeks
  const macroMarkerPlugin = {
    id: "macroRaceMarkers",
    afterDatasetsDraw(chart) {
      const { ctx: c, chartArea, scales } = chart;
      if (!chartArea || !scales.x) return;
      c.save();
      pWeeks.forEach((wk, idx) => {
        const isTodayWk = idx === 0;
        const raceList = Array.isArray(wk.races) ? wk.races : [];
        const hasRace = raceList.length > 0;
        if (!isTodayWk && !hasRace) return;
        const xPx = scales.x.getPixelForValue(idx);
        if (xPx < chartArea.left || xPx > chartArea.right) return;
        const col = hasRace ? "#b89bbd" : "rgba(235, 235, 216, 0.55)";
        c.strokeStyle = col;
        c.lineWidth = hasRace ? 1.5 : 1;
        c.setLineDash([4, 3]);
        c.beginPath();
        c.moveTo(xPx, chartArea.top);
        c.lineTo(xPx, chartArea.bottom);
        c.stroke();
        c.setLineDash([]);
        c.font = `600 10px ${th.fontMono}`;
        const tag = hasRace ? `${raceList[0].priority}-Race` : "Today";
        const pillW = c.measureText(tag).width + 12;
        const tx = Math.min(chartArea.right - pillW - 2, xPx + 3);
        drawCanvasPillLabel(c, tag, Math.max(chartArea.left + 2, tx), chartArea.top + (hasRace ? 15 : 29), hasRace ? th.accent : th.ink);
      });
      c.restore();
    },
  };

  state.macroChart = new Chart(mCtx, {
    data: { labels: wkLabels, datasets: macroDatasets },
    plugins: [macroMarkerPlugin],
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      onClick: (_, els) => { if (els.length && onInspectWeek) onInspectWeek(els[0].index); },
      plugins: {
        legend: { position: "top", align: "start", labels: { color: th.ink, usePointStyle: true, boxWidth: 8, padding: 14, font: { size: 11, weight: "600" } } },
        tooltip: {
          ...sharedTooltip(th),
          callbacks: {
            afterBody: (items) => {
              if (!items || !items.length) return "";
              const wk = pWeeks[items[0].dataIndex];
              if (!wk) return "";
              const lines = [`Phase: ${wk.phase}`, `Target Load: ~${wk.target_tss} rTSS`];
              if (wk.plan_rationale) lines.push(wk.plan_rationale);
              if (wk.target_loss_m && wk.target_loss_m !== wk.target_vert_m) lines.push(`Target Descent: -${wk.target_loss_m}m`);
              if (wk.races && wk.races.length) lines.push(`Race: ${wk.races.map(r => `${r.priority}-Race ${r.name}`).join(", ")}`);
              return lines;
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: th.muted, maxTicksLimit: (typeof window !== "undefined" && window.innerWidth < 640) ? 6 : 12, font: { size: 11 } } },
        y: {
          beginAtZero: true,
          grid: { color: chartGrid },
          ticks: { color: th.muted, font: { family: th.fontMono, size: 11 } },
          title: { display: true, text: "Weekly Volume (km)", color: th.muted, font: { size: 11, weight: "600" } },
        },
        ...(hasVertSeries ? {
          yVert: {
            position: "right",
            beginAtZero: true,
            grid: { drawOnChartArea: false },
            ticks: { color: th.ink, font: { family: th.fontMono, size: 11 } },
            title: { display: true, text: "Weekly Vert (m)", color: th.ink, font: { size: 11, weight: "600" } },
          },
        } : {}),
      },
    },
  });
}

export function renderEfTrend(efTrend, rawSeries) {
  const badgeEl = document.getElementById("efTrendBadge");
  const sumEl = document.getElementById("efTrendSummary");
  if (badgeEl && efTrend) {
    if (efTrend.available) {
      const pct = Number(efTrend.delta_pct || 0);
      const cls = efTrend.trend === "IMPROVING" ? "green" : (efTrend.trend === "DECLINING" ? "red" : "blue");
      badgeEl.className = `badge ${cls}`;
      badgeEl.innerText = `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}% ${efTrend.trend}`;
    } else {
      badgeEl.className = "badge blue";
      badgeEl.innerText = "Awaiting runs";
    }
  }
  if (sumEl && efTrend) {
    if (efTrend.available) {
      sumEl.innerHTML = `Early 45d Median EF: <strong>${efTrend.early_median_ef}</strong> (${efTrend.early_count} runs) &rarr; Recent 45d Median EF: <strong>${efTrend.recent_median_ef}</strong> (${efTrend.recent_count} runs) &bull; ${escHtml(efTrend.summary || "")}`;
    } else {
      sumEl.innerText = efTrend.summary || "Need steady Zone-2 runs across the 90-day window.";
    }
  }

  const host = document.getElementById("efSvgSection");
  if (!host) return;
  const pts = (rawSeries || [])
    .filter(d => d.efficiency_factor != null && Number(d.efficiency_factor) > 0)
    .slice(-24);
  if (!pts.length) {
    host.innerHTML = `<div class="empty-state"><strong>No Zone-2 Efficiency Factor samples yet</strong>Sync steady Zone-2 running data to chart aerobic efficiency over time.</div>`;
    return;
  }

  const w = 680, h = 168;
  const padL = 44, padR = 16, topY = 26, baseY = 138;
  const plotW = w - padL - padR;
  const plotH = baseY - topY;
  const vals = pts.map(p => Number(p.efficiency_factor));
  const minV = Math.floor((Math.min(...vals) - 0.03) * 100) / 100;
  const maxV = Math.ceil((Math.max(...vals) + 0.03) * 100) / 100;
  const span = Math.max(0.05, maxV - minV);
  const yFor = v => baseY - ((v - minV) / span) * plotH;
  const xFor = i => pts.length === 1 ? padL + plotW / 2 : padL + (i * plotW) / (pts.length - 1);

  const gMid = Math.round(((minV + maxV) / 2) * 100) / 100;
  const guides = [minV + span * 0.15, gMid, maxV - span * 0.15].map(v => {
    const y = yFor(v);
    return `<line x1="${padL - 6}" y1="${y.toFixed(1)}" x2="${w - padR + 4}" y2="${y.toFixed(1)}" stroke="var(--s-line-soft)" stroke-width="1" />`
      + `<text x="0" y="${(y + 4).toFixed(1)}" font-size="11" font-family="var(--font-mono)" fill="var(--s-muted)">${v.toFixed(2)}</text>`;
  }).join("");

  const splitX = xFor((pts.length - 1) / 2);
  const earlyMed = efTrend && efTrend.early_median_ef ? Number(efTrend.early_median_ef) : null;
  const recentMed = efTrend && efTrend.recent_median_ef ? Number(efTrend.recent_median_ef) : null;
  const medLines = (earlyMed ? `<line x1="${padL}" y1="${yFor(earlyMed).toFixed(1)}" x2="${splitX.toFixed(1)}" y2="${yFor(earlyMed).toFixed(1)}" stroke="var(--s-muted)" stroke-width="1.2" stroke-dasharray="3 3" /><text x="${padL + 4}" y="13" font-size="10" font-family="var(--font-mono)" fill="var(--s-muted)">EARLY ${earlyMed.toFixed(3)}</text>` : "")
    + (recentMed ? `<line x1="${splitX.toFixed(1)}" y1="${yFor(recentMed).toFixed(1)}" x2="${w - padR}" y2="${yFor(recentMed).toFixed(1)}" stroke="var(--s-done)" stroke-width="1.2" stroke-dasharray="3 3" /><text x="${(w - padR)}" y="13" text-anchor="end" font-size="10" font-family="var(--font-mono)" fill="var(--s-done)">RECENT ${recentMed.toFixed(3)}</text>` : "");

  const poly = pts.map((p, i) => `${xFor(i).toFixed(1)},${yFor(Number(p.efficiency_factor)).toFixed(1)}`).join(" ");
  const area = `${xFor(0).toFixed(1)},${baseY} ${poly} ${xFor(pts.length - 1).toFixed(1)},${baseY}`;
  const selIdx = pts.length - 1;
  const dots = pts.map((p, i) => {
    const cx = xFor(i), cy = yFor(Number(p.efficiency_factor));
    const isSel = i === selIdx;
    const showLbl = i === 0 || i === Math.floor((pts.length - 1) / 2) || i === pts.length - 1;
    const efVal = Number(p.efficiency_factor).toFixed(3);
    const pahr = p.pa_hr_valid_pct != null ? `${p.pa_hr_valid_pct}%` : "—";
    const hr = p.avg_hr != null ? `${Math.round(p.avg_hr)} BPM` : "—";
    return `<g class="ef-hit" data-ef-idx="${i}" data-ef-date="${escHtml(p.date)}" data-ef-val="${efVal}" data-ef-pahr="${escHtml(pahr)}" data-ef-hr="${escHtml(hr)}" role="button" tabindex="0" aria-label="${escHtml(p.date)} EF ${efVal}">
      <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="12" fill="transparent" />
      <circle class="ef-ring" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="9" fill="none" stroke="var(--s-accent)" stroke-width="1.5" style="opacity:${isSel ? "1" : "0"};" />
      <circle class="ef-dot" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${isSel ? 4.8 : 3.2}" fill="${isSel ? "var(--s-accent)" : "var(--s-done)"}" />
      ${showLbl ? `<text x="${cx.toFixed(1)}" y="${h - 6}" text-anchor="middle" font-size="10" font-family="var(--font-mono)" fill="var(--s-muted)">${escHtml(String(p.date).slice(5))}</text>` : ""}
    </g>`;
  }).join("");

  const act = pts[selIdx];
  host.innerHTML = `
    <svg class="sw-ef-svg" viewBox="0 0 ${w} ${h}" aria-label="90-day Zone-2 Aerobic Efficiency line and dot chart">
      ${guides}
      <line x1="${splitX.toFixed(1)}" y1="${topY}" x2="${splitX.toFixed(1)}" y2="${baseY}" stroke="var(--s-line)" stroke-width="1" stroke-dasharray="2 3" />
      ${medLines}
      <polygon points="${area}" fill="var(--s-done)" fill-opacity="0.08" />
      <polyline points="${poly}" fill="none" stroke="var(--s-ink)" stroke-width="1.8" />
      <line x1="${padL - 6}" y1="${baseY}" x2="${w - padR + 4}" y2="${baseY}" stroke="var(--s-line-strong)" stroke-width="1" />
      ${dots}
    </svg>
    <div class="sw-ef-readout">
      <span><strong data-ef-out="date">${escHtml(act.date)}</strong></span>
      <span>EF <strong data-ef-out="val">${Number(act.efficiency_factor).toFixed(3)}</strong> &middot; PA:HR <strong data-ef-out="pahr">${escHtml(act.pa_hr_valid_pct != null ? `${act.pa_hr_valid_pct}%` : "—")}</strong> &middot; HR <strong data-ef-out="hr">${escHtml(act.avg_hr != null ? `${Math.round(act.avg_hr)} BPM` : "—")}</strong></span>
    </div>
  `;
}
