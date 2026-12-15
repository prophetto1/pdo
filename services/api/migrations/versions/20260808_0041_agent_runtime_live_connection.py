"""bind governed runtime presence to an authenticated live connection

Revision ID: 20260808_0041
Revises: 20260807_0040
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260808_0041"
down_revision = "20260807_0040"
branch_labels = None
depends_on = None


ACTIVE_PREDICATE = (
    "status IN ('resolving', 'launching', 'online', 'reconnecting', "
    "'stopping', 'stop_failed')"
)
LEGACY_ACTIVE_PREDICATE = (
    "status IN ('resolving', 'launching', 'online', 'stopping', 'stop_failed')"
)


def upgrade() -> None:
    active = op.get_bind().execute(
        sa.text(
            "select count(*) from agent_runtime_sessions "
            f"where {LEGACY_ACTIVE_PREDICATE}"
        )
    ).scalar_one()
    if active:
        raise RuntimeError(
            "Live-connection migration blocked: stop active agent runtimes first"
        )

    op.add_column(
        "agent_runtime_sessions",
        sa.Column("connection_token_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "agent_runtime_sessions",
        sa.Column("socket_connected_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_runtime_sessions",
        sa.Column("socket_last_seen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_runtime_sessions",
        sa.Column("socket_disconnected_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_agent_runtime_sessions_connection_token_hash",
        "agent_runtime_sessions",
        "connection_token_hash is null or connection_token_hash ~ '^[0-9a-f]{64}$'",
    )
    op.drop_constraint(
        "ck_agent_runtime_sessions_status",
        "agent_runtime_sessions",
        type_="check",
    )
    op.create_check_constraint(
        "ck_agent_runtime_sessions_status",
        "agent_runtime_sessions",
        "status IN ('resolving', 'launching', 'online', 'reconnecting', "
        "'stopping', 'stopped', 'failed', 'stop_failed')",
    )
    op.drop_index(
        "uq_agent_runtime_sessions_active_org_project_actor",
        table_name="agent_runtime_sessions",
    )
    op.create_index(
        "uq_agent_runtime_sessions_active_org_project_actor",
        "agent_runtime_sessions",
        ["organization_id", "project_id", "actor_id"],
        unique=True,
        postgresql_where=sa.text(ACTIVE_PREDICATE),
    )


def downgrade() -> None:
    reconnecting = op.get_bind().execute(
        sa.text(
            "select count(*) from agent_runtime_sessions where status = 'reconnecting'"
        )
    ).scalar_one()
    if reconnecting:
        raise RuntimeError(
            "Live-connection migration downgrade blocked by reconnecting runtimes"
        )
    op.drop_index(
        "uq_agent_runtime_sessions_active_org_project_actor",
        table_name="agent_runtime_sessions",
    )
    op.create_index(
        "uq_agent_runtime_sessions_active_org_project_actor",
        "agent_runtime_sessions",
        ["organization_id", "project_id", "actor_id"],
        unique=True,
        postgresql_where=sa.text(LEGACY_ACTIVE_PREDICATE),
    )
    op.drop_constraint(
        "ck_agent_runtime_sessions_status",
        "agent_runtime_sessions",
        type_="check",
    )
    op.create_check_constraint(
        "ck_agent_runtime_sessions_status",
        "agent_runtime_sessions",
        "status IN ('resolving', 'launching', 'online', 'stopping', "
        "'stopped', 'failed', 'stop_failed')",
    )
    op.drop_constraint(
        "ck_agent_runtime_sessions_connection_token_hash",
        "agent_runtime_sessions",
        type_="check",
    )
    op.drop_column("agent_runtime_sessions", "socket_disconnected_at")
    op.drop_column("agent_runtime_sessions", "socket_last_seen_at")
    op.drop_column("agent_runtime_sessions", "socket_connected_at")
    op.drop_column("agent_runtime_sessions", "connection_token_hash")
