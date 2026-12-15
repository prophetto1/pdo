"""Atomic ordinary submission receipts and retained per-chat allocation.

Revision ID: 20261202_0056
Revises: 20261202_0055
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261202_0056"
down_revision = "20261202_0055"
branch_labels = None
depends_on = None


def upgrade():
    # A later product cutover must quiesce old MAX writers; this lock alone
    # cannot make an old application obey the retained allocator after commit.
    op.execute("LOCK TABLE chat_sessions, chat_messages IN SHARE ROW EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM chat_messages WHERE sequence < 0)")):
        raise RuntimeError("Negative message sequences prevent high-water migration")
    op.add_column("chat_sessions", sa.Column("next_message_sequence", sa.BigInteger(), nullable=False, server_default="0"))
    op.execute("""UPDATE chat_sessions c SET next_message_sequence =
        (SELECT COALESCE(MAX(m.sequence)::bigint + 1, 0::bigint)
         FROM chat_messages m WHERE m.chat_session_id = c.id)""")
    op.create_check_constraint("ck_chat_sessions_message_high_water", "chat_sessions", "next_message_sequence BETWEEN 0 AND 2147483648")
    op.create_table("chat_submission_receipts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("parent_chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("author_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("source_message_db_id", sa.Uuid(), sa.ForeignKey("chat_messages.id", ondelete="SET NULL"), nullable=True, unique=True),
        sa.Column("source_message_uid", sa.Uuid(), nullable=False),
        sa.Column("source_message_sequence", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(80), nullable=False),
        sa.Column("deliveries", JSONB(), nullable=False),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "project_id", "parent_chat_session_id", "chat_session_id", "author_user_id", "submission_id", name="uq_chat_submission_scope_author_key"),
        sa.ForeignKeyConstraint(["parent_chat_session_id", "organization_id", "project_id"], ["chat_sessions.id", "chat_sessions.organization_id", "chat_sessions.project_id"], ondelete="CASCADE", name="fk_submission_parent_scope"),
        sa.ForeignKeyConstraint(["chat_session_id", "organization_id", "project_id"], ["chat_sessions.id", "chat_sessions.organization_id", "chat_sessions.project_id"], ondelete="CASCADE", name="fk_submission_selected_scope"),
        sa.CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="ck_submission_digest"),
        sa.CheckConstraint("source_message_sequence >= 0", name="ck_submission_sequence"),
        sa.CheckConstraint("jsonb_typeof(deliveries) = 'array'", name="ck_submission_deliveries"),
    )


def downgrade():
    op.execute("LOCK TABLE chat_sessions, chat_messages, chat_submission_receipts IN SHARE ROW EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM chat_submission_receipts)")):
        raise RuntimeError("Receipt downgrade refused: retain retry identity")
    if op.get_bind().scalar(sa.text("""SELECT EXISTS(SELECT 1 FROM chat_sessions c
        WHERE c.next_message_sequence > (SELECT COALESCE(MAX(m.sequence)::bigint + 1, 0::bigint)
        FROM chat_messages m WHERE m.chat_session_id=c.id))""")):
        raise RuntimeError("High-water downgrade refused: deleted history would be lost")
    op.drop_table("chat_submission_receipts")
    op.drop_constraint("ck_chat_sessions_message_high_water", "chat_sessions", type_="check")
    op.drop_column("chat_sessions", "next_message_sequence")
