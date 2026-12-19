#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
CERT_DIR="$ROOT_DIR/infra/certs"
CERT_FILE="$CERT_DIR/server.crt"
KEY_FILE="$CERT_DIR/server.key"

if ! command -v openssl >/dev/null 2>&1; then
    echo "openssl is required to generate development certificates" >&2
    exit 1
fi

if [ "${1:-}" != "" ] && [ "${1:-}" != "--force" ]; then
    echo "usage: $0 [--force]" >&2
    exit 2
fi

mkdir -p "$CERT_DIR"
if [ "${1:-}" != "--force" ] && { [ -e "$CERT_FILE" ] || [ -e "$KEY_FILE" ]; }; then
    echo "development certificate exists; pass --force to replace it" >&2
    exit 1
fi

MSYS2_ARG_CONV_EXCL=/CN=localhost openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 365 \
    -keyout "$KEY_FILE" -out "$CERT_FILE" \
    -subj "/CN=localhost" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
chmod 600 "$KEY_FILE"
chmod 644 "$CERT_FILE"

echo "Created development TLS certificate: $CERT_FILE"
echo "Private key permissions set to 600; both files are git-ignored."
