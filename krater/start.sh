#!/usr/bin/env bash
# Starts the Krater server on Linux. Stop it with bash krater/stop.sh.
#   bash krater/start.sh [--config FILE] [--rocm DIR] [--device N]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG="$SCRIPT_DIR/config.json"
ROCM_DIR="$REPO/.rocm"
DEVICE=-1

while [[ $# -gt 0 ]]; do
    case "$1" in
        --config) CONFIG="$2"; shift 2 ;;
        --rocm)   ROCM_DIR="$2"; shift 2 ;;
        --device) DEVICE="$2"; shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

EXE="$REPO/bin/basalt"
if [[ ! -x "$EXE" ]]; then
    echo "$EXE is missing. Run bash krater/install.sh first." >&2
    exit 1
fi
if [[ ! -f "$CONFIG" ]]; then
    echo "$CONFIG is missing. Run .venv/bin/python krater/models.py qwen4 first." >&2
    exit 1
fi

SDK="$("$ROCM_DIR/bin/python" -c 'import _rocm_sdk_devel, pathlib; print(pathlib.Path(_rocm_sdk_devel.__file__).resolve().parent)')"
export ROCM_PATH="$SDK"
export PATH="$SDK/bin:$REPO/bin:$PATH"
export LD_LIBRARY_PATH="$SDK/lib:$SDK/lib64:${LD_LIBRARY_PATH:-}"

if [[ "$DEVICE" -lt 0 ]]; then
    unset HIP_VISIBLE_DEVICES || true
    DEVICE=""
    if [[ -x "$SDK/bin/hipInfo" ]]; then
        DEVICE="$("$SDK/bin/hipInfo" 2>/dev/null | awk '
            /^device#[[:space:]]+[0-9]+/ { at = $2 }
            /^gcnArchName:[[:space:]]+gfx1100/ { print at; exit }
        ')"
    elif [[ -x "$SDK/bin/rocminfo" ]]; then
        DEVICE="$("$SDK/bin/rocminfo" 2>/dev/null | awk '
            /^[[:space:]]+Name:[[:space:]]+/ { name = $2 }
            /^[[:space:]]+Device Type:[[:space:]]+GPU/ {
                if (name == "gfx1100") { print gpu + 0; exit }
                gpu++
            }
        ')"
    fi
    if [[ -z "$DEVICE" ]]; then
        echo "HIP sees no gfx1100 card (RX 7900 XTX, XT or GRE). Check /dev/kfd permissions or pass --device N." >&2
        exit 1
    fi
fi

export HIP_VISIBLE_DEVICES="$DEVICE"
cd "$REPO"
echo "Krater on HIP device $DEVICE. Models load on their first request."
exec "$EXE" serve --config "$CONFIG" --python "$REPO/.venv/bin/python"
