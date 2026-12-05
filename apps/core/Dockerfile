# bloom-core: the API, the module supervisor, the dashboard and the module
# UI SDK. Build from the repository root, which holds the modules and SDKs:
#
#   docker build -f apps/core/Dockerfile .
#
# The image mirrors the repository layout under /srv/bloom, so first-party
# modules find the Python SDK at the relative path their pyproject names.

FROM node:24-slim AS web

ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable
WORKDIR /src
COPY packages/sdk-js packages/sdk-js
COPY apps/web apps/web
# Host builds and dependencies, if the context has them, are rebuilt here.
RUN rm -rf packages/sdk-js/node_modules packages/sdk-js/dist \
        apps/web/node_modules apps/web/build \
    && cd packages/sdk-js && pnpm install --frozen-lockfile && pnpm build \
    && cd ../../apps/web && pnpm install --frozen-lockfile && pnpm build


FROM python:3.15-slim AS source

COPY packages/sdk-py /srv/bloom/packages/sdk-py
COPY modules /srv/bloom/modules
RUN find /srv/bloom \( -name .venv -o -name .bloom -o -name __pycache__ \
        -o -name .ruff_cache -o -name .pytest_cache \) -prune \
        -exec rm -rf {} +


FROM python:3.15-slim

# Modules are installed with git and run with uv, at runtime.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

# Module virtualenvs, the uv cache and any Python uv installs for modules
# live in /data, next to the modules themselves.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/data/python \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    BLOOM_DATA_DIR=/data \
    BLOOM_WEB_DIR=/srv/web \
    BLOOM_SDK_JS_DIR=/srv/sdk-js

WORKDIR /srv/bloom/apps/core
COPY apps/core/pyproject.toml apps/core/uv.lock apps/core/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

COPY --from=source /srv/bloom /srv/bloom
COPY --from=web /src/apps/web/build/client /srv/web
COPY --from=web /src/packages/sdk-js/dist /srv/sdk-js
COPY apps/core/alembic.ini ./
COPY apps/core/migrations ./migrations
COPY apps/core/app ./app

RUN useradd --system --create-home bloom \
    && mkdir /data \
    && chown bloom /data
USER bloom
VOLUME /data
EXPOSE 4100
HEALTHCHECK --interval=10s --timeout=3s --start-period=30s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4100/healthz')"]
# One process: the module supervisor, sessions of modules and the event
# broker live in its memory. uvicorn waits for open responses before the app's
# shutdown runs, and a dashboard's `/events` stream never ends by itself: the
# timeout cuts such streams (browsers reconnect) instead of hanging the stop.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 4100 --proxy-headers --timeout-graceful-shutdown 5"]
