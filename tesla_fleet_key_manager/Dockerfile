# Home Assistant maintained base image: multi-arch manifest (amd64, arm64) with a
# pinned CPython, immutable manifest digest and the HA musllinux wheel index.
# The FROM is a literal on purpose: since Supervisor 2026.04 build.yaml and
# BUILD_FROM are no longer used, and older Supervisors pass a BUILD_FROM
# without Python that must not replace this image.
FROM ghcr.io/home-assistant/base-python:3.13-alpine3.24@sha256:e14a9fedad75787271e3a782f7f8b041f7f198c3a768102d609163f8ce8018e4

# Passed by the Home Assistant Supervisor (local build) and by the CI/release workflows.
ARG BUILD_ARCH
ARG BUILD_VERSION

# S6_CMD_RECEIVE_SIGNALS: `docker stop` sends SIGTERM to run.sh (the CMD) rather
# than to s6's pid 1, so run.sh stops both servers cleanly and exits 0.
ENV LANG=C.UTF-8 \
    S6_CMD_RECEIVE_SIGNALS=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Tools used by run.sh (Python comes from the base-python image, /usr/local).
RUN apk add --no-cache \
        bash \
        curl \
        jq

# Python dependencies: fully pinned lock file, prebuilt wheels only (fail fast
# instead of trying to compile when a platform wheel is missing).
COPY app/requirements.txt /app/requirements.txt
RUN pip3 install --only-binary=:all: -r /app/requirements.txt \
    && pip3 check

COPY app /app

# Copy root filesystem (services, scripts)
COPY rootfs /

RUN chmod a+x /run.sh /healthcheck.sh

# Both servers must answer (never depends on the key). The Supervisor waits for
# "healthy" when starting the add-on, and its watchdog, when enabled, restarts
# an "unhealthy" one.
HEALTHCHECK --interval=15s --timeout=10s --start-period=60s --retries=3 \
    CMD ["/healthcheck.sh"]

EXPOSE 8099 8100

LABEL \
    io.hass.name="Tesla Fleet Key Manager" \
    io.hass.description="Tesla Fleet setup made simple" \
    io.hass.arch="${BUILD_ARCH}" \
    io.hass.type="addon" \
    io.hass.version="${BUILD_VERSION}" \
    maintainer="flowent59" \
    org.opencontainers.image.title="Tesla Fleet Key Manager" \
    org.opencontainers.image.description="Tesla Fleet setup made simple" \
    org.opencontainers.image.source="https://github.com/flowent59/Tesla-Fleet-Key-Manager" \
    org.opencontainers.image.licenses="MIT"

CMD ["/run.sh"]
