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
    created_at: orm.Mapped[datetime.datetime] = _timestamp()

    role: orm.Mapped[Role] = orm.relationship(lazy="joined")


class Session(db.Base):
    """A signed-in browser or paired device, found by its hashed token.

    A paired device is a session with a `device_name`; it never expires and
    lasts until it is revoked.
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
    device_name: orm.Mapped[str | None] = orm.mapped_column(
        sqlalchemy.String(NAME_MAX_LENGTH)
    )
    created_at: orm.Mapped[datetime.datetime] = _timestamp()
    last_used_at: orm.Mapped[datetime.datetime] = _timestamp()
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
    # `user`, or the id of the module that called for the user.
    actor: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(64))
    run_id: orm.Mapped[str | None] = orm.mapped_column(
        sqlalchemy.String(64), index=True
    )
    tool: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(255))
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
