#!/bin/bash
# fetch-model.sh — download a GSQ-RCO GGUF build plus the shared BF16 n-gram table.
#
# Usage: fetch-model.sh <QUANT> [MODEL_DIR]
#   QUANT: Q2_K_XL | IQ2_S | IQ3_XXS | IQ3_S
#
# Notes learned the hard way:
#  * HF mirrors are fine for the big files, but they sometimes truncate or
#    concatenate downloads. Always verify the GGUF afterwards (verify-gguf.py).
#  * The n-gram table is the "second split" of every build. It is stored once in
#    ngram/ and must be linked under the per-quant -00002-of-00002 name.
#  * No HF token is needed: the repo is public.
set -euo pipefail
QUANT="${1:?quant, e.g. Q2_K_XL}"
DIR="${2:-/data/models/qwen4-gsq}"
REPO="ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF"
BASE="${HF_ENDPOINT:-https://huggingface.co}/$REPO/resolve/main"

mkdir -p "$DIR"

fetch() {   # fetch <remote path> <local name> [expected bytes]
  local remote=$1 dest="$DIR/$2" want="${3:-0}"
  if [ -s "$dest" ] && { [ "$want" = 0 ] || [ "$(stat -c%s "$dest")" = "$want" ]; }; then
    echo "have $2"; return 0
  fi
  for attempt in 1 2 3 4 5; do
    echo "fetching $2 (attempt $attempt)"
    curl -4 -sSL --retry 5 --retry-delay 5 --retry-all-errors -m 7200 -o "$dest.part" "$BASE/$remote" || true
    if [ -s "$dest.part" ]; then mv -f "$dest.part" "$dest"; fi
    if [ "$want" = 0 ] || [ "$(stat -c%s "$dest" 2>/dev/null || echo 0)" = "$want" ]; then return 0; fi
  done
  return 1
}

# Sizes in bytes as listed on the model card (GB where stated are decimal).
case "$QUANT" in
  Q2_K_XL)  MAIN_SIZE=14462927136 ;;
  IQ2_S)    MAIN_SIZE=13386391840 ;;
  IQ3_XXS)  MAIN_SIZE=15537914144 ;;
  IQ3_S)    MAIN_SIZE=0 ;;
  *) echo "unknown quant $QUANT" >&2; exit 2 ;;
esac
NGRAM_SIZE=40960917696

fetch "Qwen4-35B-A3B-GSQ-RCO-${QUANT}-00001-of-00002.gguf" "Qwen4-35B-A3B-GSQ-RCO-${QUANT}-00001-of-00002.gguf" "$MAIN_SIZE"
fetch "ngram/Qwen4-35B-A3B-ngram-BF16.gguf"                "Qwen4-35B-A3B-ngram-BF16.gguf"                "$NGRAM_SIZE"
fetch "mmproj-Qwen4-35B-A3B-BF16.gguf"                     "mmproj-Qwen4-35B-A3B-BF16.gguf"               902822048

ln -sfn "Qwen4-35B-A3B-ngram-BF16.gguf" "$DIR/Qwen4-35B-A3B-GSQ-RCO-${QUANT}-00002-of-00002.gguf"

python3 "$(dirname "$0")/verify-gguf.py" "$DIR/Qwen4-35B-A3B-GSQ-RCO-${QUANT}-00001-of-00002.gguf"
python3 "$(dirname "$0")/verify-gguf.py" "$DIR/Qwen4-35B-A3B-ngram-BF16.gguf"
