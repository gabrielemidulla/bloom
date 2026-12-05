"""The module's SQLite database, with numbered forward-only migrations.

Migrations are the files `migrations/<number>_<name>.sql` of the module,
applied in order, each once, each in a transaction. Never edit or renumber
one that has shipped: add another.

Queries run in a worker thread, one at a time, so they never block the
event loop.
"""

import asyncio
from collections.abc import Callable, Sequence
import pathlib
import re
import sqlite3
import threading
from typing import Any

Params = Sequence[Any] | dict[str, Any]

_MIGRATION = re.compile(r"^(\d+)_[\w-]+\.sql$")


class MigrationError(Exception):
    """The migrations cannot be applied; the message says why."""


def _connect(path: pathlib.Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(
        path, check_same_thread=False, isolation_level=None
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def list_migrations(directory: pathlib.Path) -> list[tuple[int, pathlib.Path]]:
    """Lists the migration files by number.

    Raises:
        MigrationError: A file is misnamed or two share a number.
    """
    found: dict[int, pathlib.Path] = {}
    for path in sorted(directory.glob("*.sql")):
        match = _MIGRATION.match(path.name)
        if match is None:
            raise MigrationError(
                f"{path.name}: name migrations <number>_<name>.sql, e.g. "
                "0001_create_notes.sql."
            )
        number = int(match[1])
        if number in found:
            raise MigrationError(
                f"{path.name} and {found[number].name} share the number "
                f"{number}. Give each migration its own number."
            )
        found[number] = path
    return sorted(found.items())


class Database:
    """A SQLite database file, opened on first use."""

    def __init__(self, path: pathlib.Path) -> None:
        """Creates the database object; nothing is opened yet.

        Args:
            path: The database file.
        """
        self.path = path
        self._connection: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    def _run[T](self, function: Callable[[sqlite3.Connection], T]) -> T:
        with self._lock:
            if self._connection is None:
                self._connection = _connect(self.path)
            return function(self._connection)

    async def execute(self, sql: str, params: Params = ()) -> int:
        """Runs one statement.

        Args:
            sql: The statement, with `?` or `:name` placeholders.
            params: The values of the placeholders.

        Returns:
            The number of rows changed.
        """
        return await asyncio.to_thread(
            self._run, lambda db: db.execute(sql, params).rowcount
        )

    async def fetchall(
        self, sql: str, params: Params = ()
    ) -> list[dict[str, Any]]:
        """Runs a query and returns every row, as dicts."""
        return await asyncio.to_thread(
            self._run,
            lambda db: [dict(row) for row in db.execute(sql, params)],
        )

    async def fetchone(
        self, sql: str, params: Params = ()
    ) -> dict[str, Any] | None:
        """Runs a query and returns its first row, or None."""

        def fetch(db: sqlite3.Connection) -> dict[str, Any] | None:
            row = db.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

        return await asyncio.to_thread(self._run, fetch)

    async def transaction[T](
        self, function: Callable[[sqlite3.Connection], T]
    ) -> T:
        """Runs a function in one transaction, in the database's thread.

        Use it for several statements that must all apply or none:

            def move(db):
                db.execute("UPDATE a SET n = n - 1")
                db.execute("UPDATE b SET n = n + 1")

            await app.db.transaction(move)

        Args:
            function: Gets the `sqlite3.Connection`; must not await.

        Returns:
            What the function returns. It is rolled back if it raises.
        """

        def run(db: sqlite3.Connection) -> T:
            db.execute("BEGIN")
            try:
                result = function(db)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result

        return await asyncio.to_thread(self._run, run)

    def migrate(self, directory: pathlib.Path) -> list[int]:
        """Applies the migrations not applied yet.

        Args:
            directory: The module's `migrations` directory.

        Returns:
            The numbers of the migrations applied now.

        Raises:
            MigrationError: A migration failed or is missing.
        """
        migrations = list_migrations(directory) if directory.is_dir() else []
        return self._run(lambda db: _apply(db, migrations))

    def close(self) -> None:
        """Closes the database; it reopens if used again."""
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None


def _apply(
    db: sqlite3.Connection, migrations: list[tuple[int, pathlib.Path]]
) -> list[int]:
    db.execute(
        "CREATE TABLE IF NOT EXISTS bloom_migrations ("
        "version INTEGER PRIMARY KEY, "
        "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    applied = {
        row[0] for row in db.execute("SELECT version FROM bloom_migrations")
    }
    missing = applied - {number for number, _ in migrations}
    if missing:
        raise MigrationError(
            f"The database has migration {max(missing)}, which is not in "
            "migrations/ any more. Migrations are forward-only: restore it."
        )
    done = []
    for number, path in migrations:
        if number in applied:
            continue
        try:
            db.executescript(
                f"BEGIN;\n{path.read_text(encoding='utf-8')}\n;\n"
                f"INSERT INTO bloom_migrations (version) VALUES ({number});\n"
                "COMMIT;"
            )
        except sqlite3.Error as e:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise MigrationError(f"{path.name} failed: {e}") from e
        done.append(number)
    return done
