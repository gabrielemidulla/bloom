# bloom-core: the API, the module supervisor, the dashboard, the module UI
# SDK and the first-party module UIs. Build from the repository root, which
# holds the modules and SDKs:
#
#   docker build -f apps/core/Dockerfile .
#
# The image mirrors the repository layout under /srv/bloom, so first-party
# modules find the Python SDK at the relative path their pyproject names.

FROM node:24-slim AS web

ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable
WORKDIR /src
# The pnpm workspace: @bloom/ui, the dashboard and the first-party module UIs.
# Module UIs are built here, not committed (their dist is gitignored).
COPY package.json pnpm-workspace.yaml pnpm-lock.yaml ./
COPY packages/ui packages/ui
COPY apps/web apps/web
COPY modules modules
RUN pnpm install --frozen-lockfile && pnpm --recursive build \
    && mkdir /out \
    && for ui in modules/*/ui; do \
        mkdir -p "/out/$ui" && cp -r "$ui/dist" "/out/$ui/"; \
    done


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

# Each module's virtualenv, uv cache and any Python uv installs for it live
# in /data, apart from every other module's (see app/supervisor.py).
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    BLOOM_DATA_DIR=/data \
    BLOOM_WEB_DIR=/srv/web \
    BLOOM_SDK_JS_DIR=/srv/sdk-js \
    BLOOM_LAUNCHER_SOCKET=/run/bloom/launcher/launcher.sock

WORKDIR /srv/bloom/apps/core
COPY apps/core/pyproject.toml apps/core/uv.lock apps/core/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

COPY --from=source /srv/bloom /srv/bloom
COPY --from=web /out/modules /srv/bloom/modules
COPY --from=web /src/apps/web/build/client /srv/web
COPY --from=web /src/packages/ui/dist /srv/sdk-js
COPY apps/core/alembic.ini ./
COPY apps/core/migrations ./migrations
COPY apps/core/app ./app

# Sandboxed modules cannot write next to their code, so first-party code is
# compiled here.
RUN python -m compileall -q /srv/bloom/modules /srv/bloom/packages/sdk-py \
    && useradd --system --create-home bloom \
    && mkdir /data /run/bloom \
    && chown bloom /data /run/bloom
VOLUME /data
EXPOSE 4100
HEALTHCHECK --interval=10s --timeout=3s --start-period=30s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4100/healthz')"]
# The image runs core, as `bloom`: one process, with the module supervisor,
# sessions of modules and the event broker in its memory. What it writes is
# its own (umask 027): modules run as other users. The same image is the
# sandbox service (compose.yaml): `python -m app.launcher` as root, with no
# network, starting each module as a user of its own for core.
USER bloom
CMD ["sh", "-c", "umask 027 && alembic upgrade head && exec python -m app.serve"]
