#!/bin/bash
# auto/child.sh <profile> <port>
#
# Starts one llama-server for the requested profile on an internal loopback port.
# The supervisor owns the process; this script does not write runtime.status and
# does not touch the unit lifecycle.
set -uo pipefail

PROFILE="${1:?profile}"
CHILD_PORT="${2:?port}"
ENV_FILE="${MODEL_SERVE_ENV:-/etc/model-serve/model-serve.env}"
# shellcheck disable=SC1090
. "$ENV_FILE"
# shellcheck disable=SC1090
. "$PROFILE_DIR/$PROFILE.env"

case "$PROFILE" in
  128k) CTX="${AUTO_128K_CTX:-131072}" ;;
  1m)   CTX="${AUTO_1M_CTX:-1048576}" ;;
  *)    echo "unknown profile: $PROFILE" >&2; exit 78 ;;
esac

export CUDA_VISIBLE_DEVICES="$GPU_UUID"
export CUDA_DEVICE_ORDER=PCI_BUS_ID

TENSOR_OVERRIDE="${TENSOR_OVERRIDE:-}"
EXTRA_ARGS=()
[ -n "${UB:-}" ]    && EXTRA_ARGS+=(-ub "$UB")
[ -n "${BATCH:-}" ] && EXTRA_ARGS+=(-b "$BATCH")
[ -n "$TENSOR_OVERRIDE" ] && EXTRA_ARGS+=(-ot "$TENSOR_OVERRIDE")
if [ -n "${SERVER_EXTRA_ARGS:-}" ]; then
  read -r -a _extra <<< "$SERVER_EXTRA_ARGS"
  EXTRA_ARGS+=("${_extra[@]}")
fi

SPEC=()
if [ "${SPEC_ENABLED:-1}" = "1" ]; then
  SPEC+=(--spec-type draft-mtp --spec-draft-n-max "$SPEC_N_MAX")
  [ -n "${SPEC_DRAFT_TYPE_K:-}" ] && SPEC+=(--spec-draft-type-k "$SPEC_DRAFT_TYPE_K")
  [ -n "${SPEC_DRAFT_TYPE_V:-}" ] && SPEC+=(--spec-draft-type-v "$SPEC_DRAFT_TYPE_V")
  [ -n "${SPEC_DRAFT_N_UBATCH:-}" ] && [ "${SPEC_DRAFT_N_UBATCH:-0}" != "0" ] \
    && SPEC+=(--spec-draft-n-ubatch "$SPEC_DRAFT_N_UBATCH")
fi

echo "auto-child: profile=$PROFILE port=$CHILD_PORT ctx=$CTX kv=$KV_TYPE_K/$KV_TYPE_V ub=${UB:-default} extra=${SERVER_EXTRA_ARGS:-none} override=${TENSOR_OVERRIDE:-none}"
exec "$SERVER_BIN" -m "$MODEL_FILE" -ngl 99 -fa on --jinja \
  -c "$CTX" -ctk "$KV_TYPE_K" -ctv "$KV_TYPE_V" --parallel 1 \
  -t "$THREADS" -tb "$THREADS_BATCH" \
  --host 127.0.0.1 --port "$CHILD_PORT" --alias "$MODEL_ALIAS" \
  --api-key-file "$API_KEY_FILE" --reasoning-effort "$REASONING_EFFORT" \
  --chat-template-file "$CHAT_TEMPLATE_FILE" --no-webui -lv 3 \
  "${SPEC[@]}" "${EXTRA_ARGS[@]}"
