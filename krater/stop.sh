#!/usr/bin/env bash
# Stops the Krater server of this folder. It unloads the model first, so that open conversations reach the disk cache.
#   bash krater/stop.sh [--port N]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
PORT=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --port) PORT="$2"; shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

if [[ "$PORT" -eq 0 ]]; then
    CONFIG="$SCRIPT_DIR/config.json"
    if [[ -f "$CONFIG" ]]; then
        PORT="$(python3 -c 'import json, sys; print(int(json.load(open(sys.argv[1])).get("server", {}).get("port", 8085)))' "$CONFIG")"
    else
        PORT=8085
    fi
fi

if ! python3 -c '
import sys, urllib.request
req = urllib.request.Request(
    f"http://127.0.0.1:{int(sys.argv[1])}/v1/unload",
    data=b"{}",
    headers={"Content-Type": "application/json"},
    method="POST",
)
urllib.request.urlopen(req, timeout=60).read()
' "$PORT" >/dev/null 2>&1; then
    echo "The server did not answer on port $PORT."
fi

ESCAPED_REPO="$(python3 -c 'import re, sys; print(re.escape(sys.argv[1]))' "$REPO")"
PATTERN="${ESCAPED_REPO}/(bin/basalt|\\.venv/bin/python.*serve)"

COUNT=0
while IFS= read -r pid; do
    [[ -z "$pid" || "$pid" == "$$" ]] && continue
    kill "$pid" 2>/dev/null || true
    COUNT=$((COUNT + 1))
done < <(pgrep -f "$PATTERN" || true)

if [[ "$COUNT" -gt 0 ]]; then
    sleep 1
    while IFS= read -r pid; do
        [[ -z "$pid" || "$pid" == "$$" ]] && continue
        kill -9 "$pid" 2>/dev/null || true
    done < <(pgrep -f "$PATTERN" || true)
fi

echo "Krater stopped ($COUNT processes)."
