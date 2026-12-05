"""Database engine and per-request sessions."""

from collections.abc import Iterator
import functools

import sqlalchemy
from sqlalchemy import orm

from app import config


class Base(orm.DeclarativeBase):
    """Base class of every ORM model."""


@functools.cache
def get_engine() -> sqlalchemy.Engine:
    """Returns the database engine, created on first use.

    It is not created at import, so that importing the app (e.g. to export its
    OpenAPI schema) needs no database settings.

    Returns:
        The engine shared by every session.
    """
    return sqlalchemy.create_engine(
        config.get_settings().database_url, pool_pre_ping=True
    )


def get_session() -> Iterator[orm.Session]:
    """Yields a session that is closed once the request is done.

    Yields:
        A new database session.
    """
    with orm.Session(get_engine(), expire_on_commit=False) as session:
        yield session
