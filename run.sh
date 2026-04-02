#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${1:-${VAULT_DIR:-$HOME/Music/vault}}"
OUT_DIR="${2:-${VAULT_AIFF_DIR:-$HOME/Music/aiffs}}"

python3 "$(dirname "$0")/flac_to_aiff.py" "$ROOT_DIR" "$OUT_DIR"
