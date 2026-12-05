"""Remember who created an invitation

Revision ID: 6ccb4601d92f
Revises: b82c558a1c16
Create Date: 2026-12-05 07:02:23.968859
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "6ccb4601d92f"
down_revision: str | Sequence[str] | None = "b82c558a1c16"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "invitations", sa.Column("invited_by_id", sa.Uuid(), nullable=True)
    )
    op.create_foreign_key(
        "invitations_invited_by_id_fkey",
        "invitations",
        "users",
        ["invited_by_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "invitations_invited_by_id_fkey", "invitations", type_="foreignkey"
    )
    op.drop_column("invitations", "invited_by_id")
