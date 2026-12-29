import { apiFetch } from "./api.js";
import { escHtml, localIsoDate, showToast, withBusyButton } from "./state.js";
import { infoTip } from "./glossary.js";

function _confBadgeClass(conf) {
  const c = String(conf || "").toUpperCase();
  if (c === "HIGH") return "green";
  if (c === "MEDIUM") return "amber";
  return "purple";
}

function _formatAgeBadge(ageDays, anchorDate) {
  if (ageDays == null) return "";
  const d = Number(ageDays);
  const dt = anchorDate ? ` (${escHtml(anchorDate)})` : "";
  return `${d}d ago${dt}`;
}

export function renderLabHrZonesSection(z, modality, stateVector, latestMetrics, systemInfo) {
  if (!z) return;
  const lt1Bpm = z.lt1_bpm ?? "-";
  const lt2Bpm = z.lt2_bpm ?? z.lthr_bpm ?? "-";
  const lt1Source = z.lt1_source || "AUTO";
  const lt2Source = z.lt2_source || z.lthr_source || "AUTO";
  const lt1Conf = z.lt1_confidence || "LOW";
  const lt2Conf = z.lt2_confidence || z.confidence || "LOW";
  const modelName = z.hr_zone_model || "EMPIRICAL_LT1_LT2";
  const hasIntervalsKey = !!(systemInfo && systemInfo.intervals_api_key_set);

  let lt1StatusChip = "";
  if (z.lt1_is_lower_bound) {
    lt1StatusChip = `<span class="badge amber" title="All recent qualifying steady runs drifted &lt;5% Pa:Hr; LT1 is at least this value">Lower Bound Verified</span>`;
  } else if (z.lt1_status === "BRACKETED") {
    lt1StatusChip = `<span class="badge green">Bracketed</span>`;
  } else if (z.lt1_status === "FORMAL_TEST" || z.lt1_status === "MANUAL") {
    lt1StatusChip = `<span class="badge blue">${escHtml(z.lt1_status)}</span>`;
  } else {
    lt1StatusChip = `<span class="badge purple">${escHtml(z.lt1_status || "COLD_START")}</span>`;
  }
  const lt2StaleChip = z.lt2_is_stale
    ? `<span class="badge amber" title="Peak anchor is over 90 days old">STALE (&gt;90d)</span>`
    : "";

  const paceSrcLabel = z.pace_zones_source === "EMPIRICAL_TWO_ANCHOR"
    ? "Empirical LT1 + 0.96× CS"
    : "CS/MLSS fallback";
  const domainsHtml = Array.isArray(z.domains) && z.domains.length
    ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;">
        ${z.domains.map(d => `
          <span class="badge ${d.domain === "D1" ? "green" : (d.domain === "D2" ? "amber" : "red")}" style="border:1px solid var(--s-line);padding:4px 8px;">
            <strong>${escHtml(d.domain)} ${escHtml(d.name)}</strong> (${escHtml(d.label)}) &middot; ${escHtml(d.hr_min)}&ndash;${escHtml(d.hr_max)} bpm &middot; ${escHtml(d.pace_fast)}&ndash;${escHtml(d.pace_slow)}/km
          </span>
        `).join("")}
      </div>`
    : "";

  const lthrSummaryEl = document.getElementById("lthrSummary");
  if (lthrSummaryEl) {
    lthrSummaryEl.innerHTML = `
      <h3>
        <span>LT1: ${escHtml(lt1Bpm)} bpm &middot; LT2 (LTHR): ${escHtml(lt2Bpm)} bpm</span>
        <span style="display:inline-flex;gap:6px;flex-wrap:wrap;align-items:center;">
          <span class="badge ${_confBadgeClass(lt1Conf)}" title="${escHtml(z.lt1_provenance || "")}">LT1: ${escHtml(lt1Source)} (${escHtml(lt1Conf)})</span>
          ${lt1StatusChip}
          <span class="badge ${_confBadgeClass(lt2Conf)}" title="${escHtml(z.lt2_provenance || "")}">LT2: ${escHtml(lt2Source)} (${escHtml(lt2Conf)})</span>
          ${lt2StaleChip}
          <span class="badge blue">${escHtml(modelName)}</span>
          <span class="badge purple">MaxHR: ${escHtml(z.max_hr_used ?? "-")} bpm (${escHtml(z.max_hr_source || "PROFILE")})</span>
          <button type="button" class="secondary sm" onclick="syncZonesToIntervals()" ${hasIntervalsKey ? "" : 'disabled title="Configure Intervals.icu API key in System to sync"'}>Sync to Intervals.icu</button>
        </span>
      </h3>
      <p class="kpi-sub" style="margin-top:4px;">
        <strong>LT1</strong>${infoTip("lt1")} ${escHtml(z.lt1_provenance || "Awaiting qualifying steady runs")}
        ${z.lt1_anchor_age_days != null ? ` &bull; Verified ${_formatAgeBadge(z.lt1_anchor_age_days, z.lt1_anchor_date)}` : ""}
        <br/>
        <strong>LT2</strong>${infoTip("lt2")} ${escHtml(z.lt2_provenance || "Awaiting sustained peak anchor")}
        ${z.lt2_anchor_age_days != null ? ` &bull; Peak ${_formatAgeBadge(z.lt2_anchor_age_days, z.lt2_anchor_date)}` : ""}
        <br/>
        Critical Speed${infoTip("cs")}: <strong class="mono">${escHtml(z.cs_pace_fmt || "-")}</strong> (${escHtml(z.cs_speed_ms ?? "-")} m/s) &bull; D'${infoTip("d_prime")}: <strong>${escHtml(z.d_prime_m ?? "-")} m</strong> &bull; Model: <span class="badge blue">${escHtml(z.cs_model || "HYPERBOLIC_2P")}</span> &bull; Pace Anchors: <span class="badge blue">${escHtml(paceSrcLabel)}</span>
      </p>
      ${domainsHtml}
    `;
  }

  const propEl = document.getElementById("zoneProposalCard");
  const prop = z.pending_proposal;
  if (propEl) {
    if (prop && prop.has_proposal) {
      propEl.style.display = "block";
      const curLt1 = prop.current_lt1_bpm ?? "-";
      const curLt2 = prop.current_lt2_bpm ?? "-";
      const newLt1 = prop.proposed_lt1_bpm ?? "-";
      const newLt2 = prop.proposed_lt2_bpm ?? "-";
      const curMax = z.max_hr_used ?? "-";
      const newMax = prop.proposed_max_hr_bpm ?? "-";
      const reasonText = Array.isArray(prop.reasons) && prop.reasons.length
        ? prop.reasons.join(" · ")
        : (prop.reason || "New empirical physiological evidence detected.");
      const zoneDiffsHtml = Array.isArray(prop.zone_diffs) && prop.zone_diffs.length
        ? `<div class="hr-zone-diffs">${prop.zone_diffs.map(d =>
            `<span class="hr-zone-diff-chip"><strong>${escHtml(d.zone)}</strong>: ${escHtml(d.old_min)}-${escHtml(d.old_max)} &rarr; <strong>${escHtml(d.new_min)}-${escHtml(d.new_max)}</strong></span>`
          ).join("")}</div>`
        : "";
      propEl.innerHTML = `
        <div class="proposal-bar">
          <div class="zone-proposal-head">
            <div>
              <strong>Empirical Zone Update Proposed</strong>
              <span class="badge green" style="margin-left:6px;">LT1 ${escHtml(prop.lt1_confidence || "MEDIUM")} / LT2 ${escHtml(prop.lt2_confidence || "MEDIUM")}</span>
            </div>
            <div class="zone-proposal-actions">
              <button type="button" class="sm" onclick="applyZoneProposal(false)">Apply Zones</button>
              ${hasIntervalsKey ? `<button type="button" class="secondary sm" onclick="applyZoneProposal(true)">Apply &amp; Sync to Intervals.icu</button>` : ""}
              <button type="button" class="secondary sm" onclick="dismissZoneProposal()">Dismiss (14d)</button>
            </div>
          </div>
          <div class="hr-diff-grid">
            <div class="hr-diff-cell"><span class="hr-diff-label">LT1 (Z2 Cap)</span><strong>${escHtml(curLt1)} &rarr; ${escHtml(newLt1)} bpm</strong></div>
            <div class="hr-diff-cell"><span class="hr-diff-label">LT2 (LTHR / Z4 Cap)</span><strong>${escHtml(curLt2)} &rarr; ${escHtml(newLt2)} bpm</strong></div>
            <div class="hr-diff-cell"><span class="hr-diff-label">Sustained MaxHR</span><strong>${escHtml(curMax)} &rarr; ${escHtml(newMax)} bpm</strong></div>
          </div>
          ${zoneDiffsHtml}
          <p class="kpi-sub" style="margin:6px 0 0;">${escHtml(reasonText)}</p>
        </div>
      `;
    } else {
      propEl.style.display = "none";
      propEl.innerHTML = "";
    }
  }

  const dbBox = document.getElementById("dynamicBaselinesBox");
  if (dbBox) {
    const csPts = (z.cs_points_used || []).map(p => `${p.bucket}: ${p.duration_min}m @ ${p.eff_pace_fmt} (${p.date})`).join(" | ") || "Default fallback";
    const lrThresh = stateVector && stateVector.stimulus_recency ? stateVector.stimulus_recency.long_run_threshold_min : 75;
    const strThresh = latestMetrics && latestMetrics.strength_nm_threshold != null ? latestMetrics.strength_nm_threshold : 30;
    const ev = z.evidence || {};
    const lt1WinDays = (ev.lt1_filter_diagnostics && ev.lt1_filter_diagnostics.window_days) || 180;
    dbBox.innerHTML = `
      <strong>CS Anchors:</strong> ${escHtml(csPts)} &bull;
      <strong>90d Dynamic Baselines:</strong> Long Run &ge; ${escHtml(lrThresh)}m | Heavy Strength &ge; ${escHtml(strThresh)} NM &bull;
      <strong>HR Evidence:</strong> ${escHtml(ev.cached_streams_count ?? 0)} streams | ${escHtml(ev.hr_curve_points_count ?? 0)} curve pts | ${escHtml(ev.qualifying_steady_count_180d ?? 0)} steady runs (${escHtml(lt1WinDays)}d)
    `;
  }

  const zonesTableEl = document.getElementById("zonesTable");
  if (zonesTableEl) {
    zonesTableEl.innerHTML = `
      <tr><th>Zone</th><th>Name</th><th>BPM</th><th>Target Pace</th><th>Active</th><th>Intensity</th></tr>
      ${(z.zones || []).map((row, idx) => {
        const active = modality === "HR_ONLY" ? "HR" : modality === "PACE_ONLY" ? "PACE" : row.hybrid_metric;
        const barCol = idx === 3 ? "var(--s-accent)" : (idx === 2 ? "var(--s-long)" : (idx === 1 ? "var(--s-done)" : (idx >= 4 ? "var(--s-ink)" : "var(--s-muted)")));
        const barPct = [26, 48, 68, 84, 100][idx] ?? 50;
        return `<tr><td class="mono" style="color:${barCol};font-weight:800;">${escHtml(row.zone)}</td><td>${escHtml(row.name)}</td><td class="mono">${escHtml(row.hr_min)}&ndash;${escHtml(row.hr_max)}</td><td class="mono">${escHtml(row.pace_fast)}&ndash;${escHtml(row.pace_slow)}</td><td><span class="badge ${active === "HR" ? "green" : "amber"}">${escHtml(active)}</span></td><td style="width:120px;"><div style="height:5px;width:${barPct}%;background:${barCol};"></div></td></tr>`;
      }).join("")}
    `;
  }

  const drawerEl = document.getElementById("hrEvidenceDrawer");
  if (drawerEl) {
    const ev = z.evidence || {};
    const lt2Anchors = ev.lt2_anchors || [];
    const lt1Runs = ev.lt1_steady_runs || [];
    const tests = ev.hr_test_anchors || [];
    const defaultTestDate = localIsoDate(0);

    const lt2Html = lt2Anchors.length
      ? lt2Anchors.slice(0, 6).map(a => `
          <li><strong>${escHtml(a.window || "-")}</strong>: ${a.peak_hr != null ? escHtml(Math.round(Number(a.peak_hr))) : "-"} bpm
          &rarr; LT2 ~<strong>${escHtml(a.implied_lt2 ?? "-")} bpm</strong>
          <span class="kpi-sub">(${escHtml(a.date || "recent")} &middot; ${escHtml(a.name || "Run")} &middot; ${escHtml(a.source || "CURVE")})</span></li>
        `).join("")
      : `<li class="kpi-sub">No qualifying sustained peak anchors (&ge;20m) in lookback window.</li>`;

    const lt1Diag = ev.lt1_filter_diagnostics || {};
    const lt1WinDays = lt1Diag.window_days || 180;
    const inclParts = [];
    if (lt1Diag.warm_stable_included) inclParts.push(`+${escHtml(lt1Diag.warm_stable_included)} warm &lt;5% stable`);
    if (lt1Diag.acclimated_yellow_included) inclParts.push(`+${escHtml(lt1Diag.acclimated_yellow_included)} acclimated YELLOW`);
    if (lt1Diag.seasonal_365d_included) inclParts.push(`+${escHtml(lt1Diag.seasonal_365d_included)} seasonal 365d`);
    const exclPairs = [
      ["&lt;45m", lt1Diag.excluded_short],
      ["interval/flag", lt1Diag.excluded_interval_or_flag],
      ["hilly", lt1Diag.excluded_hilly],
      ["hot drift", lt1Diag.excluded_hot_drift],
      ["unknown-weather drift", lt1Diag.excluded_unknown_weather_drift],
      ["BLACK &ge;27.8&deg;C", lt1Diag.excluded_extreme_heat],
      ["non-steady / paused", lt1Diag.excluded_progressive],
      ["no Pa:Hr", lt1Diag.excluded_no_pahr],
    ].filter(([, cnt]) => Number(cnt) > 0);
    const totalExcl = exclPairs.reduce((acc, [, cnt]) => acc + Number(cnt), 0);
    const exclText = exclPairs.length
      ? `${totalExcl} excluded (180d): ${exclPairs.map(([lbl, cnt]) => `${escHtml(cnt)} ${lbl}`).join(", ")}`
      : (lt1Diag.total_runs_180d ? "0 excluded (180d)" : "");
    const lt1DiagHtml = lt1Diag.tier_used
      ? `<p class="kpi-sub" style="margin:4px 0 6px;">
          Pool: <strong>${escHtml(lt1Diag.tier_used)}</strong> (${escHtml(lt1WinDays)}d) &bull;
          Heat Acclim: <strong>${escHtml(lt1Diag.heat_acclimation_pct ?? 0)}%</strong>
          ${inclParts.length ? ` &bull; ${inclParts.join(", ")}` : ""}
          ${exclText ? ` &bull; ${exclText}` : ""}
        </p>`
      : "";

    const _inclTagBadge = (tag) => {
      if (tag === "WARM_STABLE") return `<span class="badge amber" title="Stable &lt;5% Pa:Hr in warm WBGT (&ge;22.3&deg;C)">Warm &lt;5%</span>`;
      if (tag === "ACCLIMATED_YELLOW") return `<span class="badge blue" title="Heat-acclimated (&ge;80%) YELLOW WBGT run">Acclimated YELLOW</span>`;
      if (tag === "SEASONAL_365D") return `<span class="badge purple" title="Included via 365d seasonal fallback">365d Seasonal</span>`;
      return "";
    };

    const lt1Html = lt1Runs.length
      ? lt1Runs.slice(0, 8).map(r => {
          const isGood = r.role === "STABLE" || r.role === "FORMAL_TEST" || r.role === "LOWER_BOUND";
          const roleLabel = r.role === "FORMAL_TEST"
            ? "Formal Test"
            : (r.role === "LOWER_BOUND" ? "Lower Bound" : (r.role === "STABLE" ? "&lt;5% Steady" : "Drift &ge;5%"));
          return `
            <li>
              <strong>${escHtml(r.date || "-")}</strong> &bull; ${escHtml(r.name || "Run")} &bull; ${escHtml(r.duration_min ?? "-")}m @ <strong>${escHtml(r.steady_hr ?? "-")} bpm</strong>
              &bull; GAP Drift: <strong>${r.pa_hr_pct != null ? `${escHtml(r.pa_hr_pct)}%` : "n/a"}</strong>
              &bull; WBGT: ${r.wbgt_c != null ? `${escHtml(r.wbgt_c)}&deg;C (${escHtml(r.wbgt_band || "")})` : escHtml(r.wbgt_band || "n/a")}
              ${r.elev_per_km != null && Number(r.elev_per_km) > 0 ? `&bull; ${escHtml(r.elev_per_km)} m/km` : ""}
              <span class="badge ${isGood ? "green" : "amber"}">${roleLabel}</span>
              ${_inclTagBadge(r.inclusion_tag)}
            </li>
          `;
        }).join("")
      : `<li class="kpi-sub">No qualifying steady runs (&ge;45m, cool or warm &lt;5% stable, &le;30 m/km w/ stream) yet.</li>`;

    const testsHtml = tests.length
      ? tests.map(t => `
          <div class="hr-test-row">
            <span>
              <strong>${escHtml(t.test_date)}</strong> &middot; <span class="badge blue">${escHtml(t.test_type)}</span>
              ${t.lt1_bpm ? `LT1: <strong>${escHtml(t.lt1_bpm)}</strong> bpm` : ""}
              ${t.lt2_bpm ? `LT2: <strong>${escHtml(t.lt2_bpm)}</strong> bpm` : ""}
              ${t.notes ? `<span class="kpi-sub">&mdash; ${escHtml(t.notes)}</span>` : ""}
            </span>
            ${t.source === "AUTO_DETECTED"
              ? `<span class="badge green">Auto-detected</span>`
              : `<button type="button" class="secondary sm" onclick="deleteHrTestAnchor('${escHtml(t.id)}')">Delete</button>`}
          </div>
        `).join("")
      : `<p class="kpi-sub" style="margin:4px 0;">No manual Lab or Field test anchors logged.</p>`;

    drawerEl.innerHTML = `
      <details class="hr-evidence-drawer">
        <summary>Evidence &amp; Lab/Field Test Log (${lt2Anchors.length} LT2 anchors &bull; ${lt1Runs.length} steady runs &bull; ${tests.length} manual tests)</summary>
        <div class="hr-evidence-body">
          <div class="hr-evidence-grid">
            <div>
              <strong>LT2 Peak HR Anchors</strong>
              <ul class="hr-evidence-list">${lt2Html}</ul>
            </div>
            <div>
              <strong>LT1 Steady Aerobic Runs (Cool + Warm &lt;5% Stable; &le;40 m/km w/ stream)</strong>
              ${lt1DiagHtml}
              <ul class="hr-evidence-list">${lt1Html}</ul>
            </div>
          </div>
          <div class="hr-test-log-box">
            <strong>Lab &amp; Field Test Anchors</strong>
            <div id="hrTestAnchorsList">${testsHtml}</div>
            <div class="form-row" style="margin-top:8px;align-items:flex-end;">
              <div class="form-group"><label>Date</label><input id="hrTestDate" type="date" value="${escHtml(defaultTestDate)}" style="width:140px"/></div>
              <div class="form-group"><label>Test Type</label>
                <select id="hrTestType">
                  <option value="LAB_LACTATE">Lab Lactate</option>
                  <option value="LTHR_30M">30m LTHR Time Trial</option>
                  <option value="AET_DRIFT_60M">60m AeT Drift Test</option>
                </select>
              </div>
              <div class="form-group"><label>LT1 (bpm)</label><input id="hrTestLt1" type="number" min="80" max="220" placeholder="opt" style="width:85px"/></div>
              <div class="form-group"><label>LT2 / LTHR (bpm)</label><input id="hrTestLt2" type="number" min="100" max="230" placeholder="opt" style="width:95px"/></div>
              <div class="form-group" style="flex:1;"><label>Notes</label><input id="hrTestNotes" type="text" placeholder="Lab protocol, shoes, conditions..."/></div>
              <button type="button" class="secondary sm" onclick="logHrTestAnchor()">Log Test</button>
            </div>
          </div>
        </div>
      </details>
    `;
  }
}

export function renderCalibrationPromptBanner(promptData) {
  const targets = [
    document.getElementById("calibrationPromptBannerToday"),
    document.getElementById("calibrationPromptBannerLab"),
  ].filter(Boolean);
  if (!targets.length) return;

  if (!promptData || !promptData.available) {
    targets.forEach(el => {
      el.style.display = "none";
      el.innerHTML = "";
    });
    return;
  }

  let html = "";
  if (promptData.status === "SCHEDULED" && promptData.deferred) {
    const tType = escHtml(promptData.test_type || "");
    const reschedDate = promptData.reschedule_date ? escHtml(promptData.reschedule_date) : "";
    const reschedDay = promptData.reschedule_weekday ? escHtml(promptData.reschedule_weekday) : "";
    const moveBtn = reschedDate
      ? `<button type="button" class="secondary sm" onclick="scheduleCalibrationTest('${tType}', '${reschedDate}')">Move to ${reschedDay || reschedDate}</button>`
      : "";
    html = `
      <div class="cal-prompt-banner scheduled deferred">
        <div>
          <strong>Calibration Test Deferred: ${escHtml(promptData.title || promptData.test_type)}</strong>
          <span class="badge amber" style="margin-left:6px;">Deferred &bull; ${escHtml(promptData.scheduled_date || "")}</span>
          <p class="kpi-sub" style="margin:4px 0 0;">Not scheduled on ${escHtml(promptData.scheduled_date || "")}: ${escHtml(promptData.deferred_reason || "day is protected by your plan or readiness gates.")}</p>
        </div>
        <div class="cal-prompt-actions">
          ${moveBtn}
          <button type="button" class="secondary sm" onclick="cancelCalibrationTest()">Cancel Test</button>
        </div>
      </div>
    `;
  } else if (promptData.status === "SCHEDULED") {
    html = `
      <div class="cal-prompt-banner scheduled">
        <div>
          <strong>Scheduled Calibration: ${escHtml(promptData.title || promptData.test_type)}</strong>
          <span class="badge blue" style="margin-left:6px;">${escHtml(promptData.scheduled_date || "")}</span>
          <p class="kpi-sub" style="margin:4px 0 0;">Automatically recognized after post-run sync once completed.</p>
        </div>
        <div class="cal-prompt-actions">
          <button type="button" class="secondary sm" onclick="cancelCalibrationTest()">Cancel Test</button>
        </div>
      </div>
    `;
  } else {
    const tType = escHtml(promptData.test_type || "");
    const sugDate = escHtml(promptData.suggested_date || localIsoDate(1));
    const sugDay = escHtml(promptData.suggested_weekday || "Next GREEN slot");
    html = `
      <div class="cal-prompt-banner">
        <div>
          <strong>Optional Calibration Recommended: ${escHtml(promptData.title || "HR Threshold Test")}</strong>
          <span class="badge green" style="margin-left:6px;">Opt-in &bull; ${sugDay} (${sugDate})</span>
          <p class="kpi-sub" style="margin:4px 0 0;">${escHtml(promptData.reason || "")}</p>
          ${promptData.protocol ? `<p class="kpi-sub" style="margin:2px 0 0;"><strong>Protocol:</strong> ${escHtml(promptData.protocol)}</p>` : ""}
        </div>
        <div class="cal-prompt-actions">
          <button type="button" class="secondary sm" onclick="scheduleCalibrationTest('${tType}', '${sugDate}')">Schedule on ${sugDay}</button>
          <button type="button" class="secondary sm" onclick="dismissCalibrationPrompt('${tType}')">Dismiss</button>
        </div>
      </div>
    `;
  }

  targets.forEach(el => {
    el.style.display = "block";
    el.innerHTML = html;
  });
}

async function _reloadAfterZoneMutation() {
  if (typeof window.refreshDashboard === "function") {
    await window.refreshDashboard();
  }
}

export async function applyZoneProposal(syncToIntervals = false) {
  return withBusyButton(async () => {
    try {
      const res = await apiFetch("/api/zones/apply-proposal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sync_to_intervals: !!syncToIntervals }),
      });
      const warn = res.intervals_sync && res.intervals_sync.warning;
      if (warn) {
        showToast(`Zones applied locally (Intervals.icu warning: ${warn})`, true);
      } else if (syncToIntervals) {
        showToast("Empirical zones applied and synced to Intervals.icu.");
      } else {
        showToast("Empirical zones applied.");
      }
      await _reloadAfterZoneMutation();
    } catch (err) {
      showToast(`Failed to apply zone proposal: ${err.message}`, true);
    }
  });
}

export async function dismissZoneProposal() {
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/zones/dismiss-proposal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      showToast("Zone update proposal dismissed for 14 days.");
      await _reloadAfterZoneMutation();
    } catch (err) {
      showToast(`Failed to dismiss proposal: ${err.message}`, true);
    }
  });
}

export async function syncZonesToIntervals() {
  return withBusyButton(async () => {
    try {
      const res = await apiFetch("/api/zones/sync-intervals", { method: "POST" });
      const syncedLthr = res.lthr ?? res.lthr_bpm ?? "";
      showToast(`Synced LT2 ${syncedLthr} bpm & 5 zones to Intervals.icu.`);
    } catch (err) {
      showToast(`Intervals.icu sync failed: ${err.message}`, true);
    }
  });
}

export async function logHrTestAnchor() {
  return withBusyButton(async () => {
    const testDate = (document.getElementById("hrTestDate") || {}).value || localIsoDate(0);
    const testType = (document.getElementById("hrTestType") || {}).value || "LAB_LACTATE";
    const lt1Raw = parseInt((document.getElementById("hrTestLt1") || {}).value, 10);
    const lt2Raw = parseInt((document.getElementById("hrTestLt2") || {}).value, 10);
    const notes = ((document.getElementById("hrTestNotes") || {}).value || "").trim();
    if (!Number.isFinite(lt1Raw) && !Number.isFinite(lt2Raw)) {
      return showToast("Enter at least one heart rate value (LT1 or LT2).", true);
    }
    try {
      await apiFetch("/api/zones/tests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          test_date: testDate,
          test_type: testType,
          lt1_bpm: Number.isFinite(lt1Raw) ? lt1Raw : null,
          lt2_bpm: Number.isFinite(lt2Raw) ? lt2Raw : null,
          notes,
        }),
      });
      showToast("Lab/Field test anchor logged.");
      await _reloadAfterZoneMutation();
    } catch (err) {
      showToast(`Failed to log HR test: ${err.message}`, true);
    }
  });
}

export async function deleteHrTestAnchor(testId) {
  if (!testId) return;
  return withBusyButton(async () => {
    try {
      await apiFetch(`/api/zones/tests/${encodeURIComponent(testId)}`, { method: "DELETE" });
      showToast("HR test anchor removed.");
      await _reloadAfterZoneMutation();
    } catch (err) {
      showToast(`Failed to remove test anchor: ${err.message}`, true);
    }
  });
}

export async function scheduleCalibrationTest(testType, scheduledDate) {
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/zones/calibration-test/schedule", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ test_type: testType, scheduled_date: scheduledDate }),
      });
      showToast(`Calibration test scheduled for ${scheduledDate}.`);
      await _reloadAfterZoneMutation();
    } catch (err) {
      showToast(`Failed to schedule calibration test: ${err.message}`, true);
    }
  });
}

export async function cancelCalibrationTest() {
  return withBusyButton(async () => {
    try {
      await apiFetch("/api/zones/calibration-test", { method: "DELETE" });
      showToast("Scheduled calibration test cancelled.");
      await _reloadAfterZoneMutation();
    } catch (err) {
      showToast(`Failed to cancel calibration test: ${err.message}`, true);
    }
  });
}

export async function dismissCalibrationPrompt(testType) {
  return withBusyButton(async () => {
    try {
      await apiFetch(`/api/zones/calibration-test?dismiss_type=${encodeURIComponent(testType || "")}`, { method: "DELETE" });
      showToast("Calibration prompt dismissed for 21 days.");
      await _reloadAfterZoneMutation();
    } catch (err) {
      showToast(`Failed to dismiss calibration prompt: ${err.message}`, true);
    }
  });
}
