#!/usr/bin/env bash
# Smoke test of a built add-on image (run by CI for every architecture).
#   IMAGE=<tag> PLATFORM=<linux/amd64|linux/arm64> \
#   [EXPECTED_ARCH=<amd64|aarch64>] [EXPECTED_VERSION=<config.yaml version>] \
#   bash tests/image/smoke.sh
# Non-native platforms run through QEMU (docker/setup-qemu-action).
set -euo pipefail

: "${IMAGE:?IMAGE is required}"
PLATFORM="${PLATFORM:-linux/amd64}"
NAME="tfk-smoke-$$"
WELL_KNOWN="/.well-known/appspecific/com.tesla.3p.public-key.pem"

cleanup() {
    docker logs "$NAME" >/tmp/tfk-smoke.log 2>&1 || true
    docker rm -f "$NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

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
[ -n "$expected" ] && [ "$migrated" = "ok $expected" ] || { echo "::error::migration failed"; exit 1; }

echo "== Container start (run.sh) and public endpoint"
docker run -d --name "$NAME" --platform "$PLATFORM" -p 127.0.0.1:18099:8099 "$IMAGE" >/dev/null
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
status=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18099${WELL_KNOWN}")
[ "$status" = "404" ] || { echo "::error::expected 404 before key generation, got $status"; exit 1; }
status=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18099/api/status)
[ "$status" = "404" ] || { echo "::error::admin API reachable on 8099 ($status)"; exit 1; }

if docker logs "$NAME" 2>&1 | grep -q "Traceback"; then
    echo "::error::traceback in container logs"
    docker logs "$NAME"
    exit 1
fi
echo "Smoke test OK on $PLATFORM"
