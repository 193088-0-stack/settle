#!/usr/bin/env bash
# Regenerates app/static/calls/backup-take.mp3 from VOICE-SCRIPT.md using edge-tts.
# 100% free (no API key). Voice: es-MX-DaliaNeural.
#
# Usage: ./scripts/gen-voice.sh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT_MD="$ROOT_DIR/VOICE-SCRIPT.md"
VENV_DIR="$ROOT_DIR/.venv-voice"
OUT_DIR="$ROOT_DIR/app/static/calls"
OUT_FILE="$OUT_DIR/backup-take.mp3"
VOICE="es-MX-DaliaNeural"

if [ ! -f "$SCRIPT_MD" ]; then
  echo "ERROR: $SCRIPT_MD not found" >&2
  exit 1
fi

if [ ! -x "$VENV_DIR/bin/edge-tts" ]; then
  echo "Setting up venv at $VENV_DIR ..."
  python3 -m venv "$VENV_DIR"
  "$VENV_DIR/bin/pip" install --quiet --upgrade pip
  "$VENV_DIR/bin/pip" install --quiet edge-tts
fi

mkdir -p "$OUT_DIR"

# Extract the fenced code block under "## ES-MX — Backup take" (the fixed,
# already-resolved text used for the pre-recorded demo backup).
TEXT="$(awk '
  /^## ES-MX — Backup take/ { found=1 }
  found && /^```$/ { if (in_block) exit; in_block=1; next }
  in_block { print }
' "$SCRIPT_MD")"

if [ -z "$TEXT" ]; then
  echo "ERROR: could not extract backup-take script text from $SCRIPT_MD" >&2
  exit 1
fi

echo "Synthesizing with $VOICE ..."
"$VENV_DIR/bin/edge-tts" \
  --voice "$VOICE" \
  --text "$TEXT" \
  --write-media "$OUT_FILE"

echo "Wrote $OUT_FILE"
if command -v ffprobe >/dev/null 2>&1; then
  ffprobe -v error -show_entries format=duration,size -of default=noprint_wrappers=1 "$OUT_FILE"
else
  ls -la "$OUT_FILE"
fi
