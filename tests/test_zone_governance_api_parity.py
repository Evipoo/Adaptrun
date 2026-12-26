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
        orig_db = DB.DB_PATH
        orig_cfg_dump = M.cfg.export_persisted()
        DB.DB_PATH = test_db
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
    _, _, _, zones, _ = M._get_engine_state(M.snapshot_config(M.cfg))
    assert zones["max_hr_used"] == 192
    assert DB.load_settings(api_env)["confirmed_max_hr_bpm"] == 192


def test_lab_calibration_unchanged_max_or_no_confirmed_zones_leaves_confirmed_max(api_env):
    _confirm(conf_max=205)
    M.update_calibration(_cal_req())  # max_hr_default unchanged (198)
    assert M.cfg.confirmed_max_hr_bpm == 205
    M.update_calibration(M.CalibrationRequest(reset_zones_to_auto=True))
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

def test_reset_to_auto_via_calibration_clears_confirmed_and_overrides(api_env):
    _confirm(conf_max=201)
    with M.CFG_LOCK:
        M.cfg.lt1_override_bpm = 150
        M.cfg.lt1_source = "MANUAL"
        M.cfg.lthr_override_bpm = 175
        M.cfg.lthr_source = "MANUAL"
    res = M.update_calibration(_cal_req(lthr_override_bpm=176, lt1_override_bpm=150, reset_zones_to_auto=True))
    assert res["calibration"]["lthr_source"] == "AUTO"
    for k in ("confirmed_lt1_bpm", "confirmed_lt2_bpm", "confirmed_max_hr_bpm", "lt1_override_bpm", "lthr_override_bpm"):
        assert getattr(M.cfg, k) == 0, k
    assert M.cfg.lt1_source == "AUTO" and M.cfg.lthr_source == "AUTO"
    persisted = DB.load_settings(api_env)
    assert persisted["confirmed_lt2_bpm"] == 0 and persisted["lthr_override_bpm"] == 0
    assert not hasattr(M, "reset_zones_to_auto")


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
    M.apply_thresholds(M.ThresholdsRequest(risk_tolerance="LOW"))
    M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=172, max_hr_bpm=198))
    M.dismiss_zone_proposal(M.ZoneProposalDismissRequest(lt1_bpm=150, lt2_bpm=179))
    res = M.log_hr_test_anchor(M.HrTestCreateRequest(test_date=date.today(), lt1_bpm=150, lt2_bpm=172))
    M.delete_hr_test_anchor(res["test"]["id"])
    M.schedule_calibration_test(M.CalibrationTestScheduleRequest(test_type="LTHR_30M", scheduled_date=date.today() + timedelta(days=2)))
    M.cancel_or_dismiss_calibration_test()
    M.clear_rtr_gate()
    M.clear_quality_tss_modifier()
    M.update_calibration(M.CalibrationRequest(reset_zones_to_auto=True))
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


# ---------------------------------------------------------------- Review fixes: rejected Max HR & effective-gap parity

def _confirmed_with_max(extra_curve, conf_max=192, rejected=0, lt2_offset=0):
    base = EngineConfig(max_hr_default=conf_max, resting_hr_default=48)
    pre = evaluate_hr_zones_full(ACTS, WELL, base, hr_curve_points=LT2_CURVE + extra_curve, reference_date=TODAY)
    lt2 = pre["candidate_lt2_bpm"] - lt2_offset
    cfg = EngineConfig(
        max_hr_default=conf_max, resting_hr_default=48,
        confirmed_lt1_bpm=min(pre["candidate_lt1_bpm"], lt2 - 7), confirmed_lt2_bpm=lt2,
        confirmed_max_hr_bpm=conf_max, rejected_max_hr_bpm=rejected,
        lt1_source="CONFIRMED", lthr_source="CONFIRMED",
    )
    return evaluate_hr_zones_full(ACTS, WELL, cfg, hr_curve_points=LT2_CURVE + extra_curve, reference_date=TODAY)


def _peak(bpm):
    return [{"window_days": 90, "duration_sec": 20, "bpm": float(bpm), "fetched_date": TODAY.isoformat()}]


def test_rejected_sustained_max_hr_does_not_repropose_but_new_higher_peak_does():
    res = _confirmed_with_max(_peak(204), conf_max=192, rejected=204)
    assert res["max_hr_used"] == 192
    assert res["pending_proposal"]["has_proposal"] is False

    res_new = _confirmed_with_max(_peak(207), conf_max=192, rejected=204)
    prop = res_new["pending_proposal"]
    assert prop["has_proposal"] is True
    assert prop["proposed_max_hr_bpm"] == 207


@pytest.mark.parametrize("peak,rejected", [(204, 204), (193, 0)])
def test_lt2_only_proposal_does_not_bundle_non_qualifying_max_hr(peak, rejected):
    res = _confirmed_with_max(_peak(peak), conf_max=192, rejected=rejected, lt2_offset=6)
    prop = res["pending_proposal"]
    assert prop["has_proposal"] is True
    assert prop["proposed_lt2_bpm"] != prop["current_lt2_bpm"]
    assert prop["proposed_max_hr_bpm"] == 192
    assert prop["max_hr_delta_bpm"] == 0
    assert not any("Max HR" in r for r in prop["reasons"])


def _save_peak(db_path, bpm):
    DB.save_hr_curve_points(
        [{"window_days": 90, "duration_sec": 20, "bpm": float(bpm), "fetched_date": date.today().isoformat()}],
        db_path=db_path,
    )
    M._invalidate_state_cache()


def _zones():
    return M._get_engine_state(M.snapshot_config(M.cfg))[3]


def test_lab_calibration_lowering_max_hr_rejects_current_sustained_peak(api_env):
    _save_peak(api_env, 205)
    _confirm(conf_max=205)
    with M.CFG_LOCK:
        M.cfg.max_hr_default = 205
    M._invalidate_state_cache()
    assert _zones()["sustained_max_hr_bpm"] == 205

    M.update_calibration(_cal_req(max_hr_default=192))
    zones = _zones()
    assert zones["max_hr_used"] == 192
    prop = zones["pending_proposal"]
    assert not prop.get("has_proposal") or prop["proposed_max_hr_bpm"] == 192
    assert M.cfg.rejected_max_hr_bpm == 205
    assert DB.load_settings(api_env)["rejected_max_hr_bpm"] == 205

    # LT-only apply leaves the lowered Max HR untouched
    M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=175))
    assert M.cfg.confirmed_max_hr_bpm == 192
    assert _zones()["max_hr_used"] == 192

    # A genuinely new, higher sustained peak proposes again
    _save_peak(api_env, 209)
    prop_new = _zones()["pending_proposal"]
    assert prop_new["has_proposal"] is True
    assert prop_new["proposed_max_hr_bpm"] == 209

    # Reset-to-AUTO forgets the rejection
    M.update_calibration(M.CalibrationRequest(reset_zones_to_auto=True))
    assert M.cfg.rejected_max_hr_bpm == 0


def test_apply_without_max_change_keeps_confirmed_max_hr(api_env):
    _save_peak(api_env, 205)
    _confirm(conf_max=192)
    with M.CFG_LOCK:
        M.cfg.max_hr_default = 192
        M.cfg.rejected_max_hr_bpm = 205
    M._invalidate_state_cache()
    M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=175))
    assert M.cfg.confirmed_max_hr_bpm == 192
    # An explicit Max HR in the request is still honoured
    M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=175, max_hr_bpm=196))
    assert M.cfg.confirmed_max_hr_bpm == 196


def test_calibration_single_override_validated_against_active_auto_threshold(api_env):
    zones = _zones()
    auto_lt1, auto_lt2 = zones["lt1_bpm"], zones["lt2_bpm"]
    assert M.cfg.confirmed_lt1_bpm == 0 and M.cfg.confirmed_lt2_bpm == 0
    with pytest.raises(HTTPException) as exc:
        M.update_calibration(_cal_req(lthr_override_bpm=max(110, auto_lt1 + M.MIN_LT1_LT2_GAP_BPM - 1)))
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        M.update_calibration(_cal_req(lt1_override_bpm=auto_lt2 - M.MIN_LT1_LT2_GAP_BPM + 1))
    assert exc.value.status_code == 400
    assert M.cfg.lthr_override_bpm == 0 and M.cfg.lt1_override_bpm == 0
    res = M.update_calibration(_cal_req(lthr_override_bpm=auto_lt1 + M.MIN_LT1_LT2_GAP_BPM))
    assert res["calibration"]["lthr_override_bpm"] == auto_lt1 + M.MIN_LT1_LT2_GAP_BPM


def test_hr_test_logging_single_threshold_validated_against_active_opposite(api_env):
    zones = _zones()
    act_lt1, act_lt2 = zones["lt1_bpm"], zones["lt2_bpm"]
    with pytest.raises(HTTPException) as exc:
        M.log_hr_test_anchor(M.HrTestCreateRequest(test_date=date.today(), lt2_bpm=max(110, act_lt1 + 3)))
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        M.log_hr_test_anchor(M.HrTestCreateRequest(test_date=date.today(), lt1_bpm=act_lt2 - 3))
    assert exc.value.status_code == 400
    assert not M.cfg.hr_test_anchors
    res = M.log_hr_test_anchor(M.HrTestCreateRequest(test_date=date.today(), lt2_bpm=act_lt1 + M.MIN_LT1_LT2_GAP_BPM))
    assert res["status"] == "LOGGED"


def test_gap_constant_is_shared():
    from backend import config, hr_zones
    assert M.MIN_LT1_LT2_GAP_BPM is config.MIN_LT1_LT2_GAP_BPM
    assert hr_zones.MIN_LT1_LT2_GAP_BPM == 7


def test_f4_downward_max_hr_proposal_persists_without_config_default_reproposal(api_env):
    """T3-14: Confirming a lower Max HR persists below max_hr_default and does not immediately re-propose CONFIG_DEFAULT."""
    with M.CFG_LOCK:
        M.cfg.max_hr_default = 198
        M.cfg.confirmed_max_hr_bpm = 0
        M.cfg.confirmed_lt1_bpm = 0
        M.cfg.confirmed_lt2_bpm = 0
    M._invalidate_state_cache()
    M.apply_zone_proposal(M.ZoneProposalApplyRequest(lt1_bpm=150, lt2_bpm=175, max_hr_bpm=184))
    assert M.cfg.confirmed_max_hr_bpm == 184
    zones = _zones()
    assert zones["max_hr_used"] == 184
    prop = zones["pending_proposal"]
    if prop.get("has_proposal"):
        assert prop.get("proposed_max_hr_bpm", 184) != 198


def test_f4_schedule_calibration_test_blocks_14d_before_ab_race(api_env):
    """P2: POST /api/zones/calibration-test/schedule rejects dates within 14d before an A/B race."""
    from backend.database import save_races
    from backend.models import RaceGoal
    race_d = date.today() + timedelta(days=10)
    save_races([RaceGoal(race_id="ab_block", name="Target HM", race_date=race_d, distance_km=21.1, priority="A")])
    with pytest.raises(HTTPException) as exc:
        M.schedule_calibration_test(
            M.CalibrationTestScheduleRequest(test_type="LTHR_30M", scheduled_date=date.today() + timedelta(days=2))
        )
    assert exc.value.status_code == 400
    # C race within 14d is allowed
    save_races([
        RaceGoal(race_id="ab_block", name="Target HM", race_date=race_d, distance_km=21.1, priority="A"),
        RaceGoal(race_id="c_ok", name="Fun Run", race_date=date.today() + timedelta(days=12), distance_km=5.0, priority="C"),
    ])
    res = M.schedule_calibration_test(
        M.CalibrationTestScheduleRequest(test_type="LTHR_30M", scheduled_date=date.today() + timedelta(days=20))
    )
    assert res["status"] == "SCHEDULED"
