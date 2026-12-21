import io
import json
from datetime import date, timedelta

from backend import weather
from backend.periodization import _weather_for_horizon_day, _weather_for_sim_day


class _FakeResp:
    def __init__(self, payload: dict):
        self._buf = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._buf

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_open_meteo_7d_payload(start_day: date, temps: list[float], dews: list[float]) -> dict:
    times = []
    temperature_2m = []
    dew_point_2m = []
    relative_humidity_2m = []
    precipitation = []
    precipitation_probability = []
    wind_speed_10m = []
    wind_gusts_10m = []
    weather_code = []
    for d_idx in range(7):
        d = start_day + timedelta(days=d_idx)
        for hr in (6, 12, 18):
            times.append(f"{d.isoformat()}T{hr:02d}:00")
            temperature_2m.append(temps[d_idx])
            dew_point_2m.append(dews[d_idx])
            relative_humidity_2m.append(60.0)
            precipitation.append(8.0 if d_idx == 5 and hr == 6 else 0.0)
            precipitation_probability.append(85 if d_idx == 5 and hr == 6 else 10)
            wind_speed_10m.append(35.0 if d_idx == 5 and hr == 6 else 8.0)
            wind_gusts_10m.append(55.0 if d_idx == 5 and hr == 6 else 12.0)
            weather_code.append(95 if d_idx == 5 and hr == 6 else 1)
    return {
        "hourly": {
            "time": times,
            "temperature_2m": temperature_2m,
            "dew_point_2m": dew_point_2m,
            "relative_humidity_2m": relative_humidity_2m,
            "precipitation": precipitation,
            "precipitation_probability": precipitation_probability,
            "wind_speed_10m": wind_speed_10m,
            "wind_gusts_10m": wind_gusts_10m,
            "weather_code": weather_code,
        }
    }


def test_fetch_open_meteo_7d_and_cache_refresh(monkeypatch):
    weather.clear_weather_cache()
    today = date.today()
    captured_urls = []

    def _fake_urlopen(req, timeout=6):
        captured_urls.append(req.full_url)
        temps = [18.0, 29.0, 31.0, 20.0, 19.0, 21.0, 17.0]
        dews = [10.0, 21.0, 22.0, 11.0, 10.0, 17.0, 9.0]
        return _FakeResp(_make_open_meteo_7d_payload(today, temps, dews))

    monkeypatch.setattr(weather.urllib.request, "urlopen", _fake_urlopen)

    res = weather.fetch_open_meteo_weather(
        lat=-33.9, lon=18.4, preferred_run_hour=6, hr_fallback_wbgt_c=25.6
    )
    assert res is not None
    assert "forecast_days=7" in captured_urls[0]
    assert len(res["forecast_7d"]) == 7
    assert len(res["forecast_5d"]) == 5
    assert res["forecast_5d"] == res["forecast_7d"][:5]
    assert res["forecast_7d"][5]["is_heavy_rain_or_storm"] is True

    # Cache hit recomputes force_hr_fallback on both forecast_7d and forecast_5d
    res_low_thr = weather.fetch_open_meteo_weather(
        lat=-33.9, lon=18.4, preferred_run_hour=6, hr_fallback_wbgt_c=10.0
    )
    assert len(captured_urls) == 1  # served from cache
    assert all(d["force_hr_fallback"] is True for d in res_low_thr["forecast_7d"])
    assert res_low_thr["forecast_5d"] == res_low_thr["forecast_7d"][:5]


def test_weather_for_horizon_day_acsm_wbgt_and_legacy_levels():
    today = date(2026, 7, 1)
    w_info = {
        "temp_c": 19.0,
        "dew_point_c": 10.0,
        "forecast_7d": [
            {
                "date": today.isoformat(),
                "temp_c": 19.0,
                "dew_point_c": 10.0,
                "wbgt_c": 16.2,
                "wbgt_band": "GREEN",
                "pace_penalty_pct": 0.0,
                "force_hr_fallback": False,
                "level": "GREEN",
            },
            {
                "date": (today + timedelta(days=1)).isoformat(),
                "temp_c": 31.0,
                "dew_point_c": 22.0,
                "wbgt_c": 27.6,
                "wbgt_band": "RED",
                "pace_penalty_pct": 8.4,
                "force_hr_fallback": True,
                "level": "RED",
                "is_heavy_rain_or_storm": True,
                "is_strong_wind": True,
                "precip_mm": 9.0,
                "precip_prob": 90.0,
                "wind_kph": 34.0,
                "weather_code": 95,
            },
            {
                "date": (today + timedelta(days=2)).isoformat(),
                "temp_c": 18.0,
                "dew_point_c": 10.0,
                "wbgt_c": 15.6,
                "wbgt_band": "GREEN",
                "pace_penalty_pct": 0.0,
                "force_hr_fallback": False,
                "level": "GREEN",
            },
            {
                "date": (today + timedelta(days=6)).isoformat(),
                "temp_c": 26.0,
                "dew_point_c": 18.0,
                "wbgt_c": 23.0,
                "wbgt_band": "YELLOW",
                "pace_penalty_pct": 3.1,
                "force_hr_fallback": False,
                "level": "YELLOW",
            },
        ],
    }
    d1 = _weather_for_horizon_day(w_info, today + timedelta(days=1))
    assert d1 is not None
    assert d1["wbgt_c"] == 27.6
    assert d1["wbgt_band"] == "RED"
    assert d1["pace_penalty_pct"] == 8.4
    assert d1["force_hr_fallback"] is True
    assert d1["cooler_day_ahead"] is True
    assert d1["is_heavy_rain_or_storm"] is True
    assert d1["is_strong_wind"] is True

    d6 = _weather_for_sim_day(w_info, today + timedelta(days=6))
    assert d6 is not None
    assert d6["wbgt_band"] == "YELLOW"
    assert d6["wbgt_c"] == 23.0

    # Legacy forecast_5d fixture without wbgt_c/wbgt_band preserves EXTREME level & populates WBGT
    legacy = {
        "forecast_5d": [
            {"date": today.isoformat(), "temp_c": 32.0, "dew_point_c": 18.0, "heat_sum_c": 50.0, "level": "EXTREME"},
            {"date": (today + timedelta(days=1)).isoformat(), "temp_c": 19.0, "dew_point_c": 10.0, "heat_sum_c": 29.0, "level": "COOL"},
        ]
    }
    ld0 = _weather_for_horizon_day(legacy, today)
    assert ld0 is not None
    assert ld0["level"] == "EXTREME"
    assert ld0["wbgt_c"] > 20.0
    assert ld0["cooler_day_ahead"] is True

    # fallback_top_level works when forecast list does not contain target day
    top_only = {"temp_c": 28.0, "dew_point_c": 20.0}
    assert _weather_for_horizon_day(top_only, today, fallback_top_level=False) is None
    fb = _weather_for_horizon_day(top_only, today, fallback_top_level=True)
    assert fb is not None
    assert fb["wbgt_c"] > 22.0
