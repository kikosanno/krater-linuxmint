#!/usr/bin/env bash
# Uninstalls the optional Krater Studio desktop integration and systemd --user services.
# Core Krater engine, models, and conversations are kept untouched.
set -euo pipefail

for svc in krater-studio.service krater-opencode.service krater.service; do
    systemctl --user disable --now "$svc" 2>/dev/null || true
    rm -f "$HOME/.config/systemd/user/$svc"
done
systemctl --user daemon-reload 2>/dev/null || true

rm -f "$HOME/.local/share/applications/krater-studio.desktop" \
      "$HOME/.local/share/applications/krater-agent.desktop" \
      "$HOME/Desktop/Krater Studio.desktop" \
      "$HOME/.local/share/icons/hicolor/scalable/apps/krater-studio-hex.svg" \
      "$HOME/.local/share/icons/hicolor/256x256/apps/krater-studio-hex.png"

update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
echo "Krater Studio desktop integration and user services removed. Core Krater files untouched."
