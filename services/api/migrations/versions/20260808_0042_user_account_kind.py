"""add the generic user account-kind discriminator

Revision ID: 20260808_0042
Revises: 20260808_0041
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260808_0042"
down_revision = "20260808_0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "account_kind",
            sa.String(length=16),
            nullable=True,
            server_default=sa.text("'human'"),
        ),
    )
    op.add_column(
        "users",
        sa.Column("test_id_public_id", sa.String(length=32), nullable=True),
    )

    users = sa.table(
        "users",
        sa.column("account_kind", sa.String(length=16)),
    )
    connection = op.get_bind()
    connection.execute(
        users.update()
        .where(users.c.account_kind.is_(None))
        .values(account_kind="human")
    )
    op.alter_column(
        "users",
        "account_kind",
        existing_type=sa.String(length=16),
        nullable=False,
        server_default=sa.text("'human'"),
    )
    op.create_check_constraint(
        "ck_users_account_kind",
        "users",
        "account_kind IN ('human', 'test')",
    )
    op.create_unique_constraint(
        "uq_users_test_id_public_id",
        "users",
        ["test_id_public_id"],
    )
    op.create_check_constraint(
        "ck_users_test_id_public_id",
        "users",
        "(account_kind = 'test' AND test_id_public_id IS NOT NULL) OR "
        "(account_kind = 'human' AND test_id_public_id IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_users_test_id_public_id", "users", type_="check")
    op.drop_constraint("uq_users_test_id_public_id", "users", type_="unique")
    op.drop_constraint("ck_users_account_kind", "users", type_="check")
    op.drop_column("users", "test_id_public_id")
    op.drop_column("users", "account_kind")
