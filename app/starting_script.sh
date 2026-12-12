#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

CERT_FILE="${TLS_CERT:-cert.pem}"
KEY_FILE="${TLS_KEY:-key.pem}"

# Generate a self-signed certificate ONLY if one is missing. An
# existing (e.g. user-supplied) certificate is never overwritten, so
# the fingerprint stays stable across restarts and can be pinned.
if [[ ! -f "$CERT_FILE" || ! -f "$KEY_FILE" ]]; then
    echo "Generating self-signed certificate..."
    mkdir -p "$(dirname "$CERT_FILE")" "$(dirname "$KEY_FILE")"
    SAN="DNS:localhost"
    if [[ -n "${HOST_IP:-}" ]]; then
        SAN="IP:${HOST_IP},DNS:localhost"
    fi
    openssl req -x509 -newkey rsa:4096 \
        -keyout "$KEY_FILE" \
        -out "$CERT_FILE" \
        -days 365 \
        -nodes \
        -subj "/CN=${HOST_IP:-localhost}" \
        -addext "subjectAltName=${SAN}"
    chmod 600 "$KEY_FILE"
    echo "Certificate generated!"
else
    echo "Using existing certificate: $CERT_FILE"
fi
echo "Certificate fingerprint (verify this on your devices):"
openssl x509 -in "$CERT_FILE" -noout -fingerprint -sha256

echo "Starting SafeRemoteBackup..."
# exec: gunicorn becomes PID 1 and receives docker stop signals.
# Session/lockout/index state lives in SQLite, so multiple
# workers are safe; count is env-tunable.
exec gunicorn \
    --bind "0.0.0.0:${CONTAINER_PORT:-5000}" \
    --workers "${GUNICORN_WORKERS:-2}" \
    --threads "${GUNICORN_THREADS:-4}" \
    --timeout 120 \
    --certfile "$CERT_FILE" \
    --keyfile "$KEY_FILE" \
    --ciphers 'ECDHE+AESGCM:ECDHE+CHACHA20' \
    app:app
