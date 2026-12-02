#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

for cmd in zenity unzip rsync docker; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Required command '$cmd' is missing."
    exit 1
  fi
done

DEFAULT_UPDATE_DIR="${ADAPTRUN_UPDATE_DIR:-$HOME/Desktop/Applications/Live programs}"
if [[ -d "$DEFAULT_UPDATE_DIR" ]]; then
  START_DIR="$DEFAULT_UPDATE_DIR/"
else
  START_DIR="$HOME/Downloads/"
fi

ZIP_FILE=$(zenity --file-selection \
  --title="Select AdaptRun Update ZIP" \
  --filename="$START_DIR" \
  --file-filter="ZIP archives (*.zip) | *.zip") || exit 0

if [[ -z "$ZIP_FILE" || ! -f "$ZIP_FILE" ]]; then
  exit 0
fi

(
  echo "# Extracting $(basename "$ZIP_FILE") (preserving .env and ./data)..."
  TMP_DIR=$(mktemp -d)
  trap 'rm -rf "${TMP_DIR:-}"' EXIT
  unzip -q "$ZIP_FILE" -d "$TMP_DIR"
  SRC_DIR="$TMP_DIR/adaptrun-engine"
  if [[ ! -d "$SRC_DIR" ]]; then
    SRC_DIR=$(find "$TMP_DIR" -mindepth 1 -maxdepth 2 -type d -name 'backend' -printf '%h\n' | head -n 1)
  fi
  rsync -a --delete --exclude='.env' --exclude='data/' "$SRC_DIR/" "$APP_DIR/"
  chmod +x "$APP_DIR/gui-update.sh" "$APP_DIR/update.sh" "$APP_DIR/install-shortcuts.sh" 2>/dev/null || true

  echo "# Rebuilding and restarting AdaptRun Docker container..."
  docker compose up --build -d
  echo "# Complete!"
) | zenity --progress --pulsate --auto-close --no-cancel \
  --title="Updating AdaptRun Engine" \
  --text="Starting update..."

if [[ "${PIPESTATUS[0]}" -eq 0 ]]; then
  zenity --info --title="AdaptRun Updated" --text="AdaptRun Engine has been updated and restarted.\n\nOpen http://localhost:8000"
else
  zenity --error --title="Update Failed" --text="Update encountered an error. Check that your user is in the 'docker' group (sudo usermod -aG docker \$USER)."
fi
