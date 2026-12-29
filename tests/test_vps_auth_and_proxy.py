"""Tests for built-in HttpOnly session login, reverse-proxy HTTPS CSRF handling, rate limiting, and PWA/VPS assets."""

import os
import tempfile

from fastapi.testclient import TestClient

import backend.auth as AUTH
import backend.database as DB
import backend.main as M
import entrypoint


def test_entrypoint_proxy_header_flags(monkeypatch):
    base = ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

    monkeypatch.delenv("ADAPTRUN_TRUST_PROXY_HEADERS", raising=False)
    monkeypatch.delenv("ADAPTRUN_FORWARDED_ALLOW_IPS", raising=False)
    assert entrypoint._apply_proxy_header_flags(base) == base

    monkeypatch.setenv("ADAPTRUN_TRUST_PROXY_HEADERS", "1")
    with_proxy = entrypoint._apply_proxy_header_flags(base)
    assert "--proxy-headers" in with_proxy
    idx = with_proxy.index("--forwarded-allow-ips")
    assert with_proxy[idx + 1] == entrypoint.DEFAULT_FORWARDED_ALLOW_IPS

    # Idempotent if already supplied and respects custom allowlist
    monkeypatch.setenv("ADAPTRUN_FORWARDED_ALLOW_IPS", "172.18.0.2")
    custom = entrypoint._apply_proxy_header_flags(base)
    assert custom[custom.index("--forwarded-allow-ips") + 1] == "172.18.0.2"
    assert entrypoint._apply_proxy_header_flags(custom) == custom

    # Does not mutate non-uvicorn commands
    assert entrypoint._apply_proxy_header_flags(["python", "-V"]) == ["python", "-V"]


def test_session_cookie_mint_verify_and_rotation():
    tok = "super-secret-passphrase-123"
    cookie = AUTH.mint_session_cookie(tok, now=1_000_000, max_age=3600)
    assert AUTH.verify_session_cookie(cookie, tok, now=1_000_500) is True
    # Expired session fails
    assert AUTH.verify_session_cookie(cookie, tok, now=1_003_600) is False
    # Tampered signature fails
    assert AUTH.verify_session_cookie(cookie + "x", tok, now=1_000_500) is False
    # Rotating ADAPTRUN_AUTH_TOKEN immediately invalidates existing cookies
    assert AUTH.verify_session_cookie(cookie, "rotated-secret", now=1_000_500) is False


def test_reverse_proxy_https_csrf_and_secure_cookie(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "proxy.db")
        orig_db = DB.DB_PATH
        AUTH.reset_login_rate_limiter()
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)
            monkeypatch.setenv("ADAPTRUN_AUTH_TOKEN", "proxy-pass-999")
            monkeypatch.setenv("ADAPTRUN_ALLOWED_HOSTS", "evan.run.example.com")
            monkeypatch.delenv("ADAPTRUN_TRUST_PROXY_HEADERS", raising=False)

            client = TestClient(M.app)
            # Without ADAPTRUN_TRUST_PROXY_HEADERS=1, X-Forwarded-Proto: https is ignored -> 403 CSRF mismatch
            r_untrusted = client.post(
                "/api/auth/login",
                json={"password": "proxy-pass-999"},
                headers={
                    "Host": "evan.run.example.com",
                    "Origin": "https://evan.run.example.com",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert r_untrusted.status_code == 403

            # With ADAPTRUN_TRUST_PROXY_HEADERS=1, same-origin HTTPS behind Caddy succeeds and marks cookie Secure
            monkeypatch.setenv("ADAPTRUN_TRUST_PROXY_HEADERS", "1")
            r_ok = client.post(
                "/api/auth/login",
                json={"password": "proxy-pass-999"},
                headers={
                    "Host": "evan.run.example.com",
                    "Origin": "https://evan.run.example.com",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert r_ok.status_code == 200
            set_cookie = r_ok.headers.get("set-cookie", "")
            assert "adaptrun_session=" in set_cookie
            assert "HttpOnly" in set_cookie
            assert "Secure" in set_cookie

            # Cross-origin HTTPS is STILL rejected with 403 even when proxy headers are trusted
            r_evil = client.post(
                "/api/shoes/role",
                json={"gear_id": "g1", "role": "DAILY"},
                headers={
                    "Host": "evan.run.example.com",
                    "Origin": "https://evil.example",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert r_evil.status_code == 403

            # Same-origin mutating API call succeeds when proxy forwards the browser's Secure cookie over internal HTTP
            session_cookie_val = r_ok.cookies.get(AUTH.SESSION_COOKIE_NAME)
            assert session_cookie_val
            r_write = client.post(
                "/api/shoes/role",
                json={"gear_id": "g1", "role": "DAILY"},
                headers={
                    "Host": "evan.run.example.com",
                    "Origin": "https://evan.run.example.com",
                    "X-Forwarded-Proto": "https",
                    "Cookie": f"{AUTH.SESSION_COOKIE_NAME}={session_cookie_val}",
                },
            )
            assert r_write.status_code == 200
        finally:
            DB.DB_PATH = orig_db
            AUTH.reset_login_rate_limiter()


def test_login_form_flow_logout_and_rate_limiting(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "auth.db")
        orig_db = DB.DB_PATH
        AUTH.reset_login_rate_limiter()
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)
            monkeypatch.setenv("ADAPTRUN_AUTH_TOKEN", "my-runner-pass")
            monkeypatch.setenv("ADAPTRUN_INSTANCE_NAME", "Evan")
            monkeypatch.setenv("ADAPTRUN_TRUST_PROXY_HEADERS", "1")

            client = TestClient(M.app)

            # Unauthenticated GET / redirects to /login
            r_root = client.get("/", follow_redirects=False)
            assert r_root.status_code == 302
            assert r_root.headers["location"] == "/login"

            # Auth status reports auth_enabled=True, authenticated=False
            r_st = client.get("/api/auth/status")
            assert r_st.status_code == 200
            assert r_st.json() == {"auth_enabled": True, "authenticated": False, "instance_name": "Evan"}

            # GET /login renders dark login page with instance label and password-manager fields
            r_login_page = client.get("/login")
            assert r_login_page.status_code == 200
            assert "ADAPTRUN // EVAN" in r_login_page.text
            assert 'autocomplete="current-password"' in r_login_page.text
            assert "no-store" in r_login_page.headers.get("cache-control", "")

            # Wrong passphrase returns 401 and renders error alert
            r_bad = client.post("/login", data={"password": "wrong"}, headers={"X-Forwarded-For": "203.0.113.10"})
            assert r_bad.status_code == 401
            assert "Incorrect passphrase" in r_bad.text
            assert AUTH.SESSION_COOKIE_NAME not in client.cookies

            # Valid passphrase redirects 303 -> / and sets HttpOnly session cookie
            r_good = client.post(
                "/login",
                data={"password": "my-runner-pass"},
                headers={"X-Forwarded-For": "203.0.113.10"},
                follow_redirects=False,
            )
            assert r_good.status_code == 303
            assert r_good.headers["location"] == "/"
            assert "HttpOnly" in r_good.headers.get("set-cookie", "")

            # Authenticated GET / and /api/dashboard succeed
            assert client.get("/").status_code == 200
            r_dash = client.get("/api/dashboard")
            assert r_dash.status_code == 200
            assert r_dash.json()["system"]["auth_enabled"] is True
            assert r_dash.json()["system"]["instance_name"] == "Evan"

            # Token rotation immediately invalidates active session cookie
            monkeypatch.setenv("ADAPTRUN_AUTH_TOKEN", "rotated-pass-2")
            assert client.get("/api/dashboard").status_code == 401
            assert client.get("/", follow_redirects=False).status_code == 302
            monkeypatch.setenv("ADAPTRUN_AUTH_TOKEN", "my-runner-pass")

            # Logout clears cookie
            r_out = client.post("/api/auth/logout")
            assert r_out.status_code == 200
            assert client.get("/api/dashboard").status_code == 401

            # Rate limiting triggers after LOGIN_MAX_FAILURES from the same IP
            attacker_hdr = {"X-Forwarded-For": "198.51.100.77"}
            for _ in range(AUTH.LOGIN_MAX_FAILURES):
                resp = client.post("/api/auth/login", json={"password": "nope"}, headers=attacker_hdr)
                assert resp.status_code == 401
            r_limited = client.post("/api/auth/login", json={"password": "my-runner-pass"}, headers=attacker_hdr)
            assert r_limited.status_code == 429
            assert int(r_limited.headers.get("retry-after", "0")) >= 1

            # Different IP is unaffected by attacker's rate limit
            r_other_ip = client.post(
                "/api/auth/login",
                json={"password": "my-runner-pass"},
                headers={"X-Forwarded-For": "198.51.100.88"},
            )
            assert r_other_ip.status_code == 200
        finally:
            DB.DB_PATH = orig_db
            AUTH.reset_login_rate_limiter()


def test_pwa_manifest_icons_and_vps_deploy_files(monkeypatch):
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN", raising=False)
    client = TestClient(M.app)
    r_man = client.get("/manifest.json")
    assert r_man.status_code == 200
    man = r_man.json()
    sizes = {ic["sizes"] for ic in man["icons"]}
    assert "192x192" in sizes and "512x512" in sizes
    for ic in man["icons"]:
        r_ic = client.get(ic["src"])
        assert r_ic.status_code == 200
        if ic["type"] == "image/png":
            assert r_ic.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Apple touch icon reachable
    r_apple = client.get("/static/apple-touch-icon.png")
    assert r_apple.status_code == 200 and r_apple.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Service worker skips caching /login
    r_sw = client.get("/sw.js")
    assert r_sw.status_code == 200
    assert '"/login"' in r_sw.text and "!resp.redirected" in r_sw.text

    # VPS deployment kit files exist
    root = os.path.dirname(os.path.dirname(__file__))
    for rel in (
        "deploy/vps/docker-compose.yml",
        "deploy/vps/Caddyfile",
        "deploy/vps/.env.example",
        "deploy/vps/instance.env.example",
        "deploy/vps/add-instance.sh",
        "deploy/vps/backup-instances.sh",
        "docs/vps-multi-user-deploy.md",
    ):
        assert os.path.isfile(os.path.join(root, rel)), f"Missing {rel}"
