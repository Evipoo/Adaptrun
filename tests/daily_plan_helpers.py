"""Follows the daily allowance plan day by day, re-planning each morning as the app would."""

from datetime import date, timedelta
from typing import Callable, Dict, List, Optional

from backend.config import EngineConfig
from backend.daily_plan import build_daily_plan
from backend.models import RaceGoal, SanitizedActivity, WellnessDay
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.plan_risk import LOAD_PER_KM
from backend.schedule import assemble_adaptation_bundle
from backend.season import build_season

MONDAY = date(2026, 11, 23)
WEEK_SHAPE = (0.14, 0.17, 0.14, 0.17, 0.0, 0.27, 0.11)
ZONES = estimate_lthr_and_zones([], [], EngineConfig())


def run(day: date, km: float, hard: bool = False) -> SanitizedActivity:
    return SanitizedActivity(
        activity_id=f"a_{day}", activity_date=day, sport_type="Run", name="Threshold intervals" if hard else "Easy Run",
        duration_min=km * 5.5, distance_km=round(km, 2), avg_hr=165 if hard else 140,
        sanitized_tss=km * 6.0 * (LOAD_PER_KM["HARD"] if hard else 1.0), mechanical_load=km * 4.5,
    )


def history(today: date, weekly_km: float = 50.0, days: int = 100) -> list:
    out = []
    for back in range(days, 0, -1):
        day = today - timedelta(days=back)
        if WEEK_SHAPE[day.weekday()]:
            out.append(run(day, WEEK_SHAPE[day.weekday()] * weekly_km, hard=day.weekday() == 1))
    return out


def race(distance_km: float, weeks: int, **extra) -> RaceGoal:
    return RaceGoal(race_id="r", name="R", race_date=MONDAY + timedelta(weeks=weeks, days=6), distance_km=distance_km,
                    priority="A", **extra)


def plan(today: date, acts: list, races: list, cfg: EngineConfig, tags: Optional[Dict[date, str]] = None,
         wellness: Optional[Dict[date, dict]] = None, **kwargs) -> dict:
    first = min(a.activity_date for a in acts)
    days = []
    for i in range((today - first).days + 1):
        d = first + timedelta(days=i)
        values = {"hrv_rmssd": 60 + (i % 5) - 2, "rhr": 50 + (i % 3), "sleep_hours": 7.8}
        values.update((wellness or {}).get(d, {}))
        days.append(WellnessDay(day=d, state_tag=(tags or {}).get(d, "NORMAL"), **values))
    metrics = compute_daily_metrics(days, acts, cfg, zones_info=ZONES, extend_to_today=True, races=races, today_ref=today)
    season = build_season(races, today, metrics, cfg, ZONES)
    return build_daily_plan(today, metrics, ZONES, cfg, races, season["weeks"], **kwargs)


def follow(cfg: EngineConfig, races: List[RaceGoal], weeks: int, weekly_km: float = 50.0,
           actual: Callable[[int, dict], Optional[float]] = lambda i, day: None,
           tags: Optional[Dict[date, str]] = None, wellness: Optional[Dict[date, dict]] = None,
           initial_acts: Optional[list] = None, run_pace_min_km: float = 5.5) -> List[dict]:
    """Runs what is planned each day unless `actual(day index, planned)` returns a different distance."""
    acts = list(initial_acts) if initial_acts is not None else history(MONDAY, weekly_km)
    out, previous, planned_rest = [], None, set()
    for i in range(7 * weeks):
        today = MONDAY + timedelta(days=i)
        result = plan(today, acts, races, cfg, tags, wellness, previous=previous, outlook=False,
                      planned_rest_days=planned_rest)
        item = dict(result["days"][0], allowance=result["allowance"], horizon=result["days"])
        if item["kind"] == "REST":
            planned_rest.add(today)
        previous = result
        km = actual(i, item)
        km = item["km"] if km is None else km
        if km > 0:
            a = run(today, km, item["kind"] in ("HARD", "RACE"))
            if run_pace_min_km != 5.5:
                a = a.model_copy(update={"duration_min": km * run_pace_min_km})
            acts.append(a)
        out.append(dict(item, ran_km=km))
    return out


def weekly(days: List[dict]) -> List[float]:
    return [round(sum(d["ran_km"] for d in days[i:i + 7] if d["kind"] != "RACE"), 1) for i in range(0, len(days), 7)]


def longest(days: List[dict]) -> List[float]:
    return [max(d["ran_km"] for d in days[i:i + 7] if d["kind"] != "RACE") for i in range(0, len(days), 7)]


def bundle(today: date, acts: list, races: list, cfg: EngineConfig, wellness: Optional[Dict[date, dict]] = None, **kwargs) -> dict:
    """The whole engine for one morning, as the app runs it."""
    first = min(a.activity_date for a in acts)
    days = []
    for i in range((today - first).days + 1):
        d = first + timedelta(days=i)
        values = {"hrv_rmssd": 60 + (i % 5) - 2, "rhr": 50 + (i % 3), "sleep_hours": 7.8, **(wellness or {}).get(d, {})}
        days.append(WellnessDay(day=d, **values))
    metrics = compute_daily_metrics(days, acts, cfg, zones_info=ZONES, extend_to_today=True, races=races, today_ref=today)
    return assemble_adaptation_bundle(today, acts, metrics, ZONES, races, {}, cfg, **kwargs)
