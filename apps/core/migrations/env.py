"""Alembic migration environment."""

from logging import config as logging_config

from alembic import context
import sqlalchemy

from app import config
from app import db
from app import models  # noqa: F401  Registers the models on db.Base.

_alembic_config = context.config
if _alembic_config.config_file_name is not None:
    logging_config.fileConfig(_alembic_config.config_file_name)

_DATABASE_URL = config.get_settings().database_url


def run_migrations_offline() -> None:
    """Emits the migration SQL to stdout without connecting."""
    context.configure(
        url=_DATABASE_URL,
        target_metadata=db.Base.metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Runs the migrations against the database."""
    engine = sqlalchemy.create_engine(
        _DATABASE_URL, poolclass=sqlalchemy.NullPool
    )
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=db.Base.metadata
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
