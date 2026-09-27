#!/usr/bin/env bash
# Smoke test of a built add-on image (run by CI for every architecture).
#   IMAGE=<tag> PLATFORM=<linux/amd64|linux/arm64> bash tests/image/smoke.sh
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

echo "== Image architecture"
docker image inspect "$IMAGE" --format '{{.Os}}/{{.Architecture}}'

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
import constants, domain_check, i18n, ingress, keys, main, public_server
info = keys.generate_keypair()
assert info.exists and info.public_pem.startswith("-----BEGIN PUBLIC KEY-----")
print("ok", info.fingerprint)
'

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
