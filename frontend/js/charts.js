import { state, escHtml, setChartVisibility } from "./state.js";

const CHART_INK = "#ebebd8";
const CHART_MUTED = "#c8ceb8";
const CHART_GRID = "rgba(235, 235, 216, 0.10)";
const CHART_FONT_SANS = "'Space Grotesk', system-ui, sans-serif";
const CHART_FONT_MONO = "'JetBrains Mono', ui-monospace, monospace";
if (typeof Chart !== "undefined" && Chart.defaults && Chart.defaults.font) {
  Chart.defaults.font.family = CHART_FONT_SANS;
}

function drawCanvasPillLabel(c, text, x, y, textColor) {
  c.save();
  c.font = `600 10px ${CHART_FONT_MONO}`;
  const padX = 5;
  const h = 15;
  const w = c.measureText(text).width + padX * 2;
  const rx = x;
  const ry = y - h + 3;
  const r = 4;
  c.fillStyle = "rgba(28, 34, 20, 0.88)";
  c.strokeStyle = "rgba(99, 117, 69, 0.55)";
  c.lineWidth = 1;
  c.beginPath();
  c.moveTo(rx + r, ry);
  c.lineTo(rx + w - r, ry);
  c.quadraticCurveTo(rx + w, ry, rx + w, ry + r);
  c.lineTo(rx + w, ry + h - r);
  c.quadraticCurveTo(rx + w, ry + h, rx + w - r, ry + h);
  c.lineTo(rx + r, ry + h);
  c.quadraticCurveTo(rx, ry + h, rx, ry + h - r);
  c.lineTo(rx, ry + r);
  c.quadraticCurveTo(rx, ry, rx + r, ry);
  c.closePath();
  c.fill();
  c.stroke();
  c.fillStyle = textColor;
  c.fillText(text, rx + padX, y);
  c.restore();
}
const SHARED_TOOLTIP = {
  backgroundColor: "#1c2214",
  titleColor: "#ebebd8",
  bodyColor: "#d8dcc6",
  borderColor: "#637545",
  borderWidth: 1,
  padding: 10,
  cornerRadius: 8,
  displayColors: true,
};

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

  const ctx = document.getElementById("loadChart").getContext("2d");
  if (state.loadChart) state.loadChart.destroy();
  const ctlGrad = makeVerticalGradient(ctx, "rgba(137, 184, 122, 0.28)", "rgba(137, 184, 122, 0.01)");
  state.loadChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: pts.map(d => d.date.slice(5)),
      datasets: [
        {
          label: "Fitness (CTL)",
          data: pts.map(d => d.ctl),
          borderColor: "#ebebd8",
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
          borderColor: "#d4a359",
          borderWidth: 2.0,
          tension: 0.28,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
        {
          label: "7d Rolling Mech Load",
          data: pts.map(d => d.mech_acute_7d ?? d.mechanical_load),
          borderColor: "#8db5a8",
          borderWidth: 1.8,
          borderDash: [5, 4],
          tension: 0.25,
          pointRadius: 0,
          pointHoverRadius: 3,
        },
        {
          label: `ACWR Caution Ceiling (${acwrCaution}×)`,
          data: acwrCeilingPts,
          borderColor: "rgba(212, 106, 92, 0.45)",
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
        legend: { position: "top", align: "start", labels: { color: CHART_INK, usePointStyle: true, boxWidth: 8, padding: 12, font: { size: 11, weight: "600" } } },
        tooltip: {
          ...SHARED_TOOLTIP,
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
        x: { grid: { display: false }, ticks: { color: CHART_MUTED, maxTicksLimit: 8, font: { size: 11 } } },
        y: {
          beginAtZero: true,
          grid: { color: CHART_GRID },
          ticks: { color: CHART_MUTED, font: { family: CHART_FONT_MONO, size: 11 } },
          title: { display: true, text: "Load / TSS", color: CHART_MUTED, font: { size: 11, weight: "600" } },
        },
      },
    },
  });

  const hrvLowThresh = Number((data.thresholds && data.thresholds.hrv_z_downgrade) ?? -1.2);
  const rhrHighThresh = Number((data.thresholds && data.thresholds.rhr_z_alert) ?? 1.5);
  const normalBandPlugin = {
    id: "normalCorridorBand",
    beforeDatasetsDraw(chart) {
      const { ctx: c, chartArea, scales } = chart;
      if (!chartArea || !scales.y) return;
      const yTop = scales.y.getPixelForValue(rhrHighThresh);
      const yBot = scales.y.getPixelForValue(hrvLowThresh);
      const yZero = scales.y.getPixelForValue(0);
      c.save();
      c.fillStyle = "rgba(137, 184, 122, 0.10)";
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
      drawDash(yZero, "rgba(235, 235, 216, 0.24)");
      drawDash(yBot, "rgba(141, 181, 168, 0.72)");
      drawDash(yTop, "rgba(212, 106, 92, 0.72)");
      c.restore();
    },
    afterDatasetsDraw(chart) {
      const { ctx: c, chartArea, scales } = chart;
      if (!chartArea || !scales.y) return;
      const drawTag = (yPx, col, label) => {
        if (!label || yPx < chartArea.top + 12 || yPx > chartArea.bottom) return;
        c.save();
        c.font = `600 10px ${CHART_FONT_MONO}`;
        const pillW = c.measureText(label).width + 10;
        drawCanvasPillLabel(c, label, Math.max(chartArea.left + 2, chartArea.right - pillW - 4), yPx - 4, col);
        c.restore();
      };
      drawTag(scales.y.getPixelForValue(hrvLowThresh), "#a9d4c6", `HRV ${hrvLowThresh}`);
      drawTag(scales.y.getPixelForValue(rhrHighThresh), "#eb958a", `RHR +${rhrHighThresh}`);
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
          borderColor: "#8db5a8",
          borderWidth: 2.2,
          tension: 0.28,
          pointRadius: 0,
          pointHoverRadius: 4,
        },
        {
          label: "RHR Z-Score (7d vs 60d)",
          data: pts.map(d => d.rhr_z),
          borderColor: "#d46a5c",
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
        legend: { position: "top", align: "start", labels: { color: CHART_INK, usePointStyle: true, boxWidth: 8, padding: 14, font: { size: 11, weight: "600" } } },
        tooltip: {
          ...SHARED_TOOLTIP,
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
        x: { grid: { display: false }, ticks: { color: CHART_MUTED, maxTicksLimit: 8, font: { size: 11 } } },
        y: {
          suggestedMin: -2.0,
          suggestedMax: 2.0,
          grid: { color: CHART_GRID },
          ticks: { color: CHART_MUTED, font: { family: CHART_FONT_MONO, size: 11 } },
          title: { display: true, text: `Z-Score (SD) • Band ${hrvLowThresh} to +${rhrHighThresh}`, color: CHART_MUTED, font: { size: 11, weight: "600" } },
        },
      },
    },
  });
}

export function renderMacroChart(data, onInspectWeek) {
  const pWeeks = (data.periodization && data.periodization.weeks) ? data.periodization.weeks : [];
  const phaseColors = {
    Build: "#6e854c",
    Peak: "#89b87a",
    Deload: "#4b5a36",
    Taper: "#d4a359",
    Race: "#b89bbd",
    Recovery: "#354025",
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
    label: "Target Volume (km)",
    yAxisID: "y",
    data: pWeeks.map(w => w.target_km),
    backgroundColor: pWeeks.map(w =>
      w.phase.includes("Race Week") ? phaseColors.Race :
      w.phase.includes("Taper") ? phaseColors.Taper :
      w.phase.includes("Recovery") ? phaseColors.Recovery :
      w.is_deload ? phaseColors.Deload :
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
        c.font = `600 10px ${CHART_FONT_MONO}`;
        const tag = hasRace ? `${raceList[0].priority}-Race` : "Today";
        const pillW = c.measureText(tag).width + 10;
        const tx = Math.min(chartArea.right - pillW - 2, xPx + 3);
        drawCanvasPillLabel(c, tag, Math.max(chartArea.left + 2, tx), chartArea.top + (hasRace ? 15 : 29), hasRace ? "#e4d4e7" : "#ebebd8");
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
        legend: { position: "top", align: "start", labels: { color: CHART_INK, usePointStyle: true, boxWidth: 8, padding: 14, font: { size: 11, weight: "600" } } },
        tooltip: {
          ...SHARED_TOOLTIP,
          callbacks: {
            afterBody: (items) => {
              if (!items || !items.length) return "";
              const wk = pWeeks[items[0].dataIndex];
              if (!wk) return "";
              const lines = [`Phase: ${wk.phase}`, `Target Load: ~${wk.target_tss} rTSS`];
              if (wk.busso_k2_ratio !== undefined && wk.busso_k2_ratio !== null) {
                const pVal = Number(wk.busso_performance_index || 0);
                lines.push(`Busso k₂: ${Number(wk.busso_k2_ratio).toFixed(2)}× | Perf: ${pVal >= 0 ? "+" : ""}${pVal.toFixed(1)}`);
                if (wk.busso_rationale) lines.push(wk.busso_rationale);
              }
              if (wk.target_loss_m && wk.target_loss_m !== wk.target_vert_m) lines.push(`Target Descent: -${wk.target_loss_m}m`);
              if (wk.races && wk.races.length) lines.push(`Race: ${wk.races.map(r => `${r.priority}-Race ${r.name}`).join(", ")}`);
              return lines;
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: CHART_MUTED, maxTicksLimit: (typeof window !== "undefined" && window.innerWidth < 640) ? 6 : 12, font: { size: 11 } } },
        y: {
          beginAtZero: true,
          grid: { color: CHART_GRID },
          ticks: { color: CHART_MUTED, font: { family: CHART_FONT_MONO, size: 11 } },
          title: { display: true, text: "Weekly Volume (km)", color: CHART_MUTED, font: { size: 11, weight: "600" } },
        },
        ...(hasVertSeries ? {
          yVert: {
            position: "right",
            beginAtZero: true,
            grid: { drawOnChartArea: false },
            ticks: { color: CHART_INK, font: { family: CHART_FONT_MONO, size: 11 } },
            title: { display: true, text: "Weekly Vert (m)", color: CHART_INK, font: { size: 11, weight: "600" } },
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
      badgeEl.innerText = `${efTrend.trend} (${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%)`;
    } else {
      badgeEl.className = "badge blue";
      badgeEl.innerText = "Insufficient Data";
    }
  }
  if (sumEl && efTrend) {
    if (efTrend.available) {
      sumEl.innerHTML = `Early 45d Median EF: <strong>${efTrend.early_median_ef}</strong> (${efTrend.early_count} runs) &rarr; Recent 45d Median EF: <strong>${efTrend.recent_median_ef}</strong> (${efTrend.recent_count} runs) &bull; ${escHtml(efTrend.summary || "")}`;
    } else {
      sumEl.innerText = efTrend.summary || "Need steady Zone-2 runs across the 90-day window.";
    }
  }
  const efPts = (rawSeries || []).filter(d => d.efficiency_factor != null && Number(d.efficiency_factor) > 0);
  if (!efPts.length) {
    setChartVisibility("efChart", "efChartEmpty", false, "<strong>No Zone-2 Efficiency Factor samples yet</strong>Sync steady Zone-2 running data to chart aerobic efficiency over time.");
    return;
  }
  setChartVisibility("efChart", "efChartEmpty", true);
  const efCanvas = document.getElementById("efChart");
  if (!efCanvas) return;
  const efCtx = efCanvas.getContext("2d");
  if (state.efChart) state.efChart.destroy();
  const efGrad = makeVerticalGradient(efCtx, "rgba(141, 181, 168, 0.28)", "rgba(141, 181, 168, 0.02)");
  const efDatasets = [{
    label: "Aerobic Efficiency Factor (EF)",
    data: efPts.map(d => d.efficiency_factor),
    borderColor: "#8db5a8",
    backgroundColor: efGrad,
    fill: true,
    borderWidth: 2.2,
    tension: 0.25,
    pointRadius: 2.5,
    pointHoverRadius: 5,
  }];
  const hasHeatDiff = efPts.some(d => d.heat_adj_efficiency_factor != null && Math.abs(Number(d.heat_adj_efficiency_factor) - Number(d.efficiency_factor)) >= 0.005);
  if (hasHeatDiff) {
    efDatasets.push({
      label: "Heat-Adjusted EF",
      data: efPts.map(d => d.heat_adj_efficiency_factor ?? d.efficiency_factor),
      borderColor: "#d99b4e",
      backgroundColor: "transparent",
      fill: false,
      borderWidth: 1.8,
      borderDash: [5, 4],
      tension: 0.25,
      pointRadius: 2,
      pointHoverRadius: 4,
    });
  }
  state.efChart = new Chart(efCtx, {
    type: "line",
    data: {
      labels: efPts.map(d => d.date.slice(5)),
      datasets: efDatasets,
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top", align: "start", labels: { color: CHART_INK, usePointStyle: true, boxWidth: 8, font: { size: 11, weight: "600" } } },
        tooltip: {
          ...SHARED_TOOLTIP,
          callbacks: {
            title: (items) => (items && items.length && efPts[items[0].dataIndex]) ? efPts[items[0].dataIndex].date : "",
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: CHART_MUTED, maxTicksLimit: 8, font: { size: 11 } } },
        y: { grid: { color: CHART_GRID }, ticks: { color: CHART_MUTED, font: { family: CHART_FONT_MONO, size: 11 } }, title: { display: true, text: "Efficiency Factor", color: CHART_MUTED, font: { size: 11, weight: "600" } } },
      },
    },
  });
}
