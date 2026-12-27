"""Regression, parity, API & Playwright browser tests for the Stretches Section Rework."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

from backend.config import EngineConfig, DEFAULT_MOBILITY_PREFS, normalize_mobility_prefs
from backend.mobility import (
    POST_RUN_LIBRARY,
    PRE_RUN_DYNAMIC_LIBRARY,
    STRENGTH_EXERCISES,
    FOCUS_AREA_PRESETS,
    build_daily_mobility_plan,
    get_mobility_library,
)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")


def test_mobility_prefs_defaults_clamping_and_roundtrip():
    cfg = EngineConfig()
    assert cfg.mobility_prefs == DEFAULT_MOBILITY_PREFS

    # Legacy SQLite settings row without mobility_prefs loads safe defaults
    cfg.apply_persisted({"training_modality": "HYBRID"})
    assert cfg.mobility_prefs == DEFAULT_MOBILITY_PREFS

    # Clamping & deduplication
    normalized = normalize_mobility_prefs({
        "preferred_alts": ["soleus_wall", "soleus_wall", "quad_couch_elevated", ""],
        "sound_enabled": False,
        "voice_enabled": True,
        "transition_sec": 42,
        "hold_scale": 3.2,
        "rest_sec": 5,
    })
    assert normalized == {
        "preferred_alts": ["soleus_wall", "quad_couch_elevated"],
        "sound_enabled": False,
        "voice_enabled": True,
        "transition_sec": 15,
        "hold_scale": 1.5,
        "rest_sec": 15,
    }

    cfg.apply_persisted({"mobility_prefs": normalized})
    exported = cfg.export_persisted()
    assert exported["mobility_prefs"] == normalized

    cfg2 = EngineConfig()
    cfg2.apply_persisted(exported)
    assert cfg2.mobility_prefs == normalized


def test_focus_area_presets_and_library_api():
    auto_plan = build_daily_mobility_plan({}, focus_area="auto", target_minutes=8)
    assert auto_plan["focus_area"] == "auto"
    assert len(auto_plan["stretches"]) == 6

    for area, preset in FOCUS_AREA_PRESETS.items():
        plan = build_daily_mobility_plan({}, focus_area=area, target_minutes=8)
        assert plan["focus_area"] == area
        assert plan["focus_badge"] == preset["badge"]
        assert plan["stretches"][0]["id"] == preset["ordered_ids"][0]

    post_lib = get_mobility_library("post_run")
    pre_lib = get_mobility_library("pre_run")
    assert len(post_lib) == len(POST_RUN_LIBRARY) == 11
    assert len(pre_lib) == len(PRE_RUN_DYNAMIC_LIBRARY) == 6
    assert all(item.get("alternative") for item in post_lib)
    assert all(item.get("alternative") for item in pre_lib)


def test_all_stretch_diagrams_unique_and_mirrored():
    expected = set()
    for sid, item in POST_RUN_LIBRARY.items():
        expected.add(sid)
        if item.get("alternative"):
            expected.add(sid + "__alt")
    for item in PRE_RUN_DYNAMIC_LIBRARY:
        expected.add(item["id"])
        if item.get("alternative"):
            expected.add(item["id"] + "__alt")
    for sid in STRENGTH_EXERCISES:
        expected.add(sid)

    node_script = """
import { getAvailableDiagramKeys, renderStretchDiagram } from "./frontend/js/stretch_diagrams.js";
const keys = getAvailableDiagramKeys();
const svgs = {};
for (const k of keys) {
  const isAlt = k.endsWith("__alt");
  const id = isAlt ? k.slice(0, -5) : k;
  svgs[k] = renderStretchDiagram(id, { isAlt, label: k });
}
const mirrored = renderStretchDiagram("soleus_wall", { mirror: true, label: "Soleus R" });
console.log(JSON.stringify({
  keys,
  uniqueSvgCount: new Set(Object.values(svgs)).size,
  allHaveSvg: Object.values(svgs).every(s => s.startsWith("<svg ") && s.endsWith("</svg>")),
  mirroredHasScale: mirrored.includes("scale(-1,1)"),
}));
"""
    out = subprocess.check_output(
        ["node", "--input-type=module", "-e", node_script],
        cwd=BASE_DIR,
        text=True,
    )
    data = json.loads(out)
    got = set(data["keys"])
    assert expected == got, f"Diagram key mismatch: missing={expected - got}, extra={got - expected}"
    assert len(got) == 42
    assert data["uniqueSvgCount"] == 42
    assert data["allHaveSvg"] is True
    assert data["mirroredHasScale"] is True


def test_sw_precaches_stretch_diagrams():
    with open(os.path.join(FRONTEND_DIR, "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()
    assert "/static/js/stretch_diagrams.js" in sw


def test_s10_mobility_dedup_niggles_focus_and_prefs_bounds():
    from datetime import date
    from backend.mobility import build_strength_prehab_plan
    from backend.models import SanitizedActivity

    today = date(2026, 11, 25)
    # 1. 10m recovery routine with soreness >= 3 has zero duplicate IDs
    rec_plan = build_daily_mobility_plan(
        adaptation={"adapted_type": "REST", "status": "REST_OVERRIDE"},
        today_metrics={"soreness": 3},
        mode="post_run",
        target_minutes=10,
        today=today,
    )
    ids = [st["id"] for st in rec_plan["stretches"]]
    assert len(ids) == len(set(ids)) == 8, f"Duplicate or short stretch IDs: {ids}"
    assert "legs_up_breathing" not in ids
    assert "parasympathetic" not in rec_plan["focus_title"].lower()
    assert "venous" not in rec_plan["rationale"].lower()

    # 2. [AdaptRun] Sunshine Tempo must NOT falsely match 'shin' -> tibialis_raise
    sunshine = SanitizedActivity(
        activity_id="sun1",
        activity_date=today,
        sport_type="Run",
        name="[AdaptRun] Sunshine Tempo",
        duration_min=45.0,
        distance_km=9.0,
        avg_pace_sec_km=300.0,
        gap_sec_km=300.0,
        raw_tss=55.0,
        gap_tss=55.0,
        mech_load=55.0,
    )
    str_plan = build_strength_prehab_plan(activities=[sunshine], today=today)
    assert str_plan["exercises"][0]["id"] != "tibialis_raise"

    # 3. Explicit focus_area chip is respected even when heavy_strength_yesterday=True
    calves_plan = build_daily_mobility_plan(
        adaptation={"adapted_type": "EASY_AEROBIC"},
        today_metrics={"heavy_strength_yesterday": True},
        mode="post_run",
        target_minutes=8,
        today=today,
        focus_area="calves",
    )
    assert [s["id"] for s in calves_plan["stretches"][:3]] == FOCUS_AREA_PRESETS["calves"]["ordered_ids"][:3]

    # 4. normalize_mobility_prefs rejects non-finite numbers, booleans, and unknown drill IDs
    cleaned = normalize_mobility_prefs({
        "preferred_alts": ["soleus_wall", "not_a_real_drill", "dyn_ankle_rocks"],
        "transition_sec": float("nan"),
        "hold_scale": float("inf"),
        "rest_sec": True,
    })
    assert cleaned["preferred_alts"] == ["soleus_wall", "dyn_ankle_rocks"]
    assert cleaned["transition_sec"] == DEFAULT_MOBILITY_PREFS["transition_sec"]
    assert cleaned["hold_scale"] == DEFAULT_MOBILITY_PREFS["hold_scale"]
    assert cleaned["rest_sec"] == DEFAULT_MOBILITY_PREFS["rest_sec"]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def _stretches_server():
    pytest.importorskip("playwright.sync_api", reason="Playwright not installed")
    port = _free_port()
    td = tempfile.mkdtemp(prefix="adaptrun-stretches-")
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
def test_browser_stretches_rework_end_to_end(_stretches_server):
    from playwright.sync_api import sync_playwright

    console_errors = []
    page_errors = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        page.goto(_stretches_server, wait_until="networkidle")
        page.locator('.tab-btn[data-tab="mobility"]').click()
        page.wait_for_selector("#mobilityCardsGrid .stretch-card")

        # 1. Diagram-free typographic stretch spec sheet + 14-day streak strip
        assert page.locator("#mobilityCardsGrid .stretch-card").count() >= 4
        assert page.locator("#mobilityCardsGrid .stretch-diagram-svg").count() == 0
        assert page.locator("#mobilityHeaderSummary .streak-day-cell").count() == 14

        # 2. Swap alternative updates title and persists via /api/mobility/prefs across reload
        first_card = page.locator("#mobilityCardsGrid .stretch-card").first
        first_id = first_card.get_attribute("data-stretch-id")
        title_before = first_card.locator(".stretch-check-label").inner_text()
        first_card.locator(".stretch-alt-swap-btn").click()
        page.wait_for_timeout(250)
        title_after = page.locator(f'#mobilityCardsGrid .stretch-card[data-stretch-id="{first_id}"] .stretch-check-label').inner_text()
        assert title_before != title_after

        # Reload and verify alt preference persisted
        page.reload(wait_until="networkidle")
        page.locator('.tab-btn[data-tab="mobility"]').click()
        page.wait_for_selector(f'#mobilityCardsGrid .stretch-card[data-stretch-id="{first_id}"]')
        assert "using-alt" in (
            page.locator(f'#mobilityCardsGrid .stretch-card[data-stretch-id="{first_id}"]').get_attribute("class") or ""
        )

        # 3. Body-area focus chip re-tailors routine
        with page.expect_response("**/api/mobility*"):
            page.locator('#mobilityFocusChips .focus-chip[data-mobfocus="calves"]').click()
        page.wait_for_function('() => (document.getElementById("mobilityFocusBadge")?.innerText || "").toUpperCase().includes("CALVES")', timeout=5000)
        assert "CALVES" in page.locator("#mobilityFocusBadge").inner_text().upper()

        # 4. Inline Add Stretch library picker adds a drill (diagram-free)
        count_before = page.locator("#mobilityCardsGrid .stretch-card").count()
        page.locator('#mobility button:has-text("+ Add Stretch")').click()
        page.wait_for_selector("#mobilityLibraryDrawer .picker-item button")
        assert page.locator("#mobilityLibraryDrawer .stretch-diagram-svg").count() == 0
        page.locator("#mobilityLibraryDrawer .picker-item button").first.click()
        assert page.locator("#mobilityCardsGrid .stretch-card").count() == count_before + 1

        # 5. Guided session (diagram-free floor timer): inline -> fullscreen -> Escape -> step to Right Side
        page.locator('#mobilityHeaderSummary button:has-text("Start Guided Session")').click()
        page.wait_for_selector("#mobilityTimerCard .mobility-clock")
        assert page.locator("#mobilityTimerCard .stretch-diagram-svg").count() == 0
        # Skip initial 5s Get Ready wait -> Left Side active
        page.locator('#mobilityTimerCard button:has-text("Skip Wait")').click()
        # Toggle Focus Fullscreen and exit with Escape
        page.locator('#mobilityTimerCard button:has-text("Focus Fullscreen")').click()
        assert "is-fullscreen" in (page.locator("#mobilityTimerCard").get_attribute("class") or "")
        page.keyboard.press("Escape")
        assert "is-fullscreen" not in (page.locator("#mobilityTimerCard").get_attribute("class") or "")
        # Step to Right Side
        page.locator('#mobilityTimerCard button:has-text("Next")').click()
        assert "RIGHT" in page.locator("#mobilityTimerCard").inner_text().upper()
        page.locator('#mobilityTimerCard button:has-text("Stop")').click()

        # 6. Strength & Prehab: diagram-free cards + set pills + rest countdown bar
        page.locator('button[data-mobmode="strength"]').click()
        page.wait_for_selector("#mobilityCardsGrid .strength-set-pill")
        assert page.locator("#mobilityCardsGrid .stretch-diagram-svg").count() == 0
        page.locator("#mobilityCardsGrid .strength-set-pill").first.click()
        assert page.locator("#strengthRestBar").is_visible()
        page.locator('#strengthRestBar button:has-text("Skip")').click()
        assert not page.locator("#strengthRestBar").is_visible()

        # 7. Mobile 390px viewport sanity check
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator('button[data-mobmode="post_run"]').click()
        page.wait_for_selector("#mobilityCardsGrid .stretch-card")
        m_box = page.locator("#mobilityCardsGrid .stretch-card").first.bounding_box()
        assert m_box is not None and m_box["width"] <= 390

        browser.close()

    assert not console_errors, f"Console errors: {console_errors}"
    assert not page_errors, f"Page errors: {page_errors}"
