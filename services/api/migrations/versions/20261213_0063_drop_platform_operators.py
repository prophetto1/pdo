"""drop platform operators; add project working location

Revision ID: 20261213_0063
Revises: 20261211_0062
Create Date: 2026-12-13

The platform-operator role is removed. Host actions are the signed-in user's
local runtime on loopback; project creation is an organization owner/admin
capability. The project's working_location distinguishes a cloud project from a
computer-bound one; existing rows stay honest as ``unassigned``.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261213_0063"
down_revision = "20261211_0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column(
            "working_location",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'unassigned'"),
        ),
    )
    op.execute("DROP TABLE IF EXISTS platform_operators")


def downgrade() -> None:
    op.create_table(
        "platform_operators",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("granted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "granted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["granted_by_user_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.drop_column("projects", "working_location")
