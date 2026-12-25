#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${ADAPTRUN_PORT:-8000}"
chmod +x "$APP_DIR/gui-update.sh" "$APP_DIR/update.sh"

# Escape a path for use inside double quotes in a freedesktop.org Exec= entry.
escape_desktop_exec() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//\`/\\\`}"
  s="${s//\$/\\\$}"
  s="${s//%/%%}"
  printf '%s' "$s"
}

ESCAPED_GUI_UPDATE="$(escape_desktop_exec "$APP_DIR/gui-update.sh")"

LAUNCH_DESKTOP="[Desktop Entry]
Version=1.0
Type=Application
Name=AdaptRun Engine
Comment=Open AdaptRun Adaptive Running Dashboard
Exec=xdg-open http://localhost:${PORT}
Icon=utilities-system-monitor
Terminal=false
Categories=Sports;Utility;
"

UPDATE_DESKTOP="[Desktop Entry]
Version=1.0
Type=Application
Name=Update AdaptRun
Comment=Pull latest AdaptRun from Git and restart Docker
Exec=\"${ESCAPED_GUI_UPDATE}\"
Icon=system-software-update
Terminal=false
Categories=System;Utility;
"

mkdir -p "$HOME/.local/share/applications"
printf "%s" "$LAUNCH_DESKTOP" > "$HOME/.local/share/applications/adaptrun.desktop"
printf "%s" "$UPDATE_DESKTOP" > "$HOME/.local/share/applications/adaptrun-update.desktop"
chmod +x "$HOME/.local/share/applications/adaptrun.desktop" "$HOME/.local/share/applications/adaptrun-update.desktop"

if [[ -d "$HOME/Desktop" ]]; then
  cp "$HOME/.local/share/applications/adaptrun.desktop" "$HOME/Desktop/AdaptRun.desktop"
  cp "$HOME/.local/share/applications/adaptrun-update.desktop" "$HOME/Desktop/Update-AdaptRun.desktop"
  chmod +x "$HOME/Desktop/AdaptRun.desktop" "$HOME/Desktop/Update-AdaptRun.desktop"
fi

echo "Shortcuts installed in Applications menu and Desktop (if present)."
