"""chat message pins scoped by session + sequence

Revision ID: 20260616_0017
Revises: 20260616_0016
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260616_0017"
down_revision = "20260616_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_message_pins",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("message_sequence", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="todo"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('todo', 'done')",
            name="ck_chat_message_pins_status",
        ),
        sa.ForeignKeyConstraint(
            ["chat_session_id"],
            ["chat_sessions.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chat_session_id", "message_sequence"],
            ["chat_messages.chat_session_id", "chat_messages.sequence"],
            name="fk_chat_message_pins_message",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "chat_session_id",
            "message_sequence",
            name="uq_chat_message_pins_session_sequence",
        ),
    )
    op.create_index(
        "ix_chat_message_pins_chat_session_id_status",
        "chat_message_pins",
        ["chat_session_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chat_message_pins_chat_session_id_status",
        table_name="chat_message_pins",
    )
    op.drop_table("chat_message_pins")
