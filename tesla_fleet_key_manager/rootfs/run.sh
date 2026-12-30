#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# Tesla Fleet Key Manager - entrypoint
#
# Runs as the image CMD under s6-overlay (/init). With S6_CMD_RECEIVE_SIGNALS=1
# (Dockerfile) `docker stop` sends SIGTERM to this script first; it stops both
# servers and exits 0, which the Supervisor expects from a clean stop.
# If a server dies on its own once ready, it is started again while the other one
# keeps running. After MAX_RESTARTS within RESTART_WINDOW seconds, both are stopped
# and the script exits non-zero, so the container (and the add-on state) shows the
# failure and the Supervisor watchdog, when enabled, restarts the add-on.
#
# The TFKM_* variables only exist for the lifecycle tests (tests/test_run_lifecycle.py);
# Home Assistant never sets them.
# -----------------------------------------------------------------------------
set -e

# Stop requests are recorded and handled between steps: bash runs a trap only
# once the current foreground command (e.g. the migration) has finished.
STOP_SIGNAL=""
PUBLIC_PID=""
UI_PID=""
for sig in TERM INT QUIT HUP PWR; do
    # shellcheck disable=SC2064  # expand $sig now
    trap "STOP_SIGNAL=${sig}" "${sig}"
done
trap '' USR1 USR2

# s6-overlay starts the CMD with an empty environment and keeps the container's one
# (SUPERVISOR_TOKEN, PYTHONUNBUFFERED...) as files, one per variable.
for file in "${TFKM_CONTAINER_ENV:-/run/s6/container_environment}"/*; do
    name="${file##*/}"
    if [ -r "${file}" ] && [[ "${name}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] && [ -z "${!name+x}" ]; then
        export "${name}=$(<"${file}")"
    fi
done
unset file name

CONFIG_PATH="${TFKM_CONFIG_PATH:-/data/options.json}"
# /config = this add-on's own folder (app_config), i.e.
# /app_configs/<repository>_tesla_fleet_key_manager on the host.
DATA_DIR="${TFKM_DATA_DIR:-/config/keys}"
# Keys created by 1.0.0 (Home Assistant config folder, mapped read-only).
LEGACY_DATA_DIR="${TFKM_LEGACY_DATA_DIR:-/homeassistant/tesla_fleet}"
HOME_ASSISTANT_KEY_PATH="${TFKM_HA_KEY_PATH:-/homeassistant/tesla_fleet.key}"
PRIVATE_KEY="${DATA_DIR}/private.pem"
PUBLIC_KEY="${DATA_DIR}/public.pem"
APP_DIR="${TFKM_APP_DIR:-/app}"
PUBLIC_PORT="${TFKM_PUBLIC_PORT:-8099}"
UI_PORT="${TFKM_UI_PORT:-8100}"
# Time allowed for both servers to answer after start, and for them to exit
# after SIGTERM before SIGKILL (the Supervisor's own stop timeout is 10 s).
READY_TIMEOUT="${TFKM_READY_TIMEOUT:-60}"
STOP_GRACE="${TFKM_STOP_GRACE:-5}"
MAX_RESTARTS="${TFKM_MAX_RESTARTS:-3}"
RESTART_WINDOW="${TFKM_RESTART_WINDOW:-600}"
HEALTHCHECK="${TFKM_HEALTHCHECK:-/healthcheck.sh}"

# Read options (fallbacks if jq/options.json unavailable)
if [ -f "${CONFIG_PATH}" ]; then
    LOG_LEVEL=$(jq -r '.log_level // "info"' "${CONFIG_PATH}")
    PUBLIC_DOMAIN=$(jq -r '.public_domain // ""' "${CONFIG_PATH}")
    LANGUAGE=$(jq -r '.language // "auto"' "${CONFIG_PATH}")
    MONITORING_INTERVAL=$(jq -r '.monitoring_interval // 6' "${CONFIG_PATH}")
    DEBUG=$(jq -r '.debug // false' "${CONFIG_PATH}")
else
    LOG_LEVEL="info"
    PUBLIC_DOMAIN=""
    LANGUAGE="auto"
    MONITORING_INTERVAL="6"
    DEBUG="false"
fi

# The log is in French unless the "language" option is "en" (app/journal.py).
say() {  # level, English, French
    if [ "${LANGUAGE}" = "en" ]; then echo "[$1] $2"; else echo "[$1] $3"; fi
}
# Technical lines, only useful to look for a problem (log level "debug" or "trace").
detail() {
    case "${LOG_LEVEL}:${TFKM_LOG_DETAILS:-}" in
        debug:* | trace:* | *:1) echo "[debug] $1" ;;
    esac
}

export LOG_LEVEL PUBLIC_DOMAIN LANGUAGE MONITORING_INTERVAL DEBUG
export DATA_DIR PRIVATE_KEY PUBLIC_KEY LEGACY_DATA_DIR HOME_ASSISTANT_KEY_PATH

# Single source of truth for the Tesla path: app/constants.py
WELL_KNOWN_PATH=$(cd "${APP_DIR}" && python3 -c 'from constants import WELL_KNOWN_PATH; print(WELL_KNOWN_PATH)')

echo "=== Tesla Fleet Key Manager ==="
say info "Starting..." "Démarrage..."
if [ "${MONITORING_INTERVAL}" = "0" ]; then
    say info "Automatic check: off (every 0 h)" "Contrôle automatique : désactivé"
else
    say info "Automatic check: every ${MONITORING_INTERVAL} h" \
        "Contrôle automatique : toutes les ${MONITORING_INTERVAL} h"
fi
detail "Log level       : ${LOG_LEVEL}"
detail "Language        : ${LANGUAGE}"
detail "Supervisor API  : $([ -n "${SUPERVISOR_TOKEN}" ] && echo available || echo "not available")"
detail "Debug           : ${DEBUG}"
detail "Data directory  : ${DATA_DIR}"
detail "Public endpoint : :${PUBLIC_PORT}${WELL_KNOWN_PATH}"
detail "Dashboard       : :${UI_PORT} (HA ingress)"

# Create persistent data directory with strict perms
mkdir -p "${DATA_DIR}"
chmod 700 "${DATA_DIR}" || true

cd "${APP_DIR}"

# Move keys created by 1.0.0 into the add-on folder (idempotent, never touches
# the legacy copy). Refuse to start rather than run without the user's keys.
if ! python3 -m migration; then
    say error "Key migration failed; see the messages above. Nothing was deleted." \
        "Reprise des anciennes clés impossible, voir les messages ci-dessus. Rien n'a été supprimé."
    exit 1
fi

stop_requested() {
    if [ -n "${STOP_SIGNAL}" ]; then
        say info "Stop requested (SIG${STOP_SIGNAL})" "Arrêt demandé (SIG${STOP_SIGNAL})"
        return 0
    fi
    return 1
}

if stop_requested; then
    exit 0
fi

# Map "trace" to "debug" for uvicorn
UVICORN_LOG_LEVEL="${LOG_LEVEL}"
[ "${UVICORN_LOG_LEVEL}" = "trace" ] && UVICORN_LOG_LEVEL="debug"
# The servers' own "Uvicorn running on..." lines are noise: only their warnings.
[ "${UVICORN_LOG_LEVEL}" = "notice" ] && UVICORN_LOG_LEVEL="info"
[ "${UVICORN_LOG_LEVEL}:${TFKM_LOG_DETAILS:-}" = "info:" ] && UVICORN_LOG_LEVEL="warning"
[ "${UVICORN_LOG_LEVEL}" = "fatal" ] && UVICORN_LOG_LEVEL="critical"

# Start PUBLIC server (Tesla well-known). It answers the Internet: the Supervisor
# token is only given to the dashboard (MQTT broker credentials, app/mqtt.py).
start_public() {
    env -u SUPERVISOR_TOKEN -u HASSIO_TOKEN python3 -m uvicorn public_server:app \
        --host 0.0.0.0 \
        --port "${PUBLIC_PORT}" \
        --log-level "${UVICORN_LOG_LEVEL}" \
        --timeout-graceful-shutdown 3 \
        --no-access-log &
    PUBLIC_PID=$!
}

# Start INGRESS dashboard.
# Not published on the host (see config.yaml); it only accepts connections from
# the Supervisor Ingress proxy (172.30.32.2, enforced in app/ingress.py).
# --no-proxy-headers: the client address is always the TCP peer, never a value
# taken from X-Forwarded-For.
start_dashboard() {
    python3 -m uvicorn main:app \
        --host 0.0.0.0 \
        --port "${UI_PORT}" \
        --no-proxy-headers \
        --log-level "${UVICORN_LOG_LEVEL}" \
        --timeout-graceful-shutdown 3 \
        --no-access-log &
    UI_PID=$!
}

start_public
start_dashboard

detail "Public server PID: ${PUBLIC_PID}"
detail "Dashboard  PID   : ${UI_PID}"

alive() { [ -n "$1" ] && kill -0 "$1" 2>/dev/null; }

# Stop both servers: SIGTERM, then SIGKILL after STOP_GRACE seconds.
stop_servers() {
    local pid waited=0
    for pid in "${PUBLIC_PID}" "${UI_PID}"; do
        alive "${pid}" && kill -TERM "${pid}" 2>/dev/null
    done
    while alive "${PUBLIC_PID}" || alive "${UI_PID}"; do
        if [ "${waited}" -ge $((STOP_GRACE * 10)) ]; then
            say warn "A server did not stop within ${STOP_GRACE}s; killing it" \
                "Un serveur ne s'est pas arrêté en ${STOP_GRACE} s, arrêt forcé"
            for pid in "${PUBLIC_PID}" "${UI_PID}"; do
                alive "${pid}" && kill -KILL "${pid}" 2>/dev/null
            done
            break
        fi
        sleep 0.1
        waited=$((waited + 1))
    done
    # Reap both children (no zombies); their status no longer matters.
    wait "${PUBLIC_PID}" "${UI_PID}" 2>/dev/null || true
}

clean_stop() {
    stop_servers
    say info "Stopped" "App arrêtée"
    exit 0
}

# A server exited on its own: report which one, stop the other, exit non-zero.
server_died() {
    local code=$1 name port
    # s6 or `docker stop` may signal every process at once: a stop request
    # that arrives together with the servers' exit is still a clean stop.
    sleep 0.5
    stop_requested && clean_stop
    if ! alive "${PUBLIC_PID}"; then
        name="public server (port ${PUBLIC_PORT})"
        port="public (port ${PUBLIC_PORT})"
    else
        name="dashboard (port ${UI_PORT})"
        port="de la page (port ${UI_PORT})"
    fi
    say error "The ${name} exited unexpectedly (code=${code}); stopping the add-on" \
        "Le serveur ${port} s'est arrêté de façon inattendue (code=${code}), arrêt de l'app"
    stop_servers
    # Never report success for an unexpected exit, so the add-on shows as failed.
    [ "${code}" -eq 0 ] && code=1
    exit "${code}"
}

# Start again the server(s) that died. Fails once there were too many restarts
# within the window: the cause is then not a passing one.
RESTARTS=()
restart_dead_servers() {
    local code=$1 at recent=()
    for at in "${RESTARTS[@]}"; do
        [ $((SECONDS - at)) -lt "${RESTART_WINDOW}" ] && recent+=("${at}")
    done
    RESTARTS=("${recent[@]}")
    [ "${#RESTARTS[@]}" -lt "${MAX_RESTARTS}" ] || return 1
    RESTARTS+=("${SECONDS}")
    sleep 0.5  # a stop request may arrive together with the exit, see server_died
    stop_requested && clean_stop
    if ! alive "${PUBLIC_PID}"; then
        start_public
        say warn "The public server (port ${PUBLIC_PORT}) exited unexpectedly (code=${code}); restarted, PID: ${PUBLIC_PID}" \
            "Le serveur public (port ${PUBLIC_PORT}) a planté (code=${code}), il a été relancé"
    fi
    if ! alive "${UI_PID}"; then
        start_dashboard
        say warn "The dashboard (port ${UI_PORT}) exited unexpectedly (code=${code}); restarted, PID: ${UI_PID}" \
            "La page de l'app (port ${UI_PORT}) a planté (code=${code}), elle a été relancée"
    fi
}

# From here on, exit codes are handled explicitly.
set +e

# Readiness: both servers must answer before the add-on is reported as started.
ready=0
for _ in $(seq 1 $((READY_TIMEOUT * 2))); do
    stop_requested && clean_stop
    if ! alive "${PUBLIC_PID}" || ! alive "${UI_PID}"; then
        break
    fi
    if TFKM_PUBLIC_PORT="${PUBLIC_PORT}" TFKM_UI_PORT="${UI_PORT}" \
            "${HEALTHCHECK}" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 0.5
done
if [ "${ready}" != 1 ]; then
    if ! alive "${PUBLIC_PID}" || ! alive "${UI_PID}"; then
        # One of them could not start (port in use, import error...).
        wait -n "${PUBLIC_PID}" "${UI_PID}"
        server_died $?
    fi
    say error "The servers did not answer within ${READY_TIMEOUT}s; stopping the add-on" \
        "L'app ne répond pas après ${READY_TIMEOUT} s, arrêt"
    stop_servers
    exit 1
fi
say info "Ready: public endpoint on :${PUBLIC_PORT}, dashboard on :${UI_PORT}" \
    "Prêt : l'app répond (port ${PUBLIC_PORT} pour Tesla, page via Home Assistant)"

# Supervise: wait for either server to exit, or for a stop request.
while true; do
    wait -n "${PUBLIC_PID}" "${UI_PID}"
    code=$?
    stop_requested && clean_stop
    # wait -n returns > 128 when interrupted by a signal we do not stop on.
    if alive "${PUBLIC_PID}" && alive "${UI_PID}"; then
        continue
    fi
    restart_dead_servers "${code}" && continue
    server_died "${code}"
done
