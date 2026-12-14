#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Leave REMOSPEAKER_ADMIN_PASSWORD / REMOSPEAKER_CLIENT_TOKEN unset to use the
# built-in defaults; the panel warns until you change them.
export REMOSPEAKER_PORT="${REMOSPEAKER_PORT:-18765}"
export REMOSPEAKER_HOST="${REMOSPEAKER_HOST:-0.0.0.0}"

python3 -m pip install -r requirements.txt
python3 -m server.main
