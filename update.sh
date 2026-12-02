#!/usr/bin/env bash
set -euo pipefail

ZIP_FILE="${1:-}"
if [[ -z "$ZIP_FILE" || ! -f "$ZIP_FILE" ]]; then
  echo "Usage: ./update.sh /path/to/adaptrun-engine-vX.Y.zip"
  exit 1
fi

for cmd in unzip rsync docker; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Error: required command '$cmd' is not installed."
    exit 1
  fi
done

echo "[1/3] Extracting $ZIP_FILE (preserving .env and ./data)..."
TMP_DIR=$(mktemp -d)
trap 'rm -rf "${TMP_DIR:-}"' EXIT
unzip -q "$ZIP_FILE" -d "$TMP_DIR"
SRC_DIR="$TMP_DIR/adaptrun-engine"
if [[ ! -d "$SRC_DIR" ]]; then
  SRC_DIR=$(find "$TMP_DIR" -mindepth 1 -maxdepth 2 -type d -name 'backend' -printf '%h\n' | head -n 1)
fi
if [[ -z "$SRC_DIR" || ! -d "$SRC_DIR" ]]; then
  echo "Error: could not locate AdaptRun project root inside $ZIP_FILE"
  exit 1
fi
rsync -a --delete --exclude='.env' --exclude='data/' "$SRC_DIR/" ./
chmod +x gui-update.sh update.sh install-shortcuts.sh 2>/dev/null || true

echo "[2/3] Rebuilding and restarting Docker container..."
docker compose up --build -d

echo "[3/3] Done. AdaptRun is live at http://localhost:8000"
