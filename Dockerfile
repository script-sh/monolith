FROM ghcr.io/astral-sh/uv:0.10.4@sha256:4cac394b6b72846f8a85a7a0e577c6d61d4e17fe2ccee65d9451a8b3c9efb4ac AS uv

FROM python:3.14-slim@sha256:a7fb1e634c4a578f9e0bd6327f11a3cde11b7a9395f48e24360c0988bcc5c2bc AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.14-slim@sha256:a7fb1e634c4a578f9e0bd6327f11a3cde11b7a9395f48e24360c0988bcc5c2bc AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder --chown=root:root /app/.venv ./.venv
COPY --chown=root:root src ./src
COPY --chown=root:root alembic.ini ./
COPY --chown=root:root docker/postgres-init/assistant-grants.sql ./docker/postgres-init/assistant-grants.sql
COPY --chown=root:root docker/postgres-init/app-grants.sql ./docker/postgres-init/app-grants.sql

USER 10001:10001

EXPOSE 8000

# Host: localhost is sent explicitly. TrustedHostMiddleware answers 400 to an unlisted
# Host, so probing by IP would mark the container unhealthy forever in any deployment
# whose ALLOWED_HOSTS names real hostnames.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; r = urllib.request.Request('http://127.0.0.1:8000/health', headers={'Host': 'localhost'}); sys.exit(0 if urllib.request.urlopen(r, timeout=2).status == 200 else 1)"]

# --timeout-keep-alive 95: Traefik keeps idle backend connections for 90 s by default, and reusing
# one that uvicorn already closed (its default is 5 s) is a random 502, /pull included. Outliving
# Traefik's pool here needs no change at the edge. --limit-concurrency 500 is per worker (two of
# them): past it uvicorn answers 503 instead of accepting tasks until the 768 MiB container is
# killed; 500 leaves room for the agents' 30 s long polls and the SSE streams, which stay open.
CMD ["uvicorn", "src.app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--timeout-keep-alive", "95", "--limit-concurrency", "500", "--backlog", "512"]
