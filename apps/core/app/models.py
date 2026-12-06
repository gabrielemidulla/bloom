"""ORM models: the tables of core's database."""

import datetime
from typing import Any
import uuid

import sqlalchemy
from sqlalchemy import orm
from sqlalchemy.dialects import postgresql

from app import db

EMAIL_MAX_LENGTH = 320
NAME_MAX_LENGTH = 100


def _timestamp() -> orm.Mapped[datetime.datetime]:
    return orm.mapped_column(
        sqlalchemy.DateTime(timezone=True),
        server_default=sqlalchemy.func.now(),
    )


class Role(db.Base):
    """What its users may do, and which modules they may open.

    Built-in roles (`admin`, `member`) take their permissions from
    `permissions.BUILTIN` and cannot be changed.
    """

    __tablename__ = "roles"

    id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        primary_key=True, default=uuid.uuid4
    )
    name: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(NAME_MAX_LENGTH), unique=True
    )
    builtin: orm.Mapped[bool] = orm.mapped_column(default=False)
    permissions: orm.Mapped[list[str]] = orm.mapped_column(
        postgresql.JSONB, default=list
    )
    # `"*"` for every module, or a list of module ids.
    modules: orm.Mapped[str | list[str]] = orm.mapped_column(
        postgresql.JSONB, default=list
    )


def _role_id() -> orm.Mapped[uuid.UUID]:
    # A role in use cannot be deleted.
    return orm.mapped_column(
        sqlalchemy.ForeignKey("roles.id", ondelete="RESTRICT"), index=True
    )


class User(db.Base):
    """A person with an account."""

    __tablename__ = "users"

    id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        primary_key=True, default=uuid.uuid4
    )
    email: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(EMAIL_MAX_LENGTH), unique=True
    )
    name: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(NAME_MAX_LENGTH)
    )
    role_id: orm.Mapped[uuid.UUID] = _role_id()
    password_hash: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(255))
    # `simple` or `advanced`: what the dashboard shows them, never what
    # they may do.
    mode: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(16), server_default="simple"
    )
    created_at: orm.Mapped[datetime.datetime] = _timestamp()

    role: orm.Mapped[Role] = orm.relationship(lazy="joined")


class Session(db.Base):
    """A way in for a user, found by its hashed token.

    `kind` says which: a signed-in `browser`; a paired `device`, which never
    expires and lasts until it is revoked; or a personal access `token` for
    scripts and MCP clients, which may expire and is read-only unless it
    `allow_write`s. Devices and tokens carry a `name`.
    """

    __tablename__ = "sessions"

    id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        primary_key=True, default=uuid.uuid4
    )
    user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(64), unique=True
    )
    kind: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(8), server_default="browser"
    )
    name: orm.Mapped[str | None] = orm.mapped_column(
        sqlalchemy.String(NAME_MAX_LENGTH)
    )
    allow_write: orm.Mapped[bool] = orm.mapped_column(
        server_default=sqlalchemy.true()
    )
    # Of a token: the MCP client that last used it, as it names itself.
    client_name: orm.Mapped[str | None] = orm.mapped_column(
        sqlalchemy.String(NAME_MAX_LENGTH)
    )
    created_at: orm.Mapped[datetime.datetime] = _timestamp()
    # None until a token is first used.
    last_used_at: orm.Mapped[datetime.datetime | None] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True)
    )
    expires_at: orm.Mapped[datetime.datetime | None] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True)
    )

    user: orm.Mapped[User] = orm.relationship(lazy="joined")


class Invitation(db.Base):
    """A single-use link that lets someone create an account."""

    __tablename__ = "invitations"

    id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        primary_key=True, default=uuid.uuid4
    )
    token_hash: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(64), unique=True
    )
    role_id: orm.Mapped[uuid.UUID] = _role_id()
    note: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(NAME_MAX_LENGTH), default=""
    )
    # Kept if the inviter's account is deleted; the link still works.
    invited_by_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: orm.Mapped[datetime.datetime] = _timestamp()
    expires_at: orm.Mapped[datetime.datetime] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True)
    )

    invited_by: orm.Mapped[User | None] = orm.relationship(lazy="joined")
    role: orm.Mapped[Role] = orm.relationship(lazy="joined")


class Pairing(db.Base):
    """A pending device pairing: a single-use code shown as a QR code."""

    __tablename__ = "pairings"

    code_hash: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(64), primary_key=True
    )
    user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="CASCADE")
    )
    expires_at: orm.Mapped[datetime.datetime] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True)
    )


class ModuleState(db.Base):
    """What core remembers about a module; its code lives on disk."""

    __tablename__ = "modules"

    id: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(64), primary_key=True
    )
    enabled: orm.Mapped[bool] = orm.mapped_column(default=False)
    blocked_reason: orm.Mapped[str | None] = orm.mapped_column(sqlalchemy.Text)
    settings: orm.Mapped[dict[str, Any]] = orm.mapped_column(
        postgresql.JSONB, default=dict
    )
    # The module's own user (and group) in the sandbox, kept for good: its
    # data directory belongs to it.
    uid: orm.Mapped[int | None] = orm.mapped_column(
        sqlalchemy.BigInteger, unique=True
    )
    # What an admin allowed when enabling it (`sandbox.access`); a module
    # that asks for more is blocked until enabled again.
    approved_access: orm.Mapped[dict[str, Any] | None] = orm.mapped_column(
        postgresql.JSONB
    )


class Delegation(db.Base):
    """Lets a module act for a user, as long as their session lasts.

    Core adds its token to the requests it forwards to a module with the
    `tools` permission. It grants nothing by itself: authority is the
    user's, computed at every call.
    """

    __tablename__ = "delegations"

    token_hash: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(64), primary_key=True
    )
    user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="CASCADE")
    )
    module_id: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(64))
    # Signing out ends it.
    session_id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        sqlalchemy.ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    expires_at: orm.Mapped[datetime.datetime] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True), index=True
    )

    user: orm.Mapped[User] = orm.relationship(lazy="joined")


class AgentGrant(db.Base):
    """How the assistant may use one permission of a user's."""

    __tablename__ = "agent_grants"

    user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    permission: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(64), primary_key=True
    )
    # `deny`, `ask` or `allow`.
    mode: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(8))


class ToolCall(db.Base):
    """A call of a tool: the audit log, and the approvals waiting.

    Rows are never deleted or rewritten, except that a call waiting for
    approval is resolved once. The arguments are kept as given only until
    the call is resolved; the audit keeps them redacted.
    """

    __tablename__ = "tool_calls"

    id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        primary_key=True, default=uuid.uuid4
    )
    at: orm.Mapped[datetime.datetime] = _timestamp()
    # Kept when the user is deleted: the audit outlives them.
    user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # `user`, the id of the module that called for the user, or
    # `token:<name>` for a personal access token (with its MCP client).
    actor: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(255))
    run_id: orm.Mapped[str | None] = orm.mapped_column(
        sqlalchemy.String(64), index=True
    )
    tool: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(255))
    # What it acts on, in people's words, as named when it was asked: the
    # audit keeps the name a module or model had then.
    target: orm.Mapped[str | None] = orm.mapped_column(sqlalchemy.String(255))
    args_redacted: orm.Mapped[dict[str, Any]] = orm.mapped_column(
        postgresql.JSONB
    )
    args: orm.Mapped[dict[str, Any] | None] = orm.mapped_column(
        postgresql.JSONB
    )
    risk: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(16))
    # `allow`, `ask` or `deny`.
    decision: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(8))
    approved_by: orm.Mapped[uuid.UUID | None] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="SET NULL")
    )
    # `awaiting_approval`, `ok`, `error`, `denied`, `expired` or `invalid`.
    outcome: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(32))
    result: orm.Mapped[Any] = orm.mapped_column(
        postgresql.JSONB(none_as_null=True), nullable=True
    )
    error: orm.Mapped[str | None] = orm.mapped_column(sqlalchemy.Text)
    # What makes this call riskier than its tool, for the person approving.
    note: orm.Mapped[str | None] = orm.mapped_column(sqlalchemy.Text)
    ms: orm.Mapped[int | None]
    # Of a call waiting for approval: the session it runs as once approved.
    session_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(
        sqlalchemy.ForeignKey("sessions.id", ondelete="SET NULL")
    )
    expires_at: orm.Mapped[datetime.datetime | None] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True)
    )


class Connector(db.Base):
    """An MCP server whose tools Bloom offers, for one user or everyone."""

    __tablename__ = "connectors"

    id: orm.Mapped[uuid.UUID] = orm.mapped_column(
        primary_key=True, default=uuid.uuid4
    )
    # None for a connector everyone may use.
    owner_user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(
        sqlalchemy.ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Part of its tools' names, `mcp.<name>.<tool>`, so unique.
    name: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(64), unique=True
    )
    url: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(2048))
    secret_encrypted: orm.Mapped[bytes | None] = orm.mapped_column(
        sqlalchemy.LargeBinary
    )
    enabled: orm.Mapped[bool] = orm.mapped_column(default=True)
    # The server's tools as it listed them: name, description, inputSchema.
    tools: orm.Mapped[list[dict[str, Any]]] = orm.mapped_column(
        postgresql.JSONB, default=list
    )
    # Tools the owner marked as only reading; the others ask.
    read_tools: orm.Mapped[list[str]] = orm.mapped_column(
        postgresql.JSONB, default=list
    )
    last_error: orm.Mapped[str | None] = orm.mapped_column(sqlalchemy.Text)
    refreshed_at: orm.Mapped[datetime.datetime | None] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True)
    )
    created_at: orm.Mapped[datetime.datetime] = _timestamp()
