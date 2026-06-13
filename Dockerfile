# syntax=docker/dockerfile:1

# --- Builder: resolve deps from the lock file into a clean venv -------------
FROM python:3.14-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    POETRY_VERSION=2.4.1

RUN pip install "poetry==${POETRY_VERSION}" poetry-plugin-export

WORKDIR /app
COPY pyproject.toml poetry.lock ./

# Export the locked production dependencies and install them into /venv.
RUN poetry export --without dev --without-hashes -f requirements.txt -o requirements.txt \
    && python -m venv /venv \
    && /venv/bin/pip install --no-cache-dir -r requirements.txt

# --- Runtime: slim image, non-root, arbitrary-UID friendly (GID 0) ----------
FROM python:3.14-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/venv/bin:$PATH" \
    AMPARI_DATA_DIR=/data \
    AMPARI_PORT=9000

# A fixed non-root user; runtime UID may be overridden with --user <uid>:0.
RUN useradd --uid 1001 --gid 0 --create-home --shell /usr/sbin/nologin app

COPY --from=builder /venv /venv

WORKDIR /app
COPY ampari ./ampari
COPY alembic.ini ./

# Writable paths are group-owned by GID 0 and group-writable so an arbitrary
# UID running with GID 0 can write.
RUN mkdir -p /data \
    && chgrp -R 0 /data /app \
    && chmod -R g=u /data /app

USER 1001:0
VOLUME ["/data"]
EXPOSE 9000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:9000/healthz').status==200 else 1)" || exit 1

CMD ["python", "-m", "ampari.main"]
