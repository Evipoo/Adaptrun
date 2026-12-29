import copy
import io
import json
from datetime import date, timedelta
from unittest.mock import patch

from backend import weather


class _FakeHTTPResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _make_slot(hour: int, **overrides) -> dict:
    base = {
        "hour": hour,
        "hour_fmt": f"{hour:02d}:00",
        "temp_c": 12.0,
        "dew_point_c": 7.0,
        "wbgt_c": 11.0,
        "wbgt_band": "GREEN",
        "wbgt_variant": "shade",
        "shortwave_radiation_wm2": 0.0,
        "uv_index": 0.0,
        "wind_kph": 8.0,
        "wind_gust_kph": 12.0,
        "precip_mm": 0.0,
        "precip_prob": 0,
        "weather_code": 1,
        "pace_penalty_pct": 0.0,
        "raw_pace_penalty_pct": 0.0,
        "acclimation_dampening_pct": 0.0,
        "force_hr_fallback": False,
        "level": "GREEN",
        "is_rainy": False,
        "is_heavy_rain_or_storm": False,
        "is_strong_wind": False,
    }
    base.update(overrides)
    return base


def test_grade_weather_slot_calm_cool_is_great():
    grade = weather.grade_weather_slot(
        _make_slot(
            7,
            temp_c=11.0,
            wbgt_c=10.5,
            shortwave_radiation_wm2=120.0,
            uv_index=1.0,
            wind_kph=9.0,
            wind_gust_kph=14.0,
            precip_mm=0.0,
            precip_prob=5,
            weather_code=1,
        )
    )
    assert grade["score"] == 100
    assert grade["tier"] == "GREAT"
    assert grade["penalties"] == {"wbgt": 0, "sun": 0, "wind": 0, "rain": 0}
    assert grade["subscores"] == {"wbgt": 100, "sun": 100, "wind": 100, "rain": 100}
    assert grade["sun_label"] == "LOW"
    assert grade["is_extreme"] is False
    assert grade["extreme_flags"] == []
    assert "Cool" in grade["summary_text"]

    assert weather.grade_weather_slot(_make_slot(2, shortwave_radiation_wm2=0.0, uv_index=0.0))["sun_label"] == "DARK"
    assert weather.grade_weather_slot(_make_slot(9, shortwave_radiation_wm2=200.0, uv_index=2.0))["sun_label"] == "MODERATE"
    assert weather.grade_weather_slot(_make_slot(11, shortwave_radiation_wm2=500.0, uv_index=5.0))["sun_label"] == "HIGH"


def test_grade_weather_slot_hot_intense_sun_and_extreme_heat():
    tough = weather.grade_weather_slot(
        _make_slot(
            13,
            temp_c=29.0,
            wbgt_c=25.5,
            shortwave_radiation_wm2=850.0,
            uv_index=9.0,
            wind_kph=8.0,
            wind_gust_kph=12.0,
        )
    )
    assert tough["penalties"]["wbgt"] == 38
    assert tough["penalties"]["sun"] == 15
    assert tough["subscores"]["sun"] == 0
    assert tough["sun_label"] == "INTENSE"
    assert tough["score"] == 47
    assert tough["tier"] == "TOUGH"
    assert tough["is_extreme_heat"] is False
    assert tough["extreme_flags"] == []

    extreme_heat = weather.grade_weather_slot(
        _make_slot(
            14,
            temp_c=33.0,
            wbgt_c=27.8,
            shortwave_radiation_wm2=900.0,
            uv_index=10.0,
        )
    )
    assert extreme_heat["is_extreme_heat"] is True
    assert extreme_heat["is_extreme"] is True
    assert "EXTREME HEAT" in extreme_heat["extreme_flags"]
    assert extreme_heat["score"] <= 41
    assert extreme_heat["tier"] == "EXTREME"


def test_grade_weather_slot_extreme_wind_thresholds():
    sustained = weather.grade_weather_slot(_make_slot(10, wind_kph=38.0, wind_gust_kph=42.0))
    assert sustained["is_extreme_wind"] is True
    assert sustained["extreme_flags"] == ["EXTREME WIND"]
    assert sustained["score"] <= 41
    assert sustained["tier"] == "EXTREME"

    gust_only = weather.grade_weather_slot(_make_slot(11, wind_kph=22.0, wind_gust_kph=55.0))
    assert gust_only["is_extreme_wind"] is True
    assert gust_only["extreme_flags"] == ["EXTREME WIND"]
    assert gust_only["score"] <= 41
    assert "Extreme gusts" in gust_only["summary_text"]

    below = weather.grade_weather_slot(_make_slot(12, wind_kph=37.9, wind_gust_kph=54.9))
    assert below["is_extreme_wind"] is False
    assert below["extreme_flags"] == []
    assert below["tier"] != "EXTREME"


def test_grade_weather_slot_rain_storm_and_single_extreme_cap():
    drizzle = weather.grade_weather_slot(_make_slot(8, precip_mm=0.3, precip_prob=40, weather_code=51))
    assert drizzle["penalties"]["rain"] == 4
    assert drizzle["is_extreme_rain"] is False

    rain = weather.grade_weather_slot(_make_slot(9, precip_mm=1.0, precip_prob=65, weather_code=61))
    assert rain["penalties"]["rain"] == 16
    assert rain["is_extreme_rain"] is False

    heavy_rain = weather.grade_weather_slot(_make_slot(10, precip_mm=2.5, precip_prob=70, weather_code=63))
    assert heavy_rain["is_extreme_rain"] is True
    assert heavy_rain["extreme_flags"] == ["EXTREME RAIN"]
    assert heavy_rain["score"] <= 41
    assert heavy_rain["tier"] == "EXTREME"

    # Single extreme flag (dry thunderstorm) caps raw 64 down to 41.
    dry_storm = weather.grade_weather_slot(_make_slot(15, precip_mm=0.0, precip_prob=40, weather_code=95))
    assert dry_storm["is_extreme_rain"] is True
    assert dry_storm["penalties"]["rain"] == 36
    assert dry_storm["extreme_flags"] == ["STORM"]
    assert dry_storm["score"] == 41
    assert dry_storm["tier"] == "EXTREME"


def test_grade_weather_slot_combined_extreme_wind_and_rain_capped_at_26():
    grade = weather.grade_weather_slot(
        _make_slot(
            16,
            temp_c=12.0,
            wbgt_c=11.0,
            wind_kph=40.0,
            wind_gust_kph=60.0,
            precip_mm=3.5,
            precip_prob=90,
            weather_code=95,
        )
    )
    assert grade["extreme_flags"] == ["STORM", "EXTREME WIND"]
    assert grade["is_extreme"] is True
    assert grade["score"] <= 26
    assert grade["tier"] == "EXTREME"


def test_grade_weather_slot_cold_and_extreme_cold():
    cold = weather.grade_weather_slot(_make_slot(6, temp_c=0.0, wbgt_c=0.0))
    assert cold["penalties"]["wbgt"] == 11
    assert cold["is_extreme_cold"] is False
    assert "Cold" in cold["summary_text"]

    extreme_cold = weather.grade_weather_slot(_make_slot(5, temp_c=-10.0, wbgt_c=-10.0))
    assert extreme_cold["penalties"]["wbgt"] == 22
    assert extreme_cold["is_extreme_cold"] is True
    assert extreme_cold["extreme_flags"] == ["EXTREME COLD"]
    assert extreme_cold["score"] <= 41
    assert extreme_cold["tier"] == "EXTREME"


def test_build_day_weather_curve_merges_periods_and_wraps_midnight():
    slots = []
    for hr in range(24):
        overrides = {
            "shortwave_radiation_wm2": 200.0 if 6 <= hr <= 18 else 0.0,
        }
        if hr in (7, 8):
            overrides.update(precip_mm=0.8 if hr == 7 else 1.2, precip_prob=65 if hr == 7 else 70, is_rainy=True, weather_code=61)
        elif hr == 15:
            overrides.update(precip_mm=2.0, precip_prob=85, is_rainy=True, is_heavy_rain_or_storm=True, weather_code=95)
        elif hr == 16:
            overrides.update(precip_mm=3.2, precip_prob=90, wind_kph=40.0, wind_gust_kph=60.0, is_rainy=True, is_heavy_rain_or_storm=True, is_strong_wind=True, weather_code=95)
        elif hr in (22, 23):
            overrides.update(precip_mm=2.8 if hr == 22 else 0.9, precip_prob=85 if hr == 22 else 65, is_rainy=True, is_heavy_rain_or_storm=(hr == 22), weather_code=63)
        elif hr == 6:
            overrides.update(temp_c=11.0, wbgt_c=10.0, shortwave_radiation_wm2=40.0)
        elif hr == 18:
            overrides.update(temp_c=12.0, wbgt_c=10.5, shortwave_radiation_wm2=30.0)
        elif hr == 12:
            overrides.update(temp_c=23.0, wbgt_c=21.0, shortwave_radiation_wm2=600.0, uv_index=6.0)
        slots.append(_make_slot(hr, **overrides))

    slots_unsorted = list(reversed(slots))
    original_snapshot = copy.deepcopy(slots_unsorted)

    curve = weather.build_day_weather_curve(slots_unsorted, now_hour=13, now_time_fmt="13:20", date_str="2026-12-28")
    assert slots_unsorted == original_snapshot
    assert [s["hour"] for s in curve["slots"]] == list(range(24))
    assert curve["sunrise_hour"] == 6
    assert curve["sunset_hour"] == 18
    assert curve["now_hour"] == 13
    assert curve["now_time_fmt"] == "13:20"
    assert curve["current"]["time_fmt"] == "13:20"

    assert curve["rain_periods"] == [
        {
            "start_hour": 7,
            "end_hour": 8,
            "span_fmt": "07:00–09:00",
            "peak_mm": 1.2,
            "max_prob": 70,
            "is_extreme": False,
            "severity": "RAIN",
        },
        {
            "start_hour": 15,
            "end_hour": 16,
            "span_fmt": "15:00–17:00",
            "peak_mm": 3.2,
            "max_prob": 90,
            "is_extreme": True,
            "severity": "STORM",
        },
        {
            "start_hour": 22,
            "end_hour": 23,
            "span_fmt": "22:00–24:00",
            "peak_mm": 2.8,
            "max_prob": 85,
            "is_extreme": True,
            "severity": "EXTREME",
        },
    ]

    assert curve["extreme_periods"] == [
        {
            "start_hour": 15,
            "end_hour": 16,
            "span_fmt": "15:00–17:00",
            "flags": ["STORM", "EXTREME WIND"],
            "min_score": min(curve["slots"][15]["score"], curve["slots"][16]["score"]),
        },
        {
            "start_hour": 22,
            "end_hour": 22,
            "span_fmt": "22:00–23:00",
            "flags": ["EXTREME RAIN"],
            "min_score": curve["slots"][22]["score"],
        },
    ]

    assert curve["best_slot"]["hour"] == 6
    assert curve["best_am"]["hour"] == 6
    assert curve["best_pm"]["hour"] == 18
    assert curve["worst_slot"]["hour"] == 16
    assert curve["rain_now_note"] == "Storm starts at 15:00 (in ~2h)"

    # Active normal rain, active storm, and dry rest of day notes.
    during_rain = weather.build_day_weather_curve(slots, now_hour=7)
    assert during_rain["rain_now_note"] == "Raining now (0.8 mm/h) until ~09:00"

    during_storm = weather.build_day_weather_curve(slots, now_hour=15)
    assert during_storm["rain_now_note"] == "Heavy rain / storm now until ~17:00"

    dry_curve = weather.build_day_weather_curve([_make_slot(hr) for hr in range(24)], now_hour=18)
    assert dry_curve["rain_now_note"] == "Dry for the rest of today"


def _build_mock_open_meteo_payload(include_uv: bool = True, current_time: str = "13:25") -> dict:
    base_day = date.today()
    times = []
    temps = []
    dews = []
    hums = []
    precips = []
    pprobs = []
    winds = []
    gusts = []
    wmos = []
    rads = []
    uvs = []
    for d_off in range(2):
        d_str = (base_day + timedelta(days=d_off)).isoformat()
        for hr in range(24):
            times.append(f"{d_str}T{hr:02d}:00")
            temps.append(12.0 + (hr - 6) * 1.1 if 6 <= hr <= 15 else 13.0)
            dews.append(9.0 if hr < 12 else 16.0)
            hums.append(65.0)
            if d_off == 0 and hr in (15, 16, 17):
                precips.append(3.0)
                pprobs.append(90)
                wmos.append(95)
            elif d_off == 0 and hr == 13:
                precips.append(0.0)
                pprobs.append(42)
                wmos.append(2)
            else:
                precips.append(0.0)
                pprobs.append(5)
                wmos.append(1)
            winds.append(12.0)
            gusts.append(18.0)
            rads.append(400.0 if 7 <= hr <= 17 else 0.0)
            uvs.append(5.0 if 10 <= hr <= 15 else 0.0)

    hourly = {
        "time": times,
        "temperature_2m": temps,
        "dew_point_2m": dews,
        "relative_humidity_2m": hums,
        "precipitation": precips,
        "precipitation_probability": pprobs,
        "wind_speed_10m": winds,
        "wind_gusts_10m": gusts,
        "weather_code": wmos,
        "shortwave_radiation": rads,
    }
    current = {
        "time": f"{base_day.isoformat()}T{current_time}",
        "temperature_2m": 25.0,
        "dew_point_2m": 18.0,
        "relative_humidity_2m": 66.0,
        "precipitation": 0.0,
        "wind_speed_10m": 14.0,
        "wind_gusts_10m": 22.0,
        "weather_code": 2,
        "shortwave_radiation": 620.0,
    }
    if include_uv:
        hourly["uv_index"] = uvs
        current["uv_index"] = 6.2
    return {"hourly": hourly, "current": current}


def test_fetch_open_meteo_weather_returns_24h_curve_current_and_preserves_heat_window():
    weather.clear_weather_cache()
    payload = _build_mock_open_meteo_payload(include_uv=True, current_time="13:25")
    captured_urls = []

    def _fake_urlopen(req, timeout=8):
        captured_urls.append(req.full_url)
        return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

    with patch("backend.weather.urllib.request.urlopen", side_effect=_fake_urlopen):
        res = weather.fetch_open_meteo_weather(-33.91, 18.42, preferred_run_hour=6)

    assert len(captured_urls) == 1
    assert "uv_index" in captured_urls[0].split("&hourly=")[1].split("&")[0]
    assert "uv_index" in captured_urls[0].split("&current=")[1].split("&")[0]

    hw = res["heat_window"]
    assert hw["scan_range"] == "05:00–21:00"
    assert len(hw["slots"]) == 17

    dc = res["day_curve"]
    assert [s["hour"] for s in dc["slots"]] == list(range(24))
    assert dc["now_hour"] == 13
    assert dc["now_time_fmt"] == "13:25"
    assert res["current"] == dc["current"]
    assert res["current"]["time_fmt"] == "13:25"
    assert res["current"]["hour"] == 13
    assert res["current"]["precip_prob"] == 42
    assert res["current"]["uv_index"] == 6.2
    assert dc["rain_now_note"] == "Storm starts at 15:00 (in ~2h)"
    assert dc["rain_periods"][0]["span_fmt"] == "15:00–18:00"
    assert dc["rain_periods"][0]["severity"] == "STORM"
    assert len(res["forecast_7d"]) == 2
    assert len(res["forecast_5d"]) == 2


def test_fetch_open_meteo_weather_missing_uv_index_stays_optional():
    weather.clear_weather_cache()
    payload = _build_mock_open_meteo_payload(include_uv=False, current_time="13:25")

    with patch(
        "backend.weather.urllib.request.urlopen",
        return_value=_FakeHTTPResponse(json.dumps(payload).encode("utf-8")),
    ):
        res = weather.fetch_open_meteo_weather(-33.91, 18.42, preferred_run_hour=6)

    assert res["current"]["uv_index"] is None
    assert all(s["uv_index"] is None for s in res["day_curve"]["slots"])
    assert len(res["day_curve"]["slots"]) == 24


def test_fetch_open_meteo_weather_cache_hit_refreshes_day_curve_without_mutating_cache():
    weather.clear_weather_cache()
    payload = _build_mock_open_meteo_payload(include_uv=True, current_time="13:25")
    call_count = 0

    def _fake_urlopen(req, timeout=8):
        nonlocal call_count
        call_count += 1
        return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

    with patch("backend.weather.urllib.request.urlopen", side_effect=_fake_urlopen):
        first = weather.fetch_open_meteo_weather(
            -33.91,
            18.42,
            preferred_run_hour=6,
            hr_fallback_wbgt_c=30.0,
            heat_acclimation_pct=0.0,
            max_heat_dampening_pct=45.0,
        )
        second = weather.fetch_open_meteo_weather(
            -33.91,
            18.42,
            preferred_run_hour=6,
            hr_fallback_wbgt_c=18.0,
            heat_acclimation_pct=80.0,
            max_heat_dampening_pct=45.0,
        )
        third = weather.fetch_open_meteo_weather(
            -33.91,
            18.42,
            preferred_run_hour=6,
            hr_fallback_wbgt_c=30.0,
            heat_acclimation_pct=0.0,
            max_heat_dampening_pct=45.0,
        )

    assert call_count == 1
    assert first["current"]["wbgt_c"] > 18.0
    assert first["current"]["force_hr_fallback"] is False
    assert second["current"]["force_hr_fallback"] is True
    assert second["current"]["pace_penalty_pct"] < first["current"]["pace_penalty_pct"]
    assert second["day_curve"]["current"]["force_hr_fallback"] is True
    assert second["day_curve"]["slots"][14]["force_hr_fallback"] is True
    assert second["day_curve"]["slots"][14]["pace_penalty_pct"] < first["day_curve"]["slots"][14]["pace_penalty_pct"]

    # Third call proves the cached entry was never mutated by the second call.
    assert third["current"]["force_hr_fallback"] is False
    assert third["current"]["pace_penalty_pct"] == first["current"]["pace_penalty_pct"]
    assert third["day_curve"]["slots"][14]["pace_penalty_pct"] == first["day_curve"]["slots"][14]["pace_penalty_pct"]
    assert third["day_curve"]["best_slot"]["hour"] == first["day_curve"]["best_slot"]["hour"]
    assert third["day_curve"]["best_am"]["hour"] == first["day_curve"]["best_am"]["hour"]
    assert third["day_curve"]["best_pm"]["hour"] == first["day_curve"]["best_pm"]["hour"]
    assert third["day_curve"]["worst_slot"]["hour"] == first["day_curve"]["worst_slot"]["hour"]


# --- Playwright Browser Tests for Variant B Weather Band ---

try:
    import pytest
except ImportError:  # pragma: no cover
    pytest = None

if pytest is not None:
    import os
    import socket
    import subprocess
    import sys
    import tempfile
    import time
    import urllib.request

    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _free_port() -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _build_browser_weather_payload() -> dict:
        slots = []
        for hr in range(24):
            overrides = {
                "temp_c": 14.0 + max(0, 7 - abs(hr - 13)) * 1.6,
                "dew_point_c": 10.0,
                "wbgt_c": 12.5 + max(0, 7 - abs(hr - 13)) * 1.4,
                "wbgt_variant": "solar" if 7 <= hr <= 18 else "shade",
                "shortwave_radiation_wm2": 520.0 if 10 <= hr <= 15 else (180.0 if 7 <= hr <= 18 else 0.0),
                "uv_index": 5.5 if 10 <= hr <= 15 else (1.5 if 7 <= hr <= 18 else 0.0),
                "wind_kph": 12.0,
                "wind_gust_kph": 18.0,
            }
            if hr in (8, 9):
                overrides.update(
                    precip_mm=1.1 if hr == 8 else 0.8,
                    precip_prob=70,
                    is_rainy=True,
                    weather_code=61,
                )
            elif hr == 10:
                overrides.update(
                    temp_c=16.5,
                    wbgt_c=15.0,
                    shortwave_radiation_wm2=260.0,
                    uv_index=2.6,
                    wind_kph=11.0,
                    wind_gust_kph=17.0,
                    precip_mm=0.0,
                    precip_prob=15,
                    weather_code=2,
                )
            elif hr in (15, 16):
                overrides.update(
                    temp_c=23.5,
                    wbgt_c=22.6,
                    wbgt_band="YELLOW",
                    level="YELLOW",
                    force_hr_fallback=True,
                    pace_penalty_pct=2.2,
                    wind_kph=41.0,
                    wind_gust_kph=62.0,
                    precip_mm=3.6 if hr == 16 else 2.8,
                    precip_prob=92,
                    weather_code=95,
                    is_rainy=True,
                    is_heavy_rain_or_storm=True,
                    is_strong_wind=True,
                )
            slots.append(_make_slot(hr, **overrides))

        current_slot = dict(slots[10], hour=10, hour_fmt="10:00", time_fmt="10:15")
        curve = weather.build_day_weather_curve(
            slots,
            current_slot=current_slot,
            now_hour=10,
            now_time_fmt="10:15",
            sunrise_hour=7,
            sunset_hour=18,
            date_str="2026-12-28",
        )
        return {
            "temp_c": current_slot["temp_c"],
            "dew_point_c": current_slot["dew_point_c"],
            "humidity_pct": 62.0,
            "wbgt_c": current_slot["wbgt_c"],
            "wbgt_band": current_slot["wbgt_band"],
            "wbgt_variant": current_slot["wbgt_variant"],
            "pace_penalty_pct": 0.0,
            "force_hr_fallback": False,
            "forecast_hour": 10,
            "source": "open-meteo-current",
            "day_curve": curve,
            "current": curve["current"],
            "forecast_5d": [],
            "forecast_7d": [],
        }

    @pytest.fixture(scope="module")
    def _wx_ui_server():
        pytest.importorskip("playwright.sync_api", reason="Playwright not installed")
        port = _free_port()
        td = tempfile.mkdtemp(prefix="adaptrun-wx-ui-")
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

    def _intercept_dashboard_with_weather(page, wx_payload: dict) -> None:
        def _handle(route):
            resp = route.fetch()
            body = json.loads(resp.text())
            body["weather"] = wx_payload
            route.fulfill(response=resp, json=body)

        page.route("**/api/dashboard*", _handle)

    @pytest.mark.browser
    def test_browser_weather_band_desktop_interactions(_wx_ui_server):
        from playwright.sync_api import sync_playwright

        wx_payload = _build_browser_weather_payload()
        page_errors = []
        console_errors = []

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            _intercept_dashboard_with_weather(page, wx_payload)

            page.goto(_wx_ui_server, wait_until="networkidle")
            page.wait_for_selector("#todayWeatherBand .sw-wx-now-bar")

            # Locked RIGHT NOW bar, 24 SVG hour hit targets, synchronized tracks, chips, inspected card
            now_bar = page.locator("#todayWeatherBand .sw-wx-now-bar")
            assert now_bar.is_visible()
            assert "RIGHT NOW" in now_bar.inner_text()
            assert "10:15" in now_bar.inner_text()
            assert page.locator("#todayWeatherBand svg[aria-label='24-hour running weather score curve'] .sw-wx-hit").count() == 24
            assert page.locator("#todayWeatherBand svg[aria-label='Synchronized rain periods and wind/sun tracks']").is_visible()
            assert page.locator("#todayWeatherBand .sw-wx-chip.rain").count() >= 1
            assert page.locator("#todayWeatherBand .sw-wx-chip.extreme").count() >= 1

            inspect = page.locator("#todayWeatherBand .sw-wx-inspect")
            assert inspect.is_visible()
            assert "LIVE NOW" in inspect.inner_text()

            # Click extreme future hour (16:00) -> bottom card updates, top RIGHT NOW bar stays locked at 10:15
            page.locator("#todayWeatherBand svg[aria-label='24-hour running weather score curve'] .sw-wx-hit[data-wx-hour='16']").click()
            inspect_16 = inspect.inner_text()
            assert "16:00" in inspect_16
            assert "EXTREME" in inspect_16
            assert "-" in inspect_16
            assert "LIVE NOW" not in inspect_16
            assert "10:15" in now_bar.inner_text()

            # Click Now button -> snaps bottom card back to LIVE NOW
            page.locator("#todayWeatherBand button[data-wx-jump='10']").click()
            assert "LIVE NOW" in inspect.inner_text()

            # Click rain period chip -> jumps inspected card to rain period start hour (08:00)
            page.locator("#todayWeatherBand .sw-wx-chip.rain").first.click()
            assert "08:00" in inspect.inner_text()
            assert "10:15" in now_bar.inner_text()

            # Click extreme period chip -> jumps inspected card to extreme period start hour (15:00)
            page.locator("#todayWeatherBand .sw-wx-chip.extreme").first.click()
            assert "15:00" in inspect.inner_text()
            assert "EXTREME" in inspect.inner_text()
            assert "10:15" in now_bar.inner_text()

            assert not page_errors, f"Uncaught page errors: {page_errors}"
            assert not console_errors, f"Console errors: {console_errors}"
            browser.close()

    @pytest.mark.browser
    def test_browser_weather_band_mobile_no_overflow(_wx_ui_server):
        from playwright.sync_api import sync_playwright

        wx_payload = _build_browser_weather_payload()
        page_errors = []
        console_errors = []

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            _intercept_dashboard_with_weather(page, wx_payload)

            page.goto(_wx_ui_server, wait_until="networkidle")
            page.wait_for_selector("#todayWeatherBand .sw-wx-now-bar")

            assert page.locator("#todayWeatherBand .sw-wx-inspect").is_visible()
            curve_vb = page.locator("#todayWeatherBand svg[aria-label='24-hour running weather score curve']").get_attribute("viewBox")
            assert curve_vb and curve_vb.startswith("0 0 410 "), f"Expected mobile SVG viewBox width 410, got {curve_vb}"

            overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 0, f"Horizontal overflow on 390px mobile: {overflow}px"
            assert not page_errors, f"Uncaught page errors: {page_errors}"
            assert not console_errors, f"Console errors: {console_errors}"
            browser.close()
