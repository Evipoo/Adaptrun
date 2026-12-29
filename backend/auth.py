"""Authentication, signed HttpOnly session cookies, proxy-HTTPS helpers, and login rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote

SESSION_COOKIE_NAME = "adaptrun_session"
LEGACY_TOKEN_COOKIE_NAME = "adaptrun_token"
SESSION_MAX_AGE_SEC = 30 * 24 * 3600  # 30 days

LOGIN_WINDOW_SEC = 15 * 60
LOGIN_MAX_FAILURES = 10
_MAX_TRACKED_IPS = 4096

_RATE_LOCK = threading.Lock()
_FAILED_ATTEMPTS: Dict[str, List[float]] = {}


def get_auth_token() -> str:
    return os.getenv("ADAPTRUN_AUTH_TOKEN", "").strip()


def is_auth_enabled() -> bool:
    return bool(get_auth_token())


def get_instance_name() -> str:
    return os.getenv("ADAPTRUN_INSTANCE_NAME", "").strip()


def trust_proxy_headers() -> bool:
    return os.getenv("ADAPTRUN_TRUST_PROXY_HEADERS", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def effective_request_scheme(request) -> str:
    """Returns 'https' or 'http', respecting X-Forwarded-Proto only when ADAPTRUN_TRUST_PROXY_HEADERS=1."""
    if trust_proxy_headers():
        xfp = (request.headers.get("x-forwarded-proto") or "").strip()
        if xfp:
            first = xfp.split(",", 1)[0].strip().lower()
            if first in ("http", "https"):
                return first
    return (getattr(getattr(request, "url", None), "scheme", None) or "http").lower()


def client_ip_for_rate_limit(request) -> str:
    if trust_proxy_headers():
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            first = xff.split(",", 1)[0].strip()
            if first:
                return first
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    return str(host or "unknown")


def _session_key(expected_token: str) -> bytes:
    return hashlib.sha256(b"adaptrun-session-v1:" + expected_token.encode("utf-8")).digest()


def mint_session_cookie(
    expected_token: str,
    *,
    now: Optional[int] = None,
    max_age: int = SESSION_MAX_AGE_SEC,
) -> str:
    exp = int(time.time() if now is None else now) + int(max_age)
    nonce = secrets.token_urlsafe(18)
    payload = f"v1.{exp}.{nonce}"
    mac = hmac.new(_session_key(expected_token), payload.encode("ascii"), hashlib.sha256).digest()
    sig = base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")
    return f"{payload}.{sig}"


def verify_session_cookie(
    cookie_value: str,
    expected_token: str,
    *,
    now: Optional[int] = None,
) -> bool:
    if not cookie_value or not expected_token:
        return False
    parts = cookie_value.strip().split(".")
    if len(parts) != 4:
        return False
    ver, exp_str, nonce, sig = parts
    if ver != "v1" or not exp_str.isdigit() or not nonce or not sig:
        return False
    cur_ts = int(time.time() if now is None else now)
    if int(exp_str) <= cur_ts:
        return False
    payload = f"{ver}.{exp_str}.{nonce}"
    mac = hmac.new(_session_key(expected_token), payload.encode("ascii"), hashlib.sha256).digest()
    expected_sig = base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")
    return hmac.compare_digest(sig, expected_sig)


def extract_direct_token(request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    hdr = request.headers.get("x-adaptrun-token")
    if hdr:
        return hdr.strip()
    return unquote(request.cookies.get(LEGACY_TOKEN_COOKIE_NAME) or "").strip()


def is_request_authenticated(request, expected_token: Optional[str] = None) -> bool:
    expected = get_auth_token() if expected_token is None else expected_token.strip()
    if not expected:
        return True
    direct = extract_direct_token(request)
    if direct and hmac.compare_digest(direct.encode("utf-8"), expected.encode("utf-8")):
        return True
    session_val = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if session_val and verify_session_cookie(session_val, expected):
        return True
    return False


def verify_password(supplied: str, expected_token: Optional[str] = None) -> bool:
    expected = get_auth_token() if expected_token is None else expected_token.strip()
    if not expected:
        return True
    candidate = (supplied or "").strip()
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def set_session_cookie(response, expected_token: str, *, secure: bool) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=mint_session_cookie(expected_token),
        max_age=SESSION_MAX_AGE_SEC,
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure,
    )


def clear_auth_cookies(response, *, secure: bool) -> None:
    for name in (SESSION_COOKIE_NAME, LEGACY_TOKEN_COOKIE_NAME):
        response.delete_cookie(
            key=name,
            path="/",
            httponly=(name == SESSION_COOKIE_NAME),
            samesite="lax",
            secure=secure,
        )


def _prune_attempts(attempts: List[float], now: float) -> List[float]:
    cutoff = now - LOGIN_WINDOW_SEC
    return [ts for ts in attempts if ts > cutoff]


def check_login_rate_limit(ip: str, *, now: Optional[float] = None) -> Tuple[bool, int]:
    """Returns (allowed, retry_after_seconds)."""
    cur = time.monotonic() if now is None else now
    with _RATE_LOCK:
        attempts = _prune_attempts(_FAILED_ATTEMPTS.get(ip, []), cur)
        if attempts:
            _FAILED_ATTEMPTS[ip] = attempts
        else:
            _FAILED_ATTEMPTS.pop(ip, None)
        if len(attempts) >= LOGIN_MAX_FAILURES:
            retry_after = max(1, int(LOGIN_WINDOW_SEC - (cur - attempts[0])) + 1)
            return False, retry_after
        return True, 0


def record_login_failure(ip: str, *, now: Optional[float] = None) -> None:
    cur = time.monotonic() if now is None else now
    with _RATE_LOCK:
        if len(_FAILED_ATTEMPTS) >= _MAX_TRACKED_IPS and ip not in _FAILED_ATTEMPTS:
            stale_ips = [k for k, v in _FAILED_ATTEMPTS.items() if not _prune_attempts(v, cur)]
            for k in stale_ips:
                _FAILED_ATTEMPTS.pop(k, None)
            if len(_FAILED_ATTEMPTS) >= _MAX_TRACKED_IPS:
                _FAILED_ATTEMPTS.pop(next(iter(_FAILED_ATTEMPTS)))
        attempts = _prune_attempts(_FAILED_ATTEMPTS.get(ip, []), cur)
        attempts.append(cur)
        _FAILED_ATTEMPTS[ip] = attempts


def clear_login_failures(ip: str) -> None:
    with _RATE_LOCK:
        _FAILED_ATTEMPTS.pop(ip, None)


def reset_login_rate_limiter() -> None:
    with _RATE_LOCK:
        _FAILED_ATTEMPTS.clear()
