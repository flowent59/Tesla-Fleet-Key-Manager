#!/usr/bin/env bash
set -e

# -----------------------------------------------------------------------------
# Tesla Fleet Key Manager - entrypoint
# -----------------------------------------------------------------------------

CONFIG_PATH=/data/options.json
# /config = this add-on's own folder (addon_config), i.e.
# /addon_configs/<repository>_tesla_fleet_key_manager on the host.
DATA_DIR=/config/keys
# Keys created by 1.0.0 (Home Assistant config folder, mapped read-only).
LEGACY_DATA_DIR=/homeassistant/tesla_fleet
PRIVATE_KEY="${DATA_DIR}/private.pem"
PUBLIC_KEY="${DATA_DIR}/public.pem"

# Read options (fallbacks if jq/options.json unavailable)
if [ -f "${CONFIG_PATH}" ]; then
    LOG_LEVEL=$(jq -r '.log_level // "info"' "${CONFIG_PATH}")
    PUBLIC_DOMAIN=$(jq -r '.public_domain // ""' "${CONFIG_PATH}")
    LANGUAGE=$(jq -r '.language // "auto"' "${CONFIG_PATH}")
    DEBUG=$(jq -r '.debug // false' "${CONFIG_PATH}")
else
    LOG_LEVEL="info"
    PUBLIC_DOMAIN=""
    LANGUAGE="auto"
    DEBUG="false"
fi

export LOG_LEVEL PUBLIC_DOMAIN LANGUAGE DEBUG
export DATA_DIR PRIVATE_KEY PUBLIC_KEY LEGACY_DATA_DIR

# Single source of truth for the Tesla path: app/constants.py
WELL_KNOWN_PATH=$(cd /app && python3 -c 'from constants import WELL_KNOWN_PATH; print(WELL_KNOWN_PATH)')

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║          Tesla Fleet Key Manager - Starting...              ║"
echo "║              Tesla Fleet setup made simple                  ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo "[info] Log level       : ${LOG_LEVEL}"
echo "[info] Public domain   : ${PUBLIC_DOMAIN:-<not configured>}"
echo "[info] Language        : ${LANGUAGE}"
echo "[info] Debug           : ${DEBUG}"
echo "[info] Data directory  : ${DATA_DIR}"
echo "[info] Public endpoint : :8099${WELL_KNOWN_PATH}"
echo "[info] Dashboard       : :8100 (HA ingress)"

# Create persistent data directory with strict perms
mkdir -p "${DATA_DIR}"
chmod 700 "${DATA_DIR}" || true

cd /app

# Move keys created by 1.0.0 into the add-on folder (idempotent, never touches
# the legacy copy). Refuse to start rather than run without the user's keys.
if ! python3 -m migration; then
    echo "[error] Key migration failed; see the messages above. Nothing was deleted."
    exit 1
fi

# Graceful shutdown — forward signals to children
trap 'echo "[info] Shutting down…"; kill -TERM $PUBLIC_PID $UI_PID 2>/dev/null || true; wait' TERM INT

# Map "trace" to "debug" for uvicorn
UVICORN_LOG_LEVEL="${LOG_LEVEL}"
[ "${UVICORN_LOG_LEVEL}" = "trace" ] && UVICORN_LOG_LEVEL="debug"
[ "${UVICORN_LOG_LEVEL}" = "notice" ] && UVICORN_LOG_LEVEL="info"
[ "${UVICORN_LOG_LEVEL}" = "fatal" ] && UVICORN_LOG_LEVEL="critical"

# Start PUBLIC server on port 8099 (Tesla well-known)
python3 -m uvicorn public_server:app \
    --host 0.0.0.0 \
    --port 8099 \
    --log-level "${UVICORN_LOG_LEVEL}" \
    --no-access-log &
PUBLIC_PID=$!

# Start INGRESS dashboard on port 8100.
# Not published on the host (see config.yaml); it only accepts connections from
# the Supervisor Ingress proxy (172.30.32.2, enforced in app/ingress.py).
# --no-proxy-headers: the client address is always the TCP peer, never a value
# taken from X-Forwarded-For.
python3 -m uvicorn main:app \
    --host 0.0.0.0 \
    --port 8100 \
    --no-proxy-headers \
    --log-level "${UVICORN_LOG_LEVEL}" \
    --no-access-log &
UI_PID=$!

echo "[info] Public server PID: ${PUBLIC_PID}"
echo "[info] Dashboard  PID   : ${UI_PID}"

# Wait for either process to exit
wait -n $PUBLIC_PID $UI_PID
EXIT_CODE=$?
echo "[warn] A child process exited (code=${EXIT_CODE}); stopping the other…"
kill -TERM $PUBLIC_PID $UI_PID 2>/dev/null || true
wait
exit $EXIT_CODE