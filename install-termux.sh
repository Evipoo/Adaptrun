#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# AdaptRun — Termux Automated Installer
# Repo: https://github.com/Evipoo/Adaptrun
# ==============================================================================

REPO_URL="${ADAPTRUN_REPO_URL:-https://github.com/Evipoo/Adaptrun.git}"
APP_DIR="${ADAPTRUN_DIR:-$HOME/adaptrun}"
VENV_DIR="$APP_DIR/.venv"
DOWNLOADS_DIR="$HOME/storage/downloads"
SHORTCUTS_DIR="$HOME/.shortcuts"
PORT="${ADAPTRUN_PORT:-8000}"
PID_FILE="$HOME/.adaptrun.pid"
LOG_FILE="$APP_DIR/adaptrun.log"

log()  { printf '\n\033[1;32m[AdaptRun]\033[0m %s\n' "$*"; }
warn() { printf '\n\033[1;33m[Warning]\033[0m %s\n' "$*"; }
err()  { printf '\n\033[1;31m[Error]\033[0m %s\n' "$*" >&2; }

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

# 1. Verify Termux environment
if [ -z "${PREFIX:-}" ] || [[ "$PREFIX" != *com.termux* ]]; then
  warn "PREFIX does not look like Termux ($PREFIX). Continuing anyway."
fi

# 2. System packages (non-interactive dpkg defaults prevent hangs under curl | bash)
log "Updating Termux packages and installing python + git..."
export DEBIAN_FRONTEND=noninteractive
pkg update -y
apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade
pkg install -y python git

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

install_python_deps() {
  local pip_args=(install --prefer-binary)
  if [ -n "${ADAPTRUN_WHEEL_INDEX:-}" ]; then
    pip_args+=(--extra-index-url "$ADAPTRUN_WHEEL_INDEX")
  fi
  if [ -f "$APP_DIR/requirements.txt" ]; then
    "$VENV_PIP" "${pip_args[@]}" -r "$APP_DIR/requirements.txt"
  else
    "$VENV_PIP" "${pip_args[@]}" fastapi uvicorn python-multipart pydantic
  fi
}

log "Installing Python dependencies (preferring prebuilt packages/wheels)..."
if ! install_python_deps; then
  warn "Prebuilt install failed (likely pydantic-core build needed). Installing Rust toolchain fallback..."
  pkg install -y rust binutils clang make pkg-config
  export ANDROID_API_LEVEL
  ANDROID_API_LEVEL="$(getprop ro.build.version.sdk 2>/dev/null || echo 24)"
  install_python_deps
fi

# 6. Auto-import database from Android Downloads
if NEWEST_DB="$(find_newest_db)"; then
  log "Found database in Downloads: $(basename "$NEWEST_DB")"
  TARGET_DB="$APP_DIR/adaptrun.db"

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

# 7. Create launcher scripts
log "Creating launcher scripts in $HOME..."

cat > "$HOME/run-adaptrun.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$APP_DIR"
PORT="$PORT"
PID_FILE="$PID_FILE"
LOG_FILE="$LOG_FILE"
URL="http://127.0.0.1:\$PORT"

if [ -f "\$PID_FILE" ] && kill -0 "\$(cat "\$PID_FILE")" 2>/dev/null; then
  echo "AdaptRun is already running (PID \$(cat "\$PID_FILE")) at \$URL"
  command -v termux-open-url >/dev/null 2>&1 && termux-open-url "\$URL" || true
  exit 0
fi

cd "\$APP_DIR"

if [ "\${1:-}" = "--fg" ]; then
  exec "\$APP_DIR/.venv/bin/uvicorn" backend.main:app --host 127.0.0.1 --port "\$PORT"
fi

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true
nohup "\$APP_DIR/.venv/bin/uvicorn" backend.main:app --host 127.0.0.1 --port "\$PORT" >"\$LOG_FILE" 2>&1 &
echo \$! > "\$PID_FILE"
sleep 1

if kill -0 "\$(cat "\$PID_FILE")" 2>/dev/null; then
  echo "AdaptRun started on \$URL (PID \$(cat "\$PID_FILE"))"
  command -v termux-open-url >/dev/null 2>&1 && termux-open-url "\$URL" || true
else
  echo "AdaptRun failed to start. Last log lines:"
  tail -n 20 "\$LOG_FILE" || true
  rm -f "\$PID_FILE"
  exit 1
fi
EOF

cat > "$HOME/stop-adaptrun.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail

PID_FILE="$PID_FILE"
stopped=0

if [ -f "\$PID_FILE" ]; then
  PID="\$(cat "\$PID_FILE")"
  if kill -0 "\$PID" 2>/dev/null; then
    kill "\$PID"
    stopped=1
  fi
  rm -f "\$PID_FILE"
fi

if pkill -f "uvicorn.*backend.main:app" 2>/dev/null; then
  stopped=1
fi

command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true

if [ "\$stopped" -eq 1 ]; then
  echo "AdaptRun stopped."
else
  echo "AdaptRun was not running."
fi
EOF

cat > "$HOME/update-adaptrun.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$APP_DIR"
"\$HOME/stop-adaptrun.sh" || true

cd "\$APP_DIR"
git fetch --all --prune
git pull --ff-only

if [ -f "\$APP_DIR/requirements.txt" ]; then
  "\$APP_DIR/.venv/bin/pip" install --prefer-binary -r "\$APP_DIR/requirements.txt"
fi

"\$APP_DIR/.venv/bin/python" -c "import backend.main"
echo "AdaptRun updated cleanly."
EOF

chmod +x "$HOME/run-adaptrun.sh" "$HOME/stop-adaptrun.sh" "$HOME/update-adaptrun.sh"

# 8. Create Termux:Widget home-screen shortcuts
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

chmod +x "$SHORTCUTS_DIR/AdaptRun" "$SHORTCUTS_DIR/Stop-AdaptRun" "$SHORTCUTS_DIR/Update-AdaptRun"

if command -v termux-fix-shebang >/dev/null 2>&1; then
  termux-fix-shebang \
    "$HOME/run-adaptrun.sh" \
    "$HOME/stop-adaptrun.sh" \
    "$HOME/update-adaptrun.sh" \
    "$SHORTCUTS_DIR/AdaptRun" \
    "$SHORTCUTS_DIR/Stop-AdaptRun" \
    "$SHORTCUTS_DIR/Update-AdaptRun"
fi

# 9. Smoke check
log "Running smoke check (import backend.main)..."
(cd "$APP_DIR" && "$VENV_PY" -c "import backend.main; print('Import OK:', backend.main.__file__)")

log "Setup complete."
printf '  Start:  ~/run-adaptrun.sh  (add --fg for foreground logs)\n'
printf '  Stop:   ~/stop-adaptrun.sh\n'
printf '  Update: ~/update-adaptrun.sh\n'

if ask_yes_no "Launch AdaptRun now on http://127.0.0.1:$PORT? [Y/n]" "Y"; then
  "$HOME/run-adaptrun.sh"
fi