"""Note why a tool call is riskier than its tool

Revision ID: b836157efe72
Revises: 91a869f03c01
Create Date: 2026-12-05 15:25:20.949137
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "b836157efe72"
down_revision: str | Sequence[str] | None = "91a869f03c01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tool_calls", sa.Column("note", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("tool_calls", "note")
