"""Remember each person's mode

Revision ID: 91a869f03c01
Revises: a4b6244244e8
Create Date: 2026-12-05 12:26:44.125535
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "91a869f03c01"
down_revision: str | Sequence[str] | None = "a4b6244244e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "mode",
            sa.String(length=16),
            server_default="simple",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "mode")
