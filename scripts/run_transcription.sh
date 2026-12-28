#!/usr/bin/env bash
# Overnight transcription in chunks (a fresh process per chunk keeps it fast and resumable).
# 1. turbo on every voice note not yet transcribed
# 2. large+my redo on Chinese notes
# 3. rebuild FAQ clusters + eval cases
#
# Usage (from the repo folder):
#   nohup caffeinate -is bash scripts/run_transcription.sh >> ~/Desktop/wa-data/analysis/overnight.log 2>&1 &
# Re-running is safe: finished notes are skipped.
set -euo pipefail

W="${WA_DATA:-$HOME/Desktop/wa-data}"
SINCE="${SINCE:-2024-01-01}"
cd "$(dirname "$0")/.."

run() { uv run --group analysis --group transcribe python -m "$@"; }
tx() { run scripts.transcribe "$W/msgstore.db" "$W/voice" --since "$SINCE" "$@"; }

echo "=== $(date) start"
for i in 1 2 3; do
  echo "=== turbo chunk $i"
  tx --limit 1000
done
for i in $(seq 1 10); do
  echo "=== chinese redo chunk $i"
  tx --redo-lang zh,yue --variant large+my --limit 500
done
echo "=== analysis"
run scripts.chat_analysis "$W/msgstore.db" --since "$SINCE"
echo "=== $(date) done"
