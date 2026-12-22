"""Regression tests for the v5.6.5 functional audit (high-severity findings)."""
import datetime as _dt
import os
from datetime import date, timedelta

import pytest

import backend.periodization as P
from backend.config import EngineConfig
from backend.models import ActivityIn, RaceGoal, WellnessDay, name_has
from backend.physiology import compute_daily_metrics, estimate_lthr_and_zones
from backend.planner import build_structured_workout
from backend.sanitizer import sanitize_activity
from backend import selector


def _run(day, km, dur, name="Run", hr=140):
    return ActivityIn(
        activity_id=f"{day}-{name}-{km}", activity_date=day, sport_type="Run", name=name,
        duration_min=dur, distance_km=km, avg_hr=hr, avg_pace_sec_km=dur * 60 / km,
        gap_sec_km=dur * 60 / km, raw_tss=dur * 0.8,
    )


@pytest.fixture(scope="module")
def zones():
    cfg = EngineConfig()
    well = [WellnessDay(day=date(2026, 3, 1) + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5) for i in range(30)]
    return estimate_lthr_and_zones([], well, cfg)


# 1. Planned deload -> rebound week must not trip the volume-ramp cap -------------------------
def test_rebound_after_deload_is_not_a_volume_spike():
    cfg = EngineConfig()
    start = date(2026, 1, 5)
    weekly = [50, 52, 54, 42, 54, 56]       # build, build, build, deload (~78%), rebound, build
    acts, well = [], []
    for w, km in enumerate(weekly):
        for d in range(7):
            day = start + timedelta(weeks=w, days=d)
            well.append(WellnessDay(day=day, hrv_rmssd=60, rhr=48, sleep_hours=7.5))
            if d in (0, 1, 2, 3, 5):
                acts.append(_run(day, km / 5, km / 5 * 5.5))
    rows = compute_daily_metrics(well, [sanitize_activity(a, cfg) for a in acts], cfg)
    rebound = rows[4 * 7:6 * 7]
    assert not any(r["vol_ramp_exceeded"] for r in rebound)


def test_genuine_volume_spike_is_still_flagged():
    cfg = EngineConfig()
    start = date(2026, 1, 5)
    weekly = [40, 40, 40, 40, 65]           # +31% 2-week jump (105 vs 80 km) with no preceding deload
    acts, well = [], []
    for w, km in enumerate(weekly):
        for d in range(7):
            day = start + timedelta(weeks=w, days=d)
            well.append(WellnessDay(day=day, hrv_rmssd=60, rhr=48, sleep_hours=7.5))
            if d in (0, 1, 2, 3, 5):
                acts.append(_run(day, km / 5, km / 5 * 5.5))
    rows = compute_daily_metrics(well, [sanitize_activity(a, cfg) for a in acts], cfg)
    assert any(r["vol_ramp_exceeded"] for r in rows[4 * 7:])


# 2. Build steps are anchored to history ----------------------------------------
class _FakeDate(_dt.date):
    _today = date(2026, 3, 2)

    @classmethod
    def today(cls):
        return cls._today


def _history(weekly_km, start):
    out = []
    for w, km in enumerate(weekly_km):
        for d in range(7):
            out.append({"date": (start + timedelta(weeks=w, days=d)).isoformat(), "run_km": km / 7, "run_tss": km, "state_tag": "NORMAL"})
    return out


def test_build_step_needs_three_logged_weeks():
    assert P.last_week_supports_build_step(_history([50, 50], date(2026, 2, 16)), date(2026, 3, 2)) is False


def test_build_step_waits_a_week_after_a_cutback():
    hist = _history([50, 50, 50, 50, 38], date(2026, 1, 26))
    assert P.last_week_supports_build_step(hist, date(2026, 3, 2)) is False
    hist = _history([50, 50, 50, 38, 50], date(2026, 1, 26))
    assert P.last_week_supports_build_step(hist, date(2026, 3, 2)) is True


# 3. Name-based intensity classification --------------------------------------------------------
@pytest.mark.parametrize("name", ["Easy 10k", "Morning run", "Chilly easy run", "Embrace the day", "Easy 5k"])
def test_non_quality_names_are_not_high_intensity(name):
    a = sanitize_activity(_run(date(2026, 3, 1), 10, 60, name=name, hr=130), EngineConfig())
    assert selector._classify_activity_zones_min(a, None)[2] == 0.0
    assert not selector._is_high_intensity_activity(a, None)


@pytest.mark.parametrize("name", ["Hill repeats", "Threshold 4x8", "VO2max intervals", "Fartlek", "Local 10k race", "Hills"])
def test_quality_names_still_detected(name):
    a = sanitize_activity(_run(date(2026, 3, 1), 10, 60, name=name, hr=130), EngineConfig())
    assert selector._is_high_intensity_activity(a, None)


def test_name_has_is_word_bounded():
    assert name_has("Warm up + legs", "leg")
    assert not name_has("Warm up", "arm")
    assert name_has("Hill Repeats", "hill")
    assert not name_has("Hilly loop", "hill")


# 4. Duration caps -------------------------------------------------------------------------------
@pytest.mark.parametrize("wtype,phase,dist,cap", [
    ("THRESHOLD", "Peak / Specific", 42.2, 45),
    ("THRESHOLD", "Build", 21.1, 40),
    ("THRESHOLD", "Build", 21.1, 35),
    ("SUSTAINED_CLIMB", "Peak / Specific", 56.0, 45),
    ("VO2MAX", "Build", 10.0, 35),
    ("DOWNHILL_CONDITIONING", "Build", 56.0, 45),
    ("HILL_REPS", "Build", 21.1, 35),
    ("TEMPO_Z3", "Build", 21.1, 35),
])
def test_interval_sessions_respect_day_cap(zones, wtype, phase, dist, cap):
    wo = build_structured_workout(wtype, zones, current_ctl=60, target_race_distance_km=dist,
                                  macrocycle_phase=phase, max_duration_cap_min=cap)
    assert wo["duration_min"] <= cap


def test_hill_rep_reported_duration_matches_structure(zones):
    import re
    wo = build_structured_workout("HILL_REPS", zones, current_ctl=60, macrocycle_phase="Build", max_duration_cap_min=35)
    syn = wo["intervals_icu_syntax"]
    wu = int(re.search(r"Warmup\n- (\d+)m", syn).group(1))
    cd = int(re.search(r"Cooldown\n- (\d+)m", syn).group(1))
    reps = int(re.search(r"Hill Repeats (\d+)x", syn).group(1))
    jog = 2                                 # fixed jog-down minutes per rep in build_structured_workout
    structure = wu + round(reps * 45 / 60) + reps * jog + cd
    assert wo["duration_min"] == structure


# 5. Return-to-Run gate survives short sync gaps inside a medical break -------------------------------
def _injury_block(gap_len):
    start = date(2026, 3, 1)
    well = []
    for i in range(60):
        d = start + timedelta(days=i)
        if 20 <= i < 32:
            if 25 <= i < 25 + gap_len:
                continue
            well.append(WellnessDay(day=d, hrv_rmssd=55, rhr=50, sleep_hours=7, state_tag="INJURY"))
        else:
            well.append(WellnessDay(day=d, hrv_rmssd=55, rhr=50, sleep_hours=7))
    return compute_daily_metrics(well, [], EngineConfig())


def test_single_missing_day_does_not_shorten_rtr_gate():
    rows = _injury_block(1)
    assert rows[25]["state_tag"] == "INJURY"
    assert {r["rtr_total_days"] for r in rows if r["rtr_gate_active"]} == {14}


def test_long_gap_is_not_bridged():
    rows = _injury_block(5)                 # > 3 missing days: treated as a genuine break in tagging
    assert rows[27]["state_tag"] != "INJURY"


# 6. Optional API token guard -------------------------------------------------------------------------------
def test_api_token_guard(monkeypatch, tmp_path):
    monkeypatch.setenv("ADAPTRUN_DB_PATH", str(tmp_path / "t.db"))
    from fastapi.testclient import TestClient
    import importlib
    import backend.database as db
    importlib.reload(db)
    import backend.main as main
    importlib.reload(main)
    monkeypatch.setenv("ADAPTRUN_AUTH_TOKEN", "s3cret/+token")
    with TestClient(main.app) as c:
        assert c.get("/api/system/backup").status_code == 401
        assert c.get("/api/dashboard").status_code == 401
        assert c.get("/api/dashboard", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/api/dashboard", headers={"Authorization": "Bearer s3cret/+token"}).status_code == 200
        c.cookies.set("adaptrun_token", "s3cret%2F%2Btoken")      # URL-encoded, as written by the UI
        assert c.get("/api/system/backup").status_code == 200
        assert c.get("/manifest.json").status_code == 200           # static shell stays reachable
    monkeypatch.delenv("ADAPTRUN_AUTH_TOKEN")
    with TestClient(main.app) as c:
        assert c.get("/api/dashboard").status_code == 200


# 7. Packaging ------------------------------------------------------------------------------------------------
def test_docker_packaging_files_present():
    root = os.path.dirname(os.path.dirname(__file__))
    for f in ("Dockerfile", ".env.example", "docker-compose.yml", "requirements.txt"):
        assert os.path.isfile(os.path.join(root, f)), f


# 8. v5.6.6 Deep Audit Regression Tests (Phases 1-3) ---------------------------------------------------------
def test_rtr_trailing_unsynced_day_mixed_tags_and_partial_row_stay_bridged():
    start = date(2026, 3, 1)
    # 8a. Partial NORMAL row (sleep present, HRV/RHR missing) mid-injury stays bridged -> 14d RTR
    well_partial = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5) for i in range(5)]
    for i in range(5, 10):
        well_partial.append(WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5, state_tag="INJURY"))
    well_partial.append(WellnessDay(day=start + timedelta(days=10), hrv_rmssd=None, rhr=None, sleep_hours=7.5, state_tag="NORMAL"))
    for i in range(11, 15):
        well_partial.append(WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5, state_tag="INJURY"))
    for i in range(15, 35):
        well_partial.append(WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5))
    rows_p = compute_daily_metrics(well_partial, [], EngineConfig())
    assert rows_p[10]["state_tag"] == "INJURY"
    assert {r["rtr_total_days"] for r in rows_p if r["rtr_gate_active"]} == {14}

    # 8b. Mixed INJURY + 1 missing day + ILLNESS stays bridged -> 14d RTR
    well_mix = [WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5) for i in range(5)]
    for i in range(5, 9):
        well_mix.append(WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5, state_tag="INJURY"))
    for i in range(10, 14):
        well_mix.append(WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5, state_tag="ILLNESS"))
    for i in range(14, 34):
        well_mix.append(WellnessDay(day=start + timedelta(days=i), hrv_rmssd=60, rhr=48, sleep_hours=7.5))
    rows_m = compute_daily_metrics(well_mix, [], EngineConfig())
    assert rows_m[9]["state_tag"] in ("INJURY", "ILLNESS")
    assert {r["rtr_total_days"] for r in rows_m if r["rtr_gate_active"]} == {14}

    # 8c. Trailing unsynced today after INJURY stays INJURY (never prematurely prescribes running)
    ref_today = date(2026, 4, 10)
    well_trail = [
        WellnessDay(day=ref_today - timedelta(days=10 - i), hrv_rmssd=60, rhr=48, sleep_hours=7.5, state_tag="INJURY")
        for i in range(10)
    ]
    rows_t = compute_daily_metrics(well_trail, [], EngineConfig(), extend_to_today=True, today_ref=ref_today)
    assert rows_t[-1]["state_tag"] == "INJURY"
    assert rows_t[-1]["rtr_gate_active"] is False


def test_volume_ramp_blocks_layoffs_and_outliers_but_allows_qualifier_rebound():
    cfg = EngineConfig()
    def _flags(weekly):
        start = date(2026, 1, 5)
        acts, well = [], []
        for w, km in enumerate(weekly):
            for d in range(7):
                day = start + timedelta(weeks=w, days=d)
                well.append(WellnessDay(day=day, hrv_rmssd=60, rhr=48, sleep_hours=7.5))
                if km > 0 and d in (0, 1, 2, 3, 5):
                    acts.append(_run(day, km / 5.0, km / 5.0 * 5.5))
        rows = compute_daily_metrics(well, [sanitize_activity(a, cfg) for a in acts], cfg)
        return [any(r["vol_ramp_exceeded"] for r in rows[w * 7:(w + 1) * 7]) for w in range(len(weekly))]

    # Multi-week layoff -> jump must still be flagged
    assert _flags([80, 80, 80, 0, 0, 0, 58])[-1] is True
    assert _flags([80, 80, 80, 0, 0, 0, 30])[-1] is True
    # Single outlier spike 4 weeks ago must not disable protection
    assert _flags([40, 80, 40, 40, 40, 65])[-1] is True
    # Qualifier B-race mini-taper (72%) + 1wk recovery (55%) -> 92% handoff must NOT false-flag
    assert _flags([80, 80, 80, 57.6, 44.0, 73.6])[-1] is False


def test_volume_ramp_single_week_break_exemption_and_guards():
    cfg = EngineConfig()

    def _flags(weekly, week_tags=None):
        start = date(2026, 1, 5)
        acts, well = [], []
        week_tags = week_tags or {}
        for w, km in enumerate(weekly):
            tag = week_tags.get(w, "NORMAL")
            for d in range(7):
                day = start + timedelta(weeks=w, days=d)
                well.append(WellnessDay(day=day, hrv_rmssd=60, rhr=48, sleep_hours=7.5, state_tag=tag))
                if km > 0 and d in (0, 1, 2, 3, 5):
                    acts.append(_run(day, km / 5.0, km / 5.0 * 5.5))
        rows = compute_daily_metrics(well, [sanitize_activity(a, cfg) for a in acts], cfg)
        return [any(r["vol_ramp_exceeded"] for r in rows[w * 7:(w + 1) * 7]) for w in range(len(weekly))]

    # 1. Single non-injury missed week -> 85% -> 100% -> 105% must not trigger vol_ramp_exceeded in Weeks 1-3 back
    clean_return = _flags([60, 60, 60, 0, 51, 60, 63])
    assert clean_return[4:7] == [False, False, False]

    # 2. 2-week layoff -> rapid return must still trigger vol_ramp_exceeded
    two_week_layoff = _flags([60, 60, 0, 0, 51, 60])
    assert two_week_layoff[5] is True

    # 3. Single missed week with INJURY or ILLNESS must still trigger vol_ramp_exceeded on rapid return
    injury_return = _flags([60, 60, 60, 0, 51, 60], week_tags={3: "INJURY"})
    assert injury_return[5] is True

    illness_return = _flags([60, 60, 60, 0, 51, 60], week_tags={3: "ILLNESS"})
    assert illness_return[5] is True


def test_post_race_recovery_persists_day_after_race_and_volume_progresses():
    q = RaceGoal(race_id="q", name="Qualifier 42k", race_date=date(2026, 4, 12), distance_km=42.2, priority="B", is_qualifier=True)
    a = RaceGoal(race_id="a", name="Two Oceans 56k", race_date=date(2026, 6, 13), distance_km=56.0, priority="A")
    hist = [{"date": (date(2026, 2, 1) + timedelta(days=i)).isoformat(), "run_km": 8.0, "run_tss": 54.0, "state_tag": "NORMAL"} for i in range(70)]
    p_mon = P.build_periodization_plan([q, a], horizon_weeks=16, daily_metrics=hist, today=date(2026, 4, 13))
    assert p_mon["weeks"][0]["phase"] == "Post-B-Race Recovery"
    assert p_mon["weeks"][0]["is_deload"] is True

    # 12-week rolling progression should grow meaningfully rather than stagnating after deloads
    race = RaceGoal(race_id="m", name="Marathon", race_date=date(2026, 12, 20), distance_km=42.2, priority="A")
    h2 = _history([50] * 6, date(2026, 1, 19))
    targets = []
    for step in range(12):
        d_now = date(2026, 3, 2) + timedelta(weeks=step)
        plan = P.build_periodization_plan([race], horizon_weeks=26, daily_metrics=h2, today=d_now)
        wk = plan["weeks"][0]
        targets.append(wk["target_km"])
        for d in range(7):
            h2.append({"date": (d_now + timedelta(days=d)).isoformat(), "run_km": wk["target_km"] / 7.0, "run_tss": wk["target_km"], "state_tag": "NORMAL"})
    assert max(targets) >= 62.0


def test_midweek_quality_run_does_not_hijack_pinned_saturday_long_run(zones):
    cfg = EngineConfig()
    cfg.day_constraints["5"] = {"role": "PIN_LONG_RUN", "max_duration_min": 210}
    well = [WellnessDay(day=date(2026, 3, 1) + timedelta(days=i), hrv_rmssd=62.0, rhr=48.0, sleep_hours=7.5) for i in range(65)]
    acts = []
    for w in range(6):
        mon = date(2026, 3, 16) + timedelta(weeks=w)
        acts.append(_run(mon, 8.2, 45, name="Easy Aerobic Run", hr=140))
        acts.append(ActivityIn(
            activity_id=f"t{w}", activity_date=mon + timedelta(days=1), sport_type="Run", name="Threshold 3x10m",
            duration_min=65, distance_km=13.5, avg_hr=165, avg_pace_sec_km=288, gap_sec_km=284, raw_tss=84,
            is_interval_or_race=True, time_in_zones_min={"Z1": 10, "Z2": 20, "Z3": 5, "Z4": 30, "Z5": 0},
        ))
        acts.append(_run(mon + timedelta(days=2), 8.2, 45, name="Easy Aerobic Run", hr=140))
        acts.append(_run(mon + timedelta(days=3), 8.2, 45, name="Easy Aerobic Run", hr=140))
        if w < 5:
            acts.append(_run(mon + timedelta(days=5), 19.8, 110, name="Aerobic Long Run", hr=146))
    san = [sanitize_activity(a, cfg) for a in acts]
    target_sat = date(2026, 4, 25)
    races = [RaceGoal(race_id="a", name="Two Oceans 56k", race_date=date(2026, 6, 13), distance_km=56.0, priority="A", elevation_gain_m=1150, elevation_loss_m=1150)]
    m_sat = [m for m in compute_daily_metrics(well, san, cfg, zones_info=zones, races=races) if m["date"] <= target_sat.isoformat()]
    sv = selector.compute_athlete_state_vector(target_sat, m_sat, san, zones, cfg, week_target_km=56.0)
    ad = selector.select_optimal_workout(
        target_day=target_sat, state_vector=sv, today_metrics=m_sat[-1], recent_metrics=m_sat[-7:],
        zones_info=zones, cfg=cfg, target_race_distance_km=56.0, macrocycle_phase="Peak / Specific",
        week_target_km=56.0, races=races, target_vert_m=1000, course_profile="UNDULATING",
    )
    assert ad["adapted_type"] in ("LONG_RUN", "RACE_PACE_LONG")
    assert ad["selection_rationale"]["pin_honored"] is True


def test_all_archetypes_respect_tight_caps_syntax_sum_and_quality_compliance(zones):
    import re
    from backend.planner import build_prescription_record

    def _syn_min(syn: str) -> float:
        tot = 0.0
        for blk in re.split(r"\n\s*\n", syn.strip()):
            lines = [ln.strip() for ln in blk.strip().splitlines() if ln.strip()]
            reps = 1
            for ln in lines:
                if not ln.startswith("- "):
                    m = re.search(r"(\d+)x\b", ln)
                    if m:
                        reps = int(m.group(1))
            bsec = 0.0
            for ln in lines:
                if ln.startswith("- "):
                    mm = re.match(r"^- (\d+(?:\.\d+)?)m\b", ln)
                    ms = re.match(r"^- (\d+(?:\.\d+)?)s\b", ln)
                    if mm:
                        bsec += float(mm.group(1)) * 60.0
                    elif ms:
                        bsec += float(ms.group(1))
            tot += reps * bsec
        return round(tot / 60.0, 2)

    for wt in ("EASY_AEROBIC", "EASY_STRIDES", "TEMPO_Z3", "HILL_REPS", "SUSTAINED_CLIMB",
               "DOWNHILL_CONDITIONING", "THRESHOLD", "VO2MAX", "LONG_RUN", "RACE_PACE_LONG", "B2B_FATIGUE_RUN"):
        for cap in (25, 30, 35, 40, 45, 60):
            wo = build_structured_workout(
                wt, zones, current_ctl=70, target_race_distance_km=56.0,
                macrocycle_phase="Peak / Specific", max_duration_cap_min=cap,
                heat_pace_penalty_pct=4.0,
            )
            assert wo["duration_min"] <= cap, (wt, cap, wo["duration_min"])
            assert abs(_syn_min(wo["intervals_icu_syntax"]) - wo["duration_min"]) <= 1.0, (wt, cap, wo["duration_min"], _syn_min(wo["intervals_icu_syntax"]))

    # Hill reps quality target matches actual work (~4.5m for 6x45s), not 11m+
    hill_wo = build_structured_workout("HILL_REPS", zones, current_ctl=65, macrocycle_phase="Peak / Specific", max_duration_cap_min=60)
    hill_rx = build_prescription_record({"date": "2026-03-01", "adapted_type": "HILL_REPS", "modality": "HYBRID", "workout": hill_wo}, zones)
    assert hill_rx.target_quality_min == hill_wo["quality_min"] <= 6.0


def test_intervals_rest_delete_zero_zones_csv_zeros_and_strength_keywords(tmp_path):
    from backend.intervals_client import IntervalsClient, parse_intervals_activity, parse_intervals_wellness_row, parse_activities_csv
    from backend.database import init_db, save_settings, create_sqlite_backup

    # 1. 1-day push deletes stale event on REST instead of pushing a Run workout
    client = IntervalsClient("i1", "k")
    calls = []
    def fake_req(method, path, body=None):
        calls.append((method, path))
        if method == "GET":
            return [{"id": "ev1", "name": "[AdaptRun] Old Threshold"}]
        return {"id": "ev1"}
    client._request = fake_req
    resp = client.push_daily_workout(date(2026, 3, 1), "Rest", "Rest Day\n- 20m Z1 HR", workout_type="REST")
    assert resp["action"] == "DELETED"
    assert ("DELETE", "/athlete/i1/events/ev1") in calls

    # 2. Easy Run on Track not flagged as interval; zero HR zones falls back to pace zones
    a1 = parse_intervals_activity({
        "id": "i1", "start_date_local": "2026-03-01T06:00:00", "type": "Run",
        "name": "Easy Run on Track", "moving_time": 2400, "distance": 7500,
        "icu_hr_zone_times": [0, 0, 0, 0, 0], "icu_pace_zone_times": [600, 1800, 0, 0, 0],
    })
    assert a1.is_interval_or_race is False
    assert a1.time_in_zones_min["Z2"] == 30.0

    # 3. Intervals.icu feel=5 preserved
    assert parse_intervals_wellness_row({"id": "2026-03-01", "feel": 5}).feel == 5

    # 4. CSV preserves 0.0 descent, ignores wrist `avg temp`, parses explicit `ambient_temp_c=0.0`, and handles short 150m track rep
    csv_txt = "date,activity type,title,time,distance,total ascent,total descent,avg temp,ambient_temp_c\n2026-03-01,Running,Uphill,3:00:00,30.0,1500,0,22,0\n2026-03-02,Running,150m Stride,0:30,150,0,0,10,\n"
    acts_c = parse_activities_csv(csv_txt)
    assert acts_c[0].elevation_loss_m == 0.0 and acts_c[0].temp_c == 0.0
    assert acts_c[1].distance_km == 0.15 and acts_c[1].temp_c is None

    # 5. Strength warmup / comeback names not misclassified as upper-only
    for nm in ("Hamstring & Glute Warmup", "Kettlebell Warmup", "Comeback Strength"):
        sa = sanitize_activity(ActivityIn(activity_id=nm, activity_date=date(2026, 3, 1), sport_type="WeightTraining", name=nm, duration_min=45), EngineConfig())
        assert sa.is_lower_body_strength is True

    # 6. SQLite backup scrubs plaintext intervals_api_key
    db_p = str(tmp_path / "src.db")
    bak_p = str(tmp_path / "bak.db")
    init_db(db_p)
    save_settings(EngineConfig(intervals_api_key="SUPER_SECRET_KEY_XYZ").export_persisted(), db_path=db_p)
    create_sqlite_backup(bak_p, db_path=db_p)
    assert b"SUPER_SECRET_KEY_XYZ" not in open(bak_p, "rb").read()


def test_backup_scrubs_replaced_secrets_left_in_free_space(tmp_path):
    from backend.database import create_sqlite_backup, get_conn, init_db, load_settings, save_settings

    db_p, bak_p = str(tmp_path / "src.db"), str(tmp_path / "bak.db")
    init_db(db_p)
    old_key = "OLD_REPLACED_KEY_" + "x" * 9000     # long enough to leave free pages behind when replaced
    save_settings({"intervals_api_key": old_key, "auto_sync_hour": 7}, db_path=db_p)
    save_settings({"intervals_api_key": "NEW_KEY_ABC", "notification_webhook_url": "https://hook.example/SECRET_TOPIC"}, db_path=db_p)
    conn = get_conn(db_p)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    assert b"OLD_REPLACED_KEY_" in open(db_p, "rb").read(), "precondition: the old key is still in the live file"

    create_sqlite_backup(bak_p, db_path=db_p)
    raw = open(bak_p, "rb").read()
    for secret in (b"OLD_REPLACED_KEY_", b"NEW_KEY_ABC", b"SECRET_TOPIC"):
        assert secret not in raw
    assert load_settings(bak_p)["auto_sync_hour"] == 7
    assert load_settings(db_p)["intervals_api_key"] == "NEW_KEY_ABC"


def test_backtester_walk_forward_never_falls_back_to_insample_full_history():
    from backend.backtester import run_backtest
    from backend.models import BacktestRequest
    start = date(2025, 1, 1)
    rows = [{
        "date": (start + timedelta(days=i)).isoformat(), "state_tag": "NORMAL",
        "hrv_z": 0.0, "hrv_cv": 5.0, "rhr_z": 0.0, "sleep_hours": 7.5,
        "sys_acwr": 1.0, "mech_acwr": 1.0, "ctl_ramp_exceeded": False, "vol_ramp_exceeded": False,
        "pa_hr_valid_pct": None, "soreness": None, "fatigue": None, "feel": None, "negative_outcome": False,
    } for i in range(260)]
    for idx in (45, 55, 65, 75, 85, 95):
        rows[idx]["hrv_z"] = -1.1
        rows[idx + 1]["negative_outcome"] = True
    for idx in range(105, 185, 4):
        rows[idx]["hrv_z"] = -1.1
    for idx in (190, 200):
        rows[idx]["rhr_z"] = 1.6
        rows[idx + 1]["negative_outcome"] = True
    req = BacktestRequest(hrv_z_downgrade=-1.0, hrv_cv_alert=10.0, rhr_z_alert=1.5, acwr_caution=1.35, train_window_days=120, test_window_days=50, step_days=60)
    res = run_backtest(rows, req, cfg=EngineConfig())
    assert res["recommended_ruleset"]["risk_tolerance"] == res["walk_forward"]["recommended_risk_tolerance"]
