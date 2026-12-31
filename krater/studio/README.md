# Krater Studio (Optional Linux Desktop App)

<p align="center">
  <img src="preview-v7.png" alt="Krater Studio — Obsidian Cockpit standalone desktop chatbox & local coding agent on Linux" width="760">
</p>

**Krater Studio** is an optional standalone desktop program for Krater on Linux Mint / Ubuntu. Core Krater does not depend on it and can always be used directly via `bash krater/start.sh` and `http://127.0.0.1:8085`.

## Features

- **Seamless dark-titlebar native window (`Obsidian Cockpit`):** Native GTK3 + WebKit2 desktop shell (`krater_window.py`) with an integrated `#0f121a` headerbar — falls back automatically to an app-mode Chromium/Brave window if WebKit2GTK is not installed.
- **Streaming local chatbox, PDF/Document chat & pinned KV cache:** Talks to your local Krater server with pinned per-session KV cache affinity (`X-Session-Conversations: 1`, reporting live `X% cached` hit rates), real-time `prompt_progress` prefill counters (`Reading prompt · X.XK / Y.YK tok`), live `tok/s`, `TTFT`, and `First Answer` latency, 3-level **Thinking Effort** (`High` / `Low` / `Off`), live **`Answer Now →`** steering (ends `<think>` mid-stream to write the answer immediately, and auto-recovers from repetitive thinking loops), grammar-constrained **JSON Mode**, custom **System Prompt & Sampling Temperature** drawer (`Params`), zero-flicker streaming code blocks (with **Copy** & **Save**), Markdown tables/checklists/colorized `diff` blocks, native `Ctrl+V` screenshot paste, drag-and-drop **images + PDF / text / code documents**, atomic disk persistence (`~/.config/krater/chats.json`), session pinning (`★`), search filter, inline rename, 1-click **Export Markdown**, and user message **Edit & Resend**.
- **Native Local Agent Mode (`Agent`) & Multi-Agent Pipeline (`Pipeline`):** Built-in autonomous coding agent with workspace-jailed tools (`list_files`, `search_files` with automatic regex-to-literal fallback, `read_file` with binary-file guard, `write_file`, whitespace/CRLF-tolerant `edit_file` & atomic `multi_edit_file`, live `update_plan` task checklist, interactive `ask_user` clarifying questions with clickable choices, `git_status`, `git_diff`, and `run_command` with kernel-level **Bubblewrap (`bwrap`) Linux sandboxing** and clean process-group timeout cleanup — plus opt-in `fetch_webpage` & `inspect_webpage` when `Web: On` is enabled). Includes an Antigravity-style **`N files changed +X -Y · Review`** unified diff modal with **1-click `Revert Edits`** checkpoints, live **Git branch/dirty pill**, **`@file` workspace autocomplete**, **`/slash` commands** (`/web`, `/snap`, `/plan`, `/review`, `/test`, `/commit`, `/learn`, `/compact`, `/clear`, `/help` or `Ctrl+/`), automatic workspace `AGENTS.md` loading, and **runaway-loop protection**. Choose your **Execution Policy** right from the composer bar (`Request Review`, `Auto`, `Turbo`). Under **`Params`**, switch from `Single Agent` to **`Plan → Build`** or **`Plan → Build → Review`** (each specialist runs in an isolated context with its own independent `Think` & `Temp` settings — indicated by **`Think: Per-Stage`** in the top bar — pauses after **Planner** at an interactive **Plan Review Gate** (`Review Plan: On`) so you can answer open questions or revise before **Builder** edits anything, plus automatic **Builder Autofix** if the Reviewer flags `NEEDS FIXES`).
- **In-App Live Benchmark Runner, Leaderboard & Model Pack Manager (`Hardware` tab):** Streams task-by-task speeds live from `krater/bench.py` (Quick or Full 25K), records runs to a local leaderboard, shows real-time VRAM residency (`Standby` with 1-click **Warm Load** vs `Loaded` with **Free VRAM**), and lets you install official `.basalt` packs (`qwen4`, `qwen4-uncensored`, `glimmer`, `mistral`) or reclaim leftover unspliced base downloads (~34–45 GB) in 1 click.
- **Opt-In Website Reader & Visual Headless Browser (`Web: Off` by default):** Disabled by default to stay 100% air-gapped. When toggled on (`Web: On` in `Params` or `Hardware`), point Qwen4 to any documentation page, GitHub URL, or local dev server (`http://localhost:3000`) via the composer **URL** button (`/web <url>` for clean Markdown or `/snap <url>` for a live `1280×860` visual screenshot + rendered DOM text), and Agent Mode gains `fetch_webpage` + `inspect_webpage` (feeding live rendered webpage screenshots directly into Qwen4's vision encoder using an in-memory `WebKit2.WebContext.new_ephemeral()` renderer — zero cookies/history/profile access, with SSRF & redirect blocks protecting internal Krater ports and link-local addresses).
- **Opt-In Local Web Search (SearXNG):** Disabled by default to stay 100% air-gapped; when enabled, adds a `web_search` tool (max 5 snippets/call) strictly restricted to a local loopback SearXNG URL (`127.0.0.1` / `localhost`).
- **Live AMD GPU hardware telemetry & status bar:** Shows real-time VRAM usage, GPU edge & hotspot temperature, live power draw (Watts), GPU core clock & utilization, active power profile (`COMPUTE`), CPU scaling governor, and a 1-click **Free VRAM** button to unload the model immediately before launching a game.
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

## Security & Privacy Isolation

- **Loopback-only binding:** Krater (`127.0.0.1:8085`), Krater Studio (`127.0.0.1:8090`), and OpenCode (`127.0.0.1:4096`) bind strictly to `127.0.0.1` and are unreachable from your LAN.
- **Air-gapped by default & isolated ephemeral web rendering:** `studio_app.py` and `krater_window.py` never contact external servers unless you explicitly enable `Web: On`, never load remote fonts/CDNs, and never read data from any other AI tool or your personal browser profile (`Web: On` renders pages in a zero-disk `WebKit2.WebContext.new_ephemeral()` context or disposable temp folder and blocks `file://`, link-local metadata IPs, and Krater's own admin ports `:8085`/`:8090`/`:4096`). `krater_window.py` enforces a WebKit2 navigation policy locked strictly to `http://127.0.0.1:8090`.
- **OpenCode locked to local-only:** When `--with-opencode` is used, `krater-opencode.service` explicitly sets `OPENCODE_DISABLE_CLAUDE_CODE=1`, `OPENCODE_DISABLE_CLAUDE_CODE_PROMPT=1`, `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1`, `OPENCODE_DISABLE_MODELS_FETCH=1`, `OPENCODE_DISABLE_FREE_MODELS=1`, and `OPENCODE_DISABLE_AUTOUPDATE=1`, and `opencode.json` sets `"enabled_providers": ["krater"]`, `"autoupdate": false`, and `"share": "disabled"`.
- **CSRF & Origin protection:** `studio_app.py` generates a cryptographic per-boot token (`X-Krater-Token`) and validates `Origin`, blocking cross-site requests from external web pages visited in your regular browser.
- **Credential isolation:** OpenCode's generated server password is stored in `~/.config/krater/opencode.env` (`0600` permissions) and is never exposed on `GET` endpoints.
- **Strict CSP & payload limits:** Enforces `Content-Security-Policy`, `X-Frame-Options: DENY`, `nosniff`, and a 32 MiB request cap.

---

## Uninstalling Krater Studio

Removes the user systemd services, Application Menu entries, Desktop shortcut, and icons while leaving your core Krater build, `.rocm`, models, and conversation caches untouched:

```bash
bash krater/studio/uninstall_studio.sh
```

## Credits

In-app benchmark leaderboard, automatic runaway agent-loop protection, and opt-in local SearXNG web search were inspired by [**RDNA4 Lab**](https://github.com/parth-thakre/rdna4-lab) by **parth-thakre**. Multi-level Thinking Effort (`High` / `Low` / `Off`), `First Answer` latency tracking, and thinking-loop detection were inspired by [**Wizza Engine**](https://github.com/siriwiz/wizza-engine) by **siriwiz**.
