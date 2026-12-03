#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

REPO_URL="${ADAPTRUN_GIT_REPO:-git@github.com:Evipoo/Adaptrun.git}"
FALLBACK_REPO="${ADAPTRUN_GIT_FALLBACK_REPO:-https://github.com/Evipoo/Adaptrun.git}"
REMOTE="${ADAPTRUN_GIT_REMOTE:-origin}"
BRANCH="${ADAPTRUN_GIT_BRANCH:-main}"
ARG="${1:-}"
ZIP_FILE=""

if [[ -n "$ARG" ]]; then
  if [[ "$ARG" == *.zip && -f "$ARG" ]]; then
    ZIP_FILE="$ARG"
  else
    BRANCH="$ARG"
  fi
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Error: required command 'docker' is not installed."
  exit 1
fi

COMMIT_SHA=""
if [[ -n "$ZIP_FILE" ]]; then
  for cmd in unzip rsync; do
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
  rsync -a --delete --exclude='.env' --exclude='data/' --exclude='.git/' --exclude='.venv/' "$SRC_DIR/" "$APP_DIR/"
  COMMIT_SHA="zip-archive"
else
  if ! command -v git >/dev/null 2>&1; then
    echo "Error: required command 'git' is not installed."
    exit 1
  fi
  if [[ -d "$APP_DIR/.git" ]]; then
    echo "[1/3] Pulling latest changes from Git ($REMOTE/$BRANCH)..."
    if ! git diff --quiet || ! git diff --cached --quiet; then
      echo "Error: local tracked modifications detected in $APP_DIR."
      echo "Commit, stash, or revert them before running ./update.sh."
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
      echo "Error: required command 'rsync' is not installed."
      exit 1
    fi
    echo "[1/3] Cloning latest Git revision ($BRANCH) from $REPO_URL (preserving .env and ./data)..."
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
    rsync -a --delete --exclude='.env' --exclude='data/' --exclude='.git/' --exclude='.venv/' "$TMP_DIR/repo/" "$APP_DIR/"
  fi
fi

chmod +x "$APP_DIR/gui-update.sh" "$APP_DIR/update.sh" "$APP_DIR/install-shortcuts.sh" 2>/dev/null || true

echo "[2/3] Rebuilding and restarting Docker container..."
docker compose up --build -d

echo "[3/3] Done (revision: $COMMIT_SHA). AdaptRun is live at http://localhost:8000"
