# bloom-models on top of the official llama.cpp server image, which supplies
# `llama-server` (and, in the CUDA variant, the CUDA runtime and cuBLAS), with
# stable-diffusion.cpp's `sd-server` copied from its official image: the
# Vulkan build on CPU hosts (its CPU backends need no GPU), the CUDA build
# for NVIDIA. Build from the repository root, which holds the catalog:
#
#   docker build -f apps/models/Dockerfile .                          # CPU
#   docker build -f apps/models/Dockerfile \
#     --build-arg BASE=ghcr.io/ggml-org/llama.cpp:server-cuda-b13004 \
#     --build-arg SD=ghcr.io/leejet/stable-diffusion.cpp:master-cuda@sha256:91b7d54d995a8378bc100070a8f3a9e436195e284d66962764067f05c606001b .  # CUDA
ARG BASE=ghcr.io/ggml-org/llama.cpp:server-b13004
ARG SD=ghcr.io/leejet/stable-diffusion.cpp:master-vulkan@sha256:206af2f1278cccb352c18bbff807a50d280af57a07437911b71ab6d2326b4473
FROM ${SD} AS sd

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

# sd-server and its own ggml, kept apart from llama-server's.
COPY --from=sd /sd.cpp/bin /opt/sd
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
    BLOOM_MODELS_SD_SERVER=/opt/sd/sd-server \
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
