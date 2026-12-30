import { escHtml } from "./state.js";
import { infoTip } from "./glossary.js";

const MOBILE_BREAKPOINT = 560;
const SVG_DIMS = {
  desktop: { width: 760, curveH: 236, trackH: 104, padL: 48, padR: 14, ticks: [0, 3, 6, 9, 12, 15, 18, 21, 23] },
  mobile: { width: 410, curveH: 218, trackH: 108, padL: 42, padR: 14, ticks: [0, 6, 12, 18, 23] },
};

function readWxTheme() {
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
    panel2: tok("--s-panel-2", "#111a14"),
    ink: tok("--s-ink", "#efede4"),
    inkSoft: tok("--s-ink-soft", "#cfd8ce"),
    muted: tok("--s-muted", "#a6b7aa"),
    line: tok("--s-line", "#304437"),
    lineSoft: tok("--s-line-soft", "#223228"),
    accent: tok("--s-accent", "#e2934b"),
    great: tok("--s-done", "#5cc9a7"),
    good: tok("--s-good", "#84cf90"),
    tough: tok("--s-long", "#f2c652"),
    extreme: tok("--s-extreme", "#db5e52"),
    rain: tok("--s-rain", "#66b8f0"),
    sun: tok("--s-sun", "#f5d46b"),
    wind: tok("--s-wind", "#a8bcb0"),
  };
}

const PENALTY_CAPS = { wbgt: 55, sun: 15, wind: 32, rain: 45 };
const EXTREME_FLAG_ORDER = ["STORM", "EXTREME RAIN", "EXTREME WIND", "EXTREME HEAT", "EXTREME COLD"];

const viewState = {
  curve: null,
  selectedHour: null,
  isDragging: false,
  boundEl: null,
  windowBound: false,
  resizeBound: false,
  lastIsMobile: false,
};

function isMobileViewport() {
  return typeof window !== "undefined" && window.innerWidth < MOBILE_BREAKPOINT;
}

function num(val, fallback = 0) {
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

function optNum(val) {
  if (val == null || val === "") return null;
  const n = Number(val);
  return Number.isFinite(n) ? n : null;
}

function fmtHour(h) {
  const clamped = Math.max(0, Math.min(23, Math.round(num(h, 0))));
  return `${String(clamped).padStart(2, "0")}:00`;
}

function fmtSpan(startHour, endHour) {
  const endDisp = endHour >= 23 ? "24:00" : fmtHour(endHour + 1);
  return `${fmtHour(startHour)}–${endDisp}`;
}

function tierMeta(score, tierOverride) {
  const s = Math.max(0, Math.min(100, Math.round(num(score, 0))));
  const t = String(tierOverride || "").toUpperCase();
  const th = readWxTheme();
  if (t === "EXTREME" || (!t && s < 42)) return { tier: "EXTREME", hex: th.extreme, color: "var(--s-extreme, var(--s-accent))", cls: "extreme" };
  if (t === "TOUGH" || (!t && s < 62)) return { tier: "TOUGH", hex: th.tough, color: "var(--s-long)", cls: "tough" };
  if (t === "GOOD" || (!t && s < 80)) return { tier: "GOOD", hex: th.good, color: "var(--s-good)", cls: "good" };
  return { tier: "GREAT", hex: th.great, color: "var(--s-done)", cls: "great" };
}

function inferSunLabel(radWm2, uvIndex) {
  if (radWm2 >= 750 || (uvIndex != null && uvIndex >= 8)) return "INTENSE";
  if (radWm2 >= 450 || (uvIndex != null && uvIndex >= 5)) return "HIGH";
  if (radWm2 >= 180) return "MODERATE";
  if (radWm2 > 15) return "LOW";
  return "DARK";
}

function fallbackGradeSlot(raw) {
  const tempC = num(raw.temp_c, 15);
  const wbgtC = num(raw.wbgt_c, tempC);
  const radWm2 = Math.max(0, num(raw.shortwave_radiation_wm2, 0));
  const uvIndex = optNum(raw.uv_index);
  const windKph = Math.max(0, num(raw.wind_kph, 0));
  const gustKph = Math.max(windKph, num(raw.wind_gust_kph, windKph));
  const precipMm = Math.max(0, num(raw.precip_mm, 0));
  const precipProb = Math.max(0, Math.min(100, num(raw.precip_prob, 0)));
  const wmo = Math.round(num(raw.weather_code, 0));

  let penWbgt = 0;
  if (wbgtC > 15.0) {
    const rawPen = (Math.min(wbgtC, 18.3) - 15.0) * 2.4
      + Math.max(0, Math.min(wbgtC, 22.3) - 18.3) * 3.5
      + Math.max(0, Math.min(wbgtC, 25.5) - 22.3) * 5.0
      + Math.max(0, wbgtC - 25.5) * 5.8;
    penWbgt = Math.min(PENALTY_CAPS.wbgt, Math.round(rawPen));
  } else if (tempC < 6.0) {
    penWbgt = Math.min(22, Math.round((6.0 - tempC) * 1.8));
  }

  let penSun = 0;
  if (radWm2 >= 250 || (uvIndex != null && uvIndex >= 4.0)) {
    penSun = Math.min(PENALTY_CAPS.sun, Math.round(Math.max(0, (radWm2 - 220) / 55) + Math.max(0, ((uvIndex ?? 0) - 4.0) * 0.9)));
  }

  const effWind = Math.max(windKph, gustKph * 0.68);
  const penWind = effWind > 14 ? Math.min(PENALTY_CAPS.wind, Math.round((effWind - 14) * 0.95)) : 0;

  const isRainy = Boolean(raw.is_rainy) || precipMm >= 0.5 || precipProb >= 60;
  const isExtremeWind = Boolean(raw.is_extreme_wind) || windKph >= 38 || gustKph >= 55;
  const isExtremeRain = Boolean(raw.is_extreme_rain) || precipMm >= 2.5 || (precipProb >= 80 && precipMm >= 1.0) || wmo >= 95;
  const isExtremeHeat = wbgtC >= 27.5;
  const isExtremeCold = tempC <= -10.0;

  let penRain = 0;
  if (isExtremeRain) {
    penRain = Math.min(PENALTY_CAPS.rain, Math.round(28 + precipMm * 3.0 + (wmo >= 95 ? 8 : 0)));
  } else if (isRainy) {
    penRain = Math.min(22, Math.round(7 + precipMm * 7.5 + Math.max(0, precipProb - 50) * 0.12));
  } else if (precipProb >= 35 || precipMm >= 0.2) {
    penRain = Math.round(2 + precipMm * 5 + Math.max(0, precipProb - 30) * 0.08);
  }

  const flags = [];
  if (isExtremeRain) flags.push(wmo >= 95 ? "STORM" : "EXTREME RAIN");
  if (isExtremeWind) flags.push("EXTREME WIND");
  if (isExtremeHeat) flags.push("EXTREME HEAT");
  if (isExtremeCold) flags.push("EXTREME COLD");

  let score = Math.max(5, Math.min(100, 100 - penWbgt - penSun - penWind - penRain));
  if (flags.length >= 2) score = Math.min(score, 26);
  else if (flags.length === 1) score = Math.min(score, 41);

  const tm = tierMeta(score);
  const sunLabel = inferSunLabel(radWm2, uvIndex);
  const summaryParts = [];
  if (isExtremeRain) summaryParts.push(wmo >= 95 ? "Thunderstorm" : "Heavy downpour");
  else if (isRainy) summaryParts.push("Rain");
  if (isExtremeWind) summaryParts.push(gustKph >= 55 && windKph < 38 ? "Extreme gusts" : "Extreme wind");
  else if (raw.is_strong_wind || windKph >= 28 || gustKph >= 40) summaryParts.push("Strong wind");
  if (isExtremeHeat) summaryParts.push("Extreme heat");
  else if (wbgtC >= 22.3) summaryParts.push("Hot");
  else if (wbgtC >= 18.3) summaryParts.push("Warm");
  else if (isExtremeCold) summaryParts.push("Extreme cold");
  else if (tempC < 6.0) summaryParts.push("Cold");
  else summaryParts.push("Cool");
  if (sunLabel === "INTENSE") summaryParts.push("Intense sun");
  else if (sunLabel === "HIGH") summaryParts.push("Strong sun");

  const penalties = { wbgt: penWbgt, sun: penSun, wind: penWind, rain: penRain };
  const subscores = Object.fromEntries(
    Object.entries(PENALTY_CAPS).map(([k, cap]) => [k, Math.max(0, Math.min(100, Math.round(100 * (1 - penalties[k] / cap))))])
  );

  return {
    score,
    tier: tm.tier,
    penalties,
    subscores,
    sun_label: sunLabel,
    is_extreme_wind: isExtremeWind,
    is_extreme_rain: isExtremeRain,
    is_extreme_heat: isExtremeHeat,
    is_extreme_cold: isExtremeCold,
    is_extreme: flags.length > 0,
    extreme_flags: flags,
    summary_text: summaryParts.join(" · "),
  };
}

function normalizeSlot(raw) {
  const hour = Math.max(0, Math.min(23, Math.round(num(raw.hour, 0))));
  const baseGrade = raw.grade && typeof raw.grade === "object" ? raw.grade : fallbackGradeSlot(raw);
  const penalties = {
    wbgt: Math.round(num(baseGrade.penalties?.wbgt, 0)),
    sun: Math.round(num(baseGrade.penalties?.sun, 0)),
    wind: Math.round(num(baseGrade.penalties?.wind, 0)),
    rain: Math.round(num(baseGrade.penalties?.rain, 0)),
  };
  const subscores = {
    wbgt: Math.max(0, Math.min(100, Math.round(num(baseGrade.subscores?.wbgt, 100 - (penalties.wbgt / PENALTY_CAPS.wbgt) * 100)))),
    sun: Math.max(0, Math.min(100, Math.round(num(baseGrade.subscores?.sun, 100 - (penalties.sun / PENALTY_CAPS.sun) * 100)))),
    wind: Math.max(0, Math.min(100, Math.round(num(baseGrade.subscores?.wind, 100 - (penalties.wind / PENALTY_CAPS.wind) * 100)))),
    rain: Math.max(0, Math.min(100, Math.round(num(baseGrade.subscores?.rain, 100 - (penalties.rain / PENALTY_CAPS.rain) * 100)))),
  };
  const flags = Array.isArray(raw.extreme_flags)
    ? raw.extreme_flags.map(String)
    : (Array.isArray(baseGrade.extreme_flags) ? baseGrade.extreme_flags.map(String) : []);
  const score = Math.max(0, Math.min(100, Math.round(num(raw.score ?? baseGrade.score, 0))));
  const tier = String(raw.tier || baseGrade.tier || tierMeta(score).tier).toUpperCase();
  const radWm2 = Math.max(0, num(raw.shortwave_radiation_wm2, 0));
  const uvIndex = optNum(raw.uv_index);
  const tempC = num(raw.temp_c, 0);
  const dewC = num(raw.dew_point_c, 0);
  const wbgtC = raw.wbgt_c != null ? num(raw.wbgt_c, tempC) : tempC;
  const windKph = Math.max(0, num(raw.wind_kph, 0));
  const gustKph = Math.max(windKph, num(raw.wind_gust_kph, windKph));
  const precipMm = Math.max(0, num(raw.precip_mm, 0));
  const precipProb = Math.max(0, Math.min(100, Math.round(num(raw.precip_prob, 0))));
  const wmo = Math.round(num(raw.weather_code, 0));

  const isExtremeRain = Boolean(raw.is_extreme_rain ?? baseGrade.is_extreme_rain);
  const isExtremeWind = Boolean(raw.is_extreme_wind ?? baseGrade.is_extreme_wind);
  const isExtremeHeat = Boolean(baseGrade.is_extreme_heat || flags.includes("EXTREME HEAT"));
  const isExtremeCold = Boolean(baseGrade.is_extreme_cold || flags.includes("EXTREME COLD"));
  const isExtreme = Boolean(raw.is_extreme ?? baseGrade.is_extreme ?? flags.length > 0);
  const isRainy = Boolean(raw.is_rainy || precipMm >= 0.5 || precipProb >= 60);
  const isStrongWind = Boolean(raw.is_strong_wind || windKph >= 28 || gustKph >= 40);

  return {
    hour,
    hour_fmt: raw.hour_fmt || fmtHour(hour),
    time_fmt: raw.time_fmt || raw.hour_fmt || fmtHour(hour),
    temp_c: tempC,
    dew_point_c: dewC,
    wbgt_c: wbgtC,
    wbgt_band: String(raw.wbgt_band || raw.level || "GREEN").toUpperCase(),
    wbgt_variant: String(raw.wbgt_variant || (radWm2 > 10 ? "solar" : "shade")),
    shortwave_radiation_wm2: radWm2,
    uv_index: uvIndex,
    wind_kph: windKph,
    wind_gust_kph: gustKph,
    precip_mm: precipMm,
    precip_prob: precipProb,
    weather_code: wmo,
    pace_penalty_pct: num(raw.pace_penalty_pct, 0),
    force_hr_fallback: Boolean(raw.force_hr_fallback),
    is_rainy: isRainy,
    is_strong_wind: isStrongWind,
    is_extreme_rain: isExtremeRain,
    is_extreme_wind: isExtremeWind,
    is_extreme_heat: isExtremeHeat,
    is_extreme_cold: isExtremeCold,
    is_extreme: isExtreme,
    extreme_flags: flags,
    sun_label: String(raw.sun_label || baseGrade.sun_label || inferSunLabel(radWm2, uvIndex)).toUpperCase(),
    score,
    tier,
    penalties,
    subscores,
    summary_text: String(baseGrade.summary_text || ""),
  };
}

function groupContiguous(slots, pred) {
  const groups = [];
  for (const s of slots) {
    if (!pred(s)) continue;
    const prev = groups[groups.length - 1];
    if (prev && s.hour === prev[prev.length - 1].hour + 1) prev.push(s);
    else groups.push([s]);
  }
  return groups;
}

function pickBest(pool, fallback) {
  const candidates = pool.length ? pool : fallback;
  if (!candidates.length) return null;
  return candidates.reduce((best, s) => {
    if (s.score !== best.score) return s.score > best.score ? s : best;
    if (s.pace_penalty_pct !== best.pace_penalty_pct) return s.pace_penalty_pct < best.pace_penalty_pct ? s : best;
    if (s.wbgt_c !== best.wbgt_c) return s.wbgt_c < best.wbgt_c ? s : best;
    return s.hour < best.hour ? s : best;
  }, candidates[0]);
}

function normalizeDayCurve(weatherInfo) {
  if (!weatherInfo || typeof weatherInfo !== "object") return null;

  const dc = weatherInfo.day_curve;
  const hw = weatherInfo.heat_window || weatherInfo.morning_window;
  const rawSlots = (dc && Array.isArray(dc.slots) && dc.slots.length)
    ? dc.slots
    : ((hw && Array.isArray(hw.slots) && hw.slots.length) ? hw.slots : null);
  if (!rawSlots) return null;

  const slots = rawSlots.map(normalizeSlot).sort((a, b) => a.hour - b.hour);
  const slotByHour = new Map(slots.map(s => [s.hour, s]));

  const rainPeriods = (dc && Array.isArray(dc.rain_periods))
    ? dc.rain_periods.map(p => ({
        start_hour: Math.round(num(p.start_hour, 0)),
        end_hour: Math.round(num(p.end_hour, p.start_hour)),
        span_fmt: p.span_fmt || fmtSpan(num(p.start_hour, 0), num(p.end_hour, p.start_hour)),
        peak_mm: num(p.peak_mm, 0),
        max_prob: Math.round(num(p.max_prob, 0)),
        is_extreme: Boolean(p.is_extreme),
        severity: String(p.severity || (p.is_extreme ? "EXTREME" : "RAIN")).toUpperCase(),
      }))
    : groupContiguous(slots, s => s.is_rainy).map(run => {
        const hasStorm = run.some(s => s.is_extreme_rain && s.weather_code >= 95);
        const hasExt = run.some(s => s.is_extreme_rain);
        const sev = hasStorm ? "STORM" : (hasExt ? "EXTREME" : "RAIN");
        return {
          start_hour: run[0].hour,
          end_hour: run[run.length - 1].hour,
          span_fmt: fmtSpan(run[0].hour, run[run.length - 1].hour),
          peak_mm: Math.max(...run.map(s => s.precip_mm)),
          max_prob: Math.max(...run.map(s => s.precip_prob)),
          is_extreme: sev !== "RAIN",
          severity: sev,
        };
      });

  const extremePeriods = (dc && Array.isArray(dc.extreme_periods))
    ? dc.extreme_periods.map(p => ({
        start_hour: Math.round(num(p.start_hour, 0)),
        end_hour: Math.round(num(p.end_hour, p.start_hour)),
        span_fmt: p.span_fmt || fmtSpan(num(p.start_hour, 0), num(p.end_hour, p.start_hour)),
        flags: Array.isArray(p.flags) ? p.flags.map(String) : [],
        min_score: Math.round(num(p.min_score, 0)),
      }))
    : groupContiguous(slots, s => s.is_extreme).map(run => {
        const present = new Set(run.flatMap(s => s.extreme_flags));
        const ordered = EXTREME_FLAG_ORDER.filter(f => present.has(f));
        return {
          start_hour: run[0].hour,
          end_hour: run[run.length - 1].hour,
          span_fmt: fmtSpan(run[0].hour, run[run.length - 1].hour),
          flags: ordered.length ? ordered : Array.from(present),
          min_score: Math.min(...run.map(s => s.score)),
        };
      });

  const fallbackCurrentRaw = (dc && dc.current) || weatherInfo.current || null;
  const fallbackNowHour = Math.max(0, Math.min(23, Math.round(num(
    dc?.now_hour ?? fallbackCurrentRaw?.hour ?? weatherInfo.forecast_hour ?? slots[0].hour,
    slots[0].hour
  ))));
  const nowTimeFmt = String(dc?.now_time_fmt || fallbackCurrentRaw?.time_fmt || fmtHour(fallbackNowHour));
  const current = fallbackCurrentRaw
    ? { ...normalizeSlot(fallbackCurrentRaw), hour: fallbackNowHour, time_fmt: nowTimeFmt }
    : { ...(slotByHour.get(fallbackNowHour) || slots[0]), hour: fallbackNowHour, time_fmt: nowTimeFmt };

  const litHours = slots.filter(s => s.shortwave_radiation_wm2 > 10).map(s => s.hour);
  const sunriseHour = Math.max(0, Math.min(23, Math.round(num(dc?.sunrise_hour ?? litHours[0] ?? 6, 6))));
  const sunsetHour = Math.max(0, Math.min(23, Math.round(num(dc?.sunset_hour ?? litHours[litHours.length - 1] ?? 19, 19))));

  const bestSlot = (dc?.best_slot && dc.best_slot.hour != null)
    ? normalizeSlot(dc.best_slot)
    : pickBest(slots.filter(s => s.hour >= 5 && s.hour <= 21), slots);
  const bestAm = (dc?.best_am && dc.best_am.hour != null)
    ? normalizeSlot(dc.best_am)
    : pickBest(slots.filter(s => s.hour >= 5 && s.hour <= 10), [bestSlot]);
  const bestPm = (dc?.best_pm && dc.best_pm.hour != null)
    ? normalizeSlot(dc.best_pm)
    : pickBest(slots.filter(s => s.hour >= 16 && s.hour <= 21), [bestSlot]);

  let rainNowNote = dc?.rain_now_note ? String(dc.rain_now_note) : "";
  if (!rainNowNote) {
    const activeRain = rainPeriods.find(p => fallbackNowHour >= p.start_hour && fallbackNowHour <= p.end_hour);
    const nextRain = rainPeriods.find(p => p.start_hour > fallbackNowHour);
    if (activeRain) {
      rainNowNote = activeRain.is_extreme
        ? `Heavy rain / storm now until ~${activeRain.end_hour >= 23 ? "24:00" : fmtHour(activeRain.end_hour + 1)}`
        : `Raining now (${current.precip_mm.toFixed(1)} mm/h) until ~${activeRain.end_hour >= 23 ? "24:00" : fmtHour(activeRain.end_hour + 1)}`;
    } else if (nextRain) {
      const label = nextRain.severity === "STORM" ? "Storm" : (nextRain.severity === "EXTREME" ? "Heavy rain" : "Rain");
      rainNowNote = `${label} starts at ${fmtHour(nextRain.start_hour)} (in ~${nextRain.start_hour - fallbackNowHour}h)`;
    } else {
      rainNowNote = "Dry for the rest of today";
    }
  }

  return {
    date: String(dc?.date || ""),
    location: String(dc?.location || weatherInfo.location || ""),
    now_hour: fallbackNowHour,
    now_time_fmt: nowTimeFmt,
    sunrise_hour: sunriseHour,
    sunset_hour: sunsetHour,
    current,
    slots,
    slotByHour,
    rain_periods: rainPeriods,
    extreme_periods: extremePeriods,
    rain_now_note: rainNowNote,
    best_slot: bestSlot,
    best_am: bestAm,
    best_pm: bestPm,
  };
}

function extremeRailTag(slot) {
  if (slot.is_extreme_rain && slot.is_extreme_wind) return "W+R";
  if (slot.is_extreme_rain) return slot.weather_code >= 95 ? "STM" : "RN!";
  if (slot.is_extreme_wind) return "WND";
  if (slot.is_extreme_heat) return "HT!";
  return "CLD";
}

function renderPeriodChips(curve, kind) {
  if (kind === "rain") {
    if (!curve.rain_periods.length) {
      return `<span class="sw-wx-chip clear">DRY ALL DAY &middot; 0.0 mm</span>`;
    }
    return curve.rain_periods.map(p => {
      const label = p.severity === "STORM" ? "STORM" : (p.is_extreme ? "HEAVY" : "RAIN");
      return `<button type="button" class="sw-wx-chip ${p.is_extreme ? "extreme" : "rain"}" data-wx-jump="${p.start_hour}">
        <span>${label} ${escHtml(p.span_fmt)}</span>
        <span class="sw-wx-chip-sub">${p.peak_mm.toFixed(1)}mm &middot; ${p.max_prob}%</span>
      </button>`;
    }).join("");
  }
  if (!curve.extreme_periods.length) {
    return `<span class="sw-wx-chip clear">NO EXTREME WIND OR RAIN SLOTS</span>`;
  }
  return curve.extreme_periods.map(p => {
    const flagsTxt = p.flags.length ? p.flags.join(" + ") : "EXTREME";
    return `<button type="button" class="sw-wx-chip extreme" data-wx-jump="${p.start_hour}">
      <span>! ${escHtml(p.span_fmt)}</span>
      <span class="sw-wx-chip-sub">${escHtml(flagsTxt)}</span>
    </button>`;
  }).join("");
}

function smoothTerrainPath(pts) {
  if (!pts.length) return "";
  if (pts.length === 1) return `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const p3 = pts[Math.min(pts.length - 1, i + 2)];
    const c1x = p1.x + (p2.x - p0.x) / 6;
    const c1y = p1.y + (p2.y - p0.y) / 6;
    const c2x = p2.x - (p3.x - p1.x) / 6;
    const c2y = p2.y - (p3.y - p1.y) / 6;
    d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }
  return d;
}

function skyColorForSlot(s, sr, ss) {
  if (s.hour < sr - 0.5 || s.hour > ss + 0.5) return "#09130f";
  if (Math.abs(s.hour - sr) <= 0.9 || Math.abs(s.hour - ss) <= 0.9) return "#2d3b2d";
  if (s.is_extreme_rain || s.is_heavy_rain_or_storm) return "#1b2e3d";
  if (s.is_rainy) return "#1d353e";
  if (s.is_extreme_heat || s.wbgt_c >= 26) return "#4f3222";
  if (s.wbgt_c >= 21) return "#3d3b24";
  return "#1a3629";
}

function earthColorForSlot(s) {
  if (s.is_extreme_rain || s.is_heavy_rain_or_storm) return "#21445c";
  if (s.is_extreme_heat || s.wbgt_c >= 26) return "#6b2f24";
  if (s.tier === "TOUGH") return "#574423";
  if (s.is_rainy) return "#203d47";
  if (s.tier === "GOOD") return "#254935";
  return "#1b3d2d";
}

function buildMainCurveSvg(curve, selectedSlot, dims, isMob) {
  const th = readWxTheme();
  const { width, curveH: height, padL, padR, ticks } = dims;
  const padT = 34;
  const padB = 30;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const baseY = padT + plotH;
  const slotStep = plotW / 23;
  const xOf = (h) => padL + (h / 23) * plotW;
  const yOf = (sc) => padT + 14 + (1 - Math.max(0, Math.min(100, sc)) / 100) * (plotH - 14);

  const slots = curve.slots;
  const sr = num(curve.sunrise_hour, 6);
  const ss = num(curve.sunset_hour, 20);
  const pts = slots.map(s => ({ x: xOf(s.hour), y: yOf(s.score), s }));

  // Dynamic 24-hour sky & terrain biome gradients driven by live slot data
  const skyStops = slots.map(s =>
    `<stop offset="${((s.hour / 23) * 100).toFixed(1)}%" stop-color="${skyColorForSlot(s, sr, ss)}" />`
  ).join("");
  const earthStops = slots.map(s =>
    `<stop offset="${((s.hour / 23) * 100).toFixed(1)}%" stop-color="${earthColorForSlot(s)}" />`
  ).join("");

  const clipId = isMob ? "sw-wx-clip-m" : "sw-wx-clip-d";
  const defs = `
    <defs>
      <clipPath id="${clipId}">
        <rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" rx="8" />
      </clipPath>
      <linearGradient id="sw-wx-sky-grad" x1="0" y1="0" x2="1" y2="0">${skyStops}</linearGradient>
      <linearGradient id="sw-wx-earth-grad" x1="0" y1="0" x2="1" y2="0">${earthStops}</linearGradient>
      <linearGradient id="sw-wx-earth-shade" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#ffffff" stop-opacity="0.06" />
        <stop offset="100%" stop-color="#08100c" stop-opacity="0.58" />
      </linearGradient>
      <pattern id="sw-wx-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <line x1="0" y1="0" x2="0" y2="6" stroke="${th.extreme}" stroke-width="1.2" stroke-opacity="0.30" />
      </pattern>
    </defs>
  `;

  // Night stars + delicate crescent moon in dark sky regions
  const stars = [];
  const starSeeds = [[0.04, 0.14], [0.09, 0.28], [0.15, 0.12], [0.21, 0.24], [0.89, 0.15], [0.94, 0.26], [0.97, 0.12]];
  for (const [fx, fy] of starSeeds) {
    const h = fx * 23;
    if (h < sr - 0.3 || h > ss + 0.3) {
      stars.push(`<circle cx="${(padL + fx * plotW).toFixed(1)}" cy="${(padT + fy * plotH * 0.55).toFixed(1)}" r="${fx > 0.5 ? 1.1 : 1.0}" fill="${th.ink}" opacity="0.55" />`);
    }
  }
  const moonX = sr >= 2.5 ? xOf(Math.max(1, sr * 0.42)) : xOf(22);
  const moonY = padT + 18;
  const crescentMoon = `
    <g opacity="0.72">
      <circle cx="${moonX.toFixed(1)}" cy="${moonY.toFixed(1)}" r="5.5" fill="${th.inkSoft}" />
      <circle cx="${(moonX + 2.4).toFixed(1)}" cy="${(moonY - 1.2).toFixed(1)}" r="5.0" fill="#09130f" />
    </g>
  `;

  // Solar arc + glowing sun positioned at peak solar radiation hour
  const srX = xOf(sr);
  const ssX = xOf(ss);
  const peakSolarSlot = slots.reduce((best, s) =>
    (s.shortwave_radiation_wm2 > best.shortwave_radiation_wm2 ? s : best), slots[Math.min(12, slots.length - 1)]
  );
  const sunX = peakSolarSlot.shortwave_radiation_wm2 > 60 ? xOf(peakSolarSlot.hour) : xOf((sr + ss) / 2);
  const sunY = padT + 20;
  const sunIntense = peakSolarSlot.shortwave_radiation_wm2 >= 500 || (peakSolarSlot.uv_index != null && peakSolarSlot.uv_index >= 6);
  const sunRays = sunIntense
    ? [0, 45, 90, 135, 180, 225, 270, 315].map(deg => {
        const rad = deg * Math.PI / 180;
        return `<line x1="${(sunX + Math.cos(rad) * 10).toFixed(1)}" y1="${(sunY + Math.sin(rad) * 10).toFixed(1)}" x2="${(sunX + Math.cos(rad) * 15).toFixed(1)}" y2="${(sunY + Math.sin(rad) * 15).toFixed(1)}" stroke="${th.sun}" stroke-width="1.2" stroke-linecap="round" opacity="0.7" />`;
      }).join("")
    : "";
  const solarSkySvg = `
    <path d="M ${srX.toFixed(1)} ${(baseY - 4).toFixed(1)} Q ${((srX + ssX) / 2).toFixed(1)} ${(padT - 8).toFixed(1)} ${ssX.toFixed(1)} ${(baseY - 4).toFixed(1)}" fill="none" stroke="${th.sun}" stroke-width="1.15" stroke-dasharray="3 5" opacity="0.34" />
    ${peakSolarSlot.shortwave_radiation_wm2 > 40 ? `
      <circle cx="${sunX.toFixed(1)}" cy="${sunY.toFixed(1)}" r="${sunIntense ? 24 : 16}" fill="${th.sun}" opacity="0.14" />
      <circle cx="${sunX.toFixed(1)}" cy="${sunY.toFixed(1)}" r="${sunIntense ? 13 : 9}" fill="${th.sun}" opacity="0.24" />
      <circle cx="${sunX.toFixed(1)}" cy="${sunY.toFixed(1)}" r="${sunIntense ? 7.2 : 5.5}" fill="${th.sun}" opacity="0.92" />
      ${sunRays}
    ` : ""}
  `;

  // Distant hazy alpine mountain range silhouette behind the runability ridge
  const farPeaks = [];
  const farSteps = 10;
  for (let i = 0; i <= farSteps; i++) {
    const fx = padL + (i / farSteps) * plotW;
    const fy = padT + plotH * (0.48 + 0.14 * Math.sin(i * 1.45 + 0.6) + 0.08 * Math.cos(i * 2.7));
    farPeaks.push(`${fx.toFixed(1)},${fy.toFixed(1)}`);
  }
  const distantMtnSvg = `<polygon points="${padL},${baseY} ${farPeaks.join(" ")} ${width - padR},${baseY}" fill="#142b1f" opacity="0.45" />`;

  // Heat-haze mirage shimmer waves rising above hot canyon hours
  const heatWavesSvg = slots.filter(s => s.is_extreme_heat || s.wbgt_c >= 23.5).map((s, idx) => {
    const hx = xOf(s.hour);
    const hy = yOf(s.score);
    const topH = Math.max(padT + 22, hy - 26);
    const amp = s.is_extreme_heat ? 3.2 : 2.0;
    const d = `M ${hx.toFixed(1)} ${(hy - 4).toFixed(1)} Q ${(hx - amp).toFixed(1)} ${(hy - 11).toFixed(1)} ${hx.toFixed(1)} ${(hy - 17).toFixed(1)} T ${hx.toFixed(1)} ${topH.toFixed(1)}`;
    return `<path d="${d}" fill="none" stroke="${s.is_extreme_heat ? th.extreme : th.tough}" stroke-width="1.2" opacity="${idx % 2 === 0 ? 0.55 : 0.38}" stroke-linecap="round" />`;
  }).join("");

  // Sweeping curved wind streamlines over breezy/windy hours
  const windGroups = groupContiguous(slots, s => s.is_strong_wind || s.is_extreme_wind || s.wind_kph >= 18);
  const windSvg = windGroups.map(run => {
    const x1 = xOf(run[0].hour) - 8;
    const x2 = xOf(run[run.length - 1].hour) + 8;
    const midY = Math.min(...run.map(s => yOf(s.score))) - 18;
    const wy = Math.max(padT + 24, midY);
    const isExt = run.some(s => s.is_extreme_wind);
    const col = isExt ? th.extreme : th.wind;
    return `
      <path d="M ${x1.toFixed(1)} ${wy.toFixed(1)} C ${(x1 + (x2 - x1) * 0.35).toFixed(1)} ${(wy - 7).toFixed(1)}, ${(x1 + (x2 - x1) * 0.65).toFixed(1)} ${(wy + 6).toFixed(1)}, ${x2.toFixed(1)} ${(wy - 2).toFixed(1)}" fill="none" stroke="${col}" stroke-width="${isExt ? 1.8 : 1.3}" stroke-linecap="round" opacity="0.65" />
      <path d="M ${(x1 + 10).toFixed(1)} ${(wy + 8).toFixed(1)} C ${(x1 + (x2 - x1) * 0.4).toFixed(1)} ${(wy + 3).toFixed(1)}, ${(x1 + (x2 - x1) * 0.7).toFixed(1)} ${(wy + 12).toFixed(1)}, ${(x2 - 6).toFixed(1)} ${(wy + 6).toFixed(1)}" fill="none" stroke="${col}" stroke-width="1.05" stroke-dasharray="6 4" stroke-linecap="round" opacity="0.45" />
    `;
  }).join("");

  // Layered volumetric storm clouds + wind-tilted rain curtains + ground splash ripples
  const rainGroups = groupContiguous(slots, s => s.is_rainy || s.precip_mm >= 0.2 || s.precip_prob >= 55);
  const rainCloudsSvg = rainGroups.map(run => {
    const rx1 = Math.max(padL + 6, xOf(run[0].hour) - slotStep * 0.55);
    const rx2 = Math.min(width - padR - 6, xOf(run[run.length - 1].hour) + slotStep * 0.55);
    const cx = (rx1 + rx2) / 2;
    const cw = Math.max(28, rx2 - rx1);
    const cy = padT + 17;
    const isStorm = run.some(s => s.is_extreme_rain || s.is_heavy_rain_or_storm || s.weather_code >= 95);
    const hasLightning = run.some(s => s.weather_code >= 95);
    const cDark = isStorm ? "#2c4150" : "#3a5159";
    const cLight = isStorm ? "#456377" : "#56747e";

    let streaks = "";
    for (const s of run) {
      const sx = xOf(s.hour);
      const sy = yOf(s.score);
      const tilt = Math.min(14, (s.wind_kph / 35) * 11);
      const count = (s.is_extreme_rain || s.precip_mm >= 3.0) ? 4 : (s.precip_mm >= 1.0 ? 3 : 2);
      for (let k = 0; k < count; k++) {
        const dx = (k - (count - 1) / 2) * (isMob ? 4.2 : 6.2);
        const startX = sx + dx;
        const endX = startX - tilt;
        const col = s.is_extreme_rain ? th.rain : th.rain;
        streaks += `<line x1="${startX.toFixed(1)}" y1="${(cy + 8).toFixed(1)}" x2="${endX.toFixed(1)}" y2="${(sy - 2).toFixed(1)}" stroke="${col}" stroke-width="${s.is_extreme_rain ? 1.7 : 1.25}" stroke-dasharray="${s.is_extreme_rain ? "5 3" : "3 4"}" opacity="${s.is_extreme_rain ? 0.88 : 0.62}" />`;
      }
      if (s.is_extreme_rain || s.precip_mm >= 2.0) {
        // Subtle water splash V-arcs right on the terrain contour
        streaks += `<path d="M ${(sx - 5).toFixed(1)} ${(sy - 4).toFixed(1)} L ${(sx - 2).toFixed(1)} ${(sy - 1).toFixed(1)} M ${(sx + 5).toFixed(1)} ${(sy - 4).toFixed(1)} L ${(sx + 2).toFixed(1)} ${(sy - 1).toFixed(1)}" stroke="${th.rain}" stroke-width="1.2" stroke-linecap="round" opacity="0.82" />`;
      }
    }

    const bolt = hasLightning
      ? `<polygon points="${(cx + 2).toFixed(1)},${(cy + 7).toFixed(1)} ${(cx - 4).toFixed(1)},${(cy + 19).toFixed(1)} ${(cx + 1).toFixed(1)},${(cy + 19).toFixed(1)} ${(cx - 3).toFixed(1)},${(cy + 30).toFixed(1)} ${(cx + 6).toFixed(1)},${(cy + 16).toFixed(1)} ${(cx + 1).toFixed(1)},${(cy + 16).toFixed(1)}" fill="${th.sun}" opacity="0.92" />`
      : "";

    return `
      <g>
        ${streaks}
        <ellipse cx="${cx.toFixed(1)}" cy="${(cy + 2).toFixed(1)}" rx="${(cw * 0.54).toFixed(1)}" ry="9" fill="${cDark}" opacity="0.92" />
        <ellipse cx="${(cx - cw * 0.24).toFixed(1)}" cy="${(cy - 3).toFixed(1)}" rx="${Math.max(12, cw * 0.30).toFixed(1)}" ry="8.5" fill="${cLight}" opacity="0.88" />
        <ellipse cx="${(cx + cw * 0.20).toFixed(1)}" cy="${(cy - 4).toFixed(1)}" rx="${Math.max(11, cw * 0.26).toFixed(1)}" ry="8" fill="${cLight}" opacity="0.84" />
        <ellipse cx="${cx.toFixed(1)}" cy="${(cy - 6).toFixed(1)}" rx="${Math.max(10, cw * 0.24).toFixed(1)}" ry="7" fill="#6f909e" opacity="0.45" />
        ${bolt}
      </g>
    `;
  }).join("");

  // Extreme rail tags above the plot
  const extremeRects = [];
  const extremeGroups = groupContiguous(slots, s => s.is_extreme);
  for (const s of slots) {
    if (!s.is_extreme) continue;
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx;
    extremeRects.push(`<rect x="${rx.toFixed(1)}" y="${padT}" width="${rw.toFixed(1)}" height="${plotH}" fill="url(#sw-wx-hatch)" />`);
    if (!isMob) {
      const tag = extremeRailTag(s);
      extremeRects.push(
        `<rect x="${rx.toFixed(1)}" y="${padT - 19}" width="${rw.toFixed(1)}" height="14" rx="3" fill="${th.extreme}" fill-opacity="0.22" stroke="${th.extreme}" stroke-width="0.9" />`
        + `<text x="${(rx + rw / 2).toFixed(1)}" y="${padT - 9}" text-anchor="middle" font-size="8.2" font-family="var(--font-mono)" font-weight="700" fill="${th.ink}">${tag}</text>`
      );
    }
  }
  if (isMob) {
    for (const run of extremeGroups) {
      const rx = Math.max(padL, xOf(run[0].hour) - slotStep / 2);
      const rw = Math.min(width - padR, xOf(run[run.length - 1].hour) + slotStep / 2) - rx;
      const tags = Array.from(new Set(run.map(extremeRailTag)));
      const label = tags.length > 1 ? (tags.includes("W+R") ? "W+R" : `${tags[0]}+`) : tags[0];
      extremeRects.push(
        `<rect x="${rx.toFixed(1)}" y="${padT - 19}" width="${rw.toFixed(1)}" height="14" rx="3" fill="${th.extreme}" fill-opacity="0.22" stroke="${th.extreme}" stroke-width="0.9" />`
        + (rw >= 14 ? `<text x="${(rx + rw / 2).toFixed(1)}" y="${padT - 9}" text-anchor="middle" font-size="7.5" font-family="var(--font-mono)" font-weight="700" fill="${th.ink}">${label}</text>` : "")
      );
    }
  }

  // Smooth Catmull-Rom terrain silhouette + geological strata + varied organic conifers on GREAT/GOOD meadows
  const ridgePath = smoothTerrainPath(pts);
  const terrainFillPath = `${ridgePath} L ${pts[pts.length - 1].x.toFixed(1)} ${baseY} L ${pts[0].x.toFixed(1)} ${baseY} Z`;
  const strata1 = smoothTerrainPath(pts.map(p => ({ x: p.x, y: p.y + (baseY - p.y) * 0.34 })));
  const strata2 = smoothTerrainPath(pts.map(p => ({ x: p.x, y: p.y + (baseY - p.y) * 0.66 })));

  // Varied, non-uniform miniature pine clusters perched organically along high GREAT/GOOD ridge plateaus
  const treeHeights = [14, 9, 17, 11, 13, 8, 16, 10];
  const ridgeTreesSvg = pts.map((p, i) => {
    if ((p.s.tier !== "GREAT" && p.s.tier !== "GOOD") || p.s.is_rainy || i === 0 || i === pts.length - 1) return "";
    // Organic clusters with natural clearings (skip some indices asymmetrically)
    if (i % 5 === 2 || i % 7 === 0) return "";
    const h = treeHeights[i % treeHeights.length] * (isMob ? 0.78 : 1);
    const w = h * 0.42;
    const tx = p.x + ((i % 3) - 1) * 2.5;
    const ty = p.y + 0.5;
    const col = p.s.tier === "GREAT" ? th.great : th.good;
    return `<g fill="${col}" opacity="${p.s.tier === "GREAT" ? 0.78 : 0.55}">
      <polygon points="${tx.toFixed(1)},${(ty - h).toFixed(1)} ${(tx - w * 0.62).toFixed(1)},${(ty - h * 0.42).toFixed(1)} ${(tx + w * 0.62).toFixed(1)},${(ty - h * 0.42).toFixed(1)}" />
      <polygon points="${tx.toFixed(1)},${(ty - h * 0.68).toFixed(1)} ${(tx - w).toFixed(1)},${ty.toFixed(1)} ${(tx + w).toFixed(1)},${ty.toFixed(1)}" />
    </g>`;
  }).join("");

  // Segmented CVD-safe ridge rim stroke for crisp exact tier reading
  const segsSvg = [];
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const p3 = pts[Math.min(pts.length - 1, i + 2)];
    const avg = (p1.s.score + p2.s.score) / 2;
    const c1x = p1.x + (p2.x - p0.x) / 6;
    const c1y = p1.y + (p2.y - p0.y) / 6;
    const c2x = p2.x - (p3.x - p1.x) / 6;
    const c2y = p2.y - (p3.y - p1.y) / 6;
    segsSvg.push(
      `<path d="M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}" fill="none" stroke="${tierMeta(avg).hex}" stroke-width="2.6" stroke-linecap="round" />`
    );
  }

  // Left-axis tier reference bands
  const bands = [
    { y: yOf(80), label: "GREAT", col: th.great },
    { y: yOf(62), label: "GOOD", col: th.good },
    { y: yOf(42), label: "TOUGH", col: th.tough },
  ];
  const guidesSvg = bands.map(b =>
    `<line x1="${padL}" y1="${b.y.toFixed(1)}" x2="${width - padR}" y2="${b.y.toFixed(1)}" stroke="${th.line}" stroke-width="0.9" stroke-dasharray="3 4" opacity="0.55" />`
    + `<text x="${padL - 7}" y="${(b.y + 3.5).toFixed(1)}" text-anchor="end" font-size="9" font-family="var(--font-mono)" font-weight="700" fill="${b.col}">${b.label}</text>`
  ).join("")
    + `<text x="${padL - 7}" y="${(baseY - 4).toFixed(1)}" text-anchor="end" font-size="9" font-family="var(--font-mono)" font-weight="700" fill="${th.extreme}">EXTRM</text>`;

  // NOW plumb line & pill
  const nowX = xOf(curve.now_hour);
  const nowPillX = Math.max(padL, Math.min(width - padR - 34, nowX - 17));
  const nowGuideSvg = `
    <line x1="${nowX.toFixed(1)}" y1="${padT}" x2="${nowX.toFixed(1)}" y2="${baseY}" stroke="${th.ink}" stroke-width="1.2" stroke-dasharray="2 3" opacity="0.65" />
    <rect x="${nowPillX.toFixed(1)}" y="${baseY + 2}" width="34" height="13" rx="6.5" fill="${th.ink}" />
    <text x="${(nowPillX + 17).toFixed(1)}" y="${baseY + 11.2}" text-anchor="middle" font-size="8.2" font-family="var(--font-mono)" font-weight="800" fill="${th.bg}">NOW</text>
  `;

  // Glowing faceted trail-blaze marker at selected hour
  const selTm = tierMeta(selectedSlot.score, selectedSlot.tier);
  const selX = xOf(selectedSlot.hour);
  const selY = yOf(selectedSlot.score);
  const selCursorSvg = `
    <line x1="${selX.toFixed(1)}" y1="${padT}" x2="${selX.toFixed(1)}" y2="${baseY}" stroke="${th.accent}" stroke-width="1.6" stroke-dasharray="3 2" opacity="0.92" />
    <circle cx="${selX.toFixed(1)}" cy="${selY.toFixed(1)}" r="10.5" fill="${selTm.hex}" fill-opacity="0.22" />
    <polygon points="${selX.toFixed(1)},${(selY - 7.5).toFixed(1)} ${(selX + 6.5).toFixed(1)},${selY.toFixed(1)} ${selX.toFixed(1)},${(selY + 7.5).toFixed(1)} ${(selX - 6.5).toFixed(1)},${selY.toFixed(1)}" fill="${selTm.hex}" stroke="${th.bg}" stroke-width="2" />
  `;

  // Best-slot starlight pill
  let bestCalloutSvg = "";
  if (curve.best_slot) {
    const bestX = xOf(curve.best_slot.hour);
    const rawBestY = yOf(curve.best_slot.score);
    const bestLabel = `★ ${curve.best_slot.score} BEST (${curve.best_slot.hour_fmt})`;
    const pillW = 118;
    const pillX = Math.max(padL + 4, Math.min(width - padR - pillW - 4, bestX - pillW / 2));
    const pillY = rawBestY < padT + 30 ? rawBestY + 12 : rawBestY - 26;
    bestCalloutSvg = `
      <rect x="${pillX.toFixed(1)}" y="${pillY.toFixed(1)}" width="${pillW}" height="17" rx="8.5" fill="${th.bg}" fill-opacity="0.92" stroke="${th.great}" stroke-width="1" />
      <text x="${(pillX + pillW / 2).toFixed(1)}" y="${(pillY + 11.8).toFixed(1)}" text-anchor="middle" font-size="9" font-family="var(--font-mono)" font-weight="700" fill="${th.great}">${escHtml(bestLabel)}</text>
    `;
  }

  // X-axis ticks + sunrise/sunset cues
  const xAxisSvg = `
    <line x1="${padL}" y1="${baseY}" x2="${width - padR}" y2="${baseY}" stroke="${th.line}" stroke-width="1" />
    ${ticks.map(h => {
      const tx = xOf(h);
      const skipLbl = Math.abs(h - curve.now_hour) <= 0.6;
      const lbl = h === 0 ? "00:00" : (h === 23 ? "23:00" : `${String(h).padStart(2, "0")}h`);
      return `<line x1="${tx.toFixed(1)}" y1="${baseY}" x2="${tx.toFixed(1)}" y2="${baseY + 4}" stroke="${th.muted}" stroke-width="1" />`
        + (skipLbl ? "" : `<text x="${tx.toFixed(1)}" y="${height - 6}" text-anchor="middle" font-size="9.5" font-family="var(--font-mono)" fill="${th.muted}">${lbl}</text>`);
    }).join("")}
  `;

  // 24 interactive hit columns
  const hitRects = slots.map(s => {
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx;
    return `<rect class="sw-wx-hit" data-wx-hour="${s.hour}" x="${rx.toFixed(1)}" y="0" width="${rw.toFixed(1)}" height="${height}" fill="transparent"><title>${escHtml(`${s.hour_fmt} · ${s.score}/100 ${s.tier}`)}</title></rect>`;
  }).join("");

  return `
    <svg class="sw-wx-svg" data-wx-scrub-svg viewBox="0 0 ${width} ${height}" role="img" aria-label="24-hour running weather score curve">
      ${defs}
      <g clip-path="url(#${clipId})">
        <rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="url(#sw-wx-sky-grad)" />
        ${stars.join("")}
        ${crescentMoon}
        ${solarSkySvg}
        ${distantMtnSvg}
        ${windSvg}
        ${heatWavesSvg}
        <path d="${terrainFillPath}" fill="url(#sw-wx-earth-grad)" />
        <path d="${terrainFillPath}" fill="url(#sw-wx-earth-shade)" />
        <path d="${strata1}" fill="none" stroke="${th.ink}" stroke-opacity="0.14" stroke-width="1" />
        <path d="${strata2}" fill="none" stroke="${th.ink}" stroke-opacity="0.09" stroke-width="1" />
        ${ridgeTreesSvg}
        ${rainCloudsSvg}
      </g>
      <rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" rx="8" fill="none" stroke="${th.line}" stroke-width="1" />
      ${extremeRects.join("")}
      ${guidesSvg}
      ${segsSvg.join("")}
      ${nowGuideSvg}
      ${selCursorSvg}
      ${bestCalloutSvg}
      ${xAxisSvg}
      ${hitRects}
    </svg>
  `;
}

function buildSyncTracksSvg(curve, selectedSlot, dims) {
  const th = readWxTheme();
  const { width, trackH: height, padL, padR } = dims;
  const plotW = width - padL - padR;
  const slotStep = plotW / 23;
  const xOf = (h) => padL + (h / 23) * plotW;

  const t1Top = 14;
  const t1H = 30;
  const t1Base = t1Top + t1H;
  const maxMm = Math.max(3.5, ...curve.slots.map(s => s.precip_mm));
  const rainBars = curve.slots.map(s => {
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx - 1.5;
    const barW = Math.max(2.5, rw);
    if (!s.is_rainy && s.precip_prob < 35) {
      return `<rect x="${rx.toFixed(1)}" y="${t1Base - 2}" width="${barW.toFixed(1)}" height="2" rx="1" fill="${th.lineSoft}" />`;
    }
    const bh = Math.max(5, Math.min(t1H, (s.precip_mm / maxMm) * t1H * 0.85 + (s.precip_prob / 100) * 8));
    const fill = s.is_extreme_rain ? th.extreme : th.rain;
    return `<rect x="${rx.toFixed(1)}" y="${(t1Base - bh).toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${fill}" fill-opacity="${s.is_extreme_rain ? "0.82" : "0.68"}" />`
      + (s.is_extreme_rain ? `<text x="${(rx + barW / 2).toFixed(1)}" y="${t1Top + 8}" text-anchor="middle" font-size="8" font-family="var(--font-mono)" font-weight="800" fill="${th.ink}">!</text>` : "");
  }).join("");

  const t2Top = 60;
  const t2H = 30;
  const t2Base = t2Top + t2H;
  const windBars = curve.slots.map(s => {
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx - 1.5;
    const barW = Math.max(2.5, rw);
    const bh = Math.max(3, Math.min(t2H, (s.wind_gust_kph / 70) * t2H));
    const col = s.is_extreme_wind ? th.extreme : (s.is_strong_wind ? th.tough : th.wind);
    const sunOp = Math.min(0.95, s.shortwave_radiation_wm2 / 950);
    return (sunOp > 0.08 ? `<rect x="${rx.toFixed(1)}" y="${t2Top - 5}" width="${barW.toFixed(1)}" height="3" rx="1.5" fill="${th.sun}" fill-opacity="${sunOp.toFixed(2)}" />` : "")
      + `<rect x="${rx.toFixed(1)}" y="${(t2Base - bh).toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="2.5" fill="${col}" fill-opacity="${s.is_extreme_wind ? "0.85" : "0.52"}" />`;
  }).join("");

  const nowX = xOf(curve.now_hour);
  const selX = xOf(selectedSlot.hour);
  const hitRects = curve.slots.map(s => {
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx;
    return `<rect class="sw-wx-hit" data-wx-hour="${s.hour}" x="${rx.toFixed(1)}" y="0" width="${rw.toFixed(1)}" height="${height}" fill="transparent" />`;
  }).join("");

  return `
    <svg class="sw-wx-svg" data-wx-scrub-svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Synchronized rain periods and wind/sun tracks">
      <text x="${padL - 7}" y="${t1Top + 18}" text-anchor="end" font-size="9.5" font-family="var(--font-mono)" font-weight="700" fill="${th.rain}">RAIN</text>
      <line x1="${padL}" y1="${t1Base}" x2="${width - padR}" y2="${t1Base}" stroke="${th.line}" stroke-width="1" />
      ${rainBars}

      <text x="${padL - 7}" y="${t2Top + 14}" text-anchor="end" font-size="9.5" font-family="var(--font-mono)" font-weight="700" fill="${th.inkSoft}">WIND</text>
      <text x="${padL - 7}" y="${t2Top + 24}" text-anchor="end" font-size="8.5" font-family="var(--font-mono)" fill="${th.sun}">+SUN</text>
      <line x1="${padL}" y1="${t2Base}" x2="${width - padR}" y2="${t2Base}" stroke="${th.line}" stroke-width="1" />
      ${windBars}

      <line x1="${nowX.toFixed(1)}" y1="4" x2="${nowX.toFixed(1)}" y2="${t2Base}" stroke="${th.ink}" stroke-width="1" stroke-dasharray="2 3" opacity="0.55" />
      <line x1="${selX.toFixed(1)}" y1="4" x2="${selX.toFixed(1)}" y2="${t2Base}" stroke="${tierMeta(selectedSlot.score, selectedSlot.tier).hex}" stroke-width="1.6" />
      ${hitRects}
    </svg>
  `;
}

function renderFactorBars(slot) {
  const sunDetail = slot.uv_index != null
    ? `${Math.round(slot.shortwave_radiation_wm2)} W/m² · UV ${slot.uv_index.toFixed(0)}`
    : `${Math.round(slot.shortwave_radiation_wm2)} W/m²`;
  const items = [
    { key: "WBGT", pen: slot.penalties.wbgt, sub: slot.subscores.wbgt, detail: `${slot.wbgt_c.toFixed(1)}°C ${slot.wbgt_variant}` },
    { key: "SUN", pen: slot.penalties.sun, sub: slot.subscores.sun, detail: sunDetail },
    { key: "WIND", pen: slot.penalties.wind, sub: slot.subscores.wind, detail: `${Math.round(slot.wind_kph)}/${Math.round(slot.wind_gust_kph)} km/h` },
    { key: "RAIN", pen: slot.penalties.rain, sub: slot.subscores.rain, detail: `${slot.precip_mm.toFixed(1)}mm · ${slot.precip_prob}%` },
  ];
  return `
    <div class="sw-wx-factor-list">
      ${items.map(it => {
        const col = it.sub >= 80 ? "var(--s-done)" : (it.sub >= 55 ? "var(--s-long)" : "var(--s-accent)");
        return `
          <div class="sw-wx-factor-item">
            <div class="sw-wx-factor-head mono">
              <span>${escHtml(it.key)} &middot; ${escHtml(it.detail)}</span>
              <strong style="color:${col};">${it.pen > 0 ? `-${it.pen}` : "0"}</strong>
            </div>
            <div class="sw-wx-factor-track">
              <div class="sw-wx-factor-fill" style="width:${it.sub}%;background:${col};"></div>
            </div>
          </div>
        `;
      }).join("")}
    </div>
  `;
}

function renderBand(el, focusSelector = null) {
  const curve = viewState.curve;
  if (!curve) {
    el.innerHTML = `
      <div class="sw-wx-off">
        <span class="sw-kicker">Weather &amp; Runability &middot; Off</span>
        <span class="kpi-sub">Enable Open-Meteo weather in System for 24-hour runability grading, rain windows, and live WBGT.</span>
      </div>
    `;
    return;
  }

  const isMob = isMobileViewport();
  viewState.lastIsMobile = isMob;
  const dims = isMob ? SVG_DIMS.mobile : SVG_DIMS.desktop;
  const now = curve.current;
  const nowTm = tierMeta(now.score, now.tier);
  const sel = curve.slotByHour.get(viewState.selectedHour) || now;
  const selTm = tierMeta(sel.score, sel.tier);
  const isNow = sel.hour === curve.now_hour;
  const sunSub = sel.uv_index != null
    ? `${Math.round(sel.shortwave_radiation_wm2)} W/m² · UV ${sel.uv_index.toFixed(1)}`
    : `${Math.round(sel.shortwave_radiation_wm2)} W/m²`;
  const headingTxt = curve.location
    ? `SCORE THROUGH THE DAY · ${curve.location}`
    : "SCORE THROUGH THE DAY";

  el.innerHTML = `
    <div class="sw-wx-now-bar">
      <div class="sw-wx-now-main">
        <span class="sw-wx-badge now">RIGHT NOW &middot; ${escHtml(curve.now_time_fmt)}</span>
        <span class="sw-wx-now-score disp" style="color:${nowTm.color};">${now.score}<span class="sw-wx-score-denom">/100</span></span>
        <span class="sw-wx-badge ${nowTm.cls}">${escHtml(nowTm.tier)}</span>
        ${now.extreme_flags.map(f => `<span class="sw-wx-badge extreme">! ${escHtml(f)}</span>`).join("")}
      </div>
      <div class="sw-wx-now-metrics mono">
        <span>WBGT <b>${now.wbgt_c.toFixed(1)}&deg;C</b></span>
        <span>TEMP <b>${now.temp_c.toFixed(1)}&deg;C</b></span>
        <span>RAIN <b style="color:${now.is_extreme_rain ? "var(--s-accent)" : (now.is_rainy ? "var(--s-rain)" : "var(--s-ink)")};">${now.precip_prob}% (${now.precip_mm.toFixed(1)}mm)</b></span>
        <span>WIND <b style="color:${now.is_extreme_wind ? "var(--s-accent)" : "var(--s-ink)"};">${Math.round(now.wind_kph)}/${Math.round(now.wind_gust_kph)} km/h</b></span>
        <span>SUN <b>${escHtml(now.sun_label)}</b></span>
      </div>
    </div>

    <div class="sw-wx-curve-wrap" tabindex="0" aria-label="24-hour weather runability curve. Use left and right arrow keys to step hours, N for now, B for best.">
      <div class="sw-wx-head">
        <div class="sw-wx-head-title">
          <span class="sw-kicker" style="color:var(--s-ink);">${escHtml(headingTxt)}</span>
          ${infoTip("weather_grade")}
          <span class="sw-wx-rain-note mono">${escHtml(curve.rain_now_note)}</span>
        </div>
        <div class="sw-wx-head-actions">
          <button type="button" class="sw-wx-btn ${isNow ? "is-active" : ""}" data-wx-jump="${curve.now_hour}">Now (${escHtml(curve.now_time_fmt)})</button>
          ${curve.best_am ? `<button type="button" class="sw-wx-btn ${sel.hour === curve.best_am.hour ? "is-active" : ""}" data-wx-jump="${curve.best_am.hour}">Best AM ${escHtml(curve.best_am.hour_fmt)}</button>` : ""}
          ${curve.best_pm ? `<button type="button" class="sw-wx-btn ${sel.hour === curve.best_pm.hour ? "is-active" : ""}" data-wx-jump="${curve.best_pm.hour}">Best PM ${escHtml(curve.best_pm.hour_fmt)}</button>` : ""}
        </div>
      </div>

      ${buildMainCurveSvg(curve, sel, dims, isMob)}
      <div class="sw-wx-tracks-wrap">
        ${buildSyncTracksSvg(curve, sel, dims)}
      </div>

      <div class="sw-wx-periods">
        <div class="sw-wx-period-strip">
          <span class="sw-wx-period-label">RAIN PERIODS</span>
          ${renderPeriodChips(curve, "rain")}
        </div>
        <div class="sw-wx-period-strip">
          <span class="sw-wx-period-label">EXTREME SLOTS</span>
          ${renderPeriodChips(curve, "extreme")}
        </div>
      </div>
    </div>

    <div class="sw-wx-inspect">
      <div class="sw-wx-inspect-head">
        <div class="sw-wx-inspect-title">
          <span class="sw-wx-inspect-num disp">${escHtml(sel.hour_fmt)}</span>
          <span class="sw-wx-inspect-num disp" style="color:${selTm.color};">${sel.score}</span>
          <span class="sw-wx-badge ${selTm.cls}">${escHtml(selTm.tier)}</span>
          ${isNow ? `<span class="sw-wx-badge now">LIVE NOW</span>` : ""}
          ${sel.extreme_flags.map(f => `<span class="sw-wx-badge extreme">EXTREME: ${escHtml(f)}</span>`).join("")}
        </div>
        <div class="sw-wx-inspect-summary mono">${escHtml(sel.summary_text)}</div>
      </div>

      <div class="sw-wx-metrics-5">
        <div class="sw-wx-m5-cell">
          <span class="sw-wx-kv-label">WBGT (${escHtml(sel.wbgt_variant)}) ${infoTip("wbgt")}</span>
          <span class="sw-wx-kv-val mono" style="color:${sel.wbgt_c >= 22.3 ? "var(--s-accent)" : "var(--s-ink)"};">${sel.wbgt_c.toFixed(1)}&deg;C</span>
          <span class="sw-wx-kv-sub mono">Air ${sel.temp_c.toFixed(1)}&deg;C &middot; Dew ${sel.dew_point_c.toFixed(1)}&deg;C</span>
        </div>
        <div class="sw-wx-m5-cell">
          <span class="sw-wx-kv-label">RAIN % &amp; RATE</span>
          <span class="sw-wx-kv-val mono" style="color:${sel.is_extreme_rain ? "var(--s-accent)" : (sel.is_rainy ? "var(--s-rain)" : "var(--s-ink)")};">${sel.precip_prob}% &middot; ${sel.precip_mm.toFixed(1)}mm</span>
          <span class="sw-wx-kv-sub mono">${sel.is_extreme_rain ? "Extreme rain/storm" : (sel.is_rainy ? "Wet roads" : "Dry slot")}</span>
        </div>
        <div class="sw-wx-m5-cell">
          <span class="sw-wx-kv-label">WIND / GUSTS</span>
          <span class="sw-wx-kv-val mono" style="color:${sel.is_extreme_wind ? "var(--s-accent)" : (sel.is_strong_wind ? "var(--s-long)" : "var(--s-ink)")};">${Math.round(sel.wind_kph)} / ${Math.round(sel.wind_gust_kph)}</span>
          <span class="sw-wx-kv-sub mono">km/h${sel.is_extreme_wind ? " · EXTREME" : (sel.is_strong_wind ? " · Strong" : "")}</span>
        </div>
        <div class="sw-wx-m5-cell">
          <span class="sw-wx-kv-label">SUN EXPOSURE</span>
          <span class="sw-wx-kv-val mono" style="color:${sel.sun_label === "INTENSE" ? "var(--s-sun)" : "var(--s-ink)"};">${escHtml(sel.sun_label)}</span>
          <span class="sw-wx-kv-sub mono">${escHtml(sunSub)}</span>
        </div>
        <div class="sw-wx-m5-cell">
          <span class="sw-wx-kv-label">PACE / HR TAX</span>
          <span class="sw-wx-kv-val mono" style="color:${sel.force_hr_fallback ? "var(--s-accent)" : "var(--s-ink)"};">${sel.force_hr_fallback ? "HR CAP" : `+${sel.pace_penalty_pct.toFixed(1)}%`}</span>
          <span class="sw-wx-kv-sub mono">${escHtml(sel.wbgt_band)} ACSM band</span>
        </div>
      </div>

      <div class="sw-wx-inspect-foot">
        ${renderFactorBars(sel)}
      </div>
    </div>
  `;

  if (focusSelector) {
    const target = el.querySelector(focusSelector);
    if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
  }
}

function pickHourFromClientX(svg, clientX) {
  const rect = svg.getBoundingClientRect();
  if (!rect.width) return viewState.selectedHour;
  const dims = isMobileViewport() ? SVG_DIMS.mobile : SVG_DIMS.desktop;
  const relX = ((clientX - rect.left) / rect.width) * dims.width;
  const ratio = Math.max(0, Math.min(1, (relX - dims.padL) / (dims.width - dims.padL - dims.padR)));
  const rawHour = Math.round(ratio * 23);
  const curve = viewState.curve;
  if (!curve || curve.slotByHour.has(rawHour)) return rawHour;
  return curve.slots.reduce((best, s) =>
    Math.abs(s.hour - rawHour) < Math.abs(best.hour - rawHour) ? s : best
  , curve.slots[0]).hour;
}

function selectHour(el, nextHour, focusSelector = null) {
  if (!viewState.curve || !Number.isFinite(nextHour)) return;
  const resolved = viewState.curve.slotByHour.has(nextHour)
    ? nextHour
    : viewState.curve.slots.reduce((best, s) =>
        Math.abs(s.hour - nextHour) < Math.abs(best.hour - nextHour) ? s : best
      , viewState.curve.slots[0]).hour;
  if (resolved === viewState.selectedHour) return;
  viewState.selectedHour = resolved;
  renderBand(el, focusSelector);
}

function bindListeners(el) {
  if (viewState.boundEl !== el) {
    viewState.boundEl = el;

    el.addEventListener("click", (ev) => {
      if (!viewState.curve) return;
      if (ev.target.closest(".info-tip-btn")) return;
      const jumpBtn = ev.target.closest("[data-wx-jump]");
      if (jumpBtn) {
        selectHour(el, Number(jumpBtn.getAttribute("data-wx-jump")));
        return;
      }
      const hitEl = ev.target.closest(".sw-wx-hit[data-wx-hour]");
      if (hitEl) {
        selectHour(el, Number(hitEl.getAttribute("data-wx-hour")));
      }
    });

    el.addEventListener("pointerdown", (ev) => {
      if (!viewState.curve || ev.button !== 0) return;
      if (ev.target.closest(".info-tip-btn")) return;
      const svg = ev.target.closest("[data-wx-scrub-svg]");
      if (!svg) return;
      viewState.isDragging = true;
      selectHour(el, pickHourFromClientX(svg, ev.clientX));
    });

    el.addEventListener("keydown", (ev) => {
      const curve = viewState.curve;
      if (!curve || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const tag = ev.target && ev.target.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;

      const focusKey = ev.target.closest && ev.target.closest(".sw-wx-curve-wrap")
        ? ".sw-wx-curve-wrap"
        : null;
      const hours = curve.slots.map(s => s.hour);
      const curIdx = Math.max(0, hours.indexOf(viewState.selectedHour));

      if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        selectHour(el, hours[Math.max(0, curIdx - 1)], focusKey);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        selectHour(el, hours[Math.min(hours.length - 1, curIdx + 1)], focusKey);
      } else if (ev.key.toLowerCase() === "n") {
        ev.preventDefault();
        selectHour(el, curve.now_hour, focusKey);
      } else if (ev.key.toLowerCase() === "b" && curve.best_slot) {
        ev.preventDefault();
        selectHour(el, curve.best_slot.hour, focusKey);
      }
    });
  }

  if (!viewState.windowBound && typeof window !== "undefined") {
    viewState.windowBound = true;
    window.addEventListener("pointermove", (ev) => {
      if (!viewState.isDragging || !viewState.curve || !viewState.boundEl) return;
      const svg = viewState.boundEl.querySelector("[data-wx-scrub-svg]");
      if (!svg) return;
      selectHour(viewState.boundEl, pickHourFromClientX(svg, ev.clientX));
    }, { passive: true });
    const stopDrag = () => { viewState.isDragging = false; };
    window.addEventListener("pointerup", stopDrag, { passive: true });
    window.addEventListener("pointercancel", stopDrag, { passive: true });
  }

  if (!viewState.resizeBound && typeof window !== "undefined") {
    viewState.resizeBound = true;
    window.addEventListener("resize", () => {
      if (!viewState.boundEl || !viewState.curve) return;
      const nextIsMob = isMobileViewport();
      if (nextIsMob !== viewState.lastIsMobile) {
        renderBand(viewState.boundEl);
      }
    }, { passive: true });
  }
}

export function renderTodayWeatherBand(weatherInfo) {
  const el = document.getElementById("todayWeatherBand");
  if (!el) return;
  const prevDate = viewState.curve ? viewState.curve.date : null;
  const curve = normalizeDayCurve(weatherInfo);
  viewState.curve = curve;

  if (!curve) {
    viewState.selectedHour = null;
  } else if (
    viewState.selectedHour == null
    || !curve.slotByHour.has(viewState.selectedHour)
    || (prevDate && curve.date && prevDate !== curve.date)
  ) {
    viewState.selectedHour = curve.now_hour;
  }

  bindListeners(el);
  renderBand(el);
}
