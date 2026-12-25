#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${ADAPTRUN_PORT:-8000}"

for cmd in zenity bash; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Required command '$cmd' is missing." >&2
    exit 1
  fi
done

if [[ ! -f "$APP_DIR/update.sh" ]]; then
  zenity --error --no-markup --title="Update Failed" --text="Missing update.sh in $APP_DIR"
  exit 1
fi

chmod +x "$APP_DIR/gui-update.sh" "$APP_DIR/update.sh" 2>/dev/null || true

LOG_FILE=$(mktemp)
TMP_DIR=$(mktemp -d)
trap 'rm -rf "${LOG_FILE:-}" "${TMP_DIR:-}"' EXIT
export TMPDIR="$TMP_DIR"

set +e
(
  echo "# Running AdaptRun update..."
  "$APP_DIR/update.sh" "$@" >"$LOG_FILE" 2>&1
  RC=$?
  if [[ "$RC" -eq 0 ]]; then
    echo "# Complete!"
  fi
  exit "$RC"
) | zenity --progress --pulsate --auto-close --no-cancel \
  --title="Updating AdaptRun Engine" \
  --text="Updating AdaptRun Engine..."
STATUS="${PIPESTATUS[0]}"
set -e

if [[ "$STATUS" -eq 0 ]]; then
  SUMMARY=$(tail -n 3 "$LOG_FILE" 2>/dev/null || echo "Update completed.")
  zenity --info --no-markup --title="AdaptRun Updated" \
    --text="AdaptRun Engine has been updated and restarted.\n\n$SUMMARY\nOpen http://localhost:$PORT"
else
  ERR_TAIL=$(tail -n 20 "$LOG_FILE" 2>/dev/null || echo "Unknown error")
  zenity --error --no-markup --title="Update Failed" \
    --text="Update encountered an error (exit $STATUS):\n\n$ERR_TAIL"
  exit "$STATUS"
fi
