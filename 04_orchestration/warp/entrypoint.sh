#!/bin/bash
set -e

mkdir -p /run/cloudflare-warp /var/lib/cloudflare-warp
rm -f /run/cloudflare-warp/warp_service

echo "[WARP] Starting warp-svc daemon..."
warp-svc &
WARP_SVC_PID=$!

echo "[WARP] Waiting for warp-svc IPC readiness..."
WARP_READY=0
for i in $(seq 1 30); do
    if warp-cli --accept-tos status >/dev/null 2>&1; then
        WARP_READY=1
        break
    fi
    sleep 1
done
if [ "$WARP_READY" -ne 1 ]; then
    echo "[WARP] ERROR: warp-svc did not become ready within 30s"
    exit 1
fi

echo "[WARP] Registering client..."
warp-cli --accept-tos registration new || true

WARP_PORT="${WARP_PORT:-1080}"
WARP_INTERNAL_PORT="${WARP_INTERNAL_PORT:-40000}"

echo "[WARP] Setting proxy mode to SOCKS5 (internal 127.0.0.1:${WARP_INTERNAL_PORT} -> 0.0.0.0:${WARP_PORT})..."
warp-cli --accept-tos mode proxy
warp-cli --accept-tos proxy port "${WARP_INTERNAL_PORT}"

echo "[WARP] Connecting to Cloudflare..."
warp-cli --accept-tos connect

for i in $(seq 1 30); do
    STATUS=$(warp-cli --accept-tos status 2>/dev/null || true)
    if echo "$STATUS" | grep -qi "Connected"; then
        echo "[WARP] Connected successfully!"
        break
    fi
    sleep 1
done

echo "[WARP] Starting socat SOCKS5 forwarder 0.0.0.0:${WARP_PORT} -> 127.0.0.1:${WARP_INTERNAL_PORT}..."
socat "TCP-LISTEN:${WARP_PORT},bind=0.0.0.0,fork,reuseaddr" "TCP:127.0.0.1:${WARP_INTERNAL_PORT}" &
SOCAT_PID=$!

echo "[WARP] Starting Rotate API on port ${API_PORT:-8000}..."
python3 /rotate_api.py &
API_PID=$!

trap "kill $API_PID $SOCAT_PID $WARP_SVC_PID 2>/dev/null || true; exit 0" SIGTERM SIGINT

wait $WARP_SVC_PID
