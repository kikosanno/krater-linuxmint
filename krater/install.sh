#!/usr/bin/env bash
# Sets Krater up on Linux: ROCm SDK 7.10.0 and server packages in two Python venvs inside this folder, then the build.
#   bash krater/install.sh [--python PATH] [--rocm DIR] [--jobs N]
# Nothing is installed system-wide. Safe to run again: finished steps are skipped or repeated without harm.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
PYTHON_BIN=""
ROCM_DIR=""
JOBS="$(nproc)"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --python) PYTHON_BIN="$2"; shift 2 ;;
        --rocm)   ROCM_DIR="$2"; shift 2 ;;
        --jobs)   JOBS="$2"; shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

if [[ -z "$ROCM_DIR" ]]; then
    ROCM_DIR="$REPO/.rocm"
fi

INDEX="https://repo.amd.com/rocm/whl/gfx110X-dgpu/"
VERSION="7.10.0"

if [[ -z "$PYTHON_BIN" ]]; then
    PYTHON_BIN="$(command -v python3 || true)"
fi
if [[ -z "$PYTHON_BIN" ]]; then
    echo "Krater needs 64-bit Python 3.12 or newer. Install python3 and python3-venv." >&2
    exit 1
fi
"$PYTHON_BIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) and sys.maxsize > 2**32 else 1)' || {
    echo "Krater needs 64-bit Python 3.12 or newer (found $("$PYTHON_BIN" --version 2>&1))." >&2
    exit 1
}
"$PYTHON_BIN" -c 'import ensurepip, venv' >/dev/null 2>&1 || {
    echo "Python venv module is missing. Install it with: sudo apt install -y python3-venv" >&2
    exit 1
}
for tool in cmake ninja; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "'$tool' is missing. Install prerequisites first: sudo apt install -y git cmake ninja-build build-essential python3 python3-venv curl" >&2
        exit 1
    fi
done

echo "== 1/3  ROCm SDK $VERSION in $ROCM_DIR (about 9 GB)"
if [[ ! -x "$ROCM_DIR/bin/python" ]]; then
    "$PYTHON_BIN" -m venv "$ROCM_DIR"
fi

get_sdk_dir() {
    "$ROCM_DIR/bin/python" -c 'import _rocm_sdk_devel, pathlib; print(pathlib.Path(_rocm_sdk_devel.__file__).resolve().parent)' 2>/dev/null || true
}

SDK="$(get_sdk_dir)"
if [[ -z "$SDK" || ! -x "$SDK/lib/llvm/bin/clang++" ]]; then
    "$ROCM_DIR/bin/python" -m pip install --index-url "$INDEX" "rocm[libraries,devel]==$VERSION"
    "$ROCM_DIR/bin/rocm-sdk" init
    SDK="$(get_sdk_dir)"
    if [[ -z "$SDK" || ! -x "$SDK/lib/llvm/bin/clang++" ]]; then
        echo "The ROCm SDK did not unpack to $SDK" >&2
        exit 1
    fi
fi
echo "   ROCm SDK ready at $SDK"

echo "== 2/3  Server packages in $REPO/.venv"
if [[ ! -x "$REPO/.venv/bin/python" ]]; then
    "$PYTHON_BIN" -m venv "$REPO/.venv"
fi
"$REPO/.venv/bin/python" -m pip install -r "$REPO/requirements.txt" "huggingface_hub==2.8.0"

echo "== 3/3  Building the engine"
bash "$SCRIPT_DIR/build.sh" --rocm "$ROCM_DIR" --jobs "$JOBS"

echo ""
echo "Done. Next: .venv/bin/python krater/models.py qwen4"
