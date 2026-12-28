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
    "pahr",
    "ef",
    "cs",
    "d_prime",
    "lt1",
    "lt2",
    "volume_efficiency",
    "allowance",
}

REMOVED_GLOSSARY_KEYS = {
    "acwr_floor",
    "hrv_z",
    "hrv_cv",
    "rhr_z",
    "rtss",
    "monotony",
    "d_prime_sizing",
    "adaptive_taper",
    "risk_budget",
    "busso_model",
}

EXPECTED_COLLAPSED_DRAWER_IDS = [
    "sysShoesDrawer",
    "sysComplianceDrawer",
    "sysSanitizerDrawer",
    "sysLogsDrawer",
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
        assert 'class="sw-drawer' in tag, f"Drawer #{drawer_id} missing sw-drawer class"
        assert not re.search(r"\bopen\b", tag), f"Drawer #{drawer_id} must NOT have 'open' attribute by default"

    # Today inspector panels all start hidden
    for panel_key in ("why", "syntax", "log", "charts"):
        m = re.search(rf'<div\b[^>]*data-today-panel="{panel_key}"[^>]*>', html)
        assert m and re.search(r"\bhidden\b", m.group(0)), f"Today panel {panel_key} must start hidden"

    # Calendar 5-day heat drawer starts closed
    m_heat = re.search(r'<div\b[^>]*\bid="calHeatDrawer"[^>]*>', html)
    assert m_heat and "is-closed" in m_heat.group(0), "Calendar heat drawer must start closed"


def test_core_visible_sections_not_hidden_in_section_drawers():
    html = _read_fe("index.html")
    stripped = re.sub(
        r'<details\b[^>]*class="sw-drawer[^"]*"[^>]*>.*?</details>',
        "",
        html,
        flags=re.S,
    )
    for visible_id in (
        "heroTodayCard",
        "todayWeatherBand",
        "todaySpecMatrix",
        "calendarBoard",
        "planSeasonSvg",
        "planRaceHero",
        "mobilityCardsGrid",
    ):
        assert f'id="{visible_id}"' in stripped, (
            f"Core section #{visible_id} must remain visible outside collapsed sw-drawers"
        )


def test_glossary_module_and_all_frontend_term_references_valid():
    glossary_src = _read_fe("js", "glossary.js")
    defined_keys = _extract_glossary_keys(glossary_src)
    missing = EXPECTED_GLOSSARY_KEYS - defined_keys
    assert not missing, f"Missing glossary keys: {sorted(missing)}"
    leaked = REMOVED_GLOSSARY_KEYS & defined_keys
    assert not leaked, f"Dead glossary keys must be removed: {sorted(leaked)}"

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
    assert "function setTodayInspector(" in app_js
    assert 'tabKey === "charts"' in app_js
    assert 'getElementById("planRaceCountBadge")' in app_js
    assert "initInfoTooltips();" in app_js

    sw_js = _read_fe("sw.js")
    assert '"/static/js/glossary.js"' in sw_js


def test_phase5_risk_budget_strip_confined_to_collapsed_drawer():
    html = _read_fe("index.html")
    today_js = _read_fe("js", "today.js")
    assert "risk-driver-row" in today_js
    m_why = re.search(r'<div\b[^>]*data-today-panel="why"[^>]*hidden[^>]*>.*?id="todayWhyContent"', html, re.S)
    assert m_why, "#todayWhyContent must live inside default-hidden data-today-panel=\"why\""
    assert "risk-driver-row" not in today_js[:today_js.index("export function renderTodayInspector(")]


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
        env = dict(os.environ, ADAPTRUN_DB_PATH=os.path.join(td, "test.db"), ADAPTRUN_DEMO="1")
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
            page.wait_for_selector("#todaySpecMatrix .sw-col")

            # Today default state: weather band + 2-col spec matrix visible, inspector panels collapsed
            assert page.locator("#todayWeatherBand").is_visible()
            assert page.locator("#todaySpecMatrix .sw-col").count() == 2
            assert not page.locator('[data-today-panel="charts"]').is_visible()

            # Expand charts tab -> canvases have non-zero width
            page.locator('[data-today-tab="charts"]').click()
            page.wait_for_timeout(200)
            assert page.locator('[data-today-panel="charts"]').is_visible()
            assert page.locator("#loadChart").evaluate("el => el.clientWidth > 0")

            # Reload resets inspector panel to collapsed
            page.reload(wait_until="networkidle")
            page.wait_for_selector("#todaySpecMatrix .sw-col")
            assert not page.locator('[data-today-panel="charts"]').is_visible()

            # Click ACWR tooltip and dismiss with Escape
            acwr_btn = page.locator('#todaySpecMatrix .info-tip-btn[data-term="sys_acwr"]').first
            acwr_btn.click()
            pop = page.locator("#infoPopover")
            assert pop.is_visible()
            page.keyboard.press("Escape")
            assert not pop.is_visible()

            # Plan tab: strategy active by default, fitness inactive until clicked
            page.locator('.tab-btn[data-tab="plan"]').click()
            page.wait_for_selector("#planSeasonSvg")
            assert page.locator('[data-plan-panel="strategy"]').is_visible()
            assert not page.locator('[data-plan-panel="fitness"]').is_visible()
            season_dots = page.locator("#planSeasonSvg [data-season-week]")
            if season_dots.count() > 0:
                season_dots.first.click()
                page.wait_for_selector("#planWeekReadout")
            page.locator('[data-plan-tab="fitness"]').click()
            assert page.locator("#raceDayFitnessContent").is_visible()
            emig_tip = page.locator('#raceDayFitnessContent .info-tip-btn[data-term="emig_endurance"]')
            if emig_tip.count() > 0:
                emig_tip.first.click()
                assert pop.is_visible()
                page.keyboard.press("Escape")

            # Mobile 390px viewport: popover stays inside viewport bounds
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator('.tab-btn[data-tab="today"]').click()
            page.locator('#todaySpecMatrix .info-tip-btn[data-term="sys_acwr"]').first.click()
            box = pop.bounding_box()
            assert box is not None
            assert box["x"] >= 0 and (box["x"] + box["width"]) <= 390
            page.keyboard.press("Escape")

            # Phase 1 probabilistic injury-risk assertions + collapsed Why panel
            hero_text = page.locator("#heroTodayCard").inner_text()
            assert "Strain Pts" not in hero_text
            assert "GO" in hero_text or "CAUTION" in hero_text or "REST" in hero_text or "DONE" in hero_text
            assert not page.locator('[data-today-panel="why"]').is_visible()
            page.locator('[data-today-tab="why"]').click()
            assert page.locator("#todayWhyContent").is_visible()
            page.locator('#todaySpecMatrix .info-tip-btn[data-term="allowance"]').first.click()
            assert pop.is_visible()
            page.keyboard.press("Escape")

            # Verify Calendar tab renders without errors
            page.locator('.tab-btn[data-tab="calendar"]').click()
            page.wait_for_selector("#calendarBoard")

            page.locator('.tab-btn[data-tab="lab"]').click()
            page.wait_for_selector("#phase3DiagnosticsContent .p3-diag-grid")
            page.locator('.lab-rail-btn[data-lab-pane="calibration"]').click()
            assert page.locator("#calAutoAssessments").is_visible()
            tolerance = page.locator("#calRiskTolerance input")
            assert tolerance.count() == 5
            page.wait_for_selector("#planPreview .bp-stats")
            assert page.locator("#buildUndoBtn").is_disabled()
            with page.expect_response("**/api/plan-preview") as resp:
                tolerance.nth(4).check()
            assert resp.value.request.post_data_json["risk_tolerance"] == "VERY_HIGH"
            assert page.locator("#calSaveState").inner_text() == "Unsaved changes"
            hint_txt = page.locator("#calRiskToleranceHint").inner_text()
            assert "40/100 Overload Risk Index" in hint_txt
            assert "% injury risk" not in hint_txt
            # Applying the N=1 floors must not save a risk level that is only being previewed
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
            assert sent["risk_tolerance"] == "NORMAL"
            page.locator("#buildUndoBtn").click()
            assert tolerance.nth(2).is_checked()
            assert page.locator("#calSaveState").inner_text() == "Saved"
            page.locator('.info-tip-btn[data-term="risk_tolerance"]').first.click()
            assert pop.is_visible()
            page.keyboard.press("Escape")
            page.locator('.lab-rail-btn[data-lab-pane="zones"]').click()
            page.locator('#phase3DiagnosticsCard .info-tip-btn[data-term="bottleneck_profile"]').first.click()
            assert pop.is_visible()
            page.keyboard.press("Escape")

            # Guard #4: dynamic rep-split debrief, RTR buttons, ACWR Overload preset, WBGT System input
            deb_html = page.evaluate("""async () => {
                const { renderRepDebriefBox } = await import('/static/js/today.js');
                return renderRepDebriefBox({
                    verdict: 'MODERATE_OVERREACH',
                    label: 'Moderate rep fade',
                    coaching_note: 'Final reps slowed 7%.',
                    suggested_action: 'ADJUST_QUALITY_TSS',
                    suggested_tss_scale: 0.82,
                    suggested_pct_reduction: 18,
                }, '2026-12-20');
            }""")
            assert "Final reps slowed 7%." in deb_html and "-18%" in deb_html and "0.82" in deb_html

            rtr_html = page.evaluate("""async () => {
                const { renderHeroToday } = await import('/static/js/today.js');
                const baseAd = { status: 'GO', adapted_type: 'EASY_AEROBIC', distance_km: 8, workout: { title: 'Easy', summary: 'Easy' }, rtr_gate: { active: true } };
                renderHeroToday(baseAd, null, { rtr_cleared_date: '' });
                const clearBtn = document.getElementById('heroTodayCard').innerText;
                renderHeroToday({ ...baseAd, rtr_gate: { active: false } }, null, { rtr_cleared_date: '2026-12-20' });
                const restoreBtn = document.getElementById('heroTodayCard').innerText;
                return { clearBtn, restoreBtn };
            }""")
            assert "Clear RTR Gate" in rtr_html["clearBtn"]
            assert "Restore RTR" in rtr_html["restoreBtn"]

            page.locator('.lab-rail-btn[data-lab-pane="sandbox"]').click()
            page.locator("button:has-text('ACWR Overload')").click()
            assert float(page.locator("#simSysAcwr").input_value()) >= 1.4
            assert float(page.locator("#simMechAcwr").input_value()) >= 1.55

            page.locator('.tab-btn[data-tab="system"]').click()
            assert page.locator("#sysHeatThresh").get_attribute("min") == "18"
            assert page.locator("#sysHeatThresh").get_attribute("max") == "35"

            browser.close()

    @pytest.mark.browser
    def test_browser_plan_race_goals_edit(_ui_server):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page_errors = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(_ui_server, wait_until="networkidle")
            page.wait_for_selector("#todaySpecMatrix .sw-col")

            page.locator('.tab-btn[data-tab="plan"]').click()
            page.locator('[data-plan-tab="goals"]').click()
            page.wait_for_selector("#racesTable [data-edit-race]")

            form_wrap = page.locator("#planRaceFormWrap")
            assert not form_wrap.is_visible()

            edit_btn = page.locator("#racesTable [data-edit-race]").first
            original_name = page.locator("#racesTable tr").nth(1).locator("td").nth(1).inner_text()
            edit_btn.click()

            assert form_wrap.is_visible()
            assert page.locator("#raceName").input_value() == original_name
            assert page.locator("#raceSubmitBtn").text_content().strip() == "Save Race Changes"
            assert page.locator("#raceCancelBtn").is_visible()

            # Cancel Edit hides the form and clears edit state
            page.locator("#raceCancelBtn").click()
            assert not form_wrap.is_visible()
            assert page.locator("#raceSubmitBtn").text_content().strip() == "Add Race"

            # Clicking + Add Race while editing exits edit mode and keeps form open
            edit_btn.click()
            assert form_wrap.is_visible()
            page.locator('[data-action="toggle-race-form"]').click()
            assert form_wrap.is_visible()
            assert page.locator("#raceSubmitBtn").text_content().strip() == "Add Race"
            assert not page.locator("#raceCancelBtn").is_visible()

            # Saving an edit persists the updated race name
            edit_btn.click()
            updated_name = f"{original_name} Edited"
            page.locator("#raceName").fill(updated_name)
            page.locator("#raceSubmitBtn").click()
            page.wait_for_function(
                "name => document.getElementById('racesTable').innerText.includes(name)",
                arg=updated_name,
            )
            assert page.locator("#raceSubmitBtn").text_content().strip() == "Add Race"
            assert not page_errors, f"Uncaught page errors: {page_errors}"

            browser.close()
