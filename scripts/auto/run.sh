#!/bin/bash
set -uo pipefail
. "${MODEL_SERVE_ENV:-/etc/model-serve/model-serve.env}"
export SERVE_HOME MODEL_SERVE_ENV API_KEY_FILE PROFILE_DIR PUBLIC_BASE_URL MODEL_ALIAS
export AUTO_PORT_128K="${AUTO_PORT_128K:-8101}" AUTO_PORT_1M="${AUTO_PORT_1M:-8102}"
export AUTO_LOG_DIR="${AUTO_LOG_DIR:-$SERVE_HOME/logs}"
PROFILE="$(tr -d "[:space:]" < "${PROFILE_FILE:-$SERVE_HOME/profile}" 2>/dev/null || true)"
case "${PROFILE:-auto}" in
  auto) exec python3 -u "${SERVE_HOME}/auto/serve.py" ;;
  1m|128k) exec "${SERVE_HOME}/serve.sh" ;;
  *) echo "invalid profile: ${PROFILE}" >&2; exit 78 ;;
esac
