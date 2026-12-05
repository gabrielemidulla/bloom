"""Application settings, read from the environment or a `.env` file."""

import functools

import pydantic_settings


class Settings(pydantic_settings.BaseSettings):
    """Runtime configuration.

    Attributes:
        database_url: SQLAlchemy URL of the PostgreSQL database.
        log_level: Level of the root logger, e.g. `INFO` or `DEBUG`.
    """

    model_config = pydantic_settings.SettingsConfigDict(env_file=".env")

    database_url: str
    log_level: str = "INFO"


@functools.cache
def get_settings() -> Settings:
    """Returns the application settings, loaded once."""
    return Settings()
