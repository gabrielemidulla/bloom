"""Shared fixtures: an API client backed by a rolled-back database session.

Tests need a PostgreSQL database reachable at `DATABASE_URL`, e.g. the one of
the local stack. Every test runs in a transaction that is rolled back, so no
data is left behind.
"""

from collections.abc import Iterator

from alembic import command
from alembic import config as alembic_config
from fastapi import testclient
import pytest
from sqlalchemy import orm

from app import db
from app import main


@pytest.fixture(scope="session", autouse=True)
def _migrated_database() -> None:
    """Brings the database schema up to date once per test run."""
    command.upgrade(alembic_config.Config("alembic.ini"), "head")


@pytest.fixture
def client() -> Iterator[testclient.TestClient]:
    """Yields an API client whose database writes are rolled back."""
    with db.get_engine().connect() as connection:
        transaction = connection.begin()
        session = orm.Session(
            bind=connection, join_transaction_mode="create_savepoint"
        )
        main.app.dependency_overrides[db.get_session] = lambda: session
        try:
            with testclient.TestClient(main.app) as test_client:
                yield test_client
        finally:
            main.app.dependency_overrides.clear()
            session.close()
            transaction.rollback()
