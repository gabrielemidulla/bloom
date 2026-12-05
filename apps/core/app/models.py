"""ORM models: the tables of core's database."""

import datetime
import enum
from typing import Any
import uuid

import sqlalchemy
from sqlalchemy import orm
from sqlalchemy.dialects import postgresql

from app import db

EMAIL_MAX_LENGTH = 320
NAME_MAX_LENGTH = 100


class Role(enum.StrEnum):
    """What a user may do: admins manage the instance, members use it."""

    ADMIN = "admin"
    MEMBER = "member"


def _timestamp() -> orm.Mapped[datetime.datetime]:
    return orm.mapped_column(
        sqlalchemy.DateTime(timezone=True),
        server_default=sqlalchemy.func.now(),
    )


_Role = sqlalchemy.Enum(
    Role,
    native_enum=False,
    length=16,
    values_callable=lambda roles: [role.value for role in roles],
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
    role: orm.Mapped[Role] = orm.mapped_column(_Role)
    password_hash: orm.Mapped[str] = orm.mapped_column(sqlalchemy.String(255))
    created_at: orm.Mapped[datetime.datetime] = _timestamp()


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
    role: orm.Mapped[Role] = orm.mapped_column(_Role)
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
