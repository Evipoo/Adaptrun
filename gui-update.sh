#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

REPO_URL="${ADAPTRUN_GIT_REPO:-git@github.com:Evipoo/Adaptrun.git}"
FALLBACK_REPO="${ADAPTRUN_GIT_FALLBACK_REPO:-https://github.com/Evipoo/Adaptrun.git}"
REMOTE="${ADAPTRUN_GIT_REMOTE:-origin}"
BRANCH="${ADAPTRUN_GIT_BRANCH:-main}"

for cmd in zenity git docker; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Required command '$cmd' is missing."
    exit 1
  fi
done

if [[ ! -d "$APP_DIR/.git" ]] && ! command -v rsync >/dev/null 2>&1; then
  zenity --error --title="Update Failed" --text="Required command 'rsync' is missing for non-Git directory sync."
  exit 1
fi

LOG_FILE=$(mktemp)
SHA_FILE=$(mktemp)
TMP_DIR=""
trap 'rm -rf "${LOG_FILE:-}" "${SHA_FILE:-}" "${TMP_DIR:-}"' EXIT

(
  set -euo pipefail
  if [[ -d "$APP_DIR/.git" ]]; then
    echo "# Pulling latest AdaptRun from Git ($REMOTE/$BRANCH)..."
    {
      if ! git diff --quiet || ! git diff --cached --quiet; then
        echo "Local tracked modifications detected in $APP_DIR. Commit or stash changes first."
        exit 1
      fi
      git fetch "$REMOTE" "$BRANCH"
      if git show-ref --verify --quiet "refs/heads/$BRANCH"; then
        git checkout "$BRANCH"
      else
        git checkout -B "$BRANCH" "$REMOTE/$BRANCH"
      fi
      git pull --ff-only "$REMOTE" "$BRANCH"
      git log -1 --oneline > "$SHA_FILE"
    } >>"$LOG_FILE" 2>&1
  else
    echo "# Cloning latest AdaptRun from Git ($BRANCH)..."
    {
      TMP_DIR=$(mktemp -d)
      if ! git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$TMP_DIR/repo"; then
        if [[ "$REPO_URL" != "$FALLBACK_REPO" ]]; then
          echo "Primary clone failed; retrying $FALLBACK_REPO..."
          git clone --depth 1 --branch "$BRANCH" "$FALLBACK_REPO" "$TMP_DIR/repo"
        else
          exit 1
        fi
      fi
      git -C "$TMP_DIR/repo" log -1 --oneline > "$SHA_FILE"
      rsync -a --delete --exclude='.env' --exclude='data/' --exclude='.git/' --exclude='.venv/' "$TMP_DIR/repo/" "$APP_DIR/"
      rm -rf "$TMP_DIR"
    } >>"$LOG_FILE" 2>&1
  fi

  chmod +x "$APP_DIR/gui-update.sh" "$APP_DIR/update.sh" "$APP_DIR/install-shortcuts.sh" 2>/dev/null || true

  echo "# Rebuilding and restarting AdaptRun Docker container..."
  docker compose up --build -d >>"$LOG_FILE" 2>&1
  echo "# Complete!"
) | zenity --progress --pulsate --auto-close --no-cancel \
  --title="Updating AdaptRun Engine" \
  --text="Starting Git update ($BRANCH)..."

STATUS="${PIPESTATUS[0]}"
if [[ "$STATUS" -eq 0 ]]; then
  COMMIT_INFO=$(cat "$SHA_FILE" 2>/dev/null || echo "$BRANCH")
  zenity --info --title="AdaptRun Updated" --text="AdaptRun Engine has been updated from Git ($BRANCH) and restarted.\n\nCommit: $COMMIT_INFO\nOpen http://localhost:8000"
else
  ERR_TAIL=$(tail -n 20 "$LOG_FILE" 2>/dev/null || echo "Unknown error")
  zenity --error --title="Update Failed" --text="Git update encountered an error:\n\n$ERR_TAIL"
  exit "$STATUS"
fi
