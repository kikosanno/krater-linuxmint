# Krater Studio (Optional Linux Desktop App)

**Krater Studio** is an optional standalone desktop program for Krater on Linux Mint / Ubuntu. Core Krater does not depend on it and can always be used directly via `bash krater/start.sh` and `http://127.0.0.1:8085`.

## Features

- **Seamless dark-titlebar native window (`Obsidian Cockpit`):** Native GTK3 + WebKit2 desktop shell (`krater_window.py`) with an integrated `#0f121a` headerbar — falls back automatically to an app-mode Chromium/Brave window if WebKit2GTK is not installed.
- **Streaming local chatbox:** Talks to your local Krater server with live `tok/s` & TTFT counters, collapsible **Thinking** blocks, one-click code copy, multimodal image paste/upload (`Ctrl+V` or file picker), and preset switching (`qwen4-128k`, `qwen4-256k`, `qwen4-128k-busy`).
- **Live AMD GPU hardware status bar:** Shows real-time VRAM usage, GPU temperature, active power profile (`COMPUTE`), CPU scaling governor, and a 1-click **Free VRAM** button to unload the model immediately before launching a game.
- **Auto-starting `systemd --user` services:** Manages `krater.service` (uses **0 GB VRAM while idle** thanks to `lazy: true` and `idle-unload: 600`) and `krater-studio.service` automatically on login.
- **Optional [OpenCode](https://opencode.ai) local coding agent integration:** Pass `--with-opencode` to install and pre-configure OpenCode against your local Krater server for autonomous multi-file edits, inline diffs, and shell execution.

---

## Installation (After Setting Up Core Krater)

First complete [Part 1 — Core Krater Setup](../SETUP_LINUX.md) (`bash krater/install.sh` and `.venv/bin/python krater/models.py qwen4`).

### 1. Install Native Window Dependencies (Recommended)

```bash
sudo apt update
sudo apt install -y python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1
```

### 2. Run the Krater Studio Installer

```bash
# Standalone Krater Studio chatbox + user services + Application Menu / Desktop shortcut
bash krater/studio/install_studio.sh

# Or include OpenCode local coding agent installation & configuration:
bash krater/studio/install_studio.sh --with-opencode
```

Options:
- `--with-opencode` — installs OpenCode (`~/.opencode/bin/opencode`) if not already present, writes `~/.config/opencode/opencode.json` pointing to `http://127.0.0.1:8085/v1` (`krater/qwen4-128k`), generates a random local auth password in `~/.config/krater/opencode.env` (`chmod 600`), and enables `krater-opencode.service`.
- `--no-desktop-shortcut` — installs only into the Application Menu (`~/.local/share/applications`) without adding an icon on `~/Desktop`.

Launch **Krater Studio** anytime from your Linux Mint / Ubuntu Application Menu or Desktop icon.

---

## Security Design

- **Loopback-only binding:** Both Krater (`127.0.0.1:8085`), Krater Studio (`127.0.0.1:8090`), and OpenCode (`127.0.0.1:4096`) bind strictly to `127.0.0.1` and are unreachable from your LAN.
- **CSRF & Origin protection:** `studio_app.py` generates a cryptographic per-boot token (`X-Krater-Token`) and validates `Origin`, blocking cross-site requests from external web pages visited in your regular browser.
- **Credential isolation:** OpenCode's generated server password is stored in `~/.config/krater/opencode.env` (`0600` permissions) and is never exposed on `GET` endpoints.
- **Strict CSP & payload limits:** Enforces `Content-Security-Policy`, `X-Frame-Options: DENY`, `nosniff`, and a 32 MiB request cap.

---

## Uninstalling Krater Studio

Removes the user systemd services, Application Menu entries, Desktop shortcut, and icons while leaving your core Krater build, `.rocm`, models, and conversation caches untouched:

```bash
bash krater/studio/uninstall_studio.sh
```
