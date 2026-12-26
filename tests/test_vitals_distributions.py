"""Tests for personal normal-distribution charts on Today vitals (HRV, RHR, Sleep)."""

import math
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.models import WellnessDay
from backend.physiology import compute_daily_metrics, compute_vitals_distributions


def _make_wellness(days: int, hrv_fn, rhr_fn, sleep_fn, start: date = date(2026, 1, 1)):
    return [
        WellnessDay(
            day=start + timedelta(days=i),
            hrv_rmssd=hrv_fn(i),
            rhr=rhr_fn(i),
            sleep_hours=sleep_fn(i),
            state_tag="NORMAL",
        )
        for i in range(days)
    ]


def test_vitals_distributions_match_daily_metrics_z_scores():
    cfg = EngineConfig()
    # 80 days: baseline oscillates cleanly, final 7 days shift meaningfully
    well = _make_wellness(
        80,
        hrv_fn=lambda i: (60.0 + (i % 7) * 2.0) if i < 73 else 74.0,
        rhr_fn=lambda i: (48.0 + (i % 5) * 1.0) if i < 73 else 53.0,
        sleep_fn=lambda i: (7.4 + (i % 4) * 0.25) if i < 79 else 6.1,
    )
    metrics = compute_daily_metrics(well, [], cfg)
    latest = metrics[-1]
    dist = compute_vitals_distributions(metrics, cfg)

    assert set(dist.keys()) == {"hrv", "rhr", "sleep"}

    hrv = dist["hrv"]
    assert hrv["status"] == "OK"
    assert hrv["z"] == latest["hrv_z"]
    assert len(hrv["ticks"]) == 5
    assert hrv["ticks"] == sorted(hrv["ticks"])
    assert len(hrv["bins"]) == 12
    assert 1 <= hrv["percentile"] <= 99
    assert hrv["warn_z"] == round(float(cfg.hrv_z_downgrade), 2)
    assert hrv["rest_z"] == round(float(cfg.hrv_z_rest), 2)
    assert hrv["baseline_n"] == 60
    assert hrv["today_z"] is not None

    rhr = dist["rhr"]
    assert rhr["status"] == "OK"
    assert rhr["z"] == latest["rhr_z"]
    assert len(rhr["ticks"]) == 5
    assert rhr["ticks"] == sorted(rhr["ticks"])
    assert len(rhr["bins"]) == 12
    assert 1 <= rhr["percentile"] <= 99
    assert rhr["warn_z"] == round(float(cfg.rhr_z_alert), 2)
    assert rhr["rest_z"] is None
    assert rhr["baseline_n"] == 60

    sleep = dist["sleep"]
    assert sleep["status"] == "OK"
    prior_60 = [m["sleep_hours"] for m in metrics[-61:-1] if m["sleep_hours"] is not None]
    expected_mu = statistics.mean(prior_60)
    expected_sd = max(statistics.stdev(prior_60), 0.25)
    expected_z = round((6.1 - expected_mu) / expected_sd, 2)
    assert sleep["z"] == expected_z
    assert sleep["today"] == 6.1
    assert sleep["current"] == 6.1
    assert len(sleep["ticks"]) == 5
    assert len(sleep["bins"]) == 12
    assert 1 <= sleep["percentile"] <= 99
    assert sleep["warn_value"] == round(float(cfg.sleep_downgrade_hours), 1)
    assert sleep["rest_value"] == round(float(cfg.sleep_rest_hours), 1)
    assert sleep["warn_z"] == round((float(cfg.sleep_downgrade_hours) - expected_mu) / expected_sd, 2)
    assert sleep["rest_z"] == round((float(cfg.sleep_rest_hours) - expected_mu) / expected_sd, 2)
    assert math.isclose(sleep["baseline_mean"], round(expected_mu, 1), abs_tol=1e-9)


def test_vitals_distributions_constant_series_sd_floors():
    cfg = EngineConfig()
    well = _make_wellness(
        80,
        hrv_fn=lambda i: 65.0,
        rhr_fn=lambda i: 50.0,
        sleep_fn=lambda i: 7.5,
    )
    metrics = compute_daily_metrics(well, [], cfg)
    dist = compute_vitals_distributions(metrics, cfg)

    for key in ("hrv", "rhr", "sleep"):
        assert dist[key]["status"] == "OK"
        assert dist[key]["z"] == 0.0
        assert dist[key]["percentile"] == 50
        assert len(dist[key]["ticks"]) == 5
        assert len(dist[key]["bins"]) == 12


def test_vitals_distributions_insufficient_baseline():
    cfg = EngineConfig()
    well = _make_wellness(
        10,
        hrv_fn=lambda i: 60.0 + i,
        rhr_fn=lambda i: 50.0,
        sleep_fn=lambda i: 7.5 if i < 6 else None,
    )
    metrics = compute_daily_metrics(well, [], cfg)
    dist = compute_vitals_distributions(metrics, cfg)

    for key in ("hrv", "rhr"):
        assert dist[key]["status"] == "INSUFFICIENT_BASELINE"
        assert dist[key]["z"] is None
        assert dist[key]["ticks"] == []
        assert dist[key]["bins"] == []
        assert dist[key]["percentile"] is None

    assert dist["sleep"]["status"] == "NO_DATA"
    assert dist["sleep"]["z"] is None
    assert dist["sleep"]["ticks"] == []
    assert dist["sleep"]["bins"] == []


def test_vitals_distributions_insufficient_7d_keeps_baseline():
    cfg = EngineConfig()
    well = _make_wellness(
        80,
        hrv_fn=lambda i: 60.0 + (i % 5) if i < 73 else None,
        rhr_fn=lambda i: 49.0 + (i % 3) if i < 73 else None,
        sleep_fn=lambda i: 7.5 + (i % 3) * 0.2 if i < 79 else None,
    )
    metrics = compute_daily_metrics(well, [], cfg)
    dist = compute_vitals_distributions(metrics, cfg)

    for key in ("hrv", "rhr"):
        assert dist[key]["status"] == "INSUFFICIENT_7D"
        assert dist[key]["z"] is None
        assert dist[key]["percentile"] is None
        assert len(dist[key]["ticks"]) == 5
        assert len(dist[key]["bins"]) == 12

    assert dist["sleep"]["status"] == "NO_TODAY"
    assert dist["sleep"]["z"] is None
    assert dist["sleep"]["percentile"] is None
    assert len(dist["sleep"]["ticks"]) == 5
    assert len(dist["sleep"]["bins"]) == 12


def test_vitals_distributions_empty_metrics():
    cfg = EngineConfig()
    dist = compute_vitals_distributions([], cfg)
    assert set(dist.keys()) == {"hrv", "rhr", "sleep"}
    for key in ("hrv", "rhr", "sleep"):
        assert dist[key]["status"] == "NO_DATA"
        assert dist[key]["z"] is None
        assert dist[key]["ticks"] == []
        assert dist[key]["bins"] == []


def test_api_dashboard_includes_vitals_distributions():
    pytest.importorskip("fastapi.testclient", reason="FastAPI TestClient not installed")
    from fastapi.testclient import TestClient
    import backend.database as DB
    import backend.main as M

    with tempfile.TemporaryDirectory() as td:
        test_db = os.path.join(td, "vitals_api.db")
        orig_db = DB.DB_PATH
        orig_tok = os.environ.get("ADAPTRUN_AUTH_TOKEN")
        try:
            DB.DB_PATH = test_db
            DB.init_db(test_db)
            DB.seed_realistic_dataset(test_db, days=90)
            os.environ.pop("ADAPTRUN_AUTH_TOKEN", None)

            client = TestClient(M.app)
            resp = client.get("/api/dashboard")
            assert resp.status_code == 200
            body = resp.json()
            assert "vitals_distributions" in body
            vd = body["vitals_distributions"]
            assert set(vd.keys()) == {"hrv", "rhr", "sleep"}
            expected_keys = {
                "status", "unit", "direction", "current", "today", "z", "today_z",
                "percentile", "baseline_mean", "baseline_sd", "ticks", "bins",
                "baseline_n", "min_baseline_n", "recent_n", "window_days",
                "warn_z", "rest_z", "warn_value", "rest_value",
            }
            for key in ("hrv", "rhr", "sleep"):
                assert expected_keys.issubset(vd[key].keys())
            assert "hrv_z_rest" in body["thresholds"]
            assert "sleep_rest_hours" in body["thresholds"]
        finally:
            DB.DB_PATH = orig_db
            if orig_tok is None:
                os.environ.pop("ADAPTRUN_AUTH_TOKEN", None)
            else:
                os.environ["ADAPTRUN_AUTH_TOKEN"] = orig_tok


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def _vitals_server():
    pytest.importorskip("playwright.sync_api", reason="Playwright not installed")
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    port = _free_port()
    td = tempfile.mkdtemp(prefix="adaptrun-vitals-")
    env = dict(os.environ, ADAPTRUN_DB_PATH=os.path.join(td, "test.db"), ADAPTRUN_DEMO="1")
    env.pop("ADAPTRUN_AUTH_TOKEN", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=base_dir,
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
            urllib.request.urlopen(f"{url}/api/dashboard", timeout=5).read()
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
def test_browser_today_vitals_charts_desktop_and_mobile(_vitals_server):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page_errors = []
        console_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

        page.goto(_vitals_server, wait_until="networkidle")
        page.wait_for_selector("#todayVitalsRow .sw-vital-cell")

        cells = page.locator("#todayVitalsRow .sw-vital-cell")
        assert cells.count() == 3
        for key in ("hrv", "rhr", "sleep"):
            cell = page.locator(f'#todayVitalsRow .sw-vital-cell[data-vital="{key}"]')
            assert cell.count() == 1
            svg = cell.locator(".sw-vital-svg")
            assert svg.count() == 1
            box = svg.bounding_box()
            assert box is not None and box["width"] > 100 and box["height"] > 30
            assert cell.locator(".sw-vital-svg polyline").count() >= 1
            assert cell.locator(".sw-vital-svg circle").count() >= 1

        # Mobile 390px viewport: no horizontal overflow and all 3 charts visible
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(150)
        scroll_w = page.evaluate("() => document.documentElement.scrollWidth")
        assert scroll_w <= 390, f"Horizontal overflow on 390px mobile: scrollWidth={scroll_w}"
        for key in ("hrv", "rhr", "sleep"):
            box = page.locator(f'#todayVitalsRow .sw-vital-cell[data-vital="{key}"] .sw-vital-svg').bounding_box()
            assert box is not None and box["width"] > 100 and box["height"] > 30

        assert page_errors == [], f"Uncaught page errors: {page_errors}"
        assert console_errors == [], f"Console errors: {console_errors}"
        browser.close()


def test_f3_wellness_rejects_non_finite_and_vitals_survive_inf():
    from pydantic import ValidationError

    # WellnessDay rejects NaN and inf
    for bad in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValidationError):
            WellnessDay(day=date(2026, 6, 1), hrv_rmssd=bad)
        with pytest.raises(ValidationError):
            WellnessDay(day=date(2026, 6, 1), rhr=bad)
        with pytest.raises(ValidationError):
            WellnessDay(day=date(2026, 6, 1), sleep_hours=bad)

    # Even if a raw metric dict contains inf, compute_vitals_distributions ignores it without crashing
    cfg = EngineConfig()
    well = _make_wellness(
        80,
        hrv_fn=lambda i: 60.0 + (i % 7) * 2.0,
        rhr_fn=lambda i: 48.0 + (i % 5) * 1.0,
        sleep_fn=lambda i: 7.5 + (i % 3) * 0.25,
    )
    metrics = compute_daily_metrics(well, [], cfg)
    metrics[20]["hrv_rmssd"] = float("inf")
    metrics[21]["rhr"] = float("inf")
    metrics[22]["sleep_hours"] = float("inf")
    dist = compute_vitals_distributions(metrics, cfg)
    assert dist["hrv"]["status"] == "OK"
    assert dist["rhr"]["status"] == "OK"
    assert dist["sleep"]["status"] == "OK"
