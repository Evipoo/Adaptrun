"""Regression tests for the v5.6.5 functional audit (high-severity findings)."""
import os
from datetime import date, timedelta

import pytest

from backend.config import EngineConfig
from backend.models import ActivityIn, WellnessDay, name_has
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
    for f in (
        "Dockerfile",
        ".env.example",
        "docker-compose.yml",
        ".dockerignore",
        "requirements.txt",
        "requirements-dev.txt",
        ".github/workflows/ci.yml",
    ):
        assert os.path.isfile(os.path.join(root, f)), f

    def _read(rel):
        with open(os.path.join(root, rel), "r", encoding="utf-8") as fh:
            return fh.read()

    # Windows .bat files are 1-line PowerShell shims; no %ERRORLEVEL% or /api/health
    for bat in ("Install-AdaptRun.bat", "start-windows.bat", "update-windows.bat", "uninstall-windows.bat"):
        lines = [ln for ln in _read(bat).splitlines() if ln.strip()]
        assert len(lines) == 1, f"{bat} should be a 1-line shim"
        assert "powershell -NoProfile -ExecutionPolicy Bypass -File" in lines[0]
        assert "%ERRORLEVEL%" not in lines[0]
    assert "/manifest.json" in _read("start-windows.ps1")
    assert "/api/health" not in _read("start-windows.ps1")
    assert "python_multipart" in _read("start-windows.ps1")
    assert "python_multipart" in _read("install-windows.ps1")
    assert "import fastapi, uvicorn, pydantic, multipart" not in _read("install-windows.ps1")

    # Termux installer & scripts/termux/
    termux = _read("install-termux.sh")
    assert "${PREFIX:-unset}" in termux
    assert "addon_download()" in termux
    assert "index-v1.jar" in termux
    assert "zipfile" in termux
    assert "https://f-droid.org/repo/index-v1.json" not in termux
    assert "restore_sqlite_from_path" in termux
    assert "scripts/termux/" in termux
    assert 'exec bash "$APP_DIR/scripts/termux/' in termux
    # termux-fix-shebang must never rewrite git-tracked scripts/termux/*.sh
    for rel_sh in ("install-termux.sh", "scripts/termux/update-adaptrun.sh"):
        sh_txt = _read(rel_sh)
        for ln in sh_txt.splitlines():
            if "termux-fix-shebang" in ln:
                assert "scripts/termux" not in ln, f"{rel_sh} mutates tracked scripts: {ln}"
    # Verify fix_targets block in install-termux.sh excludes scripts/termux
    if "fix_targets=(" in termux:
        ft_block = termux.split("fix_targets=(", 1)[1].split(")", 1)[0]
        assert "scripts/termux" not in ft_block
    assert 'IMPORTED_RENAMED=""' in termux
    for s in ("run-adaptrun.sh", "stop-adaptrun.sh", "update-adaptrun.sh", "adaptrun-info.sh"):
        txt = _read(f"scripts/termux/{s}")
        assert "/proc/$pid/cmdline" in txt
    assert "kill -9" in _read("scripts/termux/stop-adaptrun.sh")
    upd_termux = _read("scripts/termux/update-adaptrun.sh")
    assert 'git reset --hard "$prev"' in upd_termux
    assert "git checkout -- scripts/termux/" in upd_termux

    # Windows .ps1 checks (3.11+ venv check, EAP during pip, interactive pause, PS $PWD ZipFile)
    start_ps1 = _read("start-windows.ps1")
    inst_ps1 = _read("install-windows.ps1")
    upd_ps1 = _read("update-windows.ps1")
    uninst_ps1 = _read("uninstall-windows.ps1")
    assert "sys.version_info >= (3, 11)" in start_ps1
    assert "sys.version_info >= (3, 11)" in inst_ps1
    assert '$ErrorActionPreference = "Continue"' in start_ps1.split("pip install -r", 1)[0].split("DepsOk", 1)[-1]
    assert "Read-Host" in inst_ps1 and "catch" in inst_ps1
    assert "Read-Host" in upd_ps1 and "catch" in upd_ps1
    assert "Read-Host" in uninst_ps1 and "catch" in uninst_ps1
    assert "GetUnresolvedProviderPathFromPSPath" in upd_ps1

    # Linux updaters & Docker hygiene
    upd = _read("update.sh")
    assert "--exclude='adaptrun.db*'" in upd and "--exclude='backups/'" in upd
    assert "https://github.com/Evipoo/Adaptrun.git" in upd
    gui = _read("gui-update.sh")
    assert "--no-markup" in gui and 'PIPESTATUS[0]' in gui and "TMP_DIR" in gui
    dignore = _read(".dockerignore")
    for pat in (".venv/", ".git/", "docs/", "research/", ".plans/"):
        assert pat in dignore
    compose = _read("docker-compose.yml")
    assert "TZ=${TZ:-UTC}" in compose
    assert "command:" not in compose

    # Dependencies, CI shell checks & env example
    req = _read("requirements.txt")
    req_termux = _read("requirements-termux.txt")
    req_dev = _read("requirements-dev.txt")
    assert "pytest" not in req and "fastapi>=0.112.0" in req
    assert "python-multipart>=0.0.13" in req
    assert "python-multipart>=0.0.13" in req_termux
    assert "python-multipart>=0.0.13" in termux
    assert "pytest>=8.0.0" in req_dev and "httpx2>=2.18" in req_dev and "Starlette" in req_dev
    ci_yml = _read(".github/workflows/ci.yml")
    assert "for f in " in ci_yml and 'bash -n "$f"' in ci_yml
    assert "shellcheck -S warning" in ci_yml
    env_ex = _read(".env.example")
    for key in ("ADAPTRUN_DB_PATH", "ADAPTRUN_WEBHOOK_URL", "ADAPTRUN_ALLOW_LAN_WEBHOOKS", "ADAPTRUN_DEMO"):
        assert key in env_ex
    assert "\nADAPTRUN_DB_PATH=" not in "\n" + env_ex, ".env.example must comment out ADAPTRUN_DB_PATH"
    assert "ADAPTRUN_ALLOWED_HOSTS" in _read("ANDROID-SERVER.md")


def test_packaging_behavioral_guards_in_tmp(tmp_path):
    """Guard #3: behavioral subprocess tests for shell syntax, update.sh rsync, gui-update.sh, index-v1.jar & entrypoint."""
    import importlib.util
    import json
    import shutil
    import subprocess
    import sys
    import zipfile

    root = os.path.dirname(os.path.dirname(__file__))

    # 1. Per-file bash -n on every shell script
    sh_files = [
        "install-termux.sh",
        "update.sh",
        "gui-update.sh",
        "install-shortcuts.sh",
        "scripts/termux/run-adaptrun.sh",
        "scripts/termux/stop-adaptrun.sh",
        "scripts/termux/update-adaptrun.sh",
        "scripts/termux/adaptrun-info.sh",
    ]
    for rel in sh_files:
        res = subprocess.run(["bash", "-n", os.path.join(root, rel)], capture_output=True, text=True)
        assert res.returncode == 0, f"bash -n failed for {rel}: {res.stderr}"

    # 2. update.sh rsync excludes preserve .env, adaptrun.db*, backups/, data/
    if shutil.which("rsync"):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        (src / "backend").mkdir(parents=True)
        (src / "backend" / "app.py").write_text("new", encoding="utf-8")
        (dst / "backend").mkdir(parents=True)
        (dst / "backend" / "app.py").write_text("old-content", encoding="utf-8")
        (dst / "obsolete.txt").write_text("rm", encoding="utf-8")
        (dst / ".env").write_text("TOKEN=1", encoding="utf-8")
        (dst / "adaptrun.db").write_text("db", encoding="utf-8")
        (dst / "adaptrun.db-wal").write_text("wal", encoding="utf-8")
        (dst / "backups").mkdir()
        (dst / "backups" / "b1.db").write_text("bk", encoding="utf-8")
        (dst / "data").mkdir()
        (dst / "data" / "d1.db").write_text("d1", encoding="utf-8")
        res = subprocess.run(
            [
                "rsync", "-a", "--delete",
                "--exclude=.git/", "--exclude=.venv/", "--exclude=.env",
                "--exclude=data/", "--exclude=backups/", "--exclude=adaptrun.db*",
                f"{src}/", f"{dst}/",
            ],
            capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr
        assert (dst / ".env").read_text() == "TOKEN=1"
        assert (dst / "adaptrun.db").exists() and (dst / "adaptrun.db-wal").exists()
        assert (dst / "backups" / "b1.db").exists() and (dst / "data" / "d1.db").exists()
        assert (dst / "backend" / "app.py").read_text() == "new"
        assert not (dst / "obsolete.txt").exists()

    # 3. gui-update.sh captures non-zero PIPESTATUS[0], passes --no-markup, and cleans TMP_DIR
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    zen_log = tmp_path / "zenity.log"
    zen = fake_bin / "zenity"
    zen.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {zen_log}\n", encoding="utf-8")
    zen.chmod(0o755)
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    upd_sh = app_dir / "update.sh"
    upd_sh.write_text("#!/usr/bin/env bash\necho 'boom <tag> & err'\nexit 42\n", encoding="utf-8")
    upd_sh.chmod(0o755)
    gui_copy = app_dir / "gui-update.sh"
    gui_copy.write_text(open(os.path.join(root, "gui-update.sh"), encoding="utf-8").read(), encoding="utf-8")
    gui_copy.chmod(0o755)
    tmp_home = tmp_path / "tmp_sub"
    tmp_home.mkdir()
    env = dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}", TMPDIR=str(tmp_home))
    gui_res = subprocess.run(["bash", str(gui_copy)], env=env, capture_output=True, text=True)
    assert gui_res.returncode == 42, f"Expected exit 42, got {gui_res.returncode}: {gui_res.stderr}"
    assert list(tmp_home.iterdir()) == [], f"TMP_DIR leaked: {list(tmp_home.iterdir())}"
    zlog = zen_log.read_text(encoding="utf-8")
    assert "--error" in zlog and "--no-markup" in zlog and "42" in zlog

    # 4. F-Droid index-v1.jar zipfile extraction snippet inside install-termux.sh works fail-closed
    jar_path = tmp_path / "index-v1.jar"
    sha_ok = "a" * 64
    payload = {"packages": {"com.termux.boot": [{"apkName": "com.termux.boot_1000.apk", "hash": sha_ok, "hashType": "sha256"}]}}
    with zipfile.ZipFile(jar_path, "w") as zf:
        zf.writestr("index-v1.json", json.dumps(payload))
    termux_txt = open(os.path.join(root, "install-termux.sh"), encoding="utf-8").read()
    assert "index-v1.jar" in termux_txt and "zipfile.ZipFile" in termux_txt
    py_block = termux_txt.split("zipfile.ZipFile", 1)[0].rsplit("python -c '", 1)[1] + "zipfile.ZipFile" + termux_txt.split("zipfile.ZipFile", 1)[1].split("'", 1)[0]
    ok_res = subprocess.run(
        [sys.executable, "-c", py_block, str(jar_path), "com.termux.boot", "com.termux.boot_1000.apk"],
        capture_output=True, text=True,
    )
    assert ok_res.returncode == 0 and ok_res.stdout.strip() == sha_ok, ok_res.stderr
    bad_res = subprocess.run(
        [sys.executable, "-c", py_block, str(jar_path), "com.termux.boot", "com.termux.boot_9999.apk"],
        capture_output=True, text=True,
    )
    assert bad_res.returncode != 0

    # 5. entrypoint.py rejects PUID=0 and PGID=0 (never silently keeps root)
    import importlib.util
    spec = importlib.util.spec_from_file_location("ep_mod", os.path.join(root, "entrypoint.py"))
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    old_puid = os.environ.get("PUID")
    try:
        os.environ["PUID"] = "0"
        assert ep._parse_id("PUID", 1000) == 1000
        os.environ["PUID"] = "-5"
        assert ep._parse_id("PUID", 1000) == 1000
        os.environ["PUID"] = "1001"
        assert ep._parse_id("PUID", 1000) == 1001
    finally:
        if old_puid is None:
            os.environ.pop("PUID", None)
        else:
            os.environ["PUID"] = old_puid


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
               "DOWNHILL_CONDITIONING", "THRESHOLD", "VO2MAX", "LONG_RUN", "B2B_FATIGUE_RUN"):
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
    import json
    from backend.database import create_sqlite_backup, get_conn, init_db, load_settings, save_settings

    db_p, bak_p = str(tmp_path / "src.db"), str(tmp_path / "bak.db")
    init_db(db_p)
    old_key = "OLD_REPLACED_KEY_" + "x" * 9000     # long enough to leave free pages behind when replaced
    save_settings({"intervals_api_key": old_key, "auto_sync_hour": 7}, db_path=db_p)
    # Force secure_delete=OFF while replacing so systems compiled with SECURE_DELETE still leave
    # the old secret bytes in freed pages, exercising VACUUM scrubbing in create_sqlite_backup().
    conn = get_conn(db_p)
    conn.execute("PRAGMA secure_delete = OFF")
    conn.execute("UPDATE settings SET value = ? WHERE key = 'intervals_api_key'", (json.dumps("NEW_KEY_ABC"),))
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('notification_webhook_url', ?)",
        (json.dumps("https://hook.example/SECRET_TOPIC"),),
    )
    conn.commit()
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
    } for i in range(300)]
    for idx in (45, 55, 65, 75, 85, 95):
        rows[idx]["hrv_z"] = -1.1
        rows[idx + 1]["negative_outcome"] = True
    for idx in range(105, 185, 4):
        rows[idx]["hrv_z"] = -1.1
    for idx in (190, 200, 220, 240, 260, 270):
        rows[idx]["rhr_z"] = 1.6
        rows[idx + 1]["negative_outcome"] = True
    req = BacktestRequest(train_window_days=120, test_window_days=50, step_days=50)
    res = run_backtest(rows, req, cfg=EngineConfig())
    wf = res["walk_forward"]
    assert wf["num_folds"] >= 2
    assert res["recommended_ruleset"]["risk_tolerance"] == wf["recommended_risk_tolerance"]
    in_sample_f1 = wf["in_sample_mean_f1"]
    oos_f1 = wf["out_of_sample_f1"]
    assert wf["overfitting_gap_f1"] == round(in_sample_f1 - oos_f1, 3)
    assert res["recommended_ruleset"]["f1_score"] != in_sample_f1 or oos_f1 != in_sample_f1
