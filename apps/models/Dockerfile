# bloom-models on top of the official llama.cpp server image, which supplies
# `llama-server` (and, in the CUDA variant, the CUDA runtime and cuBLAS).
# Build from the repository root, which holds the catalog:
#
#   docker build -f apps/models/Dockerfile .                          # CPU
#   docker build -f apps/models/Dockerfile \
#     --build-arg BASE=ghcr.io/ggml-org/llama.cpp:server-cuda-b13004 .  # CUDA
ARG BASE=ghcr.io/ggml-org/llama.cpp:server-b13004
FROM ${BASE}

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

# uv installs Python itself, so any base image works; the interpreter lives
# next to the virtualenv rather than in a cache.
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /srv/models
COPY apps/models/pyproject.toml apps/models/uv.lock apps/models/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --extra speech

COPY catalog /srv/catalog
COPY apps/models/app ./app

RUN useradd --system --create-home bloom \
    && mkdir /data \
    && chown bloom /data
# llama-server finds its shared libraries through the working directory in
# the base image; ours is elsewhere, so name /app explicitly.
ENV BLOOM_MODELS_DATA_DIR=/data \
    BLOOM_MODELS_CATALOG_DIR=/srv/catalog \
    BLOOM_MODELS_LLAMA_SERVER=/app/llama-server \
    LD_LIBRARY_PATH="/app${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

USER bloom
VOLUME /data
EXPOSE 4101
# Replaces the base image's check, which probes llama-server on port 8080.
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4101/healthz')"]
ENTRYPOINT []
# Core's `/events` stream to this one never ends by itself, and uvicorn waits
# for open responses before shutting down: the timeout cuts it.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "4101", "--timeout-graceful-shutdown", "5"]
