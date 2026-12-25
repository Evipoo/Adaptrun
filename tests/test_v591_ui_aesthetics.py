"""Regression tests for v5.9.1 UI Aesthetic & Ergonomic upgrades."""

import os


def _read_fe(*parts: str) -> str:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", *parts), "r", encoding="utf-8") as f:
        return f.read()


def test_v591_charts_contrast_fonts_pills_and_tooltips():
    charts = _read_fe("js", "charts.js")
    assert 'CHART_MUTED = "#8b978a"' in charts
    assert "Chart.defaults.font.family" in charts
    assert "function drawCanvasPillLabel(" in charts
    assert 'id: "normalCorridorBand"' in charts
    assert "pts[items[0].dataIndex].date" in charts
    assert "efPts[items[0].dataIndex].date" in charts
    assert "window.innerWidth < 640 ? 6 : 12" in charts or "(typeof window !== \"undefined\" && window.innerWidth < 640) ? 6 : 12" in charts


def test_v591_styles_focus_contrast_density_and_breakpoints():
    css = _read_fe("styles.css")
    # Preserve canonical Pine-Carbon Dark Swiss Broadsheet palette tokens
    for tok in ("--bg: #0f1411;", "--card-elevated: #19221c;", "--accent: #ff5a1f;", "--muted: #8b978a;", "--text: #eef0ea;"):
        assert tok in css

    assert ":focus-visible" in css
    assert 'input[type="file"]::file-selector-button' in css
    assert ".cal-7col-grid" in css
    assert "min-height: 118px;" in css
    assert "@media (max-width: 1080px)" in css
    assert "@media (max-width: 440px)" in css
    assert ".stretch-card.checked" in css
    assert ".milestone-item.done" in css


def test_v591_js_markup_and_version_bump():
    today_js = _read_fe("js", "today.js")
    app_js = _read_fe("app.js")
    cal_js = _read_fe("js", "calendar.js")
    plan_js = _read_fe("js", "plan.js")
    html = _read_fe("index.html")
    sw = _read_fe("sw.js")

    assert "const keySlots = slots.filter(" in today_js
    hr_zones_js = _read_fe("js", "hr_zones.js")
    assert "<span>LT1: ${escHtml(lt1Bpm)} bpm &middot; LT2 (LTHR): ${escHtml(lt2Bpm)} bpm</span>" in hr_zones_js
    assert 'display:inline-flex;gap:6px;flex-wrap:wrap' in hr_zones_js
    assert 'style="color:var(--text-soft);font-weight:600;"' in app_js
    assert "cal-week-sheet-head" in cal_js
    assert 'id="raceGpxInput" accept=".gpx,application/gpx+xml" style="max-width:220px;"' in plan_js
    assert "v5." in html
    assert "adaptrun-v5." in sw
