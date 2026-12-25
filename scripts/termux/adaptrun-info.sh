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

# Best-effort list of this device's IPv4 addresses (Wi-Fi and Tailscale).
list_ips() {
  "$APP_DIR/.venv/bin/python" - <<'PY' 2>/dev/null || true
import fcntl, socket, struct
seen = []
try:
    names = [n for _, n in socket.if_nameindex()]
except OSError:
    names = []
for name in names:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))  # SIOCGIFADDR
        ip = socket.inet_ntoa(packed[20:24])
        if not ip.startswith("127.") and ip not in seen:
            seen.append(ip)
    except OSError:
        pass
    finally:
        s.close()
# Fallback: the address used for the default route (normally Wi-Fi).
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.connect(("192.0.2.1", 80))
    ip = s.getsockname()[0]
    if ip not in seen:
        seen.append(ip)
except OSError:
    pass
finally:
    s.close()
print("\n".join(seen))
PY
}

is_tailscale() {
  local a b
  IFS=. read -r a b _ <<<"$1"
  [ "$a" = "100" ] && [ "$b" -ge 64 ] && [ "$b" -le 127 ]
}

echo
echo "=============================================="
echo " AdaptRun"
echo "=============================================="
if is_running && is_healthy; then
  echo " Status:   RUNNING"
elif is_running; then
  echo " Status:   STARTING (or not responding yet)"
else
  echo " Status:   STOPPED  (start it with ~/run-adaptrun.sh)"
fi
echo " On this device:  $LOCAL_URL"

if [ "$HOST" = "127.0.0.1" ]; then
  echo
  echo " Personal mode: only this device can open AdaptRun."
  echo " To serve your phone/desktop too, re-run the installer with --server."
  echo
  exit 0
fi

wifi_url=""
ts_url=""
while read -r ip; do
  [ -z "$ip" ] && continue
  if is_tailscale "$ip"; then
    ts_url="http://$ip:$PORT"
  elif [ -z "$wifi_url" ]; then
    wifi_url="http://$ip:$PORT"
  fi
done <<<"$(list_ips)"

echo
echo " Open one of these on your phone or desktop:"
if [ -n "$wifi_url" ]; then
  echo "   At home (same Wi-Fi):   $wifi_url"
else
  echo "   At home (same Wi-Fi):   http://<this device's Wi-Fi IP>:$PORT"
fi
if [ -n "$ts_url" ]; then
  echo "   Anywhere (Tailscale):   $ts_url"
else
  echo "   Anywhere (Tailscale):   http://<this device's 100.x address>:$PORT"
  echo "                           (shown in the Tailscale app on this device)"
fi
echo
echo " Access token (type it when asked, once per device):"
echo "   ${ADAPTRUN_AUTH_TOKEN:-<missing: re-run the installer with --server>}"
echo
echo " Log file: $LOG_FILE"
echo "=============================================="
echo
