"""agent personal memory backend + object/turso locator

Revision ID: 20260731_0030
Revises: 20260731_0029
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260731_0030"
down_revision = "20260731_0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_definitions",
        sa.Column(
            "personal_memory_backend",
            sa.String(length=32),
            nullable=False,
            server_default="local",
        ),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("personal_memory_ref", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("instruction_object_key", sa.Text(), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("agent_definitions", "instruction_object_key")
    op.drop_column("agent_definitions", "personal_memory_ref")
    op.drop_column("agent_definitions", "personal_memory_backend")
