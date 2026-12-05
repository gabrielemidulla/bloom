"""Tests of the module database and its migrations."""

import pathlib
import sqlite3

import pytest

from bloom_sdk import db


@pytest.fixture
def database(tmp_path: pathlib.Path) -> db.Database:
    """Returns a database in a temporary directory."""
    return db.Database(tmp_path / "data" / "module.sqlite3")


@pytest.fixture
def migrations(tmp_path: pathlib.Path) -> pathlib.Path:
    """Returns a migrations directory with one migration."""
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "0001_notes.sql").write_text(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL);"
    )
    return directory


def test_migrations_apply_once_in_order(
    database: db.Database, migrations: pathlib.Path
) -> None:
    (migrations / "0002_tags.sql").write_text(
        "ALTER TABLE notes ADD COLUMN tag TEXT;"
    )

    first = database.migrate(migrations)
    second = database.migrate(migrations)

    assert first == [1, 2]
    assert second == []


def test_failed_migration_is_rolled_back(
    database: db.Database, migrations: pathlib.Path
) -> None:
    (migrations / "0002_broken.sql").write_text(
        "CREATE TABLE tags (id INTEGER);\nTHIS IS NOT SQL;"
    )

    with pytest.raises(db.MigrationError, match="0002_broken.sql failed"):
        database.migrate(migrations)
    (migrations / "0002_broken.sql").write_text("CREATE TABLE tags (id INT);")

    assert database.migrate(migrations) == [2]


def test_deleted_migration_is_refused(
    database: db.Database, migrations: pathlib.Path
) -> None:
    database.migrate(migrations)
    (migrations / "0001_notes.sql").unlink()

    with pytest.raises(db.MigrationError, match="forward-only"):
        database.migrate(migrations)


def test_misnamed_and_duplicate_migrations_are_refused(
    migrations: pathlib.Path,
) -> None:
    (migrations / "notes.sql").write_text("")
    with pytest.raises(db.MigrationError, match="<number>_<name>.sql"):
        db.list_migrations(migrations)
    (migrations / "notes.sql").unlink()
    (migrations / "1_again.sql").write_text("")

    with pytest.raises(db.MigrationError, match="share the number 1"):
        db.list_migrations(migrations)


async def test_queries(database: db.Database, migrations: pathlib.Path) -> None:
    database.migrate(migrations)

    inserted = await database.execute(
        "INSERT INTO notes (text) VALUES (?), (?)", ("a", "b")
    )
    rows = await database.fetchall("SELECT text FROM notes ORDER BY id")
    row = await database.fetchone(
        "SELECT id FROM notes WHERE text = :text", {"text": "b"}
    )
    missing = await database.fetchone("SELECT id FROM notes WHERE id = 99")

    assert inserted == len(rows)
    assert rows == [{"text": "a"}, {"text": "b"}]
    assert row == {"id": 2}
    assert missing is None


async def test_transaction_rolls_back_on_error(
    database: db.Database, migrations: pathlib.Path
) -> None:
    database.migrate(migrations)

    def insert_then_fail(connection: sqlite3.Connection) -> None:
        connection.execute("INSERT INTO notes (text) VALUES ('kept?')")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await database.transaction(insert_then_fail)
    count = await database.transaction(
        lambda connection: connection.execute(
            "SELECT count(*) FROM notes"
        ).fetchone()[0]
    )

    assert count == 0
