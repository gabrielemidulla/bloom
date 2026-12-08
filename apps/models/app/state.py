"""Persistent state: role bindings, providers and learned memory footprints.

The model manager keeps its own small database so it runs without core's
PostgreSQL, e.g. natively on a Mac next to a containerised core.
"""

import datetime
import enum
import json
import logging
import pathlib
import sqlite3
from typing import Literal

import pydantic

from app import catalog

_logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS roles (
    role TEXT PRIMARY KEY,
    binding TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    api_key BLOB
);
CREATE TABLE IF NOT EXISTS footprints (
    variant TEXT NOT NULL,
    device_kind TEXT NOT NULL,
    context INTEGER NOT NULL,
    want_mb INTEGER NOT NULL,
    PRIMARY KEY (variant, device_kind, context)
);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS secrets (
    name TEXT PRIMARY KEY,
    value BLOB NOT NULL
);
-- Replaced by footprints: its values were taken unchecked, some from idle
-- engines, so none is carried over and the catalog's priors apply again.
DROP TABLE IF EXISTS measurements;
"""


class Kind(enum.StrEnum):
    """Kinds of provider.

    Each speaks OpenAI's chat completions, except `bloom`: another Bloom's
    model manager run alone as a worker, which draws pictures here.
    """

    OPENAI = "openai"
    GEMINI = "gemini"
    OPENROUTER = "openrouter"
    ANTHROPIC = "anthropic"
    OPENAI_COMPATIBLE = "openai_compatible"
    BLOOM = "bloom"


class RemoteModel(pydantic.BaseModel):
    """A provider's model that roles may be bound to.

    Attributes:
        model: The provider's id for it, sent upstream as `model`; a
            worker's catalog variant id.
        name: Its name for people.
        capability: What it does: `chat`, or `image` for a worker's model.
        features: Abilities, as catalog models declare them (`tools`,
            `reasoning`, `vision`, `json_schema`).
        context: Longest context it takes, in tokens, if known.
        family: A worker's image model: its family, whose LoRAs it takes.
        image: A worker's image model: what it can do, as its catalog
            declares it.
        missing: A worker's model it no longer has, as of the last test.
        previews: A worker's model: its catalog said, as of the last
            test, that it sends previews when asked.
    """

    model: str
    name: str
    capability: catalog.Capability = catalog.Capability.CHAT
    features: list[str] = []
    context: int | None = None
    family: str | None = None
    image: catalog.ImageDefaults | None = None
    missing: bool = False
    previews: bool = False


class Provider(pydantic.BaseModel):
    """A cloud provider. Its API key is stored apart, encrypted.

    Attributes:
        id: Stable id, e.g. `openai`; with a model, the remote variant id
            `<id>:<model>`.
        kind: What kind of API it is.
        name: Its name for people.
        base_url: Base URL up to and including the API version.
        private: Whether the URL is on this machine or a private network.
        status: `ok`, `key_rejected` (the provider refused the key),
            `unreachable` or `incompatible` (a worker of another release),
            as of the last request or test.
        status_detail: The provider's own words for a failure.
        checked_at: When the status was last learnt.
        models: The models it offers to roles.
    """

    id: str
    kind: Kind
    name: str
    base_url: str
    private: bool = False
    status: Literal["ok", "key_rejected", "unreachable", "incompatible"] = "ok"
    status_detail: str | None = None
    checked_at: datetime.datetime | None = None
    models: list[RemoteModel] = []


class Binding(pydantic.BaseModel):
    """What a role runs.

    Attributes:
        role: The role name.
        capability: What the role is for.
        model: Catalog model id; unset for a provider's model.
        variant: Catalog variant id, or a provider's model as
            `<provider>:<model>` (a catalog id never holds a colon).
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
    variant: str
    dimensions: int | None = None
    keep_alive: int | None = None
    origin: Literal["admin", "auto"] = "admin"
    updated_at: datetime.datetime

    @property
    def remote(self) -> tuple[str, str] | None:
        """The provider and its model id, for a provider's model."""
        provider, colon, model = self.variant.partition(":")
        return (provider, model) if colon else None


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
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(roles)")
            }
            dropped = "api_key" in columns and _drop_external(connection)
        if dropped:
            # Freed pages would keep the old keys in the file and backups.
            vacuum = sqlite3.connect(self._path, isolation_level=None)
            try:
                vacuum.execute("VACUUM")
            finally:
                vacuum.close()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path)

    def bindings(self) -> dict[str, Binding]:
        """Returns every binding by role name."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT binding FROM roles ORDER BY role"
            ).fetchall()
        bindings = [Binding.model_validate_json(row[0]) for row in rows]
        return {binding.role: binding for binding in bindings}

    def binding(self, role: str) -> Binding | None:
        """Returns the binding of `role`, if it has one."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT binding FROM roles WHERE role = ?", (role,)
            ).fetchone()
        return Binding.model_validate_json(row[0]) if row else None

    def put_binding(self, binding: Binding) -> None:
        """Creates or replaces a binding."""
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO roles (role, binding) VALUES (?, ?) "
                "ON CONFLICT (role) DO UPDATE SET binding = excluded.binding",
                (binding.role, binding.model_dump_json()),
            )

    def delete_binding(self, role: str) -> bool:
        """Deletes a binding; returns whether it existed."""
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM roles WHERE role = ?", (role,)
            )
        return cursor.rowcount > 0

    def providers(self) -> dict[str, Provider]:
        """Returns every provider by id, in the order they were added."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT provider FROM providers ORDER BY rowid"
            ).fetchall()
        found = [Provider.model_validate_json(row[0]) for row in rows]
        return {provider.id: provider for provider in found}

    def provider(self, provider_id: str) -> Provider | None:
        """Returns a provider, if it exists."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT provider FROM providers WHERE id = ?", (provider_id,)
            ).fetchone()
        return Provider.model_validate_json(row[0]) if row else None

    def put_provider(
        self, provider: Provider, api_key: bytes | None = None
    ) -> None:
        """Creates or replaces a provider.

        Args:
            provider: The provider.
            api_key: Its encrypted key; an existing one is kept when None
                and removed when empty.
        """
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO providers (id, provider, api_key) "
                "VALUES (?, ?, nullif(?, x'')) ON CONFLICT (id) DO UPDATE SET "
                "provider = excluded.provider, api_key = CASE "
                "WHEN ? = x'' THEN NULL "
                "ELSE coalesce(excluded.api_key, providers.api_key) END",
                (provider.id, provider.model_dump_json(), api_key, api_key),
            )

    def set_provider_status(
        self,
        provider_id: str,
        status: str,
        detail: str | None,
        checked_at: datetime.datetime,
    ) -> None:
        """Records how a provider last answered, and nothing else.

        A request may take minutes; writing only these fields keeps what an
        admin changed meanwhile.
        """
        with self._connect() as connection:
            connection.execute(
                "UPDATE providers SET provider = json_set(provider, "
                "'$.status', ?, '$.status_detail', ?, '$.checked_at', ?) "
                "WHERE id = ?",
                (status, detail, checked_at.isoformat(), provider_id),
            )

    def provider_key(self, provider_id: str) -> bytes | None:
        """Returns a provider's encrypted key, if it has one."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT api_key FROM providers WHERE id = ?", (provider_id,)
            ).fetchone()
        return row[0] if row and row[0] else None

    def delete_provider(self, provider_id: str) -> None:
        """Deletes a provider and its key."""
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM providers WHERE id = ?", (provider_id,)
            )

    def footprint_mb(
        self, variant: str, device_kind: str, context: int
    ) -> int | None:
        """Returns the memory learned for this variant, if any."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT want_mb FROM footprints "
                "WHERE variant = ? AND device_kind = ? AND context = ?",
                (variant, device_kind, context),
            ).fetchone()
        return row[0] if row else None

    def record_footprint(
        self, variant: str, device_kind: str, context: int, want_mb: int
    ) -> None:
        """Remembers the memory a variant needs, replacing what was learned."""
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO footprints VALUES (?, ?, ?, ?) "
                "ON CONFLICT (variant, device_kind, context) "
                "DO UPDATE SET want_mb = excluded.want_mb",
                (variant, device_kind, context, want_mb),
            )

    def setting(self, name: str) -> str | None:
        """Returns a setting, as the JSON it was stored as."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE name = ?", (name,)
            ).fetchone()
        return row[0] if row else None

    def put_setting(self, name: str, value: str) -> None:
        """Creates or replaces a setting."""
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO settings VALUES (?, ?) ON CONFLICT (name) "
                "DO UPDATE SET value = excluded.value",
                (name, value),
            )

    def secret(self, name: str) -> bytes | None:
        """Returns an encrypted secret, if it is set."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM secrets WHERE name = ?", (name,)
            ).fetchone()
        return row[0] if row else None

    def put_secret(self, name: str, value: bytes | None) -> None:
        """Sets an encrypted secret; None removes it."""
        with self._connect() as connection:
            if value is None:
                connection.execute(
                    "DELETE FROM secrets WHERE name = ?", (name,)
                )
            else:
                connection.execute(
                    "INSERT INTO secrets VALUES (?, ?) ON CONFLICT (name) "
                    "DO UPDATE SET value = excluded.value",
                    (name, value),
                )


def _drop_external(connection: sqlite3.Connection) -> bool:
    """Removes the `external` bindings of before providers, and their keys.

    They held a server and a plaintext key per role; providers replaced
    them. Their roles go back to Bloom's choice, and the column goes.

    Returns:
        True: the table changed, and the file should be vacuumed.
    """
    for role, binding in connection.execute(
        "SELECT role, binding FROM roles"
    ).fetchall():
        if json.loads(binding).get("external"):
            _logger.warning(
                "%s was bound to an external server, which Bloom no longer "
                "keeps per role: add it as a provider in Models › Providers "
                "and bind %s again.",
                role,
                role,
            )
            connection.execute("DELETE FROM roles WHERE role = ?", (role,))
    connection.execute("ALTER TABLE roles DROP COLUMN api_key")
    return True
