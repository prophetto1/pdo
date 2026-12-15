"""Enforce one active individual per organization across project work locations.

Revision ID: 20261201_0054
Revises: 20260825_0053
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261201_0054"
down_revision = "20260825_0053"
branch_labels = None
depends_on = None

ACTIVE_SQL = "status IN ('resolving', 'launching', 'online', 'reconnecting', 'stopping', 'stop_failed')"
OLD_INDEX = "uq_agent_runtime_sessions_active_org_project_actor"
NEW_INDEX = "uq_agent_runtime_sessions_active_org_actor"


def upgrade() -> None:
    # Serialize preflight and index replacement with writers. Never select a
    # winning runtime or assume a process stopped merely to make DDL succeed.
    op.execute("LOCK TABLE agent_runtime_sessions IN SHARE ROW EXCLUSIVE MODE")
    duplicate = op.get_bind().execute(sa.text(
        "SELECT 1 FROM agent_runtime_sessions WHERE " + ACTIVE_SQL
        + " GROUP BY organization_id, actor_id HAVING count(*) > 1 LIMIT 1"
    )).first()
    if duplicate is not None:
        raise RuntimeError(
            "Exclusive actor presence migration refused: duplicate active "
            "organization/actor leases exist. Confirm and stop the extra "
            "runtimes through their owning lifecycle before retrying."
        )
    op.create_index(
        NEW_INDEX, "agent_runtime_sessions", ["organization_id", "actor_id"],
        unique=True, postgresql_where=sa.text(ACTIVE_SQL),
    )
    op.drop_index(OLD_INDEX, table_name="agent_runtime_sessions")


def downgrade() -> None:
    op.execute("LOCK TABLE agent_runtime_sessions IN SHARE ROW EXCLUSIVE MODE")
    op.create_index(
        OLD_INDEX, "agent_runtime_sessions",
        ["organization_id", "project_id", "actor_id"],
        unique=True, postgresql_where=sa.text(ACTIVE_SQL),
    )
    op.drop_index(NEW_INDEX, table_name="agent_runtime_sessions")
