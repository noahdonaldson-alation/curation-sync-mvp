#!/usr/bin/env bash
# Build a CA bundle for Python = certifi's public roots + a corporate TLS-inspection
# root (default: Zscaler) exported from the macOS keychain.
# Point ALATION_VERIFY_SSL at the output in your .env.<name>.
#
# Usage: scripts/make_ca_bundle.sh ["Root CA common name"] [output path]
set -euo pipefail

CA_NAME="${1:-Zscaler Root CA}"
OUT="${2:-certs/ca-bundle.pem}"
PY="${PYTHON:-.venv/bin/python}"

corp_pem="$(security find-certificate -a -c "$CA_NAME" -p \
  /Library/Keychains/System.keychain \
  /Library/Keychains/SystemRootCertificates.keychain \
  "$HOME/Library/Keychains/login.keychain-db" 2>/dev/null || true)"

if ! grep -q "BEGIN CERTIFICATE" <<<"$corp_pem"; then
  echo "No certificate named '$CA_NAME' found in the macOS keychains." >&2
  exit 1
fi

mkdir -p "$(dirname "$OUT")"
{ cat "$("$PY" -c 'import certifi; print(certifi.where())')"; echo; echo "$corp_pem"; } > "$OUT"
echo "Wrote $OUT  (certifi roots + '$CA_NAME')"
echo "Add to your .env.<name>:  ALATION_VERIFY_SSL=$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")"
