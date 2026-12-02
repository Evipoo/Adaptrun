#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
chmod +x "$APP_DIR/gui-update.sh" "$APP_DIR/update.sh"

LAUNCH_DESKTOP="[Desktop Entry]
Version=1.0
Type=Application
Name=AdaptRun Engine
Comment=Open AdaptRun Adaptive Running Dashboard
Exec=xdg-open http://localhost:8000
Icon=utilities-system-monitor
Terminal=false
Categories=Sports;Utility;
"

UPDATE_DESKTOP="[Desktop Entry]
Version=1.0
Type=Application
Name=Update AdaptRun
Comment=Select a new AdaptRun ZIP to update and restart Docker
Exec="$APP_DIR/gui-update.sh"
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
