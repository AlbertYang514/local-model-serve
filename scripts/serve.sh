#!/bin/bash
# serve.sh — systemd ExecStart for the local model inference backend.
#
# Common settings live in model-serve.env. The active profile lives in
# ${SERVE_HOME}/profile and is one of: 1m, 128k. Profile files live in
# ${SERVE_HOME}/profiles/<profile>.env.
#
# Verified behaviour retained from the 128K deployment:
#   * GPU pinned by full UUID (never by index)
#   * single slot, MTP speculative decoding on
#   * context auto-probe for the 128K profile, cached in ctx.probe
#   * Q8_0 K / Q4_0 V main cache, Q8_0 draft cache
#
# The 1M profile is deliberately different: fixed 1,048,576 context, q4_0 K/V,
# ubatch 256, --cpu-moe, output matrix on the CPU. It does not probe; the
# configuration above is the one that was measured with a 1,039,856-token prompt.
set -uo pipefail

ENV_FILE="${MODEL_SERVE_ENV:-/etc/model-serve/model-serve.env}"
# shellcheck disable=SC1090
. "$ENV_FILE"

PROFILE_FILE="${PROFILE_FILE:-${SERVE_HOME}/profile}"
PROFILE_DIR="${PROFILE_DIR:-${SERVE_HOME}/profiles}"
PROFILE="$(tr -d "[:space:]" < "$PROFILE_FILE" 2>/dev/null || true)"
PROFILE="${PROFILE:-1m}"

case "$PROFILE" in
  128k|1m) ;;
  *) echo "invalid profile  (expected 128k or 1m)" >&2; exit 78 ;;
esac

PROFILE_ENV="$PROFILE_DIR/$PROFILE.env"
if [ ! -r "$PROFILE_ENV" ]; then
  echo "missing profile file: $PROFILE_ENV" >&2
  exit 78
fi
# shellcheck disable=SC1090
. "$PROFILE_ENV"

[ -r "$API_KEY_FILE" ] || { echo "missing API key file: $API_KEY_FILE" >&2; exit 78; }
[ -r "$MODEL_FILE" ]   || { echo "missing model file: $MODEL_FILE" >&2;   exit 78; }

TEMPLATE_ARGS=()
if [ -n "${CHAT_TEMPLATE_FILE:-}" ]; then
  [ -r "$CHAT_TEMPLATE_FILE" ] || { echo "missing chat template: $CHAT_TEMPLATE_FILE" >&2; exit 78; }
  TEMPLATE_ARGS=(--chat-template-file "$CHAT_TEMPLATE_FILE")
fi

export CUDA_VISIBLE_DEVICES="$GPU_UUID"
export CUDA_DEVICE_ORDER=PCI_BUS_ID

# Profile-specific server arguments. TENSOR_OVERRIDE is a single -ot value;
# SERVER_EXTRA_ARGS is a space-separated flag list controlled by the profile.
TENSOR_OVERRIDE="${TENSOR_OVERRIDE:-}"
EXTRA_ARGS=()
[ -n "${UB:-}" ]    && EXTRA_ARGS+=(-ub "$UB")
[ -n "${BATCH:-}" ] && EXTRA_ARGS+=(-b "$BATCH")
[ -n "$TENSOR_OVERRIDE" ] && EXTRA_ARGS+=(-ot "$TENSOR_OVERRIDE")
if [ -n "${SERVER_EXTRA_ARGS:-}" ]; then
  read -r -a _extra <<< "$SERVER_EXTRA_ARGS"
  EXTRA_ARGS+=("${_extra[@]}")
fi

PROBE="${SERVE_HOME}/ctx.probe"
PROBE_VERSION=2

file_sig() {
  stat -Lc "%n:%s:%Y" "$1" 2>/dev/null || printf "%s:missing" "$1"
}
TEMPLATE_SIG="none"
[ -n "${CHAT_TEMPLATE_FILE:-}" ] && TEMPLATE_SIG=$(file_sig "$CHAT_TEMPLATE_FILE")
FINGERPRINT_INPUT="$PROBE_VERSION|profile=$PROFILE|$GPU_UUID|$(file_sig "$MODEL_FILE")|$(file_sig "$SERVER_BIN")|$("$SERVER_BIN" --version 2>/dev/null | head -1)|kv=$KV_TYPE_K/$KV_TYPE_V|spec=${SPEC_ENABLED:-1}/${SPEC_N_MAX:-3}/${SPEC_DRAFT_TYPE_K:-f16}/${SPEC_DRAFT_TYPE_V:-f16}/${SPEC_DRAFT_N_UBATCH:-0}|ub=${UB:-}|b=${BATCH:-}|ot=$TENSOR_OVERRIDE|extra=${SERVER_EXTRA_ARGS:-}|ctx_fixed=${CTX_FIXED:-}|ctx=${CTX_LADDER:-}|tpl=$TEMPLATE_SIG"
FINGERPRINT=$(printf "%s" "$FINGERPRINT_INPUT" | sha256sum | cut -d" " -f1)

# fit <ctx>: try a throwaway server at <ctx>; 0 = it loads, 1 = it does not.
# Only used by the 128K profile. A profile with a fixed context never probes.
FIT_VRAM_MIB=0
fit() {
  local pid i vram
  timeout 150 "$SERVER_BIN" -m "$MODEL_FILE" -ngl 99 -fa on "${EXTRA_ARGS[@]}" \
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
      vram=$(nvidia-smi -i "$GPU_UUID" --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | tr -d " ")
      FIT_VRAM_MIB=${vram:-0}
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 0
    fi
    if grep -q "failed to create MTP context\|out of memory\|failed to allocate" /tmp/model-serve-probe.log 2>/dev/null; then
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 1
    fi
    kill -0 "$pid" 2>/dev/null || { wait "$pid" 2>/dev/null; return 1; }
    sleep 1
  done
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; return 1
}

gpu_free_mib() {
  nvidia-smi -i "$GPU_UUID" --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | tr -d " "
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
if [ -n "${CTX_FIXED:-}" ]; then
  CTX="$CTX_FIXED"
  echo "model-serve: profile=$PROFILE fixed ctx=$CTX"
elif [ "${QWEN4_NO_SPEC:-0}" = "1" ]; then
  CTX="$CTX_NO_SPEC"
else
  cache_ok=0
  if [ -s "$PROBE" ] && [ "${QWEN4_FORCE_PROBE:-0}" != "1" ]; then
    read -r cached_ver cached_fp cached_ctx cached_vram < "$PROBE" || true
    if [ "${cached_ver:-}" = "v$PROBE_VERSION" ] && [ "${cached_fp:-}" = "$FINGERPRINT" ] \
       && [[ "${cached_ctx:-}" =~ ^[0-9]+$ ]]; then
      free=$(gpu_free_mib)
      need=$(( ${cached_vram:-0} + ${GPU_CACHE_HEADROOM_MIB:-256} ))
      if [ -z "$free" ] || [ "${cached_vram:-0}" -eq 0 ] || [ "$free" -ge "$need" ]; then
        CTX="$cached_ctx"
        cache_ok=1
        echo "model-serve: profile=$PROFILE spec=mtp ctx=$CTX (cached, fp=${FINGERPRINT:0:12}, vram=${cached_vram:-?}MiB)"
      else
        echo "model-serve: cached ctx=$cached_ctx needs ${need}MiB free, only ${free}MiB; re-probing" >&2
      fi
    else
      echo "model-serve: probe cache fingerprint changed; re-probing" >&2
    fi
  fi
  if [ "$cache_ok" = 0 ]; then
    for c in $CTX_LADDER; do
      if fit "$c"; then
        CTX=$c
        printf "v%s %s %s %s\n" "$PROBE_VERSION" "$FINGERPRINT" "$c" "${FIT_VRAM_MIB:-0}" > "$PROBE"
        break
      fi
    done
    if [ -n "$CTX" ]; then
      echo "model-serve: profile=$PROFILE spec=mtp ctx=$CTX (probed, vram=${FIT_VRAM_MIB:-?}MiB)"
    else
      echo "model-serve: nothing fits with MTP, using 32768" >&2
      CTX=32768
    fi
  fi
fi

MTP_STATE="off"; [ -n "$SPEC" ] && MTP_STATE="on"
STATUS_FILE="${SERVE_HOME}/runtime.status"
{
  printf "model=%s\n" "$MODEL_ALIAS"
  printf "profile=%s\n" "$PROFILE"
  printf "ctx=%s\n" "$CTX"
  printf "mtp=%s\n" "$MTP_STATE"
  printf "spec=%s\n" "${SPEC:-none}"
  printf "kv=%s/%s\n" "$KV_TYPE_K" "$KV_TYPE_V"
  printf "ub=%s\n" "${UB:-default}"
  printf "batch=%s\n" "${BATCH:-default}"
  printf "tensor_override=%s\n" "${TENSOR_OVERRIDE:-none}"
  printf "extra=%s\n" "${SERVER_EXTRA_ARGS:-none}"
  printf "template=%s\n" "${CHAT_TEMPLATE_FILE:-model-embedded}"
  printf "base_url=%s\n" "$PUBLIC_BASE_URL"
} > "${STATUS_FILE}.tmp" && mv "${STATUS_FILE}.tmp" "$STATUS_FILE"

echo "model-serve: profile=$PROFILE spec=${SPEC:-off} ctx=$CTX"
exec "$SERVER_BIN" -m "$MODEL_FILE" -ngl 99 -fa on --jinja "${TEMPLATE_ARGS[@]}" \
  -c "$CTX" -ctk "$KV_TYPE_K" -ctv "$KV_TYPE_V" --parallel 1 \
  -t "$THREADS" -tb "$THREADS_BATCH" \
  --host "$HOST" --port "$PORT" --alias "$MODEL_ALIAS" \
  $SPEC --api-key-file "$API_KEY_FILE" --reasoning-effort "$REASONING_EFFORT" --no-webui \
  "${EXTRA_ARGS[@]}"
