"""Browser tests for the mobile Calendar (Rolling / Block) and header chips (issue #2).

These drive the real app in headless Chromium and assert what a person sees, not source strings.
They start uvicorn on an empty temporary database (the demo seed loads automatically).

Requires the dev dependency: pip install -r requirements-dev.txt && python -m playwright install chromium
Skipped with a reason when Playwright or a Chromium build is not available.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date, timedelta

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright for Python not installed (pip install -r requirements-dev.txt)")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOBILE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 900}
MODE_KEY = "runbug.calMobileMode"

pytestmark = pytest.mark.browser


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    td = tempfile.mkdtemp(prefix="runbug-browser-")
    env = dict(os.environ, RUNBUG_DB_PATH=os.path.join(td, "test.db"), RUNBUG_DEMO="1")
    env.pop("RUNBUG_AUTH_TOKEN", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"uvicorn exited early: {proc.stderr.read().decode(errors='replace')[-2000:]}")
        try:
            urllib.request.urlopen(f"{base}/api/calendar?weeks=2&past_weeks=1", timeout=5).read()
            break
        except Exception:
            time.sleep(0.5)
    else:
        proc.terminate()
        pytest.fail("uvicorn did not become ready within 60s")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:
            exe = os.environ.get("RUNBUG_CHROMIUM", "/opt/pw-browsers/chromium")
            if not os.path.exists(exe):
                pytest.skip(f"No Chromium for Playwright (run `python -m playwright install chromium`): {exc}")
            b = p.chromium.launch(executable_path=exe)
        yield b
        b.close()


@pytest.fixture
def page_at(browser, server):
    contexts = []

    def _open(viewport, mode=None, **ctx_opts):
        ctx = browser.new_context(viewport=viewport, **ctx_opts)
        contexts.append(ctx)
        if mode:
            # Seed the stored mode once per context; a later reload keeps whatever the page saved.
            ctx.add_init_script(
                f"try {{ if (localStorage.getItem({json.dumps(MODE_KEY)}) === null) "
                f"localStorage.setItem({json.dumps(MODE_KEY)}, {json.dumps(mode)}); }} catch (e) {{}}"
            )
        pg = ctx.new_page()
        pg.goto(server + "/")
        return pg

    yield _open
    for c in contexts:
        c.close()


def server_today(server):
    with urllib.request.urlopen(f"{server}/api/calendar?weeks=2&past_weeks=1") as r:
        cal = json.load(r)
    for wk in cal["weeks"]:
        for d in wk["days"]:
            if d["is_today"]:
                return date.fromisoformat(d["date"])
    raise AssertionError("server returned no is_today day")


def open_calendar(pg, selector=".cal-row"):
    pg.click('.tab-btn[data-tab="calendar"]')
    pg.wait_for_selector(f"#calendarBoard {selector}")


def day_rows(pg):
    return pg.locator("#calendarBoard button[data-cal-date]")


# ---------------------------------------------------------------- Rolling view

def test_rolling_lists_yesterday_through_today_plus_7_by_server_today(page_at, server):
    pg = page_at(MOBILE, mode="rolling")
    open_calendar(pg)
    today = server_today(server)
    expected = [(today + timedelta(days=i)).isoformat() for i in range(-1, 8)]
    rows = day_rows(pg)
    assert [rows.nth(i).get_attribute("data-cal-date") for i in range(rows.count())] == expected
    today_rows = pg.locator("#calendarBoard .cal-row.today")
    assert today_rows.count() == 1
    assert today_rows.first.get_attribute("data-cal-date") == today.isoformat()
    assert "TODAY" in today_rows.first.inner_text()


def test_first_row_is_on_first_screen(page_at):
    pg = page_at(MOBILE, mode="rolling")
    open_calendar(pg)
    box = day_rows(pg).first.bounding_box()
    assert box is not None and box["y"] + box["height"] <= MOBILE["height"]


def test_rows_show_distance_and_duration_once_and_no_tss(page_at):
    pg = page_at(MOBILE, mode="rolling")
    open_calendar(pg)
    rows = day_rows(pg)
    for i in range(rows.count()):
        row = rows.nth(i)
        text = row.inner_text()
        assert "TSS" not in text, text
        if "rest" in (row.get_attribute("class") or "").split():
            continue
        assert text.count(" km") == 1, text
        assert row.locator(".cal-row-dur").count() == 1


def test_desktop_only_blocks_hidden_on_mobile(page_at):
    pg = page_at(MOBILE, mode="rolling")
    open_calendar(pg)
    assert not pg.locator("#calSummaryGrid").is_visible()
    assert not pg.locator("#calShowPast").is_visible()
    assert not pg.locator("[data-calweeks='4']").is_visible()
    assert "This week" in pg.locator("#calMobileSummary").inner_text()


def test_tap_expands_inline_detail_one_at_a_time(page_at):
    # Reduced motion: the detail must appear without the slide-in animation.
    pg = page_at(MOBILE, mode="rolling", reduced_motion="reduce")
    open_calendar(pg)
    first, second = day_rows(pg).nth(1), day_rows(pg).nth(2)
    d1, d2 = first.get_attribute("data-cal-date"), second.get_attribute("data-cal-date")

    first.click()
    detail = pg.locator(f"#calRowDetail-{d1}")
    assert detail.is_visible()
    assert "TSS" in detail.inner_text()
    assert pg.locator(f"#calendarBoard [data-cal-date='{d1}']").get_attribute("aria-expanded") == "true"
    # detail sits directly under its row
    row_box = pg.locator(f"#calendarBoard [data-cal-date='{d1}']").bounding_box()
    det_box = detail.bounding_box()
    assert abs(det_box["y"] - (row_box["y"] + row_box["height"])) < 1
    assert pg.evaluate(f"getComputedStyle(document.getElementById('calRowDetail-{d1}')).animationName") == "none"

    pg.locator(f"#calendarBoard [data-cal-date='{d2}']").click()
    assert pg.locator(f"#calRowDetail-{d1}").count() == 0
    assert pg.locator(f"#calRowDetail-{d2}").is_visible()

    pg.locator(f"#calendarBoard [data-cal-date='{d2}']").click()
    assert pg.locator(".cal-row-detail").count() == 0
    assert pg.locator(f"#calendarBoard [data-cal-date='{d2}']").get_attribute("aria-expanded") == "false"


def test_swap_hidden_by_default_and_use_in_swap_opens_it(page_at, server):
    pg = page_at(MOBILE, mode="rolling")
    open_calendar(pg)
    assert not pg.locator("#swapDateA").is_visible()
    assert pg.locator("#calSwapToggle").is_visible()

    tomorrow = (server_today(server) + timedelta(days=1)).isoformat()
    pg.locator(f"#calendarBoard [data-cal-date='{tomorrow}']").click()
    pg.locator(f"#calRowDetail-{tomorrow} [data-fill-swap]").click()
    assert pg.locator("#swapDateA").is_visible()
    assert pg.locator("#swapDateA").input_value() == tomorrow
    assert pg.locator("#calSwapToggle").get_attribute("aria-expanded") == "true"


def test_weather_marker_on_rows_in_forecast(page_at, server):
    today = server_today(server)
    hot_day = (today + timedelta(days=1)).isoformat()
    cool_day = (today + timedelta(days=2)).isoformat()

    # The service worker would serve the request before Playwright's router sees it.
    pg = page_at(MOBILE, mode="rolling", service_workers="block")

    def inject(route):
        resp = route.fetch()
        body = resp.json()
        body["weather_forecast_5d"] = [
            {"date": hot_day, "weekday": "X", "level": "HOT", "temp_c": 31, "dew_point_c": 22, "hour": 6},
            {"date": cool_day, "weekday": "Y", "level": "COOL", "temp_c": 10, "dew_point_c": 5, "hour": 6},
        ]
        route.fulfill(response=resp, json=body)

    pg.route(lambda url: "/api/calendar" in url, inject)
    open_calendar(pg)
    assert pg.locator(f"#calendarBoard [data-cal-date='{hot_day}'] .cal-row-weather").count() == 1
    assert pg.locator(f"#calendarBoard [data-cal-date='{cool_day}'] .cal-row-weather").count() == 0
    assert not pg.locator("#weatherForecastStrip").is_visible()


# ---------------------------------------------------------------- Block view

def test_block_shows_week_rows_only_and_persists(page_at, server):
    pg = page_at(MOBILE, mode="rolling")
    open_calendar(pg)
    pg.click("[data-calmode='block']")
    # Block fetches its own horizon (default 4 weeks + last week)
    pg.wait_for_function("document.querySelectorAll('#calendarBoard button[data-cal-week]').length >= 5")
    assert day_rows(pg).count() == 0
    assert pg.locator("#calendarBoard .cal-week-line.current").count() == 1
    assert "TSS" not in pg.locator("#calendarBoard").inner_text()
    assert pg.locator("[data-calweeks='8']").is_visible()

    pg.click("[data-calweeks='8']")
    pg.wait_for_function("document.querySelectorAll('#calendarBoard [data-cal-week]').length >= 8")

    pg.reload()
    open_calendar(pg, "button[data-cal-week]")
    assert day_rows(pg).count() == 0
    assert pg.locator("[data-calmode='block']").get_attribute("aria-pressed") == "true"


def test_block_week_tap_drills_in(page_at):
    pg = page_at(MOBILE, mode="block")
    open_calendar(pg, "button[data-cal-week]")
    # A far-ahead week shows its 7 days in place
    pg.locator("#calendarBoard button[data-cal-week]").last.click()
    assert day_rows(pg).count() == 7
    pg.click("[data-cal-week-back]")
    assert pg.locator("#calendarBoard button[data-cal-week]").count() >= 4
    # The current week overlaps the rolling window, so it switches to Rolling
    pg.locator("#calendarBoard .cal-week-line.current").click()
    pg.wait_for_function("document.querySelectorAll('#calendarBoard button[data-cal-date]').length === 9")
    assert pg.locator("[data-calmode='rolling']").get_attribute("aria-pressed") == "true"


# ---------------------------------------------------------------- Header & desktop

def test_header_chips_visible_without_horizontal_scroll(page_at):
    pg = page_at(MOBILE, service_workers="block")

    def inject_gap(route):
        resp = route.fetch()
        body = resp.json()
        body["gaps"] = [{"date": "2026-01-01", "reason": "test gap"}]
        route.fulfill(response=resp, json=body)

    pg.route(lambda url: "/api/dashboard" in url, inject_gap)
    pg.reload()
    pg.wait_for_function("!document.getElementById('phaseBadge').textContent.includes('LOADING')")
    for chip in ("#phaseBadge", "#gapBadge"):
        box = pg.locator(chip).bounding_box()
        assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= MOBILE["width"], (chip, box)
    topbar = pg.evaluate("(() => { const el = document.querySelector('.sw-topbar'); return [el.scrollWidth, el.clientWidth]; })()")
    assert topbar[0] <= topbar[1]
    assert pg.evaluate("document.documentElement.scrollWidth") <= MOBILE["width"]
    pg.click("#gapBadge")
    assert pg.locator("#system").is_visible()


def test_desktop_keeps_grid_and_projection_cards(page_at):
    pg = page_at(DESKTOP)
    pg.click('.tab-btn[data-tab="calendar"]')
    pg.wait_for_selector("#calendarBoard .cal-day-card")
    assert pg.locator("#calendarBoard .lc-week-sheet .lc-7col").first.is_visible()
    assert pg.locator("#calSummaryGrid > div").count() == 4
    assert not pg.locator("#swapDateA").is_visible()
    pg.click('[data-toggle-cal-drawer="swap"]')
    assert pg.locator("#swapDateA").is_visible()
    assert not pg.locator("[data-calmode='rolling']").is_visible()
    assert pg.locator("#calendarBoard .cal-row").count() == 0


def test_resize_across_breakpoint_switches_without_reload(page_at):
    pg = page_at(DESKTOP)
    pg.click('.tab-btn[data-tab="calendar"]')
    pg.wait_for_selector("#calendarBoard .cal-day-card")
    pg.evaluate("window.__noReload = true")

    pg.set_viewport_size(MOBILE)
    pg.wait_for_selector("#calendarBoard .cal-row")
    assert pg.locator("#calendarBoard .cal-day-card").count() == 0

    pg.set_viewport_size(DESKTOP)
    pg.wait_for_selector("#calendarBoard .cal-day-card")
    assert pg.locator("#calSummaryGrid > div").count() == 4
    assert pg.evaluate("window.__noReload === true")


def test_desktop_direct_swap_mode_executes_swap_and_reset(page_at, server):
    pg = page_at(DESKTOP)
    pg.click('.tab-btn[data-tab="calendar"]')
    pg.wait_for_selector("#calendarBoard .cal-day-card")

    today_dt = server_today(server)
    d_a = (today_dt + timedelta(days=1)).isoformat()
    d_b = (today_dt + timedelta(days=2)).isoformat()

    pg.click('[data-toggle-cal-drawer="swap"]')
    assert pg.locator("#calSwapBar").is_visible()
    pg.click(f'#calendarBoard [data-cal-date="{d_a}"]')
    pg.click(f'#calendarBoard [data-cal-date="{d_b}"]')
    assert pg.locator("#swapDateA").input_value() == d_a
    assert pg.locator("#swapDateB").input_value() == d_b
    assert "Click Swap Days" in pg.locator("#calSwapPairSummary").inner_text()

    with pg.expect_response(lambda r: "/api/schedule/swap-days" in r.url and r.status == 200):
        pg.click('#calSwapBar button:has-text("Swap Days")')

    pg.wait_for_selector(f'#calendarBoard [data-cal-date="{d_a}"] .bm-micro-tag:has-text("SWP")')
    pg.wait_for_selector(f'#calendarBoard [data-cal-date="{d_b}"] .bm-micro-tag:has-text("SWP")')

    # Reset swaps so the shared test server DB stays clean
    pg.click('[data-toggle-cal-drawer="swap"]')
    with pg.expect_response(lambda r: "/api/schedule/date-overrides" in r.url and r.status == 200):
        pg.click("#clearSwapsBtn")
    pg.wait_for_function(
        f"!document.querySelector('#calendarBoard [data-cal-date=\"{d_a}\"] .bm-micro-tag')"
    )
