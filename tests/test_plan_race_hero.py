"""The Plan hero must show the A-race's own time, not the generic marathon row's."""

import json
import os
import subprocess

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STANDARD = [("5 km", 5.0), ("10 km", 10.0), ("21.1 km (Half)", 21.1), ("42.2 km (Marathon)", 42.2)]


def _hero_html(race_km, extra_rows=()):
    rows = [
        {"event": e, "distance_km": d, "is_target_race": False,
         "ceiling_100_time": f"C{d}", "realistic_85_time": f"R{d}"}
        for e, d in STANDARD
    ] + list(extra_rows)
    proj = {"race_name": "Test Race", "distance_km": race_km, "comparison_rows": rows}
    script = f"""
const hero = {{ innerHTML: "" }};
globalThis.document = {{ getElementById: id => id === "planRaceHero" ? hero : null, addEventListener() {{}} }};
globalThis.window = globalThis;
globalThis.localStorage = {{ getItem: () => null, setItem() {{}} }};
const {{ renderRaceDayProjection }} = await import("./frontend/js/plan.js");
renderRaceDayProjection({json.dumps(proj)});
console.log(hero.innerHTML);
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script],
                         cwd=BASE_DIR, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return res.stdout


def test_hero_uses_target_race_row_over_marathon():
    html = _hero_html(56.0, [{
        "event": "A-Race: Two Oceans Ultra Marathon (56 km, +900m)", "distance_km": 56.0,
        "is_target_race": True, "ceiling_100_time": "6:33:03", "realistic_85_time": "6:35:01",
    }])
    assert "6:33:03" in html and "6:35:01" in html
    assert "C42.2" not in html and "R42.2" not in html


def test_hero_uses_closest_distance_for_flat_standard_race():
    html = _hero_html(10.0)
    assert "C10.0" in html and "R10.0" in html
    assert "C42.2" not in html
