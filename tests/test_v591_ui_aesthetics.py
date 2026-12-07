"""Regression tests for v5.9.1 UI Aesthetic & Ergonomic upgrades."""

import os


def _read_fe(*parts: str) -> str:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", *parts), "r", encoding="utf-8") as f:
        return f.read()


def test_v591_charts_contrast_fonts_pills_and_tooltips():
    charts = _read_fe("js", "charts.js")
    assert 'CHART_MUTED = "#c8ceb8"' in charts
    assert "Chart.defaults.font.family" in charts
    assert "function drawCanvasPillLabel(" in charts
    assert 'id: "normalCorridorBand"' in charts
    assert "pts[items[0].dataIndex].date" in charts
    assert "efPts[items[0].dataIndex].date" in charts
    assert "window.innerWidth < 640 ? 6 : 12" in charts or "(typeof window !== \"undefined\" && window.innerWidth < 640) ? 6 : 12" in charts


def test_v591_styles_focus_contrast_density_and_breakpoints():
    css = _read_fe("styles.css")
    # Preserve canonical palette tokens tested by v5.4
    for tok in ("--bg: #1c2214;", "--card-elevated: #455230;", "--accent-mid: #637545;", "--muted: #9ba685;", "--text: #ebebd8;"):
        assert tok in css

    assert ":is(button, a.btn, summary, .tab-btn, .cal-day-card, .week-tile):focus-visible" in css
    assert 'input[type="file"]::file-selector-button' in css
    assert ".card .grid-4 > .card" in css
    assert "grid-template-columns: 168px repeat(7, minmax(0, 1fr));" in css
    assert "min-height: 118px;" in css
    assert "@media (max-width: 1080px)" in css
    assert "@media (max-width: 440px)" in css
    assert ".stretch-card.checked {\n  background:" in css
    assert ".milestone-item.done {\n  background:" in css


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
    assert 'style="font-size:0.74rem;color:var(--text-soft);font-weight:700;margin-bottom:6px;"' in cal_js
    assert 'id="raceGpxInput" accept=".gpx,application/gpx+xml" style="max-width:220px;"' in plan_js
    assert "v5." in html
    assert "adaptrun-v5." in sw
