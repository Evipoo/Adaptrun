#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# AdaptRun — Termux Automated Installer
# Repo: https://github.com/Evipoo/Adaptrun
#
# Usage:
#   bash install-termux.sh            # asks which mode you want
#   bash install-termux.sh --server   # home server: other devices connect to this one
#   bash install-termux.sh --local    # personal: only this device uses AdaptRun
#
# Via curl:
#   curl -fsSL https://raw.githubusercontent.com/Evipoo/Adaptrun/main/install-termux.sh | bash -s -- --server
#
# Re-running the installer is safe: it updates the code and keeps your database
# and (in server mode) your existing access token.
# ==============================================================================

REPO_URL="${ADAPTRUN_REPO_URL:-https://github.com/Evipoo/Adaptrun.git}"
APP_DIR="${ADAPTRUN_DIR:-$HOME/adaptrun}"
VENV_DIR="$APP_DIR/.venv"
DOWNLOADS_DIR="$HOME/storage/downloads"
SHORTCUTS_DIR="$HOME/.shortcuts"
BOOT_DIR="$HOME/.termux/boot"
PORT="${ADAPTRUN_PORT:-8000}"
PID_FILE="$HOME/.adaptrun.pid"
LOG_FILE="$APP_DIR/adaptrun.log"
SERVER_ENV="$HOME/.adaptrun-server.env"

log()  { printf '\n\033[1;32m[AdaptRun]\033[0m %s\n' "$*"; }
warn() { printf '\n\033[1;33m[Warning]\033[0m %s\n' "$*"; }
err()  { printf '\n\033[1;31m[Error]\033[0m %s\n' "$*" >&2; }

usage() {
  cat <<'EOF'
AdaptRun Termux installer

  bash install-termux.sh            asks which mode you want
  bash install-termux.sh --server   home server: your phone/desktop connect to this device
  bash install-termux.sh --local    personal: only this device uses AdaptRun

Re-running is safe: your database and access token are kept.
EOF
}

ask_yes_no() {
  local prompt="$1"
  local default="${2:-N}"
  local reply=""
  if [ -r /dev/tty ]; then
    read -r -p "$prompt " reply </dev/tty || reply=""
  fi
  reply="${reply:-$default}"
  case "$reply" in
    [Yy]|[Yy][Ee][Ss]) return 0 ;;
    *) return 1 ;;
  esac
}

find_newest_db() {
  local matches=()
  if [ ! -d "$DOWNLOADS_DIR" ]; then
    return 1
  fi
  shopt -s nullglob
  matches=("$DOWNLOADS_DIR"/adaptrun-backup-*.db)
  shopt -u nullglob
  if [ "${#matches[@]}" -gt 0 ]; then
    ls -1t -- "${matches[@]}" | head -n 1
    return 0
  fi
  if [ -f "$DOWNLOADS_DIR/adaptrun.db" ]; then
    printf '%s\n' "$DOWNLOADS_DIR/adaptrun.db"
    return 0
  fi
  return 1
}

# Easy-to-type token: 4 groups of 5 characters, no look-alikes (0/o, 1/l/i). ~98 bits.
generate_token() {
  python - <<'PY'
import secrets
alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
print("-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(4)))
PY
}

# --- Termux add-on apps (Termux:Boot, Termux:Widget) ---------------------------
# Android only accepts add-ons signed by the same source as the Termux app itself,
# so download from wherever Termux came from (Termux exports TERMUX_APK_RELEASE).
ADDON_DIR="$HOME/.cache/adaptrun-apks"

addon_installed() {
  # Best effort: `pm` can fail or be filtered on some devices; treat that as "not installed".
  pm list packages 2>/dev/null | grep -qx "package:$1"
}

addon_download() {  # $1 = package id, $2 = GitHub repo name; prints the APK path
  local pkg="$1" repo="$2" out url code
  mkdir -p "$ADDON_DIR"
  case "${TERMUX_APK_RELEASE:-F_DROID}" in
    GITHUB)
      url="$(curl -fsSL -m 30 "https://api.github.com/repos/termux/$repo/releases/latest" \
        | python -c 'import json,sys; print(next(a["browser_download_url"] for a in json.load(sys.stdin)["assets"] if a["name"].endswith(".apk")))')" || return 1
      out="$ADDON_DIR/$(basename "$url")"
      curl -fsSL -m 300 -o "$out" "$url" || return 1
      # Check against the release's published checksums
      local sums
      sums="$(curl -fsSL -m 30 "$(dirname "$url")/checksums-sha256.txt")" || return 1
      grep -F "$(sha256sum "$out" | cut -d' ' -f1)" <<<"$sums" >/dev/null || { err "Checksum mismatch for $(basename "$out")"; rm -f "$out"; return 1; }
      ;;
    *)
      code="$(curl -fsSL -m 30 "https://f-droid.org/api/v1/packages/$pkg" \
        | python -c 'import json,sys; print(json.load(sys.stdin)["suggestedVersionCode"])')" || return 1
      out="$ADDON_DIR/${pkg}_${code}.apk"
      curl -fsSL -m 300 -o "$out" "https://f-droid.org/repo/${pkg}_${code}.apk" || return 1
      ;;
  esac
  printf '%s\n' "$out"
}

offer_addon() {  # $1 = package id, $2 = GitHub repo, $3 = app name, $4 = why
  local pkg="$1" repo="$2" name="$3" why="$4" apk
  if addon_installed "$pkg"; then
    log "$name is already installed."
    return 0
  fi
  if ! ask_yes_no "Install $name ($why)? [Y/n]" "Y"; then
    return 1
  fi
  log "Downloading $name..."
  if ! apk="$(addon_download "$pkg" "$repo")"; then
    warn "Couldn't download $name. Install it yourself from F-Droid, then carry on."
    return 1
  fi
  printf '\n  Android will now show an install screen for %s:\n' "$name"
  printf '   1. If it asks, allow Termux to "install unknown apps" (toggle it on, then go back).\n'
  printf '   2. Tap Install.\n'
  printf '   3. Come back to Termux.\n\n'
  termux-open --content-type application/vnd.android.package-archive "$apk" 2>/dev/null \
    || termux-open "$apk" 2>/dev/null \
    || { warn "Couldn't open the installer. The APK is at $apk"; return 1; }
  read -r -p "Press Enter here once $name is installed... " _ </dev/tty || true
  rm -f "$apk"
  return 0
}

install_addons() {
  if [ ! -r /dev/tty ]; then
    warn "No terminal to answer prompts; skipping Termux:Boot/Termux:Widget. Install them from F-Droid."
    return 0
  fi
  if [ "${TERMUX_APK_RELEASE:-}" = "GOOGLE_PLAY_STORE" ]; then
    warn "This Termux came from the Play Store, which has no Termux:Boot/Termux:Widget."
    warn "For start-on-boot, reinstall Termux from F-Droid (back up first), then re-run this installer."
    return 0
  fi

  if [ "$SERVER_MODE" = "1" ]; then
    if offer_addon com.termux.boot termux-boot "Termux:Boot" "restarts AdaptRun when the device reboots"; then
      # Termux:Boot only runs boot scripts after it has been opened once.
      log "Opening Termux:Boot once so Android lets it run at startup..."
      if timeout 20 am start -n com.termux.boot/.BootActivity >/dev/null 2>&1; then
        printf '  (Termux:Boot opened. Just come back to Termux; there is nothing to do in it.)\n'
        read -r -p "Press Enter to continue... " _ </dev/tty || true
      else
        warn "Couldn't open it automatically: open the Termux:Boot app once from your app drawer."
      fi
    fi
  fi
  if offer_addon com.termux.widget termux-widget "Termux:Widget" "home-screen buttons to start, stop and update"; then
    printf '  To add the buttons: long-press your home screen -> Widgets -> Termux:Widget.\n'
  fi
}

# 0. Pick a mode before the long install, so the rest can run unattended
SERVER_MODE="${ADAPTRUN_SERVER_MODE:-}"
for arg in "$@"; do
  case "$arg" in
    --server) SERVER_MODE=1 ;;
    --local)  SERVER_MODE=0 ;;
    -h|--help) usage; exit 0 ;;
    *) warn "Ignoring unknown option: $arg" ;;
  esac
done

if [ -z "$SERVER_MODE" ]; then
  if [ -f "$SERVER_ENV" ]; then
    SERVER_MODE=1
    log "Existing home-server setup found; keeping server mode (re-run with --local to switch it off)."
  else
    printf '\nHow will you use AdaptRun on this device?\n'
    printf '  Personal:    only this device opens AdaptRun.\n'
    printf '  Home server: this device stays on, and your phone/desktop connect to it.\n'
    if ask_yes_no "Set this device up as a home server? [y/N]" "N"; then
      SERVER_MODE=1
    else
      SERVER_MODE=0
    fi
  fi
fi

if [ "$SERVER_MODE" = "1" ]; then
  log "Mode: HOME SERVER (other devices will connect to this one)."
else
  log "Mode: PERSONAL (only this device)."
fi

# 1. Verify Termux environment
if [ -z "${PREFIX:-}" ] || [[ "$PREFIX" != *com.termux* ]]; then
  warn "PREFIX does not look like Termux ($PREFIX). Continuing anyway."
fi

# 2. System packages (non-interactive dpkg defaults prevent hangs under curl | bash)
log "Updating Termux packages and installing python + git + curl..."
export DEBIAN_FRONTEND=noninteractive
pkg update -y
apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade
pkg install -y python git curl

# Enable Termux User Repository for prebuilt binary wheels/packages (e.g., pydantic-core)
if pkg install -y tur-repo 2>/dev/null; then
  pkg update -y
  pkg install -y python-pydantic-core 2>/dev/null || true
fi

# 3. Link Android shared storage if not linked yet
if [ ! -d "$DOWNLOADS_DIR" ]; then
  log "Requesting Android storage permission (tap Allow on the prompt)..."
  termux-setup-storage || true
  for _ in $(seq 1 15); do
    [ -d "$DOWNLOADS_DIR" ] && break
    sleep 1
  done
  if [ ! -d "$DOWNLOADS_DIR" ]; then
    warn "Storage link not detected yet. Skipping automatic DB import."
  fi
fi

# 4. Clone or update repository (preserving adaptrun.db)
if [ -d "$APP_DIR/.git" ]; then
  log "Updating existing repo in $APP_DIR..."
  git -C "$APP_DIR" fetch --all --prune
  if ! git -C "$APP_DIR" pull --ff-only; then
    warn "Fast-forward pull failed (local changes present). Leaving repo as-is."
  fi
else
  if [ -d "$APP_DIR" ]; then
    warn "$APP_DIR exists but is not a git repo. Backing it up..."
    mv "$APP_DIR" "${APP_DIR}.bak.$(date +%Y%m%d-%H%M%S)"
  fi
  log "Cloning $REPO_URL into $APP_DIR..."
  git clone "$REPO_URL" "$APP_DIR"
fi

# 5. Python virtual environment + dependencies
log "Setting up Python virtual environment..."
# --system-site-packages lets the venv reuse Termux's prebuilt python-pydantic-core
if [ ! -d "$VENV_DIR" ]; then
  python -m venv --system-site-packages "$VENV_DIR"
fi

VENV_PY="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"

"$VENV_PY" -m pip install --upgrade pip wheel

# Pure-Python runtime deps only: requirements.txt asks for uvicorn[standard],
# whose uvloop/httptools/watchfiles have no Android wheels and fail to build.
# Keep in sync with requirements-termux.txt (used when the clone predates it).
TERMUX_FALLBACK_DEPS=("fastapi>=0.112.0" "uvicorn>=0.30.0" "pydantic>=2.7.0" "python-multipart>=0.0.9")
PIP_CONSTRAINTS="$VENV_DIR/termux-constraints.txt"

# $1 = "pin" to hold pydantic-core at the prebuilt TUR version (if installed),
# so pip picks a pydantic release that matches it instead of compiling a new core.
install_python_deps() {
  local pip_args=(install --prefer-binary)
  if [ -n "${ADAPTRUN_WHEEL_INDEX:-}" ]; then
    pip_args+=(--extra-index-url "$ADAPTRUN_WHEEL_INDEX")
  fi
  if [ "${1:-}" = "pin" ]; then
    local core_version
    core_version="$("$VENV_PY" -c 'import pydantic_core; print(pydantic_core.__version__)' 2>/dev/null || true)"
    if [ -n "$core_version" ]; then
      log "Using prebuilt pydantic-core $core_version from Termux."
      printf 'pydantic-core==%s\n' "$core_version" >"$PIP_CONSTRAINTS"
      pip_args+=(-c "$PIP_CONSTRAINTS")
    fi
  fi
  if [ -f "$APP_DIR/requirements-termux.txt" ]; then
    "$VENV_PIP" "${pip_args[@]}" -r "$APP_DIR/requirements-termux.txt"
  else
    "$VENV_PIP" "${pip_args[@]}" "${TERMUX_FALLBACK_DEPS[@]}"
  fi
}

log "Installing Python dependencies (preferring prebuilt packages/wheels)..."
if ! install_python_deps pin; then
  warn "Prebuilt install failed (pydantic-core needs compiling). Installing Rust toolchain fallback (this can take a while)..."
  pkg install -y rust binutils clang make pkg-config
  export ANDROID_API_LEVEL
  ANDROID_API_LEVEL="$(getprop ro.build.version.sdk 2>/dev/null || echo 24)"
  if ! install_python_deps; then
    err "Python dependency install failed. Scroll up to the first 'Building wheel for <package>' error to see which package could not be built."
    exit 1
  fi
fi

# 6. Auto-import database from Android Downloads
if NEWEST_DB="$(find_newest_db)"; then
  log "Found database in Downloads: $(basename "$NEWEST_DB")"
  TARGET_DB="$APP_DIR/adaptrun.db"

  # Never swap the database underneath a running server
  [ -x "$HOME/stop-adaptrun.sh" ] && "$HOME/stop-adaptrun.sh" >/dev/null 2>&1 || true

  if [ -f "$TARGET_DB" ]; then
    BACKUP_PATH="${TARGET_DB}.pre-import.$(date +%Y%m%d-%H%M%S).bak"
    cp "$TARGET_DB" "$BACKUP_PATH"
    log "Backed up existing database to $(basename "$BACKUP_PATH")"
  fi

  # Remove stale SQLite WAL/SHM sidecars so they cannot corrupt the imported DB
  rm -f "${TARGET_DB}-wal" "${TARGET_DB}-shm"
  cp "$NEWEST_DB" "$TARGET_DB"
  log "Imported $(basename "$NEWEST_DB") -> $TARGET_DB"

  if ask_yes_no "Delete $(basename "$NEWEST_DB") from your Downloads folder? [y/N]" "N"; then
    rm -f "$NEWEST_DB"
    log "Deleted copy from Downloads."
  fi
else
  log "No adaptrun-backup-*.db or adaptrun.db found in Downloads. Skipping DB import."
fi

# 7. Server-mode settings (listen address + access token) and start-on-boot
if [ "$SERVER_MODE" = "1" ]; then
  TOKEN=""
  if [ -f "$SERVER_ENV" ]; then
    TOKEN="$(sed -n 's/^ADAPTRUN_AUTH_TOKEN=//p' "$SERVER_ENV" | head -n 1)"
  fi
  if [ -z "$TOKEN" ]; then
    TOKEN="$(generate_token)"
    log "Generated a new access token for your other devices."
  else
    log "Keeping your existing access token."
  fi
  umask 077
  cat > "$SERVER_ENV" <<EOF
# AdaptRun home-server settings (read by ~/run-adaptrun.sh). Keep this file private.
# 0.0.0.0 = reachable from other devices on your Wi-Fi / Tailscale network.
ADAPTRUN_HOST=0.0.0.0
ADAPTRUN_PORT=$PORT
# Every device asks for this once. Change it here and restart to revoke old devices.
ADAPTRUN_AUTH_TOKEN=$TOKEN
EOF
  chmod 600 "$SERVER_ENV"
  umask 022

  mkdir -p "$BOOT_DIR"
  cat > "$BOOT_DIR/start-adaptrun" <<'EOF'
#!/usr/bin/env sh
# Run by the Termux:Boot app when the device starts.
termux-wake-lock
exec "$HOME/run-adaptrun.sh" --no-open
EOF
  chmod +x "$BOOT_DIR/start-adaptrun"
  log "Start-on-boot script written to $BOOT_DIR/start-adaptrun (needs the Termux:Boot app)."
else
  if [ -f "$SERVER_ENV" ] || [ -f "$BOOT_DIR/start-adaptrun" ]; then
    log "Switching off home-server mode (removing access token and start-on-boot script)."
    rm -f "$SERVER_ENV" "$BOOT_DIR/start-adaptrun"
  fi
fi

# 8. Create launcher scripts (fixed paths go in a small header; bodies are literal)
log "Creating launcher scripts in $HOME..."

write_header() {
  printf '#!/usr/bin/env bash\nset -euo pipefail\n\n'
  printf 'APP_DIR=%q\n' "$APP_DIR"
  printf 'DEFAULT_PORT=%q\n' "$PORT"
  printf 'PID_FILE=%q\n' "$PID_FILE"
  printf 'LOG_FILE=%q\n' "$LOG_FILE"
  printf 'SERVER_ENV=%q\n' "$SERVER_ENV"
  printf 'SELF=%q\n' "$HOME/run-adaptrun.sh"
  cat <<'EOF'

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

is_running() { [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; }
is_healthy() { curl -fsS -m 10 -o /dev/null "$LOCAL_URL/manifest.json" 2>/dev/null; }
EOF
}

{
  write_header
  cat <<'EOF'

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
EOF
} >"$HOME/run-adaptrun.sh"

{
  write_header
  cat <<'EOF'

stopped=0
if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE")"
  if kill -0 "$PID" 2>/dev/null; then
    kill "$PID" 2>/dev/null || true
    for _ in $(seq 1 15); do
      kill -0 "$PID" 2>/dev/null || break
      sleep 1
    done
    stopped=1
  fi
  rm -f "$PID_FILE"
fi

# Clean up anything left behind (e.g. from an older launcher)
# (matched on this install's port, so other uvicorn apps on the device are left alone)
pkill -f "run-adaptrun.sh --supervise" 2>/dev/null && stopped=1 || true
pkill -f "uvicorn backend.main:app .*--port $PORT( |$)" 2>/dev/null && stopped=1 || true

command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true

if [ "$stopped" -eq 1 ]; then
  echo "AdaptRun stopped."
else
  echo "AdaptRun was not running."
fi
EOF
} >"$HOME/stop-adaptrun.sh"

{
  write_header
  cat <<'EOF'

was_running=0
if is_running; then was_running=1; fi

# A home server should come back up after an update, even if the update fails part-way
# (a failed `git pull --ff-only` leaves the old, working code in place).
restart_if_needed() {
  if [ "$was_running" -eq 1 ] || [ -f "$SERVER_ENV" ]; then
    "$HOME/run-adaptrun.sh" --no-open || true
  fi
}
trap restart_if_needed EXIT

"$HOME/stop-adaptrun.sh" || true

cd "$APP_DIR"
git fetch --all --prune
git pull --ff-only

# Termux-safe deps only (see requirements-termux.txt); hold the prebuilt
# pydantic-core so an update never triggers a Rust build.
pip_args=(install --prefer-binary)
core_version="$("$APP_DIR/.venv/bin/python" -c 'import pydantic_core; print(pydantic_core.__version__)' 2>/dev/null || true)"
if [ -n "$core_version" ]; then
  printf 'pydantic-core==%s\n' "$core_version" >"$APP_DIR/.venv/termux-constraints.txt"
  pip_args+=(-c "$APP_DIR/.venv/termux-constraints.txt")
fi
if [ -f "$APP_DIR/requirements-termux.txt" ]; then
  "$APP_DIR/.venv/bin/pip" "${pip_args[@]}" -r "$APP_DIR/requirements-termux.txt"
fi

"$APP_DIR/.venv/bin/python" -c "import backend.main"
echo "AdaptRun updated cleanly."
EOF
} >"$HOME/update-adaptrun.sh"

{
  write_header
  cat <<'EOF'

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
EOF
} >"$HOME/adaptrun-info.sh"

chmod +x "$HOME/run-adaptrun.sh" "$HOME/stop-adaptrun.sh" "$HOME/update-adaptrun.sh" "$HOME/adaptrun-info.sh"

# 9. Create Termux:Widget home-screen shortcuts
log "Creating Termux:Widget shortcuts in $SHORTCUTS_DIR..."
mkdir -p "$SHORTCUTS_DIR"
chmod 700 "$SHORTCUTS_DIR"

cat > "$SHORTCUTS_DIR/AdaptRun" <<'EOF'
#!/usr/bin/env bash
exec "$HOME/run-adaptrun.sh"
EOF

cat > "$SHORTCUTS_DIR/Stop-AdaptRun" <<'EOF'
#!/usr/bin/env bash
exec "$HOME/stop-adaptrun.sh"
EOF

cat > "$SHORTCUTS_DIR/Update-AdaptRun" <<'EOF'
#!/usr/bin/env bash
"$HOME/update-adaptrun.sh"
read -r -p "Press Enter to close..." _
EOF

cat > "$SHORTCUTS_DIR/AdaptRun-Info" <<'EOF'
#!/usr/bin/env bash
"$HOME/adaptrun-info.sh"
read -r -p "Press Enter to close..." _
EOF

chmod +x "$SHORTCUTS_DIR/AdaptRun" "$SHORTCUTS_DIR/Stop-AdaptRun" "$SHORTCUTS_DIR/Update-AdaptRun" "$SHORTCUTS_DIR/AdaptRun-Info"

if command -v termux-fix-shebang >/dev/null 2>&1; then
  fix_targets=(
    "$HOME/run-adaptrun.sh"
    "$HOME/stop-adaptrun.sh"
    "$HOME/update-adaptrun.sh"
    "$HOME/adaptrun-info.sh"
    "$SHORTCUTS_DIR/AdaptRun"
    "$SHORTCUTS_DIR/Stop-AdaptRun"
    "$SHORTCUTS_DIR/Update-AdaptRun"
    "$SHORTCUTS_DIR/AdaptRun-Info"
  )
  [ -f "$BOOT_DIR/start-adaptrun" ] && fix_targets+=("$BOOT_DIR/start-adaptrun")
  termux-fix-shebang "${fix_targets[@]}"
fi

# 10. Smoke check
log "Running smoke check (import backend.main)..."
(cd "$APP_DIR" && "$VENV_PY" -c "import backend.main; print('Import OK:', backend.main.__file__)")

# 11. Companion apps (needs a couple of taps on Android's install screen)
log "Almost done: optional Termux add-on apps."
install_addons

log "Setup complete."
printf '  Start:  ~/run-adaptrun.sh  (add --fg for foreground logs)\n'
printf '  Stop:   ~/stop-adaptrun.sh\n'
printf '  Update: ~/update-adaptrun.sh\n'
printf '  Info:   ~/adaptrun-info.sh  (status, addresses, access token)\n'

if [ "$SERVER_MODE" = "1" ]; then
  # Restart so a re-run picks up new code and settings.
  "$HOME/stop-adaptrun.sh" >/dev/null 2>&1 || true
  if "$HOME/run-adaptrun.sh" --no-open; then
    "$HOME/adaptrun-info.sh"
  fi
  printf 'Finish the Android settings in ANDROID-SERVER.md (battery, Termux:Boot, process limit)\n'
  printf 'so Android does not stop AdaptRun in the background:\n'
  printf '  https://github.com/Evipoo/Adaptrun/blob/main/ANDROID-SERVER.md\n\n'
elif ask_yes_no "Launch AdaptRun now on http://127.0.0.1:$PORT? [Y/n]" "Y"; then
  "$HOME/run-adaptrun.sh"
fi
