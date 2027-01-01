#!/usr/bin/env bash
# Smoke test of a built add-on image (run by CI for every architecture).
#   IMAGE=<tag> PLATFORM=<linux/amd64|linux/arm64> \
#   [EXPECTED_ARCH=<amd64|aarch64>] [EXPECTED_VERSION=<config.yaml version>] \
#   [APPARMOR_PROFILE=<loaded profile name>] \
#   bash tests/image/smoke.sh
# Non-native platforms run through QEMU (docker/setup-qemu-action).
set -euo pipefail

: "${IMAGE:?IMAGE is required}"
PLATFORM="${PLATFORM:-linux/amd64}"
NAME="tfk-smoke-$$"
HA_DIR=""
HA_DATA_DIR=""
AA_VOLUME="$NAME-apparmor"
# Capabilities the Supervisor no longer grants (new installations since 2026.12, all of
# them by 2027.05): the app must start, serve, report healthy and stop without them.
REDUCED_CAPS=(--cap-drop NET_RAW --cap-drop MKNOD --cap-drop AUDIT_WRITE --cap-drop SETFCAP)
# With APPARMOR_PROFILE, the app containers run confined like under the Supervisor.
SECURITY_OPTS=()
if [ -n "${APPARMOR_PROFILE:-}" ]; then
    SECURITY_OPTS=(--security-opt "apparmor=${APPARMOR_PROFILE}")
fi
# The log is French by default: the checks below read the English one, with its
# technical lines. Readable by root without CAP_DAC_OVERRIDE.
OPTIONS=$(mktemp)
echo '{"log_level": "info", "language": "en"}' >"$OPTIONS"
chmod 644 "$OPTIONS"
LOG_OPTS=(-e TFKM_LOG_DETAILS=1 -v "$OPTIONS:/data/options.json:ro")
WELL_KNOWN="/.well-known/appspecific/com.tesla.3p.public-key.pem"

cleanup() {
    docker logs "$NAME" >/tmp/tfk-smoke.log 2>&1 || true
    docker rm -f "$NAME" "$NAME-ha" "$NAME-crash" >/dev/null 2>&1 || true
    docker volume rm -f "$AA_VOLUME" >/dev/null 2>&1 || true
    rm -f -- "${OPTIONS:-}" "${PROBE:-}"
    if [ -n "$HA_DIR" ]; then rm -rf -- "$HA_DIR"; fi
    if [ -n "$HA_DATA_DIR" ]; then
        # The add-on runs as root and creates /config/keys as root on Linux.
        # Remove that test data from a container before removing the host temp dir.
        if [ -d "$HA_DATA_DIR/keys" ]; then
            docker run --rm --platform "$PLATFORM" -v "$HA_DATA_DIR:/cleanup" \
                --entrypoint sh "$IMAGE" -c 'rm -rf -- /cleanup/keys' >/dev/null
        fi
        rm -rf -- "$HA_DATA_DIR"
    fi
}
trap cleanup EXIT

# `docker logs ... | grep -q` is unreliable with pipefail: grep exits at the first
# match and docker logs then fails with SIGPIPE. Read the logs first.
logs_contain() {
    local container=$1 pattern=$2 logs
    logs=$(docker logs "$container" 2>&1)
    grep -q -- "$pattern" <<<"$logs"
}

echo "== Image platform and Home Assistant labels"
actual_platform=$(docker image inspect "$IMAGE" --format '{{.Os}}/{{.Architecture}}')
echo "platform: $actual_platform"
[ "$actual_platform" = "$PLATFORM" ] || { echo "::error::image platform $actual_platform != $PLATFORM"; exit 1; }
label() { docker image inspect "$IMAGE" --format "{{ index .Config.Labels \"$1\" }}"; }
if [ -n "${EXPECTED_ARCH:-}" ]; then
    [ "$(label io.hass.arch)" = "$EXPECTED_ARCH" ] || { echo "::error::io.hass.arch=$(label io.hass.arch), expected $EXPECTED_ARCH"; exit 1; }
fi
if [ -n "${EXPECTED_VERSION:-}" ]; then
    [ "$(label io.hass.version)" = "$EXPECTED_VERSION" ] || { echo "::error::io.hass.version=$(label io.hass.version), expected $EXPECTED_VERSION"; exit 1; }
fi
[ "$(label io.hass.type)" = "app" ] || { echo "::error::io.hass.type=$(label io.hass.type), expected app"; exit 1; }
echo "io.hass.arch=$(label io.hass.arch) io.hass.version=$(label io.hass.version)"

echo "== Python and dependency versions inside the image"
docker run --rm --platform "$PLATFORM" --entrypoint python3 "$IMAGE" -c '
import platform, sys
from importlib.metadata import version
print(sys.version.split()[0], platform.machine())
for pkg in ("fastapi", "starlette", "uvicorn", "cryptography", "httpx", "jinja2", "qrcode", "pillow"):
    print(f"{pkg}=={version(pkg)}")
'
docker run --rm --platform "$PLATFORM" --entrypoint pip3 "$IMAGE" check

echo "== Application modules import and generate a throw-away key"
docker run --rm --platform "$PLATFORM" --workdir /app -e DATA_DIR=/tmp/tfk \
    --entrypoint python3 "$IMAGE" -c '
import constants, domain_check, i18n, ingress, keys, main, migration, public_server
info = keys.generate_keypair()
assert info.exists and info.public_pem.startswith("-----BEGIN PUBLIC KEY-----")
print("ok", info.fingerprint)
'

echo "== Migration of 1.0.0 keys (legacy folder mounted read-only, run twice)"
legacy=$(mktemp -d)
expected=$(docker run --rm --platform "$PLATFORM" --workdir /app -e DATA_DIR=/legacy \
    -v "$legacy:/legacy" --entrypoint python3 "$IMAGE" \
    -c 'import keys; print(keys.generate_keypair().fingerprint)' 2>/dev/null | tail -1)
migrated=$(docker run --rm --platform "$PLATFORM" --workdir /app \
    -e DATA_DIR=/config/keys -e LEGACY_DATA_DIR=/homeassistant/tesla_fleet \
    -v "$legacy:/homeassistant/tesla_fleet:ro" --entrypoint sh "$IMAGE" -c '
python3 -m migration && python3 -m migration &&
python3 -c "import keys; i = keys.read_key_info(); print(i.state, i.fingerprint)"' | tail -1)
echo "legacy=$expected migrated=$migrated"
if [ -z "$expected" ] || [ "$migrated" != "ok $expected" ]; then
    echo "::error::migration failed"
    exit 1
fi

echo "== Container start (run.sh) and public endpoint"
docker run -d --name "$NAME" -e SUPERVISOR_TOKEN=smoke-token "${LOG_OPTS[@]}" "${REDUCED_CAPS[@]}" "${SECURITY_OPTS[@]}" --platform "$PLATFORM" -p 127.0.0.1:18099:8099 "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:18099/health >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
if [ "${ready:-0}" != 1 ]; then
    echo "::error::public server did not become healthy"
    docker logs "$NAME"
    exit 1
fi
# The Supervisor gives the token as a container variable; s6-overlay hides it from the CMD.
logs_contain "$NAME" "Supervisor API  : available" \
    || { echo "::error::run.sh did not get the container environment"; docker logs "$NAME"; exit 1; }
bounding=$(docker exec "$NAME" grep CapBnd /proc/self/status | awk '{print $2}')
echo "capability bounding set: $bounding"
[ "$bounding" = "00000000000405fb" ] || { echo "::error::unexpected capabilities $bounding"; exit 1; }
status=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18099${WELL_KNOWN}")
[ "$status" = "404" ] || { echo "::error::expected 404 before key generation, got $status"; exit 1; }
status=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18099/api/status)
[ "$status" = "404" ] || { echo "::error::admin API reachable on 8099 ($status)"; exit 1; }

if logs_contain "$NAME" "Traceback"; then
    echo "::error::traceback in container logs"
    docker logs "$NAME"
    exit 1
fi
echo "== Docker HEALTHCHECK reports healthy (no key, both servers answering)"
health=""
for _ in $(seq 1 120); do
    health=$(docker inspect -f '{{.State.Health.Status}}' "$NAME")
    [ "$health" = "healthy" ] && break
    sleep 1
done
if [ "$health" != "healthy" ]; then
    echo "::error::container health is '$health'"
    docker inspect -f '{{json .State.Health}}' "$NAME"
    exit 1
fi
if logs_contain "$NAME" "Rejected dashboard request"; then
    echo "::error::the health check is logged as a rejected dashboard request"
    exit 1
fi

echo "== docker stop: both servers stop and the container exits 0"
started=$(date +%s)
docker stop -t 10 "$NAME" >/dev/null
took=$(( $(date +%s) - started ))
code=$(docker inspect -f '{{.State.ExitCode}}' "$NAME")
echo "exit code $code after ${took}s"
docker logs "$NAME" 2>&1 | tail -n 5
[ "$code" = "0" ] || { echo "::error::exit code $code on docker stop (the Supervisor expects 0)"; exit 1; }
[ "$took" -lt 10 ] || { echo "::error::stop took ${took}s (killed by the timeout?)"; exit 1; }
logs_contain "$NAME" "Stop requested (SIGTERM)" \
    || { echo "::error::run.sh did not receive SIGTERM"; exit 1; }

echo "== Home Assistant key from a read-only mount"
HA_DIR=$(mktemp -d)
HA_DATA_DIR=$(mktemp -d)
openssl ecparam -name prime256v1 -genkey -noout -out "$HA_DIR/tesla_fleet.key"
openssl pkey -in "$HA_DIR/tesla_fleet.key" -pubout -out "$HA_DIR/expected-public.pem"
# Like on Home Assistant OS: a 0600 key owned by root, folders root can use without
# CAP_DAC_OVERRIDE (which the AppArmor profile does not grant).
chmod 755 "$HA_DIR"
chmod 777 "$HA_DATA_DIR"
docker run --rm --platform "$PLATFORM" -v "$HA_DIR:/ha" --entrypoint sh "$IMAGE" \
    -c 'chown 0:0 /ha/tesla_fleet.key && chmod 600 /ha/tesla_fleet.key'
docker run -d --name "$NAME-ha" "${REDUCED_CAPS[@]}" "${SECURITY_OPTS[@]}" --platform "$PLATFORM" -p 127.0.0.1:18098:8099 \
    -v "$HA_DIR:/homeassistant:ro" -v "$HA_DATA_DIR:/config" "$IMAGE" >/dev/null
ha_ready=0
for _ in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:18098/health >/dev/null 2>&1; then
        ha_ready=1
        break
    fi
    sleep 1
done
[ "$ha_ready" = 1 ] || { echo "::error::HA-key container did not start"; exit 1; }
curl -fsS "http://127.0.0.1:18098${WELL_KNOWN}" -o "$HA_DIR/served-public.pem"
cmp "$HA_DIR/expected-public.pem" "$HA_DIR/served-public.pem" \
    || { echo "::error::HA public key differs from derived key"; exit 1; }
[ ! -e "$HA_DATA_DIR/keys/private.pem" ] \
    || { echo "::error::HA private key copied into app_config"; exit 1; }
docker stop -t 10 "$NAME-ha" >/dev/null

if [ -n "${APPARMOR_PROFILE:-}" ]; then
    echo "== AppArmor: only the Tesla Fleet key is readable in Home Assistant's configuration"
    # Mounted read-write on purpose: only the profile can refuse the writes.
    docker volume create "$AA_VOLUME" >/dev/null
    docker run --rm --platform "$PLATFORM" -v "$AA_VOLUME:/ha" --entrypoint sh "$IMAGE" -c '
        mkdir /ha/.storage
        for f in tesla_fleet.key configuration.yaml secrets.yaml .storage/auth; do echo test >"/ha/$f"; done'
    PROBE=$(mktemp)
    cat >"$PROBE" <<'EOF'
echo "profile $(cat /proc/self/attr/current 2>/dev/null)"
try() { if "${@:2}" >/dev/null 2>&1; then echo "allowed $1"; else echo "denied $1"; fi; }
append() { : >>"$1"; }
try read-key cat /homeassistant/tesla_fleet.key
try write-key append /homeassistant/tesla_fleet.key
try create-file append /homeassistant/new
try read-configuration cat /homeassistant/configuration.yaml
try read-secrets cat /homeassistant/secrets.yaml
try list-storage ls /homeassistant/.storage
try read-storage cat /homeassistant/.storage/auth
try write-own-folder append /config/probe
exit 0
EOF
    chmod 644 "$PROBE"
    # /healthcheck.sh enters the confined profile of the app, and its bash reads BASH_ENV
    # first. Started from sh: a container's own entrypoint stays in the outer profile.
    probe() {
        docker run --rm "$@" "${REDUCED_CAPS[@]}" --platform "$PLATFORM" \
            -v "$AA_VOLUME:/homeassistant" -v "$PROBE:/tmp/probe.sh:ro" --tmpfs /config \
            -e BASH_ENV=/tmp/probe.sh --entrypoint sh "$IMAGE" -c '/healthcheck.sh; exit $?'
    }
    # Without the profile everything must work, otherwise a refusal below proves nothing.
    open=$(probe --security-opt apparmor=unconfined)
    if [ "$(grep -c '^allowed ' <<<"$open")" != 8 ] || grep -q '^denied ' <<<"$open"; then
        echo "::error::the probe fails without AppArmor"; echo "$open"; exit 1
    fi
    confined=$(probe "${SECURITY_OPTS[@]}")
    echo "$confined"
    expected="profile ${APPARMOR_PROFILE}//tesla_fleet_key_manager_app (enforce)
allowed read-key
denied write-key
denied create-file
denied read-configuration
denied read-secrets
denied list-storage
denied read-storage
allowed write-own-folder"
    [ "$confined" = "$expected" ] || { echo "::error::unexpected AppArmor access, expected:"; echo "$expected"; exit 1; }
fi

echo "== A crashed server is restarted, then repeated crashes stop the container"
docker run -d --name "$NAME-crash" -e TFKM_MAX_RESTARTS=1 "${LOG_OPTS[@]}" -p 127.0.0.1:18097:8099 "${REDUCED_CAPS[@]}" "${SECURITY_OPTS[@]}" --platform "$PLATFORM" "$IMAGE" >/dev/null
for _ in $(seq 1 90); do
    logs_contain "$NAME-crash" "\[info\] Ready:" && break
    sleep 1
done
docker exec "$NAME-crash" pkill -9 -f "uvicorn public_server:app"
restarted=0
for _ in $(seq 1 60); do
    if logs_contain "$NAME-crash" "exited unexpectedly (code=137); restarted" \
            && curl -fsS http://127.0.0.1:18097/health >/dev/null 2>&1; then
        restarted=1
        break
    fi
    sleep 1
done
[ "$restarted" = 1 ] || { echo "::error::crashed server not restarted"; docker logs "$NAME-crash"; exit 1; }
docker exec "$NAME-crash" pkill -9 -f "uvicorn public_server:app"
timeout 30 docker wait "$NAME-crash" >/dev/null || { echo "::error::container still running"; docker logs "$NAME-crash"; exit 1; }
code=$(docker inspect -f '{{.State.ExitCode}}' "$NAME-crash")
docker logs "$NAME-crash" 2>&1 | tail -n 5
[ "$code" != "0" ] || { echo "::error::exit code 0 after a crash"; exit 1; }
logs_contain "$NAME-crash" "The public server (port 8099) exited unexpectedly" \
    || { echo "::error::crash not reported"; exit 1; }

echo "Smoke test OK on $PLATFORM"
