# Krater (Linux & Windows)

<p>
  <img src="https://img.shields.io/badge/GPU-RX%207900%20XTX-ED1C24?logo=amd" alt="GPU: RX 7900 XTX">
  <img src="https://img.shields.io/badge/OS-Linux%20Mint%20%7C%20Ubuntu%20%7C%20Windows%2011-333333?logo=linux" alt="OS: Linux | Windows 11">
  <img src="https://img.shields.io/badge/ROCm-7.10.0-555555" alt="ROCm 7.10.0">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License: MIT"></a>
</p>

Linux Mint / Ubuntu adaptation of [**Krater**](https://github.com/syntstar/krater) — a local inference engine and OpenAI/Anthropic-compatible server for large language models optimized for the **AMD Radeon RX 7900 XTX (`gfx1100`)**. It runs **Qwen4-35B-A3B**, **Mistral 5 Nano 95B**, and **Muse Glimmer 1.5 30B** with 4-bit weights, speculative decoding, image input, and up to 256K context.

All core RDNA 3 (`gfx1100`) HIP/WMMA kernel optimizations, drafter merges, and engine patches are the work of [**syntstar/krater**](https://github.com/syntstar/krater), forked from [**Caldera**](https://github.com/yassinsolim/caldera) (the AMD HIP port of [**Basalt**](https://github.com/jesdga95/basalt)).

### What This Linux Revision Adds

- **Zero-root Linux setup & build pipeline (`krater/*.sh`):** Installs AMD's official Linux x86_64 ROCm 7.10.0 `gfx110X-dgpu` wheels self-contained inside `.rocm`, sets RPATHs automatically, and builds natively with `-march=native` without touching system packages.
- **Linux ROCm hardware tuning (`krater/apply_system_tuning.sh`):** Optional one-command boot-time helper that switches the RX 7900 XTX to the `COMPUTE` power profile, sets the CPU governor to `performance`, and applies a safe 16 GiB `memlock` cap for pinned conversation caches.
- **Optional standalone desktop app — [Krater Studio](krater/studio/README.md):** Lightweight, zero-dependency dark-titlebar Linux desktop chatbox & Native Local Coding Agent (`Obsidian Cockpit`) with disk-backed conversation & image history, opt-in Website Reader & isolated Visual Browser (`fetch_webpage`, `inspect_webpage`, `/web`, `/snap`), colorized inline `+`/`-` file-edit diffs, streaming token speed & TTFT telemetry, GPU power/clock/VRAM HUD, live benchmark runner & leaderboard, 1-click VRAM unload, `systemd --user` auto-start services, and optional [OpenCode](https://opencode.ai) integration.

---

## Benchmarks

Single request at a time, 128K context (`qwen4-128k`), ~25.5K-token prompt prefill test (`krater/bench.py`):

| Platform | Hardware | Writing Avg (tok/s) | File Edit / JSON (tok/s) | Prompt Read (tok/s) | TTFT (~25.5K tok) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| **Linux Mint 27** *(this repo)* | RX 7900 XTX + Ryzen 7 5800X3D + 64 GB DDR4 | **360 – 366** | **738 / 466** | **7,449** | **3.43 s** |
| **Windows 11** *(upstream Krater)* | RX 7900 XTX + Ryzen 7 9800X3D + 64 GB DDR5-6400 | **370** | **756 / 421** | **7,250** | **3.70 s** |
| **Windows 11** *(llama.cpp)* | RX 7900 XTX + Ryzen 7 9800X3D + 64 GB DDR5-6400 | 145 | 219 / 169 | 3,077 | 8.70 s |

See [upstream benchmarks](docs/krater/benchmarks.md) for full task breakdowns, Mistral 5 Nano (160 tok/s) and Muse Glimmer (108 tok/s) figures, and quantization notes.

---

## Part 1 — Core Krater Setup on Linux (From Scratch)

Tested on **Linux Mint 27 / Ubuntu 24.04+** with an **AMD Radeon RX 7900 XTX (24 GB)** and 64 GB system RAM. See [krater/SETUP_LINUX.md](krater/SETUP_LINUX.md) for full details and troubleshooting.

### 1. System Prerequisites

Install the basic build tools (`cmake`, `ninja`, `git`, `python3`, and `python3-venv`). No system-wide ROCm installation is required — the Linux kernel's built-in `amdgpu` driver (`/dev/kfd` and `/dev/dri`) is sufficient:

```bash
sudo apt update
sudo apt install -y git cmake ninja-build build-essential python3 python3-venv python3-pip curl
```

Verify that your user can access `/dev/kfd` (on Ubuntu/Linux Mint desktop sessions this is granted automatically via seat ACLs; if not, run `sudo usermod -aG render,video "$USER"` and log back in).

### 2. Clone & Build Krater

Everything installs inside the repository folder (`.rocm` ~9 GB, `.venv`, `build`, `bin`):

```bash
git clone https://github.com/kikosanno/krater-linuxmint.git
cd krater-linuxmint

# Download ROCm 7.10.0 Linux wheels into .rocm, install Python packages into .venv, and compile bin/basalt
bash krater/install.sh
```

### 3. Download & Prepare a Model

```bash
# Default: Qwen4-35B-A3B NVFP4 + merged 3-model DFlash 2 speculative drafter (~70 GB peak during splice, ~35 GB after cleanup)
.venv/bin/python krater/models.py qwen4

# Optional: reclaim ~34 GB once Qwen4-35B-A3B-NVFP4-krater.basalt is created
rm -f models/Qwen4-35B-A3B-NVFP4.basalt
```

Other supported packs (`mistral`, `glimmer`, `qwen4-uncensored`) can be added anytime — see [Models](#models) below.

### 4. Optional Hardware Tuning (Recommended)

Switches the RX 7900 XTX from `BOOTUP_DEFAULT` to the `COMPUTE` power profile at boot, sets the CPU governor to `performance`, and configures a safe **16 GiB `memlock` cap** so conversation caches can pin RAM without warnings:

```bash
sudo bash krater/apply_system_tuning.sh
# Log out and back in (or reboot) once for the 16 GiB memlock limit to apply
```

*(Safe for gaming and daily desktop use—see [Gaming & Everyday Desktop Impact](krater/SETUP_LINUX.md#gaming--everyday-desktop-impact) for details and revert commands.)*

### 5. Start, Verify & Stop

```bash
# Start the OpenAI + Anthropic compatible server on http://127.0.0.1:8085
bash krater/start.sh

# In a second terminal, run the benchmark + 25K-token needle-in-a-haystack verification
.venv/bin/python krater/bench.py qwen4-128k

# Stop gracefully (flushes open conversation caches to disk first)
bash krater/stop.sh
```

---

## Part 2 — Optional: Krater Studio Desktop App & OpenCode Agent

**Krater Studio** is completely optional. Core Krater works standalone via `bash krater/start.sh` and its built-in web UI at `http://127.0.0.1:8085` or any OpenAI/Anthropic API client.

<p align="center">
  <img src="krater/studio/preview-v7.png" alt="Krater Studio — Obsidian Cockpit standalone desktop chatbox & local coding agent on Linux" width="760">
</p>

If you want a native dark-titlebar Linux desktop program (`Obsidian Cockpit`) with auto-starting `systemd --user` background services, live RX 7900 XTX VRAM/temperature status bar, 1-click **Free VRAM** button (great before gaming), and optional **OpenCode** local coding agent integration:

```bash
# Optional GTK/WebKit window dependencies on Linux Mint / Ubuntu (falls back to app-mode browser if omitted)
sudo apt install -y python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1

# Install Krater Studio + user services + Application Menu / Desktop launcher
bash krater/studio/install_studio.sh

# Or also install & pre-configure OpenCode (100% open-source local coding agent wired to Krater):
bash krater/studio/install_studio.sh --with-opencode
```

To remove Krater Studio and its user services later without touching your core Krater build or models:

```bash
bash krater/studio/uninstall_studio.sh
```

See [krater/studio/README.md](krater/studio/README.md) for full details and security notes.

---

## Windows Setup

The original Windows 11 PowerShell workflow (`krater\install.ps1`, `krater\start.ps1`, `krater\stop.ps1`) remains intact — see [krater/SETUP.md](krater/SETUP.md).

---

## Models

| Model | `models.py` name | Presets | Pack | Disk space | License |
| --- | --- | --- | --- | ---: | --- |
| Qwen4-35B-A3B | `qwen4` | `qwen4-128k`, `qwen4-256k`, `qwen4-128k-busy` | [NVFP4](https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt) | 35 GB | Apache-2.0 |
| Mistral 5 Nano 95B-A7B | `mistral` | `mistral5-nano-128k`, `mistral5-nano-256k` | [MXFP4](https://huggingface.co/jesdga/Mistral-5-Nano-Basalt) | 60 GB | [Mistral 5 Ecosystem](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview/blob/main/LICENSE.md) |
| Muse Glimmer 1.5 30B Heretic (uncensored) | `glimmer` | `glimmer-128k`, `glimmer-256k` | [NVFP4](https://huggingface.co/L3Digital/Muse-Glimmer-1.5-30B-Heretic-NVFP4-Basalt) | 20 GB | Apache-2.0 |
| Qwen4-35B-A3B Heretic v3 (uncensored) | `qwen4-uncensored` | `qwen4-uncensored-128k`, `qwen4-uncensored-256k` | [NVFP4](https://huggingface.co/Delamain21/Qwen4-35B-A3B-Uncensored-Heretic-v3-NVFP4-Basalt) | 45 GB | Apache-2.0 |

All models support image input. The Qwen4 models temporarily need twice the listed disk space during setup while splicing the merged drafter.

### Optional: `qwen4-uncensored` (Qwen4-35B-A3B Heretic v3)

If stock `qwen4` triggers false-positive refusals on benign local work (such as offline single-player game modding, defensive security research on your own machines, or creative writing), Krater supports the Apache-2.0 **Qwen4-35B-A3B Heretic v3** pack with the same DFlash 2 speculative drafter:

```bash
# Requires ~90 GB free disk space temporarily during splicing (~45 GB final after cleanup)
.venv/bin/python krater/models.py qwen4-uncensored
rm -f models/Qwen4-35B-A3B-Uncensored-Heretic-v3-NVFP4.basalt
```

Restart Krater (`bash krater/stop.sh && bash krater/start.sh` or `systemctl --user restart krater.service`) and `qwen4-uncensored-128k` / `qwen4-uncensored-256k` will appear automatically in `/v1/models` and Krater Studio.

> [!WARNING]
> **Risks & Responsibilities when using `qwen4-uncensored`:**
> - **Reduced safety guardrails:** This variant has refusal behaviors largely removed and will comply with prompts that stock `qwen4` refuses, including potentially offensive, inaccurate, or hazardous outputs if prompted.
> - **Higher risk in Agent Mode:** When paired with Krater Studio's Native Agent Mode (`run_command`, `write_file`, `edit_file`) or OpenCode, an uncensored model will **not** refuse risky or destructive shell commands. Always keep backups / git commits and review changes carefully.
> - **User responsibility:** You are solely responsible for how you run local models and for complying with all applicable laws and platform terms. Do not use it to build malware, exploit systems you do not own, or cheat in online multiplayer games.

---

## API

Use any OpenAI-compatible client with base URL `http://127.0.0.1:8085/v1`, any API key, and a preset name as the model:

```bash
curl http://127.0.0.1:8085/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "qwen4-128k", "messages": [{"role": "user", "content": "Hello!"}]}'
```

The Anthropic Messages API is also served at `http://127.0.0.1:8085/v1/messages`.

---

## Documentation

| Guide | Description |
| --- | --- |
| [Linux Setup Guide](krater/SETUP_LINUX.md) | Full Linux Mint / Ubuntu installation, tuning, and troubleshooting |
| [Krater Studio Guide](krater/studio/README.md) | Optional standalone desktop app, `systemd --user` services, and OpenCode integration |
| [Windows Setup Guide](krater/SETUP.md) | Original Windows 11 PowerShell setup guide |
| [Benchmarks](docs/krater/benchmarks.md) | Method, formats, and detailed upstream results |
| [Changes from Caldera](docs/krater/changes.md) | Upstream Krater RDNA 3 optimizations, fixes, and known issues |

---

## Credits

- [**Krater**](https://github.com/syntstar/krater) by **syntstar** (MIT): Native RDNA 3 (`gfx1100`) WMMA kernels, dispatch fusion, merged DFlash 2 & MTP/EAGLE-3 drafter pipelines, hybrid GPU+CPU expert execution, and benchmarks
- [**Caldera**](https://github.com/yassinsolim/caldera) by **yassinsolim** (MIT): AMD HIP/ROCm port and RDNA kernels
- [**Basalt**](https://github.com/jesdga95/basalt) by **jesdga95** (MIT): Core inference engine, OpenAI/Anthropic server, `.basalt` pack format, and model packs
- [**Strata**](https://github.com/Niko1221/Strata) (MIT), [**Infernix**](https://github.com/Wallawalla47/Infernix) (Apache-2.0), [**NInfer**](https://github.com/Neroued/ninfer) (Apache-2.0), [**ggml and llama.cpp**](https://github.com/ggml-org/llama.cpp) (MIT): Code and kernels used by Basalt
- [**spark.cu**](https://github.com/andginja/spark.cu) (MIT): EAGLE-3 drafter for Mistral 5 Nano
- [**Valinor**](https://github.com/chaples55/Avalon-TP) (MIT): Column layout for Mistral 5 Nano's expert matrices
- **DFlash 2 drafters** by [dari-ai](https://huggingface.co/dari-ai/Qwen4-35B-A3B-DFlash2-Agent), [quant-mind](https://huggingface.co/quant-mind/Qwen4-35B-A3B-Dflash2-Uncensored-Agent), and [omkardamame](https://huggingface.co/omkardamame/Qwen4-35B-A3B-DFlash2-v3)
- **Model packs** by [jesdga](https://huggingface.co/jesdga), [L3Digital](https://huggingface.co/L3Digital), and [Delamain21](https://huggingface.co/Delamain21)
- [**RDNA4 Lab**](https://github.com/parth-thakre/rdna4-lab) by **parth-thakre**: Inspiration for Krater Studio's in-app benchmark leaderboard, automatic runaway agent-loop protection, and opt-in local SearXNG web search
- [**Wizza Engine**](https://github.com/siriwiz/wizza-engine) by **siriwiz**: Inspiration for Krater Studio's multi-level Thinking Effort (`High` / `Low` / `Off`), separate `First Answer` latency reporting, and repetitive thinking-loop detection
- **Linux Mint / Ubuntu adaptation (`krater-linuxmint`)**: Linux ROCm 7.10.0 self-contained build/runtime scripts, Linux GPU/CPU/`memlock` tuning script, and the optional **Krater Studio** desktop chatbox & Native Local Agent Mode

## License

[MIT](LICENSE). Third-party notices, including the separately licensed Mistral chat template, are in [THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES). Models are subject to their own licenses.
