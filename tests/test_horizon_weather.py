import io
import json
from datetime import date, timedelta

from backend import weather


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
    assert "shortwave_radiation" in captured_urls[0]
    assert "wind_speed_10m" in captured_urls[0]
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

    # Cache hit recomputes dampened penalty from raw penalty without network refetch
    res_acc = weather.fetch_open_meteo_weather(
        lat=-33.9, lon=18.4, preferred_run_hour=6, hr_fallback_wbgt_c=22.3, heat_acclimation_pct=100.0
    )
    assert len(captured_urls) == 1
    hot_day = res_acc["forecast_7d"][1]
    assert hot_day["raw_pace_penalty_pct"] > hot_day["pace_penalty_pct"]
    assert hot_day["pace_penalty_pct"] == round(hot_day["raw_pace_penalty_pct"] * 0.55, 2)


def test_solar_wbgt_and_best_slot_ranking_by_wbgt(monkeypatch):
    weather.clear_weather_cache()
    today = date.today()
    # Same T=25, DP=15 (heat_sum_c=40.0) for hours 06..10, except 07:00 is calm blazing sun
    # while 08:00 is shaded (0 W/m2) and breezy. Ranking by WBGT must prefer 08:00 over 07:00
    # and prefer shaded/lower-WBGT hour even when heat_sum_c is identical or slightly higher.
    times, temps, dews, hums, precip, pprob, wind, gust, wmo, rad = [], [], [], [], [], [], [], [], [], []
    for hr in range(24):
        times.append(f"{today.isoformat()}T{hr:02d}:00")
        if hr == 7:
            temps.append(25.0); dews.append(15.0); wind.append(3.6); rad.append(850.0)  # calm blazing sun -> high solar WBGT
        elif hr == 8:
            temps.append(25.5); dews.append(15.0); wind.append(18.0); rad.append(0.0)   # higher T+DP (40.5), shaded -> lower WBGT!
        elif 5 <= hr <= 10:
            temps.append(27.0); dews.append(17.0); wind.append(7.2); rad.append(500.0)
        else:
            temps.append(26.0); dews.append(16.0); wind.append(7.2); rad.append(0.0)
        hums.append(55.0)
        precip.append(0.0)
        pprob.append(0)
        gust.append(wind[-1] * 1.3)
        wmo.append(0)

    payload = {
        "current": {"time": f"{today.isoformat()}T07:00", "temperature_2m": 25.0, "dew_point_2m": 15.0, "shortwave_radiation": 850.0, "wind_speed_10m": 3.6},
        "hourly": {
            "time": times, "temperature_2m": temps, "dew_point_2m": dews,
            "relative_humidity_2m": hums, "precipitation": precip,
            "precipitation_probability": pprob, "wind_speed_10m": wind,
            "wind_gusts_10m": gust, "weather_code": wmo, "shortwave_radiation": rad,
        },
    }

    monkeypatch.setattr(weather.urllib.request, "urlopen", lambda req, timeout=8: _FakeResp(payload))
    res = weather.fetch_open_meteo_weather(lat=30.0, lon=31.0, preferred_run_hour=7)
    assert res is not None
    assert res["wbgt_variant"] == "solar"
    assert res["wbgt_c"] > weather.compute_wbgt_shade_c(25.0, 15.0)
    hw = res["heat_window"]
    assert hw["best_morning"]["hour"] == 8
    slots_by_hr = {s["hour"]: s for s in hw["slots"]}
    assert slots_by_hr[7]["wbgt_variant"] == "solar"
    assert slots_by_hr[8]["wbgt_variant"] == "shade"
    assert slots_by_hr[7]["wbgt_c"] > slots_by_hr[8]["wbgt_c"]
    assert slots_by_hr[7]["raw_pace_penalty_pct"] == slots_by_hr[7]["pace_penalty_pct"]
