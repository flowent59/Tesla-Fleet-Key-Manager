ARG BUILD_FROM
FROM ${BUILD_FROM}

# Passed by the Home Assistant Supervisor (local build) and by the CI/release workflows.
ARG BUILD_ARCH
ARG BUILD_VERSION

ENV LANG=C.UTF-8 \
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

RUN chmod a+x /run.sh

EXPOSE 8099 8100

LABEL \
    io.hass.name="Tesla Fleet Key Manager" \
    io.hass.description="Tesla Fleet setup made simple" \
    io.hass.arch="${BUILD_ARCH}" \
    io.hass.type="addon" \
    io.hass.version="${BUILD_VERSION}" \
    maintainer="flowent59"

CMD ["/run.sh"]
