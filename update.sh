#!/usr/bin/env bash
set -euo pipefail

ORIG_PWD="$(pwd)"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

REPO_URL="${RUNBUG_GIT_REPO:-${ADAPTRUN_GIT_REPO:-https://github.com/Evipoo/Adaptrun.git}}"
FALLBACK_REPO="${RUNBUG_GIT_FALLBACK_REPO:-${ADAPTRUN_GIT_FALLBACK_REPO:-git@github.com:Evipoo/Adaptrun.git}}"
REMOTE="${RUNBUG_GIT_REMOTE:-${ADAPTRUN_GIT_REMOTE:-origin}}"
BRANCH="${RUNBUG_GIT_BRANCH:-${ADAPTRUN_GIT_BRANCH:-main}}"
PORT="${RUNBUG_PORT:-${ADAPTRUN_PORT:-8000}}"
ARG="${1:-}"
ZIP_FILE=""

# Resolve $ARG before changing directory into $APP_DIR
if [[ -n "$ARG" ]]; then
  if [[ "$ARG" == *.zip ]]; then
    if [[ "$ARG" == /* ]]; then
      ZIP_FILE="$ARG"
    else
      ZIP_FILE="$ORIG_PWD/$ARG"
    fi
    if [[ ! -f "$ZIP_FILE" ]]; then
      echo "Error: ZIP file not found: $ARG" >&2
      exit 1
    fi
  else
    BRANCH="$ARG"
  fi
fi

cd "$APP_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "Error: required command 'docker' is not installed." >&2
  exit 1
fi

RSYNC_EXCLUDES=(
  --exclude='.env'
  --exclude='data/'
  --exclude='backups/'
  --exclude='runbug.db*'
  --exclude='adaptrun.db*'
  --exclude='.git/'
  --exclude='.venv/'
)

COMMIT_SHA=""
if [[ -n "$ZIP_FILE" ]]; then
  for cmd in unzip rsync; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      echo "Error: required command '$cmd' is not installed." >&2
      exit 1
    fi
  done
  echo "[1/3] Extracting $ZIP_FILE (preserving .env, ./data, ./backups, and runbug.db*)..."
  TMP_DIR=$(mktemp -d)
  trap 'rm -rf "${TMP_DIR:-}"' EXIT
  unzip -q "$ZIP_FILE" -d "$TMP_DIR"
  SRC_DIR="$TMP_DIR/runbug-engine"
  if [[ ! -d "$SRC_DIR" ]]; then
    SRC_DIR=$(find "$TMP_DIR" -mindepth 1 -maxdepth 2 -type d -name 'backend' -printf '%h\n' | head -n 1)
  fi
  if [[ -z "$SRC_DIR" || ! -d "$SRC_DIR" ]]; then
    echo "Error: could not locate RunBug project root inside $ZIP_FILE" >&2
    exit 1
  fi
  rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$SRC_DIR/" "$APP_DIR/"
  COMMIT_SHA="zip-archive"
else
  if ! command -v git >/dev/null 2>&1; then
    echo "Error: required command 'git' is not installed." >&2
    exit 1
  fi
  if [[ -d "$APP_DIR/.git" ]]; then
    echo "[1/3] Pulling latest changes from Git ($REMOTE/$BRANCH)..."
    if ! git diff --quiet || ! git diff --cached --quiet; then
      echo "Error: local tracked modifications detected in $APP_DIR." >&2
      echo "Commit, stash, or revert them before running ./update.sh." >&2
      exit 1
    fi
    git fetch "$REMOTE" "$BRANCH"
    if git show-ref --verify --quiet "refs/heads/$BRANCH"; then
      git checkout "$BRANCH"
    else
      git checkout -B "$BRANCH" "$REMOTE/$BRANCH"
    fi
    git pull --ff-only "$REMOTE" "$BRANCH"
    COMMIT_SHA=$(git rev-parse --short HEAD 2>/dev/null || echo "unknown")
  else
    if ! command -v rsync >/dev/null 2>&1; then
      echo "Error: required command 'rsync' is not installed." >&2
      exit 1
    fi
    echo "[1/3] Cloning latest Git revision ($BRANCH) from $REPO_URL (preserving .env, ./data, ./backups, and runbug.db*)..."
    TMP_DIR=$(mktemp -d)
    trap 'rm -rf "${TMP_DIR:-}"' EXIT
    if ! git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$TMP_DIR/repo"; then
      if [[ "$REPO_URL" != "$FALLBACK_REPO" ]]; then
        echo "Primary Git remote failed; falling back to $FALLBACK_REPO..."
        git clone --depth 1 --branch "$BRANCH" "$FALLBACK_REPO" "$TMP_DIR/repo"
      else
        exit 1
      fi
    fi
    COMMIT_SHA=$(git -C "$TMP_DIR/repo" rev-parse --short HEAD 2>/dev/null || echo "unknown")
    rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$TMP_DIR/repo/" "$APP_DIR/"
  fi
fi

chmod +x "$APP_DIR/gui-update.sh" "$APP_DIR/update.sh" "$APP_DIR/install-shortcuts.sh" 2>/dev/null || true

echo "[2/3] Rebuilding and restarting Docker container..."
docker compose up --build -d

echo "[3/3] Done (revision: $COMMIT_SHA). RunBug is live at http://localhost:$PORT"
