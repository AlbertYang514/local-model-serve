#!/bin/bash
# serve.sh — systemd ExecStart for the local model inference backend.
#
# Derived from the live production launcher. Keeps the verified behaviour:
#   * GPU pinned by full UUID (never index)
#   * MTP speculative decoding on by default
#   * context auto-probe: picks the largest context that actually loads with MTP
#   * KV cache Q8_0, single slot, no flashy features that cost VRAM
#
# Configuration comes from /etc/model-serve/model-serve.env (see config/model-serve.env).
# Set QWEN4_NO_SPEC=1 to run native 128K context without speculative decoding.
set -uo pipefail

ENV_FILE="${MODEL_SERVE_ENV:-/etc/model-serve/model-serve.env}"
# shellcheck disable=SC1090
. "$ENV_FILE"

[ -r "$API_KEY_FILE" ] || { echo "missing API key file: $API_KEY_FILE" >&2; exit 78; }
[ -r "$MODEL_FILE" ]   || { echo "missing model file: $MODEL_FILE" >&2;   exit 78; }

export CUDA_VISIBLE_DEVICES="$GPU_UUID"
export CUDA_DEVICE_ORDER=PCI_BUS_ID

PROBE="${SERVE_HOME}/ctx.probe"   # remembers the last context size that loaded

# fit <ctx>: try to start a throwaway server at <ctx>; 0 = it loads, 1 = it does not
fit() {
  timeout 150 "$SERVER_BIN" -m "$MODEL_FILE" -ngl 99 -fa on \
    -c "$1" -ctk "$KV_TYPE_K" -ctv "$KV_TYPE_V" --parallel 1 \
    --spec-type draft-mtp --spec-draft-n-max "$SPEC_N_MAX" \
    ${SPEC_DRAFT_TYPE_K:+--spec-draft-type-k "$SPEC_DRAFT_TYPE_K"} \
    ${SPEC_DRAFT_TYPE_V:+--spec-draft-type-v "$SPEC_DRAFT_TYPE_V"} \
    ${SPEC_DRAFT_N_UBATCH:+--spec-draft-n-ubatch "$SPEC_DRAFT_N_UBATCH"} \
    --host 127.0.0.1 --port 8098 --jinja -t "$THREADS" --no-webui \
    > /tmp/model-serve-probe.log 2>&1 &
  local pid=$! i
  for i in $(seq 1 50); do
    grep -q "listening on http" /tmp/model-serve-probe.log 2>/dev/null && {
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 0; }
    grep -q "failed to create MTP context\|out of memory" /tmp/model-serve-probe.log 2>/dev/null && {
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 1; }
    kill -0 "$pid" 2>/dev/null || return 1
    sleep 1
  done
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 1
}

SPEC=""
if [ "${SPEC_ENABLED:-1}" = "1" ] && [ "${QWEN4_NO_SPEC:-0}" != "1" ]; then
  SPEC="--spec-type draft-mtp --spec-draft-n-max $SPEC_N_MAX"
  [ -n "${SPEC_DRAFT_TYPE_K:-}" ]  && SPEC="$SPEC --spec-draft-type-k $SPEC_DRAFT_TYPE_K"
  [ -n "${SPEC_DRAFT_TYPE_V:-}" ]  && SPEC="$SPEC --spec-draft-type-v $SPEC_DRAFT_TYPE_V"
  [ -n "${SPEC_DRAFT_N_UBATCH:-}" ] && [ "${SPEC_DRAFT_N_UBATCH:-0}" != "0" ] \
      && SPEC="$SPEC --spec-draft-n-ubatch $SPEC_DRAFT_N_UBATCH"
fi

CTX=""
if [ "${QWEN4_NO_SPEC:-0}" = "1" ]; then
  CTX="$CTX_NO_SPEC"
elif [ -s "$PROBE" ] && [ "${QWEN4_FORCE_PROBE:-0}" != "1" ]; then
  CTX=$(cat "$PROBE")
  echo "model-serve: spec=mtp ctx=$CTX (cached)"
else
  for c in $CTX_LADDER; do
    if fit "$c"; then CTX=$c; echo "$c" > "$PROBE"; break; fi
  done
  [ -n "$CTX" ] || { echo "model-serve: nothing fits with MTP, using 32768" >&2; CTX=32768; }
fi

echo "model-serve: spec=${SPEC:-off} ctx=$CTX"
exec "$SERVER_BIN" -m "$MODEL_FILE" -ngl 99 -fa on --jinja \
  -c "$CTX" -ctk "$KV_TYPE_K" -ctv "$KV_TYPE_V" --parallel 1 \
  -t "$THREADS" -tb "$THREADS_BATCH" \
  --host "$HOST" --port "$PORT" --alias "$MODEL_ALIAS" \
  $SPEC --api-key-file "$API_KEY_FILE" --reasoning-effort "$REASONING_EFFORT" --no-webui
