import { localIsoDate, showToast, withBusyButton } from "./state.js";

export async function apiFetch(url, options = {}, _retried = false) {
  const res = await fetch(url, options);
  if (res.status === 401 && !_retried) {
    const tok = window.prompt("This AdaptRun server requires an access token (ADAPTRUN_AUTH_TOKEN):");
    if (tok && tok.trim()) {
      const secureFlag = window.location.protocol === "https:" ? "; Secure" : "";
      document.cookie = `adaptrun_token=${encodeURIComponent(tok.trim())}; path=/; SameSite=Strict${secureFlag}; max-age=31536000`;
      return apiFetch(url, options, true);
    }
  } else if (res.status === 401 && _retried) {
    document.cookie = "adaptrun_token=; path=/; SameSite=Strict; max-age=0";
  }
  const text = await res.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!res.ok) {
    let msg = data.detail || `HTTP ${res.status}`;
    if (Array.isArray(msg)) {
      msg = msg.map(e => `${(e.loc || []).slice(-1)[0] || "field"}: ${e.msg}`).join("; ");
    }
    throw new Error(String(msg));
  }
  return data;
}

export async function copySyntax(boxId) {
  const el = document.getElementById(boxId);
  if (!el) return showToast("Workout syntax element not found.", true);
  const txt = (el.textContent || "").trim();
  if (!txt) return showToast("Nothing to copy.", true);
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(txt);
    } else {
      const ta = document.createElement("textarea");
      ta.value = txt;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    showToast("Workout syntax copied to clipboard.");
  } catch (err) {
    showToast(`Copy failed: ${err.message}`, true);
  }
}

export async function downloadDbBackup() {
  return withBusyButton(async () => {
    const el = document.getElementById("sysActionStatus");
    try {
      let res = await fetch("/api/system/backup");
      if (res.status === 401) {
        const tok = window.prompt("This AdaptRun server requires an access token (ADAPTRUN_AUTH_TOKEN):");
        if (tok && tok.trim()) {
          const secureFlag = window.location.protocol === "https:" ? "; Secure" : "";
          document.cookie = `adaptrun_token=${encodeURIComponent(tok.trim())}; path=/; SameSite=Strict${secureFlag}; max-age=31536000`;
          res = await fetch("/api/system/backup");
        }
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const dlUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = dlUrl;
      a.download = `adaptrun-backup-${localIsoDate(0)}.db`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(dlUrl);
      if (el) el.innerText = `Downloaded secret-scrubbed SQLite backup (${a.download}).`;
      showToast(`Downloaded backup: ${a.download}`);
    } catch (err) {
      if (el) el.innerText = `Backup download error: ${err.message}`;
      showToast(`Backup download failed: ${err.message}`, true);
    }
  });
}
