"""GoldenCheetah OpenData running-subset ETL and validator.

Supports both Kaggle flattened CSV layouts (either flat `data/goldencheetah/activities.csv`
or nested `data/goldencheetah/activities.csv/activities.csv`) and OSF `osf.io/6hfpz`
per-athlete ZIP/JSON archives.

Strictly filters to:
  - sport == "Run" (case-insensitive)
  - workout_time >= 900s (15 min)
  - total_distance >= 2.0 km
  - 4.0 < average_speed < 26.0 km/h
  - athletes with >= 30 valid runs spanning >= 90 days

Uses Python standard library only.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DEFAULT_DATA_DIR = Path("data") / "goldencheetah"
MIN_DURATION_SEC = 900.0
MIN_DISTANCE_KM = 2.0
MIN_SPEED_KMH = 4.0
MAX_SPEED_KMH = 26.0
MIN_RUNS_PER_ATHLETE = 30
MIN_SPAN_DAYS = 90


@dataclass(frozen=True)
class RunningActivity:
    athlete_id: str
    activity_date: date
    duration_sec: float
    distance_km: float
    avg_speed_kmh: float
    avg_hr_bpm: Optional[float]
    elevation_gain_m: Optional[float]
    coggan_tss: Optional[float]
    coggan_if: Optional[float]

    @property
    def efficiency_factor(self) -> Optional[float]:
        """Aerobic efficiency factor: (m/min) / avg_hr_bpm."""
        if self.avg_hr_bpm is None or self.avg_hr_bpm < 95.0 or self.avg_hr_bpm > 215.0:
            return None
        speed_m_min = (self.avg_speed_kmh * 1000.0) / 60.0
        ef = speed_m_min / self.avg_hr_bpm
        return ef if math.isfinite(ef) and 0.5 <= ef <= 4.0 else None

    @property
    def load_proxy_tss(self) -> float:
        """Daily rTSS-equivalent load proxy (uses coggan_tss when valid, else distance/HR proxy)."""
        if self.coggan_tss is not None and 5.0 <= self.coggan_tss <= 600.0:
            return self.coggan_tss
        # Pace-and-duration proxy scaled so ~10 km easy (~55 min) ≈ 65-70 rTSS
        dur_h = self.duration_sec / 3600.0
        base_if = min(1.15, max(0.55, self.avg_speed_kmh / 13.5))
        if self.avg_hr_bpm is not None and 100.0 <= self.avg_hr_bpm <= 210.0:
            hr_if = min(1.15, max(0.55, self.avg_hr_bpm / 172.0))
            eff_if = 0.55 * base_if + 0.45 * hr_if
        else:
            eff_if = base_if
        tss = 100.0 * dur_h * (eff_if ** 2)
        return min(500.0, max(5.0, tss))


@dataclass(frozen=True)
class DatasetStats:
    source_format: str
    source_path: str
    total_rows: int
    run_rows: int
    valid_run_rows: int
    athletes_with_runs: int
    qualifying_athletes: int
    qualifying_runs: int
    qualifying_hr_runs: int


def resolve_activities_csv(data_dir: Path) -> Optional[Path]:
    """Resolve either flat or nested Kaggle `activities.csv` path."""
    candidates = [
        data_dir / "activities.csv" / "activities.csv",
        data_dir / "activities.csv",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def resolve_osf_archives(data_dir: Path) -> List[Path]:
    """Find OSF per-athlete ZIP or JSON files under `data_dir`."""
    if not data_dir.exists():
        return []
    zips = sorted(p for p in data_dir.glob("*.zip") if p.is_file())
    jsons = sorted(p for p in data_dir.glob("*.json") if p.is_file())
    return zips + jsons


def _safe_float(raw: object) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _parse_date(raw: object) -> Optional[date]:
    if raw is None:
        return None
    s = str(raw).strip().strip('"')
    if not s:
        return None
    head = s.split(" ")[0].replace("-", "/")
    try:
        return datetime.strptime(head, "%Y/%m/%d").date()
    except ValueError:
        return None


def _validate_run_fields(
    athlete_id: str,
    d: Optional[date],
    wt: Optional[float],
    dist: Optional[float],
    spd: Optional[float],
    hr: Optional[float],
    elev: Optional[float],
    tss: Optional[float],
    if_val: Optional[float],
) -> Optional[RunningActivity]:
    if not athlete_id or d is None or wt is None or dist is None:
        return None
    if wt < MIN_DURATION_SEC or dist < MIN_DISTANCE_KM:
        return None
    eff_spd = spd if (spd is not None and spd > 0.0) else (dist / (wt / 3600.0))
    if not (MIN_SPEED_KMH < eff_spd < MAX_SPEED_KMH):
        return None
    # Guard against corrupt speed/distance mismatches (e.g. GPS glitches)
    implied_spd = dist / (wt / 3600.0)
    if not (MIN_SPEED_KMH < implied_spd < MAX_SPEED_KMH):
        return None
    eff_hr = hr if (hr is not None and 85.0 <= hr <= 220.0) else None
    eff_elev = elev if (elev is not None and 0.0 <= elev <= 12000.0) else None
    eff_tss = tss if (tss is not None and 5.0 <= tss <= 600.0) else None
    eff_if = if_val if (if_val is not None and 0.3 <= if_val <= 1.8) else None
    return RunningActivity(
        athlete_id=athlete_id,
        activity_date=d,
        duration_sec=wt,
        distance_km=dist,
        avg_speed_kmh=implied_spd if abs(eff_spd - implied_spd) > 4.0 else eff_spd,
        avg_hr_bpm=eff_hr,
        elevation_gain_m=eff_elev,
        coggan_tss=eff_tss,
        coggan_if=eff_if,
    )


def _iter_kaggle_csv(csv_path: Path) -> Tuple[Dict[str, List[RunningActivity]], int, int, int]:
    by_athlete: Dict[str, List[RunningActivity]] = defaultdict(list)
    total_rows = 0
    run_rows = 0
    valid_runs = 0
    with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_rows += 1
            sport = (row.get("sport") or "").strip().strip('"').lower()
            if sport != "run":
                continue
            run_rows += 1
            aid = (row.get("id") or "").strip().strip('"')
            act = _validate_run_fields(
                athlete_id=aid,
                d=_parse_date(row.get("date")),
                wt=_safe_float(row.get("workout_time")),
                dist=_safe_float(row.get("total_distance")),
                spd=_safe_float(row.get("average_speed")),
                hr=_safe_float(row.get("average_hr")),
                elev=_safe_float(row.get("elevation_gain")),
                tss=_safe_float(row.get("coggan_tss")),
                if_val=_safe_float(row.get("coggan_if")),
            )
            if act is not None:
                valid_runs += 1
                by_athlete[aid].append(act)
    return by_athlete, total_rows, run_rows, valid_runs


def _parse_osf_json_payload(payload: dict, fallback_id: str) -> Tuple[List[RunningActivity], int, int]:
    total = 0
    runs = 0
    parsed: List[RunningActivity] = []
    rides = payload.get("RIDES") or payload.get("activities") or []
    if not isinstance(rides, list):
        return parsed, 0, 0
    athlete_id = str(payload.get("athlete_id") or payload.get("id") or fallback_id).strip()
    for item in rides:
        if not isinstance(item, dict):
            continue
        total += 1
        tags = item.get("TAGS") or {}
        metrics = item.get("METRICS") or {}
        sport = str(tags.get("Sport") or item.get("sport") or "").strip().lower()
        if sport != "run":
            continue
        runs += 1
        act = _validate_run_fields(
            athlete_id=str(item.get("id") or athlete_id).strip(),
            d=_parse_date(item.get("STARTTIME") or item.get("date")),
            wt=_safe_float(metrics.get("workout_time") or item.get("workout_time")),
            dist=_safe_float(metrics.get("total_distance") or item.get("total_distance")),
            spd=_safe_float(metrics.get("average_speed") or item.get("average_speed")),
            hr=_safe_float(metrics.get("average_hr") or item.get("average_hr")),
            elev=_safe_float(metrics.get("elevation_gain") or item.get("elevation_gain")),
            tss=_safe_float(metrics.get("coggan_tss") or item.get("coggan_tss")),
            if_val=_safe_float(metrics.get("coggan_if") or item.get("coggan_if")),
        )
        if act is not None:
            parsed.append(act)
    return parsed, total, runs


def _iter_osf_archives(paths: List[Path]) -> Tuple[Dict[str, List[RunningActivity]], int, int, int]:
    by_athlete: Dict[str, List[RunningActivity]] = defaultdict(list)
    total_rows = 0
    run_rows = 0
    valid_runs = 0
    for path in paths:
        if path.suffix.lower() == ".json":
            try:
                payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            acts, t, r = _parse_osf_json_payload(payload, path.stem)
            total_rows += t
            run_rows += r
            valid_runs += len(acts)
            for act in acts:
                by_athlete[act.athlete_id].append(act)
        elif path.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(path, "r") as zf:
                    for name in zf.namelist():
                        if not name.lower().endswith(".json"):
                            continue
                        try:
                            raw = zf.read(name).decode("utf-8", errors="replace")
                            payload = json.loads(raw)
                        except (KeyError, json.JSONDecodeError):
                            continue
                        acts, t, r = _parse_osf_json_payload(payload, Path(name).stem)
                        total_rows += t
                        run_rows += r
                        valid_runs += len(acts)
                        for act in acts:
                            by_athlete[act.athlete_id].append(act)
            except zipfile.BadZipFile:
                continue
    return by_athlete, total_rows, run_rows, valid_runs


def load_running_activities(
    data_dir: Path = DEFAULT_DATA_DIR,
    min_runs: int = MIN_RUNS_PER_ATHLETE,
    min_span_days: int = MIN_SPAN_DAYS,
) -> Tuple[Dict[str, List[RunningActivity]], DatasetStats]:
    """Load and strictly filter GoldenCheetah OpenData running activities.

    Raises FileNotFoundError if neither Kaggle CSV nor OSF ZIP/JSON archives are found.
    """
    data_dir = Path(data_dir)
    if not data_dir.exists():
        raise FileNotFoundError(f"GoldenCheetah data directory not found: {data_dir}")

    csv_path = resolve_activities_csv(data_dir)
    if csv_path is not None:
        source_format = "kaggle_csv"
        source_path = str(csv_path)
        by_athlete, total_rows, run_rows, valid_runs = _iter_kaggle_csv(csv_path)
    else:
        archives = resolve_osf_archives(data_dir)
        if not archives:
            raise FileNotFoundError(
                f"No GoldenCheetah activities.csv or OSF ZIP/JSON archives found under {data_dir}"
            )
        source_format = "osf_archives"
        source_path = str(data_dir)
        by_athlete, total_rows, run_rows, valid_runs = _iter_osf_archives(archives)

    qualifying: Dict[str, List[RunningActivity]] = {}
    qual_runs = 0
    qual_hr_runs = 0
    for aid, acts in sorted(by_athlete.items()):
        if len(acts) < min_runs:
            continue
        acts_sorted = sorted(acts, key=lambda a: a.activity_date)
        span_days = (acts_sorted[-1].activity_date - acts_sorted[0].activity_date).days
        if span_days < min_span_days:
            continue
        qualifying[aid] = acts_sorted
        qual_runs += len(acts_sorted)
        qual_hr_runs += sum(1 for a in acts_sorted if a.efficiency_factor is not None)

    stats = DatasetStats(
        source_format=source_format,
        source_path=source_path,
        total_rows=total_rows,
        run_rows=run_rows,
        valid_run_rows=valid_runs,
        athletes_with_runs=len(by_athlete),
        qualifying_athletes=len(qualifying),
        qualifying_runs=qual_runs,
        qualifying_hr_runs=qual_hr_runs,
    )
    return qualifying, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate GoldenCheetah OpenData running subset.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--validate", action="store_true", help="Load and print qualifying dataset counts.")
    args = parser.parse_args()

    qualifying, stats = load_running_activities(args.data_dir)
    print(json.dumps({
        "source_format": stats.source_format,
        "source_path": stats.source_path,
        "total_rows": stats.total_rows,
        "run_rows": stats.run_rows,
        "valid_run_rows": stats.valid_run_rows,
        "athletes_with_runs": stats.athletes_with_runs,
        "qualifying_athletes": stats.qualifying_athletes,
        "qualifying_runs": stats.qualifying_runs,
        "qualifying_hr_runs": stats.qualifying_hr_runs,
    }, indent=2))
    if args.validate and stats.qualifying_athletes == 0:
        raise SystemExit(1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
