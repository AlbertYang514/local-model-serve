#!/bin/bash
# gen-api-key.sh — create the 256-bit API key file (mode 600) if it does not exist.
# The key is never echoed. Both the backend (--api-key-file) and the nginx map
# must use the same value; the helper prints only a hash prefix so you can tell
# two keys apart without exposing them.
#
#   scripts/gen-api-key.sh /opt/model-serve/api.key
#   sha256sum -c?  ->  scripts/key-fingerprint.sh /opt/model-serve/api.key
set -euo pipefail
DEST="${1:-/opt/model-serve/api.key}"

umask 077
mkdir -p "$(dirname "$DEST")"
if [ -s "$DEST" ]; then
  echo "exists: $DEST (left untouched)"
else
  openssl rand -hex 32 > "$DEST"
  chmod 600 "$DEST"
  echo "created: $DEST (mode 600, 64 hex chars)"
fi
printf 'fingerprint: %s\n' "$(sha256sum "$DEST" | cut -c1-12)"
