#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${APP_DIR:-${ADAPTRUN_DIR:-$(cd "$SCRIPT_DIR/../.." && pwd)}}"
DEFAULT_PORT="${DEFAULT_PORT:-${ADAPTRUN_PORT:-8000}}"
PID_FILE="${PID_FILE:-${ADAPTRUN_PID_FILE:-$HOME/.adaptrun.pid}}"
LOG_FILE="${LOG_FILE:-${ADAPTRUN_LOG_FILE:-$APP_DIR/adaptrun.log}}"
SERVER_ENV="${SERVER_ENV:-${ADAPTRUN_SERVER_ENV:-$HOME/.adaptrun-server.env}}"

HOST="127.0.0.1"
PORT="$DEFAULT_PORT"
if [ -f "$SERVER_ENV" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$SERVER_ENV"
  set +a
  HOST="${ADAPTRUN_HOST:-$HOST}"
  PORT="${ADAPTRUN_PORT:-$PORT}"
fi

is_adaptrun_pid() {
  local pid="$1"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  if [ -r "/proc/$pid/cmdline" ]; then
    local cmd
    cmd="$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null || true)"
    case "$cmd" in
      *run-adaptrun.sh*--supervise*|*scripts/termux/run-adaptrun.sh*|*uvicorn*backend.main:app*) return 0 ;;
      *) return 1 ;;
    esac
  fi
  return 0
}

is_running() {
  [ -f "$PID_FILE" ] || return 1
  local pid
  pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  is_adaptrun_pid "$pid"
}

was_running=0
if is_running; then was_running=1; fi

# A home server should come back up after an update, even if the update fails part-way.
restart_if_needed() {
  if [ "$was_running" -eq 1 ] || [ -f "$SERVER_ENV" ]; then
    bash "$SCRIPT_DIR/run-adaptrun.sh" --no-open || true
  fi
}
trap restart_if_needed EXIT

bash "$SCRIPT_DIR/stop-adaptrun.sh" || true

cd "$APP_DIR"
prev="$(git rev-parse HEAD)"

# One-time cleanup for clones previously dirtied by termux-fix-shebang rewriting tracked scripts.
git checkout -- scripts/termux/ 2>/dev/null || true

git fetch --all --prune
git pull --ff-only

rollback() {
  echo "Update failed; rolling back repository to $prev..." >&2
  git reset --hard "$prev" || true
}

# Termux-safe deps only (see requirements-termux.txt); hold the prebuilt
# pydantic-core so an update never triggers a Rust build.
pip_args=(install --prefer-binary)
core_version="$("$APP_DIR/.venv/bin/python" -c 'import pydantic_core; print(pydantic_core.__version__)' 2>/dev/null || true)"
if [ -n "$core_version" ]; then
  printf 'pydantic-core==%s\n' "$core_version" >"$APP_DIR/.venv/termux-constraints.txt"
  pip_args+=(-c "$APP_DIR/.venv/termux-constraints.txt")
fi
if [ -f "$APP_DIR/requirements-termux.txt" ]; then
  if ! "$APP_DIR/.venv/bin/pip" "${pip_args[@]}" -r "$APP_DIR/requirements-termux.txt"; then
    rollback
    exit 1
  fi
fi

if ! "$APP_DIR/.venv/bin/python" -c "import backend.main"; then
  rollback
  exit 1
fi

chmod +x "$APP_DIR"/scripts/termux/*.sh 2>/dev/null || true

echo "AdaptRun updated cleanly (from ${prev:0:7} to $(git rev-parse --short HEAD))."
