#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${APP_DIR:-${ADAPTRUN_DIR:-$(cd "$SCRIPT_DIR/../.." && pwd)}}"
DEFAULT_PORT="${DEFAULT_PORT:-${ADAPTRUN_PORT:-8000}}"
PID_FILE="${PID_FILE:-${ADAPTRUN_PID_FILE:-$HOME/.adaptrun.pid}}"
LOG_FILE="${LOG_FILE:-${ADAPTRUN_LOG_FILE:-$APP_DIR/adaptrun.log}}"
SERVER_ENV="${SERVER_ENV:-${ADAPTRUN_SERVER_ENV:-$HOME/.adaptrun-server.env}}"
SELF="$APP_DIR/scripts/termux/run-adaptrun.sh"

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
LOCAL_URL="http://127.0.0.1:$PORT"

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

is_healthy() { curl -fsS -m 10 -o /dev/null "$LOCAL_URL/manifest.json" 2>/dev/null; }

UVICORN="$APP_DIR/.venv/bin/uvicorn"
MODE="start"
OPEN_BROWSER=1
for arg in "$@"; do
  case "$arg" in
    --fg) MODE="fg" ;;
    --no-open) OPEN_BROWSER=0 ;;
    --supervise) MODE="supervise" ;;
  esac
done

if [ "$HOST" != "127.0.0.1" ] && [ -z "${ADAPTRUN_AUTH_TOKEN:-}" ]; then
  echo "Refusing to listen on $HOST without ADAPTRUN_AUTH_TOKEN. Set it in $SERVER_ENV." >&2
  exit 1
fi

open_browser() {
  if [ "$OPEN_BROWSER" -eq 1 ] && command -v termux-open-url >/dev/null 2>&1; then
    termux-open-url "$LOCAL_URL" || true
  fi
}

say() { printf '[%s] supervisor: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG_FILE"; }

# Keep the log under ~5 MB. Copy-then-truncate works while uvicorn holds it open in append mode.
trim_log() {
  if [ -f "$LOG_FILE" ] && [ "$(wc -c <"$LOG_FILE")" -gt 5242880 ]; then
    cp -f "$LOG_FILE" "$LOG_FILE.1" && : >"$LOG_FILE"
  fi
}

# Restart uvicorn if it exits, or if it stops answering for ~90 seconds.
supervise() {
  local child=0 fails started delay tick
  stop_child() {
    if [ "$child" -gt 0 ] && kill -0 "$child" 2>/dev/null; then
      kill "$child" 2>/dev/null || true
      for _ in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$child" 2>/dev/null || break
        sleep 1
      done
      kill -9 "$child" 2>/dev/null || true
    fi
  }
  trap 'say "stopping"; stop_child; exit 0' TERM INT HUP
  cd "$APP_DIR"
  while true; do
    trim_log
    say "starting AdaptRun on $HOST:$PORT"
    "$UVICORN" backend.main:app --host "$HOST" --port "$PORT" --workers 1 --no-access-log >>"$LOG_FILE" 2>&1 &
    child=$!
    started=$(date +%s)
    fails=0
    tick=0
    while kill -0 "$child" 2>/dev/null; do
      # Notice a crash within ~5s; probe responsiveness every ~30s.
      sleep 5 &
      wait $! || true
      tick=$((tick + 1))
      [ $((tick % 6)) -eq 0 ] || continue
      trim_log
      if [ $(( $(date +%s) - started )) -gt 60 ]; then
        if is_healthy; then fails=0; else fails=$((fails + 1)); fi
        if [ "$fails" -ge 3 ]; then
          say "not responding for 3 checks; restarting"
          stop_child
          break
        fi
      fi
    done
    wait "$child" 2>/dev/null || true
    # Crashing straight away usually means a config/code problem: back off instead of spinning.
    if [ $(( $(date +%s) - started )) -lt 60 ]; then delay=60; else delay=5; fi
    say "AdaptRun stopped; restarting in ${delay}s"
    sleep "$delay" &
    wait $! || true
  done
}

case "$MODE" in
  fg)
    cd "$APP_DIR"
    exec "$UVICORN" backend.main:app --host "$HOST" --port "$PORT" --workers 1
    ;;
  supervise)
    supervise
    ;;
esac

if is_running; then
  echo "AdaptRun is already running at $LOCAL_URL"
  open_browser
  exit 0
fi

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true
mkdir -p "$(dirname "$LOG_FILE")"
nohup "$SELF" --supervise >/dev/null 2>&1 &
echo $! >"$PID_FILE"

echo "Starting AdaptRun (this can take up to a minute on older devices)..."
for _ in $(seq 1 60); do
  if is_healthy; then
    echo "AdaptRun is running at $LOCAL_URL"
    [ "$HOST" != "127.0.0.1" ] && echo "Run ~/adaptrun-info.sh to see the address and token for your other devices."
    open_browser
    exit 0
  fi
  if ! is_running; then break; fi
  sleep 1
done

if is_running; then
  echo "AdaptRun is still starting. Check again in a minute with ~/adaptrun-info.sh"
  exit 0
fi
echo "AdaptRun failed to start. Last log lines:"
tail -n 20 "$LOG_FILE" 2>/dev/null || true
rm -f "$PID_FILE"
exit 1
