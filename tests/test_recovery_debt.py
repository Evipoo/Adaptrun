"""Need-triggered recovery (ADR-0008). Each test names the acceptance criterion it covers."""
import os
import re
from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.models import ActivityIn, RaceGoal, WellnessDay
from backend.periodization import (
    assemble_adaptation_bundle,
    build_periodization_plan,
    build_plateau_notice,
    build_training_calendar,
    day_phase_label,
    get_week_context_for_date,
)
from backend.physiology import (
    compute_adaptive_deload_status,
    compute_daily_metrics,
    compute_strain_days,
    estimate_lthr_and_zones,
)
from backend.recovery import debt_limit, decide_day, normalize_athlete_recovery, steady_state

MON = date(2026, 3, 2)
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEEK = (0.0, 0.14, 0.20, 0.14, 0.0, 0.17, 0.35)


def _history(weekly_km, end=MON, tss_per_km=6.8):
    start = end - timedelta(weeks=len(weekly_km))
    return [
        {
            "date": (start + timedelta(days=i)).isoformat(),
            "run_km": weekly_km[i // 7] * WEEK[i % 7],
            "run_tss": weekly_km[i // 7] * WEEK[i % 7] * tss_per_km,
            "state_tag": "NORMAL",
        }
        for i in range(7 * len(weekly_km))
    ]


def _race(weeks=30, km=42.2):
    return RaceGoal(race_id="r", name="Goal", race_date=MON + timedelta(weeks=weeks, days=6), distance_km=km, priority="A")


def _plan(history=None, today=MON, weeks=26, races=None, **kw):
    return build_periodization_plan(
        [_race()] if races is None else races, horizon_weeks=weeks, daily_metrics=history, today=today, **kw
    )


def _first_recovery(plan):
    days = [d for w in plan["weeks"] for d in w["recovery_days"]]
    return days[0] if days else None


# 1. No recovery from a week count -----------------------------------------------------------------
def test_flat_volume_never_triggers_recovery():
    plan = _plan(_history([40] * 12), compliance_throttle=True)
    assert _first_recovery(plan) is None


def test_no_fixed_cadence_across_scenarios():
    gaps = set()
    for km in (25, 45, 80):
        for tol in ("VERY_LOW", "NORMAL", "VERY_HIGH"):
            weeks = _plan(current_weekly_km=km, risk_tolerance=tol)["weeks"]
            starts = [i for i, w in enumerate(weeks) if w["is_deload"] and w["recovery_days"]
                      and not (i and weeks[i - 1]["recovery_days"])]
            gaps.update(b - a for a, b in zip(starts, starts[1:]))
    assert len(gaps) >= 3


def test_old_cycle_is_gone_from_code_and_ui():
    pattern = re.compile(r"build_weeks_in_cycle|estimate_cycle_position|compute_busso_build_modulation|compute_adaptive_deload_multiplier|3:1 (progressive|wave|\(0\.78)")
    for folder in ("backend", "frontend"):
        for root, _, files in os.walk(os.path.join(REPO, folder)):
            if "vendor" in root:
                continue
            for f in files:
                if f.endswith((".py", ".js", ".html")):
                    with open(os.path.join(root, f), encoding="utf-8") as fh:
                        assert not pattern.search(fh.read()), f


# 2 & 3. State, not history length, decides ---------------------------------------------------------
def test_twelve_steady_weeks_do_not_open_with_recovery():
    week0 = _plan(_history([40] * 12))["weeks"][0]
    assert week0["recovery_days"] == [] and week0["target_km"] >= 40


def test_fresh_and_strained_histories_give_different_weeks():
    fresh = _plan(_history([40] * 12))["weeks"]
    strained = _plan(_history([40] * 12), strain_days=[MON])["weeks"]
    overloaded = _plan(_history([40] * 8 + [48, 57, 68, 80]))["weeks"]
    assert strained[0]["target_km"] < fresh[0]["target_km"]
    assert strained[1]["target_km"] < fresh[1]["target_km"]
    assert strained[0]["recovery_trigger"] == "STRAIN"
    assert overloaded[0]["recovery_trigger"] == "LOAD_DEBT"


# 4. Ramp and risk tolerance ------------------------------------------------------------------------
def test_faster_ramp_or_lower_tolerance_never_delays_recovery():
    far = MON + timedelta(weeks=99)

    def first(**kw):
        found = _first_recovery(_plan(current_weekly_km=30, races=[_race(km=89.0)], **kw))
        return date.fromisoformat(found) if found else far

    by_ramp = [first(max_volume_ramp_pct=r) for r in (0.03, 0.05, 0.08, 0.10)]
    by_tol = [first(risk_tolerance=t) for t in ("VERY_HIGH", "HIGH", "NORMAL", "LOW", "VERY_LOW")]
    assert by_ramp == sorted(by_ramp, reverse=True) and len(set(by_ramp)) > 1
    assert by_tol == sorted(by_tol, reverse=True) and len(set(by_tol)) > 1


def test_faster_ctl_ramp_still_reaches_a_higher_peak():
    peaks = [_plan(current_weekly_km=38, max_ctl_ramp_per_week=r)["peak_projected_km"] for r in (3.5, 6.0, 8.5)]
    assert peaks == sorted(peaks)


# 5. Missed training --------------------------------------------------------------------------------
def test_missed_week_does_not_bring_recovery_forward():
    full = _first_recovery(_plan(_history([30, 34, 38, 42, 47, 52]), risk_tolerance="LOW"))
    missed = _first_recovery(_plan(_history([30, 34, 38, 42, 47, 0]), risk_tolerance="LOW"))
    assert full is not None
    assert missed is None or missed >= full


# 6. Strain changes the plan, mid-week too ----------------------------------------------------------
def test_strain_midweek_lowers_the_next_seven_days_only():
    thu = MON + timedelta(days=3)
    hist = _history([40] * 13, end=MON + timedelta(weeks=1))[: 12 * 7 + 3]
    base, hit = _plan(hist, today=thu), _plan(hist, today=thu, strain_days=[thu])
    assert hit["recovery_status"]["active"] and hit["recovery_status"]["day"] == 1
    days = [d for w in hit["weeks"][:2] for d in w["recovery_days"]]
    assert days == [(thu + timedelta(days=i)).isoformat() for i in range(7)]
    assert hit["weeks"][0]["target_km"] < base["weeks"][0]["target_km"]
    assert hit["weeks"][1]["target_km"] < base["weeks"][1]["target_km"]


def test_recovery_applies_per_day_in_a_split_week():
    thu = MON + timedelta(days=3)
    hist = _history([40] * 13, end=MON + timedelta(weeks=1))[: 12 * 7 + 3]
    plan = _plan(hist, today=thu, strain_days=[thu])
    last_easy, first_normal = MON + timedelta(days=9), MON + timedelta(days=10)
    assert "(Deload)" in get_week_context_for_date(last_easy, plan, "x", None)[0]
    assert "(Deload)" not in get_week_context_for_date(first_normal, plan, "x", None)[0]


def test_intensity_share_alone_is_not_strain():
    """An ordinary polarised week sits above the intensity-share threshold; that is not a reason to cut volume."""
    cfg = EngineConfig()
    rows = [{"date": (MON + timedelta(days=i)).isoformat(), "high_intensity_share_7d": 0.45, "state_tag": "NORMAL"} for i in range(30)]
    assert compute_adaptive_deload_status(rows, cfg)["recommended"] is False
    assert compute_strain_days(rows, cfg) == []


# 7. Daily rebuilds ---------------------------------------------------------------------------------
def test_daily_rebuild_on_plan_does_not_flip_flop():
    hist = _history([40] * 8)
    states = []
    for k in range(98):
        today = MON + timedelta(days=k)
        plan = _plan(hist, today=today)
        week = plan["weeks"][0]
        active = plan["recovery_status"]["active"]
        states.append(active)
        mult = plan["recovery_status"]["multiplier"]
        rec = {date.fromisoformat(d).weekday() for d in week["recovery_days"]}
        m = mult if active else 0.78
        share = sum(WEEK[i] * (m if i in rec else 1.0) for i in range(7))
        km = week["target_km"] / share * WEEK[today.weekday()] * (mult if active else 1.0)
        hist.append({"date": today.isoformat(), "run_km": km, "run_tss": km * 6.8, "state_tag": "NORMAL"})
    runs, length = [], 1
    for a, b in zip(states, states[1:]):
        if a == b:
            length += 1
        else:
            runs.append((a, length))
            length = 1
    assert any(a for a, _ in runs), "a building plan should recover at some point"
    assert all(n >= 4 for a, n in runs if a), runs
    assert all(n >= 7 for a, n in runs if not a), runs


# 8. Horizon length ---------------------------------------------------------------------------------
def test_horizon_length_does_not_change_near_weeks():
    hist = _history([40] * 8)
    plans = [_plan(hist, weeks=n)["weeks"][:16] for n in (16, 26, 52)]
    key = [[(w["target_km"], w["phase"], w["recovery_days"]) for w in p] for p in plans]
    assert key[0] == key[1] == key[2]


# Race weeks and state machine edges ----------------------------------------------------------------
def test_recovery_never_starts_in_race_managed_weeks():
    plan = _plan(_history([40, 50, 62, 76]), races=[_race(weeks=1)], strain_days=[MON])
    assert plan["weeks"][0]["plan_mode"] == "taper"
    assert plan["weeks"][0]["recovery_days"] == [] and not plan["recovery_status"]["active"]


def test_recovery_lasts_at_least_four_days_and_strain_extends_it():
    limit = debt_limit("NORMAL")
    s = decide_day(steady_state(40, 20), MON, limit, strained=True)
    for i in range(1, 4):
        s = decide_day(s, MON + timedelta(days=i), limit)
        assert s.active
    assert decide_day(s, MON + timedelta(days=4), limit, strained=True).active
    assert not decide_day(s, MON + timedelta(days=4), limit).active


def test_prolonged_strain_is_flagged_without_cutting_further():
    hist = _history([40] * 12)
    days = [MON - timedelta(days=i) for i in range(0, 20)]
    status = _plan(hist, strain_days=days)["recovery_status"]
    first = _plan(_history([40] * 12)[:-19], today=MON - timedelta(days=19), strain_days=[MON - timedelta(days=19)])["recovery_status"]
    assert status["prolonged"] and status["day"] == 20
    assert status["multiplier"] == pytest.approx(first["multiplier"], abs=0.01)


# 9 & 10. Surfaces agree; the notice changes nothing until accepted ---------------------------------
def test_stored_recovery_rejects_bad_values():
    assert normalize_athlete_recovery({"start": "nope", "end": "2026-03-09"}) is None
    assert normalize_athlete_recovery("x") is None
    assert normalize_athlete_recovery({"start": "2026-03-02", "end": "2027-03-02"})["end"] == "2026-03-09"


def test_plateau_notice_previews_exactly_what_accepting_gives():
    hist = _history([40] * 12)
    before = _plan(hist)
    notice = build_plateau_notice(before, lambda offer: _plan(hist, athlete_recovery=offer), MON)
    assert notice["weeks"][0]["current_km"] == before["weeks"][0]["target_km"]
    after = _plan(hist, athlete_recovery=notice["recovery"])
    assert after["weeks"][0]["target_km"] == notice["weeks"][0]["suggested_km"] < before["weeks"][0]["target_km"]
    assert after["recovery_status"]["trigger"] == "ATHLETE"
    assert len([d for w in after["weeks"][:2] for d in w["recovery_days"]]) == 7
    # hidden while recovering, while snoozed, and before six weeks
    assert build_plateau_notice(after, None, MON) is None
    assert build_plateau_notice(before, None, MON, dismissed_until=(MON + timedelta(days=1)).isoformat()) is None
    assert build_plateau_notice(_plan(_history([40] * 5)), None, MON) is None


def test_bundle_calendar_and_plan_agree_on_an_accepted_recovery():
    cfg = EngineConfig(athlete_recovery={"start": MON.isoformat(), "end": (MON + timedelta(days=7)).isoformat()})
    well = [WellnessDay(day=MON - timedelta(days=i), hrv_rmssd=66.0, rhr=48.0, sleep_hours=7.8) for i in range(30, -1, -1)]
    zones = estimate_lthr_and_zones([], [], cfg)
    metrics = compute_daily_metrics(well, [], cfg, zones_info=zones, extend_to_today=True, today_ref=MON)
    b = assemble_adaptation_bundle(
        today=MON, sanitized=[], metrics=metrics, zones=zones, deload={"recommended": False}, races=[_race()],
        adherence={"compliance_throttle": False, "volume_scale": 1.0}, cfg_snap=cfg, weather_info=None,
    )
    wk = b["periodization"]["weeks"][0]
    assert "(Deload)" in b["active_phase"] and b["active_phase"] == day_phase_label(wk, MON)
    cal = build_training_calendar(
        periodization=b["periodization"], daily_metrics=metrics, sanitized_activities=[], zones_info=zones, cfg=cfg,
        today_adaptation=b["adaptation"], races=[_race()], start_day=MON, macrocycle_phase=b["active_phase"],
        precomputed_horizon=b["precomputed_horizon"], state_vector=b["state_vec"],
    )
    cal_wk = next(w for w in cal["weeks"] if w["start_date"] == MON.isoformat())
    assert cal_wk["target_km"] == wk["target_km"] and cal_wk["phase"] == wk["phase"]


def test_plateau_endpoint_accept_survives_rebuild_and_undo(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import backend.database as DB
    import backend.main as M

    db = str(tmp_path / "t.db")
    monkeypatch.setattr(DB, "DB_PATH", db)
    monkeypatch.setattr(M, "DB_PATH", db)
    monkeypatch.setattr(M, "cfg", EngineConfig())
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN", raising=False)
    DB.init_db(db)
    today = date.today()
    acts, well = [], []
    for i in range(1, 100):
        d = today - timedelta(days=i)
        well.append(WellnessDay(day=d, hrv_rmssd=60 + i % 3, rhr=48, sleep_hours=7.5))
        if WEEK[d.weekday()]:
            km = 40 * WEEK[d.weekday()]
            acts.append(ActivityIn(activity_id=f"a{i}", activity_date=d, sport_type="Run", name="Easy Run",
                                   duration_min=km * 6, distance_km=km, avg_hr=138, avg_pace_sec_km=360, gap_sec_km=360, raw_tss=km * 5))
    DB.save_activities(acts)
    DB.save_wellness(well)
    client = TestClient(M.app)

    def dash():
        r = client.get("/api/dashboard")
        assert r.status_code == 200, r.text
        return r.json()

    def total(body):
        return sum(w["target_km"] for w in body["periodization"]["weeks"][:2])

    first = dash()
    notice = first["plateau_notice"]
    assert notice, first["periodization"]["recovery_status"]
    assert total(dash()) == total(first), "showing the notice must not change the plan"
    assert client.post("/api/recovery/plateau", json={"action": "bogus"}).status_code == 422
    assert client.post("/api/recovery/plateau", json={"action": "undo"}).status_code == 409

    assert client.post("/api/recovery/plateau", json={"action": "accept"}).status_code == 200
    M.cfg.athlete_recovery = None
    M.cfg.apply_persisted(DB.load_settings())      # as after a restart
    got = {w["start_date"]: w["target_km"] for w in dash()["periodization"]["weeks"]}
    for w in notice["weeks"]:
        assert got[w["start_date"]] == w["suggested_km"]
    assert dash()["plateau_notice"] is None

    assert client.post("/api/recovery/plateau", json={"action": "undo"}).status_code == 200
    undone = dash()
    assert total(undone) == pytest.approx(total(first), abs=0.2)
    assert undone["plateau_notice"] is None        # snoozed, not nagging straight after an undo
