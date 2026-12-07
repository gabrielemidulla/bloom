"""Service settings, read from `BLOOM_MODELS_*` variables or a `.env` file."""

import functools
import pathlib
from typing import Annotated

import pydantic
import pydantic_settings

# apps/models/app/config.py -> the repository root holds `catalog/`.
_REPO_CATALOG = pathlib.Path(__file__).resolve().parents[3] / "catalog"


class Settings(pydantic_settings.BaseSettings):
    """Runtime configuration.

    Attributes:
        token: Shared secret core sends as `Authorization: Bearer <token>`.
        secret_key: Encrypts providers' API keys (core's `BLOOM_SECRET_KEY`);
            without it no provider with a key can be added.
        data_dir: Where blobs, the state database and engine logs live.
        catalog_dir: The curated catalog shipped with Bloom. Admins add local
            entries as YAML files in `<data_dir>/catalog`.
        llama_server: Path or name (looked up on PATH) of `llama-server`.
        sd_server: Path or name of stable-diffusion.cpp's `sd-server`; its
            shared libraries sit next to it.
        hf_token: Hugging Face token, needed only for gated repositories.
        hf_endpoint: Base URL files are downloaded from.
        context: Context size (tokens) engines run chat models with, capped
            at each model's own maximum.
        embed_context: Longest input (tokens) embedding models accept.
        keep_alive: Seconds an idle instance stays loaded, unless its role
            says otherwise.
        warm_for: Seconds an idle instance counts as in use after its last
            request: a model that needs its memory is given less of it
            rather than unload this one (a chat model between two turns).
        queue_max: Requests that may wait for memory at once; more get 429.
        queue_timeout: Seconds a request waits for memory before giving up.
        load_timeout: Seconds an engine may take to become healthy.
        engine_port: First local port tried for engine processes.
        ram_mb: Admin cap on the RAM Bloom may use, in MiB.
        gpu_mb: Admin cap on the memory Bloom may use on each GPU, in MiB,
            in NVML order (e.g. `[10240]`). An empty list hides all GPUs.
        log_level: Level of the root logger, e.g. `INFO` or `DEBUG`.
        pull: Catalog variants to download at start, comma-separated in
            `BLOOM_MODELS_PULL`: how a worker run alone on another
            machine is filled. Those present already complete at once.
    """

    model_config = pydantic_settings.SettingsConfigDict(
        env_parse_none_str="", env_prefix="BLOOM_MODELS_", env_file=".env"
    )

    token: pydantic.SecretStr
    secret_key: pydantic.SecretStr | None = None
    data_dir: pathlib.Path
    catalog_dir: pathlib.Path = _REPO_CATALOG
    llama_server: str = "llama-server"
    sd_server: str = "sd-server"
    hf_token: pydantic.SecretStr | None = None
    hf_endpoint: str = "https://huggingface.co"
    context: int = 8192
    embed_context: int = 2048
    keep_alive: int = 300
    warm_for: float = 300.0
    queue_max: int = 8
    queue_timeout: float = 300.0
    load_timeout: float = 300.0
    engine_port: int = 41000
    ram_mb: int | None = None
    gpu_mb: list[int] | None = None
    log_level: str = "INFO"
    pull: Annotated[list[str], pydantic_settings.NoDecode] = []

    @pydantic.field_validator("pull", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value


@functools.cache
def get_settings() -> Settings:
    """Returns the service settings, loaded once."""
    return Settings()
