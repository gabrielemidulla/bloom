"""Roles, tools, approvals, audit and connectors

Revision ID: 26bf842d1373
Revises: 6ccb4601d92f
Create Date: 2026-12-05 07:54:43.674235
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# The built-in roles; their permissions live in code (`app.permissions`).
_ADMIN = "00000000-0000-0000-0000-00000000000a"
_MEMBER = "00000000-0000-0000-0000-00000000000b"

revision: str = "26bf842d1373"
down_revision: str | Sequence[str] | None = "6ccb4601d92f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "roles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("builtin", sa.Boolean(), nullable=False),
        sa.Column(
            "permissions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "modules", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "agent_grants",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("permission", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "permission"),
    )
    op.create_table(
        "connectors",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("secret_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "tools", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "read_tools",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"], ["users.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index(
        op.f("ix_connectors_owner_user_id"),
        "connectors",
        ["owner_user_id"],
        unique=False,
    )
    op.create_table(
        "delegations",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("module_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"], ["sessions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_delegations_expires_at"),
        "delegations",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_delegations_session_id"),
        "delegations",
        ["session_id"],
        unique=False,
    )
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column("tool", sa.String(length=255), nullable=False),
        sa.Column(
            "args_redacted",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "args", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column("risk", sa.String(length=16), nullable=False),
        sa.Column("decision", sa.String(length=8), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column(
            "result", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("ms", sa.Integer(), nullable=True),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["approved_by"], ["users.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["sessions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_tool_calls_run_id"), "tool_calls", ["run_id"], unique=False
    )
    op.create_index(
        op.f("ix_tool_calls_user_id"), "tool_calls", ["user_id"], unique=False
    )
    op.execute(
        "INSERT INTO roles (id, name, builtin, permissions, modules) VALUES "
        f"('{_ADMIN}', 'admin', true, '[]', '\"*\"'), "
        f"('{_MEMBER}', 'member', true, '[]', '\"*\"')"
    )
    for table in ("users", "invitations"):
        op.add_column(table, sa.Column("role_id", sa.Uuid(), nullable=True))
        op.execute(
            f"UPDATE {table} SET role_id = CASE role WHEN 'admin' THEN "
            f"'{_ADMIN}'::uuid ELSE '{_MEMBER}'::uuid END"
        )
        op.alter_column(table, "role_id", nullable=False)
        op.create_index(
            op.f(f"ix_{table}_role_id"), table, ["role_id"], unique=False
        )
        op.create_foreign_key(
            f"{table}_role_id_fkey",
            table,
            "roles",
            ["role_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        op.drop_column(table, "role")


def downgrade() -> None:
    for table in ("users", "invitations"):
        op.add_column(
            table, sa.Column("role", sa.VARCHAR(length=16), nullable=True)
        )
        # Custom roles did not exist: their users become members.
        op.execute(
            f"UPDATE {table} SET role = CASE role_id WHEN '{_ADMIN}'::uuid "
            "THEN 'admin' ELSE 'member' END"
        )
        op.alter_column(table, "role", nullable=False)
        op.drop_constraint(f"{table}_role_id_fkey", table, type_="foreignkey")
        op.drop_index(op.f(f"ix_{table}_role_id"), table_name=table)
        op.drop_column(table, "role_id")
    op.drop_index(op.f("ix_tool_calls_user_id"), table_name="tool_calls")
    op.drop_index(op.f("ix_tool_calls_run_id"), table_name="tool_calls")
    op.drop_table("tool_calls")
    op.drop_index(op.f("ix_delegations_session_id"), table_name="delegations")
    op.drop_index(op.f("ix_delegations_expires_at"), table_name="delegations")
    op.drop_table("delegations")
    op.drop_index(op.f("ix_connectors_owner_user_id"), table_name="connectors")
    op.drop_table("connectors")
    op.drop_table("agent_grants")
    op.drop_table("roles")
