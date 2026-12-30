#!/usr/bin/env bash
# Direct launcher for the optional OpenCode Agent GUI window.
set -euo pipefail

if systemctl --user list-unit-files krater.service >/dev/null 2>&1; then
    systemctl --user is-active --quiet krater.service || systemctl --user start krater.service
fi
if systemctl --user list-unit-files krater-opencode.service >/dev/null 2>&1; then
    if ! systemctl --user is-active --quiet krater-opencode.service; then
        systemctl --user start krater-opencode.service
        sleep 2
    fi
fi

PROFILE="$HOME/.config/krater/app-profile"
mkdir -p "$PROFILE"
for browser in brave-browser chromium chromium-browser google-chrome; do
    if command -v "$browser" >/dev/null 2>&1; then
        exec "$browser" --app=http://127.0.0.1:4096 --class=KraterAgent --user-data-dir="$PROFILE"
    fi
done
exec xdg-open "http://127.0.0.1:4096"
