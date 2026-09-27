#!/usr/bin/env bash
# Liveness of both HTTP servers: Docker HEALTHCHECK (see Dockerfile) and the
# readiness check of run.sh.
#
# It only tells whether the servers answer. It never looks at the key: a
# missing or damaged key is shown in the dashboard and must not make the
# Supervisor restart the add-on in a loop.
PUBLIC_PORT="${TFKM_PUBLIC_PORT:-8099}"
UI_PORT="${TFKM_UI_PORT:-8100}"

check() {
    local name=$1 url=$2 body
    if ! body=$(curl -fsS --max-time 3 "${url}" 2>&1) || [ "${body}" != "ok" ]; then
        echo "${name} not healthy: ${body}"
        return 1
    fi
}

check "public server" "http://127.0.0.1:${PUBLIC_PORT}/health" || exit 1
# The dashboard answers /api/health to loopback clients only (app/ingress.py);
# every other path stays reserved to Home Assistant Ingress.
check "dashboard" "http://127.0.0.1:${UI_PORT}/api/health" || exit 1
echo "ok"
