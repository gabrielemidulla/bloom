"""Give modules their own users and remember the access approved

Revision ID: a4b6244244e8
Revises: 065305084a35
Create Date: 2026-12-05 09:10:56.292075
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "a4b6244244e8"
down_revision: str | Sequence[str] | None = "065305084a35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("modules", sa.Column("uid", sa.BigInteger(), nullable=True))
    op.add_column(
        "modules",
        sa.Column(
            "approved_access",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_unique_constraint("modules_uid_key", "modules", ["uid"])


def downgrade() -> None:
    op.drop_constraint("modules_uid_key", "modules", type_="unique")
    op.drop_column("modules", "approved_access")
    op.drop_column("modules", "uid")
