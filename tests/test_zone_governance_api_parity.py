"""Issue #12: zone governance, Max HR calibration & sync precedence, API validation parity, atomic settings."""
import os
import tempfile
from datetime import date, timedelta

import pytest
from fastapi import HTTPException

import backend.database as DB
import backend.main as M
from backend.config import EngineConfig, normalize_hr_test_anchors
from backend.hr_zones import compute_sustained_max_hr, evaluate_hr_zones_full
from backend.models import ActivityIn, SanitizedActivity, WellnessDay


def _san_run(act_id, day, avg_hr=151.0, pa_hr=2.2):
    return SanitizedActivity(
        activity_id=act_id, activity_date=day, sport_type="Run", name="Steady Aerobic Run",
        duration_min=55.0, distance_km=10.0, elevation_gain_m=50.0, elevation_loss_m=50.0,
        avg_hr=avg_hr, max_hr=avg_hr + 10, avg_pace_sec_km=330.0, gap_sec_km=330.0,
        raw_tss=50.0, corrected_tss=50.0, pa_hr_decoupling=pa_hr, pa_hr_valid=True,
        temp_c=12.0, dew_point_c=6.0,
    )


TODAY = date(2026, 6, 1)
WELL = [WellnessDay(day=TODAY - timedelta(days=i), rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5) for i in range(10)]
ACTS = [_san_run(f"s{i}", TODAY - timedelta(days=5 + i * 7), avg_hr=151.0 + (i % 2)) for i in range(4)]
LT2_CURVE = [{"window_days": 90, "duration_sec": 1200, "bpm": 190.0, "fetched_date": TODAY.isoformat()}]  # -> LT2 180


# ---------------------------------------------------------------- FRIEL_LTHR proposals

def test_friel_lthr_confirmed_baseline_still_receives_lt2_proposal():
    cfg = EngineConfig(
        max_hr_default=198, resting_hr_default=48, hr_zone_model="FRIEL_LTHR",
        confirmed_lt2_bpm=172, lthr_source="CONFIRMED",
    )
    res = evaluate_hr_zones_full(ACTS, WELL, cfg, hr_curve_points=LT2_CURVE, reference_date=TODAY)
    assert res["hr_zone_model"] == "FRIEL_LTHR"
    assert res["lt2_bpm"] == 172
    prop = res["pending_proposal"]
    assert prop["has_proposal"] is True
    assert prop["proposed_lt2_bpm"] == 180
    assert prop["proposed_lt2_bpm"] - prop["proposed_lt1_bpm"] >= 7
    assert prop["proposed_zones"][3]["hr_max"] == 179  # Friel Z4 ends at LTHR - 1


def test_friel_lthr_sub_2bpm_shift_or_manual_lock_does_not_propose():
    cfg = EngineConfig(max_hr_default=198, hr_zone_model="FRIEL_LTHR", confirmed_lt2_bpm=179, lthr_source="CONFIRMED")
    res = evaluate_hr_zones_full(ACTS, WELL, cfg, hr_curve_points=LT2_CURVE, reference_date=TODAY)
    assert res["pending_proposal"]["has_proposal"] is False

    cfg_lock = EngineConfig(max_hr_default=198, hr_zone_model="FRIEL_LTHR", lthr_override_bpm=172)
    res_lock = evaluate_hr_zones_full(ACTS, WELL, cfg_lock, hr_curve_points=LT2_CURVE, reference_date=TODAY)
    assert res_lock["pending_proposal"]["has_proposal"] is False


# ---------------------------------------------------------------- Max HR proposals

def _confirmed_at_candidates(extra_curve, anchors=None, conf_max=198):
    base = EngineConfig(max_hr_default=190, resting_hr_default=48, hr_test_anchors=normalize_hr_test_anchors(anchors or []))
    pre = evaluate_hr_zones_full(ACTS, WELL, base, hr_curve_points=LT2_CURVE + extra_curve, reference_date=TODAY)
    cfg = EngineConfig(
        max_hr_default=190, resting_hr_default=48,
        confirmed_lt1_bpm=pre["candidate_lt1_bpm"], confirmed_lt2_bpm=pre["candidate_lt2_bpm"],
        confirmed_max_hr_bpm=conf_max, lt1_source="CONFIRMED", lthr_source="CONFIRMED",
        hr_test_anchors=normalize_hr_test_anchors(anchors or []),
    )
    return evaluate_hr_zones_full(ACTS, WELL, cfg, hr_curve_points=LT2_CURVE + extra_curve, reference_date=TODAY)


def test_sustained_max_hr_increase_from_hr_curve_triggers_proposal():
    res = _confirmed_at_candidates([{"window_days": 90, "duration_sec": 20, "bpm": 204.0, "fetched_date": TODAY.isoformat()}])
    assert res["max_hr_used"] == 198
    prop = res["pending_proposal"]
    assert prop["has_proposal"] is True
    assert prop["proposed_max_hr_bpm"] == 204
    assert prop["max_hr_delta_bpm"] == 6
    assert any("Max HR" in r for r in prop["reasons"])


def test_sub_2bpm_max_hr_rise_does_not_propose():
    res = _confirmed_at_candidates([{"window_days": 90, "duration_sec": 20, "bpm": 199.0, "fetched_date": TODAY.isoformat()}])
    assert res["pending_proposal"]["has_proposal"] is False


def test_test_anchor_max_hr_feeds_sustained_max_and_proposal():
    anchors = [{"id": "t1", "test_date": (TODAY - timedelta(days=3)).isoformat(), "test_type": "LAB_LACTATE",
                "lt2_bpm": 180, "max_hr_bpm": 203}]
    cfg = EngineConfig(max_hr_default=190, hr_test_anchors=normalize_hr_test_anchors(anchors))
    val, src = compute_sustained_max_hr(ACTS, {}, [], cfg)
    assert (val, src) == (203, "TEST_ANCHOR")
    res = _confirmed_at_candidates([], anchors=anchors)
    assert res["pending_proposal"]["has_proposal"] is True
    assert res["pending_proposal"]["proposed_max_hr_bpm"] == 203


# ---------------------------------------------------------------- API fixture

@pytest.fixture
def api_env(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db = os.path.join(tmpdir, "zones_parity.db")
        orig_db, orig_main_db = DB.DB_PATH, M.DB_PATH
        orig_cfg_dump = M.cfg.export_persisted()
        DB.DB_PATH = test_db
        M.DB_PATH = test_db
        try:
            DB.init_db(test_db)
            for fn_name in (
                "load_activities", "load_wellness", "load_races", "load_prescriptions", "load_pace_curve_points",
                "load_hr_curve_points", "save_hr_curve_points", "load_activity_streams", "save_settings",
                "save_activities", "save_wellness", "save_races", "has_only_seed_data",
            ):
                if hasattr(M, fn_name):
                    orig_fn = getattr(DB, fn_name)
                    monkeypatch.setattr(M, fn_name, lambda *a, _f=orig_fn, **kw: _f(*a, **{**kw, "db_path": test_db}))
            monkeypatch.setattr(M, "load_race_course", lambda rid: DB.load_race_course(rid, db_path=test_db))
            monkeypatch.setattr(M, "get_backup_status", lambda *a, **kw: {"status": "ok"})
            monkeypatch.setattr(M, "add_system_log", lambda *a, **kw: None)
            M.cfg.reset_to_defaults()
            M.cfg.apply_persisted({
                "hr_zone_model": "EMPIRICAL_LT1_LT2", "max_hr_default": 198, "resting_hr_default": 48,
                "intervals_athlete_id": "i1", "intervals_api_key": "fake_key",
            })
            today = date.today()
            DB.save_wellness([WellnessDay(day=today - timedelta(days=i), rhr=48.0, hrv_rmssd=65.0, sleep_hours=7.5) for i in range(10)], db_path=test_db)
            M._invalidate_state_cache()
            yield test_db
        finally:
            DB.DB_PATH = orig_db
            M.DB_PATH = orig_main_db
            M.cfg.reset_to_defaults()
            M.cfg.apply_persisted(orig_cfg_dump)
            M._invalidate_state_cache()


def _confirm(lt1=146, lt2=170, conf_max=198):
    with M.CFG_LOCK:
        M.cfg.confirmed_lt1_bpm = lt1
        M.cfg.confirmed_lt2_bpm = lt2
        M.cfg.confirmed_max_hr_bpm = conf_max
        M.cfg.lt1_source = "CONFIRMED"
        M.cfg.lthr_source = "CONFIRMED"
    M._invalidate_state_cache()


def _cal_req(**kw):
    base = {"max_hr_default": M.cfg.max_hr_default}
    base.update(kw)
    return M.CalibrationRequest(**base)


# ---------------------------------------------------------------- Max HR calibration & sync precedence

def test_lab_calibration_lowering_max_hr_updates_confirmed_and_active_zones(api_env):
    _confirm(conf_max=205)
    with M.CFG_LOCK:
        M.cfg.max_hr_default = 205
    M._invalidate_state_cache()
    res = M.update_calibration(_cal_req(max_hr_default=192))
    assert res["calibration"]["confirmed_max_hr_bpm"] == 192
    assert M.cfg.confirmed_max_hr_bpm == 192
    _, _, _, zones, _, _ = M._get_engine_state(M.snapshot_config(M.cfg))
    assert zones["max_hr_used"] == 192
    assert DB.load_settings(api_env)["confirmed_max_hr_bpm"] == 192


def test_lab_calibration_unchanged_max_or_no_confirmed_zones_leaves_confirmed_max(api_env):
    _confirm(conf_max=205)
    M.update_calibration(_cal_req())  # max_hr_default unchanged (198)
    assert M.cfg.confirmed_max_hr_bpm == 205
    M.reset_zones_to_auto(M.ZoneResetRequest())
    M.update_calibration(_cal_req(max_hr_default=185))
    assert M.cfg.confirmed_max_hr_bpm == 0


class _ProfileSyncClient:
    def __init__(self, aid, key):
        pass

    def fetch_multi_year(self, oldest, newest):
        return [], []

    def fetch_run_pace_curves(self):
        return []

    def fetch_run_hr_curves(self):
        return []

    def fetch_activity_streams(self, aid):
        return None

    def fetch_race_events(self, oldest, newest):
        return []

    def fetch_athlete_hr_profile(self):
        return {"lthr": 162, "max_hr": 207, "resting_hr": 47, "weight_kg": 70.0}


def test_manual_profile_sync_preserves_confirmed_max_hr(api_env, monkeypatch):
    monkeypatch.setattr(M, "IntervalsClient", _ProfileSyncClient)
    _confirm(conf_max=198)
    res = M.sync_from_intervals(M.IntervalsSyncRequest(lookback_days=30))
    assert M.cfg.max_hr_default == 198
    assert res["synced_max_hr"] == 198
    assert M.cfg.resting_hr_default == 47  # other profile fields still sync


def test_manual_profile_sync_seeds_max_hr_during_onboarding(api_env, monkeypatch):
    monkeypatch.setattr(M, "IntervalsClient", _ProfileSyncClient)
    assert M.cfg.confirmed_max_hr_bpm == 0
    M.sync_from_intervals(M.IntervalsSyncRequest(lookback_days=30))
    assert M.cfg.max_hr_default == 207


# ---------------------------------------------------------------- Reset to AUTO

def test_reset_to_auto_endpoint_clears_confirmed_and_overrides(api_env):
    _confirm(conf_max=201)
    with M.CFG_LOCK:
        M.cfg.lt1_override_bpm = 150
        M.cfg.lt1_source = "MANUAL"
        M.cfg.lthr_override_bpm = 175
        M.cfg.lthr_source = "MANUAL"
    res = M.reset_zones_to_auto(M.ZoneResetRequest())
    assert res["status"] == "RESET"
    for k in ("confirmed_lt1_bpm", "confirmed_lt2_bpm", "confirmed_max_hr_bpm", "lt1_override_bpm", "lthr_override_bpm"):
        assert getattr(M.cfg, k) == 0, k
    assert M.cfg.lt1_source == "AUTO" and M.cfg.lthr_source == "AUTO"
    assert res["zones"]["lt2_source"] not in ("MANUAL", "CONFIRMED")
    persisted = DB.load_settings(api_env)
    assert persisted["confirmed_lt2_bpm"] == 0 and persisted["lthr_override_bpm"] == 0


def test_reset_to_auto_endpoint_selective_and_calibration_option(api_env):
    _confirm(conf_max=201)
    M.reset_zones_to_auto(M.ZoneResetRequest(lt1=False, lt2=False, max_hr=True))
    assert M.cfg.confirmed_max_hr_bpm == 0
    assert M.cfg.confirmed_lt2_bpm == 170 and M.cfg.confirmed_lt1_bpm == 146

    _confirm(conf_max=201)
    res = M.update_calibration(_cal_req(lthr_override_bpm=176, lt1_override_bpm=150, reset_zones_to_auto=True))
    assert res["calibration"]["lthr_source"] == "AUTO"
    assert M.cfg.lthr_override_bpm == 0 and M.cfg.lt1_override_bpm == 0
    assert M.cfg.confirmed_lt1_bpm == 0 and M.cfg.confirmed_lt2_bpm == 0 and M.cfg.confirmed_max_hr_bpm == 0


# ---------------------------------------------------------------- 400 / 409 validation parity

@pytest.mark.parametrize("lt1,lt2", [(170, 165), (160, 166)])
def test_calibration_rejects_inverted_or_narrow_overrides(api_env, lt1, lt2):
    with pytest.raises(HTTPException) as exc:
        M.update_calibration(_cal_req(lt1_override_bpm=lt1, lthr_override_bpm=lt2))
    assert exc.value.status_code == 400
    assert M.cfg.lthr_override_bpm == 0  # nothing mutated


def test_calibration_rejects_override_against_confirmed_counterpart(api_env):
    _confirm(lt1=160, lt2=180)
    with pytest.raises(HTTPException) as exc:
        M.update_calibration(_cal_req(lthr_override_bpm=164))
    assert exc.value.status_code == 400


def test_calibration_accepts_exact_7bpm_gap(api_env):
    res = M.update_calibration(_cal_req(lt1_override_bpm=160, lthr_override_bpm=167))
    assert res["calibration"]["lthr_override_bpm"] == 167


@pytest.mark.parametrize("lt1,lt2", [(170, 165), (160, 166)])
def test_apply_proposal_rejects_inverted_or_narrow(api_env, lt1, lt2):
    with pytest.raises(HTTPException) as exc:
        M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=lt1, lt2_bpm=lt2, max_hr_bpm=198))
    assert exc.value.status_code == 400


def test_apply_proposal_accepts_exact_7bpm_gap(api_env):
    res = M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=160, lt2_bpm=167, max_hr_bpm=198))
    assert res["status"] == "APPLIED"
    assert M.cfg.confirmed_lt2_bpm == 167


@pytest.mark.parametrize("lt1,lt2", [(170, 165), (160, 166)])
def test_hr_test_logging_rejects_inverted_or_narrow(api_env, lt1, lt2):
    with pytest.raises(HTTPException) as exc:
        M.log_hr_test_anchor(M.HrTestCreateRequest(test_date=date.today(), lt1_bpm=lt1, lt2_bpm=lt2))
    assert exc.value.status_code == 400
    res = M.log_hr_test_anchor(M.HrTestCreateRequest(test_date=date.today(), lt1_bpm=160, lt2_bpm=167))
    assert res["status"] == "LOGGED"


def test_apply_proposal_on_locked_threshold_returns_409_unless_clearing(api_env):
    with M.CFG_LOCK:
        M.cfg.lthr_override_bpm = 175
        M.cfg.lthr_source = "MANUAL"
    M._invalidate_state_cache()
    with pytest.raises(HTTPException) as exc:
        M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=180, max_hr_bpm=198))
    assert exc.value.status_code == 409
    assert M.cfg.confirmed_lt2_bpm == 0

    # Applying the locked value itself (no-op on the lock) is allowed
    ok = M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=175, max_hr_bpm=198))
    assert ok["status"] == "APPLIED"

    res = M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=180, max_hr_bpm=198, clear_overrides=True))
    assert res["status"] == "APPLIED"
    assert M.cfg.lthr_override_bpm == 0
    assert M.cfg.lthr_source == "CONFIRMED"
    assert res["zones"]["lt2_bpm"] == 180


def test_apply_proposal_on_locked_lt1_returns_409(api_env):
    with M.CFG_LOCK:
        M.cfg.lt1_override_bpm = 150
        M.cfg.lt1_source = "MANUAL"
    with pytest.raises(HTTPException) as exc:
        M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=155, lt2_bpm=178, max_hr_bpm=198))
    assert exc.value.status_code == 409


# ---------------------------------------------------------------- Atomic settings persistence

def test_settings_persistence_holds_config_lock_across_mutating_endpoints(api_env, monkeypatch):
    seen = []
    real_save = M.save_settings

    def _spy(dump, *a, **kw):
        seen.append(M.CFG_LOCK._is_owned())
        return real_save(dump, *a, **kw)

    monkeypatch.setattr(M, "save_settings", _spy)
    M.update_calibration(_cal_req())
    M.apply_thresholds(M.ThresholdsRequest(hrv_z_downgrade=-1.0, hrv_cv_alert=10.0, rhr_z_alert=1.5, acwr_caution=1.3))
    M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=172, max_hr_bpm=198))
    M.dismiss_zone_proposal(M.ZoneProposalDismissRequest(lt1_bpm=150, lt2_bpm=179))
    res = M.log_hr_test_anchor(M.HrTestCreateRequest(test_date=date.today(), lt1_bpm=150, lt2_bpm=172))
    M.delete_hr_test_anchor(res["test"]["id"])
    M.schedule_calibration_test(M.CalibrationTestScheduleRequest(test_type="LTHR_30M", scheduled_date=date.today() + timedelta(days=2)))
    M.cancel_or_dismiss_calibration_test()
    M.clear_rtr_gate()
    M.clear_quality_tss_modifier()
    M.reset_zones_to_auto(M.ZoneResetRequest())
    monkeypatch.setattr(M, "IntervalsClient", _ProfileSyncClient)
    M.sync_from_intervals(M.IntervalsSyncRequest(lookback_days=30, api_key="new_key"))
    assert len(seen) >= 12
    assert all(seen), seen


def test_save_settings_runs_inside_begin_immediate(tmp_path, monkeypatch):
    db = str(tmp_path / "s.db")
    DB.init_db(db)
    stmts = []
    real_conn = DB.get_conn

    def _traced(path=DB.DB_PATH):
        c = real_conn(path)
        c.set_trace_callback(stmts.append)
        return c

    monkeypatch.setattr(DB, "get_conn", _traced)
    DB.save_settings({"a": 1, "b": 2}, db_path=db)
    assert any(s.strip().upper() == "BEGIN IMMEDIATE" for s in stmts), stmts
    assert DB.load_settings(db_path=db)["b"] == 2

    # A failure mid-write rolls back the whole batch
    with pytest.raises(TypeError):
        DB.save_settings({"a": 5, "bad": object()}, db_path=db)
    assert DB.load_settings(db_path=db)["a"] == 1
