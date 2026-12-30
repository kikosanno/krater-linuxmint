#!/usr/bin/env bash
# Launches the native dark-titlebar Krater Studio desktop program.
set -euo pipefail

STUDIO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${KRATER_STUDIO_PORT:-8090}"

for svc in krater.service krater-studio.service; do
    if systemctl --user list-unit-files "$svc" >/dev/null 2>&1; then
        if ! systemctl --user is-active --quiet "$svc"; then
            systemctl --user start "$svc"
        fi
    fi
done

if systemctl --user list-unit-files krater-opencode.service >/dev/null 2>&1; then
    if ! systemctl --user is-active --quiet krater-opencode.service; then
        systemctl --user start krater-opencode.service || true
    fi
fi

for _ in {1..20}; do
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/healthz', timeout=1)" >/dev/null 2>&1; then
        break
    fi
    sleep 0.25
done

if python3 -c "import gi; gi.require_version('Gtk','3.0'); gi.require_version('WebKit2','4.1')" >/dev/null 2>&1; then
    exec /usr/bin/python3 "$STUDIO_DIR/krater_window.py"
fi

for browser in brave-browser chromium chromium-browser google-chrome; do
    if command -v "$browser" >/dev/null 2>&1; then
        PROFILE="$HOME/.config/krater/studio-profile"
        mkdir -p "$PROFILE"
        exec "$browser" --app="http://127.0.0.1:${PORT}" --class=KraterStudio --user-data-dir="$PROFILE"
    fi
done

exec xdg-open "http://127.0.0.1:${PORT}"
