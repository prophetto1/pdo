"""Persist selected delivery scope without replacing the parent attachment.

Revision ID: 20261202_0055
Revises: 20261201_0054
"""
from __future__ import annotations

import logging

from alembic import op
import sqlalchemy as sa

revision = "20261202_0055"
down_revision = "20261201_0054"
branch_labels = None
depends_on = None

CONSTRAINTS = (
    ("fk_runtime_scope_catalog", "project_sessions", ["project_session_id", "organization_id", "project_id"], ["id", "organization_id", "project_id"]),
    ("fk_runtime_parent_membership", "project_session_chats", ["project_session_id", "chat_session_id"], ["project_session_id", "chat_session_id"]),
    ("fk_runtime_selected_membership", "project_session_chats", ["project_session_id", "selected_chat_session_id"], ["project_session_id", "chat_session_id"]),
    ("fk_runtime_selected_project", "chat_sessions", ["selected_chat_session_id", "organization_id", "project_id"], ["id", "organization_id", "project_id"]),
)


def _lock() -> None:
    op.execute("LOCK TABLE chat_sessions, project_sessions, project_session_chats, agent_runtime_sessions IN SHARE ROW EXCLUSIVE MODE")


def upgrade() -> None:
    _lock()
    op.create_unique_constraint("uq_project_sessions_full_scope", "project_sessions", ["id", "organization_id", "project_id"])
    op.create_unique_constraint("uq_project_session_chats_parent_child", "project_session_chats", ["project_session_id", "chat_session_id"])
    op.add_column("agent_runtime_sessions", sa.Column("project_session_id", sa.Uuid(), nullable=True))
    op.add_column("agent_runtime_sessions", sa.Column("selected_chat_session_id", sa.Uuid(), nullable=True))
    op.create_check_constraint("ck_runtime_selected_chat_pair", "agent_runtime_sessions", "(project_session_id IS NULL) = (selected_chat_session_id IS NULL)")
    for name, table, local, remote in CONSTRAINTS:
        op.create_foreign_key(name, "agent_runtime_sessions", table, local, remote, ondelete="RESTRICT", deferrable=True, initially="DEFERRED")
    # Existing unique chat ownership/main constraints establish a unique mapping.
    # Include terminal history; leave absent/inconsistent legacy catalog rows alone.
    op.execute("""
        UPDATE agent_runtime_sessions r
        SET project_session_id = p.id, selected_chat_session_id = r.chat_session_id
        FROM project_session_chats m
        JOIN project_sessions p ON p.id = m.project_session_id
        JOIN chat_sessions c ON c.id = m.chat_session_id
        WHERE r.chat_session_id = c.id AND m.is_main
          AND p.organization_id = r.organization_id AND p.project_id = r.project_id
          AND c.organization_id = r.organization_id AND c.project_id = r.project_id
          AND p.session_hash = c.session_hash
    """)
    unresolved = op.get_bind().scalar(sa.text("SELECT count(*) FROM agent_runtime_sessions WHERE project_session_id IS NULL"))
    logging.getLogger("alembic.runtime.migration").info("Runtime scope backfill unresolved legacy row count: %d", unresolved)


def downgrade() -> None:
    _lock()
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM agent_runtime_sessions WHERE selected_chat_session_id IS NOT NULL AND selected_chat_session_id <> chat_session_id)")):
        raise RuntimeError("Selected-chat downgrade refused: non-main runtime history exists; retain the additive schema.")
    for name, *_ in reversed(CONSTRAINTS):
        op.drop_constraint(name, "agent_runtime_sessions", type_="foreignkey")
    op.drop_constraint("ck_runtime_selected_chat_pair", "agent_runtime_sessions", type_="check")
    op.drop_column("agent_runtime_sessions", "selected_chat_session_id")
    op.drop_column("agent_runtime_sessions", "project_session_id")
    op.drop_constraint("uq_project_session_chats_parent_child", "project_session_chats", type_="unique")
    op.drop_constraint("uq_project_sessions_full_scope", "project_sessions", type_="unique")
