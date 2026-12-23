"""Sustained strain: detection, and lower volume while it lasts (ADR-0008, ADR-0012)."""
import os
import re
from datetime import date, timedelta


from backend.config import EngineConfig
from backend.physiology import compute_adaptive_deload_status, compute_strain_days

MON = date(2026, 3, 2)
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def test_intensity_share_alone_is_not_strain():
    """An ordinary polarised week sits above the intensity-share threshold; that is not a reason to cut volume."""
    cfg = EngineConfig()
    rows = [{"date": (MON + timedelta(days=i)).isoformat(), "high_intensity_share_7d": 0.45, "state_tag": "NORMAL"} for i in range(30)]
    assert compute_adaptive_deload_status(rows, cfg)["recommended"] is False
    assert compute_strain_days(rows, cfg) == []


