"""retain per-binding client frame identities for durable deduplication

Revision ID: 20260824_0051
Revises: 20260824_0050
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260824_0051"
down_revision = "20260824_0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "local_runtime_client_receipts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("binding_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.String(length=36), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "sequence > 0",
            name="ck_local_runtime_client_receipts_sequence",
        ),
        sa.ForeignKeyConstraint(
            ["binding_id"],
            ["local_runtime_bindings.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "binding_id",
            "message_id",
            name="uq_local_runtime_client_receipts_binding_message",
        ),
        sa.UniqueConstraint(
            "binding_id",
            "sequence",
            name="uq_local_runtime_client_receipts_binding_sequence",
        ),
    )
    op.execute(
        """
        INSERT INTO local_runtime_client_receipts(
          id, binding_id, message_id, sequence, received_at
        )
        SELECT gen_random_uuid(), id, last_accepted_client_message_id,
               last_accepted_client_sequence, updated_at
        FROM local_runtime_bindings
        WHERE last_accepted_client_sequence > 0
          AND last_accepted_client_message_id IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_table("local_runtime_client_receipts")
