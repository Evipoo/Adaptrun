"""Browser E2E test for the built-in /login page, HttpOnly cookie session, and Sign Out on mobile viewport."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

sync_api = pytest.importorskip(
    "playwright.sync_api",
    reason="Playwright for Python not installed (pip install -r requirements-dev.txt)",
)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOBILE = {"width": 390, "height": 844}
pytestmark = pytest.mark.browser


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def auth_server():
    port = _free_port()
    td = tempfile.mkdtemp(prefix="runbug-auth-browser-")
    env = dict(
        os.environ,
        RUNBUG_DB_PATH=os.path.join(td, "test.db"),
        RUNBUG_DEMO="1",
        RUNBUG_AUTH_TOKEN="browser-e2e-passphrase",
        RUNBUG_INSTANCE_NAME="Evan",
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"uvicorn exited early: {proc.stderr.read().decode(errors='replace')[-2000:]}")
        try:
            urllib.request.urlopen(f"{base}/manifest.json", timeout=5).read()
            break
        except Exception:
            time.sleep(0.5)
    else:
        proc.terminate()
        pytest.fail("uvicorn did not become ready within 60s")
    yield base
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    shutil.rmtree(td, ignore_errors=True)


def test_mobile_login_flow_and_sign_out(auth_server):
    errors = []
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport=MOBILE)
        page = ctx.new_page()
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.on("console", lambda msg: errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None)

        # Visiting / unauthenticated redirects to /login
        page.goto(auth_server + "/", wait_until="networkidle")
        assert page.url.endswith("/login")
        body_txt = page.text_content("body")
        assert "RunBug" in body_txt and "EVAN" in body_txt

        # Show/Hide toggle works
        pw_input = page.locator("#loginPassword")
        assert pw_input.get_attribute("type") == "password"
        page.click("#togglePwBtn")
        assert pw_input.get_attribute("type") == "text"
        page.click("#togglePwBtn")
        assert pw_input.get_attribute("type") == "password"

        # Invalid passphrase shows inline error alert (expected 401 response)
        pw_input.fill("wrong-pass")
        page.click("button[type='submit']")
        page.wait_for_selector(".login-error")
        assert "Incorrect passphrase" in page.text_content(".login-error")
        errors.clear()

        # Valid passphrase signs in and loads dashboard with zero console/page errors
        page.locator("#loginPassword").fill("browser-e2e-passphrase")
        page.click("button[type='submit']")
        page.wait_for_selector("#heroTodayCard")
        assert not page.url.endswith("/login")

        # Session cookie is HttpOnly (not exposed to document.cookie)
        js_cookies = page.evaluate("document.cookie")
        assert "runbug_session" not in js_cookies
        assert "browser-e2e-passphrase" not in js_cookies

        # Sign Out button is visible in System tab and logs out cleanly
        page.click("button[data-tab='system']")
        sign_out = page.locator("#signOutBtn")
        sign_out.wait_for(state="visible", timeout=10000)
        sign_out.click()
        page.wait_for_url("**/login", timeout=10000)
        assert page.url.endswith("/login")

        browser.close()
    assert not errors, f"Unexpected browser errors: {errors}"
