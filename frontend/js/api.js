import { localIsoDate, showToast, withBusyButton } from "./state.js";

let _redirectingToLogin = false;

function _redirectToLogin() {
  if (_redirectingToLogin) return;
  _redirectingToLogin = true;
  if (window.location.pathname !== "/login") {
    window.location.assign("/login");
  }
}

export async function apiFetch(url, options = {}) {
  const res = await fetch(url, options);
  if (res.status === 401) {
    _redirectToLogin();
    throw new Error("Sign-in required.");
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

export async function signOut() {
  try {
    await fetch("/api/auth/logout", { method: "POST" });
  } catch (_) {}
  window.location.assign("/login");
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
      const res = await fetch("/api/system/backup");
      if (res.status === 401) {
        _redirectToLogin();
        return;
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
