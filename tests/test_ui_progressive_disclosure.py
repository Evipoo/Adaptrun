"""Regression & browser tests for UI Progressive Disclosure & Jargon Info Indicators (V1)."""

import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

EXPECTED_GLOSSARY_KEYS = {
    "ctl",
    "atl",
    "tsb",
    "sys_acwr",
    "mech_acwr",
    "acwr_floor",
    "hrv_z",
    "hrv_cv",
    "rhr_z",
    "pahr",
    "rtss",
    "ef",
    "cs",
    "d_prime",
    "lt1",
    "lt2",
    "wbgt",
    "monotony",
    "risk_budget",
    "volume_efficiency",
}

EXPECTED_COLLAPSED_DRAWER_IDS = [
    "todayChartsDrawer",
    "calWeatherDrawer",
    "planConstraintsDrawer",
    "planRaceFitnessDrawer",
    "planRaceTimesDrawer",
    "planRacePacingDrawer",
    "planRaceManagerDrawer",
    "planWeekInspectorDrawer",
]


def _read_fe(*parts: str) -> str:
    with open(os.path.join(FRONTEND_DIR, *parts), "r", encoding="utf-8") as f:
        return f.read()


def _extract_glossary_keys(glossary_src: str) -> set[str]:
    m = re.search(r"export const GLOSSARY\s*=\s*\{(.*?)\n\};", glossary_src, re.S)
    assert m, "GLOSSARY object not found in frontend/js/glossary.js"
    return set(re.findall(r"^\s{2}([a-z0-9_]+):\s*\{", m.group(1), re.M))


def test_section_drawers_exist_and_default_collapsed():
    html = _read_fe("index.html")
    for drawer_id in EXPECTED_COLLAPSED_DRAWER_IDS:
        m = re.search(rf'<details\b[^>]*\bid="{drawer_id}"[^>]*>', html)
        assert m, f"Missing collapsible drawer #{drawer_id} in frontend/index.html"
        tag = m.group(0)
        assert 'class="section-drawer' in tag, f"Drawer #{drawer_id} missing section-drawer class"
        assert not re.search(r"\bopen\b", tag), f"Drawer #{drawer_id} must NOT have 'open' attribute by default"


def test_core_visible_sections_not_hidden_in_section_drawers():
    html = _read_fe("index.html")
    stripped = re.sub(
        r'<details\b[^>]*class="section-drawer[^"]*"[^>]*>.*?</details>',
        "",
        html,
        flags=re.S,
    )
    for visible_id in (
        "heroTodayCard",
        "lastExecutionStrip",
        "todayWeekProgress",
        "kpiGrid",
        "calendarBoard",
        "scheduleGrid",
        "macroChart",
    ):
        assert f'id="{visible_id}"' in stripped, (
            f"Core section #{visible_id} must remain visible outside collapsed section-drawers"
        )


def test_glossary_module_and_all_frontend_term_references_valid():
    glossary_src = _read_fe("js", "glossary.js")
    defined_keys = _extract_glossary_keys(glossary_src)
    missing = EXPECTED_GLOSSARY_KEYS - defined_keys
    assert not missing, f"Missing glossary keys: {sorted(missing)}"

    assert "export function infoTip(" in glossary_src
    assert "export function initInfoTooltips(" in glossary_src
    assert 'ev.key === "Escape"' in glossary_src
    assert "ev.preventDefault();" in glossary_src and "ev.stopPropagation();" in glossary_src

    # Verify every data-term="..." in index.html resolves to GLOSSARY
    html = _read_fe("index.html")
    html_terms = re.findall(r'data-term="([a-z0-9_]+)"', html)
    assert html_terms, "Expected static data-term info-tip buttons in frontend/index.html"
    for t in html_terms:
        assert t in defined_keys, f"Unknown data-term='{t}' in frontend/index.html"

    # Verify every infoTip("...") call across frontend JS resolves to GLOSSARY
    js_files = ["app.js"] + [
        os.path.join("js", fn)
        for fn in os.listdir(os.path.join(FRONTEND_DIR, "js"))
        if fn.endswith(".js")
    ]
    found_js_terms = []
    for rel in js_files:
        src = _read_fe(*rel.split(os.sep))
        for t in re.findall(r'infoTip\(\s*["\']([a-z0-9_]+)["\']', src):
            found_js_terms.append((rel, t))
            assert t in defined_keys, f"Unknown infoTip('{t}') in frontend/{rel}"
    assert found_js_terms, "Expected infoTip(...) calls across frontend JS modules"
    assert any(t == "sys_acwr" for _, t in found_js_terms), "Expected ACWR info indicator in dashboard JS"


def test_chart_resize_hook_race_badge_and_sw_precache():
    app_js = _read_fe("app.js")
    assert 'getElementById("todayChartsDrawer")' in app_js
    assert 'addEventListener("toggle"' in app_js
    assert 'getElementById("planRaceCountBadge")' in app_js
    assert "initInfoTooltips();" in app_js

    sw_js = _read_fe("sw.js")
    assert '"/static/js/glossary.js"' in sw_js


def test_phase5_risk_budget_strip_confined_to_collapsed_drawer():
    today_js = _read_fe("js", "today.js")
    assert "risk-budget-strip" in today_js
    rb_idx = today_js.index("const riskBreakdownHtml")
    assert today_js.index("${riskBudgetStripHtml}") > rb_idx
    assert "whyGatesDrawerHtml" in today_js and "${riskBreakdownHtml}" in today_js
    plan_js = _read_fe("js", "plan.js")
    assert "planned_max_run_km" in plan_js and "projected_risk_pct" in plan_js and "recovery_debt" in plan_js


# --- Optional Playwright Browser Tests (run when pytest + playwright are available) ---

try:
    import pytest
except ImportError:  # pragma: no cover
    pytest = None

if pytest is not None:
    def _free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @pytest.fixture(scope="module")
    def _ui_server():
        pytest.importorskip("playwright.sync_api", reason="Playwright not installed")
        port = _free_port()
        td = tempfile.mkdtemp(prefix="adaptrun-ui-pd-")
        env = dict(os.environ, ADAPTRUN_DB_PATH=os.path.join(td, "test.db"))
        env.pop("ADAPTRUN_AUTH_TOKEN", None)
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(port), "--log-level", "warning"],
            cwd=BASE_DIR,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        url = f"http://127.0.0.1:{port}"
        deadline = time.time() + 60
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"uvicorn exited early: {proc.stderr.read().decode(errors='replace')[-2000:]}")
            try:
                urllib.request.urlopen(f"{url}/api/calendar?weeks=2&past_weeks=1", timeout=5).read()
                break
            except Exception:
                time.sleep(0.2)
        else:
            proc.terminate()
            pytest.fail("uvicorn did not become ready within 60s")
        yield url
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    @pytest.mark.browser
    def test_browser_drawers_and_tooltips_desktop_and_mobile(_ui_server):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(_ui_server, wait_until="networkidle")
            page.wait_for_selector("#kpiGrid .kpi-card")

            # Today default state: KPI cards visible, charts drawer collapsed
            assert page.locator("#kpiGrid .kpi-card").count() == 4
            assert not page.locator("#todayChartsDrawer").evaluate("el => el.open")

            # Expand charts drawer -> canvases have non-zero width
            page.locator("#todayChartsDrawer > summary").click()
            page.wait_for_timeout(200)
            assert page.locator("#todayChartsDrawer").evaluate("el => el.open")
            assert page.locator("#loadChart").evaluate("el => el.clientWidth > 0")

            # Reload resets drawer to collapsed
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#kpiGrid .kpi-card")
            assert not page.locator("#todayChartsDrawer").evaluate("el => el.open")

            # Hover/click ACWR tooltip and dismiss with Escape
            acwr_btn = page.locator('#kpiGrid .info-tip-btn[data-term="sys_acwr"]').first
            acwr_btn.click()
            pop = page.locator("#infoPopover")
            assert pop.is_visible()
            page.keyboard.press("Escape")
            assert not pop.is_visible()

            # Plan tab: drawers start collapsed, clicking info button inside summary does not open drawer
            page.locator('.tab-btn[data-tab="plan"]').click()
            assert not page.locator("#planRaceFitnessDrawer").evaluate("el => el.open")
            page.locator('#planRaceFitnessDrawer > summary .info-tip-btn').first.click()
            assert pop.is_visible()
            assert not page.locator("#planRaceFitnessDrawer").evaluate("el => el.open")
            page.keyboard.press("Escape")

            # Mobile 390px viewport: popover stays inside viewport bounds
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator('.tab-btn[data-tab="today"]').click()
            page.locator('#kpiGrid .info-tip-btn[data-term="sys_acwr"]').first.click()
            box = pop.bounding_box()
            assert box is not None
            assert box["x"] >= 0 and (box["x"] + box["width"]) <= 390
            page.keyboard.press("Escape")

            # Phase 1 probabilistic injury-risk assertions
            hero_text = page.locator("#heroTodayCard").inner_text()
            assert "Strain Pts" not in hero_text
            assert "RISK" in hero_text or "LOGGED" in hero_text or "SAFETY" in hero_text
            why_drawer = page.locator("#heroTodayCard details.hero-drawer").first
            assert not why_drawer.evaluate("el => el.open")
            assert not why_drawer.locator(".horizon-shift-box").is_visible()
            why_drawer.locator("summary.hero-drawer-pill").first.click()
            assert why_drawer.evaluate("el => el.open")
            assert why_drawer.locator(".risk-breakdown-box").count() in (0, 1)
            assert why_drawer.locator(".horizon-shift-box").is_visible()
            assert why_drawer.locator(".horizon-pill").count() == 7
            why_drawer.locator('.info-tip-btn[data-term="horizon_optimizer"]').first.click()
            assert pop.is_visible()
            page.keyboard.press("Escape")

            # Verify Plan and Calendar tabs render without errors
            page.locator('.tab-btn[data-tab="plan"]').click()
            page.wait_for_selector("#scheduleGrid")
            # Phase 4 Busso week inspector & race-day projection cues
            week_drawer = page.locator("details.section-drawer", has=page.locator("#weekStrip"))
            if week_drawer.count() > 0:
                week_drawer.locator("summary").first.click()
                assert week_drawer.evaluate("el => el.open")
                week_tiles = week_drawer.locator(".week-tile")
                if week_tiles.count() > 0:
                    week_tiles.first.click()
                    page.wait_for_selector("#weekDetail .busso-meta-box")
                    page.locator('#weekDetail .info-tip-btn[data-term="busso_model"]').first.click()
                    assert pop.is_visible()
                    page.keyboard.press("Escape")
            proj_drawer = page.locator("#planRaceFitnessDrawer")
            if proj_drawer.count() > 0:
                proj_drawer.locator("summary").first.click()
                assert proj_drawer.evaluate("el => el.open")
                # Strip renders when an upcoming A-race is configured
                if proj_drawer.locator(".busso-projection-strip").count() > 0:
                    proj_drawer.locator('.info-tip-btn[data-term="emig_endurance"]').first.click()
                    assert pop.is_visible()
                    page.keyboard.press("Escape")
            page.locator('.tab-btn[data-tab="calendar"]').click()
            page.wait_for_selector("#calendarBoard")

            page.locator('.tab-btn[data-tab="lab"]').click()
            page.wait_for_selector("#phase3DiagnosticsContent .p3-diag-grid")
            assert page.locator("#calAutoAssessments").is_visible()
            tolerance = page.locator("#calRiskTolerance input")
            assert tolerance.count() == 5
            page.wait_for_selector("#planPreview .bp-stats")
            assert page.locator("#buildUndoBtn").is_disabled()
            with page.expect_response("**/api/plan-preview") as resp:
                tolerance.nth(4).check()
            assert resp.value.request.post_data_json["risk_tolerance"] == "VERY_HIGH"
            assert page.locator("#calSaveState").inner_text() == "Unsaved changes"
            assert "40%" in page.locator("#calRiskToleranceHint").inner_text()
            page.locator("#calCtlRamp").fill("8")
            assert page.locator("#calCtlRampVal").inner_text() == "up to 10.7% a week"
            # Applying the N=1 floors must not save build settings that are only being previewed
            with page.expect_request("**/api/calibration") as applied:
                page.evaluate("""async () => {
                    const { state } = await import('/static/js/state.js');
                    const { applySuggestedFloors } = await import('/static/js/lab.js');
                    state.lastCalibrationSuggestions = { available: true, sys_floor_deviates: true, suggested_metabolic_chronic_floor: 12 };
                    const refresh = state.onRefreshDashboard;
                    state.onRefreshDashboard = () => {};
                    await applySuggestedFloors();
                    state.onRefreshDashboard = refresh;
                }""")
            sent = applied.value.post_data_json
            assert sent["metabolic_chronic_floor"] == 12
            assert (sent["max_ctl_ramp_per_week"], sent["risk_tolerance"]) == (6, "NORMAL")
            page.locator("#buildUndoBtn").click()
            assert tolerance.nth(2).is_checked()
            assert page.locator("#calSaveState").inner_text() == "Saved"
            page.locator('.info-tip-btn[data-term="risk_tolerance"]').first.click()
            assert pop.is_visible()
            page.keyboard.press("Escape")
            page.locator('#phase3DiagnosticsCard .info-tip-btn[data-term="bottleneck_profile"]').first.click()
            assert pop.is_visible()

            browser.close()
