import hashlib
import http.client
import ipaddress
import json
import logging
import os
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import date, datetime, timedelta
from typing import List, Optional
from .config import EngineConfig, CFG_LOCK, snapshot_config
from .env import env_get
from .database import (
    resolve_db_path, load_activities, load_activities_since, load_wellness, load_wellness_since,
    save_activities, save_wellness, save_synced_races, prune_missing_icu_races, save_prescriptions, save_settings,
    save_setting_key, load_setting_key,
    save_pace_curve_points, load_hr_curve_points, save_hr_curve_points,
    STREAM_BACKFILL_WINDOW_DAYS, create_rolling_backup, inspect_sqlite_counts
)
from .engine_service import build_today_bundle
from .schedule import workouts_to_push
from .intervals_client import IntervalsClient, backfill_activity_streams
from .hr_zones import should_clear_scheduled_calibration_test
from .physiology import compute_weekly_review
from .planner import build_prescription_record
from .weather import fetch_weather_for_config, maybe_backfill_activities_weather

logger = logging.getLogger("runbug.scheduler")

BIOMETRIC_RETRY_INTERVAL_MIN = 30
BIOMETRIC_RETRY_CUTOFF_HOUR = 9
CATCHUP_CUTOFF_HOUR = 10
ERROR_BACKOFF_STEPS_MIN = (5, 15, 30)
FOCUS_SYNC_COOLDOWN_SEC = 300

_SCHEDULER_LOCK = threading.RLock()
_SYNC_PUSH_LOCK = threading.Lock()
_scheduler_thread: Optional[threading.Thread] = None
_scheduler_stop_event: Optional[threading.Event] = None
_focus_sync_in_progress = False
_last_focus_sync_ts: Optional[float] = None
_system_logs: deque = deque(maxlen=50)

LAST_RUN_DATE_KEY = "last_scheduler_run_date"
LAST_MORNING_DIGEST_SIG_KEY = "last_morning_digest_sig"


def filter_activities_needing_weather(activities: list, db_path: Optional[str] = None) -> list:
    """Returns activities missing ambient temp/dew point, or outdoor runs from the last 90d missing solar WBGT."""
    if not activities:
        return []
    resolved = resolve_db_path(db_path)
    stored_by_id = {a.activity_id: a for a in load_activities(resolved)}
    solar_cutoff = date.today() - timedelta(days=90)
    out = []
    for a in activities:
        st = stored_by_id.get(a.activity_id)
        missing_td = (a.temp_c is None or a.dew_point_c is None) and (
            st is None or st.temp_c is None or st.dew_point_c is None
        )
        is_outdoor_run = (
            a.sport_type in ("Run", "TrailRun")
            and not any(tok in (a.name or "").lower() for tok in ("treadmill", "indoor", "zwift"))
        )
        recent_missing_wbgt = (
            is_outdoor_run
            and isinstance(a.activity_date, date)
            and a.activity_date >= solar_cutoff
            and getattr(a, "wbgt_c", None) is None
            and (st is None or getattr(st, "wbgt_c", None) is None)
        )
        if missing_td or recent_missing_wbgt:
            out.append(a)
    return out
_scheduler_state = {
    "running": False,
    "auto_sync_hour": 5,
    "last_run_date": None,
    "last_attempt_ts": None,
    "last_focus_sync_ts": None,
    "biometrics_pending": False,
    "retry_count_today": 0,
    "consecutive_errors": 0,
    "next_retry_after": None,
    "last_status": "IDLE",
}

def add_system_log(level: str, source: str, message: str) -> dict:
    entry = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "level": level.upper(),
        "source": source,
        "message": message,
    }
    with _SCHEDULER_LOCK:
        _system_logs.appendleft(entry)
    return entry

def get_system_logs() -> List[dict]:
    with _SCHEDULER_LOCK:
        return list(_system_logs)


def fetch_hr_curves_logged(client, source: str) -> List[dict]:
    """Fetches Intervals.icu HR Curves, surfacing endpoint failures as a WARN system log entry."""
    try:
        pts = client.fetch_run_hr_curves()
    except Exception as exc:
        add_system_log("WARN", source, f"HR curve fetch failed: {exc}")
        return []
    err = getattr(client, "last_hr_curve_error", None)
    if not pts and err:
        add_system_log("WARN", source, f"HR curve fetch failed on all endpoints: {err}")
    return pts or []

def update_scheduler_hour(hour: int) -> None:
    with _SCHEDULER_LOCK:
        _scheduler_state["auto_sync_hour"] = max(0, min(23, int(hour)))

def _snapshot_cfg(cfg: EngineConfig) -> EngineConfig:
    return snapshot_config(cfg)

def _default_backup_dir(db_path: Optional[str] = None) -> str:
    db_path = resolve_db_path(db_path)
    return os.path.join(os.path.dirname(os.path.abspath(db_path)) or ".", "backups")

def get_backup_status(db_path: Optional[str] = None, backup_dir: Optional[str] = None) -> dict:
    """Inspects rolling SQLite backups directory and returns latest timestamp, count, filename, and snapshot diff list."""
    db_path = resolve_db_path(db_path)
    bdir = backup_dir or _default_backup_dir(db_path)
    cur_counts = inspect_sqlite_counts(db_path) if (db_path and os.path.isfile(db_path)) else None
    if not bdir or not os.path.isdir(bdir):
        return {
            "last_backup_at": None,
            "backup_count": 0,
            "latest_filename": None,
            "current_counts": cur_counts,
            "backups": [],
        }
    file_entries = []
    for f in os.listdir(bdir):
        if f.endswith(".db"):
            p = os.path.join(bdir, f)
            try:
                if os.path.isfile(p):
                    file_entries.append((os.path.getmtime(p), f, p))
            except OSError:
                continue
    if not file_entries:
        return {
            "last_backup_at": None,
            "backup_count": 0,
            "latest_filename": None,
            "current_counts": cur_counts,
            "backups": [],
        }
    file_entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    latest_mtime, latest_name, latest_path = file_entries[0]
    mtime_dt = datetime.fromtimestamp(latest_mtime)
    backups_list = []
    for _, _, p in file_entries[:12]:
        try:
            st = os.stat(p)
            cnt = inspect_sqlite_counts(p)
            backups_list.append({
                "filename": os.path.basename(p),
                "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "size_kb": round(st.st_size / 1024.0, 1),
                "counts": cnt,
            })
        except OSError:
            continue
    return {
        "last_backup_at": mtime_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "backup_count": len(file_entries),
        "latest_filename": latest_name,
        "current_counts": cur_counts,
        "backups": backups_list,
    }


def _sanitize_http_header(value: str) -> str:
    """Strips CR/LF and converts non-latin-1 symbols (e.g. bullet '•') so urllib HTTP headers never raise UnicodeEncodeError."""
    cleaned = (
        str(value or "")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\u2022", "-")
        .replace("\u2192", "->")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
    )
    return cleaned.encode("latin-1", errors="replace").decode("latin-1").strip()


_ZERO_NET_V4 = ipaddress.ip_network("0.0.0.0/8")
_CGNAT_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")


def _allow_lan_webhooks() -> bool:
    return env_get("ALLOW_LAN_WEBHOOKS", "").strip() == "1"


def _is_blocked_webhook_ip(raw_ip: str, allow_lan: bool = False) -> bool:
    ip_obj = ipaddress.ip_address(raw_ip)
    mapped = getattr(ip_obj, "ipv4_mapped", None)
    if mapped is not None:
        ip_obj = mapped
    if (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or ip_obj.is_reserved
    ):
        return True
    if ip_obj.version == 4 and ip_obj in _ZERO_NET_V4:
        return True
    if not allow_lan:
        if ip_obj.is_private:
            return True
        if ip_obj.version == 4 and ip_obj in _CGNAT_TAILSCALE_V4:
            return True
    return False


def validate_webhook_url_all(webhook_url: str) -> tuple:
    """Validates webhook URL scheme, hostname, and all resolved IPs against SSRF rules.
    Returns `(parsed, hostname, ordered_ips, port)` with IPv4 addresses ordered first."""
    url = (webhook_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Webhook URL must start with http:// or https:// and include a valid host.")
    if parsed.username or parsed.password:
        raise ValueError("Webhook URL must not include embedded credentials.")
    hostname = parsed.hostname.strip().lower().rstrip(".")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Webhook host could not be resolved: {hostname}") from exc
    if not infos:
        raise ValueError(f"Webhook host resolved to no addresses: {hostname}")
    allow_lan = _allow_lan_webhooks()
    resolved_ips = []
    for info in infos:
        sockaddr = info[4]
        ip_str = sockaddr[0] if sockaddr else ""
        if not ip_str or _is_blocked_webhook_ip(ip_str, allow_lan=allow_lan):
            raise ValueError("Webhook URL resolves to a blocked or non-public IP address.")
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)
    ordered_ips = [ip for ip in resolved_ips if ":" not in ip] + [ip for ip in resolved_ips if ":" in ip]
    return parsed, hostname, ordered_ips, port


def validate_webhook_url(webhook_url: str) -> tuple:
    """Validates webhook URL scheme, hostname, and all resolved IPs against SSRF rules.
    Returns `(parsed, hostname, pinned_ip, port)`."""
    parsed, hostname, ordered_ips, port = validate_webhook_url_all(webhook_url)
    return parsed, hostname, ordered_ips[0], port


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError(f"Webhook redirects are not allowed (HTTP {code}).")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port=None, pinned_ip=None, **kwargs):
        super().__init__(host, port=port, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self):
        target = self._pinned_ip or self.host
        self.sock = socket.create_connection((target, self.port), self.timeout, self.source_address)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port=None, pinned_ip=None, **kwargs):
        super().__init__(host, port=port, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self):
        target = self._pinned_ip or self.host
        sock = socket.create_connection((target, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        server_hostname = self._tunnel_host if self._tunnel_host else self.host
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, pinned_ip: str):
        super().__init__()
        self._pinned_ip = pinned_ip

    def http_open(self, req):
        return self.do_open(
            lambda host, **kw: _PinnedHTTPConnection(host, pinned_ip=self._pinned_ip, **kw),
            req,
        )


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pinned_ip: str):
        super().__init__(context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def https_open(self, req):
        return self.do_open(
            lambda host, **kw: _PinnedHTTPSConnection(host, pinned_ip=self._pinned_ip, **kw),
            req,
            context=self._context,
        )


def _format_webhook_payload(parsed: urllib.parse.ParseResult, hostname: str, body_text: str, title: str, tags: str) -> tuple:
    path_l = (parsed.path or "").lower()
    headers = {"User-Agent": "RunBug/5.13.0"}
    if hostname in ("discord.com", "discordapp.com") or hostname.endswith(".discord.com") or hostname.endswith(".discordapp.com"):
        payload = json.dumps({"content": body_text}).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif hostname == "hooks.slack.com":
        payload = json.dumps({"text": body_text}).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif hostname == "api.telegram.org" and "sendmessage" in path_l:
        payload = json.dumps({"text": body_text}).encode("utf-8")
        headers["Content-Type"] = "application/json"
    else:
        payload = body_text.encode("utf-8")
        headers["Content-Type"] = "text/plain; charset=utf-8"
        headers["Title"] = _sanitize_http_header(title)
        headers["Tags"] = tags
    return payload, headers


def _post_webhook_pinned(url: str, body_text: str, title: str, tags: str, timeout: int = 8) -> dict:
    parsed, hostname, resolved_ips, _port = validate_webhook_url_all(url)
    payload, headers = _format_webhook_payload(parsed, hostname, body_text, title, tags)
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    last_exc: Optional[Exception] = None
    for pinned_ip in resolved_ips:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirectHandler(),
            _PinnedHTTPHandler(pinned_ip),
            _PinnedHTTPSHandler(pinned_ip),
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 200))
            return {"status": "SENT", "http_status": code, "message": body_text}
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError) as exc:
            last_exc = exc
            continue
    raise last_exc or OSError("Webhook delivery failed on all resolved addresses.")


def _post_digest(url: str, body_text: str, title: str, tags: str, timeout: int = 8) -> dict:
    """Shared SSRF-safe digest sender for morning brief and weekly review webhooks."""
    return _post_webhook_pinned((url or "").strip(), body_text, title, tags, timeout=timeout)


def _morning_digest_signature(adaptation: dict, push_action: str = "") -> str:
    wo = adaptation.get("workout") or {}
    raw = json.dumps({
        "date": adaptation.get("date"),
        "status": adaptation.get("status"),
        "adapted_type": adaptation.get("adapted_type"),
        "title": wo.get("title"),
        "duration_min": int(round(float(wo.get("duration_min") or 0))),
    }, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def send_morning_digest_webhook(
    webhook_url: str,
    adaptation: dict,
    weather_info: Optional[dict] = None,
    push_action: str = "PUSHED",
    timeout: int = 8,
) -> dict:
    """
    Sends a concise morning digest notification to ntfy.sh, Discord, Slack, Telegram, or any generic HTTP webhook.
    Enforces SSRF validation (public IPs only unless RUNBUG_ALLOW_LAN_WEBHOOKS=1, IP pinning, no redirects).
    """
    wo = adaptation.get("workout") or {}
    status = adaptation.get("status", "AS_PLANNED")
    wtype = adaptation.get("adapted_type", "EASY_AEROBIC")
    title = wo.get("title") or wtype
    dur_m = int(round(float(wo.get("duration_min") or 0)))
    summary = wo.get("summary") or ""
    heat_line = ""
    if isinstance(weather_info, dict) and weather_info.get("temp_c") is not None:
        heat_line = f" | Weather: {weather_info['temp_c']}°C (Dew {weather_info.get('dew_point_c', '?')}°C)"
        hw = weather_info.get("heat_window")
        if isinstance(hw, dict) and isinstance(hw.get("best_morning"), dict):
            bm = hw["best_morning"]
            if bm.get("hour_fmt") and bm.get("temp_c") is not None:
                heat_line += f" [Best AM: {bm['hour_fmt']} {bm['temp_c']}°C]"
        c_adv = weather_info.get("condition_advisory")
        if isinstance(c_adv, dict) and c_adv.get("advisory_note"):
            heat_line += f" [{c_adv['advisory_note']}]"
    body_text = (
        f"RunBug Morning Brief ({adaptation.get('date', date.today().isoformat())})\n"
        f"Status: {status} | {title} ({dur_m}m)\n"
        f"{summary}\n"
        f"Intervals.icu: {push_action}{heat_line}"
    )
    return _post_digest(webhook_url, body_text, f"RunBug: {title}", "runner", timeout=timeout)


def send_weekly_digest_webhook(
    webhook_url: str,
    review: dict,
    timeout: int = 8,
) -> dict:
    """Sends a concise Weekly Training Review scorecard to ntfy/Discord/Slack/Telegram/HTTP webhook."""
    tid = review.get("tid") or {}
    comp_str = f"{review['avg_compliance_pct']}%" if review.get("avg_compliance_pct") is not None else "N/A"
    delta_ctl = review.get("ctl_delta", 0.0)
    ctl_sign = "+" if float(delta_ctl or 0.0) >= 0 else ""
    body_text = (
        f"RunBug Weekly Review ({review.get('week_start')} → {review.get('week_end')})\n"
        f"Volume: {review.get('actual_km', 0)} km ({review.get('run_days', 0)} runs) | Vert: +{review.get('actual_vert_m', 0)}m / -{review.get('actual_loss_m', 0)}m\n"
        f"80/20 Split: {tid.get('low_pct', 100)}% Easy / {tid.get('mod_pct', 0)}% Mod / {tid.get('high_pct', 0)}% Hard | Compliance: {comp_str}\n"
        f"Fitness (CTL): {review.get('ctl_start', 0)} → {review.get('ctl_end', 0)} ({ctl_sign}{delta_ctl})\n"
        f"Takeaway: {review.get('takeaway', '')}"
    )
    return _post_digest(
        webhook_url,
        body_text,
        f"RunBug Weekly Review ({review.get('actual_km', 0)} km)",
        "bar_chart,runner",
        timeout=timeout,
    )

def maybe_run_weekly_backup(
    db_path: Optional[str] = None,
    backup_dir: Optional[str] = None,
    keep: int = 4,
    now_ts: Optional[float] = None,
) -> Optional[str]:
    """
    Creates an automated WAL-safe rolling weekly backup (`runbug-weekly-*.db`) whenever
    no weekly backup exists or the latest weekly backup is >= 7 days old.
    """
    db_path = resolve_db_path(db_path)
    if not db_path or not os.path.exists(db_path):
        return None
    bdir = backup_dir or _default_backup_dir(db_path)
    check_ts = time.time() if now_ts is None else float(now_ts)
    if os.path.isdir(bdir):
        weekly_files = [
            os.path.join(bdir, f)
            for f in os.listdir(bdir)
            if f.startswith(("runbug-weekly-", "adaptrun-weekly-")) and f.endswith(".db")
        ]
        if weekly_files:
            mtimes = []
            for p in weekly_files:
                try:
                    mtimes.append(os.path.getmtime(p))
                except OSError:
                    continue
            if mtimes and (check_ts - max(mtimes)) < (7 * 86400):
                return None
    created = create_rolling_backup(bdir, keep=keep, prefix="runbug-weekly", db_path=db_path)
    if created:
        add_system_log("INFO", "backup", f"Created weekly rolling SQLite backup: {os.path.basename(created)}")
    return created

def clear_completed_calibration_schedule(cfg: EngineConfig, activities, today: date, db_path: Optional[str] = None) -> bool:
    """
    Clears and persists a completed (matching test synced) or expired (date passed) opt-in calibration
    test schedule. Shared by morning sync and focus-sync; manual sync applies the same rule.
    """
    db_path = resolve_db_path(db_path)
    with CFG_LOCK:
        sched = getattr(cfg, "scheduled_calibration_test", None)
        if not should_clear_scheduled_calibration_test(sched, activities, today):
            return False
        cfg.scheduled_calibration_test = None
        save_settings(cfg.export_persisted(), db_path=db_path)
    add_system_log("INFO", "calibration", f"Cleared completed/expired scheduled calibration test ({sched.get('test_type')}).")
    return True


def run_focus_delta_sync(
    cfg: EngineConfig,
    lookback_days: int = 3,
    min_interval_sec: int = FOCUS_SYNC_COOLDOWN_SEC,
    now: Optional[datetime] = None,
    force: bool = False,
    db_path: Optional[str] = None,
) -> dict:
    """
    Pull-only 3-day Intervals.icu delta sync triggered automatically when the app opens or regains focus (v5.6.3).
    - Never pushes or overwrites workouts on Intervals.icu.
    - Enforces a server-side cooldown (default 5 min) and single-flight lock.
    - Reports exact `changed` status so the UI refreshes only when new/updated data arrives.
    """
    global _focus_sync_in_progress, _last_focus_sync_ts
    db_path = resolve_db_path(db_path)
    now_dt = now or datetime.now()
    now_ts = now_dt.timestamp()
    cfg_snap = _snapshot_cfg(cfg)

    if not cfg_snap.intervals_api_key:
        return {"status": "SKIPPED", "reason": "Intervals.icu API Key not configured.", "changed": False}

    cooldown = max(0, int(min_interval_sec))
    with _SCHEDULER_LOCK:
        if _focus_sync_in_progress:
            return {"status": "IN_PROGRESS", "changed": False}
        if not force and _last_focus_sync_ts is not None:
            elapsed = now_ts - _last_focus_sync_ts
            if elapsed < cooldown:
                return {
                    "status": "THROTTLED",
                    "changed": False,
                    "retry_after_sec": int(round(cooldown - elapsed)),
                    "last_sync_at": _scheduler_state.get("last_focus_sync_ts"),
                }
        if not _SYNC_PUSH_LOCK.acquire(blocking=False):
            return {"status": "IN_PROGRESS", "changed": False}
        _focus_sync_in_progress = True

    ts_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    succeeded = False
    try:
        today = now_dt.date()
        days_back = max(1, min(14, int(lookback_days)))
        oldest = today - timedelta(days=days_back)

        before_acts = {
            a.activity_id: a.model_dump_json()
            for a in load_activities_since(oldest, db_path)
            if a.activity_date <= today
        }
        before_well = {
            w.day.isoformat(): w.model_dump_json()
            for w in load_wellness_since(oldest, db_path)
            if w.day <= today
        }

        client = IntervalsClient(cfg_snap.intervals_athlete_id or "0", cfg_snap.intervals_api_key)
        acts, well = client.fetch_multi_year(oldest, today)
        failed_chunks = list(getattr(client, "last_failed_chunks", None) or [])
        if failed_chunks:
            add_system_log(
                "WARN",
                "focus-sync",
                f"Focus sync had {len(failed_chunks)} failed chunk(s).",
            )
        if acts:
            # Backfill Open-Meteo ambient weather only for runs not already stored with it; stored values are
            # preserved by the upsert merge, so re-querying them would waste API calls.
            needs_wx = filter_activities_needing_weather(acts, db_path=db_path)
            if needs_wx:
                maybe_backfill_activities_weather(needs_wx, cfg_snap, lookback_days=180)
            save_activities(acts, db_path=db_path)
        if well:
            save_wellness(well, db_path=db_path)

        streams_fetched = 0
        if hasattr(client, "fetch_activity_streams"):
            try:
                all_stored_acts = load_activities(db_path)
                bf_res = backfill_activity_streams(
                    client,
                    all_stored_acts,
                    db_path=db_path,
                    max_per_sync=10,
                    window_days=STREAM_BACKFILL_WINDOW_DAYS,
                    sleep_sec=0.1,
                    today_ref=today,
                    retry_unavailable_if_empty=False,  # Only manual sync retries UNAVAILABLE (no HR-less refetch loops)
                )
                streams_fetched = int(bf_res.get("fetched_ok", 0) or 0)
                if bf_res.get("errors", 0) > 0 and bf_res.get("last_error"):
                    add_system_log("WARN", "focus-sync", f"Stream backfill error: {bf_res['last_error']}")
            except Exception as exc:
                add_system_log("WARN", "focus-sync", f"Stream backfill error: {exc}")

        after_acts = {
            a.activity_id: a.model_dump_json()
            for a in load_activities_since(oldest, db_path)
            if a.activity_date <= today
        }
        after_well = {
            w.day.isoformat(): w.model_dump_json()
            for w in load_wellness_since(oldest, db_path)
            if w.day <= today
        }

        new_act_count = len(set(after_acts.keys()) - set(before_acts.keys()))
        try:
            clear_completed_calibration_schedule(cfg, acts, today, db_path=db_path)
        except Exception as exc:
            add_system_log("WARN", "focus-sync", f"Calibration schedule clear failed: {exc}")
        hc_saved = 0
        need_hc = new_act_count > 0 or len(load_hr_curve_points(db_path=db_path)) == 0
        if need_hc and hasattr(client, "fetch_run_hr_curves"):
            try:
                hc_pts = fetch_hr_curves_logged(client, "focus-sync")
                if hc_pts:
                    hc_saved = save_hr_curve_points(hc_pts, db_path=db_path)
            except Exception as exc:
                add_system_log("WARN", "focus-sync", f"HR curve save failed: {exc}")
        acts_changed = before_acts != after_acts
        well_changed = before_well != after_well
        changed = bool(acts_changed or well_changed or streams_fetched > 0 or hc_saved > 0)

        succeeded = True
        if changed:
            add_system_log(
                "INFO",
                "focus-sync",
                f"Auto focus sync pulled {len(acts)} activities ({new_act_count} new) & {len(well)} wellness days "
                f"({days_back}d lookback, HR curves={hc_saved}, streams={streams_fetched}, pull-only).",
            )
        return {
            "status": "SYNCED",
            "changed": changed,
            "new_activities": new_act_count,
            "activities_fetched": len(acts),
            "wellness_days_fetched": len(well),
            "hr_curves_saved": hc_saved,
            "streams_fetched": streams_fetched,
            "last_sync_at": ts_str,
            "cooldown_sec": cooldown,
        }
    finally:
        with _SCHEDULER_LOCK:
            _last_focus_sync_ts = now_ts
            if succeeded:
                _scheduler_state["last_focus_sync_ts"] = ts_str
            _focus_sync_in_progress = False
        _SYNC_PUSH_LOCK.release()

def run_morning_sync_and_push(cfg: EngineConfig, now: Optional[datetime] = None) -> dict:
    """
    Runs daily delta-sync + self-adapting workout selection + idempotent Intervals.icu push.
    Tracks late-arriving biometrics (30m retry until 09:00) and exponential backoff on errors.
    Serialized via `_SYNC_PUSH_LOCK` so concurrent morning ticks / manual pushes cannot race.
    """
    with _SYNC_PUSH_LOCK:
        return _run_morning_sync_and_push_locked(cfg, now=now)

def _run_morning_sync_and_push_locked(cfg: EngineConfig, now: Optional[datetime] = None) -> dict:
    now_dt = now or datetime.now()
    today = now_dt.date()
    today_str = today.isoformat()
    cfg_snap = _snapshot_cfg(cfg)

    if not cfg_snap.intervals_api_key:
        with _SCHEDULER_LOCK:
            _scheduler_state["last_status"] = "SKIPPED (No API Key)"
        add_system_log("WARN", "scheduler", "Morning sync skipped: Intervals.icu API Key not configured.")
        return {"status": "SKIPPED", "reason": "Intervals.icu API Key not configured.", "biometrics_missing": False}

    try:
        client = IntervalsClient(cfg_snap.intervals_athlete_id or "0", cfg_snap.intervals_api_key)
        acts, well = client.fetch_multi_year(today - timedelta(days=7), today)
        failed_chunks = list(getattr(client, "last_failed_chunks", None) or [])
        if failed_chunks:
            add_system_log(
                "WARN",
                "scheduler",
                f"Morning sync had {len(failed_chunks)} failed chunk(s).",
            )
        if acts:
            needs_wx = filter_activities_needing_weather(acts, db_path=resolve_db_path())
            if needs_wx:
                maybe_backfill_activities_weather(needs_wx, cfg_snap, lookback_days=180)
            save_activities(acts)
        if well:
            save_wellness(well)
        try:
            pc_pts = client.fetch_run_pace_curves()
            if pc_pts:
                save_pace_curve_points(pc_pts)
        except Exception:
            pass
        try:
            hc_pts = fetch_hr_curves_logged(client, "scheduler")
            if hc_pts:
                save_hr_curve_points(hc_pts)
        except Exception as exc:
            add_system_log("WARN", "scheduler", f"HR curve save failed: {exc}")
        if cfg_snap.sync_intervals_races:
            try:
                race_end = today + timedelta(days=365)
                icu_races = client.fetch_race_events(today, race_end)
                if icu_races:
                    save_synced_races(icu_races)
                prune_missing_icu_races(today, race_end, {r.race_id for r in icu_races})
            except Exception as exc:
                add_system_log("WARN", "scheduler", f"Morning race event sync skipped (existing races kept): {exc}")

        raw_all = load_activities()
        try:
            if clear_completed_calibration_schedule(cfg, acts, today):
                cfg_snap = _snapshot_cfg(cfg)
        except Exception as exc:
            add_system_log("WARN", "scheduler", f"Calibration schedule clear failed: {exc}")
        if hasattr(client, "fetch_activity_streams"):
            try:
                backfill_activity_streams(
                    client,
                    raw_all,
                    db_path=resolve_db_path(),
                    max_per_sync=15,
                    window_days=STREAM_BACKFILL_WINDOW_DAYS,
                    sleep_sec=0.1,
                    today_ref=today,
                    retry_unavailable_if_empty=False,  # Only manual sync retries UNAVAILABLE (no HR-less refetch loops)
                )
            except Exception as exc:
                add_system_log("WARN", "scheduler", f"Morning stream backfill error: {exc}")
        all_well = load_wellness()
        today_w = next((w for w in all_well if w.day == today), None)
        biometrics_missing = (today_w is None) or (today_w.hrv_rmssd is None) or (today_w.sleep_hours is None)

        weather_info = fetch_weather_for_config(cfg_snap)
        bundle = build_today_bundle(
            cfg_snap=cfg_snap,
            planned_type="AUTO",
            modality=cfg_snap.training_modality,
            horizon_weeks=52,
            today=today,
            db_path=resolve_db_path(),
            weather_info=weather_info,
            fetch_weather=False,
            persist_plan=True,
            allow_cold_start_row=False,
        )
        if bundle.get("empty"):
            with _SCHEDULER_LOCK:
                _scheduler_state["last_run_date"] = today_str
                _scheduler_state["last_attempt_ts"] = now_dt.isoformat()
                _scheduler_state["biometrics_pending"] = biometrics_missing
                _scheduler_state["consecutive_errors"] = 0
                _scheduler_state["next_retry_after"] = None
                _scheduler_state["last_status"] = "SKIPPED (No Metrics)"
            try:
                save_setting_key(LAST_RUN_DATE_KEY, today_str)
            except Exception:
                pass
            add_system_log("WARN", "scheduler", "Morning sync completed, but no wellness or activity metrics exist yet.")
            return {"status": "SKIPPED", "reason": "No wellness or activity metrics available.", "biometrics_missing": biometrics_missing}

        all_acts = bundle["sanitized"]
        metrics = bundle["metrics"]
        zones = bundle["zones"]
        prescriptions = bundle["prescriptions"]
        adaptation = bundle["adaptation"]

        push_days = int(cfg_snap.push_horizon_days) if int(cfg_snap.push_horizon_days) in (1, 3, 7) else 1
        already_done = adaptation.get("status") == "COMPLETED_TODAY"
        if not already_done:
            save_prescriptions([build_prescription_record(adaptation, zones)])
        if push_days > 1:
            items = workouts_to_push(bundle, push_days)
            push_resp = client.push_schedule_horizon(items, run_hour=cfg_snap.preferred_run_hour)
            failed_days = list(push_resp.get("failed_days") or []) if isinstance(push_resp, dict) else []
            if failed_days:
                add_system_log(
                    "WARN",
                    "scheduler",
                    f"Morning horizon push had {len(failed_days)} failed day(s): "
                    + ", ".join(str(fd.get("date")) for fd in failed_days),
                )
            push_resp["action"] = f"SYNCED_{len(items)}D_UPCOMING" if already_done else f"SYNCED_{push_days}D"
        elif already_done:
            push_resp = {"action": "COMPLETED_TODAY"}
        else:
            push_resp = client.push_daily_workout(
                today,
                adaptation["workout"]["title"],
                adaptation["workout"]["intervals_icu_syntax"],
                workout_type=adaptation["adapted_type"],
                run_hour=cfg_snap.preferred_run_hour,
            )

        with _SCHEDULER_LOCK:
            is_retry = (_scheduler_state["last_run_date"] == today_str)
            _scheduler_state["last_run_date"] = today_str
            _scheduler_state["last_attempt_ts"] = now_dt.isoformat()
            _scheduler_state["biometrics_pending"] = biometrics_missing
            _scheduler_state["retry_count_today"] = (_scheduler_state["retry_count_today"] + 1) if is_retry else 0
            _scheduler_state["consecutive_errors"] = 0
            _scheduler_state["next_retry_after"] = None
            bio_note = " (biometrics pending; retry in 30m until 09:00)" if biometrics_missing else ""
            _scheduler_state["last_status"] = f"{push_resp.get('action', 'PUSHED')}: {adaptation['workout']['title']}{bio_note}"

        try:
            save_setting_key(LAST_RUN_DATE_KEY, today_str)
        except Exception:
            pass

        try:
            maybe_run_weekly_backup()
        except Exception as bak_exc:
            add_system_log("WARN", "backup", f"Weekly rolling backup skipped: {bak_exc}")

        if cfg_snap.notification_webhook_url:
            push_action_str = str(push_resp.get("action", "PUSHED"))
            digest_sig = _morning_digest_signature(adaptation, push_action_str)
            try:
                prev_sig = load_setting_key(LAST_MORNING_DIGEST_SIG_KEY, default="")
            except Exception:
                prev_sig = ""
            if digest_sig != prev_sig:
                try:
                    send_morning_digest_webhook(
                        cfg_snap.notification_webhook_url,
                        adaptation,
                        weather_info=weather_info,
                        push_action=push_action_str,
                    )
                    try:
                        save_setting_key(LAST_MORNING_DIGEST_SIG_KEY, digest_sig)
                    except Exception:
                        pass
                    add_system_log("INFO", "webhook", "Sent morning digest notification webhook.")
                except Exception as wh_exc:
                    add_system_log("WARN", "webhook", f"Morning digest webhook failed: {wh_exc}")
            else:
                add_system_log("INFO", "webhook", "Skipped duplicate morning digest webhook (workout unchanged).")

            # Optional Weekly Review digest sent once every Monday morning after Sunday's run syncs
            if (
                cfg_snap.enable_weekly_digest_webhook
                and today.weekday() == 0
                and cfg_snap.last_weekly_digest_date != today_str
            ):
                try:
                    wk_rev = compute_weekly_review(metrics, all_acts, zones_info=zones, prescriptions=prescriptions, today=today)
                    if wk_rev:
                        send_weekly_digest_webhook(cfg_snap.notification_webhook_url, wk_rev)
                        with CFG_LOCK:
                            cfg.last_weekly_digest_date = today_str
                            save_settings(cfg.export_persisted())
                        add_system_log("INFO", "webhook", f"Sent weekly training review digest ({wk_rev['week_start']} to {wk_rev['week_end']}).")
                except Exception as wd_exc:
                    add_system_log("WARN", "webhook", f"Weekly digest webhook failed: {wd_exc}")

        add_system_log(
            "INFO",
            "scheduler",
            f"Synced {len(acts)} activities & {len(well)} wellness days; {push_resp.get('action', 'pushed').lower()} '{adaptation['workout']['title']}' ({adaptation['adapted_type']}) to Intervals.icu.{bio_note}",
        )
        logger.info("Morning sync & watch push completed: %s", adaptation["workout"]["title"])
        return {
            "status": "PUSHED",
            "planned_type": adaptation["adapted_type"],
            "biometrics_missing": biometrics_missing,
            "adaptation": adaptation,
            "intervals_event": push_resp,
        }
    except Exception as exc:
        with _SCHEDULER_LOCK:
            err_n = int(_scheduler_state.get("consecutive_errors", 0)) + 1
            backoff_min = ERROR_BACKOFF_STEPS_MIN[min(err_n - 1, len(ERROR_BACKOFF_STEPS_MIN) - 1)]
            _scheduler_state["consecutive_errors"] = err_n
            _scheduler_state["last_attempt_ts"] = now_dt.isoformat()
            _scheduler_state["next_retry_after"] = (now_dt + timedelta(minutes=backoff_min)).isoformat()
            _scheduler_state["last_status"] = f"ERROR (retry in {backoff_min}m): {exc}"
        add_system_log("ERROR", "scheduler", f"Morning sync failed (attempt #{err_n}, backoff {backoff_min}m): {exc}")
        raise

def run_scheduler_tick(cfg: EngineConfig, now: Optional[datetime] = None) -> Optional[dict]:
    """
    Evaluates one scheduler tick at `now`:
    - Respects exponential error backoff (`next_retry_after`).
    - Runs primary morning sync anywhere in the catch-up window `[auto_sync_hour, 10:00)`
      (or exact `auto_sync_hour` if configured >= 10) when not yet run today.
    - If today's sync ran but HRV or sleep was missing (`biometrics_pending=True`), retries
      every 30 minutes until 09:00 local time.
    """
    now_dt = now or datetime.now()
    today_str = now_dt.date().isoformat()

    with _SCHEDULER_LOCK:
        next_retry_str = _scheduler_state.get("next_retry_after")
        if next_retry_str:
            try:
                if now_dt < datetime.fromisoformat(next_retry_str):
                    return None
            except ValueError:
                pass
        last_run_date = _scheduler_state["last_run_date"]
        biometrics_pending = _scheduler_state["biometrics_pending"]
        last_ts_str = _scheduler_state.get("last_attempt_ts")

    sync_hr = _snapshot_cfg(cfg).auto_sync_hour
    if last_run_date is None:
        try:
            persisted_last = load_setting_key(LAST_RUN_DATE_KEY, default=None)
        except Exception:
            persisted_last = None
        if persisted_last:
            last_run_date = str(persisted_last)[:10]
            with _SCHEDULER_LOCK:
                if _scheduler_state["last_run_date"] is None:
                    _scheduler_state["last_run_date"] = last_run_date

    in_primary_window = (
        (sync_hr <= now_dt.hour < CATCHUP_CUTOFF_HOUR)
        if sync_hr < CATCHUP_CUTOFF_HOUR
        else (now_dt.hour == sync_hr)
    )

    if last_run_date != today_str:
        if in_primary_window:
            try:
                return run_morning_sync_and_push(cfg, now=now_dt)
            except Exception:
                return None
        return None

    if biometrics_pending:
        if now_dt.hour >= BIOMETRIC_RETRY_CUTOFF_HOUR:
            with _SCHEDULER_LOCK:
                _scheduler_state["biometrics_pending"] = False
            add_system_log("INFO", "scheduler", "Biometric retry window closed at 09:00 local time.")
            return None
        if last_ts_str:
            last_dt = datetime.fromisoformat(last_ts_str)
            if (now_dt - last_dt) >= timedelta(minutes=BIOMETRIC_RETRY_INTERVAL_MIN):
                try:
                    return run_morning_sync_and_push(cfg, now=now_dt)
                except Exception:
                    return None
    return None

def _scheduler_loop(cfg: EngineConfig, stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            run_scheduler_tick(cfg)
        except Exception as exc:
            logger.exception("Morning auto-sync tick failed: %s", exc)
        # Event-based wait returns immediately on stop_background_scheduler()
        stop_event.wait(60.0)

def start_background_scheduler(cfg: EngineConfig) -> dict:
    global _scheduler_thread, _scheduler_stop_event
    cfg_snap = _snapshot_cfg(cfg)
    with _SCHEDULER_LOCK:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return dict(_scheduler_state)
        ev = threading.Event()
        _scheduler_stop_event = ev
        _scheduler_state["running"] = True
        _scheduler_state["auto_sync_hour"] = cfg_snap.auto_sync_hour
        thread = threading.Thread(
            target=_scheduler_loop,
            args=(cfg, ev),
            daemon=True,
            name="runbug-auto-sync",
        )
        _scheduler_thread = thread
        thread.start()
    add_system_log("INFO", "scheduler", f"Background auto-sync scheduler started (daily at {cfg_snap.auto_sync_hour:02d}:00; catch-up until 10:00; 30m biometric retry until 09:00).")
    return get_scheduler_status()

def stop_background_scheduler(timeout: float = 5.0) -> None:
    global _scheduler_thread, _scheduler_stop_event
    with _SCHEDULER_LOCK:
        _scheduler_state["running"] = False
        ev = _scheduler_stop_event
        thread = _scheduler_thread
        _scheduler_stop_event = None
        _scheduler_thread = None
    if ev is not None:
        ev.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)

def get_scheduler_status() -> dict:
    with _SCHEDULER_LOCK:
        return dict(_scheduler_state)
