#!/bin/bash
# probe-ladder.sh — find the largest context that loads with a given speculative config.
# Usage: probe-ladder.sh "extra server args..." [ctx...]
set -uo pipefail
EXTRA="${1:-}"
shift || true
CTX_LIST="${*:-131072 114688 98304 90112 81920 73728 65536}"
SRC="${SRC:-/opt/model-serve/llama.cpp}"
BIN="${BIN:-$SRC/build/bin/llama-server}"
M="${M:-/data/models/qwen4-gsq/Qwen4-35B-A3B-GSQ-RCO-Q2_K_XL-00001-of-00002.gguf}"
OUT="${OUT:-./results}"
mkdir -p "$OUT"
for c in $CTX_LIST; do
  log="$OUT/probe-$c.log"
  timeout 300 "$BIN" -m "$M" -ngl 99 -fa on -c "$c" -ctk q8_0 -ctv q8_0 \
    --parallel 1 --host 127.0.0.1 --port 8098 --jinja -t 12 --no-webui $EXTRA > "$log" 2>&1 &
  pid=$!
  for i in $(seq 1 120); do
    grep -q "listening on http" "$log" && { echo "ctx=$c OK"; break; }
    grep -q "failed to create MTP context\|out of memory" "$log" && { echo "ctx=$c OOM"; break; }
    kill -0 $pid 2>/dev/null || { echo "ctx=$c EXIT"; break; }
    sleep 1
  done
  grep -E "buffer size|KV self size|RS size" "$log" >> "$OUT/breakdown-$c.txt"
  kill $pid 2>/dev/null; wait $pid 2>/dev/null
done
