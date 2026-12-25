import { state, SHOE_ROLE_OPTIONS, escHtml, showToast, withBusyButton } from "./state.js";
import { apiFetch } from "./api.js";

export function renderShoeMileage(shoes) {
  const tbl = document.getElementById("shoeMileageTable");
  if (!tbl) return;
  if (!shoes || !shoes.length) {
    tbl.innerHTML = `<tr><td colspan="6"><div class="empty-state"><strong>No shoe/gear metadata logged yet</strong>Intervals.icu gear assignments or CSV <code>gear_name</code>/<code>shoe</code> columns will appear here automatically.</div></td></tr>`;
    return;
  }
  tbl.innerHTML = `
    <tr><th>Shoe / Gear</th><th>Role</th><th>Logged</th><th>Wear</th><th>Status</th><th>Runs</th></tr>
    ${shoes.map(s => {
      const stBadge = s.needs_replacement
        ? `<span class="badge amber">Check / Retire (${s.pct_used}%)</span>`
        : `<span class="badge green">${s.pct_used}% of ${s.alert_km} km</span>`;
      const curRole = String(s.role || "DAILY").toUpperCase();
      const opts = SHOE_ROLE_OPTIONS.map(([val, lbl]) =>
        `<option value="${val}" ${val === curRole ? "selected" : ""}>${lbl}</option>`
      ).join("");
      const wearPct = Math.min(100, Math.round(Number(s.pct_used || 0))); return `<tr><td><strong>${escHtml(s.name)}</strong></td><td><select data-shoe-role-id="${escHtml(s.gear_id)}" style="min-width:110px;padding:4px 8px;">${opts}</select></td><td class="mono">${s.total_km}/${s.alert_km}K</td><td style="width:110px;"><div style="height:5px;background:var(--s-line-soft);width:100%;"><div style="height:5px;width:${wearPct}%;background:${s.needs_replacement ? "var(--s-accent)" : "var(--s-done)"};"></div></div></td><td>${stBadge}</td><td class="mono">${s.run_count}</td></tr>`;
    }).join("")}
  `;
}

export async function updateShoeRole(gearId, role) {
  try {
    await apiFetch("/api/shoes/role", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ gear_id: gearId, role }),
    });
    showToast(`Shoe rotation role updated (${role.replace("_", "/")}).`);
    state.onRefreshDashboard();
  } catch (err) {
    showToast(`Failed to update shoe role: ${err.message}`, true);
  }
}

export function renderBackupStatus(bs) {
  const el = document.getElementById("backupStatusReadout");
  const tbl = document.getElementById("backupSnapshotsTable");
  if (el) {
    if (!bs || !bs.backup_count) {
      el.innerHTML = `Rolling backups: <strong>None yet</strong> (auto-created weekly during morning sync, or click Backup Now).`;
    } else {
      el.innerHTML = `Rolling backups: <strong>${bs.backup_count}</strong> saved &bull; Latest: <strong class="mono">${escHtml(bs.latest_filename || "-")}</strong> (${escHtml(bs.last_backup_at || "-")})`;
    }
  }
  if (!tbl) return;
  const list = (bs && Array.isArray(bs.backups)) ? bs.backups : [];
  if (!list.length) {
    tbl.innerHTML = "";
    return;
  }
  const cur = (bs && bs.current_counts) || {};
  const fmtDiff = (bakVal, curVal) => {
    const d = Number(bakVal || 0) - Number(curVal || 0);
    if (d === 0) return `${bakVal}`;
    const cls = d > 0 ? "green" : "amber";
    return `${bakVal} <span class="badge ${cls}" style="font-size:0.65rem;padding:1px 4px;">${d > 0 ? "+" : ""}${d}</span>`;
  };
  tbl.innerHTML = `
    <tr><th>Snapshot</th><th>Created</th><th>Size</th><th>Acts / Well / Races (vs Live)</th><th></th></tr>
    ${list.map(b => {
      const c = b.counts || {};
      return `<tr>
        <td class="mono" style="font-size:0.78rem;">${escHtml(b.filename)}</td>
        <td class="kpi-sub" style="white-space:nowrap;">${escHtml(b.created_at)}</td>
        <td class="kpi-sub mono">${b.size_kb} KB</td>
        <td class="kpi-sub">${fmtDiff(c.activities, cur.activities)} / ${fmtDiff(c.wellness, cur.wellness)} / ${fmtDiff(c.races, cur.races)}</td>
        <td><button type="button" class="secondary sm" data-restore-backup="${escHtml(b.filename)}">Restore</button></td>
      </tr>`;
    }).join("")}
  `;
}

async function _afterDatabaseRestore(json, el, summaryText, toastText) {
  if (json.backup_status) renderBackupStatus(json.backup_status);
  if (el) el.innerText = summaryText;
  showToast(toastText);
  state.modalityHydrated = false;
  await state.onRefreshDashboard();
  if (state.lastCalendarData) state.onRefreshCalendar();
  refreshSystemLogs();
}

export async function restoreBackup(filename) {
  if (!filename) return;
  if (!window.confirm(`Restore database from "${filename}"? A pre-restore safety backup of your current database will be taken automatically and your API key / webhook will be preserved.`)) {
    return;
  }
  return withBusyButton(async () => {
    const el = document.getElementById("sysActionStatus");
    if (el) el.innerText = `Restoring snapshot ${filename}...`;
    try {
      const json = await apiFetch("/api/system/restore-backup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename }),
      });
      await _afterDatabaseRestore(
        json,
        el,
        `Restored ${json.restored_from} (safety snapshot: ${json.safety_backup || "none"}).`,
        `Database restored from ${json.restored_from}.`,
      );
    } catch (err) {
      if (el) el.innerText = `Restore failed: ${err.message}`;
      showToast(`Restore failed: ${err.message}`, true);
    }
  });
}

export async function importDbBackup() {
  const input = document.getElementById("dbImportFile");
  const file = input && input.files && input.files[0];
  const el = document.getElementById("sysActionStatus");
  if (!file) {
    if (el) el.innerText = "Select a SQLite backup (.db) file first.";
    return showToast("Select a SQLite backup (.db) file first.", true);
  }
  if (!window.confirm(`Import "${file.name}" and replace the current SQLite database? A pre-restore safety backup of your current database will be taken automatically and your API key / webhook will be preserved.`)) {
    return;
  }
  return withBusyButton(async () => {
    if (el) el.innerText = `Importing SQLite backup ${file.name}...`;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const json = await apiFetch("/api/system/import-backup", { method: "POST", body: fd });
      input.value = "";
      const c = json.counts || {};
      await _afterDatabaseRestore(
        json,
        el,
        `Imported ${json.restored_from} (${c.activities ?? 0} activities, ${c.wellness ?? 0} wellness days, ${c.races ?? 0} races; safety snapshot: ${json.safety_backup || "none"}).`,
        `Database imported from ${json.restored_from}.`,
      );
    } catch (err) {
      if (el) el.innerText = `Import failed: ${err.message}`;
      showToast(`Import failed: ${err.message}`, true);
    }
  });
}

export async function refreshSystemLogs() {
  try {
    const data = await apiFetch("/api/system/logs");
    state.lastSystemLogsLoaded = true;
    if (data.backup_status) renderBackupStatus(data.backup_status);
    state.lastSysLogs = data.logs || [];
    renderFilteredSystemLogs(state.sysLogFilter || "ALL");
  } catch (err) {
    document.getElementById("sysLogsTable").innerHTML = `<tr><td colspan="4"><div class="empty-state"><strong>Failed to load logs</strong>${escHtml(err.message)}</div></td></tr>`;
  }
}

export async function saveSystemSettings() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("sysSettingsStatus");
    const parseHourOr = (rawVal, fallback) => {
      const n = parseInt(rawVal, 10);
      return Number.isFinite(n) ? n : fallback;
    };
    const parseFloatOr = (rawVal, fallback) => {
      const n = parseFloat(rawVal);
      return Number.isFinite(n) ? n : fallback;
    };
    const whEl = document.getElementById("sysWebhookUrl");
    const clearWhEl = document.getElementById("sysClearWebhook");
    const maxHrsEl = document.getElementById("sysMaxWeeklyRunHours");
    const rawMaxHrs = maxHrsEl ? maxHrsEl.value.trim() : "";
    const parsedMaxHrs = rawMaxHrs === "" ? null : parseFloat(rawMaxHrs);
    if (rawMaxHrs !== "" && (!Number.isFinite(parsedMaxHrs) || parsedMaxHrs < 2.0 || parsedMaxHrs > 20.0)) {
      statusEl.innerText = "Weekly Time-on-Feet Ceiling must be between 2.0 and 20.0 hours (or blank to disable).";
      showToast("Weekly Time-on-Feet Ceiling must be 2.0–20.0 hours or blank.", true);
      return;
    }
    const payload = {
      intervals_athlete_id: document.getElementById("sysAthleteId").value.trim(),
      intervals_api_key: document.getElementById("sysApiKey").value.trim() || null,
      auto_sync_hour: parseHourOr(document.getElementById("sysSyncHour").value, 5),
      training_modality: (document.getElementById("modalitySelect") || {}).value || "HYBRID",
      weather_enabled: document.getElementById("sysWeatherEnabled").checked,
      weather_lat: parseFloatOr(document.getElementById("sysLat").value, 0),
      weather_lon: parseFloatOr(document.getElementById("sysLon").value, 0),
      heat_hr_fallback_threshold_c: parseFloatOr(document.getElementById("sysHeatThresh").value, 45),
      preferred_run_hour: parseHourOr((document.getElementById("sysRunHour") || {}).value, 6),
      push_horizon_days: parseHourOr((document.getElementById("sysPushHorizon") || {}).value, 1),
      sync_intervals_races: !!((document.getElementById("sysSyncRaces") || {}).checked),
      enable_fueling_cues: !!((document.getElementById("sysFuelingCues") || {}).checked),
      enable_shoe_alerts: !!((document.getElementById("sysShoeAlerts") || {}).checked),
      shoe_alert_km: parseFloatOr((document.getElementById("sysShoeAlertKm") || {}).value, 600.0),
      body_weight_kg: parseFloatOr((document.getElementById("sysBodyWeightKg") || {}).value, 70.0),
      max_weekly_run_hours: parsedMaxHrs,
      clear_max_weekly_run_hours: rawMaxHrs === "",
      enable_weekly_digest_webhook: !!((document.getElementById("sysWeeklyDigest") || {}).checked),
      notification_webhook_url: (whEl && whEl.value.trim()) || null,
      clear_notification_webhook: !!(clearWhEl && clearWhEl.checked),
    };
    try {
      const json = await apiFetch("/api/system/settings", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      document.getElementById("sysApiKey").value = "";
      if (whEl) whEl.value = "";
      if (clearWhEl) clearWhEl.checked = false;
      statusEl.innerText = `Saved! Athlete ID: ${json.intervals_athlete_id || "0"} | API Key: ${json.intervals_api_key_set ? "Configured" : "Not set"} | Webhook: ${json.notification_webhook_set ? "Active" : "Off"} | Auto-Sync: ${String(json.auto_sync_hour).padStart(2, "0")}:00`;
      showToast("System settings saved to SQLite.");
      state.onRefreshDashboard();
      refreshSystemLogs();
    } catch (err) {
      statusEl.innerText = `Error saving settings: ${err.message}`;
      showToast(`Settings error: ${err.message}`, true);
    }
  });
}

export async function testWebhook() {
  return withBusyButton(async () => {
    const whEl = document.getElementById("sysWebhookUrl");
    const statusEl = document.getElementById("sysSettingsStatus");
    try {
      const json = await apiFetch("/api/system/test-webhook", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ webhook_url: (whEl && whEl.value.trim()) || null }),
      });
      if (statusEl) statusEl.innerText = `Webhook test delivered (HTTP ${json.http_status}).`;
      showToast(`Test notification sent (HTTP ${json.http_status}).`);
      refreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Webhook test failed: ${err.message}`;
      showToast(`Webhook failed: ${err.message}`, true);
    }
  });
}

export async function testWeeklyDigest() {
  return withBusyButton(async () => {
    const whEl = document.getElementById("sysWebhookUrl");
    const statusEl = document.getElementById("sysSettingsStatus");
    try {
      const json = await apiFetch("/api/system/test-weekly-digest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ webhook_url: (whEl && whEl.value.trim()) || null }),
      });
      if (statusEl) statusEl.innerText = `Weekly review digest delivered (HTTP ${json.http_status}).`;
      showToast(`Weekly digest sent (HTTP ${json.http_status}).`);
      refreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Weekly digest failed: ${err.message}`;
      showToast(`Weekly digest failed: ${err.message}`, true);
    }
  });
}

export async function runSyncNow() {
  return withBusyButton(async () => {
    const el = document.getElementById("sysActionStatus");
    el.innerText = "Running 7-day delta-sync & Intervals.icu push...";
    try {
      const json = await apiFetch("/api/system/run-sync-now", { method: "POST" });
      const st = json.result.status;
      el.innerText = st === "PUSHED"
        ? `Success! Pushed '${json.result.adaptation.workout.title}' to Intervals.icu.`
        : `Sync status: ${st} — ${json.result.reason || ""}`;
      showToast(st === "PUSHED" ? "Morning sync & push completed." : `Sync ${st}`, st !== "PUSHED");
    } catch (err) {
      el.innerText = `Sync error: ${err.message}`;
      showToast(`Sync error: ${err.message}`, true);
    } finally {
      state.onRefreshDashboard();
      refreshSystemLogs();
    }
  });
}

export async function triggerBackupNow() {
  return withBusyButton(async () => {
    const el = document.getElementById("sysActionStatus");
    if (el) el.innerText = "Creating WAL-safe rolling SQLite backup...";
    try {
      const json = await apiFetch("/api/system/backup-now", { method: "POST" });
      if (json.backup_status) renderBackupStatus(json.backup_status);
      if (el) el.innerText = `Created rolling backup: ${json.filename || "OK"}`;
      showToast(`Rolling backup created: ${json.filename || "OK"}`);
      refreshSystemLogs();
    } catch (err) {
      if (el) el.innerText = `Backup error: ${err.message}`;
      showToast(`Backup failed: ${err.message}`, true);
    }
  });
}

export async function testIntervals() {
  return withBusyButton(async () => {
    const status = document.getElementById("syncStatus");
    status.innerText = "Testing connection to Intervals.icu...";
    const aidEl = document.getElementById("sysAthleteId");
    const keyEl = document.getElementById("sysApiKey");
    try {
      const json = await apiFetch("/api/intervals/test", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          athlete_id: (aidEl && aidEl.value.trim()) || null,
          api_key: (keyEl && keyEl.value.trim()) || null,
        }),
      });
      status.innerText = `Connected! Athlete: ${json.name} (ID: ${json.athlete_id})`;
      showToast(`Intervals.icu connected: ${json.name}`);
      refreshSystemLogs();
    } catch (err) {
      status.innerText = `Connection failed: ${err.message}`;
      showToast(`Connection failed: ${err.message}`, true);
      refreshSystemLogs();
    }
  });
}

export async function syncIntervals() {
  const repEl = document.getElementById("icuReplaceSeed");
  const replaceExisting = repEl ? repEl.checked : false;
  if (replaceExisting && !window.confirm("Replace all existing activities and wellness data before syncing? A rolling pre-wipe backup will be saved first.")) {
    return;
  }
  return withBusyButton(async () => {
    const status = document.getElementById("syncStatus");
    status.innerText = "Syncing chunked multi-year data from Intervals.icu...";
    const aidEl = document.getElementById("sysAthleteId");
    const keyEl = document.getElementById("sysApiKey");
    try {
      const json = await apiFetch("/api/intervals/sync", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          athlete_id: (aidEl && aidEl.value.trim()) || null,
          api_key: (keyEl && keyEl.value.trim()) || null,
          lookback_days: parseInt(document.getElementById("icuDays").value, 10),
          replace_existing: replaceExisting,
        }),
      });
      const hrNote = (json.hr_curve_points_saved != null || json.streams_fetched != null)
        ? ` HR curves: ${json.hr_curve_points_saved ?? 0}, streams: +${json.streams_fetched ?? 0}${json.streams_remaining ? ` (${json.streams_remaining} left)` : ""}.`
        : "";
      status.innerText = `Synced ${json.activities_saved} activities & ${json.wellness_days_saved} wellness days.${json.replaced_existing ? " (Replaced existing data)" : ""}${hrNote}`;
      showToast(`Synced ${json.activities_saved} activities & ${json.wellness_days_saved} wellness days.${hrNote}`);
      state.onRefreshDashboard();
      if (state.lastCalendarData) state.onRefreshCalendar();
      refreshSystemLogs();
    } catch (err) {
      status.innerText = `Sync error: ${err.message}`;
      showToast(`Sync error: ${err.message}`, true);
      refreshSystemLogs();
    }
  });
}

export async function uploadPatchCsv() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("csvStatus");
    const file = document.getElementById("patchFile").files[0];
    if (!file) {
      if (statusEl) statusEl.innerText = "Select a wellness CSV file first.";
      return showToast("Select a wellness CSV file first.", true);
    }
    const fd = new FormData(); fd.append("file", file);
    try {
      const json = await apiFetch("/api/patch-csv", { method: "POST", body: fd });
      if (statusEl) statusEl.innerText = `Patched ${json.rows_updated} wellness rows.`;
      showToast(`Patched ${json.rows_updated} wellness rows.`);
      state.onRefreshDashboard();
      refreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Wellness CSV error: ${err.message}`;
      showToast(`Wellness CSV error: ${err.message}`, true);
    }
  });
}

export async function uploadActivitiesCsv() {
  return withBusyButton(async () => {
    const statusEl = document.getElementById("csvStatus");
    const file = document.getElementById("actFile").files[0];
    if (!file) {
      if (statusEl) statusEl.innerText = "Select an activities CSV file first.";
      return showToast("Select an activities CSV file first.", true);
    }
    const fd = new FormData(); fd.append("file", file);
    try {
      const json = await apiFetch("/api/import-activities-csv", { method: "POST", body: fd });
      if (statusEl) statusEl.innerText = `Imported ${json.activities_saved} activities into SQLite.`;
      showToast(`Imported ${json.activities_saved} activities into SQLite.`);
      state.onRefreshDashboard();
      refreshSystemLogs();
    } catch (err) {
      if (statusEl) statusEl.innerText = `Activities CSV error: ${err.message}`;
      showToast(`Activities CSV error: ${err.message}`, true);
    }
  });
}

export async function dismissGap(startDate, endDate, gapType) {
  try {
    const json = await apiFetch("/api/gaps/dismiss", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        start_date: startDate,
        end_date: endDate,
        gap_type: gapType || null,
        state_tag: "NO_DATA",
        notes: "Data unavailable (dismissed)",
      }),
    });
    showToast(`Marked ${json.days_updated} day(s) as NO_DATA (unavailable).`);
    await state.onRefreshDashboard();
    refreshSystemLogs();
  } catch (err) {
    showToast(`Failed to dismiss gap: ${err.message}`, true);
  }
}

export async function dismissAllGaps() {
  return withBusyButton(async () => {
    try {
      const json = await apiFetch("/api/gaps/dismiss", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          dismiss_all: true,
          state_tag: "NO_DATA",
          notes: "Data unavailable (dismissed)",
        }),
      });
      showToast(`Dismissed ${json.windows_dismissed} gap window(s) (${json.days_updated} days) as NO_DATA.`);
      await state.onRefreshDashboard();
      refreshSystemLogs();
    } catch (err) {
      showToast(`Failed to dismiss gaps: ${err.message}`, true);
    }
  });
}


export function renderFilteredSystemLogs(level = "ALL") {
  state.sysLogFilter = level;
  const tbl = document.getElementById("sysLogsTable");
  if (!tbl) return;
  const all = Array.isArray(state.lastSysLogs) ? state.lastSysLogs : [];
  const rows = level === "ALL" ? all : all.filter(r => String(r.level || "").toUpperCase() === level);
  tbl.innerHTML = `
    <tr><th>Time</th><th>Level</th><th>Source</th><th>Event</th></tr>
    ${rows.length ? rows.map(r => {
      const bCls = r.level === "ERROR" ? "red" : (r.level === "WARN" ? "amber" : "green");
      return `<tr><td style="white-space:nowrap;" class="mono">${escHtml(r.timestamp)}</td><td><span class="badge ${bCls}">${escHtml(r.level)}</span></td><td class="mono">${escHtml(r.source)}</td><td>${escHtml(r.message)}</td></tr>`;
    }).join("") : '<tr><td colspan="4"><div class="empty-state"><strong>No matching system events</strong></div></td></tr>'}
  `;
}
