# AGENTS.md

This repository is the Linux Mint / Ubuntu adaptation of [Krater](https://github.com/syntstar/krater) (itself a fork of [Caldera](https://github.com/yassinsolim/caldera), the AMD port of [Basalt](https://github.com/jesdga95/basalt)), optimized for the AMD Radeon RX 7900 XTX (`gfx1100`, 24 GB) on **Linux** and **Windows 11** using HIP from AMD's ROCm SDK 7.10.0 wheels.

Start with [README.md](README.md). The pages in `docs/` are upstream's; where they disagree with `README.md`, `krater/SETUP_LINUX.md`, or `krater/SETUP.md`, those three win.

## If the user wants Krater set up on Linux

Follow [krater/SETUP_LINUX.md](krater/SETUP_LINUX.md) step by step:

1. **Check the PC first:** GPU is an RX 7900 XTX (`gfx1100`, `/dev/kfd` accessible), Linux Mint / Ubuntu (64-bit), Python 3.12+ with `venv`, `git`, `cmake`, `ninja`, C/C++ build tools, free disk space (15 GB for `.rocm` + build, plus ~70 GB peak for Qwen4, 60 GB for Mistral, 20 GB for Glimmer, ~90 GB peak for `qwen4-uncensored`), and RAM (64 GB recommended, required for Mistral). Ask before installing system-wide `apt` packages.
2. **Ask which models** they want (`qwen4` is the default; `glimmer` and `qwen4-uncensored` are uncensored variants with reduced guardrails; Mistral has its own license).
3. Run `bash krater/install.sh` (downloads ROCm 7.10.0 Linux wheels into `.rocm`, installs `.venv`, and compiles `bin/basalt` and `bin/basalt-device` — run with a generous timeout).
4. Run `.venv/bin/python krater/models.py qwen4` (downloads and splices the merged DFlash 2 drafter, then writes `krater/config.json`). Remind the user they can delete the unspliced original `models/Qwen4-35B-A3B-NVFP4.basalt` afterwards to reclaim ~34 GB.
5. **Optional Linux hardware tuning:** Offer `sudo bash krater/apply_system_tuning.sh` (sets RX 7900 XTX `COMPUTE` profile, CPU `performance` governor, and a safe 16 GiB `memlock` cap after re-login).
6. Start with `bash krater/start.sh` and **verify** with `.venv/bin/python krater/bench.py qwen4-128k`. Report actual measured numbers and confirm the hidden number in the 25K prompt was found.
7. **Optional desktop app:** If the user wants the standalone dark-titlebar desktop chatbox, Native Local Agent Mode, live GPU HUD, and `systemd --user` auto-start services, see [krater/studio/README.md](krater/studio/README.md) (`bash krater/studio/install_studio.sh`).

## If the user wants Krater set up on Windows 11

Follow [krater/SETUP.md](krater/SETUP.md) (`krater\install.ps1`, `.venv\Scripts\python.exe krater\models.py qwen4`, `krater\start.ps1`, and `krater\bench.py`).

On non-`gfx1100` Radeon GPUs, point the user to [Caldera](https://github.com/yassinsolim/caldera).

## Rules for this card

- **One GPU job at a time.** No unit/parity tests beside a running server (`krater/bench.py` against the running server is fine).
- **Never run `moe_ffn_parity`**: it can hang the GPU.
- Keep `FP4_MIN_TOKENS = 64` (`src/models/qwen4exp/prefill/layout.hpp`): with the original 1024, prompt chunks of 255 to 1023 tokens produced NaN.
- On Windows, keep the SDK's `amdhip64_7.dll` beside the program, and read `include/basalt/gpu/host_alias.hpp` before touching host memory.
- After a driver reset, restart the server and verify with a short request before continuing.

## Changing the code

- C++/HIP engine: `src/`, `include/`; model code: `src/models/<model>`; Python server: `serve/`; pack tools: `tools/`; setup: `krater/`; optional Linux desktop studio: `krater/studio/`.
- `qwen4exp` is Qwen4, `mistral5` is Mistral 5 Nano, `museglimmer` is Muse Glimmer. `.cu` files are compiled as HIP through `include/basalt/gpu/runtime.hpp`.
- Rebuild on Linux with `bash krater/build.sh` (or `--targets basalt,dec_gdn_parity` for single targets), or on Windows with `krater\build.ps1`.
- Measure before and after with the same prompts in alternating order, and check output quality alongside speed.
