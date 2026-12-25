"""Fetch the Lövdal et al. (2021) runner injury dataset from DataverseNL.

Defaults to `data/day_approach_maskedID_timeseries.csv` and skips downloading
when the file already exists locally unless `--force` is passed.
Uses Python standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

DATASET_DOI = "doi:10.34894/UWU9PV"
DATAVERSE_SERVER = "https://dataverse.nl"
TARGET_FILENAME = "day_approach_maskedID_timeseries.csv"
DEFAULT_OUTPUT = Path("data") / TARGET_FILENAME


def _fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "AdaptRun-PriorTrainer/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "AdaptRun-PriorTrainer/1.0"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as out:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            out.write(chunk)
    tmp.replace(dest)


def fetch_lovdal(output_path: Path = DEFAULT_OUTPUT, force: bool = False) -> Path:
    if output_path.exists() and output_path.stat().st_size > 0 and not force:
        print(f"Already present: {output_path} ({output_path.stat().st_size:,} bytes). Skipping download.")
        return output_path

    meta_url = f"{DATAVERSE_SERVER}/api/datasets/:persistentId/?persistentId={DATASET_DOI}"
    print(f"Querying DataverseNL metadata: {meta_url}")
    meta = _fetch_json(meta_url)
    files = meta.get("data", {}).get("latestVersion", {}).get("files", [])
    file_id = None
    for entry in files:
        df = entry.get("dataFile", {})
        if df.get("filename") == TARGET_FILENAME:
            file_id = df.get("id")
            break
    if file_id is None:
        raise RuntimeError(f"Could not find {TARGET_FILENAME} in dataset {DATASET_DOI}")

    dl_url = f"{DATAVERSE_SERVER}/api/access/datafile/{file_id}"
    print(f"Downloading {TARGET_FILENAME} (id={file_id}) -> {output_path}")
    _download_file(dl_url, output_path)
    print(f"Saved {output_path} ({output_path.stat().st_size:,} bytes).")
    return output_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Destination CSV path (default: data/day_approach_maskedID_timeseries.csv)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download even if the destination file already exists",
    )
    args = parser.parse_args(argv)
    fetch_lovdal(args.output, force=args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
