"""persist safe agent creation profile identities

Revision ID: 20260811_0047
Revises: 20260811_0046
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260811_0047"
down_revision = "20260811_0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_definitions",
        sa.Column("connection_id", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("connection_kind", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "agent_definitions",
        sa.Column("harness_id", sa.String(length=120), nullable=True),
    )
    op.execute(
        sa.text(
            """
            UPDATE agent_definitions
            SET connection_id = 'legacy',
                connection_kind = 'legacy',
                harness_id = 'legacy'
            WHERE connection_id IS NULL
               OR connection_kind IS NULL
               OR harness_id IS NULL
            """
        )
    )
    op.alter_column("agent_definitions", "connection_id", nullable=False)
    op.alter_column("agent_definitions", "connection_kind", nullable=False)
    op.alter_column("agent_definitions", "harness_id", nullable=False)
    op.create_check_constraint(
        "ck_agent_definitions_connection_kind",
        "agent_definitions",
        "connection_kind IN ('subscription', 'api', 'legacy')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_agent_definitions_connection_kind",
        "agent_definitions",
        type_="check",
    )
    op.drop_column("agent_definitions", "harness_id")
    op.drop_column("agent_definitions", "connection_kind")
    op.drop_column("agent_definitions", "connection_id")
