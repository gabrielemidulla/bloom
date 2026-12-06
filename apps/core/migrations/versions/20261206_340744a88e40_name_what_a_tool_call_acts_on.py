"""Name what a tool call acts on

Revision ID: 340744a88e40
Revises: b836157efe72
Create Date: 2026-12-06 08:17:18.118672
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "340744a88e40"
down_revision: str | Sequence[str] | None = "b836157efe72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tool_calls", sa.Column("target", sa.String(length=255), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("tool_calls", "target")
