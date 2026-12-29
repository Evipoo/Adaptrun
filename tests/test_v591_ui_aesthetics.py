"""Regression tests for UI Aesthetic & Ergonomic invariants."""

import os
import re


def _read_fe(*parts: str) -> str:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base_dir, "frontend", *parts), "r", encoding="utf-8") as f:
        return f.read()


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(c1: str, c2: str) -> float:
    l1, l2 = _rel_luminance(c1), _rel_luminance(c2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _extract_css_hex(css: str, var_name: str) -> str:
    m = re.search(rf"{re.escape(var_name)}\s*:\s*(#[0-9a-fA-F]{{6}})\s*;", css)
    assert m, f"Missing hex token {var_name} in frontend/styles.css"
    return m.group(1)


def test_v591_charts_contrast_fonts_pills_and_tooltips():
    charts = _read_fe("js", "charts.js")
    assert "getComputedStyle" in charts
    assert "function readChartTheme(" in charts
    assert "Chart.defaults.font.family" in charts
    assert "function drawCanvasPillLabel(" in charts
    assert 'id: "normalCorridorBand"' in charts
    assert "pts[items[0].dataIndex].date" in charts
    assert "sw-ef-svg" in charts and "data-ef-idx" in charts
    assert "window.innerWidth < 640 ? 6 : 12" in charts or '(typeof window !== "undefined" && window.innerWidth < 640) ? 6 : 12' in charts


def test_v591_styles_focus_contrast_density_and_breakpoints():
    css = _read_fe("styles.css")
    # Invariant WCAG 2.1 AA contrast & semantic token checks across the active palette
    bg = _extract_css_hex(css, "--bg")
    panel = _extract_css_hex(css, "--card")
    elevated = _extract_css_hex(css, "--card-elevated")
    text = _extract_css_hex(css, "--text")
    muted = _extract_css_hex(css, "--muted")
    accent = _extract_css_hex(css, "--accent")
    done = _extract_css_hex(css, "--s-done")
    tough = _extract_css_hex(css, "--s-long")
    extreme = _extract_css_hex(css, "--s-extreme")
    rain = _extract_css_hex(css, "--s-rain")

    assert _contrast_ratio(text, bg) >= 7.0
    assert _contrast_ratio(text, panel) >= 7.0
    assert _contrast_ratio(text, elevated) >= 7.0
    assert _contrast_ratio(muted, panel) >= 4.5
    assert _contrast_ratio(accent, panel) >= 3.0
    for stroke_hex in (done, tough, extreme, rain):
        assert _contrast_ratio(stroke_hex, panel) >= 3.0

    assert ":focus-visible" in css
    assert 'input[type="file"]::file-selector-button' in css
    assert ".lc-7col" in css
    assert "@media (max-width: 1080px)" in css
    assert "@media (max-width: 640px)" in css
    assert "@media (max-width: 440px)" in css
    assert ".stretch-card.checked" in css
    assert ".milestone-item.done" in css


def test_v591_js_markup_and_version_bump():
    weather_curve_js = _read_fe("js", "weather_curve.js")
    app_js = _read_fe("app.js")
    cal_js = _read_fe("js", "calendar.js")
    plan_js = _read_fe("js", "plan.js")
    html = _read_fe("index.html")
    sw = _read_fe("sw.js")

    assert "export function renderTodayWeatherBand(" in weather_curve_js
    assert "getComputedStyle" in weather_curve_js
    assert "renderTodayWeatherBand(" in app_js
    hr_zones_js = _read_fe("js", "hr_zones.js")
    assert "<span>LT1: ${escHtml(lt1Bpm)} bpm &middot; LT2 (LTHR): ${escHtml(lt2Bpm)} bpm</span>" in hr_zones_js
    assert 'display:inline-flex;gap:6px;flex-wrap:wrap' in hr_zones_js
    assert "lc-week-sheet" in cal_js
    assert 'id="raceGpxInput" accept=".gpx,application/gpx+xml"' in plan_js
    assert "v5." in html
    assert "runbug-v5." in sw
