"""visual manifest revision history

Revision ID: 20260616_0016
Revises: 20260616_0015
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260616_0016"
down_revision = "20260616_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "visual_manifest_revisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("manifest_json", sa.JSON(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_visual_manifest_revisions_created_at",
        "visual_manifest_revisions",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_visual_manifest_revisions_created_at", table_name="visual_manifest_revisions")
    op.drop_table("visual_manifest_revisions")
