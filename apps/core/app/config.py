"""Settings of core, read from `BLOOM_*` environment variables or `.env`."""

import functools
import pathlib

import pydantic_settings

# `<repo>/modules` when core runs from a checkout (`<repo>/apps/core/app`).
_REPO_MODULES_DIR = (
    pathlib.Path(__file__).resolve().parents[1].parent.parent / "modules"
)


class Settings(pydantic_settings.BaseSettings):
    """Runtime configuration.

    Attributes:
        database_url: SQLAlchemy URL of the PostgreSQL database.
        secret_key: Signs short-lived module UI tokens. Keep it private.
        data_dir: Where core keeps installed modules, their virtualenvs,
            data and logs.
        modules_dir: Directory of first-party modules, discovered at startup.
        core_url: Base URL at which module processes reach core.
        models_url: Base URL of the model manager.
        models_token: Shared secret the model manager expects from core.
        public_url: The address people use to reach Bloom, if known. Used in
            invitation links and device pairing codes.
        setup_token: If set, creating the first admin requires it.
        instance_name: Name of this Bloom, shown when pairing a device.
        web_dir: Built dashboard to serve at `/`, if it exists.
        sdk_js_dir: Built `@bloom/sdk` to serve at `/sdk/v1/`, if it exists.
        log_level: Level of the root logger, e.g. `INFO` or `DEBUG`.
        core_socket: Unix socket core also listens on, for sandboxed
            modules; the launcher sets it.
        egress_port: Port of the egress proxy on 127.0.0.1, through which
            sandboxed modules reach the hosts they declare.
        allow_unconfined_network: Run modules that ask for network access
            even where the kernel cannot confine it to their hosts.
    """

    model_config = pydantic_settings.SettingsConfigDict(
        env_prefix="BLOOM_", env_file=".env", extra="ignore"
    )

    database_url: str
    secret_key: str
    data_dir: pathlib.Path = pathlib.Path("/data")
    modules_dir: pathlib.Path = _REPO_MODULES_DIR
    core_url: str = "http://127.0.0.1:4100"
    models_url: str = "http://models:4101"
    models_token: str = ""
    public_url: str = ""
    setup_token: str = ""
    instance_name: str = "Bloom"
    web_dir: pathlib.Path = pathlib.Path("/app/web")
    sdk_js_dir: pathlib.Path = pathlib.Path("/app/sdk-js")
    log_level: str = "INFO"
    core_socket: str = ""
    egress_port: int = 4180
    allow_unconfined_network: bool = False


@functools.cache
def get_settings() -> Settings:
    """Returns the settings, loaded once."""
    return Settings()
