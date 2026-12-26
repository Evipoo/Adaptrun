"""Per-race projections behind the Plan page's race tabs."""

import json
import os
import subprocess
from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.daily_plan import build_daily_plan
from backend.models import RaceGoal
from backend.periodization import build_race_outlooks, predict_race_times
from backend.physiology import estimate_lthr_and_zones
from backend.season import add_volumes, build_season

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = date(2026, 3, 2)
CFG = EngineConfig()
ZONES = estimate_lthr_and_zones([], [], CFG)
METRICS = [
    {"date": (TODAY - timedelta(days=59 - i)).isoformat(), "run_km": 45.0 / 7.0, "run_tss": 45.0,
     "cross_train_tss": 0.0, "ctl": 45.0, "atl": 45.0, "pa_hr_valid_pct": 3.5, "state_tag": "NORMAL"}
    for i in range(60)
]


def _race(rid, weeks, km, priority, gain=0.0, **kw):
    return RaceGoal(race_id=rid, name=rid, race_date=TODAY + timedelta(weeks=weeks, days=5), distance_km=km,
                    priority=priority, elevation_gain_m=gain, **kw)


def _season(races):
    season = build_season(races, TODAY, METRICS, CFG, ZONES)
    add_volumes(season, build_daily_plan(TODAY, METRICS, ZONES, CFG, races, season["weeks"]), races, today=TODAY)
    return season


def _outlooks(races, courses=None, season=None, **kw):
    out = build_race_outlooks(races, courses or {}, season or _season(races), METRICS, ZONES, CFG, today=TODAY, **kw)
    return {o["race_id"]: o for o in out}


def _target(outlook):
    return next(r for r in outlook["projection"]["comparison_rows"] if r["is_target_race"])


@pytest.fixture(scope="module")
def season_abc():
    races = [_race("ultra", 14, 56.0, "A", 900.0), _race("marathon", 7, 42.2, "B", 300.0), _race("parkrun", 3, 5.0, "C")]
    return races, _season(races)


def test_every_upcoming_race_gets_its_own_dated_projection(season_abc):
    races, season = season_abc
    past = _race("past", -2, 10.0, "A")
    out = build_race_outlooks([*races, past], {}, season, METRICS, ZONES, CFG, today=TODAY)
    assert [(o["race_id"], o["priority"]) for o in out] == [("parkrun", "C"), ("marathon", "B"), ("ultra", "A")]
    for o in out:
        assert o["projection"]["days_to_race"] == o["days_to_race"]
        assert _target(o)["distance_km"] == o["distance_km"]
    # More of the build is done by the later race.
    assert out[2]["projection"]["ceiling_100"]["peak_4wk_km"] >= out[1]["projection"]["ceiling_100"]["peak_4wk_km"]


def test_pacing_finish_is_the_likely_race_day_time(season_abc):
    races, season = season_abc
    out = _outlooks(races, season=season)
    for rid in ("ultra", "marathon"):
        assert out[rid]["pacing_plan"]["predicted_time"] == _target(out[rid])["realistic_85_time"]
    assert out["parkrun"]["pacing_plan"] is None and out["parkrun"]["split_band"] is None


def test_small_climbs_and_near_standard_distances_count():
    def seconds(km, gain):
        return predict_race_times(270.0, upcoming_a_race=_race("r", 4, km, "B", gain))[-1]["total_sec"]

    assert seconds(10.0, 0.0) < seconds(10.0, 60.0) < seconds(10.0, 120.0)
    assert seconds(42.2, 0.0) < seconds(43.17, 0.0)


def test_gpx_replaces_typed_climb_and_missing_climb_is_flagged(season_abc):
    races, season = season_abc
    segs = [{"km": i + 1, "dist_km": 1.0, "gain_m": 40.0 if i % 2 else 0.0, "loss_m": 0.0 if i % 2 else 40.0,
             "avg_grade_pct": 4.0 if i % 2 else -4.0} for i in range(42)]
    gpx = {"filename": "m.gpx", "distance_km": 42.0, "km_segments": segs}
    typed = _outlooks(races, season=season)
    loaded = _outlooks(races, {"marathon": gpx}, season=season)
    assert typed["marathon"]["course"]["source"] == "RACE" and typed["parkrun"]["course"]["source"] == "NONE"
    assert loaded["marathon"]["course"]["source"] == "GPX"
    assert loaded["marathon"]["course"]["gain_m"] == pytest.approx(21 * 40 * 42.2 / 42.0, abs=1)
    assert loaded["marathon"]["pacing_plan"]["elevation_gain_m"] == loaded["marathon"]["course"]["gain_m"]
    assert _target(loaded["marathon"])["realistic_85_time"] != _target(typed["marathon"])["realistic_85_time"]
    assert _target(loaded["ultra"]) == _target(typed["ultra"])


def test_an_earlier_race_counts_toward_later_fitness(season_abc):
    """The B race week used to be read as the A race's own: its load was spread to nothing and the race was skipped."""
    races, season = season_abc
    ultra = _outlooks(races, season=season)["ultra"]["projection"]["ceiling_100"]
    marathon_day = races[1].race_date.isoformat()
    assert season["day_loads"][marathon_day] > 200
    skipped = {**season, "day_loads": {**season["day_loads"], marathon_day: 0.0}}
    without = _outlooks(races, season=skipped)["ultra"]["projection"]["ceiling_100"]
    assert ultra["race_day_ctl"] > without["race_day_ctl"]


def test_todays_weather_is_ignored_beyond_the_forecast():
    hot = {"temp_c": 32.0, "dew_point_c": 22.0}
    races = [_race("soon", 0, 21.1, "C"), _race("later", 8, 42.2, "A")]
    out = _outlooks(races, weather_info=hot)
    assert out["soon"]["pacing_plan"]["fueling_plan"]["heat_adjusted"] is True
    assert out["later"]["pacing_plan"]["fueling_plan"]["heat_adjusted"] is False


def test_race_tabs_label_priority_and_follow_the_selection(season_abc):
    races, season = season_abc
    out = build_race_outlooks(races, {}, season, METRICS, ZONES, CFG, today=TODAY)
    script = f"""
const els = {{}};
globalThis.document = {{ getElementById: id => (els[id] ??= {{ innerHTML: "", style: {{}} }}), addEventListener() {{}} }};
globalThis.window = globalThis;
globalThis.localStorage = {{ getItem: () => null, setItem() {{}} }};
const {{ renderRaceOutlooks, selectRace }} = await import("./frontend/js/plan.js");
const list = {json.dumps(out)};
const snap = () => ({{ tabs: els.raceTabs.innerHTML, summary: els.raceSummary.innerHTML, pacing: els.racePacingContent.innerHTML, hero: els.planRaceHero.innerHTML }});
renderRaceOutlooks(list);
const first = snap();
selectRace("parkrun");
renderRaceOutlooks(list);
console.log(JSON.stringify([first, snap()]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script], cwd=BASE_DIR, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    first, casual = json.loads(res.stdout)
    for label in ("A race", "B race", "Casual"):
        assert label in first["tabs"]
    by_id = {o["race_id"]: o for o in out}
    likely = _target(by_id["ultra"])["realistic_85_time"]
    assert likely in first["summary"] and likely in first["pacing"] and likely in first["hero"]
    # The choice survives a refresh; the hero stays on the next A race.
    assert _target(by_id["parkrun"])["realistic_85_time"] in casual["summary"]
    assert "does not taper" in casual["summary"] and "No split plan" in casual["pacing"]
    assert casual["hero"] == first["hero"]
