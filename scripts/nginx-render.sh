#!/bin/bash
# nginx-render.sh — render the nginx templates with your domain and API key.
#
#   scripts/nginx-render.sh <api-domain> </path/to/api.key> <out-dir>
#
# Writes model-api.conf and model-api-auth.conf into <out-dir>. The key is read
# from a file (never from argv), so it does not end up in the process list or
# shell history.
set -euo pipefail
DOMAIN="${1:?api domain, e.g. api.example.com}"
KEYFILE="${2:?path to the api key file}"
OUT="${3:-./out}"
HERE="$(cd "$(dirname "$0")" && pwd)"
CONF_DIR="$HERE/../config/nginx"

[ -r "$KEYFILE" ] || { echo "cannot read $KEYFILE" >&2; exit 1; }
KEY="$(tr -d '[:space:]' < "$KEYFILE")"
case "$KEY" in
  *[!0-9a-f]*|"") echo "key must be hex" >&2; exit 1 ;;
esac
[ "${#KEY}" -eq 64 ] || echo "warning: key is ${#KEY} chars, expected 64" >&2

umask 077
mkdir -p "$OUT"
sed "s/__API_DOMAIN__/$DOMAIN/g" "$CONF_DIR/model-api.conf" > "$OUT/model-api.conf"
sed "s/__API_KEY__/$KEY/" "$CONF_DIR/model-api-auth.conf" > "$OUT/model-api-auth.conf"
chmod 600 "$OUT/model-api-auth.conf"
echo "rendered into $OUT:"
ls -l "$OUT"
echo
echo "install with your normal nginx workflow, then: nginx -t && systemctl reload nginx"
