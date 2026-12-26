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
  local pkg="$1" repo="$2" out url sums_url code expected_sha actual_sha
  mkdir -p "$ADDON_DIR"
  case "${TERMUX_APK_RELEASE:-F_DROID}" in
    GITHUB)
      local release_json selected
      release_json="$(curl -fsSL -m 30 "https://api.github.com/repos/termux/$repo/releases/latest")" || return 1
      selected="$(printf '%s' "$release_json" | python -c '
import json, sys
rel = json.load(sys.stdin)
if rel.get("draft") or rel.get("prerelease"):
    sys.exit(1)
assets = rel.get("assets") or []
apk = None
for a in assets:
    name = (a.get("name") or "").lower()
    if not name.endswith(".apk"):
        continue
    if "release" not in name:
        continue
    if "universal" in name or "apt-android-7" in name:
        apk = a.get("browser_download_url")
        if "universal" in name:
            break
if not apk:
    sys.exit(1)
sums = next((a.get("browser_download_url") for a in assets if a.get("name") == "checksums-sha256.txt"), "")
print(apk)
print(sums)
')" || return 1
      url="$(printf '%s\n' "$selected" | sed -n '1p')"
      sums_url="$(printf '%s\n' "$selected" | sed -n '2p')"
      [ -n "$url" ] || return 1
      [ -n "$sums_url" ] || sums_url="$(dirname "$url")/checksums-sha256.txt"
      out="$ADDON_DIR/$(basename "$url")"
      curl -fsSL -m 300 -o "$out" "$url" || { rm -f "$out"; return 1; }
      # Verify exact filename + SHA-256 against the release checksum file
      local sums_txt fname
      fname="$(basename "$out")"
      sums_txt="$(curl -fsSL -m 30 "$sums_url")" || { rm -f "$out"; return 1; }
      expected_sha="$(printf '%s\n' "$sums_txt" | python -c '
import sys
target = sys.argv[1]
for line in sys.stdin:
    parts = line.strip().split()
    if len(parts) >= 2:
        h, name = parts[0].lower(), parts[-1].lstrip("*")
        if name == target or name.endswith("/" + target):
            print(h)
            sys.exit(0)
sys.exit(1)
' "$fname")" || { err "No published SHA-256 entry for $fname"; rm -f "$out"; return 1; }
      actual_sha="$(sha256sum "$out" | cut -d' ' -f1 | tr 'A-F' 'a-f')"
      if [ -z "$expected_sha" ] || [ "$actual_sha" != "$expected_sha" ]; then
        err "Checksum mismatch for $fname"
        rm -f "$out"
        return 1
      fi
      ;;
    *)
      code="$(curl -fsSL -m 30 "https://f-droid.org/api/v1/packages/$pkg" \
        | python -c 'import json,sys; print(json.load(sys.stdin)["suggestedVersionCode"])')" || return 1
      local apk_name="${pkg}_${code}.apk"
      local idx_jar
      idx_jar="$(mktemp "${ADDON_DIR}/index-v1.XXXXXX.jar")"
      if ! curl -fsSL -m 90 -o "$idx_jar" "https://f-droid.org/repo/index-v1.jar"; then
        rm -f "$idx_jar"
        err "Couldn't download F-Droid index-v1.jar for $apk_name"
        return 1
      fi
      expected_sha="$(python -c '
import json, sys, zipfile
jar_path, pkg, apk_name = sys.argv[1], sys.argv[2], sys.argv[3]
with zipfile.ZipFile(jar_path, "r") as zf:
    with zf.open("index-v1.json") as fh:
        data = json.load(fh)
for entry in (data.get("packages") or {}).get(pkg) or []:
    if entry.get("apkName") == apk_name:
        h = (entry.get("hash") or "").lower()
        ht = (entry.get("hashType") or "sha256").lower()
        if ht == "sha256" and len(h) == 64:
            print(h)
            sys.exit(0)
sys.exit(1)
' "$idx_jar" "$pkg" "$apk_name")" || { rm -f "$idx_jar"; err "Couldn't verify F-Droid SHA-256 hash for $apk_name"; return 1; }
      rm -f "$idx_jar"
      out="$ADDON_DIR/$apk_name"
      curl -fsSL -m 300 -o "$out" "https://f-droid.org/repo/$apk_name" || { rm -f "$out"; return 1; }
      actual_sha="$(sha256sum "$out" | cut -d' ' -f1 | tr 'A-F' 'a-f')"
      if [ "$actual_sha" != "$expected_sha" ]; then
        err "F-Droid SHA-256 mismatch for $apk_name"
        rm -f "$out"
        return 1
      fi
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
  if ! ask_yes_no "Install $name ($why)? [y/N]" "N"; then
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
  warn "PREFIX does not look like Termux (${PREFIX:-unset}). Continuing anyway."
fi

# 2. System packages (non-interactive dpkg defaults prevent hangs under curl | bash)
log "Updating Termux packages and installing python + git + curl..."
export DEBIAN_FRONTEND=noninteractive
pkg update -y </dev/null
apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade </dev/null
pkg install -y python git curl </dev/null

# Enable Termux User Repository for prebuilt binary wheels/packages (e.g., pydantic-core)
if pkg install -y tur-repo </dev/null 2>/dev/null; then
  pkg update -y </dev/null
  pkg install -y python-pydantic-core </dev/null 2>/dev/null || true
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
TERMUX_FALLBACK_DEPS=("fastapi>=0.112.0" "uvicorn>=0.30.0" "pydantic>=2.7.0" "python-multipart>=0.0.13")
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
  pkg install -y rust binutils clang make pkg-config </dev/null
  export ANDROID_API_LEVEL
  ANDROID_API_LEVEL="$(getprop ro.build.version.sdk 2>/dev/null || echo 24)"
  if ! install_python_deps; then
    err "Python dependency install failed. Scroll up to the first 'Building wheel for <package>' error to see which package could not be built."
    exit 1
  fi
fi

describe_file() {
  "$VENV_PY" - "$1" <<'PY' 2>/dev/null || printf 'unknown size/date'
import datetime, os, sys
st = os.stat(sys.argv[1])
ts = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
mb = st.st_size / (1024 * 1024)
print(f"{mb:.2f} MB, modified {ts}")
PY
}

# 6. Guarded database import from Android Downloads
if NEWEST_DB="$(find_newest_db)"; then
  TARGET_DB="$APP_DIR/adaptrun.db"
  CANDIDATE_DESC="$(describe_file "$NEWEST_DB")"
  log "Found database in Downloads: $(basename "$NEWEST_DB") ($CANDIDATE_DESC)"
  SHOULD_IMPORT=0

  if [ ! -f "$TARGET_DB" ]; then
    SHOULD_IMPORT=1
  else
    EXISTING_DESC="$(describe_file "$TARGET_DB")"
    warn "Existing database found at $TARGET_DB ($EXISTING_DESC)."
    if [ -r /dev/tty ] && ask_yes_no "Overwrite existing database with $(basename "$NEWEST_DB") ($CANDIDATE_DESC)? [y/N]" "N"; then
      SHOULD_IMPORT=1
    else
      log "Keeping existing database untouched."
    fi
  fi

  if [ "$SHOULD_IMPORT" -eq 1 ]; then
    # Never swap the database underneath a running server
    [ -x "$HOME/stop-adaptrun.sh" ] && "$HOME/stop-adaptrun.sh" >/dev/null 2>&1 || true

    BACKUP_DIR="$APP_DIR/backups"
    mkdir -p "$BACKUP_DIR"
    if (cd "$APP_DIR" && "$VENV_PY" - "$NEWEST_DB" "$BACKUP_DIR" "$TARGET_DB" <<'PY'
import sys
from backend.database import restore_sqlite_from_path
src, bdir, dst = sys.argv[1], sys.argv[2], sys.argv[3]
restore_sqlite_from_path(src, bdir, db_path=dst, source_label="termux-downloads-import")
PY
    ); then
      log "Validated and imported $(basename "$NEWEST_DB") -> $TARGET_DB"
      IMPORTED_RENAMED="${NEWEST_DB}.imported-$(date +%Y%m%d-%H%M%S)"
      if mv "$NEWEST_DB" "$IMPORTED_RENAMED"; then
        log "Renamed imported file to $(basename "$IMPORTED_RENAMED") so it will not re-import."
      else
        IMPORTED_RENAMED=""
      fi
      if ask_yes_no "Delete $(basename "${IMPORTED_RENAMED:-$NEWEST_DB}") from your Downloads folder? [y/N]" "N"; then
        rm -f "${IMPORTED_RENAMED:-$NEWEST_DB}"
        log "Deleted copy from Downloads."
      fi
    else
      warn "Candidate database failed validation; leaving existing database untouched."
    fi
  fi
else
  log "No adaptrun-backup-*.db or adaptrun.db found in Downloads. Skipping DB import."
fi

# 7. Server-mode settings (preserving unknown keys in $SERVER_ENV) and start-on-boot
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
  ENV_TMP="$(mktemp "${SERVER_ENV}.tmp.XXXXXX")"
  "$VENV_PY" - "$SERVER_ENV" "$ENV_TMP" "$PORT" "$TOKEN" <<'PY'
import os, sys
src, dst, port, token = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
updates = {
    "ADAPTRUN_HOST": "0.0.0.0",
    "ADAPTRUN_PORT": port,
    "ADAPTRUN_AUTH_TOKEN": token,
}
seen = set()
lines = []
if os.path.exists(src):
    with open(src, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in line:
                key = line.split("=", 1)[0].strip()
                if key in updates:
                    lines.append(f"{key}={updates[key]}")
                    seen.add(key)
                    continue
            lines.append(line)
else:
    lines.extend([
        "# AdaptRun home-server settings (read by ~/run-adaptrun.sh). Keep this file private.",
        "# 0.0.0.0 = reachable from other devices on your Wi-Fi / Tailscale network.",
    ])
for key, val in updates.items():
    if key not in seen:
        if key == "ADAPTRUN_AUTH_TOKEN":
            lines.append("# Every device asks for this once. Change it here and restart to revoke old devices.")
        lines.append(f"{key}={val}")
with open(dst, "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
PY
  chmod 600 "$ENV_TMP"
  mv "$ENV_TMP" "$SERVER_ENV"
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
  if [ -x "$HOME/stop-adaptrun.sh" ]; then
    "$HOME/stop-adaptrun.sh" >/dev/null 2>&1 || true
  fi
  if [ -f "$SERVER_ENV" ] || [ -f "$BOOT_DIR/start-adaptrun" ]; then
    log "Switching off home-server mode (removing access token and start-on-boot script)."
    rm -f "$SERVER_ENV" "$BOOT_DIR/start-adaptrun"
  fi
fi

# 8. Install thin non-symlink launcher stubs in $HOME delegating to scripts/termux/
log "Creating launcher stubs in $HOME..."
chmod +x "$APP_DIR"/scripts/termux/*.sh

write_home_stub() {
  local name="$1"
  local stub_path="$HOME/$name"
  rm -f "$stub_path"
  {
    printf '#!/usr/bin/env bash\nset -euo pipefail\n'
    printf 'export APP_DIR=%q\n' "$APP_DIR"
    printf 'export DEFAULT_PORT=%q\n' "$PORT"
    printf 'export PID_FILE=%q\n' "$PID_FILE"
    printf 'export LOG_FILE=%q\n' "$LOG_FILE"
    printf 'export SERVER_ENV=%q\n' "$SERVER_ENV"
    printf 'exec bash "$APP_DIR/scripts/termux/%s" "$@"\n' "$name"
  } >"$stub_path"
  chmod +x "$stub_path"
}

write_home_stub "run-adaptrun.sh"
write_home_stub "stop-adaptrun.sh"
write_home_stub "update-adaptrun.sh"
write_home_stub "adaptrun-info.sh"

# 9. Create Termux:Widget home-screen shortcuts (thin non-symlink stubs)
log "Creating Termux:Widget shortcuts in $SHORTCUTS_DIR..."
mkdir -p "$SHORTCUTS_DIR"
chmod 700 "$SHORTCUTS_DIR"

rm -f "$SHORTCUTS_DIR/AdaptRun" "$SHORTCUTS_DIR/Stop-AdaptRun" "$SHORTCUTS_DIR/Update-AdaptRun" "$SHORTCUTS_DIR/AdaptRun-Info"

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
