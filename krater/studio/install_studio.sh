#!/usr/bin/env bash
# Optional installer for Krater Studio (standalone dark-titlebar desktop chatbox, AMD GPU HUD,
# systemd --user background services, and optional OpenCode coding agent integration).
#
#   bash krater/studio/install_studio.sh [--with-opencode] [--no-desktop-shortcut]
set -euo pipefail

STUDIO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KRATER_DIR="$(cd "$STUDIO_DIR/.." && pwd)"
REPO="$(cd "$KRATER_DIR/.." && pwd)"
WITH_OPENCODE=0
DESKTOP_SHORTCUT=1

while [[ $# -gt 0 ]]; do
    case "$1" in
        --with-opencode)       WITH_OPENCODE=1; shift ;;
        --no-desktop-shortcut) DESKTOP_SHORTCUT=0; shift ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

if [[ ! -x "$REPO/bin/basalt" ]]; then
    echo "Warning: $REPO/bin/basalt is not built yet. Run 'bash krater/install.sh' first." >&2
fi

chmod +x "$STUDIO_DIR/studio_app.py" "$STUDIO_DIR/krater_window.py" "$STUDIO_DIR/launch_studio.sh" "$STUDIO_DIR/launch_agent.sh"

# 1. Optional OpenCode install & configuration
OPENCODE_BIN="$(command -v opencode || true)"
if [[ -z "$OPENCODE_BIN" && -x "$HOME/.opencode/bin/opencode" ]]; then
    OPENCODE_BIN="$HOME/.opencode/bin/opencode"
fi

if [[ "$WITH_OPENCODE" -eq 1 && -z "$OPENCODE_BIN" ]]; then
    echo "== Installing OpenCode CLI"
    curl -fsSL https://opencode.ai/install | bash
    OPENCODE_BIN="$HOME/.opencode/bin/opencode"
fi

# 2. Install icon (SVG + 256x256 PNG if a renderer is available)
ICON_SVG_DEST="$HOME/.local/share/icons/hicolor/scalable/apps/krater-studio-hex.svg"
ICON_PNG_DEST="$HOME/.local/share/icons/hicolor/256x256/apps/krater-studio-hex.png"
mkdir -p "$(dirname "$ICON_SVG_DEST")" "$(dirname "$ICON_PNG_DEST")"
cp "$STUDIO_DIR/icon.svg" "$ICON_SVG_DEST"

ICON_REF="$ICON_SVG_DEST"
if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w 256 -h 256 "$STUDIO_DIR/icon.svg" -o "$ICON_PNG_DEST" && ICON_REF="$ICON_PNG_DEST"
else
    for browser in brave-browser chromium chromium-browser google-chrome; do
        if command -v "$browser" >/dev/null 2>&1; then
            python3 - "$STUDIO_DIR/icon.svg" "$ICON_PNG_DEST" "$browser" <<'PY' && ICON_REF="$ICON_PNG_DEST" || true
import subprocess, sys, tempfile
from pathlib import Path
svg = Path(sys.argv[1]).read_text(encoding="utf-8").replace('viewBox="0 0 128 128"', 'width="256" height="256" viewBox="0 0 128 128"')
with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
    f.write(f'<!doctype html><html><body style="margin:0;background:transparent;width:256px;height:256px;overflow:hidden">{svg}</body></html>')
    tmp = f.name
try:
    subprocess.run([sys.argv[3], "--headless=new", "--disable-gpu", "--no-sandbox",
                    "--default-background-color=00000000", "--window-size=256,256",
                    f"--screenshot={sys.argv[2]}", f"file://{tmp}"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
finally:
    Path(tmp).unlink(missing_ok=True)
PY
            break
        fi
    done
fi
[[ -f "$ICON_PNG_DEST" ]] && ICON_REF="$ICON_PNG_DEST"

# 3. systemd --user services
SYSTEMD_USER_DIR="$HOME/.config/systemd/user"
mkdir -p "$SYSTEMD_USER_DIR"

cat > "$SYSTEMD_USER_DIR/krater.service" <<EOF
[Unit]
Description=Krater Local LLM Inference Server (RX 7900 XTX)
After=network.target

[Service]
Type=simple
WorkingDirectory="$REPO"
ExecStart=/usr/bin/env bash "$KRATER_DIR/start.sh"
ExecStop=/usr/bin/env bash "$KRATER_DIR/stop.sh"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

cat > "$SYSTEMD_USER_DIR/krater-studio.service" <<EOF
[Unit]
Description=Krater Studio Standalone Chatbox & Hardware HUD (127.0.0.1:8090)
After=network.target krater.service
Wants=krater.service

[Service]
Type=simple
WorkingDirectory="$REPO"
ExecStart=/usr/bin/python3 "$STUDIO_DIR/studio_app.py"
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
EOF

UNITS_TO_ENABLE=("krater.service" "krater-studio.service")

if [[ -n "$OPENCODE_BIN" && -x "$OPENCODE_BIN" ]]; then
    mkdir -p "$HOME/.config/krater" "$HOME/.config/opencode"
    chmod 700 "$HOME/.config/krater"
    if [[ ! -f "$HOME/.config/krater/opencode.env" ]]; then
        python3 -c 'import secrets; print(f"OPENCODE_SERVER_PASSWORD={secrets.token_urlsafe(18)}")' > "$HOME/.config/krater/opencode.env"
        chmod 600 "$HOME/.config/krater/opencode.env"
    fi
    if [[ ! -f "$HOME/.config/opencode/opencode.json" ]]; then
        cat > "$HOME/.config/opencode/opencode.json" <<'EOF'
{
  "$schema": "https://opencode.ai/config.json",
  "model": "krater/qwen4-128k",
  "enabled_providers": ["krater"],
  "autoupdate": false,
  "share": "disabled",
  "providers": {
    "krater": {
      "name": "Krater (Local RX 7900 XTX)",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8085/v1",
        "apiKey": "krater-local"
      },
      "models": {
        "qwen4-128k": {
          "name": "Qwen4-35B-A3B (128K, INT8 KV)",
          "limit": { "context": 131072, "output": 32768 }
        },
        "qwen4-256k": {
          "name": "Qwen4-35B-A3B (256K, NVFP4 KV)",
          "limit": { "context": 262144, "output": 32768 }
        },
        "qwen4-128k-busy": {
          "name": "Qwen4-35B-A3B (128K, Desktop Reserve)",
          "limit": { "context": 131072, "output": 32768 }
        }
      }
    }
  }
}
EOF
    fi
    cat > "$SYSTEMD_USER_DIR/krater-opencode.service" <<EOF
[Unit]
Description=OpenCode Local Coding Agent Web Server (isolated to local Krater)
After=network.target krater.service
Wants=krater.service

[Service]
Type=simple
WorkingDirectory="$HOME"
Environment="PATH=$(dirname "$OPENCODE_BIN"):/usr/local/bin:/usr/bin:/bin"
Environment=OPENCODE_DISABLE_CLAUDE_CODE=1
Environment=OPENCODE_DISABLE_CLAUDE_CODE_PROMPT=1
Environment=OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1
Environment=OPENCODE_DISABLE_MODELS_FETCH=1
Environment=OPENCODE_DISABLE_FREE_MODELS=1
Environment=OPENCODE_DISABLE_AUTOUPDATE=1
EnvironmentFile="$HOME/.config/krater/opencode.env"
ExecStart="$OPENCODE_BIN" serve --hostname 127.0.0.1 --port 4096
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
    UNITS_TO_ENABLE+=("krater-opencode.service")
fi

systemctl --user daemon-reload
if [[ -f "$KRATER_DIR/config.json" ]]; then
    systemctl --user enable --now "${UNITS_TO_ENABLE[@]}"
    systemctl --user restart krater-studio.service
else
    systemctl --user enable "${UNITS_TO_ENABLE[@]}"
    echo "Note: Run '.venv/bin/python krater/models.py qwen4' before starting krater.service."
fi

# 4. Application Menu & Desktop launchers
APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"

cat > "$APPS_DIR/krater-studio.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Krater Studio
Comment=Standalone Local LLM Chatbox, Coding Agent & AMD GPU HUD
Exec=/usr/bin/env bash "$STUDIO_DIR/launch_studio.sh"
Icon=$ICON_REF
Terminal=false
Categories=Development;Utility;
StartupWMClass=KraterStudio
EOF
chmod +x "$APPS_DIR/krater-studio.desktop"

if [[ -n "$OPENCODE_BIN" && -x "$OPENCODE_BIN" ]]; then
    cat > "$APPS_DIR/krater-agent.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Krater Coding Agent
Comment=Launch Local OpenCode Coding Agent Window
Exec=/usr/bin/env bash "$STUDIO_DIR/launch_agent.sh"
Icon=$ICON_REF
Terminal=false
Categories=Development;IDE;
StartupWMClass=KraterAgent
EOF
    chmod +x "$APPS_DIR/krater-agent.desktop"
fi

if [[ "$DESKTOP_SHORTCUT" -eq 1 && -d "$HOME/Desktop" ]]; then
    cp "$APPS_DIR/krater-studio.desktop" "$HOME/Desktop/Krater Studio.desktop"
    chmod +x "$HOME/Desktop/Krater Studio.desktop"
fi

update-desktop-database "$APPS_DIR" 2>/dev/null || true
gtk-update-icon-cache -f "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

echo ""
echo "Krater Studio installed! Launch it from your Application Menu or Desktop ('Krater Studio')."
