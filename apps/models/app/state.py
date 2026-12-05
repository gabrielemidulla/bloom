"""Persistent state: role bindings and measured memory, in one SQLite file.

The model manager keeps its own small database so it runs without core's
PostgreSQL, e.g. natively on a Mac next to a containerised core.
"""

import datetime
import pathlib
import sqlite3
from typing import Literal

import pydantic

from app import catalog

_SCHEMA = """
CREATE TABLE IF NOT EXISTS roles (
    role TEXT PRIMARY KEY,
    binding TEXT NOT NULL,
    api_key TEXT
);
CREATE TABLE IF NOT EXISTS measurements (
    variant TEXT NOT NULL,
    device_kind TEXT NOT NULL,
    context INTEGER NOT NULL,
    memory_mb INTEGER NOT NULL,
    PRIMARY KEY (variant, device_kind, context)
);
"""


class External(pydantic.BaseModel):
    """An OpenAI-compatible server a role forwards to.

    Attributes:
        base_url: Base URL up to and including `/v1`.
        model: Model name sent upstream.
        api_key: Bearer token for the upstream, if it needs one.
    """

    base_url: pydantic.HttpUrl
    model: str
    api_key: pydantic.SecretStr | None = None


class Binding(pydantic.BaseModel):
    """What a role runs.

    Exactly one of `variant` and `external` is set.

    Attributes:
        role: The role name.
        capability: What the role is for.
        model: Catalog model id (unset for external roles).
        variant: Catalog variant id (unset for external roles).
        external: Upstream server (unset for local roles).
        dimensions: Embedding size, recorded for embed roles.
        keep_alive: Seconds the instance stays loaded when idle; the service
            default when unset.
        origin: `admin` for a choice made by an admin (always honoured),
            `auto` for one made by resolution (re-resolved when it no longer
            satisfies the slot).
        updated_at: When the binding last changed.
    """

    role: str
    capability: catalog.Capability
    model: str | None = None
    variant: str | None = None
    external: External | None = None
    dimensions: int | None = None
    keep_alive: int | None = None
    origin: Literal["admin", "auto"] = "admin"
    updated_at: datetime.datetime


class Store:
    """Reads and writes the state database.

    Every call opens its own short transaction, so the store is safe to use
    from the event loop and from worker threads.
    """

    def __init__(self, path: pathlib.Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path)

    def bindings(self) -> dict[str, Binding]:
        """Returns every binding by role name."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT binding, api_key FROM roles ORDER BY role"
            ).fetchall()
        bindings = [_binding(*row) for row in rows]
        return {binding.role: binding for binding in bindings}

    def binding(self, role: str) -> Binding | None:
        """Returns the binding of `role`, if it has one."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT binding, api_key FROM roles WHERE role = ?", (role,)
            ).fetchone()
        return _binding(*row) if row else None

    def put_binding(self, binding: Binding) -> None:
        """Creates or replaces a binding."""
        api_key = None
        if binding.external and binding.external.api_key:
            api_key = binding.external.api_key.get_secret_value()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO roles (role, binding, api_key) VALUES (?, ?, ?) "
                "ON CONFLICT (role) DO UPDATE SET "
                "binding = excluded.binding, api_key = excluded.api_key",
                (binding.role, binding.model_dump_json(), api_key),
            )

    def delete_binding(self, role: str) -> bool:
        """Deletes a binding; returns whether it existed."""
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM roles WHERE role = ?", (role,)
            )
        return cursor.rowcount > 0

    def measured_mb(
        self, variant: str, device_kind: str, context: int
    ) -> int | None:
        """Returns the memory last measured for this variant, if any."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT memory_mb FROM measurements "
                "WHERE variant = ? AND device_kind = ? AND context = ?",
                (variant, device_kind, context),
            ).fetchone()
        return row[0] if row else None

    def record_measurement(
        self, variant: str, device_kind: str, context: int, memory_mb: int
    ) -> None:
        """Remembers measured memory, replacing the catalog's prior."""
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO measurements VALUES (?, ?, ?, ?) "
                "ON CONFLICT (variant, device_kind, context) "
                "DO UPDATE SET memory_mb = excluded.memory_mb",
                (variant, device_kind, context, memory_mb),
            )


def _binding(data: str, api_key: str | None) -> Binding:
    binding = Binding.model_validate_json(data)
    if binding.external and api_key:
        binding.external.api_key = pydantic.SecretStr(api_key)
    return binding
