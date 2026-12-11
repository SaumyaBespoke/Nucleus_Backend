# syntax=docker/dockerfile:1
# Nucleus backend (FastAPI) production image. See DEPLOYMENT.md, "Backend Docker image".
#
# Build:  docker build -t nucleus-api:<version> .
# No secrets or environment-specific values are baked in: DATABASE_URL, JWT_SECRET,
# CORS_ALLOW_ORIGINS, API keys and credential files are supplied at run time.

# Python 3.12.16 on Debian trixie, pinned by digest so rebuilds are reproducible.
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# --- build stage: install the dependencies into a virtual environment ----------------------
FROM ${PYTHON_IMAGE} AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Only requirements.txt first, so the dependency layer is reused when only code changes.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
RUN python -m pip uninstall --yes pip

# --- runtime stage --------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

RUN apt-get update \
    && apt-get upgrade -y --with-new-pkgs \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/local/bin/python -m pip uninstall --yes pip

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # Production checks are on unless explicitly overridden (see app_settings.py).
    APP_ENV=production \
    # Uploaded files; mount a persistent volume here.
    FILE_STORAGE_ROOT=/var/lib/nucleus/files \
    # One uvicorn worker: rate limits are kept in memory per process.
    WEB_CONCURRENCY=1 \
    # Trust X-Forwarded-* only from these addresses. 127.0.0.1 trusts no other host;
    # set it to the reverse proxy's address at run time.
    FORWARDED_ALLOW_IPS=127.0.0.1

# Unprivileged user with a fixed id (10001) so volume ownership is predictable.
RUN groupadd --system --gid 10001 nucleus \
    && useradd --system --uid 10001 --gid nucleus --no-create-home --home-dir /nonexistent \
       --shell /usr/sbin/nologin nucleus \
    && mkdir -p /var/lib/nucleus/files \
    && chown -R nucleus:nucleus /var/lib/nucleus

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
# Application code only (owned by root, read-only to the app user). Tests, scripts,
# local data and secrets are not copied; .dockerignore is a second line of defence.
COPY alembic.ini main.py database.py security.py error_handling.py app_settings.py ./
COPY alembic ./alembic
COPY endpoints ./endpoints
COPY models ./models
COPY schemas ./schemas
COPY services ./services
COPY utils ./utils
COPY workers ./workers
COPY scripts/create_first_admin.py ./scripts/create_first_admin.py

USER nucleus:nucleus
EXPOSE 8000

# Liveness only: /healthz does not touch the database, so a database outage does not
# make Docker restart the API. Dependency readiness is /readyz (used by Compose later).
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

# Exec form: uvicorn is PID 1 and receives SIGTERM directly. Graceful shutdown waits up to
# 75 s, longer than the 60 s AI turn deadline; give `docker stop` / Compose a grace period
# above that (90 s). --proxy-headers is on, but uvicorn trusts the headers only from
# FORWARDED_ALLOW_IPS. Exactly one worker: --workers 1 overrides WEB_CONCURRENCY, and the
# app refuses to start if WEB_CONCURRENCY says otherwise (with several workers uvicorn would
# keep restarting the refused workers instead of exiting).
CMD ["python", "-m", "uvicorn", "main:app", \
     "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--proxy-headers", \
     "--timeout-graceful-shutdown", "75", \
     "--no-server-header"]
