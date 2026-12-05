"""Personal access tokens: kinds of sessions

Revision ID: 065305084a35
Revises: 26bf842d1373
Create Date: 2026-12-05 08:39:38.845391
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "065305084a35"
down_revision: str | Sequence[str] | None = "26bf842d1373"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Devices keep their names: `device_name` becomes `name`.
    op.alter_column("sessions", "device_name", new_column_name="name")
    op.add_column(
        "sessions",
        sa.Column(
            "kind",
            sa.String(length=8),
            server_default="browser",
            nullable=False,
        ),
    )
    op.execute("UPDATE sessions SET kind = 'device' WHERE name IS NOT NULL")
    op.add_column(
        "sessions",
        sa.Column(
            "allow_write",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )
    op.add_column(
        "sessions",
        sa.Column("client_name", sa.String(length=100), nullable=True),
    )
    # A token is never used when it is created.
    op.alter_column(
        "sessions",
        "last_used_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        nullable=True,
        server_default=None,
    )
    op.alter_column(
        "tool_calls",
        "actor",
        existing_type=sa.VARCHAR(length=64),
        type_=sa.String(length=255),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.execute("DELETE FROM sessions WHERE kind = 'token'")
    op.execute("UPDATE tool_calls SET actor = left(actor, 64)")
    op.alter_column(
        "tool_calls",
        "actor",
        existing_type=sa.String(length=255),
        type_=sa.VARCHAR(length=64),
        existing_nullable=False,
    )
    op.execute(
        "UPDATE sessions SET last_used_at = created_at "
        "WHERE last_used_at IS NULL"
    )
    op.alter_column(
        "sessions",
        "last_used_at",
        existing_type=postgresql.TIMESTAMP(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )
    op.drop_column("sessions", "client_name")
    op.drop_column("sessions", "allow_write")
    op.drop_column("sessions", "kind")
    op.alter_column("sessions", "name", new_column_name="device_name")
