ARG BUILD_FROM
FROM ${BUILD_FROM}

ENV LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Install dependencies
RUN apk add --no-cache \
        python3 \
        py3-pip \
        openssl \
        curl \
        tzdata \
        jq \
        bash \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip

ENV PATH="/opt/venv/bin:$PATH"

# Copy Python app
COPY app/requirements.txt /app/requirements.txt
RUN /opt/venv/bin/pip install --no-cache-dir -r /app/requirements.txt

COPY app /app

# Copy root filesystem (services, scripts)
COPY rootfs /

RUN chmod a+x /run.sh

EXPOSE 8099 8100

LABEL \
    io.hass.name="Tesla Fleet Key Manager" \
    io.hass.description="Tesla Fleet setup made simple" \
    io.hass.arch="amd64|aarch64|armv7|armhf|i386" \
    io.hass.type="addon" \
    io.hass.version="1.0.0" \
    maintainer="flowent59"

CMD ["/run.sh"]