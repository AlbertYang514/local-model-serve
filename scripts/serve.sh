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

TEMPLATE_ARGS=()
if [ -n "${CHAT_TEMPLATE_FILE:-}" ]; then
  [ -r "$CHAT_TEMPLATE_FILE" ] || { echo "missing chat template: $CHAT_TEMPLATE_FILE" >&2; exit 78; }
  TEMPLATE_ARGS=(--chat-template-file "$CHAT_TEMPLATE_FILE")
fi

export CUDA_VISIBLE_DEVICES="$GPU_UUID"
export CUDA_DEVICE_ORDER=PCI_BUS_ID

PROBE="${SERVE_HOME}/ctx.probe"   # remembers the last context size that loaded
PROBE_VERSION=2

# Fingerprint everything that can change the VRAM requirement. A cached context
# is only reused when the GPU, model file, engine binary, KV types and
# speculation parameters are all unchanged. This prevents a stale 64K/128K
# decision from surviving an engine or model swap.
file_sig() {
  # path, size and mtime; cheap and sufficient for "file changed"
  stat -Lc '%n:%s:%Y' "$1" 2>/dev/null || printf '%s:missing' "$1"
}
TEMPLATE_SIG="none"
[ -n "${CHAT_TEMPLATE_FILE:-}" ] && TEMPLATE_SIG=$(file_sig "$CHAT_TEMPLATE_FILE")
FINGERPRINT_INPUT="$PROBE_VERSION|$GPU_UUID|$(file_sig "$MODEL_FILE")|$(file_sig "$SERVER_BIN")|$("$SERVER_BIN" --version 2>/dev/null | head -1)|kv=$KV_TYPE_K/$KV_TYPE_V|spec=${SPEC_ENABLED:-1}/${SPEC_N_MAX:-3}/${SPEC_DRAFT_TYPE_K:-f16}/${SPEC_DRAFT_TYPE_V:-f16}/${SPEC_DRAFT_N_UBATCH:-0}|tpl=$TEMPLATE_SIG|ctx=${CTX_LADDER:-}"
FINGERPRINT=$(printf '%s' "$FINGERPRINT_INPUT" | sha256sum | cut -d' ' -f1)

# fit <ctx>: try to start a throwaway server at <ctx>; 0 = it loads, 1 = it does not.
# On success FIT_VRAM_MIB is the VRAM used by the loaded model, used as a later
# sanity check before reusing the cached value.
FIT_VRAM_MIB=0
fit() {
  local pid i vram
  timeout 150 "$SERVER_BIN" -m "$MODEL_FILE" -ngl 99 -fa on \
    -c "$1" -ctk "$KV_TYPE_K" -ctv "$KV_TYPE_V" --parallel 1 \
    --spec-type draft-mtp --spec-draft-n-max "$SPEC_N_MAX" \
    ${SPEC_DRAFT_TYPE_K:+--spec-draft-type-k "$SPEC_DRAFT_TYPE_K"} \
    ${SPEC_DRAFT_TYPE_V:+--spec-draft-type-v "$SPEC_DRAFT_TYPE_V"} \
    ${SPEC_DRAFT_N_UBATCH:+--spec-draft-n-ubatch "$SPEC_DRAFT_N_UBATCH"} \
    --host 127.0.0.1 --port 8098 --jinja "${TEMPLATE_ARGS[@]}" -t "$THREADS" --no-webui \
    > /tmp/model-serve-probe.log 2>&1 &
  pid=$!
  for i in $(seq 1 50); do
    if grep -q "listening on http" /tmp/model-serve-probe.log 2>/dev/null; then
      vram=$(nvidia-smi -i "$GPU_UUID" --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | tr -d ' ')
      FIT_VRAM_MIB=${vram:-0}
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 0
    fi
    if grep -q "failed to create MTP context\|out of memory" /tmp/model-serve-probe.log 2>/dev/null; then
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 1
    fi
    kill -0 "$pid" 2>/dev/null || { wait "$pid" 2>/dev/null; return 1; }
    sleep 1
  done
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 1
}

# Current free VRAM. Returns empty when nvidia-smi is unavailable.
gpu_free_mib() {
  nvidia-smi -i "$GPU_UUID" --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | tr -d ' '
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
cache_ok=0
if [ "${QWEN4_NO_SPEC:-0}" = "1" ]; then
  CTX="$CTX_NO_SPEC"
elif [ -s "$PROBE" ] && [ "${QWEN4_FORCE_PROBE:-0}" != "1" ]; then
  read -r cached_ver cached_fp cached_ctx cached_vram < "$PROBE" || true
  if [ "${cached_ver:-}" = "v$PROBE_VERSION" ] && [ "${cached_fp:-}" = "$FINGERPRINT" ] \
     && [[ "${cached_ctx:-}" =~ ^[0-9]+$ ]]; then
    free=$(gpu_free_mib)
    need=$(( ${cached_vram:-0} + ${GPU_CACHE_HEADROOM_MIB:-256} ))
    if [ -z "$free" ] || [ "${cached_vram:-0}" -eq 0 ] || [ "$free" -ge "$need" ]; then
      CTX="$cached_ctx"
      cache_ok=1
      echo "model-serve: spec=mtp ctx=$CTX (cached, fp=${FINGERPRINT:0:12}, vram=${cached_vram:-?}MiB)"
    else
      echo "model-serve: cached ctx=$cached_ctx needs ${need}MiB free, only ${free}MiB; re-probing" >&2
    fi
  else
    echo "model-serve: probe cache fingerprint changed; re-probing" >&2
  fi
fi

if [ "$cache_ok" = 0 ] && [ "${QWEN4_NO_SPEC:-0}" != "1" ]; then
  for c in $CTX_LADDER; do
    if fit "$c"; then
      CTX=$c
      printf 'v%s %s %s %s\n' "$PROBE_VERSION" "$FINGERPRINT" "$c" "${FIT_VRAM_MIB:-0}" > "$PROBE"
      break
    fi
  done
  if [ -n "$CTX" ]; then
    echo "model-serve: spec=mtp ctx=$CTX (probed, vram=${FIT_VRAM_MIB:-?}MiB)"
  else
    echo "model-serve: nothing fits with MTP, using 32768" >&2
    CTX=32768
  fi
fi

MTP_STATE="off"; [ -n "$SPEC" ] && MTP_STATE="on"
STATUS_FILE="${SERVE_HOME}/runtime.status"
{
  printf 'model=%s\n' "$MODEL_ALIAS"
  printf 'ctx=%s\n' "$CTX"
  printf 'mtp=%s\n' "$MTP_STATE"
  printf 'spec=%s\n' "${SPEC:-none}"
  printf 'kv=%s/%s\n' "$KV_TYPE_K" "$KV_TYPE_V"
  printf 'template=%s\n' "${CHAT_TEMPLATE_FILE:-model-embedded}"
  printf 'base_url=%s\n' "$PUBLIC_BASE_URL"
} > "${STATUS_FILE}.tmp" && mv "${STATUS_FILE}.tmp" "$STATUS_FILE"

echo "model-serve: spec=${SPEC:-off} ctx=$CTX"
exec "$SERVER_BIN" -m "$MODEL_FILE" -ngl 99 -fa on --jinja "${TEMPLATE_ARGS[@]}" \
  -c "$CTX" -ctk "$KV_TYPE_K" -ctv "$KV_TYPE_V" --parallel 1 \
  -t "$THREADS" -tb "$THREADS_BATCH" \
  --host "$HOST" --port "$PORT" --alias "$MODEL_ALIAS" \
  $SPEC --api-key-file "$API_KEY_FILE" --reasoning-effort "$REASONING_EFFORT" --no-webui
