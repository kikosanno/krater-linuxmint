#!/usr/bin/env bash
# Builds the Krater engine (bin/basalt) on Linux for the RX 7900 XTX (gfx1100).
#   bash krater/build.sh [--rocm DIR] [--jobs N] [--targets basalt,basalt-device] [--portable] [--configure-only]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
ROCM_DIR="$REPO/.rocm"
JOBS="$(nproc)"
TARGETS_CSV="basalt,basalt-device"
CONFIGURE_ONLY=0
PORTABLE=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --rocm)           ROCM_DIR="$2"; shift 2 ;;
        --jobs)           JOBS="$2"; shift 2 ;;
        --targets)        TARGETS_CSV="$2"; shift 2 ;;
        --portable)       PORTABLE=1; shift ;;
        --configure-only) CONFIGURE_ONLY=1; shift ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

if [[ ! -x "$ROCM_DIR/bin/python" ]]; then
    echo "No ROCm venv in $ROCM_DIR. Run bash krater/install.sh first." >&2
    exit 1
fi

SDK="$("$ROCM_DIR/bin/python" -c 'import _rocm_sdk_devel, pathlib; print(pathlib.Path(_rocm_sdk_devel.__file__).resolve().parent)')"
if [[ ! -x "$SDK/lib/llvm/bin/clang++" ]]; then
    echo "No ROCm SDK in $SDK. Run bash krater/install.sh first." >&2
    exit 1
fi

for tool in cmake ninja; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "$tool is missing. Install it with: sudo apt install cmake ninja-build" >&2
        exit 1
    fi
done

if [[ "$PORTABLE" -eq 1 ]]; then
    HOST_FLAGS="-O3 -DNDEBUG"
else
    HOST_FLAGS="-O3 -DNDEBUG -march=native -mtune=native"
fi

BITCODE="$SDK/lib/llvm/amdgcn/bitcode"
export ROCM_PATH="$SDK"
export ROCM_DEVEL="$SDK"
export HIP_PATH="$SDK"
export HIP_PLATFORM="amd"
export HIP_DEVICE_LIB_PATH="$BITCODE"
export PATH="$SDK/bin:$SDK/lib/llvm/bin:$PATH"
export LD_LIBRARY_PATH="$SDK/lib:$SDK/lib64:${LD_LIBRARY_PATH:-}"

BUILD_DIR="$REPO/build"
cmake -S "$REPO" -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_FLAGS_RELEASE="$HOST_FLAGS" \
    -DCMAKE_CXX_FLAGS_RELEASE="$HOST_FLAGS" \
    -DBUILD_TESTING=ON \
    -DBASALT_BACKEND=HIP \
    -DBASALT_MODELS=all \
    -DBASALT_HIP_ARCHES=gfx1100 \
    -DCMAKE_HIP_ARCHITECTURES=gfx1100 \
    -DHIP_PLATFORM=amd \
    -DCMAKE_HIP_PLATFORM=amd \
    -DCMAKE_HIP_COMPILER_ROCM_ROOT="$SDK" \
    -DCMAKE_HIP_FLAGS="--rocm-path=$SDK --rocm-device-lib-path=$BITCODE" \
    -DCMAKE_C_COMPILER="$SDK/lib/llvm/bin/clang" \
    -DCMAKE_CXX_COMPILER="$SDK/lib/llvm/bin/clang++" \
    -DCMAKE_HIP_COMPILER="$SDK/lib/llvm/bin/clang++" \
    -DCMAKE_PREFIX_PATH="$SDK/lib/cmake;$SDK" \
    -DCMAKE_BUILD_RPATH="$SDK/lib:$SDK/lib64" \
    -DCMAKE_INSTALL_RPATH="$SDK/lib:$SDK/lib64"

if [[ "$CONFIGURE_ONLY" -eq 1 ]]; then
    exit 0
fi

IFS=',' read -ra TARGET_ARR <<< "$TARGETS_CSV"
cmake --build "$BUILD_DIR" -j "$JOBS" --target "${TARGET_ARR[@]}"

echo "Built: ${TARGET_ARR[*]}"
