import { escHtml } from "./state.js";
import { infoTip } from "./glossary.js";

const MOBILE_BREAKPOINT = 560;
const SVG_DIMS = {
  desktop: { width: 760, curveH: 196, trackH: 104, padL: 48, padR: 14, ticks: [0, 3, 6, 9, 12, 15, 18, 21, 23] },
  mobile: { width: 410, curveH: 194, trackH: 108, padL: 42, padR: 14, ticks: [0, 6, 12, 18, 23] },
};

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
  if (t === "EXTREME" || (!t && s < 42)) return { tier: "EXTREME", hex: "#ff5a1f", color: "var(--s-accent)", cls: "extreme" };
  if (t === "TOUGH" || (!t && s < 62)) return { tier: "TOUGH", hex: "#d6a554", color: "var(--s-long)", cls: "tough" };
  if (t === "GOOD" || (!t && s < 80)) return { tier: "GOOD", hex: "#9ab8a0", color: "var(--s-good, #9ab8a0)", cls: "good" };
  return { tier: "GREAT", hex: "#7eb588", color: "var(--s-done)", cls: "great" };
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

function buildMainCurveSvg(curve, selectedSlot, dims, isMob) {
  const { width, curveH: height, padL, padR, ticks } = dims;
  const padT = 30;
  const padB = 30;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const baseY = padT + plotH;
  const slotStep = plotW / 23;
  const xOf = (h) => padL + (h / 23) * plotW;
  const yOf = (sc) => padT + (1 - Math.max(0, Math.min(100, sc)) / 100) * plotH;

  const defs = `
    <defs>
      <pattern id="sw-wx-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <line x1="0" y1="0" x2="0" y2="6" stroke="#ff5a1f" stroke-width="1.3" stroke-opacity="0.34" />
      </pattern>
      <linearGradient id="sw-wx-area-grad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#7eb588" stop-opacity="0.32" />
        <stop offset="48%" stop-color="#d6a554" stop-opacity="0.16" />
        <stop offset="100%" stop-color="#ff5a1f" stop-opacity="0.03" />
      </linearGradient>
    </defs>
  `;

  const nightSvg = `
    <rect x="${padL}" y="${padT}" width="${Math.max(0, xOf(curve.sunrise_hour) - padL).toFixed(1)}" height="${plotH}" fill="#080b09" fill-opacity="0.45" />
    <rect x="${xOf(curve.sunset_hour).toFixed(1)}" y="${padT}" width="${Math.max(0, (width - padR) - xOf(curve.sunset_hour)).toFixed(1)}" height="${plotH}" fill="#080b09" fill-opacity="0.45" />
  `;

  const extremeRects = [];
  const extremeGroups = groupContiguous(curve.slots, s => s.is_extreme);
  for (const s of curve.slots) {
    if (!s.is_extreme) continue;
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx;
    extremeRects.push(`<rect x="${rx.toFixed(1)}" y="${padT}" width="${rw.toFixed(1)}" height="${plotH}" fill="url(#sw-wx-hatch)" />`);
    if (!isMob) {
      const tag = extremeRailTag(s);
      extremeRects.push(
        `<rect x="${rx.toFixed(1)}" y="${padT - 18}" width="${rw.toFixed(1)}" height="14" fill="rgba(255,90,31,0.22)" stroke="#ff5a1f" stroke-width="0.9" />`
        + `<text x="${(rx + rw / 2).toFixed(1)}" y="${padT - 8}" text-anchor="middle" font-size="8.5" font-family="var(--font-mono)" font-weight="700" fill="#ff9d7a">${tag}</text>`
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
        `<rect x="${rx.toFixed(1)}" y="${padT - 18}" width="${rw.toFixed(1)}" height="14" fill="rgba(255,90,31,0.22)" stroke="#ff5a1f" stroke-width="0.9" />`
        + (rw >= 14 ? `<text x="${(rx + rw / 2).toFixed(1)}" y="${padT - 8}" text-anchor="middle" font-size="7.5" font-family="var(--font-mono)" font-weight="700" fill="#ff9d7a">${label}</text>` : "")
      );
    }
  }

  const bands = [
    { y: yOf(80), label: "GREAT", col: "#7eb588" },
    { y: yOf(62), label: "GOOD", col: "#9ab8a0" },
    { y: yOf(42), label: "TOUGH", col: "#d6a554" },
  ];
  const guidesSvg = bands.map(b =>
    `<line x1="${padL}" y1="${b.y.toFixed(1)}" x2="${width - padR}" y2="${b.y.toFixed(1)}" stroke="#243027" stroke-width="1" stroke-dasharray="3 3" />`
    + `<text x="${padL - 7}" y="${(b.y + 3.5).toFixed(1)}" text-anchor="end" font-size="9.5" font-family="var(--font-mono)" font-weight="700" fill="${b.col}">${b.label}</text>`
  ).join("")
    + `<text x="${padL - 7}" y="${(baseY - 4).toFixed(1)}" text-anchor="end" font-size="9.5" font-family="var(--font-mono)" font-weight="700" fill="#ff5a1f">EXTRM</text>`;

  const slots = curve.slots;
  const areaPts = [
    `${xOf(slots[0].hour).toFixed(1)},${baseY}`,
    ...slots.map(s => `${xOf(s.hour).toFixed(1)},${yOf(s.score).toFixed(1)}`),
    `${xOf(slots[slots.length - 1].hour).toFixed(1)},${baseY}`,
  ].join(" ");

  const segsSvg = [];
  for (let i = 0; i < slots.length - 1; i++) {
    const a = slots[i];
    const b = slots[i + 1];
    const avg = (a.score + b.score) / 2;
    segsSvg.push(
      `<line x1="${xOf(a.hour).toFixed(1)}" y1="${yOf(a.score).toFixed(1)}" x2="${xOf(b.hour).toFixed(1)}" y2="${yOf(b.score).toFixed(1)}" stroke="${tierMeta(avg).hex}" stroke-width="2.4" stroke-linecap="square" />`
    );
  }

  const nowX = xOf(curve.now_hour);
  const nowPillX = Math.max(padL, Math.min(width - padR - 32, nowX - 16));
  const nowGuideSvg = `
    <line x1="${nowX.toFixed(1)}" y1="${padT}" x2="${nowX.toFixed(1)}" y2="${baseY}" stroke="#eef0ea" stroke-width="1.2" stroke-dasharray="2 2" opacity="0.7" />
    <rect x="${nowPillX.toFixed(1)}" y="${baseY + 2}" width="32" height="12" fill="#eef0ea" />
    <text x="${(nowPillX + 16).toFixed(1)}" y="${baseY + 11}" text-anchor="middle" font-size="8.5" font-family="var(--font-mono)" font-weight="800" fill="#0f1411">NOW</text>
  `;

  const selTm = tierMeta(selectedSlot.score, selectedSlot.tier);
  const selX = xOf(selectedSlot.hour);
  const selY = yOf(selectedSlot.score);
  const selCursorSvg = `
    <line x1="${selX.toFixed(1)}" y1="${padT}" x2="${selX.toFixed(1)}" y2="${baseY}" stroke="${selTm.hex}" stroke-width="1.6" opacity="0.9" />
    <circle cx="${selX.toFixed(1)}" cy="${selY.toFixed(1)}" r="8" fill="none" stroke="${selTm.hex}" stroke-width="1.2" opacity="0.55" />
  `;

  const nodesSvg = slots.map(s => {
    const isSel = s.hour === selectedSlot.hour;
    const isBest = curve.best_slot && s.hour === curve.best_slot.hour;
    const r = isSel ? 5.2 : (isBest ? 4.3 : (s.is_extreme ? 3.5 : 2.6));
    const stroke = isSel ? "#eef0ea" : "#0f1411";
    const fill = tierMeta(s.score, s.tier).hex;
    return `<circle cx="${xOf(s.hour).toFixed(1)}" cy="${yOf(s.score).toFixed(1)}" r="${r}" fill="${fill}" stroke="${stroke}" stroke-width="${isSel ? 2 : 1.2}" />`;
  }).join("");

  let bestCalloutSvg = "";
  if (curve.best_slot) {
    const bestX = xOf(curve.best_slot.hour);
    const rawBestY = yOf(curve.best_slot.score);
    const bestLabel = `★ ${curve.best_slot.score} BEST (${curve.best_slot.hour_fmt})`;
    const pillW = 114;
    const pillX = Math.max(padL + 2, Math.min(width - padR - pillW - 2, bestX - pillW / 2));
    const pillY = rawBestY < padT + 26 ? rawBestY + 10 : rawBestY - 24;
    bestCalloutSvg = `
      <rect x="${pillX.toFixed(1)}" y="${pillY.toFixed(1)}" width="${pillW}" height="16" fill="#0f1411" fill-opacity="0.92" stroke="#7eb588" stroke-width="0.9" />
      <text x="${(pillX + pillW / 2).toFixed(1)}" y="${(pillY + 11.2).toFixed(1)}" text-anchor="middle" font-size="9.2" font-family="var(--font-mono)" font-weight="800" fill="#7eb588">${escHtml(bestLabel)}</text>
    `;
  }

  const xAxisSvg = `
    <line x1="${padL}" y1="${baseY}" x2="${width - padR}" y2="${baseY}" stroke="#eef0ea" stroke-width="1" />
    ${ticks.map(h => {
      const tx = xOf(h);
      const skipLbl = Math.abs(h - curve.now_hour) <= 0.6;
      const lbl = h === 0 ? "00:00" : (h === 23 ? "23:00" : `${String(h).padStart(2, "0")}h`);
      return `<line x1="${tx.toFixed(1)}" y1="${baseY}" x2="${tx.toFixed(1)}" y2="${baseY + 4}" stroke="#8b978a" stroke-width="1" />`
        + (skipLbl ? "" : `<text x="${tx.toFixed(1)}" y="${height - 6}" text-anchor="middle" font-size="9.5" font-family="var(--font-mono)" fill="#8b978a">${lbl}</text>`);
    }).join("")}
  `;

  const hitRects = slots.map(s => {
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx;
    return `<rect class="sw-wx-hit" data-wx-hour="${s.hour}" x="${rx.toFixed(1)}" y="0" width="${rw.toFixed(1)}" height="${height}" fill="transparent"><title>${escHtml(`${s.hour_fmt} · ${s.score}/100 ${s.tier}`)}</title></rect>`;
  }).join("");

  return `
    <svg class="sw-wx-svg" data-wx-scrub-svg viewBox="0 0 ${width} ${height}" role="img" aria-label="24-hour running weather score curve">
      ${defs}
      ${nightSvg}
      ${extremeRects.join("")}
      ${guidesSvg}
      <polygon points="${areaPts}" fill="url(#sw-wx-area-grad)" />
      ${segsSvg.join("")}
      ${nowGuideSvg}
      ${selCursorSvg}
      ${nodesSvg}
      ${bestCalloutSvg}
      ${xAxisSvg}
      ${hitRects}
    </svg>
  `;
}

function buildSyncTracksSvg(curve, selectedSlot, dims) {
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
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx - 1;
    const barW = Math.max(2, rw);
    if (!s.is_rainy && s.precip_prob < 35) {
      return `<rect x="${rx.toFixed(1)}" y="${t1Base - 2}" width="${barW.toFixed(1)}" height="2" fill="#1d2620" />`;
    }
    const bh = Math.max(5, Math.min(t1H, (s.precip_mm / maxMm) * t1H * 0.85 + (s.precip_prob / 100) * 8));
    const fill = s.is_extreme_rain ? "#ff5a1f" : "#58a6d8";
    return `<rect x="${rx.toFixed(1)}" y="${(t1Base - bh).toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${fill}" fill-opacity="${s.is_extreme_rain ? "0.72" : "0.52"}" />`
      + (s.is_extreme_rain ? `<text x="${(rx + barW / 2).toFixed(1)}" y="${t1Top + 8}" text-anchor="middle" font-size="8" font-family="var(--font-mono)" font-weight="800" fill="#eef0ea">!</text>` : "");
  }).join("");

  const t2Top = 60;
  const t2H = 30;
  const t2Base = t2Top + t2H;
  const windBars = curve.slots.map(s => {
    const cx = xOf(s.hour);
    const rx = Math.max(padL, cx - slotStep / 2);
    const rw = Math.min(width - padR, cx + slotStep / 2) - rx - 1;
    const barW = Math.max(2, rw);
    const bh = Math.max(3, Math.min(t2H, (s.wind_gust_kph / 70) * t2H));
    const col = s.is_extreme_wind ? "#ff5a1f" : (s.is_strong_wind ? "#d6a554" : "#6b7d70");
    const sunOp = Math.min(0.95, s.shortwave_radiation_wm2 / 950);
    return (sunOp > 0.08 ? `<rect x="${rx.toFixed(1)}" y="${t2Top - 5}" width="${barW.toFixed(1)}" height="3" fill="#e6b85c" fill-opacity="${sunOp.toFixed(2)}" />` : "")
      + `<rect x="${rx.toFixed(1)}" y="${(t2Base - bh).toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${col}" fill-opacity="${s.is_extreme_wind ? "0.8" : "0.45"}" />`;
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
      <text x="${padL - 7}" y="${t1Top + 18}" text-anchor="end" font-size="9.5" font-family="var(--font-mono)" font-weight="700" fill="#58a6d8">RAIN</text>
      <line x1="${padL}" y1="${t1Base}" x2="${width - padR}" y2="${t1Base}" stroke="#27332a" stroke-width="1" />
      ${rainBars}

      <text x="${padL - 7}" y="${t2Top + 14}" text-anchor="end" font-size="9.5" font-family="var(--font-mono)" font-weight="700" fill="#ccd2c7">WIND</text>
      <text x="${padL - 7}" y="${t2Top + 24}" text-anchor="end" font-size="8.5" font-family="var(--font-mono)" fill="#e6b85c">+SUN</text>
      <line x1="${padL}" y1="${t2Base}" x2="${width - padR}" y2="${t2Base}" stroke="#27332a" stroke-width="1" />
      ${windBars}

      <line x1="${nowX.toFixed(1)}" y1="4" x2="${nowX.toFixed(1)}" y2="${t2Base}" stroke="#eef0ea" stroke-width="1" stroke-dasharray="2 2" opacity="0.6" />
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
        <span class="sw-kicker">WEATHER &amp; RUNABILITY &middot; OFF</span>
        <span class="kpi-sub">Enable Open-Meteo weather in 06 System for 24-hour runability grading, rain windows, and live WBGT.</span>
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
