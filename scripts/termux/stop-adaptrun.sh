#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${APP_DIR:-${ADAPTRUN_DIR:-$(cd "$SCRIPT_DIR/../.." && pwd)}}"
DEFAULT_PORT="${DEFAULT_PORT:-${ADAPTRUN_PORT:-8000}}"
PID_FILE="${PID_FILE:-${ADAPTRUN_PID_FILE:-$HOME/.adaptrun.pid}}"
LOG_FILE="${LOG_FILE:-${ADAPTRUN_LOG_FILE:-$APP_DIR/adaptrun.log}}"
SERVER_ENV="${SERVER_ENV:-${ADAPTRUN_SERVER_ENV:-$HOME/.adaptrun-server.env}}"

PORT="$DEFAULT_PORT"
if [ -f "$SERVER_ENV" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$SERVER_ENV"
  set +a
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

stop_pid_with_escalation() {
  local pid="$1"
  if ! is_adaptrun_pid "$pid"; then
    return 1
  fi
  kill "$pid" 2>/dev/null || true
  for _ in $(seq 1 15); do
    kill -0 "$pid" 2>/dev/null || return 0
    sleep 1
  done
  kill -9 "$pid" 2>/dev/null || true
  return 0
}

stopped=0
if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if stop_pid_with_escalation "$PID"; then
    stopped=1
  fi
  rm -f "$PID_FILE"
fi

# Clean up anything left behind (matched on this install's supervisor/port so other apps stay untouched)
if pkill -f "run-adaptrun.sh --supervise" 2>/dev/null; then
  stopped=1
  sleep 2
  pkill -9 -f "run-adaptrun.sh --supervise" 2>/dev/null || true
fi
if pkill -f "uvicorn backend.main:app .*--port $PORT( |$)" 2>/dev/null; then
  stopped=1
  sleep 2
  pkill -9 -f "uvicorn backend.main:app .*--port $PORT( |$)" 2>/dev/null || true
fi

command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true

if [ "$stopped" -eq 1 ]; then
  echo "AdaptRun stopped."
else
  echo "AdaptRun was not running."
fi
