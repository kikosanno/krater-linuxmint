# Setting Krater Up on Linux (From Scratch)

Tested on **Linux Mint 27** and **Ubuntu 24.04+** with an **AMD Radeon RX 7900 XTX (`gfx1100`, 24 GB)** and 64 GB RAM.

Everything Krater needs — including AMD's ROCm 7.10.0 compiler and HIP runtime libraries — is installed **inside this repository folder** (`.rocm`, `.venv`, `build`, `bin`, `models`, `conversations`). Deleting the folder removes it cleanly without altering system packages.

---

## 1. Prerequisites

1. **Linux kernel `amdgpu` driver** (built into modern Linux Mint / Ubuntu kernels — `/dev/kfd` and `/dev/dri/renderD*` must exist).
2. **Python 3.12+**, **CMake 3.24+**, **Ninja**, **Git**, and standard C/C++ headers:

```bash
sudo apt update
sudo apt install -y git cmake ninja-build build-essential python3 python3-venv python3-pip curl
```

3. **GPU device permissions:** On Linux Mint and Ubuntu desktop sessions, active local users automatically get ACL read/write access to `/dev/kfd` (`getfacl /dev/kfd`). For headless/SSH sessions, add your user to `render` and `video` (`sudo usermod -aG render,video "$USER"`) and log back in.
4. **Disk space:** ~15 GB for `.rocm` and `build`, plus model space (~70 GB peak during Qwen4 splicing, ~35 GB after deleting the unspliced download).

---

## 2. Install ROCm SDK & Build the Engine

```bash
git clone https://github.com/kikosanno/krater-linuxmint.git
cd krater-linuxmint

bash krater/install.sh
```

What `krater/install.sh` does:
1. Creates a Python venv in `.rocm` and installs AMD's official `rocm[libraries,devel]==7.10.0` Linux x86_64 wheels from `https://repo.amd.com/rocm/whl/gfx110X-dgpu/`, then runs `rocm-sdk init`.
2. Creates `.venv` and installs `requirements.txt` + `huggingface_hub`.
3. Runs `krater/build.sh` to compile `bin/basalt` and `bin/basalt-device` for `gfx1100` with RPATH linked directly to `.rocm` and `-march=native` host optimizations (pass `--portable` to `krater/build.sh` if building a binary to copy to another CPU).

If your machine is low on RAM during compilation, limit parallel compile jobs:

```bash
bash krater/install.sh --jobs 6
```

Verify GPU detection right after building:

```bash
./bin/basalt-device
```

---

## 3. Download & Prepare Models

```bash
.venv/bin/python krater/models.py qwen4
# Optional additional models:
# .venv/bin/python krater/models.py mistral glimmer qwen4-uncensored
```

Use `--models /path/to/models` if you want model packs stored on another drive (pass the same flag whenever you add more models).

For `qwen4`, the script:
- Downloads the pinned NVFP4 `.basalt` pack and verifies its SHA-256 hash.
- Downloads three public DFlash 2 drafters, merges them (`0.33 / 0.34 / 0.33`), and splices them into `models/Qwen4-35B-A3B-NVFP4-krater.basalt`.
- Writes `krater/config.json` with presets `qwen4-128k`, `qwen4-256k`, and `qwen4-128k-busy`.

Once `Qwen4-35B-A3B-NVFP4-krater.basalt` finishes writing, you can reclaim ~34 GB by deleting the original unspliced download:

```bash
rm -f models/Qwen4-35B-A3B-NVFP4.basalt
```

### Optional: Installing `qwen4-uncensored`

To install **Qwen4-35B-A3B Heretic v3** alongside (or instead of) stock `qwen4`:

```bash
.venv/bin/python krater/models.py qwen4-uncensored
rm -f models/Qwen4-35B-A3B-Uncensored-Heretic-v3-NVFP4.basalt
```

> [!WARNING]
> `qwen4-uncensored` requires **~90 GB** of free disk space temporarily during splicing (~45 GB final) and has standard refusal guardrails largely removed. Be extra careful when using it with Agent Mode / shell-execution tools (always keep git commits or backups), and only use it for lawful, local workloads.

---

## 4. Recommended Linux Hardware Tuning

Out of the box on Linux, `amdgpu` defaults to `0 BOOTUP_DEFAULT` (which aggressively downclocks GFXCLK/FCLK between short speculative-decode bursts), the CPU governor often defaults to `powersave`, and the default `memlock` limit (8 MiB) prevents Krater from pinning its RAM conversation cache.

Apply all three permanently with one audited script:

```bash
sudo bash krater/apply_system_tuning.sh
```

Then **log out and back in (or reboot)** once so the **16 GiB `memlock` limit** (`ulimit -l` -> `16777216`) takes effect.

### Gaming & Everyday Desktop Impact

The optional tuning is safe for daily desktop use and gaming:

| Setting | Impact on Gaming & Everyday Use |
| :--- | :--- |
| **16 GiB `memlock` cap** | Zero downside—this is only a permission ceiling and reserves **0 MB** of RAM unless an app explicitly requests locked memory (also helpful for Proton/Wine and audio apps). |
| **CPU `performance` governor** | Generally **better for gaming** (smoother 1% lows / boost responsiveness) with a modest ~5–10 W idle draw. Switchable anytime with `powerprofilesctl set balanced`. |
| **RX 7900 XTX `COMPUTE` profile (`5`)** | Neutral to slightly smoother in most games (±1–2% variance vs `3D_FULL_SCREEN` in specific titles), with a small idle power bump. |
| **Krater background server** | Uses **0% GPU and ~0 GB VRAM while idle**. If you used a model within the last 10 minutes, click **Free VRAM** in Krater Studio (or run `bash krater/stop.sh`) before launching a game instead of waiting for the 10-minute auto-unload. |

To revert the hardware tuning back to stock Linux defaults anytime:

```bash
# Restore automatic GPU power profile and disable the boot-time tuning service
for card in /sys/class/drm/card*/device/power_dpm_force_performance_level; do
    echo auto | sudo tee "$card" >/dev/null
done
sudo systemctl disable --now krater-hw-tune.service

# Restore Balanced CPU profile (if power-profiles-daemon is installed)
powerprofilesctl set balanced 2>/dev/null || true
```

---

## 5. Start, Benchmark & Stop

```bash
# Start the server in the foreground (listens on http://127.0.0.1:8085)
bash krater/start.sh
```

`start.sh` automatically detects your `gfx1100` discrete GPU via `rocminfo` (ignoring integrated Ryzen graphics) and launches `bin/basalt serve`. Models load lazily on the first request and automatically unload from VRAM after 10 idle minutes.

In a second terminal, run the verification benchmark:

```bash
.venv/bin/python krater/bench.py qwen4-128k
```

Expected results on an RX 7900 XTX (with all experts fitting in 24 GB VRAM):
- **Writing average:** ~350 – 380 tok/s (up to ~720+ tok/s when editing files)
- **Reading ~25.5K tokens:** ~7,250 – 7,450 tok/s (~3.4 – 3.7 s TTFT, hidden number `found`)

Stop the server cleanly (flushing conversation caches to disk first):

```bash
bash krater/stop.sh
```

---

## 6. Optional: Krater Studio Desktop App

If you prefer a standalone native dark-titlebar desktop chatbox, background `systemd --user` services, live VRAM/temperature status bar, 1-click VRAM unload, and optional OpenCode local coding agent integration instead of managing terminal windows, see **[krater/studio/README.md](studio/README.md)**.

---

## Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| `HIP sees no gfx1100 card` | Check `ls -l /dev/kfd /dev/dri` and `getfacl /dev/kfd`. Add your user to `render` and `video` groups if needed, or pass `--device 0` to `krater/start.sh`. |
| `warning: conversation cache: page lock took 0 of 0 MiB` | Run `sudo bash krater/apply_system_tuning.sh`, then log out and back in so `ulimit -l` becomes `16777216` (16 GiB). |
| Qwen4 writes ~300 instead of ~360 tok/s | Close heavy VRAM consumers (games, GPU-accelerated apps), then stop and restart Krater — expert placement is decided when the model loads. |
| Desktop stutters or VRAM is tight | Use preset `qwen4-128k-busy` (reserves 1,500 MiB VRAM instead of 700 MiB). |
| Port 8085 is already in use | Re-run `.venv/bin/python krater/models.py qwen4 --port 8086` to switch ports. |
