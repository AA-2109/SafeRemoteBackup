# Multi-stage build: build tools stay in the builder, the runtime
# image runs as a non-root user with only what the app needs.
FROM python:3.11-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    python3-dev \
    libjpeg62-turbo-dev \
    zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /requirements.txt
RUN python -m venv /venv \
    && /venv/bin/pip install --no-cache-dir --prefer-binary \
        -r /requirements.txt

FROM python:3.11-slim-bookworm

# openssl is required by starting_script.sh for first-start cert
# generation; install it explicitly instead of assuming it exists.
RUN apt-get update && apt-get install -y --no-install-recommends \
    openssl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --no-create-home appuser \
    && mkdir -p /app /data/uploads /data/certs \
    && chown -R appuser:appuser /app /data

COPY --from=builder /venv /venv
ENV PATH="/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    UPLOAD_DIR=/data/uploads \
    UPLOAD_LOG=/data/upload_log.log \
    STATE_DB=/data/state.sqlite3 \
    CHUNK_DIR=/data/chunk-uploads \
    MAX_UPLOAD_MB=1024 \
    GUNICORN_WORKERS=2 \
    GUNICORN_THREADS=4 \
    TLS_CERT=/data/certs/cert.pem \
    TLS_KEY=/data/certs/key.pem

WORKDIR /app
COPY --chown=appuser:appuser app/ /app/

USER appuser
EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import os,ssl,urllib.request; ctx=ssl._create_unverified_context(); urllib.request.urlopen('https://127.0.0.1:%s/login' % os.getenv('CONTAINER_PORT','5000'), context=ctx, timeout=4)" || exit 1

CMD ["bash", "starting_script.sh"]
